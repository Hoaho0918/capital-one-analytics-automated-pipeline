import os
import shutil
import sys
import uuid
from datetime import datetime, timedelta

# Airflow 3 import locations
from airflow.sdk import DAG
from airflow.providers.standard.operators.python import PythonOperator

# Cosmos runs the dbt project (DuckDB warehouse) as Airflow task groups
from cosmos import DbtTaskGroup, ProjectConfig, ProfileConfig, RenderConfig, TestBehavior

# 1. DYNAMIC PATH ROUTING (Multi-Environment Setup)
PROJECT_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '../..'))
sys.path.append(PROJECT_ROOT)

DBT_PROJECT_PATH = os.path.join(PROJECT_ROOT, 'dbt')
BRONZE_DATA_DIR = os.path.join(PROJECT_ROOT, 'data', 'bronze')

# 2. AIRFLOW DAG RULES CONFIGURATION
default_args = {
    'owner': 'data_engineering',
    'depends_on_past': False,
    'start_date': datetime(2026, 1, 1),
    'email_on_failure': False,
    'email_on_retry': False,
    'retries': 1,
    'retry_delay': timedelta(minutes=5),
}

dag = DAG(
    'capital_one_financial_pipeline',
    default_args=default_args,
    description='Production-ready pipeline with isolated dbt artifact boundaries',
    schedule='@daily',
    catchup=False,
    max_active_runs=1,
    # DuckDB allows a single writer process; Cosmos runs one dbt process per model,
    # so tasks must not run concurrently against data/warehouse.duckdb.
    max_active_tasks=1,
)

# 3. CORE PYTHON OPERATION WRAPPERS
def execute_bronze_ingestion():
    from src.ingestion.file_loader import ingest_to_bronze
    raw_data_source = os.path.join(BRONZE_DATA_DIR, 'sampledataset.csv')
    ingest_to_bronze(raw_data_source, BRONZE_DATA_DIR)

def execute_bronze_validation(**context):
    from src.quality.tests import initialize_audit_tables, run_bronze_checks
    initialize_audit_tables()
    
    run_id = str(uuid.uuid4())
    context['ti'].xcom_push(key='pipeline_run_id', value=run_id)
    
    validation_target = os.path.join(BRONZE_DATA_DIR, 'bronze_raw_landing.csv')
    run_bronze_checks(run_id, validation_target)

def isolate_and_capture_metrics(layer_name, **context):
    from src.quality.tests import log_dbt_test_results
    ti = context['ti']
    run_id = ti.xcom_pull(task_ids='validate_bronze', key='pipeline_run_id')
    
    source_results = os.path.join(DBT_PROJECT_PATH, 'target', 'run_results.json')
    isolated_dir = os.path.join(DBT_PROJECT_PATH, 'target', layer_name.lower())
    isolated_results = os.path.join(isolated_dir, 'run_results.json')
    
    if os.path.exists(source_results):
        os.makedirs(isolated_dir, exist_ok=True)
        shutil.copy2(source_results, isolated_results)
        log_dbt_test_results(run_id, isolated_dir, layer_name)
    else:
        # Fallback: read run_results.json directly from dbt/target
        log_dbt_test_results(run_id, os.path.join(DBT_PROJECT_PATH, 'target'), layer_name)

FAILURE_STATES = {"failed", "upstream_failed"}

def execute_audit_logging(**context):
    """Runs with trigger_rule='all_done' so it fires even when upstream tasks fail.
    Logs SUCCESS only if no other task in this DAG run failed; otherwise logs
    FAILED with the failed task ids and re-raises so the DAG run stays failed."""
    from airflow.exceptions import AirflowException
    from src.quality.tests import initialize_audit_tables, log_pipeline_run

    ti = context['ti']
    dag_run = context['dag_run']

    initialize_audit_tables()  # validate_bronze may not have run
    run_id = ti.xcom_pull(task_ids='validate_bronze', key='pipeline_run_id') or str(uuid.uuid4())

    # Airflow 3: tasks cannot query the metadata DB; ask the Task SDK instead.
    # Returns {airflow_run_id: {task_id: state}}; grouped tasks keep their full id.
    states = ti.get_task_states(dag_id=ti.dag_id, run_ids=[ti.run_id]).get(ti.run_id, {})
    failed_tasks = sorted(
        task_id
        for task_id, state in states.items()
        if task_id != ti.task_id and state in FAILURE_STATES
    )
    status = "FAILED" if failed_tasks else "SUCCESS"
    error_msg = f"Failed tasks: {', '.join(failed_tasks)}" if failed_tasks else ""
    started_at = (dag_run.start_date or ti.start_date).isoformat()

    log_pipeline_run(run_id, "ORCHESTRATION_RUN", status, started_at, error_msg)

    if failed_tasks:
        # This is the DAG's only leaf task; succeeding here would mark the run green.
        raise AirflowException(error_msg)

# 4. INSTANTIATING THE PYTHON TASKS
task_ingest_csv_to_bronze = PythonOperator(
    task_id='ingest_csv_to_bronze',
    python_callable=execute_bronze_ingestion,
    dag=dag,
)

task_validate_bronze = PythonOperator(
    task_id='validate_bronze',
    python_callable=execute_bronze_validation,
    dag=dag,
)

task_audit_silver_metrics = PythonOperator(
    task_id='audit_silver_metrics',
    python_callable=isolate_and_capture_metrics,
    op_kwargs={'layer_name': 'SILVER'},
    dag=dag,
)

task_audit_gold_metrics = PythonOperator(
    task_id='audit_gold_metrics',
    python_callable=isolate_and_capture_metrics,
    op_kwargs={'layer_name': 'GOLD'},
    dag=dag,
)

task_write_audit = PythonOperator(
    task_id='write_audit',
    python_callable=execute_audit_logging,
    trigger_rule='all_done',  # run after success OR failure so the true status is logged
    retries=0,                # a retry would write a duplicate audit row
    dag=dag,
)

# 5. COSMOS PROFILE: LOCAL DUCKDB (dbt/profiles.yml, no credentials)
profile_config = ProfileConfig(
    profile_name="capital_one_analytics",
    target_name="dev",
    profiles_yml_filepath=os.path.join(DBT_PROJECT_PATH, 'profiles.yml'),
)

# Cosmos may run dbt from a temporary copy of the project, so relative paths
# would break. Pass absolute paths through the env vars that profiles.yml
# (DUCKDB_PATH) and base_flattened_data.py (BRONZE_LANDING_PATH) already read.
DBT_ENV_VARS = {
    'DUCKDB_PATH': os.path.join(PROJECT_ROOT, 'data', 'warehouse.duckdb'),
    'BRONZE_LANDING_PATH': os.path.join(BRONZE_DATA_DIR, 'bronze_raw_landing.csv'),
}

# 6. COSMOS TASK GROUPS WITH VISUAL TEST GATES
dbt_staging = DbtTaskGroup(
    group_id="dbt_staging_layer",
    project_config=ProjectConfig(DBT_PROJECT_PATH, env_vars=DBT_ENV_VARS),
    profile_config=profile_config,
    render_config=RenderConfig(
        select=["path:models/staging"],
        test_behavior=TestBehavior.AFTER_EACH
    ), 
    dag=dag,
)

dbt_silver = DbtTaskGroup(
    group_id="dbt_silver_layer",
    project_config=ProjectConfig(DBT_PROJECT_PATH, env_vars=DBT_ENV_VARS),
    profile_config=profile_config,
    render_config=RenderConfig(
        select=["path:models/intermediate"],
        test_behavior=TestBehavior.AFTER_EACH
    ),
    dag=dag,
)

dbt_gold = DbtTaskGroup(
    group_id="dbt_gold_layer",
    project_config=ProjectConfig(DBT_PROJECT_PATH, env_vars=DBT_ENV_VARS),
    profile_config=profile_config,
    render_config=RenderConfig(
        select=["path:models/marts"],
        test_behavior=TestBehavior.AFTER_EACH
    ),
    dag=dag,
)

# 7. THE MASTER ASSEMBLY LINE DEPENDENCY PATH
(
    task_ingest_csv_to_bronze 
    >> task_validate_bronze 
    >> dbt_staging 
    >> dbt_silver 
    >> task_audit_silver_metrics 
    >> dbt_gold 
    >> task_audit_gold_metrics 
    >> task_write_audit
)

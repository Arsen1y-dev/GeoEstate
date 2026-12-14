"""Private, read-only GeoEstate data checks. This DAG never runs a parser."""
from datetime import timedelta

import pendulum
from airflow import DAG
from airflow.operators.bash import BashOperator

with DAG(
    dag_id="geoestate_data_operations",
    description="Check the monitoring journal and produce a private aggregate",
    start_date=pendulum.datetime(2026, 12, 14, tz="Europe/Saratov"),
    schedule="20 3 * * *",
    catchup=False,
    max_active_runs=1,
    max_active_tasks=1,
    default_args={"retries": 0, "execution_timeout": timedelta(minutes=3)},
    tags=["geoestate", "read-only"],
):
    nightly_quality = BashOperator(
        task_id="nightly_quality",
        bash_command="exec python -B -m orchestration.data_quality --journal /opt/geoestate-input/runs.jsonl --output /opt/geoestate-reports/data-quality.json",
        do_xcom_push=False,
    )
    operational_summary = BashOperator(
        task_id="operational_summary",
        bash_command=(
            'exec python -B -m orchestration.operational_summary '
            '--quality /opt/geoestate-reports/data-quality.json '
            '--output /opt/geoestate-reports/operational-summary.json '
            '--run-start "$GEOESTATE_RUN_START" --quality-task-state "$GEOESTATE_QUALITY_TASK_STATE"'
        ),
        trigger_rule="all_done",
        env={
            "GEOESTATE_RUN_START": "{{ dag_run.start_date.isoformat() }}",
            "GEOESTATE_QUALITY_TASK_STATE": "{{ dag_run.get_task_instance('nightly_quality').state or 'unknown' }}",
        },
        append_env=True,
        do_xcom_push=False,
    )
    nightly_quality >> operational_summary

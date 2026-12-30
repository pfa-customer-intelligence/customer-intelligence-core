FROM apache/airflow:2.10.5-python3.12
COPY --chown=airflow:root pipelines /tmp/req/pipelines
COPY --chown=airflow:root storage/requirements.txt /tmp/req/storage/requirements.txt
RUN pip install --no-cache-dir -r /tmp/req/pipelines/airflow/requirements.txt
# dbt exige protobuf 6, Airflow < 5 : environnement séparé (voir pipelines/airflow/README.md).
RUN python -m venv /home/airflow/dbt-venv \
    && PIP_USER=false /home/airflow/dbt-venv/bin/pip install --no-cache-dir \
       -r /tmp/req/pipelines/dbt/requirements.txt -r /tmp/req/pipelines/ingestion/requirements.txt

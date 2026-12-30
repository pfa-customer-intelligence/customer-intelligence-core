# Image commune à l'exporteur de supervision et au consommateur Kafka. Le code est monté en lecture seule.
FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY infra/supervision/requirements.txt /tmp/supervision.txt
COPY pipelines/kafka/requirements.txt /tmp/kafka.txt
RUN pip install --no-cache-dir -r /tmp/supervision.txt -r /tmp/kafka.txt

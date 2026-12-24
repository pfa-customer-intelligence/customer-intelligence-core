# Construire depuis la racine du dépôt (T21 : le backend embarque app/agents et le moteur T16) :
#   docker build -f app/backend/Dockerfile -t customer-intelligence-api .
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /repo/app/backend

COPY app/backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Même arborescence que le dépôt : app/backend/app/__init__.py retrouve la racine trois niveaux plus haut.
COPY app/backend/app ./app
COPY app/agents /repo/app/agents
COPY models/offers /repo/models/offers
COPY models/segmentation /repo/models/segmentation
COPY models/lifecycle /repo/models/lifecycle

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]

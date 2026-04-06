FROM python:3.12-slim

WORKDIR /app

# Only what the viewer actually needs — no ML, no BQ, no psycopg2
COPY wiki/viewer/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY config.py .
COPY wiki/__init__.py ./wiki/__init__.py
COPY wiki/viewer/ ./wiki/viewer/
COPY wiki/generator/gcs_writer.py ./wiki/generator/gcs_writer.py
COPY wiki/generator/__init__.py ./wiki/generator/__init__.py

ENV PYTHONPATH=/app

CMD ["uvicorn", "wiki.viewer.main:app", "--host", "0.0.0.0", "--port", "8080", "--reload"]

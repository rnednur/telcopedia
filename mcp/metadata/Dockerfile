FROM python:3.12-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq-dev gcc \
    && rm -rf /var/lib/apt/lists/*

COPY mcp/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY config.py .
COPY wiki/ ./wiki/
COPY graph/ ./graph/
COPY mcp/__init__.py ./mcp/__init__.py
COPY mcp/metadata/ ./mcp/metadata/

ENV PYTHONPATH=/app

CMD ["uvicorn", "mcp.metadata.main:app", "--host", "0.0.0.0", "--port", "8080"]

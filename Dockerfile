FROM python:3.12-slim

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY src/ ./src/
COPY templates/ ./templates/
COPY static/ ./static/

RUN mkdir -p /data

ENV AKN_DB_PATH=/data/akn.db
ENV AKN_HOST=0.0.0.0
ENV AKN_PORT=8900
ENV AKN_ADMIN_TOKEN=""
ENV AKN_DECAY_DAYS=90
ENV AKN_MIN_CONFIDENCE=0.3
ENV AKN_LOG_LEVEL=info

EXPOSE 8900

CMD ["python", "-m", "uvicorn", "src.main:app", "--host", "0.0.0.0", "--port", "8900"]

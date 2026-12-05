FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/src \
    OMP_NUM_THREADS=1 \
    NODE_B_BUNDLE_DIR=/app/artifacts/node_b/phase25/phase25 \
    NODE_B_CONFIGS_DIR=/app/configs/airports

RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements-node-b.txt ./
RUN pip install --no-cache-dir -r requirements-node-b.txt

COPY src/ ./src/
COPY configs/ ./configs/
COPY artifacts/node_b/phase25/phase25/ ./artifacts/node_b/phase25/phase25/

EXPOSE 9102

ENTRYPOINT ["python", "-m", "node_b.server", "--host", "0.0.0.0", "--port", "9102"]

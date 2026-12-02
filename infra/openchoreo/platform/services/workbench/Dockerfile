FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/services/workbench \
    XDG_CACHE_HOME=/tmp/workbench-cache \
    MLFLOW_DISABLE_AGENT_HINT=1 \
    MLFLOW_ENABLE_TELEMETRY=false \
    STATIC_DIR=/app/services/workbench/static \
    GUIDE_DIR=/app/content/guides \
    TEMPLATE_DIR=/app/content/templates \
    OMP_NUM_THREADS=1 \
    OPENBLAS_NUM_THREADS=1
WORKDIR /app
COPY services/workbench/requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt \
    && groupadd --gid 10001 workbench \
    && useradd --uid 10001 --gid 10001 --create-home workbench
COPY services/workbench/workbench /app/services/workbench/workbench
COPY services/workbench/static /app/services/workbench/static
COPY content/guides /app/content/guides
COPY content/templates /app/content/templates
USER 10001:10001
EXPOSE 8080
CMD ["uvicorn", "workbench.app:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1", "--no-access-log"]

FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
RUN apt-get update && apt-get install -y --no-install-recommends build-essential libcairo2 libffi-dev libgomp1 ffmpeg fonts-noto-cjk && rm -rf /var/lib/apt/lists/*
COPY backend/requirements-runtime.txt ./
RUN --mount=type=cache,target=/root/.cache/pip pip install --timeout 120 --retries 5 -r requirements-runtime.txt
COPY backend/alembic.ini ./
COPY backend/alembic ./alembic
COPY backend/app ./app
COPY LICENSE NOTICE ./legal/
COPY licenses/ ./legal/third-party/
COPY scripts/collect_backend_licenses.py /tmp/collect_backend_licenses.py
RUN python /tmp/collect_backend_licenses.py /app/legal/THIRD-PARTY-NOTICES.txt && rm /tmp/collect_backend_licenses.py
RUN useradd --create-home cablab && mkdir storage logs && chown cablab:cablab storage logs
USER cablab
CMD ["sh", "-ec", "alembic upgrade head && exec uvicorn app.main:app --host 0.0.0.0 --port 8000 --no-access-log --log-level warning"]

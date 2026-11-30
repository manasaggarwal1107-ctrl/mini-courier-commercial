# Multi-stage build for the isolated hosted Preview.
# The frontend is built with the repository's locked npm dependencies.
FROM node:24.22.2-bookworm-slim AS frontend-build
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.13.7-slim-bookworm AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/backend \
    COURIER_FRONTEND_DIST=/app/frontend/dist
WORKDIR /app
COPY backend/requirements.lock /tmp/requirements.lock
RUN pip install --no-cache-dir -r /tmp/requirements.lock
COPY backend/ /app/backend/
COPY scripts/run_worker.py /app/scripts/run_worker.py
COPY --from=frontend-build /app/frontend/dist /app/frontend/dist
EXPOSE 10000
# Preview-only combined process: Render free instances cannot run a separate
# background-worker service. The worker pauses whenever the free web service sleeps.
CMD ["sh", "-c", "python /app/scripts/run_worker.py --interval 10 & exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-10000}"]

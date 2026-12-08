FROM node:22-bookworm-slim@sha256:be979e5523c76fa4d5ca4ebd3099078f220aa47ec39c48ad5b5df9314debd6eb AS frontend
WORKDIR /workspace/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --include=dev
COPY frontend/ ./
COPY data/demo/ /workspace/data/demo/
COPY data/remediation/ /workspace/data/remediation/
COPY data/diagnostics/series_metadata.csv data/diagnostics/vintage_coverage.csv /workspace/data/diagnostics/
RUN npm run check:data && npm run build

FROM python:3.13-slim-bookworm@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /workspace
COPY requirements-linux.lock ./
RUN python -m pip install --no-cache-dir --require-hashes --only-binary=:all: -r requirements-linux.lock
COPY app/ app/
COPY data/demo/ data/demo/
COPY data/remediation/ data/remediation/
COPY --from=frontend /workspace/frontend/dist/ frontend/dist/
USER 10001:10001
EXPOSE 8080
CMD ["sh", "-c", "exec python -m uvicorn app.http_api.main:app --host 0.0.0.0 --port \"${PORT:-8080}\" --workers 1 --no-access-log --timeout-graceful-shutdown 8"]

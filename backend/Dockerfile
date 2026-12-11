FROM node:22-alpine AS frontend

WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app

RUN pip install --no-cache-dir "uv==0.12.23"

RUN apt-get update \
    && apt-get install -y --no-install-recommends gosu \
    && rm -rf /var/lib/apt/lists/*

COPY backend/pyproject.toml backend/uv.lock ./
COPY backend/app ./app
COPY backend/alembic.ini ./
COPY backend/docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh

RUN uv sync --frozen --no-dev

RUN useradd --system --uid 10001 --create-home app \
    && mkdir -p /data /media /app/static \
    && chown -R app:app /data /media /app \
    && chmod 755 /usr/local/bin/docker-entrypoint.sh

COPY --from=frontend /app/frontend/dist /app/static

# Default listen port; override at runtime with MEDIASPIDER_PORT.
ARG MEDIASPIDER_PORT=8080
EXPOSE ${MEDIASPIDER_PORT}

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import os,urllib.request,sys; port=os.environ.get('MEDIASPIDER_PORT','8080'); sys.exit(0 if urllib.request.urlopen(f'http://127.0.0.1:{port}/api/health', timeout=3).status == 200 else 1)"

ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["sh", "-c", "exec uvicorn app.main:app --host \"${MEDIASPIDER_HOST:-0.0.0.0}\" --port \"${MEDIASPIDER_PORT:-8080}\" --proxy-headers"]

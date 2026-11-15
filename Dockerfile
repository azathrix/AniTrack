FROM --platform=$BUILDPLATFORM node:22-bookworm-slim AS web
WORKDIR /build
RUN corepack enable && corepack prepare pnpm@11.25.0 --activate
COPY frontend/package.json frontend/pnpm-lock.yaml frontend/pnpm-workspace.yaml ./
RUN pnpm install --frozen-lockfile
# Copy maintained entry points explicitly; NAS uploads may leave legacy configs behind.
COPY frontend/index.html frontend/tsconfig.json frontend/vite.config.ts frontend/playwright.config.ts ./
COPY frontend/src/ ./src/
COPY frontend/public/ ./public/
COPY frontend/e2e/ ./e2e/
RUN pnpm build

FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    ANITRICK_CONFIG_DIR=/config ANITRICK_ALLOWED_ROOTS=/data \
    ANITRICK_STATIC_DIR=/app/web TZ=Asia/Hong_Kong
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg ca-certificates tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && useradd -u 1000 -m app && mkdir /config /data && chown app:app /config /data
WORKDIR /app
COPY backend/requirements.lock ./backend/requirements.lock
RUN --mount=type=cache,target=/root/.cache/pip pip install -r backend/requirements.lock
COPY backend/ ./backend/
RUN --mount=type=cache,target=/root/.cache/pip pip install --no-deps ./backend
COPY --from=web /build/dist ./web
USER app
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/health', timeout=4)"
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1"]

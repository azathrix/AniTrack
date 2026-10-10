FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=/tmp PLAYWRIGHT_BROWSERS_PATH=/opt/browsers
WORKDIR /app
COPY requirements.txt ./
RUN --mount=type=cache,target=/tmp/.cache/pip pip install -r requirements.txt
RUN playwright install-deps chromium && rm -rf /var/lib/apt/lists/* && useradd -u 1000 app
RUN playwright install --only-shell chromium && chmod -R a+rX /opt/browsers
COPY server.py ./
USER app
EXPOSE 8090
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8090/health', timeout=4)"
CMD ["uvicorn", "server:app", "--host", "0.0.0.0", "--port", "8090", "--workers", "1"]

FROM python:3.11.9-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PYTHONUTF8=1 \
    REFMATCH_DB=/data/refmatch.db
WORKDIR /app
COPY requirements.txt requirements-dev.txt ./
RUN pip install --no-cache-dir -r requirements-dev.txt
COPY refmatch ./refmatch
COPY scripts ./scripts
COPY tests ./tests
COPY data ./data
COPY docs ./docs
COPY pytest.ini ./
RUN useradd -m app && mkdir -p /data /app/reports && chown -R app /data /app/reports
USER app
VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8000/health')"
CMD ["uvicorn", "refmatch.api:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]

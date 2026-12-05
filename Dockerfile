FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 MMW_STATE_DIR=/data MMW_LISTS_DIR=/app/lists
RUN useradd --create-home --uid 10001 mmw && mkdir -p /data && chown mmw /data
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY mmwatcher ./mmwatcher
COPY lists ./lists
COPY config.example.yaml ./config.example.yaml
USER mmw
VOLUME /data
# healthy = a polling cycle finished recently (see `python -m mmwatcher health`)
HEALTHCHECK --interval=60s --timeout=10s --start-period=600s --retries=3 CMD ["python", "-m", "mmwatcher", "health"]
STOPSIGNAL SIGTERM
CMD ["python", "-m", "mmwatcher", "run"]

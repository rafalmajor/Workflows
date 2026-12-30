FROM python:3.12-slim

WORKDIR /app
COPY . .
RUN pip install --no-cache-dir .

ENV PYTHONUNBUFFERED=1
RUN useradd --uid 1001 --create-home worker && chown -R 1001 /app
USER worker

CMD ["python", "-m", "worker.entrypoints.worker"]

FROM python:3.12-slim
WORKDIR /app
COPY pyproject.toml .
COPY src ./src
RUN pip install --no-cache-dir ".[tokenizer]" && useradd --uid 10001 --create-home harness && mkdir /data && chown harness /data
USER harness
CMD ["uvicorn", "modern_harness.service:app", "--host", "0.0.0.0", "--port", "8001"]

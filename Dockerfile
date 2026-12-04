FROM python:3.13.18-slim-bookworm

ENV PYTHONUNBUFFERED=1

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src/ src/
RUN python -m pip install --no-cache-dir .
COPY examples/demo_client.py ./

USER 10001:10001
# Faultbox обрабатывает SIGINT как штатную остановку.
STOPSIGNAL SIGINT
CMD ["faultbox", "--help"]

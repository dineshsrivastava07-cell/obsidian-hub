FROM python:3.12-slim

# git is needed for the dev-log source
RUN apt-get update && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Pieces LTM source is optional; install its SDK only if you enable pieces.
ARG WITH_PIECES=false
RUN if [ "$WITH_PIECES" = "true" ]; then pip install --no-cache-dir pieces_os_client; fi

COPY hub ./hub
COPY cli.py ./

ENV HUB_CONFIG=/app/config.yaml
EXPOSE 8000
CMD ["uvicorn", "hub.orchestrator:app", "--host", "0.0.0.0", "--port", "8000"]

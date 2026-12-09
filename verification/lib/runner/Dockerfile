FROM python:3.12-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/df-plugins
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl wget jq ca-certificates \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir pytest==9.0.2 requests==2.32.3 playwright==1.50.0 \
    && playwright install --with-deps chromium
RUN mkdir -p /df-plugins
WORKDIR /work
ENTRYPOINT ["pytest", "-p", "df_req"]

FROM python:3.13-slim-trixie
RUN apt-get update && apt-get install -y --no-install-recommends antiword ca-certificates curl tzdata util-linux \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY server.py documents.py fields.py cloud.py audit.py registry.py result_cache.py ./
COPY templates/ templates/
RUN install -d -m 0700 -o 65534 -g 65534 /var/lib/terra-contract
USER 65534:65534
EXPOSE 8080
CMD ["python", "-B", "server.py"]

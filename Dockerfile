# mini-sftp server and client. One image serves both; compose.yaml picks the command.
FROM python:3.14-slim

# openssl creates the TLS certificate on first start (see scripts/make_cert.sh).
RUN apt-get update \
    && apt-get install -y --no-install-recommends openssl \
    && rm -rf /var/lib/apt/lists/*

# Fixed uid so the server and client containers can share the certificate volume.
RUN useradd --system --uid 10001 --user-group --no-create-home minisftp

WORKDIR /app
COPY shared ./shared
COPY server ./server
COPY client ./client
COPY scripts ./scripts

ENV PYTHONPATH=/app \
    PYTHONUNBUFFERED=1 \
    MINI_SFTP_BIND_HOST=0.0.0.0 \
    MINI_SFTP_PORT=5000 \
    MINI_SFTP_DATA_DIR=/app/data \
    MINI_SFTP_CERT_DIR=/app/certs \
    MINI_SFTP_CERT_NAMES="localhost 127.0.0.1 server"

RUN mkdir -p /app/data /app/certs /downloads \
    && chown -R minisftp:minisftp /app/data /app/certs /downloads

USER minisftp
VOLUME ["/app/data", "/app/certs"]
EXPOSE 5000

ENTRYPOINT ["sh", "/app/scripts/entrypoint.sh"]
CMD ["python", "-m", "server.main"]

FROM python:3.12-slim

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src

RUN pip install --no-cache-dir .

ENV MCP_HOST=0.0.0.0 \
    MCP_PORT=8506

EXPOSE 8506

# Probe that the listener is up with a plain TCP connect — no HTTP request, so
# no MCP transport/session is allocated. (A prior HEAD /mcp probe both leaked a
# session per check and always reported "unhealthy", since the server answers
# HEAD with 405.)
HEALTHCHECK --interval=15s --timeout=5s --retries=3 --start-period=10s \
    CMD python -c "import socket; socket.create_connection(('127.0.0.1', 8506), timeout=3).close()" || exit 1

CMD ["bln-mcp"]

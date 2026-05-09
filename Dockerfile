FROM python:3.12-slim

WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src

RUN pip install --no-cache-dir .

ENV MCP_HOST=0.0.0.0 \
    MCP_PORT=8506

EXPOSE 8506

HEALTHCHECK --interval=15s --timeout=5s --retries=3 --start-period=10s \
    CMD python -c "import urllib.request,sys; r=urllib.request.Request('http://127.0.0.1:8506/mcp', method='HEAD'); urllib.request.urlopen(r, timeout=3); sys.exit(0)" || exit 1

CMD ["bln-mcp"]

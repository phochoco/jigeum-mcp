FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    HOST=0.0.0.0 \
    JIGEUM_PORT=8000 \
    MCP_PATH=/mcp \
    STATE_DIR=/data \
    JIGEUM_MODE=ledger \
    PUBLIC_URL=https://mcp.filmdrim.com

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY jigeum_server.py jigeum_store.py photo_check.py photo_compare.py listing_check.py ./

RUN mkdir -p /data && chown -R 10001:0 /data /app && chmod -R g+rwX /data
USER 10001

EXPOSE 8000
CMD ["python", "jigeum_server.py"]

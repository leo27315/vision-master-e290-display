FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    E290_PORT=8790

# Install crisp CJK + Latin fonts so Chinese and English dashboards render sharply in Docker
RUN apt-get update && apt-get install -y --no-install-recommends \
    fonts-wqy-zenhei \
    fonts-dejavu-core \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY server/ ./server/
RUN mkdir -p /app/data

EXPOSE 8790
VOLUME ["/app/data"]

CMD ["python3", "server/e290_server.py"]

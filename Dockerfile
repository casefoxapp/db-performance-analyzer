# syntax=docker/dockerfile:1
FROM node:26-alpine AS frontend-build
WORKDIR /frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim
LABEL org.opencontainers.image.title="Database Performance Analyzer" \
      org.opencontainers.image.description="MySQL, PostgreSQL & SQL Server monitoring with index recommendations" \
      org.opencontainers.image.licenses="Apache-2.0"
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 APP_DATA_DIR=/data
WORKDIR /app
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
 && useradd --system --uid 10001 --home /app dpa \
 && mkdir -p /data && chown dpa:dpa /data
COPY backend/app ./app
COPY --from=frontend-build /frontend/dist ./static
# The complete source code ships inside the image (Apache-2.0; LICENSE and NOTICE included).
# Extract it with:  docker run --rm dpa:0.4.0 tar -C /app/source -czf - . > dpa-source.tgz
COPY . /app/source
COPY docker-entrypoint.sh /usr/local/bin/docker-entrypoint.sh
RUN chmod +x /usr/local/bin/docker-entrypoint.sh
EXPOSE 8080
VOLUME ["/data"]
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8080/api/health')"
ENTRYPOINT ["docker-entrypoint.sh"]
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--proxy-headers", "--forwarded-allow-ips", "*"]

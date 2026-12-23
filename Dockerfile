# The web app is plain static files, so build it once on the native platform.
FROM --platform=$BUILDPLATFORM node:26-alpine AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.15-slim
LABEL org.opencontainers.image.description="Self-hosted trip and charging log for Volvo EVs"
WORKDIR /app
# Exact versions with checksums: the same commit always gives the same image.
COPY backend/requirements.txt ./
RUN pip install --no-cache-dir --require-hashes -r requirements.txt
COPY backend/volvodash ./volvodash
COPY --from=web /web/dist ./static
ARG VERSION=unknown
ENV VOLVODASH_VERSION=$VERSION VOLVODASH_STATIC=/app/static VOLVODASH_DATA=/data VOLVODASH_DROP_ROOT=1 PORT=8000
VOLUME /data
EXPOSE 8000
HEALTHCHECK --interval=60s --timeout=5s --retries=3 \
  CMD python -m volvodash.health
CMD ["python", "-m", "volvodash"]

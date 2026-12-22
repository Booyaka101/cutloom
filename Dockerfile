FROM node:20-slim AS web-builder
WORKDIR /app/web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=7860

RUN apt-get update && apt-get install -y --no-install-recommends \
    fontconfig \
    fonts-dejavu-core \
    fonts-liberation \
    && rm -rf /var/lib/apt/lists/*

RUN useradd -m -u 1000 appuser
WORKDIR /app

COPY pyproject.toml LICENSE README.md ./
COPY src/ ./src/
COPY demo/clipped_logo.svg demo/laser_enclosure_panel.svg demo/gradient_sticker.svg demo/flat_badge_600x300.png ./src/cutloom/demo_assets/
COPY --from=web-builder /app/web/dist ./src/cutloom/web_dist

RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir . \
    && rm -rf /app/src /app/pyproject.toml \
    && chown -R appuser:appuser /app

USER appuser
EXPOSE 7860

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import os, urllib.request; port = os.environ.get('PORT', '7860'); urllib.request.urlopen(f'http://127.0.0.1:{port}/api/health', timeout=4)"

CMD ["sh", "-c", "exec cutloom ui --host 0.0.0.0 --port ${PORT:-7860} --no-browser"]

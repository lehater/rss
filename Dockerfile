FROM node:26.13.1-slim@sha256:abe7e5a82b61a8ef67b315b85497c9e65173387ccf2f4a029248184b8e020be5 AS frontend
WORKDIR /app/frontend
COPY frontend/package.json frontend/package-lock.json frontend/.npmrc ./
RUN npm ci --no-audit --no-fund
COPY frontend/index.html frontend/vite.config.ts frontend/tsconfig.json ./
COPY frontend/src/ src/
COPY frontend/public/ public/
RUN npm run build \
    && test -s /app/rss/ui_dist/index.html \
    && test -d /app/rss/ui_dist/assets \
    && test -s /app/rss/ui_dist/licenses.md

FROM python:3.14.4-slim-trixie@sha256:2ca02f32b4d9d893863367ce07ec1972819f476dd38d8612f2a9cb6a41cbb727

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements.txt constraints.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt && python -m pip check

COPY rss/ rss/
COPY --from=frontend /app/rss/ui_dist/ rss/ui_dist/
RUN install -d -m 0700 -o 10001 -g 10001 /var/lib/rss
USER 10001:10001

CMD ["sh", "-ec", "umask 077; python -m rss migrate --data-dir /var/lib/rss; exec python -m rss serve --data-dir /var/lib/rss --host 0.0.0.0"]

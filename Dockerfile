FROM python:3.14.4-slim-trixie@sha256:2ca02f32b4d9d893863367ce07ec1972819f476dd38d8612f2a9cb6a41cbb727

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements.txt constraints.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt && python -m pip check

COPY rss/ rss/
RUN install -d -m 0700 -o 10001 -g 10001 /var/lib/rss
USER 10001:10001

CMD ["sh", "-ec", "umask 077; python -m rss migrate --data-dir /var/lib/rss; exec python -m rss serve --data-dir /var/lib/rss --host 0.0.0.0"]

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 TZ=Asia/Singapore

# Pustaka sistem untuk WeasyPrint (PDF) + klien PostgreSQL (backup)
RUN apt-get update && apt-get install -y --no-install-recommends \
      libpango-1.0-0 libpangoft2-1.0-0 libharfbuzz0b libharfbuzz-subset0 fonts-dejavu-core fonts-liberation fonts-crosextra-carlito \
      postgresql-client tzdata poppler-utils \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY . .
RUN DJANGO_DEBUG=0 DJANGO_SECRET_KEY=build-only python manage.py collectstatic --noinput

RUN useradd --create-home --uid 1000 app && mkdir -p /app/media && chown -R app:app /app/media
USER app

EXPOSE 8000
ENTRYPOINT ["/app/docker/entrypoint.sh"]
# Jumlah proses diatur lewat WEB_CONCURRENCY di .env (default 4 untuk VPS 2 vCPU / 4 GB RAM)
# --max-requests 300 (v1.10.106, dulu 1000): proses didaur ulang lebih sering, jadi yang membengkak cepat normal lagi
CMD ["sh", "-c", "exec gunicorn config.wsgi:application --bind 0.0.0.0:8000 --workers ${WEB_CONCURRENCY:-4} --threads 2 --timeout 120 --max-requests 300 --max-requests-jitter 50 --access-logfile -"]

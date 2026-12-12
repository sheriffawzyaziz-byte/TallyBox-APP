FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

# pg_dump client, needed later for database backups
RUN apt-get update \
    && apt-get install -y --no-install-recommends postgresql-client gettext \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

RUN DJANGO_SECRET_KEY=build-only python manage.py compilemessages \
    && DJANGO_SECRET_KEY=build-only python manage.py collectstatic --noinput \
    && useradd --create-home app \
    && mkdir -p /app/media /app/backups \
    && chown -R app:app /app

USER app

EXPOSE 8000

CMD ["gunicorn", "store_system.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "2", "--timeout", "60"]

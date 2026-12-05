#!/bin/sh
set -e

# آماده‌سازی دیتابیس و دایرکتوری‌ها
python -m app.cli init-db

# اجرای سرور عملیاتی — چند worker و thread برای اسکن هم‌زمان چند دستگاه
exec gunicorn \
  --workers "${GUNICORN_WORKERS:-2}" \
  --threads "${GUNICORN_THREADS:-8}" \
  --bind "0.0.0.0:${PORT}" \
  --access-logfile - \
  --error-logfile - \
  "app:create_app()"

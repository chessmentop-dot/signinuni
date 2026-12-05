FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8000 \
    DATA_DIR=/app/data \
    UPLOAD_DIR=/app/data/uploads \
    DATABASE_PATH=/app/data/signinuni.db

WORKDIR /app

# لایه وابستگی‌ها برای استفاده از کش Docker
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# کاربر غیر root + دایرکتوری داده ماندگار
RUN addgroup --system signin \
    && adduser --system --ingroup signin signin \
    && mkdir -p /app/data/uploads \
    && chown -R signin:signin /app/data \
    && chmod +x /app/entrypoint.sh

USER signin

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request, os, sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('PORT', '8000') + '/health', timeout=4).status == 200 else 1)"

ENTRYPOINT ["/app/entrypoint.sh"]

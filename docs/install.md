# نصب و راه‌اندازی

## ۱) اجرای با Docker (پیشنهادی)

```bash
git clone https://github.com/chessmentop-dot/signinuni.git
cd signinuni
docker compose up -d --build
```

- اپلیکیشن روی پورت `8000` بالا می‌آید.
- دیتابیس (SQLite)، کلید رمز و فایل‌های آپلودی در پوشه `./data` ماندگار می‌شوند.
- وضعیت سلامت: `curl http://localhost:8000/health` → `{"status":"ok"}`

### متغیرهای محیطی مهم (در فایل `.env` کنار compose یا در `environment` سرویس)

| متغیر | توضیح | پیش‌فرض |
| --- | --- | --- |
| `SECRET_KEY` | کلید امضای کوکی‌ها؛ اگر خالی باشد یک‌بار ساخته و در `data/secret_key` ذخیره می‌شود | خودکار |
| `PUBLIC_BASE_URL` | نشانی عمومی سامانه؛ در محتوای QR بلیت‌ها استفاده می‌شود | نشانی درخواست جاری |
| `SESSION_HOURS` | طول عمر نشست ورود (ساعت) | 12 |
| `COOKIE_SECURE` | فقط از طریق HTTPS کوکی ارسال شود (در عملیات واقعی = `1`) | 0 |
| `MAX_CONTENT_LENGTH` | سقف حجم هر درخواست (بایت) | 10MB |
| `GUNICORN_WORKERS` / `GUNICORN_THREADS` | تعداد worker و thread سرور | 2 / 8 |

## ۲) اجرای بدون Docker (توسعه)

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python run.py          # پورت 5000، سرور توسعه
```

## ساخت اولین مدیر ارشد

**روش ۱ (پیشنهادی):** بعد از اجرا به `http://<آدرس>/setup` بروید. این صفحه فقط تا زمانی که
هیچ کاربری در دیتابیس نباشد نمایش داده می‌شود و خودکار بسته می‌شود.

**روش ۲ (خط فرمان):**

```bash
docker compose exec app python -m app.cli create-superadmin admin "نام کامل مدیر" "گذرواژه-حداقل-۸-کاراکتر"
```

سپس از `/login` وارد شوید و از بخش «کاربران» مدیر و مسئول ورودی بسازید.

## HTTPS (الزامی برای دوربین)

API دوربین (`getUserMedia`) فقط در HTTPS یا localhost کار می‌کند. برای روز مراسم:

```nginx
server {
  listen 443 ssl;
  server_name signin.example.ir;
  ssl_certificate     /etc/letsencrypt/live/signin.example.ir/fullchain.pem;
  ssl_certificate_key /etc/letsencrypt/live/signin.example.ir/privkey.pem;
  location / {
    proxy_pass http://127.0.0.1:8000;
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
  }
}
```

و در `.env`: `PUBLIC_BASE_URL=https://signin.example.ir` و `COOKIE_SECURE=1`.

## بکاپ‌گیری

کل وضعیت سامانه در پوشه `data` است:

```bash
docker compose exec app python -m app.cli init-db   # فقط اطمینان از ساخت جداول
tar czf signinuni-backup-$(date +%F).tar.gz data/
```

برای بکاپ منظم، همین دستور را در cron سرور میزبان قرار دهید (SQLite در حالت WAL اجازه
بکاپ هم‌زمان با سرویس را می‌دهد؛ برای اطمینان کامل سرویس را در بازه کم‌ترافیک restart کنید).

## داده نمونه (اختیاری)

برای آشنایی سریع با محیط، یک مراسم و فرم نمونه (نام، نام خانوادگی، شماره دانشجویی، موبایل،
رشته، مقطع، شماره سند، توضیحات) ساخته می‌شود:

```bash
docker compose exec app python -m app.cli seed-demo
```

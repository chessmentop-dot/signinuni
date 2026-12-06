# ============================================================
# Dockerfile مخصوص استقرار SigninUni روی چابکان (بر پایه ایمیج آماده)
#
# ▶ مشابه روش پروژه قبلی شما: به‌جای بیلد کامل، از ایمیج پین‌شده‌ای که
#   GitHub Actions ساخته استفاده می‌شود و فقط تنظیمات چابکان اعمال می‌شود.
#
# ⚠️ شرط کار: پکیج GHCR باید public باشد — در گیت‌هاب:
#   Profile → Packages → signinuni → Package settings → Danger Zone →
#   Change visibility → Public
#   (اگر پکیج را public نمی‌کنید، از فایل Dockerfile.build استفاده کنید.)
#
# پس از تغییر این فایل در پنل چابکان، سرویس را «ری‌استارت» کنید.
# ============================================================

# تگ sha پین شده — تغییر نکنید (بیلد تکرارپذیر)
FROM ghcr.io/chessmentop-dot/signinuni:sha-feb2d89

# اجرای root برای bind شدن روی پورت 80 و نوشتن روی دیسک ماندگار
USER root

# ── دیسک ماندگار — دیسک چابکان حتماً باید روی /data سوار شود ──
ENV DATA_DIR=/data \
    DATABASE_PATH=/data/signinuni.db \
    UPLOAD_DIR=/data/uploads

# ── دامنهٔ پیش‌فرض چابکان به پورت 80 اشاره می‌کند — دست نزنید ──
ENV PORT=80

# ⚠️ PUBLIC_BASE_URL را با دامنه واقعی سرویس عوض کنید (داخل QR بلیت‌ها می‌رود):
ENV PUBLIC_BASE_URL=https://YOUR-DOMAIN.iranchabokan.net

# دامنه چابکان HTTPS دارد → کوکی امن فعال
ENV COOKIE_SECURE=1

# برای پلن‌های کوچک می‌توانید در پنل GUNICORN_WORKERS=1 بدهید
ENV GUNICORN_WORKERS=2 \
    GUNICORN_THREADS=8

# healthcheck ایمیج پایه روی پورت 8000 ثابت است؛ اینجا با PORT هماهنگ می‌شود
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
  CMD python -c "import urllib.request, os, sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:' + os.environ.get('PORT', '80') + '/health', timeout=4).status == 200 else 1)"

# ENTRYPOINT ایمیج پایه (init-db + gunicorn) حفظ می‌شود — CMD لازم نیست

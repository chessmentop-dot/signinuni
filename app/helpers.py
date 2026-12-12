"""توابع کمکی: اعتبارسنجی فیلدهای پویا، تاریخ شمسی، Audit، محدودسازی نرخ درخواست، آپلود."""
import hashlib
import ipaddress
import json
import os
import re
import secrets
import threading
import time
import uuid
from datetime import date, datetime, time as dtime, timezone
from zoneinfo import ZoneInfo

import jdatetime
from flask import current_app, g, request

from .models import db, AuditLog, utcnow

FA_TZ = ZoneInfo('Asia/Tehran')

# ------------------------------------------------------------------ انواع فیلد
FIELD_TYPES = ('text', 'textarea', 'number', 'phone', 'email', 'select',
               'radio', 'checkbox', 'date', 'file', 'payment_ref')

TYPE_LABELS = {
    'text': 'متن کوتاه',
    'textarea': 'متن بلند',
    'number': 'عدد',
    'phone': 'شماره موبایل',
    'email': 'ایمیل',
    'select': 'انتخاب از لیست',
    'radio': 'انتخاب یک گزینه',
    'checkbox': 'چند انتخابی',
    'date': 'تاریخ',
    'file': 'بارگذاری فایل',
    'payment_ref': 'شماره سند پرداخت',
}

PAYMENT_LABELS = {
    'pending': 'در انتظار بررسی',
    'approved': 'تأییدشده',
    'rejected': 'ردشده',
}

DOC_MATCH_LABELS = {
    'match': 'تطبیق قطعی',
    'likely': 'تطبیق احتمالی',
    'suspicious': 'مشکوک',
    'mismatch': 'عدم تطبیق',
    'no_doc': 'بدون سند',
}

# برچسب‌های نمایش ستون «تطبیق سند» در خروجی CSV (سازگار با برچسب‌های قدیمی)
DOC_MATCH_SHORT = {
    'match': 'تطبیق قطعی',
    'likely': 'تطبیق احتمالی',
    'suspicious': 'مشکوک',
    'mismatch': 'عدم تطبیق',
    'no_doc': 'بدون سند',
}

TICKET_LABELS = {
    'issued': 'صادرشده',
    'used': 'استفاده‌شده',
    'cancelled': 'لغوشده',
}

ACTION_LABELS = {
    'login': 'ورود به سامانه',
    'logout': 'خروج از سامانه',
    'setup': 'ایجاد اولین مدیر ارشد',
    'event_create': 'ایجاد مراسم',
    'event_update': 'ویرایش مراسم',
    'event_toggle': 'فعال/غیرفعال‌سازی مراسم',
    'event_delete': 'حذف مراسم',
    'form_save': 'ذخیره فرم',
    'form_image': 'بارگذاری تصویر فرم',
    'registration_create': 'ثبت‌نام شرکت‌کننده',
    'manual_register': 'ثبت‌نام دستی توسط مدیر',
    'registration_edit': 'ویرایش اطلاعات ثبت‌نام',
    'registration_cancel': 'لغو ثبت‌نام',
    'payment_approve': 'تأیید پرداخت',
    'payment_reject': 'رد پرداخت',
    'bulk_payment_approve': 'تأیید گروهی پرداخت',
    'bulk_payment_reject': 'رد گروهی پرداخت',
    'ticket_issue': 'صدور بلیت',
    'ticket_reissue': 'صدور مجدد بلیت',
    'ticket_cancel': 'لغو بلیت',
    'user_create': 'ایجاد کاربر',
    'user_update': 'ویرایش کاربر',
    'user_delete': 'حذف کاربر',
    'export': 'دریافت خروجی',
    'doc_match_upload': 'بارگذاری فایل تطبیق سند',
    'doc_match_apply': 'ثبت فلگ‌های تطبیق سند',
    'doc_match_discard': 'حذف دستهٔ تطبیق سند',
    'settings_update': 'ویرایش تنظیمات سایت',
}

# ------------------------------------------------------------------ تنظیمات سایت
# مقادیر پیش‌فرض — از پنل مدیریت (admin/settings) قابل تغییر است و در جدول settings ذخیره می‌شود.
SETTING_DEFAULTS = {
    'app_name': 'سامانه ثبت‌نام دانشگاه جهرم',
    'tagline': 'ثبت‌نام رویدادها، تأیید پرداخت و صدور بلیت QR',
    'about_text': ('سامانه ثبت‌نام و صدور بلیت الکترونیک دانشگاه جهرم؛ شرکت‌کنندگان به‌صورت '
                   'آنلاین ثبت‌نام می‌کنند، پرداخت آن‌ها توسط مسئولان بررسی و تأیید می‌شود و '
                   'بلیت QR یک‌بارمصرف صادر می‌گردد.'),
    'creator_name': 'رضا باهنر',
    'footer_text': 'دانشگاه جهرم — سامانه ثبت‌نام و بلیت الکترونیک',
}


def get_settings():
    """خواندن تنظیمات نمایشی سایت — مقادیر پیش‌فرض + ردیف‌های جدول settings.

    در صورت هر خطا (مثلاً جدول هنوز ساخته نشده) مقادیر پیش‌فرض برگردانده می‌شود
    تا هیچ صفحه‌ای به‌خاطر تنظیمات خراب نشود.
    """
    result = dict(SETTING_DEFAULTS)
    try:
        from .models import Setting
        for row in Setting.query.all():
            if row.key in result and (row.value or '').strip():
                result[row.key] = row.value
    except Exception:
        pass
    return result

PHONE_RE = re.compile(r'^09\d{9}$')
EMAIL_RE = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')
NUMBER_RE = re.compile(r'^\d+([.,]\d+)?$')
DATE_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
FIELD_KEY_RE = re.compile(r'^f_[0-9a-zA-Z]{2,24}$')

ALLOWED_UPLOAD_EXTS = {'png', 'jpg', 'jpeg', 'webp', 'pdf'}

# ------------------------------------------------------------------ تطبیق شماره سند
_FA_DIGITS = str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩', '01234567890123456789')
_DOC_NOISE_RE = re.compile(r'[^0-9A-Za-z]+')
DOC_TOKEN_MIN_LEN = 3     # سند با fewer از ۳ کاراکتر برای مقایسه پذیرفته نمی‌شود
DOC_TOKEN_MAX_LEN = 100


def normalize_doc_number(value):
    """یک‌سان‌سازی شماره سند برای مقایسهٔ منصفانه.

    ارقام فارسی/عربی به لاتین تبدیل و جداکننده‌ها (فاصله، خط تیره، اسلش و …)
    حذف می‌شوند. مقدار datetime/date اکسل (ستون تاریخ) سند نیست و رد می‌شود.
    خروجی: رشتهٔ نرمال‌شده یا '' اگر قابل استفاده نباشد.
    """
    if value is None or isinstance(value, bool):
        return ''
    if isinstance(value, (datetime, date, dtime)):
        return ''
    if isinstance(value, float):
        value = int(value) if value.is_integer() else value
    s = _DOC_NOISE_RE.sub('', str(value).translate(_FA_DIGITS))
    if not s or not any(c.isdigit() for c in s):
        return ''
    if len(s) < DOC_TOKEN_MIN_LEN or len(s) > DOC_TOKEN_MAX_LEN:
        return ''
    return s


# ------------------------------------------------------------------ زمان
def to_tehran(dt):
    """تبدیل UTC ذخیره‌شده به وقت تهران."""
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc).astimezone(FA_TZ)


def jdt(dt, fmt='%Y-%m-%d %H:%M'):
    """نمایش تاریخ به شمسی."""
    if not dt:
        return '—'
    j = jdatetime.datetime.fromgregorian(datetime=to_tehran(dt))
    return j.strftime(fmt)


def today_tehran_start_utc():
    """ابتدای امروز (شمسی/تهران) به UTC برای آمار روزانه."""
    now_tehran = datetime.now(FA_TZ)
    start = now_tehran.replace(hour=0, minute=0, second=0, microsecond=0)
    return start.astimezone(timezone.utc).replace(tzinfo=None)


def parse_dt_local(value):
    """تبدیل ورودی datetime-local (میلادی به وقت تهران) به UTC naive."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=FA_TZ)
    return dt.astimezone(timezone.utc).replace(tzinfo=None)


# ------------------------------------------------------------------ محدودسازی نرخ
class RateLimiter:
    """محدودساز ساده درون‌حافظه‌ای (per-worker) برای مسیرهای حساس."""

    def __init__(self):
        self._lock = threading.Lock()
        self._buckets = {}

    def allow(self, key, limit, window_s):
        now = time.time()
        with self._lock:
            arr = [t for t in self._buckets.get(key, []) if now - t < window_s]
            ok = len(arr) < limit
            if ok:
                arr.append(now)
            self._buckets[key] = arr
            if len(self._buckets) > 20000:  # پاک‌سازی دوره‌ای
                self._buckets = {k: v for k, v in self._buckets.items()
                                 if v and now - v[-1] < 3600}
            return ok


rate_limiter = RateLimiter()


def client_real_ip():
    """IP واقعی کاربر — فقط وقتی درخواست از پروکسی معتبر (نشانی خصوصی/لوکال) می‌آید
    X-Forwarded-For پذیرفته می‌شود؛ در غیر این صورت spoofing هدر برای دورزدن
    محدودسازی نرخ و آلودگی لاگ‌ها مسدود است.
    """
    remote = request.remote_addr or ''
    try:
        if remote and ipaddress.ip_address(remote).is_private:
            xff = request.headers.get('X-Forwarded-For', '')
            first = xff.split(',')[0].strip() if xff else ''
            if first:
                ipaddress.ip_address(first)   # اعتبارسنجی فرمت؛ نامعتبر → استثنا
                return first
    except ValueError:
        pass
    return remote


# ------------------------------------------------------------------ Audit
def log_action(action, entity_type='', entity_id=None, details=None):
    """ثبت عملیات مدیریتی در Audit Log همراه با زمان، کاربر و IP."""
    actor = getattr(g, 'user', None) if request else None
    entry = AuditLog(
        actor_id=actor.id if actor else None,
        actor_name=actor.name if actor else 'سیستم',
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        details_json=json.dumps(details, ensure_ascii=False) if details else '',
        ip=request.remote_addr if request else '',
        created_at=utcnow(),
    )
    db.session.add(entry)
    return entry


# ------------------------------------------------------------------ توکن و کد
def gen_ticket_token():
    """توکن امن بلیت — تصادفی و غیرقابل حدس (~۱۹۲ بیت)."""
    return secrets.token_urlsafe(24)


def gen_access_token():
    return secrets.token_urlsafe(24)


_REG_ALPHABET = 'ABCDEFGHJKMNPQRSTUVWXYZ23456789'


def gen_registration_code():
    return 'RG-' + ''.join(secrets.choice(_REG_ALPHABET) for _ in range(8))


def ticket_code_from_id(ticket_id):
    return f'TKT-{ticket_id:06d}'


def token_hash(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


# ------------------------------------------------------------------ اعتبارسنجی ساختار فرم
def validate_fields_structure(fields):
    """اعتبارسنجی JSON فرم‌ساز؛ خروجی (پاک‌سازی‌شده، پیام خطا)."""
    if not isinstance(fields, list):
        return None, 'ساختار فیلدها نامعتبر است.'
    cleaned = []
    seen_keys = set()
    for raw in fields:
        if not isinstance(raw, dict):
            return None, 'هر فیلد باید یک شیء باشد.'
        ftype = raw.get('type')
        if ftype not in FIELD_TYPES:
            return None, f'نوع فیلد نامعتبر است: {ftype}'
        label = str(raw.get('label') or '').strip()
        if not label:
            return None, 'عنوان فیلد نمی‌تواند خالی باشد.'
        if len(label) > 120:
            return None, 'عنوان فیلد بیش از حد بلند است.'
        key = str(raw.get('key') or '')
        if not FIELD_KEY_RE.match(key) or key in seen_keys:
            key = 'f_' + uuid.uuid4().hex[:8]
        seen_keys.add(key)
        options = []
        if ftype in ('select', 'radio', 'checkbox'):
            opts = raw.get('options') or []
            if not isinstance(opts, list):
                return None, f'گزینه‌های فیلد «{label}» نامعتبر است.'
            options = [str(o).strip() for o in opts if str(o).strip()]
            if len(options) < 2:
                return None, f'فیلد «{label}» حداقل به دو گزینه نیاز دارد.'
        maxlength = raw.get('maxlength')
        try:
            maxlength = min(max(int(maxlength), 1), 2000) if maxlength else (1000 if ftype == 'textarea' else 100)
        except (TypeError, ValueError):
            maxlength = 1000 if ftype == 'textarea' else 100
        cleaned.append({
            'key': key,
            'label': label,
            'type': ftype,
            'required': bool(raw.get('required')),
            'active': bool(raw.get('active', True)),
            'help': str(raw.get('help') or '')[:200],
            'maxlength': maxlength,
            'options': options,
        })
    if not cleaned:
        return None, 'حداقل یک فیلد فعال لازم است.'
    return cleaned, None


def derive_display_name(fields, answers):
    """استخراج نام نمایشی از فیلدهای متنی (اولین فیلد حاوی «نام»)."""
    parts = []
    first_text = ''
    for f in fields:
        val = answers.get(f['key'])
        if not val or not isinstance(val, str):
            continue
        if not first_text and f['type'] == 'text':
            first_text = val
        label = f['label']
        if 'نام خانوادگی' in label:
            parts.append(val)
        elif 'نام' in label and 'نام خانوادگی' not in label and 'مدرک' not in label:
            parts.append(val)
    if parts:
        return ' '.join(parts[:2])[:200]
    return first_text[:200]


def validate_submission(form, form_data, files):
    """اعتبارسنجی سمت سرور پاسخ فرم پویا.

    خروجی: (answers, errors, payment_ref, mobile, display_name, search_text)
    """
    answers = {}
    errors = {}
    payment_ref = ''
    mobile = ''
    active = form.active_fields()

    if not active:
        return {}, {'__all__': 'فرم فاقد فیلد فعال است.'}, '', '', '', ''

    for f in active:
        k = f['key']
        t = f['type']
        label = f['label']
        required = bool(f.get('required'))
        options = f.get('options') or []

        if t == 'file':
            fs = files.get(k)
            if fs is not None and getattr(fs, 'filename', ''):
                name = save_upload(fs)
                if name is None:
                    errors[k] = 'فرمت فایل مجاز نیست (فقط PNG، JPG، WEBP، PDF).'
                else:
                    answers[k] = name
            else:
                if required:
                    errors[k] = 'بارگذاری فایل برای این فیلد اجباری است.'
            continue

        if t == 'checkbox':
            values = [v for v in form_data.getlist(k) if v and v.strip()]
            if required and not values:
                errors[k] = 'انتخاب حداقل یک گزینه برای این فیلد اجباری است.'
            for v in values:
                if v not in options:
                    errors[k] = 'مقدار انتخاب‌شده معتبر نیست.'
                    break
            answers[k] = values
            continue

        val = (form_data.get(k) or '').strip()

        if required and not val:
            errors[k] = 'این فیلد اجباری است.'
            answers[k] = val
            continue

        if val:
            if t == 'phone' and not PHONE_RE.match(val):
                errors[k] = 'شماره موبایل معتبر نیست (نمونه: ۰۹۱۲۳۴۵۶۷۸۹).'
            elif t == 'email' and not EMAIL_RE.match(val):
                errors[k] = 'نشانی ایمیل معتبر نیست.'
            elif t == 'number' and not NUMBER_RE.match(val):
                errors[k] = 'مقدار این فیلد باید عدد باشد.'
            elif t == 'date' and not DATE_RE.match(val):
                errors[k] = 'تاریخ نامعتبر است.'
            elif t in ('select', 'radio') and val not in options:
                errors[k] = 'گزینه انتخاب‌شده معتبر نیست.'
            elif t == 'payment_ref':
                if len(val) > 100:
                    errors[k] = 'شماره سند حداکثر ۱۰۰ کاراکتر است.'
                else:
                    payment_ref = val
            if len(val) > (f.get('maxlength') or 100) and k not in errors:
                errors[k] = f'حداکثر طول این فیلد {f.get("maxlength")} کاراکتر است.'

        answers[k] = val
        if t == 'phone' and val and not mobile:
            mobile = val

    display_name = derive_display_name(active, answers)
    search_text = ' | '.join(
        f"{f['label']}: {answers.get(f['key'], '')}" for f in active)
    return answers, errors, payment_ref, mobile, display_name, search_text


# ------------------------------------------------------------------ آپلود
def save_upload(file_storage):
    """ذخیره امن فایل آپلودی با نام تصادفی، پسوند مجاز و سقف حجم هر فایل."""
    filename = file_storage.filename or ''
    ext = filename.rsplit('.', 1)[-1].lower() if '.' in filename else ''
    if ext not in ALLOWED_UPLOAD_EXTS:
        return None
    # سقف حجم هر فایل شرکت‌کننده — مستقل از MAX_CONTENT_LENGTH کل درخواست
    # (بازیابی پشتیبان نیاز به سقف بزرگ‌تر برای کل درخواست دارد، نه فایل فردی)
    try:
        max_bytes = int(os.environ.get('UPLOAD_FILE_MAX_BYTES', str(5 * 1024 * 1024)))
    except (TypeError, ValueError):
        max_bytes = 5 * 1024 * 1024
    file_storage.stream.seek(0, os.SEEK_END)
    if file_storage.stream.tell() > max_bytes:
        file_storage.stream.seek(0)
        return None
    file_storage.stream.seek(0)
    name = uuid.uuid4().hex + '.' + ext
    upload_dir = current_app.config['UPLOAD_DIR']
    os.makedirs(upload_dir, exist_ok=True)
    file_storage.save(os.path.join(upload_dir, name))
    return name


def build_search_text(fields, answers):
    return ' | '.join(
        f"{f['label']}: {answers.get(f['key'], '')}"
        for f in fields if f.get('active', True))

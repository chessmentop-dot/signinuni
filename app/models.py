"""مدل‌های دیتابیس سامانه SigninUni."""
import json
from datetime import datetime, timezone

from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import func
from werkzeug.security import check_password_hash, generate_password_hash

db = SQLAlchemy()


def utcnow():
    """زمان فعلی به UTC (naive) — همه زمان‌ها در دیتابیس UTC ذخیره می‌شوند."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


ROLE_SUPER_ADMIN = 'super_admin'
ROLE_ADMIN = 'admin'
ROLE_OPERATOR = 'operator'

PAYMENT_PENDING = 'pending'
PAYMENT_APPROVED = 'approved'
PAYMENT_REJECTED = 'rejected'

# وضعیت تطبیق با فایل واریزی ادمین — فقط با تأیید صریح ادمین نوشته می‌شود
DOC_MATCH_NONE = ''
DOC_MATCH_OK = 'match'               # تطبیق قطعی — شماره دقیقاً با واریزی برابر است
DOC_MATCH_LIKELY = 'likely'          # تطبیق احتمالی — نام واریزکننده دقیق/بسیار مشابه (+شماره نزدیک)
DOC_MATCH_SUSPICIOUS = 'suspicious'  # مشکوک — نام مشابه یا شماره نزدیک؛ بررسی دستی لازم
DOC_MATCH_MISMATCH = 'mismatch'
DOC_MATCH_NODOC = 'no_doc'

RECON_PREVIEW = 'preview'
RECON_APPLIED = 'applied'

TICKET_ISSUED = 'issued'
TICKET_USED = 'used'
TICKET_CANCELLED = 'cancelled'


class User(db.Model):
    """کاربران سامانه (مدیر ارشد / مدیر / مسئول ورودی)."""
    __tablename__ = 'users'

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(64), unique=True, nullable=False, index=True)
    name = db.Column(db.String(120), nullable=False)
    password_hash = db.Column(db.String(256), nullable=False)
    role = db.Column(db.String(20), nullable=False, default=ROLE_OPERATOR)
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    def set_password(self, password: str):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password: str) -> bool:
        try:
            return check_password_hash(self.password_hash, password)
        except Exception:
            return False


class UserSession(db.Model):
    """نشست‌های سمت سرور — کوکی فقط شناسه تصادفی را نگه می‌دارد و قابل ابطال است."""
    __tablename__ = 'user_sessions'

    id = db.Column(db.Integer, primary_key=True)
    token_hash = db.Column(db.String(64), unique=True, nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey('users.id'), nullable=False)
    ip = db.Column(db.String(64), default='')
    user_agent = db.Column(db.String(256), default='')
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    expires_at = db.Column(db.DateTime, nullable=False)


class Event(db.Model):
    """مراسم / همایش / رویداد."""
    __tablename__ = 'events'

    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text, default='')
    image_path = db.Column(db.String(256), default='')
    location = db.Column(db.String(200), default='')
    event_date = db.Column(db.DateTime)          # زمان برگزاری مراسم
    capacity = db.Column(db.Integer)             # ظرفیت (None = بدون محدودیت)
    reg_starts_at = db.Column(db.DateTime)       # شروع بازه ثبت‌نام
    reg_ends_at = db.Column(db.DateTime)         # پایان بازه ثبت‌نام
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_by_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    registrations = db.relationship('Registration', backref='event', lazy='dynamic',
                                    foreign_keys='Registration.event_id')
    forms = db.relationship('Form', backref='event', lazy='dynamic')

    @property
    def active_form(self):
        return self.forms.filter_by(is_active=True).order_by(Form.version.desc()).first()

    @property
    def reg_count(self):
        return self.registrations.filter_by(is_cancelled=False).count()

    @property
    def used_count(self):
        return db.session.query(func.count(Ticket.id)).filter(
            Ticket.event_id == self.id, Ticket.status == TICKET_USED).scalar() or 0

    @property
    def tickets_count(self):
        return db.session.query(func.count(Ticket.id)).filter(
            Ticket.event_id == self.id, Ticket.status.in_([TICKET_ISSUED, TICKET_USED])).scalar() or 0

    @property
    def seats_left(self):
        if not self.capacity:
            return None
        return max(0, self.capacity - self.reg_count)

    def closed_reason(self):
        """اگر ثبت‌نام بسته است دلیل آن را برمی‌گرداند."""
        now = utcnow()
        if not self.is_active:
            return 'این مراسم در حال حاضر غیرفعال است.'
        if self.reg_starts_at and now < self.reg_starts_at:
            return 'ثبت‌نام این مراسم هنوز آغاز نشده است.'
        if self.reg_ends_at and now > self.reg_ends_at:
            return 'مهلت ثبت‌نام این مراسم به پایان رسیده است.'
        if self.capacity and self.reg_count >= self.capacity:
            return 'ظرفیت این مراسم تکمیل شده است.'
        return None


class Form(db.Model):
    """تعریف فرم ثبت‌نام — با هر ویرایشِ فرمِ دارای ثبت‌نام، یک نسخه جدید ساخته می‌شود."""
    __tablename__ = 'forms'

    id = db.Column(db.Integer, primary_key=True)
    event_id = db.Column(db.Integer, db.ForeignKey('events.id'), nullable=False)
    version = db.Column(db.Integer, nullable=False, default=1)
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text, default='')
    image_path = db.Column(db.String(256), default='')
    success_message = db.Column(db.Text, default='ثبت‌نام شما با موفقیت انجام شد.')
    deadline = db.Column(db.DateTime)            # مهلت ثبت‌نام در سطح فرم
    allow_duplicate_payment_ref = db.Column(db.Boolean, nullable=False, default=False)
    prevent_duplicate_mobile = db.Column(db.Boolean, nullable=False, default=False)
    fields_json = db.Column(db.Text, nullable=False, default='[]')
    is_active = db.Column(db.Boolean, nullable=False, default=True)
    created_by_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    registrations = db.relationship('Registration', backref='form', lazy='dynamic')

    @property
    def fields(self):
        try:
            data = json.loads(self.fields_json)
            return data if isinstance(data, list) else []
        except Exception:
            return []

    def active_fields(self):
        return [f for f in self.fields if f.get('active', True)]

    def field_by_key(self, key):
        for f in self.fields:
            if f.get('key') == key:
                return f
        return None


class Registration(db.Model):
    """ثبت‌نام یک شرکت‌کننده در یک مراسم با ذخیره نسخه فرم زمان ثبت‌نام."""
    __tablename__ = 'registrations'

    id = db.Column(db.Integer, primary_key=True)
    code = db.Column(db.String(16), unique=True, nullable=False, index=True)  # کد پیگیری RG-XXXXXXXX
    access_token = db.Column(db.String(64), unique=True, nullable=False, index=True)
    event_id = db.Column(db.Integer, db.ForeignKey('events.id'), nullable=False)
    form_id = db.Column(db.Integer, db.ForeignKey('forms.id'), nullable=False)
    form_version = db.Column(db.Integer, nullable=False, default=1)
    answers_json = db.Column(db.Text, nullable=False, default='{}')
    search_text = db.Column(db.Text, default='')
    display_name = db.Column(db.String(200), default='')
    participant_mobile = db.Column(db.String(20), default='')
    payment_ref = db.Column(db.String(100), default='')
    payment_status = db.Column(db.String(20), nullable=False, default=PAYMENT_PENDING)
    payment_note = db.Column(db.String(500), default='')
    reviewed_by_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    reviewed_at = db.Column(db.DateTime)
    # فلگ تطبیق سند (مقادیر DOC_MATCH_*) — بدون FK تا حذف دستهٔ تطبیق مشکلی نسازد
    doc_match_status = db.Column(db.String(20), nullable=False, default=DOC_MATCH_NONE)
    doc_match_batch_id = db.Column(db.Integer)
    doc_match_at = db.Column(db.DateTime)
    doc_match_detail = db.Column(db.String(500), default='')   # شواهد تطبیق (تراکنش/دلایل)
    is_cancelled = db.Column(db.Boolean, nullable=False, default=False)
    created_ip = db.Column(db.String(64), default='')
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    ticket = db.relationship('Ticket', backref='registration', uselist=False)

    @property
    def answers(self):
        try:
            data = json.loads(self.answers_json)
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}


class Ticket(db.Model):
    """بلیت یک‌بارمصرف QR — فقط یک بلیت برای هر ثبت‌نام و فقط پس از تأیید پرداخت."""
    __tablename__ = 'tickets'

    id = db.Column(db.Integer, primary_key=True)
    registration_id = db.Column(db.Integer, db.ForeignKey('registrations.id'),
                                unique=True, nullable=False)
    event_id = db.Column(db.Integer, db.ForeignKey('events.id'), nullable=False)
    code = db.Column(db.String(16), unique=True, nullable=False)   # TKT-000001
    token = db.Column(db.String(64), unique=True, nullable=False, index=True)
    status = db.Column(db.String(16), nullable=False, default=TICKET_ISSUED)
    issued_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    used_at = db.Column(db.DateTime)
    used_by_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    cancelled_at = db.Column(db.DateTime)


class AuditLog(db.Model):
    """سابقه تمام عملیات مدیریتی."""
    __tablename__ = 'audit_logs'

    id = db.Column(db.Integer, primary_key=True)
    actor_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    actor_name = db.Column(db.String(120), default='سیستم')
    action = db.Column(db.String(60), nullable=False, index=True)
    entity_type = db.Column(db.String(40), default='')
    entity_id = db.Column(db.Integer)
    details_json = db.Column(db.Text, default='')
    ip = db.Column(db.String(64), default='')
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)

    @property
    def details(self):
        try:
            return json.loads(self.details_json)
        except Exception:
            return {}


class ReconciliationBatch(db.Model):
    """دستهٔ تطبیق واریزی‌های بانکی ادمین با ثبت‌نام‌ها.

    آپلود فایل فقط یک دستهٔ «پیش‌نمایش» می‌سازد و هیچ تغییری روی ثبت‌نام‌ها
    اعمال نمی‌کند؛ نوشتن فلگ‌ها فقط با تأیید صریح ادمین (endpoint apply)
    انجام می‌شود و هیچ پرداختی به‌صورت خودکار تأیید یا رد نمی‌شود.
    """
    __tablename__ = 'reconciliation_batches'

    id = db.Column(db.Integer, primary_key=True)
    filename = db.Column(db.String(200), default='')
    event_id = db.Column(db.Integer, default=0)   # 0 = همه مراسم‌ها
    numbers_json = db.Column(db.Text, nullable=False, default='[]')
    numbers_count = db.Column(db.Integer, nullable=False, default=0)
    # تراکنش‌های ساختاریافتهٔ گزارش بانک (سند/مرجع/پیگیری/نام/مبلغ/تاریخ) + خلاصه
    transactions_json = db.Column(db.Text, default='')
    status = db.Column(db.String(16), nullable=False, default=RECON_PREVIEW)
    created_by_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    applied_at = db.Column(db.DateTime)

    @property
    def event(self):
        """مراسم محدودهٔ تطبیق (بدون relationship — event_id بدون FK تا حذف مراسم/دسته مشکلی نسازد)."""
        if not self.event_id:
            return None
        return db.session.get(Event, self.event_id)


class Setting(db.Model):
    """تنظیمات نمایشی سایت (نام برنامه، متن درباره ما، نام سازنده و …) — قابل ویرایش از پنل."""
    __tablename__ = 'settings'

    key = db.Column(db.String(64), primary_key=True)
    value = db.Column(db.Text, default='')
    updated_at = db.Column(db.DateTime, onupdate=utcnow)


class ScanLog(db.Model):
    """سابقه تمام اسکن‌ها (موفق، استفاده‌شده، نامعتبر و …)."""
    __tablename__ = 'scan_logs'

    id = db.Column(db.Integer, primary_key=True)
    ticket_id = db.Column(db.Integer, db.ForeignKey('tickets.id'))
    token_hash = db.Column(db.String(64), default='', index=True)  # هش توکن ارائه‌شده (بدون ذخیره توکن خام)
    result = db.Column(db.String(20), nullable=False)
    operator_id = db.Column(db.Integer, db.ForeignKey('users.id'))
    event_id = db.Column(db.Integer, db.ForeignKey('events.id'))
    ip = db.Column(db.String(64), default='')
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)

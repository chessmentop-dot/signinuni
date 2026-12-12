"""Flask Application Factory — سامانه ثبت‌نام دانشگاه جهرم."""
import hashlib
import os
import secrets
import datetime as _dt

from flask import Flask, abort, g, request, session
from sqlalchemy import event as sa_event
from sqlalchemy.pool import NullPool

from .models import db, utcnow, User, UserSession
from .helpers import TYPE_LABELS, PAYMENT_LABELS, TICKET_LABELS, jdt, to_tehran


def _load_secret_key(data_dir):
    """کلید امضای کوکی — از env یا فایل ماندگار در data."""
    env_key = os.environ.get('SECRET_KEY')
    if env_key:
        return env_key
    path = os.path.join(data_dir, 'secret_key')
    if os.path.exists(path):
        with open(path) as f:
            key = f.read().strip()
        if key:
            return key
    key = secrets.token_hex(32)
    os.makedirs(data_dir, exist_ok=True)
    with open(path, 'w') as f:
        f.write(key)
    os.chmod(path, 0o600)
    return key


def _ensure_sqlite_columns():
    """مهاجرت سبک و تکرارپذیر برای دیتابیس‌های موجود.

    db.create_all فقط «جدول» جدید می‌سازد و ستون جدید به جدول موجود اضافه
    نمی‌کند؛ پس ستون‌های افزوده‌شده در به‌روزرسانی‌ها اینجا با ALTER TABLE
    (فقط در صورت نبود) اضافه می‌شوند تا دیتابیسِ در حال کار آسیب نبیند.
    """
    needed = {
        'registrations': [
            ('doc_match_status',
             "ALTER TABLE registrations ADD COLUMN doc_match_status VARCHAR(20) NOT NULL DEFAULT ''"),
            ('doc_match_batch_id',
             'ALTER TABLE registrations ADD COLUMN doc_match_batch_id INTEGER'),
            ('doc_match_at',
             'ALTER TABLE registrations ADD COLUMN doc_match_at DATETIME'),
            ('doc_match_detail',
             "ALTER TABLE registrations ADD COLUMN doc_match_detail VARCHAR(500) DEFAULT ''"),
        ],
        'reconciliation_batches': [
            ('transactions_json',
             "ALTER TABLE reconciliation_batches ADD COLUMN transactions_json TEXT DEFAULT ''"),
        ],
    }
    raw = db.engine.raw_connection()
    try:
        cur = raw.cursor()
        for table, columns in needed.items():
            cur.execute(f'PRAGMA table_info({table})')
            existing = {row[1] for row in cur.fetchall()}
            for name, ddl in columns:
                if name not in existing:
                    cur.execute(ddl)
        raw.commit()
    finally:
        raw.close()


def create_app():
    base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    data_dir = os.environ.get('DATA_DIR', os.path.join(base_dir, 'data'))
    upload_dir = os.environ.get('UPLOAD_DIR', os.path.join(base_dir, 'uploads'))
    os.makedirs(data_dir, exist_ok=True)
    os.makedirs(upload_dir, exist_ok=True)
    db_path = os.environ.get('DATABASE_PATH', os.path.join(data_dir, 'signinuni.db'))

    app = Flask(__name__,
                template_folder=os.path.join(base_dir, 'templates'),
                static_folder=os.path.join(base_dir, 'static'))
    app.config.update(
        SECRET_KEY=_load_secret_key(data_dir),
        SQLALCHEMY_DATABASE_URI='sqlite:///' + db_path,
        DATABASE_PATH=db_path,
        SQLALCHEMY_ENGINE_OPTIONS={'poolclass': NullPool},
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        MAX_CONTENT_LENGTH=int(os.environ.get('MAX_CONTENT_LENGTH', str(10 * 1024 * 1024))),
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE='Lax',
        SESSION_COOKIE_SECURE=os.environ.get('COOKIE_SECURE', '0') == '1',
        PERMANENT_SESSION_LIFETIME=_dt.timedelta(hours=int(os.environ.get('SESSION_HOURS', '12'))),
        DATA_DIR=data_dir,
        UPLOAD_DIR=upload_dir,
        PUBLIC_BASE_URL=os.environ.get('PUBLIC_BASE_URL', '').rstrip('/'),
        APP_NAME='سامانه ثبت‌نام دانشگاه جهرم',   # از پنل (تنظیمات سایت) قابل تغییر است
    )

    db.init_app(app)

    from . import models  # noqa: F401
    with app.app_context():
        engine = db.engine

        @sa_event.listens_for(engine, 'connect')
        def _sqlite_pragmas(dbapi_conn, _record):
            cur = dbapi_conn.cursor()
            cur.execute('PRAGMA journal_mode=WAL')
            cur.execute('PRAGMA foreign_keys=ON')
            cur.execute('PRAGMA busy_timeout=5000')
            cur.close()

        db.create_all()
        _ensure_sqlite_columns()

    # ----------------------------------------------------------- CSRF
    @app.before_request
    def csrf_protect():
        if request.method == 'POST':
            token = request.form.get('_csrf') or request.headers.get('X-CSRF-Token', '')
            if not token or token != session.get('_csrf'):
                abort(400, description='درخواست نامعتبر است (توکن امنیتی نادرست).')

    def _ensure_csrf():
        if '_csrf' not in session:
            session['_csrf'] = secrets.token_urlsafe(24)

    # ----------------------------------------------------------- کاربر جاری
    @app.before_request
    def load_current_user():
        g.user = None
        uid = session.get('uid')
        sid = session.get('sid')
        if uid and sid:
            from .helpers import token_hash
            sess = UserSession.query.filter_by(token_hash=token_hash(sid)).first()
            if sess is not None and sess.expires_at > utcnow():
                user = db.session.get(User, uid)
                if user is not None and user.is_active:
                    g.user = user
            else:
                session.clear()
        _ensure_csrf()

    # ----------------------------------------------------------- Jinja
    # متغیرهای عمومی قالب — globals واقعی Jinja تا ماکروهای ایمپورت‌شده هم ببینند
    app.jinja_env.globals.update(
        csrf_token=lambda: session.get('_csrf', ''),
        TYPE_LABELS=TYPE_LABELS,
        PAYMENT_LABELS=PAYMENT_LABELS,
        TICKET_LABELS=TICKET_LABELS,
    )

    @app.context_processor
    def inject_site_settings():
        """تنظیمات نمایشی سایت (نام برنامه، درباره ما، سازنده و …) در همهٔ قالب‌ها."""
        from .helpers import get_settings
        return {'site': get_settings()}

    @app.template_filter('doc_match_label')
    def _doc_match_label(value):
        from .helpers import DOC_MATCH_LABELS
        return DOC_MATCH_LABELS.get(value, '—')

    @app.template_filter('jdt')
    def _jdt(value, fmt='%Y-%m-%d %H:%M'):
        return jdt(value, fmt)

    @app.template_filter('jdate')
    def _jdate(value, fmt='%Y-%m-%d'):
        return jdt(value, fmt)

    @app.template_filter('dtlocal')
    def _dtlocal(value):
        """خروجی datetime-local (میلادی، وقت تهران) برای ورودی‌های مدیریت."""
        if not value:
            return ''
        return to_tehran(value).strftime('%Y-%m-%dT%H:%M')

    # ----------------------------------------------------------- Blueprintها
    from .auth import bp as auth_bp
    from .public import bp as public_bp
    from .api import bp as api_bp
    from .admin import bp as admin_bp
    from .backup import bp as backup_bp
    app.register_blueprint(auth_bp)
    app.register_blueprint(public_bp)
    app.register_blueprint(api_bp)
    app.register_blueprint(admin_bp)
    app.register_blueprint(backup_bp)

    # ----------------------------------------------------------- هدرهای امنیتی
    @app.after_request
    def security_headers(resp):
        resp.headers.setdefault('X-Content-Type-Options', 'nosniff')
        resp.headers.setdefault('X-Frame-Options', 'DENY')
        resp.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
        # دوربین فقط برای خود سایت لازم است (اسکن QR مسئول ورودی)
        resp.headers.setdefault('Permissions-Policy', 'geolocation=(), microphone=(), camera=(self)')
        return resp

    # ----------------------------------------------------------- صفحات خطا
    # نکته: حتماً با render_template رندر شود تا context processorها (مثل site) اعمال شوند؛
    # jinja_env.get_template مستقیم، متغیرهای عمومی قالب را ندارد.
    @app.errorhandler(403)
    def _403(e):
        from flask import render_template
        try:
            return render_template('errors/403.html'), 403
        except Exception:
            return 'دسترسی غیرمجاز است.', 403

    @app.errorhandler(404)
    def _404(e):
        from flask import render_template
        try:
            return render_template('errors/404.html'), 404
        except Exception:
            return 'صفحه پیدا نشد.', 404

    @app.errorhandler(400)
    def _400(e):
        from flask import render_template
        try:
            return render_template('errors/400.html', message=getattr(e, 'description', '')), 400
        except Exception:
            return 'درخواست نامعتبر است.', 400

    @app.errorhandler(413)
    def _413(e):
        from flask import render_template
        return render_template('errors/400.html', message='حجم فایل ارسالی بیش از حد مجاز است.'), 413

    @app.errorhandler(500)
    def _500(e):
        db.session.rollback()
        from flask import render_template
        try:
            return render_template('errors/500.html'), 500
        except Exception:
            return 'خطای داخلی سامانه.', 500

    @app.route('/health')
    def health():
        from flask import jsonify
        return jsonify(status='ok')

    return app

"""احراز هویت مبتنی بر نشست سمت سرور + نقش‌ها."""
import secrets
from datetime import timedelta
from functools import wraps

from flask import (Blueprint, current_app, g, redirect, render_template,
                   request, session, url_for, jsonify)

from .models import db, User, UserSession, utcnow, ROLE_ADMIN, ROLE_OPERATOR, ROLE_SUPER_ADMIN
from .helpers import log_action, rate_limiter, token_hash

bp = Blueprint('auth', __name__)

ADMIN_ROLES = (ROLE_SUPER_ADMIN, ROLE_ADMIN)
SCAN_ROLES = (ROLE_SUPER_ADMIN, ROLE_ADMIN, ROLE_OPERATOR)


def roles_required(*roles):
    """دکوراتور نقش‌ها — مسیرهای API پاسخ JSON می‌دهند و بقیه ریدایرکت/صفحه خطا."""
    def deco(view):
        @wraps(view)
        def wrapper(*args, **kwargs):
            if g.user is None:
                if request.path.startswith('/api'):
                    return jsonify(ok=False, error='ابتدا وارد سامانه شوید.'), 401
                return redirect(url_for('auth.login', next=request.path))
            if g.user.role not in roles:
                if request.path.startswith('/api'):
                    return jsonify(ok=False, error='دسترسی غیرمجاز است.'), 403
                return render_template('errors/403.html'), 403
            return view(*args, **kwargs)
        return wrapper
    return deco


def admin_required(view):
    return roles_required(*ADMIN_ROLES)(view)


def scan_required(view):
    return roles_required(*SCAN_ROLES)(view)


def _client_ip():
    return (request.headers.get('X-Forwarded-For', '').split(',')[0].strip()
            or request.remote_addr or '')


@bp.route('/login', methods=['GET', 'POST'])
def login():
    if g.user is not None:
        return redirect(url_for('admin.dashboard'))

    if request.method == 'POST':
        ip = _client_ip()
        if not rate_limiter.allow(f'login:{ip}', limit=10, window_s=300):
            return render_template('login.html',
                                   error='تلاش‌های ناموفق زیاد است؛ چند دقیقه بعد دوباره امتحان کنید.'), 429

        username = (request.form.get('username') or '').strip().lower()
        password = request.form.get('password') or ''
        user = User.query.filter_by(username=username).first()

        if user is None or not user.is_active or not user.check_password(password):
            return render_template('login.html',
                                   error='نام کاربری یا گذرواژه نادرست است.'), 401

        # پاک‌سازی نشست‌های منقضی (نگهداری سبک)
        UserSession.query.filter(UserSession.expires_at < utcnow()).delete()

        hours = int(current_app.config['PERMANENT_SESSION_LIFETIME'].total_seconds() // 3600)
        raw = secrets.token_urlsafe(32)
        sess = UserSession(
            token_hash=token_hash(raw),
            user_id=user.id,
            ip=ip,
            user_agent=(request.user_agent.string or '')[:250],
            created_at=utcnow(),
            expires_at=utcnow() + timedelta(hours=hours),
        )
        db.session.add(sess)
        db.session.commit()

        session.clear()
        session['uid'] = user.id
        session['sid'] = raw
        session.permanent = True
        log_action('login', entity_type='user', entity_id=user.id)
        db.session.commit()

        next_url = request.args.get('next') or ''
        if next_url.startswith('/') and not next_url.startswith('//'):
            return redirect(next_url)
        return redirect(url_for('admin.dashboard'))

    return render_template('login.html')


@bp.route('/logout', methods=['POST'])
def logout():
    sid = session.get('sid')
    if sid and g.user is not None:
        UserSession.query.filter_by(token_hash=token_hash(sid)).delete()
        log_action('logout', entity_type='user', entity_id=g.user.id)
        db.session.commit()
    session.clear()
    return redirect(url_for('auth.login'))


@bp.route('/setup', methods=['GET', 'POST'])
def setup():
    """ساخت اولین مدیر ارشد — فقط وقتی هیچ کاربری وجود ندارد."""
    if User.query.count() > 0:
        return redirect(url_for('auth.login'))

    if request.method == 'POST':
        username = (request.form.get('username') or '').strip().lower()
        name = (request.form.get('name') or '').strip()
        password = request.form.get('password') or ''
        password2 = request.form.get('password2') or ''

        errors = []
        import re as _re
        if not _re.match(r'^[a-zA-Z0-9_]{3,32}$', username):
            errors.append('نام کاربری باید ۳ تا ۳۲ کاراکتر انگلیسی، رقم یا زیرخط باشد.')
        if not name or len(name) > 120:
            errors.append('نام کامل را وارد کنید.')
        if len(password) < 8:
            errors.append('گذرواژه باید حداقل ۸ کاراکتر باشد.')
        if password != password2:
            errors.append('تکرار گذرواژه مطابقت ندارد.')

        if not errors and User.query.filter_by(username=username).first() is not None:
            errors.append('این نام کاربری قبلاً استفاده شده است.')

        if errors:
            return render_template('setup.html', errors=errors), 400

        user = User(username=username, name=name, role=ROLE_SUPER_ADMIN, is_active=True)
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
        log_action('setup', entity_type='user', entity_id=user.id,
                   details={'username': username})
        db.session.commit()
        return render_template('setup.html', done=True, username=username)

    return render_template('setup.html')

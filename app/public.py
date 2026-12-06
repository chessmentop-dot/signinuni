"""مسیرهای عمومی: صفحه اصلی، ثبت‌نام، وضعیت، بلیت و صفحه اسکن."""
import io

import qrcode
from flask import (Blueprint, abort, current_app, flash, g, jsonify,
                   redirect, render_template, request, send_from_directory,
                   url_for)

from .auth import SCAN_ROLES, scan_required
from .helpers import (rate_limiter, save_upload, validate_submission,
                      gen_access_token, gen_registration_code, log_action)
from .models import (db, Event, Form, Registration, Ticket, UserSession, utcnow,
                     PAYMENT_APPROVED, PAYMENT_PENDING)

bp = Blueprint('public', __name__)


@bp.route('/')
def home():
    events = Event.query.filter_by(is_active=True).order_by(Event.created_at.desc()).all()
    return render_template('home.html', events=events)


@bp.route('/about')
def about():
    """صفحه درباره ما — نام برنامه، متن درباره و نام سازنده (از تنظیمات پنل)."""
    from .helpers import get_settings
    return render_template('about.html', s=get_settings())


@bp.route('/e/<int:eid>')
def event_page(eid):
    event = Event.query.get_or_404(eid)
    form = event.active_form
    return render_template('event.html', event=event, form=form)


def _registration_open(event, form):
    """بررسی کامل شرایط ثبت‌نام؛ خروجی: (باز است؟، دلیل بسته بودن)"""
    reason = event.closed_reason()
    if reason:
        return False, reason
    if form is None:
        return False, 'فرم ثبت‌نام این مراسم هنوز فعال نشده است.'
    if form.deadline and utcnow() > form.deadline:
        return False, 'مهلت ثبت‌نام این فرم به پایان رسیده است.'
    return True, None


@bp.route('/e/<int:eid>/register', methods=['GET', 'POST'])
def register(eid):
    event = Event.query.get_or_404(eid)
    form = event.active_form

    open_now, reason = _registration_open(event, form)
    if not open_now:
        flash(reason or 'ثبت‌نام این مراسم در دسترس نیست.', 'error')
        return redirect(url_for('public.event_page', eid=event.id))

    if request.method == 'POST':
        ip = (request.headers.get('X-Forwarded-For', '').split(',')[0].strip()
              or request.remote_addr or '')
        if not rate_limiter.allow(f'reg:{ip}', limit=20, window_s=3600):
            flash('تعداد درخواست‌های ثبت‌نام از این نشانی بیش از حد مجاز است.', 'error')
            return render_template('form_fill.html', event=event, form=form,
                                   values={}, errors={}), 429

        answers, errors, payment_ref, mobile, display_name, search_text = \
            validate_submission(form, request.form, request.files)

        # کنترل تکراری‌بودن شماره سند پرداخت (در صورت فعال بودن توسط مدیر)
        if payment_ref and not form.allow_duplicate_payment_ref:
            dup = Registration.query.filter(
                Registration.event_id == event.id,
                Registration.is_cancelled.is_(False),
                Registration.payment_ref == payment_ref,
                Registration.payment_status.in_([PAYMENT_PENDING, PAYMENT_APPROVED]),
            ).first()
            if dup is not None:
                errors['__all__'] = ('این شماره سند پرداخت قبلاً در همین مراسم ثبت شده است. '
                                     'در صورت اشتباه، با پشتیبانی تماس بگیرید.')

        # کنترل ثبت‌نام تکراری بر اساس شماره موبایل (در صورت فعال بودن توسط مدیر)
        if mobile and form.prevent_duplicate_mobile:
            dup = Registration.query.filter(
                Registration.event_id == event.id,
                Registration.is_cancelled.is_(False),
                Registration.participant_mobile == mobile,
            ).first()
            if dup is not None:
                errors['__all__'] = 'با این شماره موبایل قبلاً در این مراسم ثبت‌نام شده است.'

        if errors:
            return render_template('form_fill.html', event=event, form=form,
                                   values=answers, errors=errors), 400

        reg = Registration(
            code=gen_registration_code(),
            access_token=gen_access_token(),
            event_id=event.id,
            form_id=form.id,
            form_version=form.version,
            answers_json=__import__('json').dumps(answers, ensure_ascii=False),
            search_text=search_text[:5000],
            display_name=display_name,
            participant_mobile=mobile,
            payment_ref=payment_ref,
            payment_status=PAYMENT_PENDING,
            created_ip=ip,
        )
        # تضمین یکتایی کد پیگیری
        for _ in range(5):
            existing = Registration.query.filter_by(code=reg.code).first()
            if existing is None:
                break
            reg.code = gen_registration_code()

        db.session.add(reg)
        db.session.flush()
        log_action('registration_create', entity_type='registration', entity_id=reg.id,
                   details={'code': reg.code})
        db.session.commit()
        return render_template('success.html', reg=reg, form=form)

    return render_template('form_fill.html', event=event, form=form,
                           values={}, errors={})


@bp.route('/status/<access_token>')
def status_page(access_token):
    reg = Registration.query.filter_by(access_token=access_token).first_or_404()
    return render_template('status.html', reg=reg)


@bp.route('/lookup', methods=['GET', 'POST'])
def lookup():
    if request.method == 'POST':
        code = (request.form.get('code') or '').strip().upper()
        mobile = (request.form.get('mobile') or '').strip()
        reg = None
        if code:
            reg = Registration.query.filter_by(code=code).first()
            if reg is not None and reg.participant_mobile != mobile:
                reg = None
        if reg is None:
            return render_template('lookup.html',
                                   error='ثبت‌نامی با این کد پیگیری و شماره موبایل پیدا نشد.'), 404
        return redirect(url_for('public.status_page', access_token=reg.access_token))
    return render_template('lookup.html')


@bp.route('/t/<access_token>')
def ticket_page(access_token):
    reg = Registration.query.filter_by(access_token=access_token).first_or_404()
    ticket = reg.ticket
    if ticket is None or reg.is_cancelled:
        flash('بلیتی برای این ثبت‌نام صادر نشده است.', 'warn')
        return redirect(url_for('public.status_page', access_token=access_token))
    return render_template('ticket.html', reg=reg, ticket=ticket)


@bp.route('/qr/<access_token>.png')
def qr_png(access_token):
    reg = Registration.query.filter_by(access_token=access_token).first_or_404()
    ticket = reg.ticket
    if ticket is None or reg.is_cancelled or ticket.status == 'cancelled':
        abort(404)

    base = current_app.config['PUBLIC_BASE_URL'] or request.url_root.rstrip('/')
    scan_url = f"{base}/s/{ticket.token}"

    qr = qrcode.QRCode(
        version=None,
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=10,
        border=2,
    )
    qr.add_data(scan_url)
    qr.make(fit=True)
    img = qr.make_image(fill_color='black', back_color='white')

    buf = io.BytesIO()
    img.save(buf, format='PNG')
    buf.seek(0)
    from flask import send_file
    resp = send_file(buf, mimetype='image/png', download_name=f"{reg.code}.png")
    resp.headers['Cache-Control'] = 'no-store'
    return resp


@bp.route('/s/<token>')
def scan_entry(token):
    """مقصد داخل QR — برای مسئول ورودی صفحه اسکن، برای بقیه صفحه ورود."""
    if g.user is not None and g.user.role in SCAN_ROLES:
        return redirect(url_for('public.scan_page', token=token))
    return redirect(url_for('auth.login', next=request.full_path))


@bp.route('/scan')
@scan_required
def scan_page():
    events = Event.query.filter_by(is_active=True).order_by(Event.title).all()
    return render_template('scan.html', events=events,
                           initial_token=request.args.get('token', ''))


@bp.route('/uploads/<name>')
def uploads(name):
    from re import fullmatch
    if not fullmatch(r'[0-9a-f]{32}\.(png|jpg|jpeg|webp|pdf)', name):
        abort(404)
    return send_from_directory(current_app.config['UPLOAD_DIR'], name)

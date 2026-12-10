"""پنل مدیریت: داشبورد، مراسم‌ها، فرم‌ساز، ثبت‌نام‌ها، پرداخت‌ها، بلیت‌ها، کاربران و سوابق."""
import csv
import io
import json
import secrets
import zipfile
from collections import Counter
from datetime import timedelta

import openpyxl
from flask import (Blueprint, Response, current_app, flash, g, jsonify,
                   redirect, render_template, request, url_for)
from sqlalchemy import or_
from sqlalchemy.exc import IntegrityError

from .auth import ADMIN_ROLES, admin_required, roles_required
from .helpers import (ACTION_LABELS, DOC_MATCH_LABELS, PAYMENT_LABELS,
                      SETTING_DEFAULTS, TICKET_LABELS, gen_ticket_token, jdt,
                      log_action, normalize_doc_number, parse_dt_local,
                      save_upload, ticket_code_from_id, to_tehran,
                      validate_fields_structure, validate_submission)
from .models import (db, AuditLog, Event, Form, Registration, ReconciliationBatch,
                     ScanLog, Setting, Ticket, User, UserSession, utcnow,
                     DOC_MATCH_LIKELY, DOC_MATCH_MISMATCH, DOC_MATCH_NODOC,
                     DOC_MATCH_NONE, DOC_MATCH_OK, DOC_MATCH_SUSPICIOUS,
                     PAYMENT_APPROVED, PAYMENT_PENDING, PAYMENT_REJECTED,
                     RECON_APPLIED, RECON_PREVIEW, TICKET_CANCELLED,
                     TICKET_ISSUED, TICKET_USED, ROLE_ADMIN, ROLE_OPERATOR,
                     ROLE_SUPER_ADMIN)
from . import recon as recon_engine

bp = Blueprint('admin', __name__, url_prefix='/admin')

PER_PAGE = 50


# ================================================================== داشبورد
@bp.route('/')
@admin_required
def dashboard():
    base = Registration.query.filter_by(is_cancelled=False)
    total_regs = base.count()
    approved = base.filter_by(payment_status=PAYMENT_APPROVED).count()
    pending = base.filter_by(payment_status=PAYMENT_PENDING).count()
    rejected = base.filter_by(payment_status=PAYMENT_REJECTED).count()
    cancelled = Registration.query.filter_by(is_cancelled=True).count()

    tickets_issued = Ticket.query.filter(Ticket.status.in_([TICKET_ISSUED, TICKET_USED])).count()
    used = Ticket.query.filter_by(status=TICKET_USED).count()

    remaining = 0
    events_all = Event.query.order_by(Event.created_at.desc()).all()
    for ev in events_all:
        if ev.capacity:
            remaining += max(0, ev.capacity - ev.used_count)

    # نمودارها
    per_event = [{'label': ev.title[:30], 'count': ev.reg_count} for ev in events_all[:10]]
    payment_pie = [{'label': PAYMENT_LABELS['approved'], 'count': approved},
                   {'label': PAYMENT_LABELS['pending'], 'count': pending},
                   {'label': PAYMENT_LABELS['rejected'], 'count': rejected}]

    start = utcnow() - timedelta(days=13)
    counter = Counter()
    for t in Ticket.query.filter(Ticket.status == TICKET_USED, Ticket.used_at >= start).all():
        counter[jdt(to_tehran(t.used_at), '%Y-%m-%d')] += 1
    import jdatetime
    checkin_series = []
    for i in range(13, -1, -1):
        g_date = (utcnow() - timedelta(days=i)).date()
        j_date = jdatetime.date.fromgregorian(date=g_date).strftime('%Y-%m-%d')
        checkin_series.append({'label': j_date, 'count': counter.get(j_date, 0)})

    recent_regs = (Registration.query.filter_by(is_cancelled=False)
                   .order_by(Registration.created_at.desc()).limit(8).all())

    return render_template(
        'admin/dashboard.html',
        cards={'total_regs': total_regs, 'approved': approved, 'pending': pending,
               'rejected': rejected, 'tickets_issued': tickets_issued,
               'used': used, 'remaining': remaining, 'cancelled': cancelled},
        per_event=per_event, payment_pie=payment_pie, checkin_series=checkin_series,
        recent_regs=recent_regs,
    )


# ================================================================== مراسم‌ها
@bp.route('/events')
@admin_required
def events():
    events_all = Event.query.order_by(Event.created_at.desc()).all()
    return render_template('admin/events.html', events=events_all)


def _save_event_image():
    fs = request.files.get('image')
    if fs is not None and getattr(fs, 'filename', ''):
        return save_upload(fs)
    return None


@bp.route('/events/new', methods=['GET', 'POST'])
@admin_required
def event_new():
    if request.method == 'POST':
        title = (request.form.get('title') or '').strip()
        if not title:
            flash('عنوان مراسم الزامی است.', 'error')
            return render_template('admin/event_edit.html', event=None), 400

        ev = Event(
            title=title,
            description=(request.form.get('description') or '').strip(),
            location=(request.form.get('location') or '').strip(),
            event_date=parse_dt_local(request.form.get('event_date')),
            capacity=int(request.form['capacity']) if (request.form.get('capacity') or '').strip().isdigit() else None,
            reg_starts_at=parse_dt_local(request.form.get('reg_starts_at')),
            reg_ends_at=parse_dt_local(request.form.get('reg_ends_at')),
            is_active=bool(request.form.get('is_active')),
            created_by_id=g.user.id,
        )
        img = _save_event_image()
        if img:
            ev.image_path = img
        db.session.add(ev)
        db.session.flush()
        log_action('event_create', entity_type='event', entity_id=ev.id,
                   details={'title': title})
        db.session.commit()
        flash('مراسم با موفقیت ایجاد شد. حالا فرم ثبت‌نام آن را بسازید.', 'success')
        return redirect(url_for('admin.form_builder', eid=ev.id))

    return render_template('admin/event_edit.html', event=None)


@bp.route('/events/<int:eid>/edit', methods=['GET', 'POST'])
@admin_required
def event_edit(eid):
    ev = Event.query.get_or_404(eid)
    if request.method == 'POST':
        title = (request.form.get('title') or '').strip()
        if not title:
            flash('عنوان مراسم الزامی است.', 'error')
            return render_template('admin/event_edit.html', event=ev), 400
        ev.title = title
        ev.description = (request.form.get('description') or '').strip()
        ev.location = (request.form.get('location') or '').strip()
        ev.event_date = parse_dt_local(request.form.get('event_date'))
        ev.capacity = int(request.form['capacity']) if (request.form.get('capacity') or '').strip().isdigit() else None
        ev.reg_starts_at = parse_dt_local(request.form.get('reg_starts_at'))
        ev.reg_ends_at = parse_dt_local(request.form.get('reg_ends_at'))
        ev.is_active = bool(request.form.get('is_active'))
        img = _save_event_image()
        if img:
            ev.image_path = img
        log_action('event_update', entity_type='event', entity_id=ev.id,
                   details={'title': title})
        db.session.commit()
        flash('تغییرات مراسم ذخیره شد.', 'success')
        return redirect(url_for('admin.events'))

    return render_template('admin/event_edit.html', event=ev)


@bp.route('/events/<int:eid>/toggle', methods=['POST'])
@admin_required
def event_toggle(eid):
    ev = Event.query.get_or_404(eid)
    ev.is_active = not ev.is_active
    log_action('event_toggle', entity_type='event', entity_id=ev.id,
               details={'is_active': ev.is_active})
    db.session.commit()
    flash(f'مراسم «{ev.title}» {"فعال" if ev.is_active else "غیرفعال"} شد.', 'success')
    return redirect(url_for('admin.events'))


@bp.route('/events/<int:eid>/delete', methods=['POST'])
@admin_required
def event_delete(eid):
    ev = Event.query.get_or_404(eid)
    if ev.reg_count > 0 or ev.forms.count() > 0:
        flash('مراسمی که ثبت‌نام یا فرم دارد قابل حذف نیست؛ آن را غیرفعال کنید.', 'error')
        return redirect(url_for('admin.events'))
    log_action('event_delete', entity_type='event', entity_id=ev.id,
               details={'title': ev.title})
    db.session.delete(ev)
    db.session.commit()
    flash('مراسم حذف شد.', 'success')
    return redirect(url_for('admin.events'))


# ================================================================== فرم‌ساز
@bp.route('/events/<int:eid>/form')
@admin_required
def form_builder(eid):
    ev = Event.query.get_or_404(eid)
    form = ev.active_form
    fields = form.fields if form is not None else []
    data = {
        'title': form.title if form else f'فرم ثبت‌نام {ev.title}',
        'description': form.description if form else '',
        'success_message': form.success_message if form else 'ثبت‌نام شما با موفقیت انجام شد.',
        'deadline': form.deadline.strftime('%Y-%m-%dT%H:%M') if (form and form.deadline) else '',
        'allow_duplicate_payment_ref': bool(form.allow_duplicate_payment_ref) if form else False,
        'prevent_duplicate_mobile': bool(form.prevent_duplicate_mobile) if form else False,
        'fields': fields,
        'version': form.version if form else 0,
        'image_path': form.image_path if form else '',
        'registrations_count': form.registrations.count() if form else 0,
    }
    return render_template('admin/form_builder.html', event=ev, form=form, data=data)


@bp.route('/events/<int:eid>/form/save', methods=['POST'])
@admin_required
def form_save(eid):
    ev = Event.query.get_or_404(eid)
    data = request.get_json(silent=True) or {}

    title = str(data.get('title') or '').strip()
    if not title:
        return jsonify(ok=False, error='عنوان فرم الزامی است.'), 400

    cleaned, err = validate_fields_structure(data.get('fields') or [])
    if err:
        return jsonify(ok=False, error=err), 400

    deadline = parse_dt_local(str(data.get('deadline') or ''))

    active = ev.active_form
    regs_count = active.registrations.count() if active is not None else 0

    if active is None:
        form = Form(
            event_id=ev.id, version=1, title=title,
            description=str(data.get('description') or ''),
            success_message=str(data.get('success_message') or 'ثبت‌نام شما با موفقیت انجام شد.'),
            deadline=deadline,
            allow_duplicate_payment_ref=bool(data.get('allow_duplicate_payment_ref')),
            prevent_duplicate_mobile=bool(data.get('prevent_duplicate_mobile')),
            fields_json=json.dumps(cleaned, ensure_ascii=False),
            is_active=True,
            created_by_id=g.user.id,
        )
        db.session.add(form)
        version = 1
    elif regs_count > 0:
        # نسخه‌بندی: فرم قبلی دست‌نخورده می‌ماند تا اطلاعات ثبت‌نام‌های قبلی سالم بمانند
        active.is_active = False
        form = Form(
            event_id=ev.id, version=active.version + 1, title=title,
            description=str(data.get('description') or ''),
            success_message=str(data.get('success_message') or 'ثبت‌نام شما با موفقیت انجام شد.'),
            deadline=deadline,
            allow_duplicate_payment_ref=bool(data.get('allow_duplicate_payment_ref')),
            prevent_duplicate_mobile=bool(data.get('prevent_duplicate_mobile')),
            fields_json=json.dumps(cleaned, ensure_ascii=False),
            is_active=True,
            created_by_id=g.user.id,
        )
        db.session.add(form)
        version = form.version
    else:
        form = active
        form.title = title
        form.description = str(data.get('description') or '')
        form.success_message = str(data.get('success_message') or 'ثبت‌نام شما با موفقیت انجام شد.')
        form.deadline = deadline
        form.allow_duplicate_payment_ref = bool(data.get('allow_duplicate_payment_ref'))
        form.prevent_duplicate_mobile = bool(data.get('prevent_duplicate_mobile'))
        form.fields_json = json.dumps(cleaned, ensure_ascii=False)
        version = form.version

    db.session.flush()
    log_action('form_save', entity_type='form', entity_id=form.id,
               details={'event_id': ev.id, 'version': version,
                        'new_version_created': regs_count > 0})
    db.session.commit()
    return jsonify(ok=True, version=version, form_id=form.id,
                   message=f'فرم نسخه {version} ذخیره شد.')


@bp.route('/events/<int:eid>/form/image', methods=['POST'])
@admin_required
def form_image(eid):
    ev = Event.query.get_or_404(eid)
    form = ev.active_form
    if form is None:
        return jsonify(ok=False, error='ابتدا فرم را ذخیره کنید.'), 400
    fs = request.files.get('image')
    if fs is None or not getattr(fs, 'filename', ''):
        return jsonify(ok=False, error='فایلی انتخاب نشده است.'), 400
    name = save_upload(fs)
    if name is None:
        return jsonify(ok=False, error='فرمت فایل مجاز نیست (PNG، JPG، WEBP، PDF).'), 400
    form.image_path = name
    log_action('form_image', entity_type='form', entity_id=form.id)
    db.session.commit()
    return jsonify(ok=True, image_path=name)


# ================================================================== ثبت‌نام‌ها
def _registrations_query():
    q = Registration.query
    event_id = request.args.get('event_id', type=int)
    if event_id:
        q = q.filter(Registration.event_id == event_id)
    qs = (request.args.get('q') or '').strip()
    if qs:
        like = f'%{qs}%'
        q = q.filter(or_(
            Registration.code.ilike(like),
            Registration.payment_ref.ilike(like),
            Registration.display_name.ilike(like),
            Registration.participant_mobile.ilike(like),
            Registration.search_text.ilike(like),
        ))
    ps = request.args.get('payment_status', default='all')
    if ps in (PAYMENT_PENDING, PAYMENT_APPROVED, PAYMENT_REJECTED):
        q = q.filter(Registration.payment_status == ps)
    dm = request.args.get('doc_match', default='all')
    if dm == 'none':
        q = q.filter(Registration.doc_match_status == DOC_MATCH_NONE)
    elif dm in (DOC_MATCH_OK, DOC_MATCH_MISMATCH, DOC_MATCH_NODOC):
        q = q.filter(Registration.doc_match_status == dm)
    ts = request.args.get('ticket_status', default='all')
    if ts == 'none':
        q = q.outerjoin(Ticket, Ticket.registration_id == Registration.id).filter(Ticket.id.is_(None))
    elif ts in (TICKET_ISSUED, TICKET_USED, TICKET_CANCELLED):
        q = q.join(Ticket, Ticket.registration_id == Registration.id).filter(Ticket.status == ts)
    cancelled = request.args.get('cancelled', default='all')
    if cancelled == '0':
        q = q.filter(Registration.is_cancelled.is_(False))
    elif cancelled == '1':
        q = q.filter(Registration.is_cancelled.is_(True))
    return q


def _registration_sort(q):
    sort_map = {
        'created_at': Registration.created_at,
        'name': Registration.display_name,
        'ref': Registration.payment_ref,
        'code': Registration.code,
    }
    col = sort_map.get(request.args.get('sort', default='created_at'), Registration.created_at)
    direction = request.args.get('dir', default='desc')
    return q.order_by(col.desc() if direction != 'asc' else col.asc())


@bp.route('/registrations')
@admin_required
def registrations():
    q = _registrations_query()
    q = _registration_sort(q)
    page = request.args.get('page', type=int, default=1)
    pagination = q.paginate(page=page, per_page=PER_PAGE, error_out=False)
    events_all = Event.query.order_by(Event.created_at.desc()).all()
    args = {k: v for k, v in request.args.items() if k != 'page'}
    args_nosort = {k: v for k, v in args.items() if k not in ('sort', 'dir')}
    return render_template('admin/registrations.html',
                           pagination=pagination, events=events_all, args=args,
                           args_nosort=args_nosort)


@bp.route('/registrations/export.csv')
@admin_required
def registrations_export():
    def csv_safe(value):
        """ضد CSV Injection (OWASP): مقادیر کنترل‌شده توسط کاربر که با = + - @
        شروع می‌شوند پیشوند '' می‌گیرند تا در اکسل به‌صورت فرمول اجرا نشوند."""
        s = '' if value is None else str(value)
        return "'" + s if s[:1] in ('=', '+', '-', '@') else s

    regs = _registration_sort(_registrations_query()).limit(10000).all()
    si = io.StringIO()
    writer = csv.writer(si)
    writer.writerow(['کد پیگیری', 'نام', 'موبایل', 'شماره سند پرداخت', 'تطبیق سند',
                     'جزئیات تطبیق', 'وضعیت پرداخت', 'توضیح بررسی', 'وضعیت بلیت',
                     'کد بلیت', 'تاریخ ثبت'])
    field_keys = []
    field_labels = {}
    for reg in regs:
        for f in reg.form.fields:
            if f['key'] not in field_labels:
                field_keys.append(f['key'])
                field_labels[f['key']] = f['label']
    writer.writerow([field_labels[k] for k in field_keys])
    for reg in regs:
        t = reg.ticket
        writer.writerow([
            reg.code, csv_safe(reg.display_name), csv_safe(reg.participant_mobile),
            csv_safe(reg.payment_ref),
            DOC_MATCH_LABELS.get(reg.doc_match_status, '—'),
            csv_safe((reg.doc_match_detail or '').replace('\n', ' ')[:500]),
            PAYMENT_LABELS.get(reg.payment_status, reg.payment_status),
            csv_safe(reg.payment_note),
            TICKET_LABELS.get(t.status, '—') if t else '—',
            t.code if t else '—',
            jdt(reg.created_at),
        ] + [csv_safe(str(reg.answers.get(k, '')) if not isinstance(reg.answers.get(k), list)
                      else '، '.join(reg.answers.get(k))) for k in field_keys])
    log_action('export', entity_type='event',
               entity_id=request.args.get('event_id', type=int),
               details={'count': len(regs)})
    db.session.commit()
    out = '\ufeff' + si.getvalue()  # BOM برای باز شدن درست در اکسل
    return Response(out, mimetype='text/csv; charset=utf-8',
                    headers={'Content-Disposition': 'attachment; filename=registrations.csv'})


@bp.route('/registrations/print')
@admin_required
def registrations_print():
    regs = _registration_sort(_registrations_query()).limit(2000).all()
    return render_template('admin/print_list.html', regs=regs)


@bp.route('/registrations/new', methods=['GET', 'POST'])
@admin_required
def registration_manual():
    event_id = request.args.get('event_id', request.form.get('event_id'), type=int)
    ev = Event.query.get_or_404(event_id) if event_id else None
    if ev is None:
        events_all = Event.query.filter_by(is_active=True).all()
        return render_template('admin/manual_register.html', event=None, form=None,
                               events=events_all, values={}, errors={})
    form = ev.active_form
    if form is None:
        flash('این مراسم هنوز فرم فعال ندارد.', 'error')
        return redirect(url_for('admin.events'))

    if request.method == 'POST':
        answers, errors, payment_ref, mobile, display_name, search_text = \
            validate_submission(form, request.form, request.files)
        if errors:
            return render_template('admin/manual_register.html', event=ev, form=form,
                                   events=[], values=answers, errors=errors), 400
        reg = Registration(
            code=gen_registration_code_pub(),
            access_token=gen_access_token_pub(),
            event_id=ev.id, form_id=form.id, form_version=form.version,
            answers_json=json.dumps(answers, ensure_ascii=False),
            search_text=search_text[:5000],
            display_name=display_name, participant_mobile=mobile,
            payment_ref=payment_ref, payment_status=PAYMENT_PENDING,
            created_ip=request.remote_addr or '',
        )
        db.session.add(reg)
        db.session.flush()
        log_action('manual_register', entity_type='registration', entity_id=reg.id,
                   details={'code': reg.code, 'event_id': ev.id})
        db.session.commit()
        flash(f'ثبت‌نام دستی با کد {reg.code} انجام شد.', 'success')
        return redirect(url_for('admin.registration_detail', rid=reg.id))

    return render_template('admin/manual_register.html', event=ev, form=form,
                           events=[], values={}, errors={})


def gen_registration_code_pub():
    from .helpers import gen_registration_code
    code = gen_registration_code()
    while Registration.query.filter_by(code=code).first() is not None:
        code = gen_registration_code()
    return code


def gen_access_token_pub():
    from .helpers import gen_access_token
    token = gen_access_token()
    while Registration.query.filter_by(access_token=token).first() is not None:
        token = gen_access_token()
    return token


@bp.route('/registrations/<int:rid>')
@admin_required
def registration_detail(rid):
    reg = Registration.query.get_or_404(rid)
    fields = reg.form.fields
    answers = []
    for f in fields:
        if not f.get('active', True):
            continue
        val = reg.answers.get(f['key'], '')
        if isinstance(val, list):
            val = '، '.join(str(v) for v in val)
        answers.append({'label': f['label'], 'type': f['type'],
                        'value': val or '—',
                        'file': (f['type'] == 'file' and bool(val))})
    ticket_ids = [reg.ticket.id] if reg.ticket else [0]
    history = (AuditLog.query.filter(
        or_(
            db.and_(AuditLog.entity_type == 'registration', AuditLog.entity_id == reg.id),
            db.and_(AuditLog.entity_type == 'ticket', AuditLog.entity_id.in_(ticket_ids)),
        )).order_by(AuditLog.created_at.desc()).limit(60).all())
    return render_template('admin/registration_detail.html', reg=reg, answers=answers,
                           history=history)


@bp.route('/registrations/<int:rid>/edit', methods=['GET', 'POST'])
@admin_required
def registration_edit(rid):
    reg = Registration.query.get_or_404(rid)
    form = reg.form

    if request.method == 'POST':
        answers, errors, payment_ref, mobile, display_name, search_text = \
            validate_submission(form, request.form, request.files)
        if payment_ref and not form.allow_duplicate_payment_ref:
            dup = Registration.query.filter(
                Registration.event_id == reg.event_id,
                Registration.is_cancelled.is_(False),
                Registration.payment_ref == payment_ref,
                Registration.id != reg.id,
                Registration.payment_status.in_([PAYMENT_PENDING, PAYMENT_APPROVED]),
            ).first()
            if dup is not None:
                errors['__all__'] = 'این شماره سند پرداخت برای ثبت‌نام دیگری در همین مراسم ثبت شده است.'
        if errors:
            return render_template('admin/registration_edit.html', reg=reg, form=form,
                                   values=answers, errors=errors), 400
        reg.answers_json = json.dumps(answers, ensure_ascii=False)
        reg.search_text = search_text[:5000]
        reg.payment_ref = payment_ref
        reg.participant_mobile = mobile
        reg.display_name = display_name
        log_action('registration_edit', entity_type='registration', entity_id=reg.id,
                   details={'code': reg.code})
        db.session.commit()
        flash('اطلاعات ثبت‌نام به‌روزرسانی شد.', 'success')
        return redirect(url_for('admin.registration_detail', rid=reg.id))

    return render_template('admin/registration_edit.html', reg=reg, form=form,
                           values=reg.answers, errors={})


def _apply_payment_review(reg, decision, note):
    """منطق مشترک تأیید/رد پرداخت — هم برای فرم جزئیات و هم برای دکمه‌های سریع.

    هیچ تغییری خودکار اعمال نمی‌شود؛ این تابع فقط با فراخوانی صریح ادمین
    (پست فرم یا fetch پس از تأیید در مودال) اجرا می‌شود.
    خروجی: (ok, پیام, دستهٔ پیام)
    """
    note = (note or '').strip()[:500]

    if reg.is_cancelled:
        return False, 'این ثبت‌نام لغو شده است و امکان تغییر وضعیت پرداخت ندارد.', 'error'

    if decision == 'approve':
        if reg.ticket is not None and reg.payment_status == PAYMENT_APPROVED:
            return False, 'پرداخت این ثبت‌نام قبلاً تأیید شده است.', 'warn'

        reg.payment_status = PAYMENT_APPROVED
        reg.payment_note = note
        reg.reviewed_by_id = g.user.id
        reg.reviewed_at = utcnow()

        # صدور بلیت — فقط یک بلیت برای هر ثبت‌نام (محدودیت یکتا در دیتابیس)
        if reg.ticket is None:
            ticket = Ticket(
                registration_id=reg.id, event_id=reg.event_id,
                token=gen_ticket_token(), status=TICKET_ISSUED, issued_at=utcnow(),
                code='PENDING-' + secrets.token_hex(4),  # کد موقت یکتا تا تعیین کد نهایی
            )
            db.session.add(ticket)
            db.session.flush()
            ticket.code = ticket_code_from_id(ticket.id)
            log_action('ticket_issue', entity_type='ticket', entity_id=ticket.id,
                       details={'registration_code': reg.code})
        log_action('payment_approve', entity_type='registration', entity_id=reg.id,
                   details={'code': reg.code})
        try:
            db.session.commit()
        except IntegrityError:
            db.session.rollback()
            return False, 'خطای هم‌زمانی: برای این ثبت‌نام قبلاً بلیت صادر شده است.', 'error'
        return True, 'پرداخت تأیید شد و بلیت QR صادر گردید.', 'success'

    if decision == 'reject':
        reg.payment_status = PAYMENT_REJECTED
        reg.payment_note = note
        reg.reviewed_by_id = g.user.id
        reg.reviewed_at = utcnow()
        if reg.ticket is not None and reg.ticket.status != TICKET_CANCELLED:
            reg.ticket.status = TICKET_CANCELLED
            reg.ticket.cancelled_at = utcnow()
            log_action('ticket_cancel', entity_type='ticket', entity_id=reg.ticket.id,
                       details={'reason': 'رد پرداخت', 'registration_code': reg.code})
        log_action('payment_reject', entity_type='registration', entity_id=reg.id,
                   details={'code': reg.code, 'note': note})
        db.session.commit()
        return True, 'پرداخت رد شد.', 'success'

    return False, 'درخواست نامعتبر است.', 'error'


@bp.route('/registrations/<int:rid>/payment', methods=['POST'])
@admin_required
def payment_review(rid):
    reg = Registration.query.get_or_404(rid)
    ok, msg, cat = _apply_payment_review(reg, request.form.get('decision'),
                                         request.form.get('note'))
    flash(msg, cat)
    return redirect(url_for('admin.registration_detail', rid=reg.id))


@bp.route('/registrations/<int:rid>/payment/ajax', methods=['POST'])
@admin_required
def payment_review_ajax(rid):
    """تأیید/رد سریع از لیست ثبت‌نام‌ها یا صفحهٔ تطبیق — فقط با فراخوانی صریح ادمین."""
    reg = Registration.query.get_or_404(rid)
    data = request.get_json(silent=True) or {}
    ok, msg, cat = _apply_payment_review(reg, data.get('decision'), data.get('note'))
    if not ok:
        status = 409 if cat == 'warn' else 400
        return jsonify(ok=False, error=msg), status
    return jsonify(ok=True, message=msg, payment_status=reg.payment_status,
                   ticket_status=(reg.ticket.status if reg.ticket else None))


MAX_BULK_IDS = 500   # سقف ثبت‌نام در هر عملیات گروهی


@bp.route('/registrations/bulk-payment', methods=['POST'])
@admin_required
def registrations_bulk_payment():
    """اعمال گروهی تأیید/رد پرداخت روی رکوردهای انتخاب‌شده — فقط با فراخوانی صریح ادمین.

    منطق هر رکورد دقیقاً همان تأیید/رد تکی است (_apply_payment_review): صدور بلیت
    هنگام تأیید، ابطال بلیت هنگام رد، ثبت سوابق. رکوردهای قبلاً بررسی‌شده/لغوشده
    «رد از عملیات» می‌شوند و وضعیت‌شان دست‌نخورده می‌ماند.
    """
    data = request.get_json(silent=True) or {}
    decision = data.get('decision')
    if decision not in ('approve', 'reject'):
        return jsonify(ok=False, error='درخواست نامعتبر است.'), 400

    raw_ids = data.get('ids')
    if not isinstance(raw_ids, list):
        return jsonify(ok=False, error='فهرست رکوردهای انتخابی نامعتبر است.'), 400
    ids, seen = [], set()
    for x in raw_ids:
        try:
            i = int(x)
        except (TypeError, ValueError):
            continue
        if i > 0 and i not in seen:
            seen.add(i)
            ids.append(i)
    if not ids:
        return jsonify(ok=False, error='هیچ رکوردی انتخاب نشده است.'), 400
    if len(ids) > MAX_BULK_IDS:
        return jsonify(ok=False,
                       error=f'حداکثر {MAX_BULK_IDS} رکورد در هر عملیات گروهی قابل انجام است.'), 400

    note = (data.get('note') or '').strip()[:500]
    regs = Registration.query.filter(Registration.id.in_(ids)).all()
    done = skipped = failed = 0
    errors = []
    for reg in regs:
        ok, msg, cat = _apply_payment_review(reg, decision, note)
        if ok:
            done += 1
        elif cat == 'warn':
            skipped += 1          # قبلاً تأیید شده — بدون تغییر
        else:
            failed += 1           # لغوشده یا خطای هم‌زمانی
            errors.append(f'{reg.code}: {msg}')
    failed += len(ids) - len(regs)   # شناسه‌های ناموجود

    action = 'bulk_payment_approve' if decision == 'approve' else 'bulk_payment_reject'
    log_action(action, entity_type='registration',
               details={'requested': len(ids), 'done': done, 'skipped': skipped,
                        'failed': failed})
    db.session.commit()
    verb = 'تأیید' if decision == 'approve' else 'رد'
    return jsonify(ok=True, done=done, skipped=skipped, failed=failed,
                   errors=errors[:5],
                   message=f'{verb} گروهی انجام شد — {done} موفق، {skipped} قبلاً بررسی‌شده، {failed} ناموفق.')


@bp.route('/registrations/<int:rid>/cancel', methods=['POST'])
@admin_required
def registration_cancel(rid):
    reg = Registration.query.get_or_404(rid)
    if reg.is_cancelled:
        flash('این ثبت‌نام قبلاً لغو شده است.', 'warn')
        return redirect(url_for('admin.registration_detail', rid=reg.id))
    reg.is_cancelled = True
    if reg.ticket is not None and reg.ticket.status != TICKET_CANCELLED:
        reg.ticket.status = TICKET_CANCELLED
        reg.ticket.cancelled_at = utcnow()
        log_action('ticket_cancel', entity_type='ticket', entity_id=reg.ticket.id,
                   details={'reason': 'لغو ثبت‌نام', 'registration_code': reg.code})
    log_action('registration_cancel', entity_type='registration', entity_id=reg.id,
               details={'code': reg.code})
    db.session.commit()
    flash('ثبت‌نام لغو شد و بلیت آن (در صورت وجود) باطل گردید.', 'success')
    return redirect(url_for('admin.registration_detail', rid=reg.id))


# ================================================================== تطبیق واریزی‌ها (Excel)
# جریان ایمن: آپلود فقط «پیش‌نمایش» می‌سازد و هیچ تغییری روی ثبت‌نام‌ها اعمال
# نمی‌کند؛ فلگ‌ها فقط با کلیک صریح ادمین روی «ثبت نتایج» نوشته می‌شوند و
# هیچ پرداختی به‌صورت خودکار تأیید یا رد نمی‌شود.
# موتور تطبیق چندعاملی (شماره سند/مرجع/پیگیری + شباهت نام واریزکننده) در app/recon.py است.
RECON_DISPLAY_CAP = 200     # سقف نمایش ردیف هر گروه در صفحه پیش‌نمایش


@bp.route('/reconciliation')
@admin_required
def reconciliation():
    batches = ReconciliationBatch.query.order_by(ReconciliationBatch.created_at.desc()).limit(30).all()
    events_all = Event.query.order_by(Event.created_at.desc()).all()
    return render_template('admin/reconciliation.html', batches=batches, events=events_all)


@bp.route('/reconciliation/upload', methods=['POST'])
@admin_required
def reconciliation_upload():
    fs = request.files.get('file')
    if fs is None or not (fs.filename or '').strip():
        flash('فایلی انتخاب نشده است.', 'error')
        return redirect(url_for('admin.reconciliation'))

    payload, err = recon_engine.parse_bank_file(fs)
    if err:
        flash(err, 'error')
        return redirect(url_for('admin.reconciliation'))

    event_id = request.form.get('event_id', type=int) or 0
    summary = payload['summary']
    batch = ReconciliationBatch(
        filename=(fs.filename or '')[:200], event_id=event_id,
        numbers_json=json.dumps(payload['numbers'], ensure_ascii=False),
        numbers_count=len(payload['numbers']),
        transactions_json=json.dumps({'transactions': payload['transactions'],
                                      'summary': summary}, ensure_ascii=False),
        status=RECON_PREVIEW, created_by_id=g.user.id,
    )
    db.session.add(batch)
    db.session.flush()
    log_action('doc_match_upload', entity_type='reconciliation', entity_id=batch.id,
               details={'filename': (fs.filename or '')[:120],
                        'numbers': len(payload['numbers']),
                        'deposits': summary.get('deposits', 0), 'event_id': event_id})
    db.session.commit()
    # تا اینجا فقط پیش‌نمایش ساخته شده؛ هیچ فلگ یا تغییری روی ثبت‌نام‌ها نوشته نشده است.
    return redirect(url_for('admin.reconciliation_batch', bid=batch.id))


@bp.route('/reconciliation/batches/<int:bid>')
@admin_required
def reconciliation_batch(bid):
    batch = ReconciliationBatch.query.get_or_404(bid)
    q = (Registration.query
         .filter(Registration.is_cancelled.is_(False),
                 Registration.payment_ref.isnot(None)))
    if batch.event_id:
        q = q.filter(Registration.event_id == batch.event_id)
    regs = q.order_by(Registration.created_at.desc()).all()

    result = recon_engine.compute_groups(batch, regs)
    events_all = Event.query.order_by(Event.created_at.desc()).all()
    return render_template('admin/reconciliation_batch.html', batch=batch,
                           groups=result['groups'], meta=result['meta'],
                           unused=result['unused'], recon_summary=result['summary'],
                           cap=RECON_DISPLAY_CAP, events=events_all)


@bp.route('/reconciliation/batches/<int:bid>/apply', methods=['POST'])
@admin_required
def reconciliation_apply(bid):
    """نوشتن برچسب‌های تطبیق — فقط پس از تأیید صریح ادمین در صفحه پیش‌نمایش.

    فقط فلگ و شواهد (doc_match_status/doc_match_detail) نوشته می‌شود؛ وضعیت
    پرداخت هیچ ثبت‌نامی تغییر نمی‌کند.
    """
    batch = ReconciliationBatch.query.get_or_404(bid)
    q = (Registration.query
         .filter(Registration.is_cancelled.is_(False),
                 Registration.payment_ref.isnot(None)))
    if batch.event_id:
        q = q.filter(Registration.event_id == batch.event_id)
    regs = q.order_by(Registration.created_at.desc()).all()

    result = recon_engine.compute_groups(batch, regs)
    flagged = Counter()
    for reg in regs:
        m = result['meta'].get(reg.id)
        if not m or m['status'] in (PAYMENT_APPROVED, PAYMENT_REJECTED):
            continue   # ثبت‌نام‌های قبلاً بررسی‌شده فلگ نمی‌گیرند
        reg.doc_match_status = m['status']
        reg.doc_match_batch_id = batch.id
        reg.doc_match_at = utcnow()
        reg.doc_match_detail = (m.get('detail') or '')[:500]
        flagged[m['status']] += 1

    batch.status = RECON_APPLIED
    batch.applied_at = utcnow()
    log_action('doc_match_apply', entity_type='reconciliation', entity_id=batch.id,
               details={'flagged': sum(flagged.values()),
                        **{k: v for k, v in flagged.items()}})
    db.session.commit()
    parts = [f'{DOC_MATCH_LABELS.get(k, k)}: {v}' for k, v in flagged.items() if v]
    flash('برچسب‌های تطبیق ثبت شد — ' + ('؛ '.join(parts) if parts else 'موردی برای ثبت نبود')
          + '. هیچ پرداختی به‌صورت خودکار تأیید یا رد نشده است.', 'success')
    return redirect(url_for('admin.reconciliation_batch', bid=batch.id))


@bp.route('/reconciliation/batches/<int:bid>/discard', methods=['POST'])
@admin_required
def reconciliation_discard(bid):
    batch = ReconciliationBatch.query.get_or_404(bid)
    log_action('doc_match_discard', entity_type='reconciliation', entity_id=batch.id,
               details={'filename': batch.filename, 'status': batch.status})
    db.session.delete(batch)
    db.session.commit()
    flash('دستهٔ تطبیق حذف شد. فلگ‌های از پیش ثبت‌شده تغییر نکرده‌اند.', 'success')
    return redirect(url_for('admin.reconciliation'))


# ================================================================== بلیت‌ها
@bp.route('/tickets')
@admin_required
def tickets():
    q = Ticket.query
    event_id = request.args.get('event_id', type=int)
    if event_id:
        q = q.filter(Ticket.event_id == event_id)
    status = request.args.get('status', default='all')
    if status in (TICKET_ISSUED, TICKET_USED, TICKET_CANCELLED):
        q = q.filter(Ticket.status == status)
    page = request.args.get('page', type=int, default=1)
    pagination = q.order_by(Ticket.issued_at.desc()).paginate(page=page, per_page=PER_PAGE, error_out=False)
    events_all = Event.query.order_by(Event.created_at.desc()).all()
    args = {k: v for k, v in request.args.items() if k != 'page'}
    return render_template('admin/tickets.html', pagination=pagination,
                           events=events_all, args=args)


@bp.route('/tickets/<int:tid>/cancel', methods=['POST'])
@admin_required
def ticket_cancel(tid):
    ticket = Ticket.query.get_or_404(tid)
    if ticket.status == TICKET_CANCELLED:
        flash('این بلیت قبلاً لغو شده است.', 'warn')
        return redirect(url_for('admin.tickets'))
    ticket.status = TICKET_CANCELLED
    ticket.cancelled_at = utcnow()
    log_action('ticket_cancel', entity_type='ticket', entity_id=ticket.id,
               details={'code': ticket.code})
    db.session.commit()
    flash('بلیت لغو شد و دیگر قابل استفاده نیست.', 'success')
    return redirect(url_for('admin.tickets'))


@bp.route('/tickets/<int:tid>/reissue', methods=['POST'])
@admin_required
def ticket_reissue(tid):
    ticket = Ticket.query.get_or_404(tid)
    reg = ticket.registration
    if reg.is_cancelled:
        flash('ثبت‌نام این بلیت لغو شده است؛ امکان صدور مجدد وجود ندارد.', 'error')
        return redirect(url_for('admin.tickets'))
    old_hash = ticket.token[:8]
    ticket.token = gen_ticket_token()
    ticket.status = TICKET_ISSUED
    ticket.used_at = None
    ticket.used_by_id = None
    ticket.cancelled_at = None
    log_action('ticket_reissue', entity_type='ticket', entity_id=ticket.id,
               details={'code': ticket.code, 'old_token_prefix': old_hash,
                        'registration_code': reg.code})
    db.session.commit()
    flash('بلیت جدید با توکن تازه صادر شد؛ بلیت قبلی دیگر قابل استفاده نیست.', 'success')
    return redirect(url_for('admin.tickets'))


@bp.route('/tickets/zip')
@admin_required
def tickets_zip():
    event_id = request.args.get('event_id', type=int)
    ev = Event.query.get_or_404(event_id)
    tickets_all = (Ticket.query.filter(Ticket.event_id == ev.id,
                                       Ticket.status.in_([TICKET_ISSUED, TICKET_USED]))
                   .order_by(Ticket.id).all())
    buf = io.BytesIO()
    manifest_lines = [f'بلیت‌های مراسم: {ev.title}', '']
    import qrcode
    base = current_app.config['PUBLIC_BASE_URL'] or request.url_root.rstrip('/')
    with zipfile.ZipFile(buf, 'w', zipfile.ZIP_DEFLATED) as zf:
        for t in tickets_all:
            reg = t.registration
            qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M,
                               box_size=8, border=2)
            qr.add_data(f"{base}/s/{t.token}")
            qr.make(fit=True)
            img = qr.make_image(fill_color='black', back_color='white')
            pb = io.BytesIO()
            img.save(pb, format='PNG')
            zf.writestr(f"{reg.code}_{t.code}.png", pb.getvalue())
            manifest_lines.append(f'{t.code} | {reg.code} | {reg.display_name} | '
                                  f'{"استفاده‌شده" if t.status == TICKET_USED else "صادرشده"}')
        zf.writestr('manifest.txt', '\n'.join(manifest_lines))
    log_action('export', entity_type='event', entity_id=ev.id,
               details={'type': 'tickets_zip', 'count': len(tickets_all)})
    db.session.commit()
    out = buf.getvalue()
    return Response(out, mimetype='application/zip',
                    headers={'Content-Disposition': f'attachment; filename=tickets-event-{ev.id}.zip'})


# ================================================================== کاربران
@bp.route('/users')
@roles_required(ROLE_SUPER_ADMIN)
def users():
    users_all = User.query.order_by(User.created_at.desc()).all()
    return render_template('admin/users.html', users=users_all)


def _ensure_last_super_admin(target, new_role=None, new_active=None):
    """عدم اجازه حذف/تنزل آخرین مدیر ارشد فعال."""
    supers = User.query.filter(User.role == ROLE_SUPER_ADMIN, User.is_active.is_(True)).all()
    if target.role == ROLE_SUPER_ADMIN and target.is_active:
        if target in supers and len(supers) <= 1:
            return False
    return True


@bp.route('/users/create', methods=['POST'])
@roles_required(ROLE_SUPER_ADMIN)
def users_create():
    username = (request.form.get('username') or '').strip().lower()
    name = (request.form.get('name') or '').strip()
    role = request.form.get('role') or ROLE_OPERATOR
    password = request.form.get('password') or ''
    import re
    errors = []
    if not re.match(r'^[a-zA-Z0-9_]{3,32}$', username):
        errors.append('نام کاربری باید ۳ تا ۳۲ کاراکتر انگلیسی، رقم یا زیرخط باشد.')
    if not name:
        errors.append('نام کامل الزامی است.')
    if len(password) < 8:
        errors.append('گذرواژه باید حداقل ۸ کاراکتر باشد.')
    if role not in (ROLE_SUPER_ADMIN, ROLE_ADMIN, ROLE_OPERATOR):
        errors.append('نقش نامعتبر است.')
    if not errors and User.query.filter_by(username=username).first() is not None:
        errors.append('این نام کاربری قبلاً ثبت شده است.')
    if errors:
        flash(' | '.join(errors), 'error')
        return redirect(url_for('admin.users'))
    user = User(username=username, name=name, role=role, is_active=True)
    user.set_password(password)
    db.session.add(user)
    db.session.flush()
    log_action('user_create', entity_type='user', entity_id=user.id,
               details={'username': username, 'role': role})
    db.session.commit()
    flash('کاربر ایجاد شد.', 'success')
    return redirect(url_for('admin.users'))


@bp.route('/users/<int:uid>/update', methods=['POST'])
@roles_required(ROLE_SUPER_ADMIN)
def users_update(uid):
    user = User.query.get_or_404(uid)
    role = request.form.get('role') or user.role
    is_active = bool(request.form.get('is_active'))
    password = request.form.get('password') or ''

    if user.id == g.user.id and (role != user.role or not is_active):
        flash('نمی‌توانید نقش یا فعال‌بودن حساب خودتان را تغییر دهید.', 'error')
        return redirect(url_for('admin.users'))
    if role not in (ROLE_SUPER_ADMIN, ROLE_ADMIN, ROLE_OPERATOR):
        flash('نقش نامعتبر است.', 'error')
        return redirect(url_for('admin.users'))
    if (user.role == ROLE_SUPER_ADMIN and user.is_active
            and (role != ROLE_SUPER_ADMIN or not is_active)):
        supers = User.query.filter(User.role == ROLE_SUPER_ADMIN,
                                   User.is_active.is_(True), User.id != user.id).count()
        if supers == 0:
            flash('حداقل یک مدیر ارشد فعال باید باقی بماند.', 'error')
            return redirect(url_for('admin.users'))

    user.role = role
    user.is_active = is_active
    if password:
        if len(password) < 8:
            flash('گذرواژه باید حداقل ۸ کاراکتر باشد.', 'error')
            return redirect(url_for('admin.users'))
        user.set_password(password)
        UserSession.query.filter_by(user_id=user.id).delete()

    if not is_active:
        UserSession.query.filter_by(user_id=user.id).delete()

    log_action('user_update', entity_type='user', entity_id=user.id,
               details={'username': user.username, 'role': role, 'is_active': is_active})
    db.session.commit()
    flash('تغییرات کاربر ذخیره شد.', 'success')
    return redirect(url_for('admin.users'))


@bp.route('/users/<int:uid>/delete', methods=['POST'])
@roles_required(ROLE_SUPER_ADMIN)
def users_delete(uid):
    user = User.query.get_or_404(uid)
    if user.id == g.user.id:
        flash('حذف حساب خودتان امکان‌پذیر نیست.', 'error')
        return redirect(url_for('admin.users'))
    if not _ensure_last_super_admin(user):
        flash('حذف آخرین مدیر ارشد فعال امکان‌پذیر نیست.', 'error')
        return redirect(url_for('admin.users'))
    UserSession.query.filter_by(user_id=user.id).delete()
    log_action('user_delete', entity_type='user', entity_id=user.id,
               details={'username': user.username})
    db.session.delete(user)
    db.session.commit()
    flash('کاربر حذف شد.', 'success')
    return redirect(url_for('admin.users'))


# ================================================================== سوابق
@bp.route('/audit')
@admin_required
def audit():
    q = AuditLog.query
    action = request.args.get('action', default='all')
    if action != 'all' and action in ACTION_LABELS:
        q = q.filter(AuditLog.action == action)
    qs = (request.args.get('q') or '').strip()
    if qs:
        like = f'%{qs}%'
        q = q.filter(or_(AuditLog.actor_name.ilike(like), AuditLog.details_json.ilike(like)))
    page = request.args.get('page', type=int, default=1)
    pagination = q.order_by(AuditLog.created_at.desc()).paginate(page=page, per_page=100, error_out=False)
    actions = ACTION_LABELS
    args = {k: v for k, v in request.args.items() if k != 'page'}
    return render_template('admin/audit.html', pagination=pagination,
                           actions=actions, args=args)


# ================================================================== تنظیمات سایت
@bp.route('/settings', methods=['GET'])
@admin_required
def site_settings():
    from .helpers import get_settings
    return render_template('admin/settings.html', s=get_settings())


@bp.route('/settings', methods=['POST'])
@admin_required
def site_settings_save():
    """ذخیره تنظیمات نمایشی — نام برنامه، متن درباره ما، سازنده و پانوشت."""
    fields = {
        'app_name': (request.form.get('app_name') or '').strip()[:120],
        'tagline': (request.form.get('tagline') or '').strip()[:200],
        'about_text': (request.form.get('about_text') or '').strip()[:2000],
        'creator_name': (request.form.get('creator_name') or '').strip()[:80],
        'footer_text': (request.form.get('footer_text') or '').strip()[:120],
    }
    if not fields['app_name']:
        flash('نام برنامه نمی‌تواند خالی باشد.', 'error')
        return redirect(url_for('admin.site_settings'))
    changed = {}
    for key, value in fields.items():
        row = db.session.get(Setting, key)
        if row is None:
            row = Setting(key=key, value=value)
            db.session.add(row)
        else:
            row.value = value
            row.updated_at = utcnow()
        changed[key] = value
    log_action('settings_update', entity_type='setting', details={k: v[:80] for k, v in changed.items()})
    db.session.commit()
    flash('تنظیمات ذخیره شد و بلافاصله در همهٔ صفحات اعمال می‌شود.', 'success')
    return redirect(url_for('admin.site_settings'))

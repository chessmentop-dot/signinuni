"""API اسکن QR — اتمیک، امن و مناسب چند دستگاه هم‌زمان."""
import os
import re

from flask import Blueprint, g, jsonify, request
from sqlalchemy import update
from sqlalchemy.exc import OperationalError

from .auth import scan_required
from .helpers import (jdt, log_action, rate_limiter, token_hash,
                      today_tehran_start_utc, PAYMENT_LABELS)
from .models import (db, Event, Registration, ScanLog, Ticket, utcnow,
                     TICKET_CANCELLED, TICKET_ISSUED, TICKET_USED)

bp = Blueprint('api', __name__)

TOKEN_RE = re.compile(r'^[A-Za-z0-9_\-]{16,80}$')

SCAN_RESULT_MESSAGES = {
    'ok': 'بلیت معتبر است؛ ورود ثبت شد.',
    'used': 'این بلیت قبلاً استفاده شده است.',
    'invalid': 'بلیت معتبر نیست.',
    'cancelled': 'این بلیت لغو شده است.',
    'wrong_event': 'این بلیت برای مراسم انتخاب‌شده صادر نشده است.',
    'error': 'خطا در ارتباط با سرور؛ ورودی ثبت نشد. دوباره تلاش کنید.',
    'rate': 'تعداد درخواست‌ها بیش از حد مجاز است؛ کمی صبر کنید.',
}


def _respond(result, data=None, status=200):
    return jsonify(ok=(result == 'ok'),
                   result=result,
                   message=SCAN_RESULT_MESSAGES.get(result, result),
                   data=data), status


def _log_scan(raw, result, ticket_id=None, event_id=None):
    db.session.add(ScanLog(
        ticket_id=ticket_id,
        token_hash=token_hash(raw)[:64],
        result=result,
        operator_id=g.user.id if g.user else None,
        event_id=event_id,
        ip=request.remote_addr or '',
        created_at=utcnow(),
    ))
    db.session.commit()


def _scan_data(ticket):
    """اطلاعاتی که مسئول ورودی پس از اسکن می‌بیند."""
    reg = ticket.registration
    answers = []
    if reg is not None:
        for f in reg.form.fields:
            if not f.get('active', True):
                continue
            val = reg.answers.get(f['key'], '')
            if isinstance(val, list):
                val = '، '.join(str(v) for v in val)
            if f['type'] == 'file' and val:
                val = 'فایل ارسال‌شده'
            answers.append({'label': f['label'], 'value': val or '—'})
        display_name = reg.display_name
        code = reg.code
        mobile = reg.participant_mobile
        event_title = reg.event.title
        payment = PAYMENT_LABELS.get(reg.payment_status, reg.payment_status)
    else:
        display_name, code, mobile, event_title, payment = '—', '—', '—', '—', '—'
    return {
        'name': display_name or '—',
        'code': code,
        'mobile': mobile or '—',
        'event': event_title,
        'ticket': ticket.code,
        'payment': payment,
        'ticket_status': ticket.status,
        'used_at': jdt(ticket.used_at) if ticket.used_at else None,
        'answers': answers,
    }


SCAN_RATE_LIMIT = int(os.environ.get('SCAN_RATE_LIMIT', '240'))   # در هر دقیقه به‌ازای هر مسئول


@bp.route('/api/scan', methods=['POST'])
@scan_required
def api_scan():
    if not rate_limiter.allow(f"scan:{g.user.id}", limit=SCAN_RATE_LIMIT, window_s=60):
        return _respond('rate', status=429)

    data = request.get_json(silent=True) or {}
    raw = str(data.get('token') or '').strip()
    if '/s/' in raw:
        raw = raw.split('/s/')[-1].strip()

    event_id = data.get('event_id')
    try:
        event_id = int(event_id) if event_id else None
    except (TypeError, ValueError):
        event_id = None

    if not TOKEN_RE.match(raw):
        _log_scan(raw, 'invalid')
        return _respond('invalid')

    try:
        ticket = Ticket.query.filter_by(token=raw).first()

        if ticket is None:
            db.session.commit()
            _log_scan(raw, 'invalid')
            return _respond('invalid')

        # بلیت ثبت‌نامِ لغوشده، قابل استفاده نیست
        if ticket.registration is not None and ticket.registration.is_cancelled:
            _log_scan(raw, 'cancelled', ticket_id=ticket.id, event_id=ticket.event_id)
            return _respond('cancelled', _scan_data(ticket))

        # فیلتر مراسم انتخاب‌شده توسط مسئول
        if event_id is not None and ticket.event_id != event_id:
            _log_scan(raw, 'wrong_event', ticket_id=ticket.id, event_id=ticket.event_id)
            return _respond('wrong_event', _scan_data(ticket))

        # ثبت اتمیک ورود — فقط یک درخواست موفق می‌شود؛ حتی با اسکن هم‌زمان
        res = db.session.execute(
            update(Ticket)
            .where(Ticket.token == raw, Ticket.status == TICKET_ISSUED)
            .values(status=TICKET_USED, used_at=utcnow(), used_by_id=g.user.id)
        )
        claimed = (res.rowcount == 1)
        db.session.commit()
    except OperationalError:
        db.session.rollback()
        return _respond('error')
    except Exception:
        db.session.rollback()
        return _respond('error')

    ticket = Ticket.query.filter_by(token=raw).first()

    if claimed:
        data_out = _scan_data(ticket)
        _log_scan(raw, 'ok', ticket_id=ticket.id, event_id=ticket.event_id)
        log_action('scan_ok', entity_type='ticket', entity_id=ticket.id,
                   details={'code': ticket.code})
        db.session.commit()
        return _respond('ok', data_out)

    if ticket is None:
        return _respond('invalid')

    if ticket.status == TICKET_USED:
        _log_scan(raw, 'used', ticket_id=ticket.id, event_id=ticket.event_id)
        return _respond('used', _scan_data(ticket))
    if ticket.status == TICKET_CANCELLED:
        _log_scan(raw, 'cancelled', ticket_id=ticket.id, event_id=ticket.event_id)
        return _respond('cancelled', _scan_data(ticket))
    return _respond('invalid')


@bp.route('/api/scan/stats', methods=['GET'])
@scan_required
def api_scan_stats():
    today_start = today_tehran_start_utc()
    used_today = ScanLog.query.filter(
        ScanLog.result == 'ok', ScanLog.created_at >= today_start).count()
    events = []
    for ev in Event.query.filter_by(is_active=True).order_by(Event.title).all():
        events.append({'id': ev.id, 'title': ev.title,
                       'issued': ev.tickets_count, 'used': ev.used_count})
    return jsonify(ok=True, used_today=used_today, events=events,
                   server_time=jdt(utcnow()))


@bp.route('/api/scan/recent', methods=['GET'])
@scan_required
def api_scan_recent():
    logs = (ScanLog.query.filter_by(operator_id=g.user.id)
            .order_by(ScanLog.created_at.desc()).limit(20).all())
    items = []
    for lg in logs:
        name, code = '', ''
        if lg.ticket_id:
            t = db.session.get(Ticket, lg.ticket_id)
            if t is not None and t.registration is not None:
                name = t.registration.display_name
                code = t.registration.code
        items.append({'result': lg.result,
                      'message': SCAN_RESULT_MESSAGES.get(lg.result, lg.result),
                      'name': name, 'code': code, 'at': jdt(lg.created_at)})
    return jsonify(ok=True, items=items)

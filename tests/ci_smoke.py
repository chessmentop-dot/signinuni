"""تست دود CI — بدون نیاز به سرور خارجی (Flask test_client).

اجرا در GitHub Actions: python tests/ci_smoke.py
"""
import json
import os
import re
import sys
import tempfile
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

tmp = tempfile.mkdtemp(prefix='signinuni-ci-')
os.environ['DATABASE_PATH'] = os.path.join(tmp, 'ci.db')
os.environ['DATA_DIR'] = tmp
os.environ['UPLOAD_DIR'] = os.path.join(tmp, 'uploads')

from app import create_app            # noqa: E402
from app.models import db, Ticket     # noqa: E402

app = create_app()
client = app.app_client = app.test_client()

failures = []


def check(name, cond, extra=''):
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f' — {extra}' if extra and not cond else ''))
    if not cond:
        failures.append(name)


def csrf(sess, path):
    r = sess.get(path)
    m = re.search(r'name="csrf-token" content="([^"]+)"', r.text)
    return m.group(1) if m else ''


try:
    with app.app_context():
        db.create_all()

    # راه‌اندازی اولین مدیر
    c = csrf(client, '/setup')
    r = client.post('/setup', data={'_csrf': c, 'username': 'admin', 'name': 'Admin',
                                    'password': 'pass12345678', 'password2': 'pass12345678'})
    check('setup', 'کامل شد' in r.text)

    c = csrf(client, '/login')
    r = client.post('/login', data={'_csrf': c, 'username': 'admin', 'password': 'pass12345678'},
                    follow_redirects=True)
    check('login', 'داشبورد' in r.text)

    # مراسم و فرم
    c = csrf(client, '/admin/events/new')
    r = client.post('/admin/events/new', data={'_csrf': c, 'title': 'همایش CI', 'capacity': '50',
                                               'is_active': 'on'}, follow_redirects=False)
    check('event created', r.status_code == 302)
    eid = re.search(r'/admin/events/(\d+)/form', r.headers['Location']).group(1)

    fields = [
        {'key': 'f_name', 'label': 'نام', 'type': 'text', 'required': True, 'active': True,
         'help': '', 'maxlength': 60, 'options': []},
        {'key': 'f_phone', 'label': 'موبایل', 'type': 'phone', 'required': True, 'active': True,
         'help': '', 'maxlength': 11, 'options': []},
        {'key': 'f_ref', 'label': 'شماره سند', 'type': 'payment_ref', 'required': True,
         'active': True, 'help': '', 'maxlength': 100, 'options': []},
    ]
    r = client.post(f'/admin/events/{eid}/form/save', headers={'X-CSRF-Token': c},
                    json={'title': 'فرم CI', 'description': '', 'success_message': '', 'deadline': '',
                          'allow_duplicate_payment_ref': False, 'prevent_duplicate_mobile': False,
                          'fields': fields})
    check('form v1', r.get_json().get('version') == 1)

    # ثبت‌نام
    c2 = csrf(client, f'/e/{eid}/register')
    r = client.post(f'/e/{eid}/register', data={'_csrf': c2, 'f_name': 'کاربر تست',
                                                'f_phone': '09120000000', 'f_ref': 'CI-DOC-1'})
    if 'RG-' not in r.text:
        print('---- register response (status', r.status_code, ') ----')
        body = re.sub(r'<[^>]+>', ' ', r.text)
        print(re.sub(r'\s+', ' ', body)[:600])
    check('register', 'RG-' in r.text)
    at = re.search(r'/status/([A-Za-z0-9_\-]+)', r.text).group(1)

    # بدون بلیت پیش از تأیید
    with app.app_context():
        check('no ticket pre-approval', Ticket.query.count() == 0)

    # تأیید پرداخت → بلیت
    r = client.get('/admin/registrations')
    rid = re.findall(r'/admin/registrations/(\d+)"', r.text)[0]
    r = client.post(f'/admin/registrations/{rid}/payment',
                    data={'_csrf': c, 'decision': 'approve'}, follow_redirects=True)
    check('approve', 'تأیید شد' in r.text)
    with app.app_context():
        check('ticket issued', Ticket.query.count() == 1)
        token = Ticket.query.first().token

    # اسکن
    r = client.post('/api/scan', headers={'X-CSRF-Token': c}, json={'token': token})
    check('scan ok', r.get_json()['result'] == 'ok')
    r = client.post('/api/scan', headers={'X-CSRF-Token': c}, json={'token': token})
    check('scan used', r.get_json()['result'] == 'used')
    r = client.post('/api/scan', headers={'X-CSRF-Token': c}, json={'token': 'x' * 30})
    check('scan invalid', r.get_json()['result'] == 'invalid')

    # ================= دکمه‌های سریع + تطبیق واریزی (اکسل) =================
    import io
    import openpyxl
    from datetime import datetime as _dt

    from app.models import Registration as R, ReconciliationBatch
    from app.helpers import normalize_doc_number

    # یک‌سان‌سازی شماره سند
    check('normalize fa digits', normalize_doc_number('۹۹۸۸۷۷۶۶') == '99887766')
    check('normalize spaces/dash', normalize_doc_number(' 12-34 56 ') == '123456')
    check('normalize name text', normalize_doc_number('علی رضایی') == '')
    check('normalize float cell', normalize_doc_number(1234567.0) == '1234567')
    check('normalize datetime cell', normalize_doc_number(_dt(2024, 5, 1, 10, 30)) == '')
    check('normalize short token', normalize_doc_number('12') == '')

    # ثبت‌نام‌های اضافی برای سناریوهای تطبیق
    c2 = csrf(client, f'/e/{eid}/register')
    r = client.post(f'/e/{eid}/register', data={'_csrf': c2, 'f_name': 'کاربر دو',
                                                'f_phone': '09121111111', 'f_ref': 'CI-DOC-2'})
    check('reg2', 'RG-' in r.text)
    c2 = csrf(client, f'/e/{eid}/register')
    r = client.post(f'/e/{eid}/register', data={'_csrf': c2, 'f_name': 'کاربر سه',
                                                'f_phone': '09123333333', 'f_ref': '۹۹۸۸۷۷۶۶'})
    check('reg3 fa ref', 'RG-' in r.text)
    c2 = csrf(client, f'/e/{eid}/register')
    r = client.post(f'/e/{eid}/register', data={'_csrf': c2, 'f_name': 'کاربر چهار',
                                                'f_phone': '09124444444', 'f_ref': '111222333'})
    check('reg4 mismatch ref', 'RG-' in r.text)

    # فرم نسخه ۲ بدون فیلد سند → ثبت‌نام بدون شماره سند
    fields2 = [
        {'key': 'f_name', 'label': 'نام', 'type': 'text', 'required': True, 'active': True,
         'help': '', 'maxlength': 60, 'options': []},
        {'key': 'f_phone', 'label': 'موبایل', 'type': 'phone', 'required': True, 'active': True,
         'help': '', 'maxlength': 11, 'options': []},
    ]
    r = client.post(f'/admin/events/{eid}/form/save', headers={'X-CSRF-Token': c},
                    json={'title': 'فرم CI v2', 'description': '', 'success_message': '', 'deadline': '',
                          'allow_duplicate_payment_ref': False, 'prevent_duplicate_mobile': False,
                          'fields': fields2})
    check('form v2', r.get_json().get('version') == 2)
    c2 = csrf(client, f'/e/{eid}/register')
    r = client.post(f'/e/{eid}/register', data={'_csrf': c2, 'f_name': 'کاربر پنج',
                                                'f_phone': '09125555555'})
    check('reg5 no ref', 'RG-' in r.text)

    # فایل اکسل شماره سندهای ادمین: سندِ تأییدشدهٔ قبلی + دو سند منطبق + یک بلااستفاده
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(['شماره سند'])
    ws.append(['علی رضایی'])                      # متن بدون رقم — نادیده گرفته می‌شود
    ws.append([_dt(2024, 5, 1)])                  # ستون تاریخ — نادیده گرفته می‌شود
    ws.append(['CI-DOC-1'])                       # سند ثبت‌نامِ تأییدشدهٔ قبلی
    ws.append(['CI-DOC-2'])
    ws.append(['99887766'])                       # معادل ارقام فارسی reg3
    ws.append(['000009999'])                      # بدون ثبت‌نام
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)

    with app.app_context():
        check('pre-upload no flags', all(x.doc_match_status == '' for x in R.query.all()))

    # آپلود فایل نامعتبر → پیام خطا
    r = client.post('/admin/reconciliation/upload',
                    data={'_csrf': c, 'event_id': '', 'file': (io.BytesIO(b'123456'), 'notes.txt')},
                    content_type='multipart/form-data', follow_redirects=True)
    check('recon reject bad ext', 'پذیرفته می‌شود' in r.text)

    # آپلود درست → پیش‌نمایش، بدون هیچ تغییری در ثبت‌نام‌ها
    r = client.post('/admin/reconciliation/upload',
                    data={'_csrf': c, 'event_id': '', 'file': (buf, 'deposits.xlsx')},
                    content_type='multipart/form-data', follow_redirects=False)
    loc = r.headers.get('Location', '')
    check('recon upload', r.status_code == 302 and '/admin/reconciliation/batches/' in loc, loc)
    bid = loc.rstrip('/').split('/')[-1]

    r = client.get(f'/admin/reconciliation/batches/{bid}')
    check('recon page match group', 'کاربر دو' in r.text and 'کاربر سه' in r.text)
    check('recon page mismatch group', 'کاربر چهار' in r.text and 'عدم تطبیق' in r.text)
    check('recon page reviewed group', 'CI-DOC-1' in r.text)
    check('recon page unused number', '000009999' in r.text)
    check('recon page safety note', 'خودکار' in r.text)

    with app.app_context():
        b = ReconciliationBatch.query.get(int(bid))
        check('batch preview status', b.status == 'preview')
        check('no flags written autonomously',
              all(x.doc_match_status == '' for x in R.query.all()))

    # تأیید سریع AJAX باید CSRF داشته باشد (بدون اعمال هیچ تغییری)
    with app.app_context():
        rid4 = R.query.filter_by(payment_ref='111222333').first().id
    r = client.post(f'/admin/registrations/{rid4}/payment/ajax', json={'decision': 'approve'})
    check('ajax requires csrf', r.status_code == 400)

    # دکمه‌های سریع و ستون تطبیق در لیست
    r = client.get('/admin/registrations')
    check('list has quick buttons', 'js-quick-review' in r.text)
    check('list has doc-match column', 'تطبیق سند' in r.text and 'عدم تطبیق' in r.text)
    check('list filter doc_match', 'doc_match' in r.text)

    # ثبت فلگ‌ها فقط با تأیید صریح ادمین
    r = client.post(f'/admin/reconciliation/batches/{bid}/apply', data={'_csrf': c},
                    follow_redirects=True)
    check('recon apply flash', 'ثبت شد' in r.text and 'خودکار تأیید' in r.text)
    with app.app_context():
        st = {}
        for x in R.query.all():
            st[x.payment_ref or f'no-ref:{x.id}'] = x.doc_match_status
        check('flag match reg2', st.get('CI-DOC-2') == 'match')
        check('flag match reg3 (fa digits)', st.get('۹۹۸۸۷۷۶۶') == 'match')
        check('flag mismatch reg4', st.get('111222333') == 'mismatch')
        check('flag no_doc reg5',
              [x.doc_match_status for x in R.query.all() if not x.payment_ref] == ['no_doc'])
        check('approved reg1 keeps no flag', st.get('CI-DOC-1') == '')
        check('batch applied status', ReconciliationBatch.query.get(int(bid)).status == 'applied')

    # خروجی CSV شامل ستون تطبیق سند
    r = client.get(f'/admin/registrations/export.csv?event_id={eid}')
    check('export has doc-match column', 'تطبیق سند' in r.text and 'عدم تطبیق' in r.text)

    # تأیید/رد سریع AJAX پس از ثبت فلگ‌ها — روی reg4 که فلگ mismatch دارد
    r = client.post(f'/admin/registrations/{rid4}/payment/ajax',
                    headers={'X-CSRF-Token': c}, json={'decision': 'approve', 'note': ''})
    j = r.get_json()
    check('ajax approve', j and j.get('ok') is True and j.get('payment_status') == 'approved')
    with app.app_context():
        check('ajax approve issued ticket', R.query.get(rid4).ticket is not None)
    r = client.post(f'/admin/registrations/{rid4}/payment/ajax',
                    headers={'X-CSRF-Token': c}, json={'decision': 'reject', 'note': 'سند ناسازگار'})
    j = r.get_json()
    check('ajax reject', j and j.get('ok') is True and j.get('payment_status') == 'rejected'
          and j.get('ticket_status') == 'cancelled')

    # اعمال مجدد بی‌خطر (idempotent)
    r = client.post(f'/admin/reconciliation/batches/{bid}/apply', data={'_csrf': c},
                    follow_redirects=True)
    check('recon re-apply ok', r.status_code == 200)
    with app.app_context():
        check('flags unchanged after re-apply',
              sum(1 for x in R.query.all() if x.doc_match_status) == 4)

    # حذف دستهٔ تطبیق — فلگ‌ها باقی می‌مانند
    r = client.post(f'/admin/reconciliation/batches/{bid}/discard', data={'_csrf': c},
                    follow_redirects=True)
    check('recon discard', r.status_code == 200)
    with app.app_context():
        check('batch deleted', ReconciliationBatch.query.count() == 0)
        check('flags kept after discard',
              sum(1 for x in R.query.all() if x.doc_match_status) == 4)

    # ================= نقش‌ها =================
    r = client.get('/admin/users')
    r = client.post('/admin/users/create',
                    data={'_csrf': c, 'username': 'op1', 'name': 'OP', 'role': 'operator',
                          'password': 'oppass12345'}, follow_redirects=False)
    check('user created', r.status_code == 302)
    c_out = csrf(client, '/admin/users')
    r = client.post('/logout', data={'_csrf': c_out})
    c3 = csrf(client, '/login')
    r = client.post('/login', data={'_csrf': c3, 'username': 'op1', 'password': 'oppass12345'},
                    follow_redirects=True)
    r = client.get('/admin', follow_redirects=True)
    check('operator 403 on admin', r.status_code == 403)
    r = client.get('/scan')
    check('operator scan page', r.status_code == 200)

    # مسئول ورودی نباید به تأیید سریع و تطبیق واریزی دسترسی داشته باشد
    r = client.get('/admin/reconciliation', follow_redirects=True)
    check('operator 403 reconciliation', r.status_code == 403)
    r = client.get('/admin/reconciliation/batches/1', follow_redirects=True)
    check('operator 403 batch page', r.status_code == 403)
    cop = csrf(client, '/scan')
    with app.app_context():
        rid_any = R.query.first().id
    r = client.post(f'/admin/registrations/{rid_any}/payment/ajax',
                    headers={'X-CSRF-Token': cop}, json={'decision': 'approve'})
    check('operator 403 ajax payment', r.status_code == 403)
    r = client.post('/admin/reconciliation/batches/1/apply',
                    data={'_csrf': cop}, follow_redirects=True)
    check('operator 403 apply', r.status_code == 403)

    print(f"\n====== CI smoke: {'ALL OK' if not failures else 'FAILURES: ' + ', '.join(failures)} ======")
    sys.exit(1 if failures else 0)
except Exception:
    traceback.print_exc()
    sys.exit(1)

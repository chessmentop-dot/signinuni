"""تست دود CI — بدون نیاز به سرور خارجی (Flask test_client).

اجرا در GitHub Actions: python tests/ci_smoke.py
"""
import hashlib
import io
import json
import os
import re
import secrets
import sqlite3
import sys
import tempfile
import traceback
import zipfile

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

    # ============= تطبیق چندعاملی (گزارش بانک با سند/مرجع/پیگیری/نام) =============
    from app.recon import (parse_bank_file, parse_description, normalize_fa_text,
                           name_similarity, near_number_hit)

    # تست‌های واحد موتور
    check('unit fa text', normalize_fa_text('سیده‌زهرا حسيني') == 'سیده زهرا حسینی'
          and normalize_fa_text('علي') == 'علی')
    check('unit name exact', name_similarity('الهام حاجی پور فرد', 'الهام حاجی پورفرد') == 1.0)
    check('unit name partial', 0.7 < name_similarity('الهه جعفری', 'الهه جعفری دهنوی') < 1.0)
    check('unit near hit', near_number_hit('188242133592', {'188242133578'}) is not None)
    check('unit near miss', near_number_hit('188242999999', {'188242133578'}) is None)
    d = parse_description('انتقال از کارت شماره: 6063731305563059 بنام: الهام حاجی پورفرد '
                          'از درگاه اینترنتی 00019001 بانک مهر ایران - ش م: 634000569024 ش پ: 569024')
    check('unit desc parse', d['name'] == 'الهام حاجی پورفرد' and d['ref'] == '634000569024'
          and d['track'] == '569024')

    class _FS:
        def __init__(self, name, data):
            self.filename = name
            self._d = data

        def read(self):
            return self._d

    # گزارش بانک‌مانند: جدول تراکنش با ستون‌های واقعی + ردیف برداشت
    bw = openpyxl.Workbook()
    bws = bw.active
    bws.append([None, None, None, None, None, None, None])
    bws.append(['مانده (ریال)', 'برداشت (ریال)', 'واریز (ریال)', None, None, 'نوع تراکنش',
                'شرح سند', None, 'شماره سند', 'تاریخ', 'ردیف'])
    rows_bank = [
        [1000, 0, 500000, None, None, 'دریافت از کارت',
         'انتقال از کارت شماره: 6037991 بنام: علی محمدی از درگاه 17592030 بانک ملی - '
         'ش م: 634000123456 ش پ: 111222', None, '14059990000001', '1405/09/10 10:00:00', 1],
        [1000, 0, 500000, None, None, 'دریافت از سپرده',
         'انتقال از سپرده بلو - شماره سپرده: 611828 بنام: زهرا کریمی - شماره سند: 14059990000002',
         None, '14059990000002', '1405/09/11 11:00:00', 2],
        [1000, 0, 500000, None, None, 'دریافت از کارت',
         'انتقال از کارت شماره: 6277601 بنام: سارا احمدی از درگاه 02884325 بانک ملت - '
         'ش م: 188242111111 ش پ: 333444', None, '14059990000003', '1405/09/12 12:00:00', 3],
        [900, 100, 0, None, None, 'انتقال به سپرده',
         'انتقال به سپرده بلو - شماره سپرده: 611828 بنام: شخصی - شماره سند: 14059990000004',
         None, '14059990000004', '1405/09/13 13:00:00', 4],
    ]
    for rr in rows_bank:
        bws.append(rr)
    bbuf = io.BytesIO()
    bw.save(bbuf)
    bbuf.seek(0)

    with app.app_context():
        def _mkreg(name, ref, status='pending'):
            reg = R(code=f'RG-{secrets.token_hex(4).upper()}', access_token=gen_access_token(),
                    event_id=eid, form_id=R.query.first().form_id, form_version=1,
                    answers_json='{}', display_name=name, participant_mobile='0912000000' + str(len(name) % 10),
                    payment_ref=ref, payment_status=status)
            db.session.add(reg)
            return reg

        from app.models import db as _db
        from app.helpers import gen_access_token
        regA = _mkreg('علی محمدی', '14059990000001')            # سند دقیق → قطعی
        regB = _mkreg('علی محمدی', '۶۳۴۰۰۰۱۲۳۴۵۶')              # ش م با ارقام فارسی → قطعی
        regC = _mkreg('سارا احمدی', '188242111112')             # یک رقم اشتباه + نام دقیق → احتمالی
        regD = _mkreg('سارا احمدی', '999999000111')             # نام دقیق ولی شماره بی‌ربط → چند اشاره → مشکوک
        regE = _mkreg('محمود تستی', '555555')                   # هیچ → عدم تطبیق
        regF = _mkreg('برداشت آزمون', '14059990000004')         # سندِ ردیف برداشت → قطعی نیست
        regG = _mkreg('زهرا کریمی', '14059990000012')           # یک رقم اشتباه در سند واریزِ تنها → احتمالی
        _db.session.commit()
        ids = {n: r.id for n, r in dict(A=regA, B=regB, C=regC, D=regD, E=regE,
                                        F=regF, G=regG).items()}

    r = client.post('/admin/reconciliation/upload',
                    data={'_csrf': c, 'event_id': '', 'file': (bbuf, 'bank.xlsx')},
                    content_type='multipart/form-data', follow_redirects=False)
    loc = r.headers.get('Location', '')
    check('bank upload', r.status_code == 302 and '/admin/reconciliation/batches/' in loc, loc)
    bid2 = loc.rstrip('/').split('/')[-1]

    r = client.get(f'/admin/reconciliation/batches/{bid2}')
    check('bank summary shown', 'تراکنش واریزی' in r.text and '1,500,000' in r.text)
    check('bank tx info shown', '634000123456' in r.text and '111222' in r.text)
    check('bank safety note', 'خودکار' in r.text)

    r = client.post(f'/admin/reconciliation/batches/{bid2}/apply', data={'_csrf': c},
                    follow_redirects=True)
    check('bank apply ok', r.status_code == 200 and 'برچسب‌های تطبیق ثبت شد' in r.text)
    with app.app_context():
        st = {rid: R.query.get(rid) for rid in ids.values()}
        check('bank flag exact', st[ids['A']].doc_match_status == 'match'
              and st[ids['A']].doc_match_detail != '')
        check('bank flag exact fa digits', st[ids['B']].doc_match_status == 'match')
        check('bank flag likely', st[ids['C']].doc_match_status == 'likely'
              and st[ids['G']].doc_match_status == 'likely')
        check('bank flag suspicious multi', st[ids['D']].doc_match_status == 'suspicious')
        check('bank flag mismatch', st[ids['E']].doc_match_status == 'mismatch')
        check('bank withdrawal not matchable', st[ids['F']].doc_match_status != 'match')
        check('bank payment status untouched',
              all(x.payment_status == 'pending' for x in st.values()))

    # ============= عملیات گروهی (انتخاب چند رکورد و تأیید/رد دسته‌جمعی) =============
    r = client.get('/admin/registrations')
    check('list has bulk UI', 'js-row-check' in r.text and 'js-check-all' in r.text
          and 'js-bulk-bar' in r.text and 'js/bulk.js' in r.text)
    r = client.get(f'/admin/reconciliation/batches/{bid2}')
    check('recon batch has bulk UI', 'js-row-check' in r.text and 'js-bulk-bar' in r.text)

    bulk_url = '/admin/registrations/bulk-payment'
    r = client.post(bulk_url, headers={'X-CSRF-Token': c},
                    json={'ids': [ids['A'], ids['B'], ids['G']], 'decision': 'approve'})
    j = r.get_json()
    check('bulk approve ok', r.status_code == 200 and j.get('ok') and j.get('done') == 3
          and j.get('skipped') == 0 and j.get('failed') == 0, j)
    with app.app_context():
        a, b_, g_ = (R.query.get(ids[k]) for k in ('A', 'B', 'G'))
        check('bulk approve states', all(x.payment_status == 'approved' for x in (a, b_, g_))
              and all(x.ticket and x.ticket.status == 'issued' for x in (a, b_, g_)))
        from app.models import AuditLog
        check('bulk approve audited',
              AuditLog.query.filter_by(action='bulk_payment_approve').count() >= 1)

    # اجرای مجدد روی همان رکوردها → همه «قبلاً بررسی‌شده» و بدون تغییر
    r = client.post(bulk_url, headers={'X-CSRF-Token': c},
                    json={'ids': [ids['A'], ids['B'], ids['G']], 'decision': 'approve'})
    j = r.get_json()
    check('bulk approve idempotent', r.status_code == 200 and j.get('done') == 0
          and j.get('skipped') == 3, j)

    r = client.post(bulk_url, headers={'X-CSRF-Token': c},
                    json={'ids': [ids['C'], ids['E']], 'decision': 'reject'})
    j = r.get_json()
    check('bulk reject ok', r.status_code == 200 and j.get('done') == 2, j)
    with app.app_context():
        c_, e_ = R.query.get(ids['C']), R.query.get(ids['E'])
        check('bulk reject states', c_.payment_status == 'rejected' and e_.payment_status == 'rejected')
        check('bulk reject audited',
              AuditLog.query.filter_by(action='bulk_payment_reject').count() >= 1)

    # ترکیبی: یک ثبت‌نام لغوشده + شناسه ناموجود → ناموفق گزارش می‌شود و بقیه سالم می‌مانند
    with app.app_context():
        d_ = R.query.get(ids['D'])
        d_.is_cancelled = True
        db.session.commit()
    r = client.post(bulk_url, headers={'X-CSRF-Token': c},
                    json={'ids': [ids['D'], 99999999], 'decision': 'approve'})
    j = r.get_json()
    check('bulk mixed failed reported', r.status_code == 200 and j.get('ok')
          and j.get('failed') == 2 and j.get('done') == 0, j)
    with app.app_context():
        d2 = R.query.get(ids['D'])
        check('bulk cancelled untouched', d2.payment_status == 'pending' and d2.is_cancelled)

    # ورودی‌های نامعتبر
    r = client.post(bulk_url, headers={'X-CSRF-Token': c},
                    json={'ids': [ids['F']], 'decision': 'nuke'})
    check('bulk bad decision 400', r.status_code == 400)
    r = client.post(bulk_url, headers={'X-CSRF-Token': c}, json={'ids': [], 'decision': 'approve'})
    check('bulk empty ids 400', r.status_code == 400)
    r = client.post(bulk_url, headers={'X-CSRF-Token': c},
                    json={'ids': 'not-a-list', 'decision': 'approve'})
    check('bulk bad ids type 400', r.status_code == 400)
    r = client.post(bulk_url, json={'ids': [ids['F']], 'decision': 'approve'})
    check('bulk requires csrf', r.status_code == 400)

    # ============= تنظیمات سایت + درباره ما =============
    r = client.get('/admin/settings')
    check('settings page', r.status_code == 200 and 'تنظیمات سایت' in r.text
          and 'دانشگاه جهرم' in r.text)
    r = client.post('/admin/settings',
                    data={'_csrf': c, 'app_name': 'سامانه ثبت‌نام دانشگاه جهرم',
                          'tagline': 'ثبت‌نام رویدادهای دانشکده',
                          'about_text': 'سامانه رسمی ثبت‌نام دانشگاه جهرم',
                          'creator_name': 'رضا باهنر',
                          'footer_text': 'دانشگاه جهرم — آزمایشی'}, follow_redirects=True)
    check('settings save', 'ذخیره شد' in r.text)
    r = client.get('/about')
    check('about page', r.status_code == 200 and 'رضا باهنر' in r.text
          and 'دانشگاه جهرم' in r.text)
    r = client.get('/')
    check('nav shows custom name', 'سامانه ثبت‌نام دانشگاه جهرم' in r.text
          and 'دانشگاه جهرم — آزمایشی' in r.text)
    r = client.get('/lookup')   # صفحه عمومی — /login برای کاربر لاگین‌شده ریدایرکت می‌شود
    m = re.search(r'<title>(.*?)</title>', r.text, re.S)
    check('public title custom', bool(m) and 'دانشگاه جهرم' in m.group(1))
    # خالی گذاشتن فیلدها → بازگشت به پیش‌فرض
    r = client.post('/admin/settings',
                    data={'_csrf': c, 'app_name': 'سامانه ثبت‌نام دانشگاه جهرم',
                          'tagline': '', 'about_text': '', 'creator_name': '',
                          'footer_text': ''}, follow_redirects=True)
    r = client.get('/about')
    check('settings fallback to defaults', 'رضا باهنر' in r.text)   # پیش‌فرض سازنده

    # صفحات خطا باید با تنظیمات سایت رندر شوند (بدون خطای متغیر site) — به‌عنوان ادمین تا به 404 برسد
    r = client.get('/admin/reconciliation/batches/999999')
    check('404 page renders with branding', r.status_code == 404
          and 'دانشگاه جهرم' in r.text)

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
    r = client.post('/admin/registrations/bulk-payment', headers={'X-CSRF-Token': cop},
                    json={'ids': [rid_any], 'decision': 'approve'})
    check('operator 403 bulk payment', r.status_code == 403)
    r = client.post('/admin/reconciliation/batches/1/apply',
                    data={'_csrf': cop}, follow_redirects=True)
    check('operator 403 apply', r.status_code == 403)

    # ================= پشتیبان‌گیری و بازیابی (فقط مدیر ارشد) =================
    r = client.get('/admin/backup', follow_redirects=True)
    check('operator 403 backup page', r.status_code == 403)
    r = client.get('/admin/backup/download', follow_redirects=True)
    check('operator 403 backup download', r.status_code == 403)
    r = client.post('/admin/backup/restore',
                    data={'_csrf': cop, 'confirm_text': 'بازیابی',
                          'file': (io.BytesIO(b'PKx'), 'b.zip')}, follow_redirects=True)
    check('operator 403 backup restore', r.status_code == 403)
    r = client.post('/admin/backup/offline-export',
                    data={'_csrf': cop, 'event_id': '1'}, follow_redirects=True)
    check('operator 403 offline export', r.status_code == 403)
    anon_c = app.test_client()
    r = anon_c.get('/admin/backup')
    check('anonymous redirected from backup', r.status_code == 302)

    # بازگشت به مدیر ارشد
    c_out = csrf(client, '/scan')
    client.post('/logout', data={'_csrf': c_out})
    client.post('/login', data={'_csrf': csrf(client, '/login'),
                                'username': 'admin', 'password': 'pass12345678'},
                follow_redirects=True)
    c = csrf(client, '/admin/backup')
    r = client.get('/admin/backup')
    check('backup page for super admin', r.status_code == 200 and 'بازیابی' in r.text)

    # ── دانلود پشتیبان کامل
    r = client.get('/admin/backup/download')
    check('backup download 200 zip', r.status_code == 200 and r.data[:2] == b'PK')
    zip_bytes = r.data
    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
        names = zf.namelist()
        check('backup zip structure', 'manifest.json' in names
              and 'database.sqlite' in names and 'secret_key' in names)
        manifest = json.loads(zf.read('manifest.json'))
        check('backup manifest type', manifest['type'] == 'signinuni-backup'
              and manifest['schema_version'] == 1)
        db_bytes = zf.read('database.sqlite')
        check('backup db checksum', hashlib.sha256(db_bytes).hexdigest()
              == manifest['database']['sha256'])
    tmpdb = os.path.join(tmp, 'backupcheck.sqlite')
    open(tmpdb, 'wb').write(db_bytes)
    con = sqlite3.connect(tmpdb)
    reg_count = con.execute('SELECT COUNT(*) FROM registrations').fetchone()[0]
    user_count = con.execute('SELECT COUNT(*) FROM users').fetchone()[0]
    con.close()
    check('backup counts match manifest',
          manifest['database']['tables'].get('registrations') == reg_count
          and user_count >= 1)
    upload_dir_ci = os.environ['UPLOAD_DIR']
    disk_uploads = sorted(os.listdir(upload_dir_ci)) if os.path.isdir(upload_dir_ci) else []
    check('backup uploads listed', manifest['uploads']['count'] == len(disk_uploads))
    secret_path = os.path.join(os.environ['DATA_DIR'], 'secret_key')
    old_secret = open(secret_path).read()

    # ── خروجی آفلاین بلیت‌ها
    with app.app_context():
        from app.models import Ticket as Tk, Event as Ev
        from app.helpers import gen_ticket_token, ticket_code_from_id
        ev_id = Ev.query.first().id
        tk = Tk.query.first()
        if tk is None:
            reg0 = R.query.first()
            tk = Tk(registration_id=reg0.id, event_id=ev_id, token=gen_ticket_token(),
                    status='issued', code='PENDING-00000000')
            db.session.add(tk)
            db.session.flush()
            tk.code = ticket_code_from_id(tk.id)
            db.session.commit()
        known_token = tk.token
        known_hash = hashlib.sha256(tk.token.encode()).hexdigest()
    r = client.post('/admin/backup/offline-export',
                    data={'_csrf': c, 'event_id': str(ev_id), 'include_names': 'on'})
    check('offline export 200 and no raw token', r.status_code == 200
          and known_token.encode() not in r.data)
    payload = json.loads(r.data)
    recomputed = hashlib.sha256(json.dumps(
        payload['tickets'], sort_keys=True, ensure_ascii=False,
        separators=(',', ':')).encode()).hexdigest()
    check('offline export checksum', recomputed == payload['checksum'])
    check('offline export hash matches sha256(token)',
          any(t['h'] == known_hash for t in payload['tickets']))
    check('offline export includes names', payload['include_names'] is True
          and any(t.get('n') for t in payload['tickets']))
    r = client.post('/admin/backup/offline-export',
                    data={'_csrf': c, 'event_id': str(ev_id)})
    p2 = json.loads(r.data)
    check('offline export without names', p2['include_names'] is False
          and all('n' not in t for t in p2['tickets']))

    # ── تغییر وضعیت: ثبت‌نام اضافه، حذف فایل آپلودی، تغییر secret_key
    with app.app_context():
        from app.models import Registration as Rg
        extra = Rg(code='RG-ZZTEST99', access_token=secrets.token_urlsafe(24),
                   event_id=ev_id, form_id=1, answers_json='{}',
                   display_name='تست اضافه', participant_mobile='09120000099')
        db.session.add(extra)
        db.session.flush()
        extra_id = extra.id
        db.session.commit()
    dummy_name = 'a' * 32 + '.png'
    open(os.path.join(upload_dir_ci, dummy_name), 'w').write('x')
    if disk_uploads:
        os.remove(os.path.join(upload_dir_ci, disk_uploads[0]))
    open(secret_path, 'w').write('changed-for-test')

    def try_restore(zdata, confirm='بازیابی', fname='backup.zip'):
        # پاک‌کردن سطل محدودساز نرخ — آزمون مستقل از سقف ۳ تلاش در ۱۰ دقیقه
        from app.helpers import rate_limiter as _rl
        _rl._buckets.clear()
        rr = client.post('/admin/backup/restore',
                         data={'_csrf': c, 'confirm_text': confirm,
                               'file': (io.BytesIO(zdata), fname)},
                         follow_redirects=True)
        return rr

    # ── بازیابی: تأیید اشتباه، schema ناهمخوان، checksum دستکاری‌شده، zip-slip
    r = try_restore(zip_bytes, confirm='بازیابی کردن')
    check('restore rejected on wrong confirm text', 'بازیابی کامل انجام شد' not in r.text)

    def rebuild(transform):
        out = io.BytesIO()
        with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zin, \
                zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                data = transform(item.filename, data)
                if data is not None:
                    zout.writestr(item, data)
        return out.getvalue()

    bad_schema = rebuild(lambda n, d: (json.dumps({**json.loads(d), 'schema_version': 99}).encode()
                                       if n == 'manifest.json' else d))
    r = try_restore(bad_schema)
    check('restore rejects schema mismatch', 'نسخهٔ ساختار' in r.text)

    bad_hash = rebuild(lambda n, d: (json.dumps({**json.loads(d),
                                                 'database': {**json.loads(d)['database'],
                                                              'sha256': '0' * 64}}).encode()
                                     if n == 'manifest.json' else d))
    r = try_restore(bad_hash)
    check('restore rejects tampered db checksum', 'همخوان نیست' in r.text)
    with app.app_context():
        check('failed restore left state intact',
              db.session.get(Rg, extra_id) is not None)

    evil = io.BytesIO()
    with zipfile.ZipFile(evil, 'w') as z2:
        z2.writestr('manifest.json', json.dumps(manifest))
        z2.writestr('database.sqlite', db_bytes)
        z2.writestr('uploads/../evil.txt', 'x')
    r = try_restore(evil.getvalue())
    check('restore blocks zip-slip path', 'مسیر نامعتبر' in r.text or 'مجاز نیست' in r.text)

    # ── بازیابی معتبر
    r = try_restore(zip_bytes)
    check('restore success', 'بازیابی کامل انجام شد' in r.text)
    with app.app_context():
        gone = db.session.get(Rg, extra_id) is None
    check('restore removed post-backup registration', gone)
    check('restore brought back upload file',
          (not disk_uploads) or os.path.exists(os.path.join(upload_dir_ci, disk_uploads[0])))
    check('restore removed post-backup upload', not os.path.exists(
        os.path.join(upload_dir_ci, dummy_name)))
    check('restore secret_key', open(secret_path).read() == old_secret)
    pre = os.path.join(os.environ['DATA_DIR'], 'pre_restore')
    check('pre-restore safety backup exists', os.path.isdir(pre) and any(
        os.path.exists(os.path.join(pre, d, 'database.sqlite'))
        for d in os.listdir(pre) if os.path.isdir(os.path.join(pre, d))))
    r = client.get('/admin/backup')
    check('session valid after restore', r.status_code == 200)

    print(f"\n====== CI smoke: {'ALL OK' if not failures else 'FAILURES: ' + ', '.join(failures)} ======")
    sys.exit(1 if failures else 0)
except Exception:
    traceback.print_exc()
    sys.exit(1)

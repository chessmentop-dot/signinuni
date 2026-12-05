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

    # نقش‌ها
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

    print(f"\n====== CI smoke: {'ALL OK' if not failures else 'FAILURES: ' + ', '.join(failures)} ======")
    sys.exit(1 if failures else 0)
except Exception:
    traceback.print_exc()
    sys.exit(1)

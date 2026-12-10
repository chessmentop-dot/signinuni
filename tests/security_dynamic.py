"""تست امنیتی داینامیک سامانه — پاسخ به سؤال «آیا بارکد جعلی می‌شود ساخت؟» و بیشتر.

اجرا: python3 tests/security_dynamic.py
سناریوها: بارکد/توکن جعلی، brute-force توکن، replay، احراز هویت و نقش‌ها،
CSRF، XSS، محدودسازی نرخ و XFF، سشن، آپلود، CSV injection، هدرهای امنیتی.
"""
import io
import os
import re
import secrets
import sys
import tempfile

tmp = tempfile.mkdtemp(prefix='signinuni-sec-')
os.environ['DATABASE_PATH'] = os.path.join(tmp, 'sec.db')
os.environ['DATA_DIR'] = tmp
os.environ['UPLOAD_DIR'] = os.path.join(tmp, 'uploads')

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import create_app  # noqa: E402
from app.models import db, Ticket, Registration, ScanLog, utcnow  # noqa: E402
from app.helpers import (client_real_ip, gen_ticket_token, ticket_code_from_id,
                         rate_limiter)  # noqa: E402

app = create_app()
client = app.test_client()
anon = app.test_client()
fails = []
passes = 0


def check(name, cond, extra=''):
    global passes
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f' — {extra}' if extra and not cond else ''))
    if cond:
        passes += 1
    else:
        fails.append(name)


def csrf(sess, path='/login'):
    r = sess.get(path)
    m = re.search(r'name="csrf-token" content="([^"]+)"', r.text)
    return m.group(1) if m else ''


# ================================================== راه‌اندازی: مدیر، اپراتور، مراسم
c = csrf(client, '/setup')
client.post('/setup', data={'_csrf': c, 'username': 'admin', 'name': 'Admin',
                            'password': 'pass12345678', 'password2': 'pass12345678'})
client.post('/login', data={'_csrf': csrf(client, '/login'), 'username': 'admin',
                            'password': 'pass12345678'})
c = csrf(client, '/admin/dashboard')

r = client.post('/admin/users/create', data={'_csrf': c, 'username': 'gate1',
                                             'name': 'مسئول ورودی', 'role': 'operator',
                                             'password': 'gatepass1234'},
                follow_redirects=True)
check('operator created', 'gate1' in r.text)

fields = [
    {'key': 'f_name', 'label': 'نام و نام خانوادگی', 'type': 'text', 'required': True,
     'active': True, 'help': '', 'maxlength': 100, 'options': []},
    {'key': 'f_ref', 'label': 'شماره سند یا شماره مرجع', 'type': 'payment_ref',
     'required': True, 'active': True, 'help': '', 'maxlength': 100, 'options': []},
    {'key': 'f_phone', 'label': 'شماره موبایل', 'type': 'phone', 'required': True,
     'active': True, 'help': '', 'maxlength': 11, 'options': []},
]
r = client.post('/admin/events/new', data={'_csrf': c, 'title': 'جشن پایان ترم',
                                           'capacity': '500', 'is_active': 'on'},
                follow_redirects=False)
eid = re.search(r'/admin/events/(\d+)/form', r.headers['Location']).group(1)
client.post(f'/admin/events/{eid}/form/save', headers={'X-CSRF-Token': c},
            json={'title': 'فرم جشن', 'description': '', 'success_message': '',
                  'deadline': '', 'allow_duplicate_payment_ref': True,
                  'prevent_duplicate_mobile': False, 'fields': fields})

c2 = csrf(client, f'/e/{eid}/register')


def register(name, ref, phone):
    return client.post(f'/e/{eid}/register',
                       data={'_csrf': c2, 'f_name': name, 'f_ref': ref, 'f_phone': phone})


# ================================================== بخش A — بارکد/توکن جعلی
register('علی تستی', 'REF100', '09120000001')
with app.app_context():
    reg = Registration.query.filter_by(event_id=int(eid)).first()
    reg.payment_status = 'approved'
    reg.reviewed_at = utcnow()
    t = Ticket(registration_id=reg.id, event_id=reg.event_id, token=gen_ticket_token(),
               status='issued', issued_at=utcnow(), code='PENDING-00000000')
    db.session.add(t)
    db.session.flush()
    t.code = ticket_code_from_id(t.id)
    db.session.commit()
    real_token = t.token
    tid = t.id


def gate_scan(tok, **kw):
    rate_limiter._buckets.clear()   # تست مستقل از سقف ۲۴۰/دقیقه اسکن
    return gate.post('/api/scan', headers={'X-CSRF-Token': cg}, json={'token': tok, **kw})


# اپراتور در سشن جدا + توکن CSRF تازه پس از لاگین (session.clear می‌شود)
gate = app.test_client()
gate.post('/login', data={'_csrf': csrf(gate, '/login'), 'username': 'gate1',
                          'password': 'gatepass1234'})
cg = csrf(gate, '/scan')

# ۱) اسکن بدون ورود — مسئول نشده اصلاً حق ثبت ورود ندارد (CSRF یا احراز هویت جلویش را می‌گیرد)
r = anon.post('/api/scan', json={'token': real_token})
check('scan without login blocked', r.status_code in (400, 401), str(r.status_code))

# ۲) توکن کاملاً تصادفی (معمول‌ترین «ساخت بارکد جعلی»)
r = gate_scan('A' * 32)
check('forged random token rejected', r.get_json()['result'] == 'invalid')

# ۳) تغییر یک کاراکتر از توکن واقعی در همهٔ موقعیت‌ها
mutants = [real_token[:i] + ('X' if real_token[i] != 'X' else 'z') + real_token[i + 1:]
           for i in range(len(real_token))]
bad = [mt for mt in mutants if gate_scan(mt).get_json()['result'] == 'ok']
check('mutated real tokens all rejected', not bad, f'{len(bad)} mutant accepted')

# ۴) فرمت‌های فریبنده — کد بلیت و PENDING نباید اسکن‌پذیر باشند
check('PENDING-style code not scannable', gate_scan('PENDING-abcd1234').get_json()['result'] == 'invalid')
check('ticket code not scannable', gate_scan('TKT-000001').get_json()['result'] == 'invalid')
check('short token rejected', gate_scan('0000').get_json()['result'] == 'invalid')
check('html token rejected', gate_scan('<script>alert(1)</script>').get_json()['result'] == 'invalid')
check('token+suffix rejected', gate_scan(real_token + 'extra').get_json()['result'] == 'invalid')
check('uppercase token rejected', gate_scan(real_token.upper()).get_json()['result'] == 'invalid')

# ۵) نمونهٔ عملی brute-force: ۳۰۰۰ حدس تصادفی — هیچ‌کدام معتبر نمی‌شود
guess_ok = sum(1 for _ in range(3000)
               if gate_scan('Ab1_-zZ0O' + secrets.token_urlsafe(24)).get_json()['result'] == 'ok')
check('3000 brute-force guesses all invalid', guess_ok == 0)

# ۶) توکن واقعی فقط یک‌بار؛ replay ورود دوم نمی‌دهد
r = gate_scan(real_token)
check('real token accepted once', r.get_json()['result'] == 'ok', str(r.get_json()))
check('replay rejected as used', gate_scan(real_token).get_json()['result'] == 'used')
check('wrong event filter respected',
      gate_scan(real_token, event_id=99999).get_json()['result'] == 'wrong_event')

with app.app_context():
    t = db.session.get(Ticket, tid)
    check('ticket marked used exactly once', t.status == 'used')
    check('forged attempts logged for audit',
          ScanLog.query.filter_by(result='invalid').count() >= 3000)

# ================================================== بخش B — نقش‌ها و دسترسی
gate2 = app.test_client()
gate2.post('/login', data={'_csrf': csrf(gate2, '/login'), 'username': 'gate1',
                           'password': 'gatepass1234'})
for path, name in [('/admin/registrations', 'operator→list 403'),
                   ('/admin/registrations/export.csv', 'operator→export 403'),
                   ('/admin/settings', 'operator→settings 403'),
                   ('/admin/users', 'operator→users 403'),
                   ('/admin/reconciliation', 'operator→recon 403'),
                   (f'/admin/events/{eid}/form', 'operator→form 403')]:
    rr = gate2.get(path)
    check(name, rr.status_code == 403, str(rr.status_code))

# ================================================== بخش C — CSRF، هدرها، کوکی، سشن
r = anon.post('/login', data={'username': 'admin', 'password': 'x'})
check('login without csrf 400', r.status_code == 400)
r = anon.post('/api/scan', json={'token': 'x' * 32})
check('scan without csrf 400', r.status_code == 400)

r = anon.get('/login')
check('security headers set',
      r.headers.get('X-Content-Type-Options') == 'nosniff'
      and r.headers.get('X-Frame-Options') == 'DENY'
      and r.headers.get('Referrer-Policy') == 'strict-origin-when-cross-origin')

r = anon.post('/login', data={'_csrf': csrf(anon, '/login'), 'username': 'admin',
                              'password': 'pass12345678'})
sc = r.headers.get('Set-Cookie', '')
check('session cookie HttpOnly+SameSite', 'HttpOnly' in sc and 'SameSite=Lax' in sc, sc)

anon.set_cookie('session', 'tampered.payload.value')
r = anon.get('/admin/registrations')
check('tampered session cookie treated as guest', r.status_code == 302)
anon2 = app.test_client()

# ================================================== بخش D — XSS و CSV injection
payload = '<script>alert(1)</script><img src=x onerror=alert(2)>'
register(payload, 'REFXSS1', '09120000002')
register('=HYPERLINK("http://evil.com","Hacked")', 'REFCSV1', '09120000004')

r = client.get('/admin/registrations')
check('xss payload escaped in admin list', '<script>alert(1)</script>' not in r.text
      and '&lt;script&gt;' in r.text)

with app.app_context():
    r2 = Registration.query.filter_by(payment_ref='REFXSS1').first()
    at2 = r2.access_token
r = anon2.get(f'/status/{at2}')
check('xss escaped on public status page', '<script>alert(1)</script>' not in r.text
      and '&lt;script&gt;' in r.text)

r = client.post('/admin/settings', data={'_csrf': c, 'app_name': 'سامانه',
                                         'tagline': 'ثبت‌نام',
                                         'about_text': '<script>alert(3)</script>متن',
                                         'creator_name': 'رضا باهنر',
                                         'footer_text': 'دانشگاه جهرم'},
                follow_redirects=True)
r = anon2.get('/about')
check('about_text escaped', '<script>alert(3)</script>' not in r.text)

r = client.get('/admin/registrations/export.csv')
check('csv export escapes formula injection', "'=HYPERLINK" in r.text
      and r.text.split("'=HYPERLINK")[0].count('=HYPERLINK') == 0)

# ================================================== بخش E — brute-force و XFF و نرخ ثبت‌نام
# یونیت: client_real_ip — XFF فقط از پروکسی خصوصی پذیرفته می‌شود
# (۸.۸.۸.۸ آی‌پی واقعاً عمومی است؛ بازه‌های TEST-NET در پایتون جزو خصوصی‌ها شمرده می‌شوند)
with app.test_request_context('/', environ_overrides={'REMOTE_ADDR': '8.8.8.8'},
                              headers={'X-Forwarded-For': '10.9.9.9'}):
    check('XFF from public IP ignored', client_real_ip() == '8.8.8.8', client_real_ip())
with app.test_request_context('/', environ_overrides={'REMOTE_ADDR': '127.0.0.1'},
                              headers={'X-Forwarded-For': '10.9.9.9'}):
    check('XFF from proxy private accepted', client_real_ip() == '10.9.9.9', client_real_ip())
with app.test_request_context('/', environ_overrides={'REMOTE_ADDR': '8.8.8.8'},
                              headers={'X-Forwarded-For': 'not-an-ip'}):
    check('malformed XFF ignored', client_real_ip() == '8.8.8.8', client_real_ip())

bf = app.test_client()
tot_429 = 0
for i in range(12):
    r = bf.post('/login',
                data={'_csrf': csrf(bf, '/login'), 'username': 'admin',
                      'password': 'wrongpass'})
    if r.status_code == 429:
        tot_429 += 1
check('login brute-force blocked after 10 tries', tot_429 >= 2, f'429s={tot_429}')

reg429 = 0
for i in range(25):
    r = register(f'کاربر {i}', f'RB{i}', f'0913000{i:04d}')
    if r.status_code == 429:
        reg429 += 1
check('registration rate limit kicks in', reg429 >= 1, f'429s={reg429}')

# ================================================== بخش F — آپلود: سقف xlsx و فیلترها
import openpyxl  # noqa: E402
wb = openpyxl.Workbook()
ws = wb.active
ws.append(['تاریخ', 'شرح', 'واریز', 'برداشت'])
for i in range(21000):
    ws.append(['1404-01-01', f'tr{i}', 1000 + i, ''])
buf = io.BytesIO()
wb.save(buf)
buf.seek(0)
r = client.post('/admin/reconciliation/upload',
                data={'_csrf': c, 'event_id': '', 'file': (buf, 'big.xlsx')},
                content_type='multipart/form-data', follow_redirects=True)
check('oversized xlsx rejected', 'بیش از حد بزرگ' in r.text)

r = anon2.get('/uploads/..%2fsecret.txt')
check('uploads traversal blocked', r.status_code in (404, 400))
r = anon2.get('/uploads/zzzz.txt')
check('uploads ext filter', r.status_code == 404)

# ================================================== بخش G — ابطال سشن سمت سرور
lo = app.test_client()
lo.post('/login', data={'_csrf': csrf(lo, '/login'), 'username': 'admin',
                        'password': 'pass12345678'})
lo.post('/logout', data={'_csrf': csrf(lo, '/admin/dashboard')})
r = lo.get('/admin/registrations')
check('logout invalidates session server-side', r.status_code == 302)

print(f"\n====== SECURITY DYNAMIC: {passes} passed, {len(fails)} failed")
if fails:
    print('FAILURES:', fails)
sys.exit(1 if fails else 0)

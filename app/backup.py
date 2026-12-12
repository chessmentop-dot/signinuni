"""پشتیبان‌گیری و بازیابی کامل سامانه + خروجی آفلاین بلیت‌ها — فقط مدیر ارشد.

طرح امنیتی:
  * همهٔ مسیرها roles_required(ROLE_SUPER_ADMIN) + CSRF سراسری + محدودسازی نرخ.
  * فایل پشتیبان = zip شامل database.sqlite (اسنپ‌شات سازگار با API بکاپ sqlite)،
    uploads/، secret_key و manifest.json (نسخه، تعدادها، sha256 هر جزء).
  * بازیابی: اعتبارسنجی سخت‌گیرانهٔ zip (ضد zip-slip و zip-bomb)، کنترل checksum
    دیتابیس و تعداد رکوردها با manifest، گرفتن «پشتیبان ایمنی» از وضعیت فعلی
    پیش از هر تغییری، سپس تعویض اتمیک فایل دیتابیس و آپلودها.
  * خروجی آفلاین: فقط sha256 توکن بلیت‌ها — توکن خام هرگز از سامانه خارج نمی‌شود
    تا لو رفتن فایل، امکان ساخت بارکد معتبر ندهد.
"""
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import tempfile
import zipfile
from datetime import timedelta

from flask import (Blueprint, current_app, flash, g, redirect, render_template,
                   request, send_file, url_for)

from .auth import roles_required
from .helpers import log_action, rate_limiter
from .models import (db, Event, Registration, Ticket, utcnow,
                     ROLE_SUPER_ADMIN)

bp = Blueprint('backup', __name__)

BACKUP_TYPE = 'signinuni-backup'
OFFLINE_TYPE = 'signinuni-offline-tickets'
SCHEMA_VERSION = 1

RESTORE_CONFIRM_TEXT = 'بازیابی'
UPLOAD_NAME_RE = re.compile(r'uploads/[A-Za-z0-9._-]{1,200}$')
ROOT_NAME_RE = re.compile(r'[A-Za-z0-9._-]{1,120}$')
MAX_ZIP_ENTRIES = 50000


def _env_int(name, default):
    try:
        return int(os.environ.get(name, str(default)))
    except (TypeError, ValueError):
        return default


def _sha256_file(path, chunk=1024 * 1024):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        while True:
            block = f.read(chunk)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


def _table_counts(sqlite_path):
    """شمارش رکورد هر جدول در فایل sqlite — خروجی: (counts, error)."""
    con = sqlite3.connect(sqlite_path)
    try:
        cur = con.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table' "
                    "AND name NOT LIKE 'sqlite_%'")
        tables = sorted(r[0] for r in cur.fetchall())
        counts = {}
        for t in tables:
            if not re.match(r'^[A-Za-z0-9_]+$', t):
                return None, f'نام جدول نامعتبر است: {t}'
            cur.execute(f'SELECT COUNT(*) FROM "{t}"')
            counts[t] = cur.fetchone()[0]
        cur.execute('PRAGMA integrity_check')
        if cur.fetchone()[0] != 'ok':
            return None, 'فایل دیتابیس آسیب‌دیده است (integrity_check ناموفق).'
        return counts, None
    finally:
        con.close()


def _snapshot_db(dest_path):
    """اسنپ‌شات سازگار از دیتابیس زنده با API بکاپ sqlite (حتی هم‌زمان با نوشتن‌ها)."""
    src = sqlite3.connect(current_app.config['DATABASE_PATH'])
    try:
        dst = sqlite3.connect(dest_path)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()


def _zip_upload_stats(upload_dir):
    files = []
    total = 0
    for name in sorted(os.listdir(upload_dir)) if os.path.isdir(upload_dir) else []:
        path = os.path.join(upload_dir, name)
        if os.path.isfile(path):
            size = os.path.getsize(path)
            files.append({'name': name, 'bytes': size, 'sha256': _sha256_file(path)})
            total += size
    return files, total


# ================================================================== صفحه پنل
@bp.route('/admin/backup', methods=['GET'])
@roles_required(ROLE_SUPER_ADMIN)
def backup_page():
    db_path = current_app.config['DATABASE_PATH']
    upload_dir = current_app.config['UPLOAD_DIR']
    db_size = os.path.getsize(db_path) if os.path.exists(db_path) else 0
    uploads, uploads_bytes = [], 0
    if os.path.isdir(upload_dir):
        for name in os.listdir(upload_dir):
            path = os.path.join(upload_dir, name)
            if os.path.isfile(path):
                uploads.append(name)
                uploads_bytes += os.path.getsize(path)
    counts, _err = _table_counts(db_path) if db_size else ({}, None)
    events = Event.query.order_by(Event.created_at.desc()).all()
    max_upload_mb = current_app.config['MAX_CONTENT_LENGTH'] // (1024 * 1024)
    return render_template(
        'admin/backup.html',
        db_size=db_size, uploads_count=len(uploads), uploads_bytes=uploads_bytes,
        counts=counts or {}, events=events, max_upload_mb=max_upload_mb,
        confirm_text=RESTORE_CONFIRM_TEXT,
        offline_total=Ticket.query.count(),
    )


# ================================================================== دانلود بکاپ
@bp.route('/admin/backup/download')
@roles_required(ROLE_SUPER_ADMIN)
def backup_download():
    if not rate_limiter.allow(f'backup-dl:{g.user.id}', limit=6, window_s=600):
        flash('دریافت پشتیبان زیاد است؛ چند دقیقه بعد تلاش کنید.', 'error')
        return redirect(url_for('backup.backup_page'))

    upload_dir = current_app.config['UPLOAD_DIR']
    data_dir = current_app.config['DATA_DIR']
    td = tempfile.mkdtemp(prefix='signinuni-backup-')
    try:
        snap = os.path.join(td, 'database.sqlite')
        _snapshot_db(snap)
        counts, err = _table_counts(snap)
        if err:
            flash(f'اسنپ‌شات دیتابیس سالم نیست: {err}', 'error')
            shutil.rmtree(td, ignore_errors=True)
            return redirect(url_for('backup.backup_page'))

        files, files_bytes = _zip_upload_stats(upload_dir)
        secret_path = os.path.join(data_dir, 'secret_key')
        has_secret = os.path.isfile(secret_path)
        manifest = {
            'type': BACKUP_TYPE,
            'schema_version': SCHEMA_VERSION,
            'created_at': utcnow().isoformat(),
            'database': {'bytes': os.path.getsize(snap), 'sha256': _sha256_file(snap),
                         'tables': counts},
            'uploads': {'count': len(files), 'bytes': files_bytes, 'files': files},
            'has_secret_key': has_secret,
        }

        zip_path = os.path.join(td, 'backup.zip')
        with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            z.write(snap, 'database.sqlite')
            z.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False, indent=1))
            if has_secret:
                z.write(secret_path, 'secret_key')
            for f in files:
                z.write(os.path.join(upload_dir, f['name']), 'uploads/' + f['name'])

        log_action('backup_download', entity_type='system',
                   details={'tables': counts, 'uploads': len(files)})
        db.session.commit()

        stamp = utcnow().strftime('%Y%m%d-%H%M%S')
        resp = send_file(zip_path, as_attachment=True,
                         download_name=f'signinuni-backup-{stamp}.zip',
                         mimetype='application/zip')

        @resp.call_on_close
        def _cleanup():
            shutil.rmtree(td, ignore_errors=True)

        return resp
    except Exception:
        shutil.rmtree(td, ignore_errors=True)
        raise


# ================================================================== بازیابی
class RestoreError(Exception):
    pass


@bp.route('/admin/backup/restore', methods=['POST'])
@roles_required(ROLE_SUPER_ADMIN)
def backup_restore():
    if not rate_limiter.allow(f'backup-restore:{g.user.id}', limit=3, window_s=600):
        flash('تلاش‌های بازیابی زیاد است؛ چند دقیقه بعد امتحان کنید.', 'error')
        return redirect(url_for('backup.backup_page'))

    if (request.form.get('confirm_text') or '').strip() != RESTORE_CONFIRM_TEXT:
        flash('برای بازیابی باید عبارت تأیید را دقیقاً وارد کنید.', 'error')
        return redirect(url_for('backup.backup_page'))

    f = request.files.get('file')
    if f is None or not (f.filename or '').lower().endswith('.zip'):
        flash('فایل پشتیبان (zip) را انتخاب کنید.', 'error')
        return redirect(url_for('backup.backup_page'))

    td = tempfile.mkdtemp(prefix='signinuni-restore-')
    try:
        summary = _do_restore(f, td)
        log_action('backup_restore', entity_type='system', details=summary)
        db.session.commit()
        flash('بازیابی کامل انجام شد. ' + summary['flash'], 'success')
        flash('اگر نشست شما باطل شده باشد، دوباره وارد شوید.', 'warn')
        return redirect(url_for('backup.backup_page'))
    except RestoreError as e:
        db.session.rollback()
        flash(f'بازیابی انجام نشد: {e}', 'error')
        return redirect(url_for('backup.backup_page'))
    finally:
        shutil.rmtree(td, ignore_errors=True)


def _do_restore(f, td):
    """کل مسیر اعتبارسنجی + اعمال بازیابی. هر ایرادی → RestoreError."""
    max_upload = current_app.config['MAX_CONTENT_LENGTH']
    max_uncompressed = _env_int('BACKUP_MAX_UNCOMPRESSED', 3 * 1024 * 1024 * 1024)

    zpath = os.path.join(td, 'backup.zip')
    f.save(zpath)
    if os.path.getsize(zpath) > max_upload:
        raise RestoreError('حجم فایل از سقف مجاز فراتر است.')

    # ── فهرست ورودی‌های zip — ضد zip-slip و zip-bomb (بدون استخراج)
    try:
        z = zipfile.ZipFile(zpath)
    except zipfile.BadZipFile:
        raise RestoreError('فایل zip معتبر نیست.')
    with z:
        infos = z.infolist()
        if len(infos) > MAX_ZIP_ENTRIES:
            raise RestoreError('فایل پشتیبان بیش از حد ورودی دارد.')
        total = 0
        names = []
        for info in infos:
            name = info.filename
            if name.startswith('/') or '..' in name or ':' in name:
                raise RestoreError(f'مسیر نامعتبر در فایل: {name}')
            if not (ROOT_NAME_RE.fullmatch(name) or UPLOAD_NAME_RE.fullmatch(name)):
                raise RestoreError(f'نام فایل در پشتیبان مجاز نیست: {name}')
            total += info.file_size
            if total > max_uncompressed:
                raise RestoreError('حجم باز‌شدهٔ پشتیبان از سقف مجاز فراتر است.')
            names.append(name)
        for required in ('manifest.json', 'database.sqlite'):
            if required not in names:
                raise RestoreError(f'فایل {required} در پشتیبان نیست.')

        # ── manifest
        try:
            manifest = json.loads(z.read('manifest.json').decode('utf-8'))
        except Exception:
            raise RestoreError('manifest.json خوانده نشد.')
        if manifest.get('type') != BACKUP_TYPE:
            raise RestoreError('این فایل پشتیبان این سامانه نیست.')
        if manifest.get('schema_version') != SCHEMA_VERSION:
            raise RestoreError('نسخهٔ ساختار پشتیبان با نسخهٔ برنامه همخوان نیست؛ '
                               'ابتدا برنامه را به نسخهٔ متناسب به‌روزرسانی کنید.')
        dbinfo = manifest.get('database') or {}
        upinfo = manifest.get('uploads') or {}

        # ── استخراج انتخابی
        z.extract('database.sqlite', td)
        db_file = os.path.join(td, 'database.sqlite')
        if os.path.getsize(db_file) != dbinfo.get('bytes') or \
                _sha256_file(db_file) != dbinfo.get('sha256'):
            raise RestoreError('فایل دیتابیس با manifest همخوان نیست (checksum).')

        staged_uploads = os.path.join(td, 'staged_uploads')
        os.makedirs(staged_uploads, exist_ok=True)
        expected = {fx['name']: fx for fx in (upinfo.get('files') or [])}
        for name in names:
            if not name.startswith('uploads/'):
                continue
            short = name[len('uploads/'):]
            z.extract(name, td)
            src = os.path.join(td, name)
            if short not in expected or _sha256_file(src) != expected[short]['sha256']:
                raise RestoreError(f'فایل آپلودی {short} با manifest همخوان نیست.')
            shutil.move(src, os.path.join(staged_uploads, short))
        if len(expected) != len(os.listdir(staged_uploads)):
            raise RestoreError('فایل‌های آپلودی ناقص است.')

        # ── سلامت و محتوای دیتابیس
        counts, err = _table_counts(db_file)
        if err:
            raise RestoreError(err)
        if counts != (dbinfo.get('tables') or {}):
            raise RestoreError('تعداد رکوردهای دیتابیس با manifest همخوان نیست.')
        for required_table in ('users', 'events', 'registrations', 'tickets'):
            if required_table not in counts:
                raise RestoreError(f'جدول {required_table} در پشتیبان نیست.')

        secret_file = None
        if manifest.get('has_secret_key'):
            z.extract('secret_key', td)
            secret_file = os.path.join(td, 'secret_key')
            if not ROOT_NAME_RE.fullmatch('secret_key') or \
                    os.path.getsize(secret_file) > 4096:
                raise RestoreError('فایل secret_key نامعتبر است.')

    # ── پشتیبان ایمنی از وضعیت فعلی (پیش از هر تغییری)
    data_dir = current_app.config['DATA_DIR']
    safety = os.path.join(data_dir, 'pre_restore',
                          utcnow().strftime('%Y%m%d-%H%M%S'))
    os.makedirs(safety, exist_ok=True)
    _snapshot_db(os.path.join(safety, 'database.sqlite'))
    cur_uploads = current_app.config['UPLOAD_DIR']
    if os.path.isdir(cur_uploads):
        shutil.copytree(cur_uploads, os.path.join(safety, 'uploads'),
                        dirs_exist_ok=True, ignore_dangling_symlinks=True)
    cur_secret = os.path.join(data_dir, 'secret_key')
    if os.path.isfile(cur_secret):
        shutil.copy2(cur_secret, os.path.join(safety, 'secret_key'))

    # ── اعمال: تعویض دیتابیس (کپی هم‌درایه + جایگزینی اتمیک)
    db_path = current_app.config['DATABASE_PATH']
    staged_db = db_path + '.restore-tmp'
    shutil.copy2(db_file, staged_db)
    os.replace(staged_db, db_path)
    for ext in ('-wal', '-shm'):
        try:
            os.remove(db_path + ext)
        except FileNotFoundError:
            pass

    # ── اعمال: secret_key و آپلودها
    if secret_file is not None:
        staged_key = cur_secret + '.restore-tmp'
        shutil.copy2(secret_file, staged_key)
        os.replace(staged_key, cur_secret)
        os.chmod(cur_secret, 0o600)
    os.makedirs(cur_uploads, exist_ok=True)
    for name in os.listdir(cur_uploads):
        path = os.path.join(cur_uploads, name)
        if os.path.isfile(path):
            os.remove(path)
    for name in os.listdir(staged_uploads):
        shutil.move(os.path.join(staged_uploads, name),
                    os.path.join(cur_uploads, name))

    return {'created_at': manifest.get('created_at'),
            'tables': counts,
            'uploads_restored': len(expected),
            'safety_backup': os.path.relpath(safety, data_dir),
            'flash': f"تعداد رکوردها: {json.dumps(counts, ensure_ascii=False)} — "
                     f"فایل آپلودی: {len(expected)} — "
                     f"پشتیبان ایمنی وضعیت قبلی در data/{os.path.relpath(safety, data_dir)}"}


# ================================================================== خروجی آفلاین
@bp.route('/admin/backup/offline-export', methods=['POST'])
@roles_required(ROLE_SUPER_ADMIN)
def offline_export():
    if not rate_limiter.allow(f'offline-export:{g.user.id}', limit=10, window_s=600):
        flash('درخواست‌های خروجی زیاد است؛ کمی صبر کنید.', 'error')
        return redirect(url_for('backup.backup_page'))

    event = Event.query.get_or_404(request.form.get('event_id', type=int))
    include_names = request.form.get('include_names') == 'on'

    rows = (db.session.query(Ticket, Registration)
            .outerjoin(Registration, Ticket.registration_id == Registration.id)
            .filter(Ticket.event_id == event.id)
            .order_by(Ticket.id)
            .all())

    tickets = []
    for t, reg in rows:
        item = {
            'h': hashlib.sha256(t.token.encode('utf-8')).hexdigest(),
            'c': t.code,
            's': t.status,
            'u': t.used_at.isoformat() if t.used_at else '',
            'r': reg.code if reg else '',
        }
        if include_names:
            item['n'] = (reg.display_name or '') if reg else ''
        tickets.append(item)

    payload = {
        'type': OFFLINE_TYPE,
        'schema': 1,
        'exported_at': utcnow().isoformat(),
        'include_names': include_names,
        'event': {'id': event.id, 'title': event.title},
        'tickets': tickets,
    }
    payload['checksum'] = hashlib.sha256(
        json.dumps(payload['tickets'], sort_keys=True, ensure_ascii=False,
                   separators=(',', ':')).encode('utf-8')).hexdigest()

    log_action('offline_export', entity_type='event', entity_id=event.id,
               details={'tickets': len(tickets), 'include_names': include_names})
    db.session.commit()

    stamp = utcnow().strftime('%Y%m%d-%H%M%S')
    buf = io.BytesIO(json.dumps(payload, ensure_ascii=False, indent=1).encode('utf-8'))
    return send_file(buf, as_attachment=True,
                     download_name=f'offline-tickets-event{event.id}-{stamp}.json',
                     mimetype='application/json')

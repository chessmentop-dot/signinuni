"""موتور تطبیق واریزی‌ها (Reconciliation Engine).

گزارش حساب بانکی ادمین (xlsx) را به تراکنش‌های ساختاریافته تبدیل می‌کند و
ثبت‌نام‌های سامانه را بر اساس چند شواهد با هر تراکنش مقایسه می‌کند:

- شماره سند، شماره مرجع (ش م)، شماره پیگیری (ش پ) و شماره سندِ داخل شرح
- شباهت نام واریزکننده («بنام: …» در شرح) با نام ثبت‌نام

برچسب‌های نتیجه (فقط پیش‌نمایش — هیچ تغییری بدون تأیید ادمین اعمال نمی‌شود):
- match      → «تطبیق قطعی»    : شماره واردشده دقیقاً با یکی از شماره‌های واریزی برابر است
- likely     → «تطبیق احتمالی» : نام دقیقاً/بسیار مشابه + شماره نزدیک (احتمال تایپ اشتباه)
- suspicious → «مشکوک»         : نام مشابه ولی شماره نامنطبق، یا چند ثبت‌نام به یک واریزی اشاره می‌کنند
- mismatch   → «عدم تطبیق»     : هیچ شواهد معناداری پیدا نشد
- no_doc     → «بدون سند»      : کاربر شماره‌ای وارد نکرده است
"""
import csv
import io
import json
import re
from difflib import SequenceMatcher

import openpyxl

from .helpers import normalize_doc_number

MAX_TXS = 5000            # سقف تراکنش واریزی در هر بار آپلود
MAX_SHEET_ROWS = 20000    # سقف ردیف فایل ورودی — محافظت ضد zip-bomb
NEAR_DIST_LONG = 2        # حداکثر اختلاف نویسه برای شماره‌های ≥ ۹ رقم
NEAR_DIST_SHORT = 1       # حداکثر اختلاف نویسه برای شماره‌های کوتاه‌تر (کاهش اشتباه)
NEAR_MIN_LEN = 6          # شماره کوتاه‌تر از این، «نزدیک» حساب نمی‌شود
NAME_EXACT = 1.0
NAME_STRONG = 0.85
NAME_PARTIAL = 0.75

DOC_MATCH_MATCH = 'match'
DOC_MATCH_LIKELY = 'likely'
DOC_MATCH_SUSPICIOUS = 'suspicious'
DOC_MATCH_MISMATCH = 'mismatch'
DOC_MATCH_NODOC = 'no_doc'

# ---------------------------------------------------------------- نرمال‌سازی متن فارسی
_FA_DIGITS = str.maketrans('۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩', '01234567890123456789')
_FA_LETTERS = str.maketrans({'ي': 'ی', 'ك': 'ک', 'ة': 'ه', 'أ': 'ا', 'إ': 'ا',
                             'ؤ': 'و', 'ٱ': 'ا', '۔': ''})
_DIACRITICS_RE = re.compile(r'[\u064B-\u065F\u0670\u0640]')   # اعراب و کشیده
_SPACE_RE = re.compile(r'[\s\u200c\u200e\u200f\u202a-\u202d]+')


def normalize_fa_text(value):
    """یک‌سان‌سازی متن فارسی برای مقایسه: ارقام/حروف عربی→فارسی، حذف اعراب و نیم‌فاصله."""
    if not value:
        return ''
    s = str(value).translate(_FA_DIGITS).translate(_FA_LETTERS)
    s = _DIACRITICS_RE.sub('', s)
    return _SPACE_RE.sub(' ', s).strip()


def _key_of_name(value):
    """کلید مقایسه نام — بدون هیچ فاصله‌ای (بانک‌ها «سیدهزهرا» را چسبیده می‌نویسند)."""
    return _SPACE_RE.sub('', normalize_fa_text(value))


def name_similarity(a, b):
    """ضریب شباهت دو نام (۰ تا ۱) — مقایسه بدون فاصله با SequenceMatcher."""
    ka, kb = _key_of_name(a), _key_of_name(b)
    if not ka or not kb:
        return 0.0
    if ka == kb:
        return NAME_EXACT
    return SequenceMatcher(None, ka, kb).ratio()


def normalize_number_token(value):
    """نرمال‌سازی شماره‌ها: ارقام فارسی→انگلیسی و حذف جداکننده‌ها (فارسی ↔ انگلیسی یکنواخت)."""
    return normalize_doc_number(value)


# ---------------------------------------------------------------- فاصله ویرایشی (شماره‌ها)
def edit_distance_leq(a, b, limit):
    """آیا فاصله ویرایشی a و b حداکثر limit است؟ (کوتاه‌مسیر با خروج زودهنگام)"""
    if abs(len(a) - len(b)) > limit:
        return False
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        best = i
        for j, cb in enumerate(b, 1):
            v = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
            cur.append(v)
            best = min(best, v)
        if best > limit:
            return False
        prev = cur
    return prev[-1] <= limit


def near_number_hit(ref_norm, numbers):
    """نزدیک‌ترین شمارهٔ تراکنش به ref (خطای تایپ) — برمی‌گرداند (شماره, فاصله) یا None."""
    if not ref_norm or len(ref_norm) < NEAR_MIN_LEN:
        return None
    limit = NEAR_DIST_LONG if len(ref_norm) >= 9 else NEAR_DIST_SHORT
    best = None
    for n in numbers:
        if n == ref_norm:
            continue
        d_limit = limit if not best else min(limit, best[1] - 1)
        if d_limit < 0:
            break
        if edit_distance_leq(ref_norm, n, d_limit):
            d = _full_distance(ref_norm, n)
            if best is None or d < best[1]:
                best = (n, d)
    return best


def _full_distance(a, b):
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


# ---------------------------------------------------------------- پارس شرح بانک
_DESC_NAME_RE = re.compile(r'بنام:\s*(.+?)(?=\s+از\s+درگاه|\s+-\s+|$)')
_DESC_REF_RE = re.compile(r'ش\s*م\s*:\s*([0-9A-Za-z\-]+)')
_DESC_TRACK_RE = re.compile(r'ش\s*پ\s*:\s*([0-9A-Za-z\-]+)')
_DESC_DOC_RE = re.compile(r'شماره سند:\s*([0-9A-Za-z\-]+)')


def parse_description(desc):
    """استخراج نام واریزکننده، ش م، ش پ و شماره سند داخل شرح تراکنش."""
    out = {'name': '', 'ref': '', 'track': '', 'inner_doc': ''}
    if not desc:
        return out
    text = normalize_fa_text(desc)
    m = _DESC_NAME_RE.search(text)
    if m:
        out['name'] = m.group(1).strip(' -–')
    m = _DESC_REF_RE.search(text)
    if m:
        out['ref'] = normalize_number_token(m.group(1)) or ''
    m = _DESC_TRACK_RE.search(text)
    if m:
        out['track'] = normalize_number_token(m.group(1)) or ''
    m = _DESC_DOC_RE.search(text)
    if m:
        out['inner_doc'] = normalize_number_token(m.group(1)) or ''
    return out


# ---------------------------------------------------------------- خواندن فایل بانک
_HEADER_KEYS = (
    ('amount_in', 'واریز'),
    ('amount_out', 'برداشت'),
    ('kind', 'نوع'),
    ('desc', 'شرح'),
    ('doc', 'شماره سند'),
    ('date', 'تاریخ'),
    ('rowno', 'ردیف'),
)


def _clean_cell(value):
    if value is None or isinstance(value, bool):
        return ''
    return normalize_fa_text(value)


def _find_header(rows):
    """یافتن ردیف عنوان جدول تراکنش و نگاشت ستون‌ها (چیدمان ستون‌ها بین بانک‌ها فرق می‌کند)."""
    for i, row in enumerate(rows[:40]):
        cells = [_clean_cell(c) for c in row]
        if not any('شماره سند' in c for c in cells):
            continue
        if not any('واریز' in c or 'شرح' in c for c in cells):
            continue
        colmap = {}
        for idx, c in enumerate(cells):
            if not c:
                continue
            for key, needle in _HEADER_KEYS:
                if key not in colmap and needle in c:
                    colmap[key] = idx
                    break
        if 'doc' in colmap:
            return i, colmap
    return None, None


def _tx_numbers(tx):
    """همهٔ شماره‌های معتبر یک تراکنش (سند، سند داخل شرح، مرجع، پیگیری)."""
    return {n for n in (tx['doc'], tx['inner_doc'], tx['ref'], tx['track']) if n}


def parse_bank_file(file_storage):
    """خواندن گزارش حساب بانکی. خروجی: (payload, پیام خطا).

    payload: {'transactions': [...], 'numbers': [...], 'summary': {...}}
    اگر جدول عنوان تراکنش پیدا نشود، فایل به‌صورت «فهرست سادهٔ شماره سند» پردازش می‌شود
    تا قابلیت با فایل‌های متفاوت هم کار کند (تطبیق فقط دقیق).
    """
    filename = (file_storage.filename or '').lower()
    data = file_storage.read()

    rows = []
    too_big = False
    if filename.endswith('.csv'):
        text = data.decode('utf-8-sig', errors='replace')
        rows = [list(r) for r in csv.reader(io.StringIO(text))]
        if len(rows) > MAX_SHEET_ROWS:
            too_big = True
    elif filename.endswith('.xlsx'):
        try:
            wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except Exception:
            return None, 'فایل اکسل قابل خواندن نیست (فایل xlsx معتبر بارگذاری کنید).'
        try:
            # سقف ردیف — محافظت در برابر فایل‌های zip-bomb که حافظه را می‌بلعند
            for row in wb.active.iter_rows(values_only=True):
                if len(rows) >= MAX_SHEET_ROWS:
                    too_big = True
                    break
                rows.append(list(row))
        finally:
            wb.close()
    else:
        return None, 'فقط فایل Excel با فرمت xlsx یا فایل csv پذیرفته می‌شود.'
    if too_big:
        return None, f'فایل بانکی بیش از حد بزرگ است (حداکثر {MAX_SHEET_ROWS} ردیف).'

    hdr_idx, colmap = _find_header(rows)
    transactions = []
    numbers, seen_numbers = [], set()
    skipped_non_deposit = 0
    total_amount = 0

    def add_number(n):
        if n and n not in seen_numbers:
            seen_numbers.add(n)
            numbers.append(n)

    if hdr_idx is None:
        # حالت سازگاری: فایل فقط فهرست شماره سند است — مثل نسخهٔ قبلی، فقط تطبیق دقیق
        for row in rows:
            for value in row:
                n = normalize_number_token(value)
                if n:
                    add_number(n)
        for n in numbers:
            transactions.append({'idx': len(transactions) + 1, 'doc': n, 'inner_doc': '',
                                 'ref': '', 'track': '', 'name': '', 'amount': None,
                                 'date': '', 'kind': ''})
            if len(transactions) >= MAX_TXS:
                break
        summary = {'mode': 'plain_numbers', 'deposits': len(transactions),
                   'total_amount': None, 'skipped_non_deposit': 0,
                   'date_from': '', 'date_to': ''}
    else:
        for row_no, row in enumerate(rows[hdr_idx + 1:], hdr_idx + 2):
            def cell(key):
                idx = colmap.get(key)
                return row[idx] if idx is not None and idx < len(row) else None

            doc = normalize_number_token(cell('doc'))
            if not doc:
                continue   # ردیف‌های جمع/خالی انتهای فایل
            amount_in = cell('amount_in')
            try:
                amount_in = int(float(amount_in)) if amount_in is not None else 0
            except (TypeError, ValueError):
                amount_in = 0
            if not amount_in:
                skipped_non_deposit += 1    # برداشت یا مانده — واریزی نیست، شماره‌اش هم اعتبار ندارد
                continue
            desc = parse_description(_clean_cell(cell('desc')))
            tx = {
                'idx': len(transactions) + 1,
                'doc': doc,
                'inner_doc': desc['inner_doc'] if desc['inner_doc'] != doc else '',
                'ref': desc['ref'],
                'track': desc['track'],
                'name': desc['name'],
                'amount': amount_in,
                'date': _clean_cell(cell('date')),
                'kind': _clean_cell(cell('kind')),
                'row': row_no,
            }
            for n in _tx_numbers(tx):
                add_number(n)
            if tx['name']:
                tx['name_key'] = _key_of_name(tx['name'])
            total_amount += amount_in
            transactions.append(tx)
            if len(transactions) >= MAX_TXS:
                break
        dates = [t['date'] for t in transactions if t['date']]
        summary = {'mode': 'bank_statement', 'deposits': len(transactions),
                   'total_amount': total_amount,
                   'skipped_non_deposit': skipped_non_deposit,
                   'date_from': dates[-1] if dates else '',
                   'date_to': dates[0] if dates else ''}

    if not numbers:
        return None, ('هیچ شماره سند واریزی معتبری در فایل پیدا نشد '
                      '(فایل باید جدول تراکنش‌ها یا فهرست شماره سندها باشد).')
    return {'transactions': transactions, 'numbers': numbers, 'summary': summary}, None


# ---------------------------------------------------------------- تطبیق با ثبت‌نام‌ها
def _tx_label(tx):
    """توصیف کوتاه شماره‌ای تراکنش برای ذخیره در فلگ و نمایش."""
    parts = []
    if tx.get('doc'):
        parts.append('سند ' + tx['doc'])
    if tx.get('ref'):
        parts.append('مرجع ' + tx['ref'])
    if tx.get('track'):
        parts.append('پیگیری ' + tx['track'])
    if tx.get('inner_doc') and tx['inner_doc'] != tx.get('doc'):
        parts.append('سند داخلی ' + tx['inner_doc'])
    return ' — '.join(parts)


def _tx_brief(tx):
    parts = []
    if tx.get('name'):
        parts.append('واریزکننده: ' + tx['name'])
    label = _tx_label(tx)
    if label:
        parts.append(label)
    if tx.get('amount') is not None:
        parts.append('مبلغ: {:,} ریال'.format(tx['amount']))
    if tx.get('date'):
        parts.append('تاریخ: ' + tx['date'])
    return ' | '.join(parts)


def _detail(status, tx=None, extra=''):
    base = {'match': 'تطبیق قطعی', 'likely': 'تطبیق احتمالی',
            'suspicious': 'مشکوک', 'mismatch': 'عدم تطبیق',
            'no_doc': 'بدون شماره سند'}.get(status, status)
    if tx:
        return base + ' — ' + _tx_brief(tx) + ((' — ' + extra) if extra else '')
    return base + ((' — ' + extra) if extra else '')


def compute_groups(batch, regs):
    """تطبیق ثبت‌نام‌ها با تراکنش‌های ذخیره‌شدهٔ دسته — فقط محاسبه، بدون هیچ تغییر.

    regs: ثبت‌نام‌های غیرلغوشده در محدودهٔ دسته (دسته بر اساس status پرداخت تفکیک می‌کند)
    خروجی: {'groups': {برچسب: [reg, ...]}, 'meta': {reg_id: {...}}, 'unused': [...],
            'summary': {...}}
    """
    payload = {}
    try:
        payload = json.loads(batch.transactions_json or '{}')
    except ValueError:
        payload = {}
    txs = payload.get('transactions') or []
    summary = payload.get('summary') or {}
    if not txs:
        # سازگاری با دسته‌های نسخهٔ قبل (فقط شماره سند)
        try:
            nums = json.loads(batch.numbers_json or '[]')
        except ValueError:
            nums = []
        txs = [{'idx': i + 1, 'doc': n, 'inner_doc': '', 'ref': '', 'track': '',
                'name': '', 'amount': None, 'date': '', 'kind': ''} for i, n in enumerate(nums)]
        summary = {'mode': 'plain_numbers', 'deposits': len(txs), 'total_amount': None,
                   'skipped_non_deposit': 0, 'date_from': '', 'date_to': ''}
    tx_numbers = [_tx_numbers(t) for t in txs]

    pending, reviewed = [], []
    for reg in regs:
        (pending if reg.payment_status == 'pending' else reviewed).append(reg)

    # گذر ۱ — تطبیق دقیق شماره (سند / مرجع / پیگیری)
    exact_claim = {}          # tx_idx → reg
    best_exact = {}           # reg_id → (tx, matched_kind)
    for reg in pending:
        ref = normalize_number_token(reg.payment_ref or '')
        if not ref:
            continue
        for tx, nums in zip(txs, tx_numbers):
            if ref in nums:
                kind = ('شماره سند' if ref == tx['doc'] else
                        'شماره سند داخل شرح' if ref == tx['inner_doc'] else
                        'شماره مرجع' if ref == tx['ref'] else 'شماره پیگیری')
                if reg.id not in best_exact:
                    best_exact[reg.id] = (tx, kind)
                    exact_claim[tx['idx']] = reg.id

    # گذر ۲ — سطح‌بندی بر اساس شواهد
    groups = {DOC_MATCH_MATCH: [], DOC_MATCH_LIKELY: [], DOC_MATCH_SUSPICIOUS: [],
              DOC_MATCH_MISMATCH: [], DOC_MATCH_NODOC: [], 'reviewed': []}
    meta = {}
    soft_claim = {}           # tx_idx → تعداد اشارهٔ غیردقیق
    candidates = {}           # reg_id → (score, tx, reasons, name_sim)

    for reg in pending:
        ref = normalize_number_token(reg.payment_ref or '')
        if not ref:
            groups[DOC_MATCH_NODOC].append(reg)
            meta[reg.id] = {'status': DOC_MATCH_NODOC,
                            'detail': _detail(DOC_MATCH_NODOC)}
            continue
        if reg.id in best_exact:
            tx, kind = best_exact[reg.id]
            groups[DOC_MATCH_MATCH].append(reg)
            meta[reg.id] = {'status': DOC_MATCH_MATCH, 'tx': tx,
                            'reasons': ['شماره واردشده با ' + kind + ' واریزی دقیقاً برابر است'],
                            'detail': _detail(DOC_MATCH_MATCH, tx,
                                              'هم‌خوانی دقیق ' + kind)}
            continue
        # جست‌وجوی بهترین شواهد غیردقیق
        name_norm = reg.display_name or ''
        best = None
        for tx, nums in zip(txs, tx_numbers):
            score, reasons = 0, []
            has_near = False
            near = near_number_hit(ref, nums)
            if near:
                has_near = True
                score += 55
                reasons.append('شماره واردشده به شمارهٔ واریزی نزدیک است (%s ← %s، %d رقم متفاوت)'
                               % (ref, near[0], near[1]))
            sim = name_similarity(name_norm, tx.get('name') or '')
            if sim >= NAME_EXACT:
                score += 50
                reasons.append('نام ثبت‌نام دقیقاً با نام واریزکننده برابر است')
            elif sim >= NAME_STRONG:
                score += 40
                reasons.append('نام ثبت‌نام بسیار مشابه نام واریزکننده است (%d%%)' % round(sim * 100))
            elif sim >= NAME_PARTIAL:
                score += 20
                reasons.append('نام ثبت‌نام تا حدی مشابه نام واریزکننده است (%d%%)' % round(sim * 100))
            if tx['idx'] in exact_claim and exact_claim[tx['idx']] != reg.id:
                score -= 5   # اولویت با واریزی‌هایی است که ادعای قطعی ندارند
            if best is None or score > best[0]:
                best = (score, tx, reasons, sim, has_near)
        candidates[reg.id] = best

    # چند اشارهٔ غیردقیق به یک واریزی → مشکوک
    for reg_id, best in candidates.items():
        if best:
            soft_claim[best[1]['idx']] = soft_claim.get(best[1]['idx'], 0) + 1

    for reg in pending:
        if reg.id in meta:
            continue
        best = candidates.get(reg.id)
        if not best or best[0] <= 0:
            groups[DOC_MATCH_MISMATCH].append(reg)
            meta[reg.id] = {'status': DOC_MATCH_MISMATCH,
                            'detail': _detail(DOC_MATCH_MISMATCH,
                                              extra='هیچ شواهد هم‌خوانی در فایل یافت نشد')}
            continue
        score, tx, reasons, sim, has_near = best
        claimed = tx['idx'] in exact_claim and exact_claim[tx['idx']] != reg.id
        multi = soft_claim.get(tx['idx'], 0) > 1
        if claimed:
            status = DOC_MATCH_SUSPICIOUS
            reasons.append('این واریزی پیش‌تر به ثبت‌نام دیگری با تطبیق قطعی تعلق گرفته است')
        elif multi and not has_near:
            # ادعاهای ضعیفِ هم‌زمان روی یک واریزی → مشکوک؛ ادعای قوی (شماره نزدیک) مشکوک نمی‌شود
            status = DOC_MATCH_SUSPICIOUS
            reasons.append('چند ثبت‌نام به همین واریزی اشاره می‌کنند؛ دستی بررسی کنید')
        elif sim >= NAME_EXACT or (has_near and sim >= NAME_STRONG):
            # نام واریزکننده دقیقاً/بسیار مشابه است (+ شمارهٔ نزدیک) → احتمالاً همین واریزی است
            status = DOC_MATCH_LIKELY
        elif score >= 40 or sim >= NAME_PARTIAL:
            status = DOC_MATCH_SUSPICIOUS
        else:
            status = DOC_MATCH_MISMATCH
            reasons = ['هیچ شواهد معناداری با واریزی‌های فایل یافت نشد']
            if tx.get('name'):
                reasons.append('نزدیک‌ترین نام فایل: %s' % tx['name'])
        groups[status].append(reg)
        meta[reg.id] = {'status': status, 'tx': tx, 'reasons': reasons,
                        'detail': _detail(status, tx, '؛ '.join(reasons[:2]))}

    for reg in reviewed:
        ref = normalize_number_token(reg.payment_ref or '')
        hit = None
        if ref:
            for tx, nums in zip(txs, tx_numbers):
                if ref in nums:
                    hit = tx
                    break
        if hit is not None:
            groups['reviewed'].append(reg)
            meta[reg.id] = {'status': reg.payment_status, 'tx': hit,
                            'detail': _detail('match', hit)}

    referenced = set(exact_claim.keys())
    for m in meta.values():
        tx = m.get('tx')
        if tx and m['status'] in (DOC_MATCH_MATCH, DOC_MATCH_LIKELY,
                                  DOC_MATCH_SUSPICIOUS, 'approved', 'rejected'):
            referenced.add(tx['idx'])
    unused = [t for t in txs if t['idx'] not in referenced]
    return {'groups': groups, 'meta': meta, 'unused': unused, 'summary': summary}

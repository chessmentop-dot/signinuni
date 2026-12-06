/* انتخاب گروهی رکوردهای جدول + نوار عملیات (تأیید/رد گروهی پرداخت)
 * در همهٔ جدول‌هایی که ستون .js-row-check دارند کار می‌کند؛ «انتخاب همه»ی هر
 * جدول فقط ردیف‌های همان جدول را عوض می‌کند و نوار پایین جمع کل صفحه را نشان می‌دهد.
 * هیچ درخواستی بدون پنجرهٔ تأیید صریح ادمین ارسال نمی‌شود.
 */
(function () {
  'use strict';

  var bar = document.querySelector('.js-bulk-bar');
  if (!bar) return;
  var countEl = bar.querySelector('.js-bulk-count');
  var csrfToken = (document.querySelector('meta[name="csrf-token"]') || {}).content || '';

  function faNum(n) { return String(n).replace(/\d/g, function (d) { return '۰۱۲۳۴۵۶۷۸۹'[d]; }); }

  function selected() {
    return Array.prototype.slice.call(document.querySelectorAll('.js-row-check:checked'))
      .filter(function (cb) { return !cb.disabled; })
      .map(function (cb) { return cb.value; });
  }

  function refresh() {
    var ids = selected();
    bar.hidden = ids.length === 0;
    if (countEl) countEl.textContent = faNum(ids.length) + ' رکورد انتخاب شده';
    // هم‌گام‌سازی چک‌باکس «انتخاب همه»ی هر جدول
    document.querySelectorAll('table.data-table').forEach(function (t) {
      var all = t.querySelector('.js-check-all');
      if (!all) return;
      var rows = Array.prototype.slice.call(t.querySelectorAll('.js-row-check'))
        .filter(function (cb) { return !cb.disabled; });
      var sel = rows.filter(function (cb) { return cb.checked; }).length;
      all.checked = rows.length > 0 && sel === rows.length;
      all.indeterminate = sel > 0 && sel < rows.length;
    });
  }

  document.addEventListener('change', function (ev) {
    var t = ev.target;
    if (t.classList.contains('js-check-all')) {
      var table = t.closest('table');
      table.querySelectorAll('.js-row-check').forEach(function (cb) {
        if (!cb.disabled) cb.checked = t.checked;
      });
    }
    if (t.classList.contains('js-row-check') || t.classList.contains('js-check-all')) refresh();
  });

  var clearBtn = bar.querySelector('.js-bulk-clear');
  if (clearBtn) clearBtn.addEventListener('click', function () {
    document.querySelectorAll('.js-row-check:checked, .js-check-all:checked')
      .forEach(function (cb) { cb.checked = false; });
    refresh();
  });

  function send(decision, verb) {
    var ids = selected();
    if (!ids.length) return;
    var q = verb + ' پرداخت ' + faNum(ids.length) + ' رکورد انتخاب‌شده؟\n\n' +
      '— برای هر رکوردِ در انتظار بررسی، دقیقاً همان تأیید/رد تکی انجام می‌شود (تأیید = صدور بلیت QR، رد = ابطال بلیت).\n' +
      '— رکوردهای قبلاً بررسی‌شده یا لغوشده دست‌نخورده می‌مانند و در گزارش «رد از عملیات» می‌آیند.\n' +
      '— فقط همین ' + faNum(ids.length) + ' رکورد تغییر می‌کند؛ هیچ رکورد دیگری دست نمی‌خورد.';
    if (!window.confirm(q)) return;
    var btns = bar.querySelectorAll('button');
    btns.forEach(function (b) { b.disabled = true; });
    fetch('/admin/registrations/bulk-payment', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken },
      credentials: 'same-origin',
      body: JSON.stringify({ ids: ids, decision: decision })
    }).then(function (r) {
      return r.json().catch(function () { throw new Error('پاسخ نامعتبر از سرور'); })
        .then(function (j) { return { status: r.status, json: j }; });
    }).then(function (res) {
      if (res.status === 200 && res.json.ok) {
        window.alert(res.json.message + (res.json.errors && res.json.errors.length
          ? '\n\nموارد ناموفق:\n' + res.json.errors.join('\n') : ''));
        window.location.reload();
      } else {
        window.alert((res.json && res.json.error) || 'انجام عملیات گروهی ناموفق بود.');
      }
    }).catch(function (e) {
      window.alert('خطا در ارتباط با سرور: ' + e.message);
    }).finally(function () {
      btns.forEach(function (b) { b.disabled = false; });
    });
  }

  var approveBtn = bar.querySelector('.js-bulk-approve');
  var rejectBtn = bar.querySelector('.js-bulk-reject');
  if (approveBtn) approveBtn.addEventListener('click', function () { send('approve', 'تأیید'); });
  if (rejectBtn) rejectBtn.addEventListener('click', function () { send('reject', 'رد'); });

  refresh();
})();

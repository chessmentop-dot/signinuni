/* فرم‌ساز پویا — Drag & Drop، ویرایش فیلد و ذخیره JSON */
(function () {
  'use strict';

  const root = document.getElementById('builder');
  const eventId = root.dataset.eventId;
  const data = window.BUILDER_DATA || { fields: [] };
  const csrfToken = document.querySelector('meta[name="csrf-token"]').content;

  const TYPE_LABELS = {
    text: 'متن کوتاه', textarea: 'متن بلند', number: 'عدد', phone: 'شماره موبایل',
    email: 'ایمیل', select: 'انتخاب از لیست', radio: 'انتخاب یک گزینه',
    checkbox: 'چند انتخابی', date: 'تاریخ', file: 'بارگذاری فایل', payment_ref: 'شماره سند پرداخت',
  };
  const NEEDS_OPTIONS = ['select', 'radio', 'checkbox'];

  let fields = (data.fields || []).map(f => Object.assign({}, f));
  let editKey = null;

  const listEl = document.getElementById('field-list');
  const saveStatus = document.getElementById('save-status');
  const previewTitle = document.getElementById('preview-title');
  const previewDesc = document.getElementById('preview-desc');
  const previewFields = document.getElementById('preview-fields');

  function newKey() { return 'f_' + Math.random().toString(16).slice(2, 10); }

  /* -------------------------- رندر لیست -------------------------- */
  function render() {
    listEl.innerHTML = '';
    fields.forEach((f, idx) => {
      const li = document.createElement('li');
      li.className = 'field-item' + (f.active ? '' : ' inactive-field');
      li.draggable = true;
      li.dataset.index = idx;
      li.dataset.key = f.key;

      const row = document.createElement('div');
      row.className = 'field-row';
      row.innerHTML =
        '<span class="field-grip">⋮⋮</span>' +
        `<span class="field-name">${escapeHtml(f.label)}${f.required ? ' <span class="req">*</span>' : ''}</span>` +
        `<span class="field-type-badge">${TYPE_LABELS[f.type] || f.type}</span>`;

      const btnUp = mkBtn('↑', () => move(idx, -1), 'بالا');
      const btnDown = mkBtn('↓', () => move(idx, 1), 'پایین');
      const btnEdit = mkBtn('✎', () => { editKey = (editKey === f.key ? null : f.key); render(); }, 'ویرایش');
      const btnToggle = mkBtn(f.active ? '⏸' : '▶', () => { f.active = !f.active; render(); }, 'فعال/غیرفعال');
      const btnDel = mkBtn('🗑', () => {
        if (confirm(`فیلد «${f.label}» حذف شود؟`)) { fields.splice(idx, 1); render(); }
      }, 'حذف');
      [btnUp, btnDown, btnEdit, btnToggle, btnDel].forEach(b => row.appendChild(b));
      li.appendChild(row);

      if (editKey === f.key) {
        const ed = document.createElement('div');
        ed.className = 'field-editor';
        ed.innerHTML = editorHtml(f);
        ed.querySelector('[data-role="apply"]').addEventListener('click', () => {
          applyEditor(f, ed);
          render();
        });
        li.appendChild(ed);
      }

      // Drag & Drop
      li.addEventListener('dragstart', (e) => { li.classList.add('dragging'); e.dataTransfer.setData('text/plain', String(idx)); });
      li.addEventListener('dragend', () => li.classList.remove('dragging'));
      li.addEventListener('dragover', (e) => e.preventDefault());
      li.addEventListener('drop', (e) => {
        e.preventDefault();
        const from = parseInt(e.dataTransfer.getData('text/plain'), 10);
        const to = idx;
        if (!isNaN(from) && from !== to) {
          const [moved] = fields.splice(from, 1);
          fields.splice(to, 0, moved);
          render();
        }
      });

      listEl.appendChild(li);
    });
    renderPreview();
  }

  function mkBtn(text, onClick, title) {
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'btn btn-ghost btn-sm';
    b.textContent = text;
    b.title = title;
    b.addEventListener('click', onClick);
    return b;
  }

  function editorHtml(f) {
    const opts = NEEDS_OPTIONS.includes(f.type)
      ? `<div class="form-field"><label class="field-label">گزینه‌ها (هر خط یک گزینه)</label>
         <textarea rows="3" data-role="options">${(f.options || []).join('\n')}</textarea></div>`
      : '';
    return `
      <div class="form-field"><label class="field-label">عنوان فیلد</label>
        <input type="text" data-role="label" maxlength="120" value="${escapeHtml(f.label)}"></div>
      <div class="form-field"><label class="field-label">متن راهنما</label>
        <input type="text" data-role="help" maxlength="200" value="${escapeHtml(f.help || '')}"></div>
      <div class="form-field"><label class="field-label">حداکثر طول کاراکتر</label>
        <input type="number" data-role="maxlength" min="1" max="2000" value="${f.maxlength || 100}"></div>
      ${opts}
      <label class="choice"><input type="checkbox" data-role="required" ${f.required ? 'checked' : ''}><span>این فیلد اجباری است</span></label>
      <label class="choice"><input type="checkbox" data-role="active" ${f.active ? 'checked' : ''}><span>فیلد فعال باشد</span></label>
      <div><button type="button" class="btn btn-primary btn-sm" data-role="apply">اعمال</button></div>
    `;
  }

  function applyEditor(f, ed) {
    f.label = ed.querySelector('[data-role="label"]').value.trim() || f.label;
    f.help = ed.querySelector('[data-role="help"]').value.trim();
    let ml = parseInt(ed.querySelector('[data-role="maxlength"]').value, 10);
    f.maxlength = (ml > 0 && ml <= 2000) ? ml : 100;
    if (NEEDS_OPTIONS.includes(f.type)) {
      f.options = ed.querySelector('[data-role="options"]').value.split('\n').map(s => s.trim()).filter(Boolean);
    }
    f.required = ed.querySelector('[data-role="required"]').checked;
    f.active = ed.querySelector('[data-role="active"]').checked;
  }

  function move(idx, delta) {
    const to = idx + delta;
    if (to < 0 || to >= fields.length) return;
    const [f] = fields.splice(idx, 1);
    fields.splice(to, 0, f);
    render();
  }

  /* -------------------------- افزودن فیلد -------------------------- */
  document.querySelectorAll('.palette-btn').forEach(btn => {
    btn.addEventListener('click', () => {
      const type = btn.dataset.type;
      fields.push({
        key: newKey(), label: 'فیلد جدید', type: type, required: false, active: true,
        help: '', maxlength: 100, options: NEEDS_OPTIONS.includes(type) ? ['گزینه ۱', 'گزینه ۲'] : [],
      });
      editKey = fields[fields.length - 1].key;
      render();
      listEl.lastElementChild.scrollIntoView({ behavior: 'smooth', block: 'center' });
    });
  });

  /* -------------------------- پیش‌نمایش -------------------------- */
  function renderPreview() {
    const title = document.getElementById('f-title').value;
    const desc = document.getElementById('f-description').value;
    previewTitle.textContent = title || '(عنوان فرم)';
    previewDesc.textContent = desc || '';
    previewFields.innerHTML = fields.filter(f => f.active).map(f => {
      let input = '';
      if (f.type === 'textarea') input = `<textarea rows="2" disabled></textarea>`;
      else if (f.type === 'select') input = `<select disabled><option>— انتخاب کنید —</option>${(f.options || []).map(o => `<option>${escapeHtml(o)}</option>`).join('')}</select>`;
      else if (f.type === 'radio') input = `<div class="choice-group">${(f.options || []).map(o => `<label class="choice"><input type="radio" disabled><span>${escapeHtml(o)}</span></label>`).join('')}</div>`;
      else if (f.type === 'checkbox') input = `<div class="choice-group">${(f.options || []).map(o => `<label class="choice"><input type="checkbox" disabled><span>${escapeHtml(o)}</span></label>`).join('')}</div>`;
      else if (f.type === 'file') input = `<input type="file" disabled>`;
      else input = `<input type="text" disabled maxlength="${f.maxlength || 100}" placeholder="${escapeHtml(f.help || '')}">`;
      return `<div class="form-field"><label class="field-label">${escapeHtml(f.label)}${f.required ? ' <span class="req">*</span>' : ''}</label>${input}</div>`;
    }).join('') || '<p class="muted-note">فیلدی اضافه نشده است.</p>';
  }
  document.getElementById('f-title').addEventListener('input', renderPreview);
  document.getElementById('f-description').addEventListener('input', renderPreview);

  /* -------------------------- تصویر فرم -------------------------- */
  document.getElementById('f-image-upload').addEventListener('click', async () => {
    const input = document.getElementById('f-image');
    if (!input.files.length) { alert('ابتدا یک فایل تصویر انتخاب کنید.'); return; }
    const fd = new FormData();
    fd.append('image', input.files[0]);
    const resp = await fetch(`/admin/events/${eventId}/form/image`, {
      method: 'POST', headers: { 'X-CSRF-Token': csrfToken }, body: fd,
    });
    const payload = await resp.json();
    if (payload.ok) {
      document.getElementById('f-image-preview').innerHTML =
        `<img src="/uploads/${payload.image_path}" class="img-preview" alt="">`;
    } else {
      alert(payload.error || 'بارگذاری ناموفق بود.');
    }
  });

  /* -------------------------- ذخیره -------------------------- */
  document.getElementById('btn-save-form').addEventListener('click', async () => {
    saveStatus.textContent = 'در حال ذخیره…';
    const payload = {
      title: document.getElementById('f-title').value.trim(),
      description: document.getElementById('f-description').value,
      success_message: document.getElementById('f-success').value,
      deadline: document.getElementById('f-deadline').value,
      allow_duplicate_payment_ref: document.getElementById('f-dup-ref').checked,
      prevent_duplicate_mobile: document.getElementById('f-dup-mobile').checked,
      fields: fields,
    };
    try {
      const resp = await fetch(`/admin/events/${eventId}/form/save`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken },
        body: JSON.stringify(payload),
      });
      const result = await resp.json();
      if (result.ok) {
        saveStatus.textContent = '✔ ' + result.message;
        alert(result.message + '\n\n' + (result.version > 1 ? 'یک نسخه جدید ساخته شد و اطلاعات ثبت‌نام‌های قبلی حفظ شدند.' : ''));
      } else {
        saveStatus.textContent = '✘ ' + (result.error || 'خطا در ذخیره');
        alert(result.error || 'خطا در ذخیره فرم');
      }
    } catch (e) {
      saveStatus.textContent = '✘ خطای ارتباط با سرور';
    }
  });

  function escapeHtml(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  render();
})();

/* صفحه اسکن بلیت — دوربین + ارسال به سرور + نتیجه رنگی و صوتی */
(function () {
  'use strict';

  const csrfToken = document.querySelector('meta[name="csrf-token"]').content;
  const readerEl = document.getElementById('reader');
  const overlayEl = document.getElementById('scan-overlay');
  const resultCard = document.getElementById('result-card');
  const resultIcon = document.getElementById('result-icon');
  const resultMessage = document.getElementById('result-message');
  const resultDetail = document.getElementById('result-detail');
  const eventFilter = document.getElementById('event-filter');
  const manualForm = document.getElementById('manual-form');
  const manualInput = document.getElementById('manual-token');
  const btnStart = document.getElementById('btn-start');
  const btnStop = document.getElementById('btn-stop');
  const cameraSelect = document.getElementById('camera-select');
  const netState = document.getElementById('net-state');
  const statToday = document.getElementById('stat-today');
  const statEvent = document.getElementById('stat-event');
  const recentList = document.getElementById('recent-list');
  const initialToken = window.INITIAL_TOKEN || '';

  let scanner = null;
  let cameraId = null;
  let running = false;
  let busy = false;
  let hideTimer = null;

  /* ------------------------- صدا ------------------------- */
  let audioCtx = null;
  function beep(freq, duration, when) {
    try {
      audioCtx = audioCtx || new (window.AudioContext || window.webkitAudioContext)();
      const osc = audioCtx.createOscillator();
      const gain = audioCtx.createGain();
      osc.frequency.value = freq;
      osc.type = 'sine';
      gain.gain.value = 0.18;
      osc.connect(gain).connect(audioCtx.destination);
      osc.start(audioCtx.currentTime + (when || 0));
      osc.stop(audioCtx.currentTime + (when || 0) + duration / 1000);
    } catch (e) { /* صدا اختیاری است */ }
  }
  const sounds = {
    ok()   { beep(880, 140); beep(1170, 160, 150); },
    warn() { beep(440, 180); beep(440, 180, 240); },
    error(){ beep(220, 450); },
  };

  /* ------------------------- کمکی ------------------------- */
  function extractToken(text) {
    let t = String(text || '').trim();
    const idx = t.lastIndexOf('/s/');
    if (idx !== -1) t = t.substring(idx + 3);
    return t.trim();
  }

  function setResultClass(cls) {
    resultCard.classList.remove('hidden', 'result-ok', 'result-warn', 'result-error');
    resultCard.classList.add(cls);
  }

  function showResult(kind, message, data) {
    clearTimeout(hideTimer);
    setResultClass(kind === 'ok' ? 'result-ok' : (kind === 'used' || kind === 'error' || kind === 'rate' ? 'result-warn' : 'result-error'));
    resultIcon.textContent = kind === 'ok' ? '✓' : (kind === 'invalid' || kind === 'cancelled' || kind === 'wrong_event' ? '✗' : '⚠');
    resultMessage.textContent = message;

    let html = '';
    if (data) {
      const rows = [];
      if (data.name) rows.push(['نام', data.name]);
      if (data.code) rows.push(['کد ثبت‌نام', data.code]);
      if (data.event) rows.push(['مراسم', data.event]);
      if (data.ticket) rows.push(['شماره بلیت', data.ticket]);
      if (data.payment) rows.push(['وضعیت پرداخت', data.payment]);
      if (data.used_at) rows.push(['زمان ورود اول', data.used_at]);
      (data.answers || []).slice(0, 8).forEach(a => {
        if (a.value && a.value !== '—') rows.push([a.label, a.value]);
      });
      if (rows.length) {
        html = '<table>' + rows.map(r => `<tr><th>${r[0]}:</th><td>${r[1]}</td></tr>`).join('') + '</table>';
      }
    }
    resultDetail.innerHTML = html;

    if (kind === 'ok') sounds.ok();
    else if (kind === 'used' || kind === 'error' || kind === 'rate') sounds.warn();
    else sounds.error();

    const delay = (kind === 'ok') ? 3500 : (kind === 'error' ? 2000 : 4000);
    hideTimer = setTimeout(hideResult, delay);
  }

  function hideResult() {
    resultCard.classList.add('hidden');
    busy = false;
  }

  function pushRecent(kind, message, data, at) {
    if (recentList.querySelector('.muted-note')) recentList.innerHTML = '';
    const li = document.createElement('li');
    li.className = kind === 'ok' ? 'recent-ok' : (kind === 'used' || kind === 'error' ? 'recent-warn' : 'recent-error');
    li.innerHTML = `<span>${at || new Date().toLocaleTimeString('fa-IR')}</span>` +
      `<strong>${kind === 'ok' ? '✓' : (kind === 'used' ? '⚠' : '✗')}</strong>` +
      `<span>${message}</span>` +
      (data && data.name ? `<span>— ${data.name}</span>` : '') +
      (data && data.code ? `<span>(${data.code})</span>` : '');
    recentList.prepend(li);
    while (recentList.children.length > 20) recentList.removeChild(recentList.lastChild);
  }

  /* ------------------------- ارتباط با سرور ------------------------- */
  async function submitToken(rawToken) {
    const token = extractToken(rawToken);
    if (!token) return;

    if (!navigator.onLine) {
      showResult('error', 'اتصال اینترنت برقرار نیست؛ ورود ثبت نشد. پس از برگشت اتصال دوباره اسکن کنید.');
      return;
    }

    busy = true;
    overlayEl.classList.remove('hidden');
    resultCard.classList.add('hidden');

    try {
      const resp = await fetch('/api/scan', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken },
        body: JSON.stringify({ token: token, event_id: eventFilter.value || null }),
      });

      overlayEl.classList.add('hidden');

      if (resp.status === 401) { window.location.href = '/login?next=/scan'; return; }
      if (resp.status === 403) { showResult('invalid', 'دسترسی اسکن برای حساب شما مجاز نیست.'); return; }
      if (!resp.ok) { showResult('error', 'خطا در ارتباط با سرور؛ ورودی ثبت نشد. دوباره تلاش کنید.'); busy = false; return; }

      const payload = await resp.json();
      showResult(payload.result, payload.message, payload.data);
      pushRecent(payload.result, payload.message, payload.data);
      refreshStats();
    } catch (err) {
      overlayEl.classList.add('hidden');
      // خطای شبکه: هیچ چیز در سرور ثبت نشده — قابل تلاش مجدد
      showResult('error', 'خطا در ارتباط با سرور؛ ورودی ثبت نشد. دوباره تلاش کنید.');
    }
  }

  /* ------------------------- دوربین ------------------------- */
  async function loadCameras() {
    try {
      const cams = await Html5Qrcode.getCameras();
      cameraSelect.innerHTML = '';
      cams.forEach((cam, i) => {
        const opt = document.createElement('option');
        opt.value = cam.id;
        opt.textContent = cam.label || ('دوربین ' + (i + 1));
        cameraSelect.appendChild(opt);
      });
      cameraSelect.disabled = false;
      // دوربین پشت به‌صورت پیش‌فرض
      const back = cams.findIndex(c => /back|rear|environment|پشت/i.test(c.label || ''));
      if (back >= 0) cameraSelect.value = cams[back].id;
    } catch (e) { /* لیست در زمان شروع هم قابل دریافت است */ }
  }

  async function startCamera() {
    if (running) return;
    try {
      scanner = scanner || new Html5Qrcode('reader', { verbose: false });
      const source = cameraSelect.value || { facingMode: 'environment' };
      await scanner.start(
        source,
        { fps: 10, qrbox: { width: 240, height: 240 }, aspectRatio: 1.2 },
        (text) => { if (!busy) submitToken(text); },
        () => { /* بدون QR در کادر — نادیده گرفته می‌شود */ }
      );
      running = true;
      btnStart.disabled = true;
      btnStop.disabled = false;
    } catch (err) {
      showResult('error', 'دسترسی به دوربین ممکن نشد. دسترسی دوربین را در مرورگر مجاز کنید یا از ورود دستی استفاده کنید.');
    }
  }

  async function stopCamera() {
    if (!running || !scanner) return;
    try {
      await scanner.stop();
      scanner.clear();
    } catch (e) { /* ignore */ }
    running = false;
    btnStart.disabled = false;
    btnStop.disabled = true;
  }

  /* ------------------------- آمار ------------------------- */
  async function refreshStats() {
    try {
      const resp = await fetch('/api/scan/stats', { headers: { 'X-CSRF-Token': csrfToken } });
      if (!resp.ok) return;
      const data = await resp.json();
      statToday.textContent = data.used_today;
      const evId = eventFilter.value;
      if (evId) {
        const ev = (data.events || []).find(e => String(e.id) === String(evId));
        statEvent.textContent = ev ? ev.used : '—';
      } else {
        statEvent.textContent = '—';
      }
    } catch (e) { /* آمار لحظه‌ای اختیاری است */ }
  }

  async function loadRecent() {
    try {
      const resp = await fetch('/api/scan/recent', { headers: { 'X-CSRF-Token': csrfToken } });
      if (!resp.ok) return;
      const data = await resp.json();
      (data.items || []).slice().reverse().forEach(item => pushRecent(item.result, item.message, { name: item.name, code: item.code }, item.at));
    } catch (e) { /* ignore */ }
  }

  /* ------------------------- رخدادها ------------------------- */
  btnStart.addEventListener('click', startCamera);
  btnStop.addEventListener('click', stopCamera);
  cameraSelect.addEventListener('change', async () => {
    if (running) { await stopCamera(); await startCamera(); }
  });
  manualForm.addEventListener('submit', (e) => {
    e.preventDefault();
    const val = manualInput.value.trim();
    if (val && !busy) submitToken(val);
    manualInput.value = '';
  });
  eventFilter.addEventListener('change', refreshStats);
  window.addEventListener('online', () => { netState.textContent = ''; netState.classList.remove('offline'); });
  window.addEventListener('offline', () => { netState.textContent = 'بدون اتصال اینترنت'; netState.classList.add('offline'); });

  /* ------------------------- شروع ------------------------- */
  loadCameras();
  refreshStats();
  loadRecent();
  setInterval(refreshStats, 15000);

  if (initialToken) submitToken(initialToken);
})();

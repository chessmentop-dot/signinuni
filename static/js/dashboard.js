/* نمودارهای داشبورد با Chart.js */
(function () {
  'use strict';
  if (typeof Chart === 'undefined') return;

  Chart.defaults.font.family = "'Vazirmatn', Tahoma, sans-serif";
  Chart.defaults.plugins.legend.labels.font.size = 12;

  const blue = '#2456c8', green = '#178a4c', amber = '#b97e0a', red = '#c23434', grey = '#8b93a5';

  const perEvent = window.DASH_PER_EVENT || [];
  const payment = window.DASH_PAYMENT || [];
  const checkins = window.DASH_CHECKINS || [];

  const el1 = document.getElementById('chart-per-event');
  if (el1) {
    new Chart(el1, {
      type: 'bar',
      data: {
        labels: perEvent.map(e => e.label),
        datasets: [{ label: 'ثبت‌نام', data: perEvent.map(e => e.count), backgroundColor: blue, borderRadius: 6 }],
      },
      options: {
        responsive: true,
        plugins: { legend: { display: false } },
        scales: { y: { beginAtZero: true, ticks: { precision: 0 } } },
      },
    });
  }

  const el2 = document.getElementById('chart-payment');
  if (el2) {
    new Chart(el2, {
      type: 'doughnut',
      data: {
        labels: payment.map(p => p.label),
        datasets: [{
          data: payment.map(p => p.count),
          backgroundColor: [green, amber, red],
        }],
      },
      options: { responsive: true, plugins: { legend: { position: 'bottom' } } },
    });
  }

  const el3 = document.getElementById('chart-checkins');
  if (el3) {
    new Chart(el3, {
      type: 'line',
      data: {
        labels: checkins.map(c => c.label),
        datasets: [{
          label: 'ورود ثبت‌شده',
          data: checkins.map(c => c.count),
          borderColor: green,
          backgroundColor: 'rgba(23,138,76,.15)',
          fill: true,
          tension: .3,
        }],
      },
      options: {
        responsive: true,
        plugins: { legend: { display: false } },
        scales: { y: { beginAtZero: true, ticks: { precision: 0 } } },
      },
    });
  }
})();

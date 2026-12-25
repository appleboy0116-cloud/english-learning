'use strict';

(() => {
  const timer = document.querySelector('[data-remaining-ms]');
  const form = document.getElementById('numbers-answers');
  if (!timer || !form) return;

  const clock = document.getElementById('numbers-clock');
  const remaining = Number(timer.dataset.remainingMs);
  const started = performance.now();
  const startedAt = Date.now();
  let interval;

  function tick() {
    const elapsed = Math.max(performance.now() - started, Date.now() - startedAt);
    const seconds = Math.max(0, Math.ceil((remaining - elapsed) / 1000));
    clock.textContent = String(Math.floor(seconds / 60)).padStart(2, '0') + ':' + String(seconds % 60).padStart(2, '0');
    timer.dataset.urgent = String(seconds <= 30);
    if (seconds > 0) return;
    clearInterval(interval);
    for (const control of form.elements) control.disabled = true;
    location.reload();
  }

  interval = setInterval(tick, 250);
  form.addEventListener('submit', () => clearInterval(interval));
  window.addEventListener('pageshow', event => {
    if (event.persisted) location.reload();
  });
  tick();
})();

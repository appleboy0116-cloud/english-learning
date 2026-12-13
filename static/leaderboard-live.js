'use strict';

(() => {
  const results = document.getElementById('leaderboard-results');
  const period = document.getElementById('leaderboard-period');
  const status = document.getElementById('leaderboard-live-status');
  if (!results || !period || !status) return;
  const interval = 3000;
  const normal = '自動更新 · 學生達標後，首頁約 3 秒內刷新排名。';
  let previous = results.innerHTML.trim();
  let previousPeriod = period.textContent.trim();
  let busy = false;
  async function refresh() {
    if (document.hidden || busy) return;
    busy = true;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 8000);
    try {
      const response = await fetch('/leaderboard/live', {cache: 'no-store', signal: controller.signal});
      if (!response.ok) throw new Error('refresh failed');
      const data = await response.json();
      if (typeof data.html !== 'string' || typeof data.period !== 'string') throw new Error('invalid response');
      const html = data.html.trim();
      if (html !== previous || data.period !== previousPeriod) {
        results.innerHTML = html;
        period.textContent = data.period;
        previous = html;
        previousPeriod = data.period;
        status.textContent = '排行榜已更新 · ' + normal;
      } else if (status.textContent !== normal) {
        status.textContent = normal;
      }
    } catch {
      status.textContent = '暫時無法更新，保留上次排名，稍後自動重試。';
    } finally {
      clearTimeout(timeout);
      busy = false;
    }
  }
  setInterval(refresh, interval);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
  window.addEventListener('pageshow', refresh);
  window.addEventListener('focus', refresh);
})();

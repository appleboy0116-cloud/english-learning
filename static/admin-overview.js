'use strict';

const region = document.getElementById('admin-overview-data');
let refreshing = false;

async function refreshOverview() {
  if (refreshing || document.hidden || region.contains(document.activeElement)) return;
  refreshing = true;
  try {
    const response = await fetch('/admin/overview', {cache: 'no-store', signal: AbortSignal.timeout(7000)});
    if (!response.ok) return;
    const page = new DOMParser().parseFromString(await response.text(), 'text/html');
    const latest = page.getElementById(region.id);
    if (latest && !region.contains(document.activeElement)) region.replaceChildren(...latest.children);
  } catch {
    // Keep the last snapshot visible until the next successful update.
  } finally {
    refreshing = false;
  }
}

setInterval(refreshOverview, 20000);
document.addEventListener('visibilitychange', refreshOverview);

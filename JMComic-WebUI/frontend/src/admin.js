const list = document.querySelector('#device-list');
const pin = document.querySelector('#admin-pin');
const esc = (value) => String(value ?? '').replace(/[&<>"']/g, (character) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[character]));

async function request(path, options = {}) {
  const response = await fetch(path, { headers: { 'Content-Type': 'application/json' }, ...options });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(payload.error || `请求失败（${response.status}）`);
  return payload;
}

function time(value) {
  return value ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : '—';
}

async function load() {
  const data = await request('/api/auth/admin/status');
  pin.textContent = data.pin || '当前未开放配对';
  list.innerHTML = data.devices.map((device) => `<article class="device-row"><div><strong>${esc(device.device_name)}</strong><p>首次配对：${esc(time(device.created_at))}<br>最近访问：${esc(time(device.last_seen_at))}${device.revoked_at ? `<br>已撤销：${esc(time(device.revoked_at))}` : ''}</p></div>${device.revoked_at ? '<span class="muted">已撤销</span>' : `<button class="secondary-btn revoke-device" data-id="${esc(device.device_id)}">撤销</button>`}</article>`).join('') || '<p class="muted">还没有已配对设备。</p>';
  document.querySelectorAll('.revoke-device').forEach((button) => button.addEventListener('click', async () => {
    if (!confirm('撤销后，这台设备需要使用新 PIN 重新配对。确定撤销？')) return;
    await request(`/api/auth/admin/devices/${button.dataset.id}/revoke`, { method: 'POST', body: '{}' });
    load();
  }));
}

document.querySelector('#regenerate-pin').addEventListener('click', async () => {
  if (!confirm('生成新 PIN 会立即让尚未使用的旧 PIN 失效，继续吗？')) return;
  const data = await request('/api/auth/admin/regenerate', { method: 'POST', body: '{}' });
  pin.textContent = data.pin;
});

load().catch((error) => { list.textContent = error.message; });

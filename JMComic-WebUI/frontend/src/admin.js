const list = document.querySelector('#device-list');
const pin = document.querySelector('#admin-pin');
const esc = (value) => String(value ?? '').replace(/[&<>"']/g, (character) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[character]));
let csrfToken = null;
let latestStatus = null;

async function request(path, options = {}) {
  const method = String(options.method || 'GET').toUpperCase();
  const headers = { 'Content-Type': 'application/json', ...(options.headers || {}) };
  if (!['GET', 'HEAD', 'OPTIONS'].includes(method)) headers['X-CSRF-Token'] = csrfToken;
  const response = await fetch(path, { ...options, headers, cache: 'no-store' });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(payload.error || `请求失败（${response.status}）`);
  return payload;
}

function time(value) {
  return value ? new Date(value).toLocaleString('zh-CN', { hour12: false }) : '—';
}

function message(value, isError = false) {
  const node = document.querySelector('#admin-message');
  node.textContent = value;
  node.classList.toggle('hidden', !value);
  node.classList.toggle('error', isError);
}

function render(data) {
  latestStatus = data;
  const service = data.service;
  const pairing = data.pairing;
  const isLan = service.mode === 'lan';
  const canRestart = service.lan_restart_supported !== false;
  document.querySelector('#service-badge').textContent = isLan ? '局域网远程连接已开启' : (service.platform === 'win32' ? '仅限本机' : '仅限 Mac 本机');
  document.querySelector('#service-badge').classList.toggle('active', isLan);
  document.querySelector('#listening-address').textContent = `${service.listening_host}:${service.port}`;
  document.querySelector('#lan-url').textContent = isLan ? (service.lan_url || '未找到可用的私有局域网地址') : '启动后显示移动端地址';
  document.querySelector('#allowed-networks').textContent = service.allowed_networks.join('、') || '—';
  document.querySelector('#start-lan').classList.toggle('hidden', isLan || !canRestart);
  document.querySelector('#stop-lan').classList.toggle('hidden', !isLan || !canRestart);
  document.querySelector('#lan-running').classList.toggle('hidden', !isLan);

  document.querySelector('#active-device-count').textContent = pairing.active_devices;
  document.querySelector('#max-device-count').textContent = pairing.max_devices;
  document.querySelector('#max-devices').value = pairing.max_devices;
  pin.textContent = pairing.open ? pairing.pin : '当前未开放配对';
  document.querySelector('#regenerate-pin').disabled = !pairing.capacity_available;
  document.querySelector('#pin-note').textContent = pairing.capacity_available
    ? 'PIN 成功配对一次后立即失效。'
    : '已达到设备上限，请先撤销设备或提高上限。';

  list.innerHTML = data.devices.map((device) => `<article class="device-row">
    <div class="device-main"><div class="device-title"><strong>${esc(device.device_name)}</strong><span class="device-status ${device.revoked_at ? 'revoked' : 'active'}">${device.revoked_at ? '已撤销' : '有效'}</span></div>
      <dl class="device-details"><div><dt>配对时间</dt><dd>${esc(time(device.created_at))}</dd></div><div><dt>最近访问</dt><dd>${esc(time(device.last_seen_at))}</dd></div><div><dt>配对时 PIN</dt><dd>${device.pairing_code ? `${esc(device.pairing_code)} <span>已失效</span>` : '旧版本未记录'}</dd></div>${device.revoked_at ? `<div><dt>撤销时间</dt><dd>${esc(time(device.revoked_at))}</dd></div>` : ''}</dl>
    </div>${device.revoked_at ? '' : `<button class="secondary-btn revoke-device" data-id="${esc(device.device_id)}">撤销</button>`}
  </article>`).join('') || '<p class="muted">还没有已配对设备。</p>';
  document.querySelectorAll('.revoke-device').forEach((button) => button.addEventListener('click', async () => {
    if (!confirm('撤销后，这台设备需要使用新 PIN 重新配对。确定撤销？')) return;
    try { await request(`/api/auth/admin/devices/${button.dataset.id}/revoke`, { method: 'POST', body: '{}' }); await load(); message('设备已撤销'); }
    catch (error) { message(error.message, true); }
  }));
}

async function load() {
  const data = await request('/api/auth/admin/status');
  render(data);
  return data;
}

document.querySelector('#regenerate-pin').addEventListener('click', async () => {
  if (!confirm('生成新 PIN 会立即让尚未使用的旧 PIN 失效，继续吗？')) return;
  try { await request('/api/auth/admin/regenerate', { method: 'POST', body: '{}' }); await load(); message('已生成新的一次性 PIN'); }
  catch (error) { message(error.message, true); }
});

document.querySelector('#save-max-devices').addEventListener('click', async () => {
  const input = document.querySelector('#max-devices');
  const raw = input.value.trim();
  const value = Number(raw);
  if (!/^\d+$/.test(raw) || !Number.isInteger(value) || value < 1 || value > 20) {
    message('设备上限必须是 1–20 的整数', true);
    return;
  }
  try { await request('/api/auth/admin/settings/max-devices', { method: 'PUT', body: JSON.stringify({ max_devices: value }) }); await load(); message('设备上限已保存'); }
  catch (error) { message(error.message, true); if (latestStatus) input.value = latestStatus.pairing.max_devices; }
});

async function pollAfterRestart() {
  const deadline = Date.now() + 45000;
  while (Date.now() < deadline) {
    await new Promise((resolve) => setTimeout(resolve, 800));
    try {
      const data = await load();
      if (data.service.mode === 'lan') { message('局域网远程连接已启动'); return; }
    } catch (_error) { /* The old process is exiting or the new one is still starting. */ }
  }
  throw new Error('服务未在 45 秒内恢复，请查看 data/logs/lan-service.log');
}

async function switchMode(endpoint, expectedMode, button, label) {
  button.disabled = true;
  const original = button.textContent;
  button.textContent = '正在切换…';
  message('正在切换，页面可能短暂断开…');
  try {
    const result = await request(endpoint, { method: 'POST', body: '{}' });
    if (result.restarting) {
      const deadline = Date.now() + 45000;
      while (Date.now() < deadline) {
        await new Promise((resolve) => setTimeout(resolve, 800));
        try {
          const data = await load();
          if (data.service.mode === expectedMode) { message(label); return; }
        } catch (_error) { /* service is restarting */ }
      }
      throw new Error('服务未在 45 秒内恢复，请查看 data/logs/service-switch.log');
    }
    await load();
    message(result.message);
  } catch (error) {
    message(error.message, true);
    button.disabled = false;
    button.textContent = original;
  }
}

document.querySelector('#start-lan').addEventListener('click', async () => {
  if (!confirm('页面会短暂断开并自动恢复。如有运行中或等待中的下载，服务将拒绝切换。继续吗？')) return;
  await switchMode('/api/auth/admin/lan/start', 'lan', document.querySelector('#start-lan'), '局域网远程连接已启动');
});

document.querySelector('#stop-lan').addEventListener('click', async () => {
  if (!confirm('关闭远程连接后，移动设备将暂时无法访问。继续吗？')) return;
  await switchMode('/api/auth/admin/lan/stop', 'local', document.querySelector('#stop-lan'), '已切回仅本机模式');
});

async function initialize() {
  const response = await fetch('/api/auth/status', { cache: 'no-store' });
  const auth = await response.json().catch(() => ({}));
  if (!auth.authenticated || auth.device?.device_id !== 'loopback') throw new Error('设备管理仅允许从 Mac 本机打开');
  csrfToken = auth.csrf_token;
  await load();
}

initialize().catch((error) => { list.textContent = error.message; message(error.message, true); });

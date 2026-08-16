const form = document.querySelector('#pair-form');
const pinInput = document.querySelector('#pair-pin');
const message = document.querySelector('#pair-message');
const submit = form.querySelector('button[type="submit"]');
const requested = new URLSearchParams(location.search).get('next') || '/';
const nextPath = requested.startsWith('/') && !requested.startsWith('//') ? requested : '/';

pinInput.addEventListener('input', () => {
  pinInput.value = pinInput.value.replace(/\D/g, '').slice(0, 4);
});

async function status() {
  const response = await fetch('/api/auth/status', { cache: 'no-store' });
  const payload = await response.json();
  if (payload.authenticated) location.replace(nextPath);
  if (!payload.pairing_open) {
    message.textContent = '当前没有开放的配对 PIN，请在 Mac 本机生成新 PIN。';
    submit.disabled = true;
  } else if (pinInput.value.length < 4) {
    message.textContent = '已检测到可用 PIN，请输入四位数字。';
    submit.disabled = false;
  }
}

let statusTimer = null;
function scheduleStatusCheck() {
  clearTimeout(statusTimer);
  statusTimer = setTimeout(async () => {
    try { await status(); } finally { scheduleStatusCheck(); }
  }, 4000);
}

form.addEventListener('submit', async (event) => {
  event.preventDefault();
  const pin = pinInput.value;
  if (!/^\d{4}$/.test(pin)) {
    message.textContent = '请输入完整的四位数字 PIN。';
    pinInput.focus();
    return;
  }
  submit.disabled = true;
  message.textContent = '正在配对…';
  try {
    const response = await fetch('/api/auth/pair', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ pin, device_name: document.querySelector('#device-name').value }),
    });
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(payload.remaining_attempts > 0 ? `${payload.error}，本轮冷却前还可尝试 ${payload.remaining_attempts} 次` : (payload.error || '配对失败'));
    message.textContent = '配对成功，正在进入书库…';
    location.replace(nextPath);
  } catch (error) {
    message.textContent = error.message;
    pinInput.select();
    submit.disabled = false;
  }
});

status().catch(() => { message.textContent = '暂时无法连接 Mac 服务。'; }).finally(scheduleStatusCheck);

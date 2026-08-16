import { createExclusivePoller } from './polling.mjs';

const DEFAULT_LIBRARY_PAGE_SIZE = 36;
const LIBRARY_PAGE_MIN = 12;
const LIBRARY_PAGE_MAX = 60;

const state = {
  view: 'library',
  items: [],
  hiddenItems: [],
  hiddenPage: 0,
  hiddenPages: 0,
  selected: new Set(),
  selectionMode: false,
  lastSelected: null,
  currentItem: null,
  discover: [],
  tagFilters: [],
  manualTags: [],
  libraryPage: 0,
  libraryPages: 0,
  libraryPageSize: DEFAULT_LIBRARY_PAGE_SIZE,
  libraryRequestToken: 0,
  titleImportToken: null,
  downloadItems: [],
  downloadTasks: [],
  downloadTimer: null,
};

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
const esc = (value) => String(value ?? '').replace(/[&<>"']/g, (char) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[char]));
let csrfToken = null;
let taskPoller;
let scanPoller;

async function loadAuthStatus() {
  const response = await fetch('/api/auth/status', { cache: 'no-store' });
  const payload = await response.json().catch(() => ({}));
  if (payload.authenticated && payload.csrf_token) csrfToken = payload.csrf_token;
  $('#remote-admin').classList.toggle('hidden', payload.device?.device_id !== 'loopback');
  if (payload.device?.device_id === 'loopback') $('#remote-admin').textContent = payload.lan_restart_supported === false ? '本机设备管理' : '远程连接';
  return payload;
}

async function ensureCsrf() {
  if (csrfToken) return csrfToken;
  const payload = await loadAuthStatus();
  if (!payload.authenticated) {
    location.replace(`/pair.html?next=${encodeURIComponent(location.pathname + location.search)}`);
    throw new Error('设备需要重新配对');
  }
  csrfToken = payload.csrf_token;
  return csrfToken;
}

function closeDialog(id) {
  const dialog = document.getElementById(id);
  if (dialog?.open) dialog.close();
}

function showActionDialog({ title, message, input = false, confirmLabel = '确定' }) {
  return new Promise((resolve) => {
    const dialog = $('#action-dialog');
    const inputNode = $('#action-input');
    let settled = false;
    const finish = (value) => {
      if (settled) return;
      settled = true;
      dialog.close();
      resolve(value);
    };
    $('#action-title').textContent = title;
    $('#action-message').textContent = message;
    $('#action-confirm').textContent = confirmLabel;
    inputNode.classList.toggle('hidden', !input);
    inputNode.value = '';
    $('#action-cancel').onclick = () => finish(input ? null : false);
    $('#action-confirm').onclick = () => finish(input ? inputNode.value : true);
    dialog.oncancel = (event) => { event.preventDefault(); finish(input ? null : false); };
    dialog.showModal();
    if (input) inputNode.focus();
  });
}

async function api(path, options = {}) {
  const method = String(options.method || 'GET').toUpperCase();
  const headers = { 'Content-Type': 'application/json', ...(options.headers || {}) };
  if (!['GET', 'HEAD', 'OPTIONS'].includes(method)) headers['X-CSRF-Token'] = await ensureCsrf();
  const response = await fetch(path, { ...options, headers });
  const payload = await response.json().catch(() => ({}));
  if (response.status === 401) {
    location.replace(`/pair.html?next=${encodeURIComponent(location.pathname + location.search)}`);
    throw new Error('设备配对已失效');
  }
  if (!response.ok) throw new Error(payload.error || `请求失败（${response.status}）`);
  return payload;
}

function toast(message, error = false) {
  const node = document.createElement('div');
  node.className = `toast${error ? ' error' : ''}`;
  node.textContent = message;
  $('#toast-region').append(node);
  setTimeout(() => node.remove(), 4200);
}

function formatBytes(value) {
  const number = Number(value || 0);
  if (number < 1024 * 1024) return `${Math.max(1, Math.round(number / 1024))} KB`;
  if (number < 1024 * 1024 * 1024) return `${(number / 1024 / 1024).toFixed(1)} MB`;
  return `${(number / 1024 / 1024 / 1024).toFixed(2)} GB`;
}

function stars(rating) {
  const normalized = Number(rating) || 0;
  const value = Math.max(0, Math.min(normalized, 5));
  const special = normalized === 6;
  const label = special ? '5 星+' : value ? `${value} 星` : '未评分';
  const symbols = special
    ? Array.from({ length: 5 }, () => '<span class="heart-symbol" aria-hidden="true">♥</span>').join('')
    : Array.from({ length: 5 }, (_, index) => (index < value ? '★' : '☆')).join('');
  return `<span class="stars-display${special ? ' special' : ''}" title="${label}" aria-label="${label}">${symbols}</span>`;
}

function tagsMarkup(tags = [], limit = 3) {
  return tags.slice(0, limit).map((tag) => `<span class="tag ${esc(tag.kind)}">${esc(tag.canonical_name || tag.name)}</span>`).join('');
}

function showView(view) {
  state.view = view;
  taskPoller?.stop();
  scanPoller?.stop();
  const canSelect = view === 'library' || view === 'hidden';
  $('#selection-mode').classList.toggle('hidden', !canSelect);
  if (!canSelect && state.selectionMode) exitSelection();
  $$('.nav-link').forEach((button) => button.classList.toggle('active', button.dataset.view === view));
  $$('.view-panel').forEach((panel) => panel.classList.toggle('active-view', panel.id === `${view}-view`));
  if (view === 'library') { loadLibrary(); void scanPoller?.start(); }
  if (view === 'hidden') { state.hiddenPage = 0; loadHidden(); }
  if (view === 'discover') loadDiscover();
  if (view === 'download') loadDownload();
  if (view === 'tasks') void taskPoller?.start();
}

function renderStats(result) {
  $('#library-count').textContent = result.total;
  const stats = result.stats || {};
  $('#library-stats').innerHTML = `<div class="stat"><strong>${stats.items ?? result.total}</strong>本漫画</div><div class="stat"><strong>${stats.pages ?? 0}</strong>张页面</div><div class="stat"><strong>${stats.issues ?? 0}</strong>个问题</div>`;
}

function getLibraryColumnCount() {
  const grid = $('#library-grid');
  if (!grid) return 4;
  const template = getComputedStyle(grid).gridTemplateColumns.trim();
  if (!template || template === 'none') return 4;
  const repeatMatch = template.match(/^repeat\(\s*(\d+)\s*,/);
  if (repeatMatch) return Number(repeatMatch[1]);
  let depth = 0;
  let tracks = 0;
  let hasToken = false;
  for (const character of template) {
    if (character === '(') depth += 1;
    else if (character === ')') depth = Math.max(0, depth - 1);
    else if (/\s/.test(character) && depth === 0) {
      if (hasToken) tracks += 1;
      hasToken = false;
    } else {
      hasToken = true;
    }
  }
  if (hasToken) tracks += 1;
  return Math.max(1, tracks || 4);
}

function pageSizeForLibraryColumns(columns) {
  if (columns === 1) return 15;
  if (columns === 2) return 16;
  if (columns === 5) return 35;
  return DEFAULT_LIBRARY_PAGE_SIZE;
}

function syncLibraryPageSize(preservePosition = true) {
  const nextSize = Math.max(LIBRARY_PAGE_MIN, Math.min(LIBRARY_PAGE_MAX, pageSizeForLibraryColumns(getLibraryColumnCount())));
  if (nextSize === state.libraryPageSize) return false;
  const previousOffset = state.libraryPage * state.libraryPageSize;
  state.libraryPageSize = nextSize;
  state.libraryPage = preservePosition ? Math.floor(previousOffset / nextSize) : 0;
  return true;
}

async function loadLibrary() {
  syncLibraryPageSize();
  const requestToken = ++state.libraryRequestToken;
  const params = new URLSearchParams({ view: 'library', search: $('#search').value.trim(), rating: $('#rating-filter').value, issue: $('#issue-filter').value, sort: $('#sort').value, page: String(state.libraryPage), limit: String(state.libraryPageSize) });
  state.tagFilters.forEach((tag) => params.append('tag', tag));
  try {
    const result = await api(`/api/library?${params}`);
    if (requestToken !== state.libraryRequestToken || state.view !== 'library') return;
    if (result.pages && state.libraryPage >= result.pages) {
      state.libraryPage = result.pages - 1;
      return loadLibrary();
    }
    state.items = result.items;
    state.libraryPages = result.pages || 0;
    renderStats(result);
    $('#page-title').textContent = $('#search').value.trim() ? `搜索结果 · ${result.total}` : '全部漫画';
    renderGrid($('#library-grid'), state.items);
    $('#empty-state').classList.toggle('hidden', state.items.length !== 0);
    renderPagination(result);
  } catch (error) { toast(error.message, true); }
}

let libraryResizeTimer = null;
function scheduleLibraryPageSizeSync() {
  clearTimeout(libraryResizeTimer);
  libraryResizeTimer = setTimeout(() => {
    if (state.view === 'library' && syncLibraryPageSize()) loadLibrary();
  }, 180);
}

const libraryGrid = $('#library-grid');
if (libraryGrid && typeof ResizeObserver !== 'undefined') {
  new ResizeObserver(scheduleLibraryPageSizeSync).observe(libraryGrid);
}
window.addEventListener('resize', scheduleLibraryPageSizeSync);

function renderPagination(result) {
  const pagination = $('#library-pagination');
  const pages = Number(result.pages || 0);
  pagination.classList.toggle('hidden', pages <= 1);
  $('#library-page-label').textContent = pages ? `第 ${Number(result.page) + 1} / ${pages} 页 · 当前页 ${result.items.length} 本` : '';
  $('#library-prev').disabled = Number(result.page) <= 0;
  $('#library-next').disabled = Number(result.page) >= pages - 1;
}

async function loadHidden() {
  try {
    const result = await api(`/api/library?view=hidden&limit=${DEFAULT_LIBRARY_PAGE_SIZE}&page=${state.hiddenPage}&sort=recent`);
    state.hiddenItems = result.items;
    renderGrid($('#hidden-grid'), state.hiddenItems);
    state.hiddenPages = result.pages || 0;
    const pagination = $('#hidden-pagination');
    pagination.classList.toggle('hidden', state.hiddenPages <= 1);
    $('#hidden-page-label').textContent = state.hiddenPages ? `第 ${state.hiddenPage + 1} / ${state.hiddenPages} 页 · 当前页 ${result.items.length} 本` : '';
    $('#hidden-prev').disabled = state.hiddenPage <= 0;
    $('#hidden-next').disabled = state.hiddenPage >= state.hiddenPages - 1;
  } catch (error) { toast(error.message, true); }
}

function renderGrid(container, items) {
  container.innerHTML = '';
  for (const item of items) {
    const fragment = $('#card-template').content.cloneNode(true);
    const card = $('.book-card', fragment);
    card.dataset.id = item.id;
    $('.cover', fragment).src = item.thumbnail_url;
    $('.cover', fragment).alt = item.title;
    $('.card-id', fragment).textContent = item.external_id ? `JM${item.external_id}` : item.id;
    $('.card-title', fragment).textContent = item.title;
    if (item.display_title && item.source_title && item.display_title !== item.source_title) {
      $('.card-source-title', fragment).textContent = item.source_title;
      $('.card-source-title', fragment).classList.remove('hidden');
    }
    $('.stars', fragment).innerHTML = stars(item.rating);
    $('.page-count', fragment).textContent = `${item.page_count} 页 · ${formatBytes(item.total_bytes)}`;
    $('.tag-line', fragment).innerHTML = tagsMarkup(item.tags);
    $('.issue-badge', fragment).classList.toggle('hidden', !(item.issues?.length && !item.issue_ignored));
    $('.hidden-badge', fragment).classList.toggle('hidden', !item.hidden);
    if (state.selected.has(item.id)) card.classList.add('selected');
    $('.card-select', fragment).addEventListener('click', (event) => { event.stopPropagation(); selectItem(item.id, event); });
    $('.cover-button', fragment).addEventListener('click', (event) => {
      if (state.selectionMode) selectItem(item.id, event);
      else openDetails(item.id);
    });
    container.append(fragment);
  }
}

function selectItem(id, event = {}) {
  if (!state.selectionMode) return;
  const items = state.view === 'hidden' ? state.hiddenItems : state.items;
  if (event.shiftKey && state.lastSelected) {
    const start = items.findIndex((item) => item.id === state.lastSelected);
    const end = items.findIndex((item) => item.id === id);
    if (start >= 0 && end >= 0) {
      const [low, high] = [Math.min(start, end), Math.max(start, end)];
      items.slice(low, high + 1).forEach((item) => state.selected.add(item.id));
    }
  } else if (state.selected.has(id)) {
    state.selected.delete(id);
  } else {
    state.selected.add(id);
  }
  state.lastSelected = id;
  updateSelectionUI();
}

function updateSelectionUI() {
  document.body.classList.toggle('selection-mode', state.selectionMode);
  $('#selection-bar').classList.toggle('hidden', !state.selectionMode);
  $('#selected-count').textContent = state.selected.size;
  $$('.book-card').forEach((card) => card.classList.toggle('selected', state.selected.has(card.dataset.id)));
}

function enterSelection() {
  state.selectionMode = true;
  updateSelectionUI();
}

function exitSelection() {
  state.selectionMode = false;
  state.selected.clear();
  state.lastSelected = null;
  updateSelectionUI();
}

function moveDetailNoteToHeader(root) {
  const noteSection = $('#note-input', root)?.closest('.detail-section');
  const detailHead = $('.detail-head', root);
  if (!noteSection || !detailHead) return;
  noteSection.classList.add('detail-note');
  detailHead.append(noteSection);
}

async function openDetails(id) {
  try {
    const item = await api(`/api/library/${encodeURIComponent(id)}`);
    state.currentItem = item;
    const dialog = $('#detail-dialog');
    const effectiveDirection = item.effective_reading_direction || 'ltr';
    const coverPageNumber = item.cover_page_number || (item.page_count ? 1 : '');
    $('#detail-content').innerHTML = `<div class="detail-head"><img class="detail-cover" src="${item.thumbnail_url}" alt="${esc(item.title)}"><div class="detail-copy"><div class="eyebrow">${item.media_type.toUpperCase()} ITEM</div><h2>${esc(item.title)}</h2>${item.display_title && item.source_title && item.display_title !== item.source_title ? `<div class="detail-source-title">原始名称：${esc(item.source_title)}</div>` : ''}<div class="detail-id">${esc(item.external_id ? `JM${item.external_id}` : item.id)}</div><p class="muted">${item.page_count} 页 · ${formatBytes(item.total_bytes)} · ${item.author_text ? `作者：${esc(item.author_text)}` : '未记录作者'}</p><div class="detail-actions"><button id="open-reader" class="primary-btn">开始阅读</button><button id="toggle-hidden" class="secondary-btn">${item.hidden ? '恢复显示' : '隐藏'}</button><button id="recheck-item" class="ghost-btn">重新检查本书</button></div></div></div><div class="detail-section"><div class="detail-label">显示名称</div><div class="title-edit-row"><input id="display-title-input" class="small-input" value="${esc(item.display_title || '')}" placeholder="留空则使用原始名称"><button id="save-display-title" class="secondary-btn">保存名称</button></div><p class="muted">原始名称：${esc(item.source_title || item.title)} · 只影响 WebUI，不会重命名文件夹。</p></div><div class="detail-section"><div class="detail-label">阅读布局与翻页</div><div class="reader-settings"><label>阅读布局<select id="reading-layout"><option value="paged" ${item.reading_layout !== 'vertical' ? 'selected' : ''}>传统分页</option><option value="vertical" ${item.reading_layout === 'vertical' ? 'selected' : ''}>连续条漫</option></select></label><label class="check-label"><input id="reading-layout-locked" type="checkbox" ${item.reading_layout_locked ? 'checked' : ''}> 锁定阅读布局</label><label>阅读方向<select id="reading-direction"><option value="inherit" ${item.reading_direction === 'inherit' ? 'selected' : ''}>跟随全局（${effectiveDirection === 'rtl' ? '右 ← 左' : '左 → 右'}）</option><option value="ltr" ${item.reading_direction === 'ltr' ? 'selected' : ''}>左 → 右</option><option value="rtl" ${item.reading_direction === 'rtl' ? 'selected' : ''}>右 ← 左</option></select></label><label class="check-label"><input id="spread-cover-single" type="checkbox" ${item.spread_cover_single ? 'checked' : ''}> 双页模式封面单独显示</label><button id="save-reader-settings" class="secondary-btn">保存阅读设置</button></div><p class="muted">连续条漫模式暂不使用阅读方向和双页设置；切回分页后会恢复。</p></div><div class="detail-section"><div class="detail-label">评分</div><div class="rating-picker">${[1, 2, 3, 4, 5, 6].map((value) => `<button data-rating="${value}" class="${value === 6 ? 'special' : ''} ${item.rating >= value ? 'active' : ''}" title="${value === 6 ? '5 星+' : `${value} 星`}">${value === 6 ? '✦' : '★'}</button>`).join('')}<button id="clear-rating" data-rating="0" class="rating-clear ${!item.rating ? 'active' : ''}" title="清除评分">清除</button></div></div><div class="detail-section"><div class="detail-label">备注 <span id="note-status" class="save-status">已保存</span></div><textarea id="note-input" class="note-input" placeholder="写一句简短备注…">${esc(item.note)}</textarea></div><div class="detail-section"><div class="detail-label">标签 · 自动识别结果可人工锁定</div><div id="tag-editor" class="tag-editor">${item.tags.map((tag) => `<span class="tag ${esc(tag.kind)}">${esc(tag.canonical_name || tag.name)}${tag.item_source === 'manual' ? '<button class="tag-remove" data-tag-id="' + tag.id + '">×</button>' : ''}</span>`).join('') || '<span class="muted">暂无标签</span>'}</div><div class="add-tag-row"><input id="new-tag" class="small-input" placeholder="新增人工标签"><select id="new-tag-kind" class="small-input"><option value="topic">主题</option><option value="work">作品/IP</option><option value="character">角色</option></select><button id="add-tag" class="secondary-btn">添加</button></div></div>${item.issues?.length ? `<div class="detail-section"><div class="detail-label">存在问题</div><p class="muted issue-text">${item.issues.map((issue) => esc(issue.message)).join('；')}</p><div class="detail-actions"><button id="ignore-issue" class="ghost-btn">${item.issue_ignored ? '取消忽略' : '标记为已知问题'}</button></div></div>` : ''}`;
    moveDetailNoteToHeader($('#detail-content'));
    const coverSection = `<div class="detail-section"><div class="detail-label">书库封面</div><div class="cover-setting-row"><label>使用第 <input id="cover-page-input" class="small-input cover-page-input" type="number" min="1" max="${item.page_count}" value="${coverPageNumber}" ${item.page_count ? '' : 'disabled'}> 页</label><button id="save-cover-page" class="secondary-btn" ${item.page_count ? '' : 'disabled'}>保存封面</button><button id="reset-cover-page" class="ghost-btn" ${item.page_count ? '' : 'disabled'}>恢复自动封面</button></div><p id="cover-page-status" class="muted">当前显示第 ${coverPageNumber || '—'} 页${item.cover_source === 'manual' ? '（手动设置）' : '（自动）'}；只影响 WebUI，不会修改原始图片。</p></div>`;
    const readingSection = $$('.detail-section', $('#detail-content')).find((section) => $('#reading-layout', section));
    readingSection?.insertAdjacentHTML('beforebegin', coverSection);
    $$('.dialog-close').forEach((button) => button.onclick = () => closeDialog(button.dataset.close));
    $('#open-reader').onclick = () => openReader(item);
    $('#toggle-hidden').onclick = () => updateItem(item.id, { hidden: !item.hidden }, true);
    $('#recheck-item').onclick = () => { toast('正在重新检查本书…'); api(`/api/library/${encodeURIComponent(item.id)}/rescan`, { method: 'POST' }).then(() => toast('本书检查任务已加入任务中心')).catch((error) => toast(error.message, true)); };
    $('#save-display-title').onclick = async () => { const saved = await updateItem(item.id, { display_title: $('#display-title-input').value }); if (saved) { toast('显示名称已保存'); openDetails(item.id); loadLibrary(); } };
    const saveCoverPage = async (pageNumber) => {
      const saved = await updateItem(item.id, { cover_page: pageNumber });
      if (!saved) return;
      $('.detail-cover', dialog).src = saved.thumbnail_url;
      $('#cover-page-input').value = saved.cover_page_number || 1;
      $('#cover-page-status').textContent = `当前显示第 ${saved.cover_page_number || 1} 页${saved.cover_source === 'manual' ? '（手动设置）' : '（自动）'}；只影响 WebUI，不会修改原始图片。`;
      await loadLibrary();
    };
    $('#save-cover-page').onclick = () => {
      const value = Number($('#cover-page-input').value);
      if (!Number.isInteger(value) || value < 1 || value > item.page_count) {
        toast(`封面页码必须在 1–${item.page_count} 范围内`, true);
        return;
      }
      void saveCoverPage(value);
    };
    $('#reset-cover-page').onclick = () => void saveCoverPage(null);
    $('#save-reader-settings').onclick = async () => { const saved = await updateItem(item.id, { reading_layout: $('#reading-layout').value, reading_layout_locked: $('#reading-layout-locked').checked, reading_direction: $('#reading-direction').value, spread_cover_single: $('#spread-cover-single').checked }); if (saved) { toast('阅读设置已保存'); openDetails(item.id); } };
    $$('.rating-picker button').forEach((button) => button.onclick = async () => {
      const saved = await updateItem(item.id, { rating: Number(button.dataset.rating) });
      if (!saved) return;
      $$('.rating-picker button').forEach((ratingButton) => { const value = Number(ratingButton.dataset.rating); ratingButton.classList.toggle('active', value === 0 ? saved.rating === 0 : value <= saved.rating); });
      await loadLibrary();
    });
    $('#note-input').onblur = async () => { $('#note-status').textContent = '保存中…'; const saved = await updateItem(item.id, { note: $('#note-input').value }); $('#note-status').textContent = saved ? '已保存' : '保存失败'; };
    $('#add-tag').onclick = () => addTag(item.id);
    $$('.tag-remove').forEach((button) => button.onclick = () => removeTag(item.id, Number(button.dataset.tagId)));
    const ignoreButton = $('#ignore-issue');
    if (ignoreButton) ignoreButton.onclick = () => updateItem(item.id, { issue_ignored: !item.issue_ignored }, true);
    dialog.showModal();
  } catch (error) { toast(error.message, true); }
}

async function updateItem(id, fields, reload = false) {
  try {
    const saved = await api(`/api/library/${encodeURIComponent(id)}`, { method: 'PATCH', body: JSON.stringify(fields) });
    toast('已保存');
    if (reload) { $('#detail-dialog').close(); await loadLibrary(); if (state.view === 'hidden') await loadHidden(); }
    return saved;
  } catch (error) { toast(error.message, true); return null; }
}

function renderTagFilters() {
  $('#tag-filter-chips').innerHTML = state.tagFilters.map((tag) => `<span class="filter-chip">${esc(tag)}<button type="button" class="filter-chip-remove" data-tag="${esc(tag)}" aria-label="取消 ${esc(tag)} 筛选">×</button></span>`).join('');
}

async function loadManualTags() {
  try {
    const result = await api('/api/tags');
    state.manualTags = result.tags.filter((tag) => Number(tag.manual_count) > 0);
    $('#manual-tag-options').innerHTML = state.manualTags.map((tag) => `<option value="${esc(tag.canonical_name || tag.name)}">${esc(tag.kind)}</option>`).join('');
  } catch (error) { toast(error.message, true); }
}

function selectManualTag(value) {
  const normalized = value.trim().toLowerCase();
  const tag = state.manualTags.find((item) => (item.canonical_name || item.name).toLowerCase() === normalized);
  if (!tag) return;
  const selected = tag.canonical_name || tag.name;
  if (!state.tagFilters.includes(selected)) state.tagFilters.push(selected);
  $('#tag-filter-input').value = '';
  renderTagFilters();
  state.libraryPage = 0;
  loadLibrary();
}

async function addTag(itemId) {
  const name = $('#new-tag').value.trim();
  if (!name) return;
  try {
    await api(`/api/library/${encodeURIComponent(itemId)}/tags`, { method: 'POST', body: JSON.stringify({ name, kind: $('#new-tag-kind').value }) });
    await loadManualTags();
    toast('人工标签已锁定');
    openDetails(itemId);
  } catch (error) { toast(error.message, true); }
}

async function removeTag(itemId, tagId) {
  try {
    await api(`/api/library/${encodeURIComponent(itemId)}/tags/remove`, { method: 'POST', body: JSON.stringify({ tag_id: tagId }) });
    await loadManualTags();
    toast('标签已移除');
    openDetails(itemId);
  } catch (error) { toast(error.message, true); }
}

function openReader(item) {
  const readerUrl = `/reader.html?id=${encodeURIComponent(item.id)}`;
  const readerWindow = window.open(readerUrl, '_blank');
  if (!readerWindow) {
    toast('浏览器阻止了新标签页，请允许本地页面打开标签页', true);
    return;
  }
  $('#detail-dialog').close();
}

window.addEventListener('message', (event) => {
  if (event.origin !== window.location.origin || event.data?.type !== 'jm-rating-updated') return;
  if (state.view === 'library') loadLibrary();
  if (state.view === 'hidden') loadHidden();
  if ($('#detail-dialog').open && state.currentItem?.id === event.data.itemId) openDetails(event.data.itemId);
});

function parseDownloadIds(text) {
  const ids = [];
  const seen = new Set();
  for (const token of String(text || '').split(/[\s,，、;；]+/)) {
    let value = token.trim().toLowerCase();
    if (!value) continue;
    if (value.startsWith('jm')) value = value.slice(2).trim();
    if (/^\d{1,8}$/.test(value) && !seen.has(value)) { seen.add(value); ids.push(value); }
  }
  return ids;
}

function loadDownload() {
  loadRecentDownloads();
  pollDownloadQueue();
}

async function parseAndDownload() {
  const ids = parseDownloadIds($('#download-input').value);
  if (!ids.length) return toast('没有识别到有效编号(1-8 位数字)', true);
  $('#download-parse').disabled = true;
  try {
    const result = await api('/api/downloads/batch', { method: 'POST', body: JSON.stringify({ ids }) });
    state.downloadItems = result.items.map((item) => ({ ...item, title: item.title || (String(item.id).startsWith('JM') ? item.id : `JM${item.id}`) }));
    renderDownloadList();
    $('#download-input').value = '';
    const queued = result.items.filter((item) => item.status === 'queued').length;
    toast(queued ? `已加入 ${queued} 本下载,其余 ${result.items.length - queued} 本已跳过` : '没有新增下载(均已入库或无效)');
    pollDownloadQueue();
  } catch (error) { toast(error.message, true); }
  finally { $('#download-parse').disabled = false; }
}

function renderDownloadList() {
  const container = $('#download-result');
  if (!state.downloadItems.length) { container.innerHTML = ''; return; }
  const tasks = state.downloadTasks || [];
  const byTaskId = new Map(tasks.map((task) => [task.id, task]));
  const byExternal = new Map();
  tasks.forEach((task) => { const ext = String(task.params?.external_id ?? ''); if (ext) byExternal.set(ext, task); });
  container.innerHTML = state.downloadItems.map((item) => {
    const task = item.task_id ? byTaskId.get(item.task_id) : byExternal.get(String(item.id));
    if (item.status === 'invalid') {
      return `<div class="download-item"><div class="download-item-head"><span class="download-id">${esc(item.id)}</span><span class="download-status status-error">无效编号</span></div></div>`;
    }
    if (item.status === 'already_in_library') {
      return `<div class="download-item"><div class="download-item-head"><span class="download-id">JM${esc(item.id)}</span><span class="download-title" title="${esc(item.title || '')}">${esc(item.title || '')}</span><span class="download-status status-skip">已在书库</span></div></div>`;
    }
    const progress = task ? Math.max(0, Math.min(1, Number(task.progress) || 0)) : 0;
    const statusText = task ? taskStatus(task.status) : '排队中';
    const statusClass = task && ['failed', 'cancelled'].includes(task.status) ? 'status-error' : task?.status === 'completed' ? 'status-done' : '';
    const title = task?.current_file || item.title || `JM${item.id}`;
    return `<div class="download-item">
      <div class="download-item-head">
        <span class="download-id">JM${esc(item.id)}</span>
        <span class="download-title" title="${esc(title)}">${esc(title)}</span>
        <span class="download-status ${statusClass}">${statusText}${task?.status === 'completed' ? ' ✓' : ''}</span>
      </div>
      <div class="progress-track"><div class="progress-value" style="width:${Math.round(progress * 100)}%"></div></div>
      ${task && ['failed', 'cancelled'].includes(task.status) ? `<div class="download-item-actions"><button class="ghost-btn task-retry" data-id="${task.id}">重试</button></div>` : ''}
    </div>`;
  }).join('');
  $$('#download-result .task-retry').forEach((button) => button.onclick = () => taskAction(button.dataset.id, 'retry'));
}

function pollDownloadQueue() {
  clearTimeout(state.downloadTimer);
  if (state.view !== 'download') return;
  loadDownloadTasks().finally(() => {
    if (state.view === 'download') state.downloadTimer = setTimeout(pollDownloadQueue, 1800);
  });
}

async function loadDownloadTasks() {
  try {
    const result = await api('/api/tasks?kind=download');
    state.downloadTasks = result.tasks;
    renderDownloadList();
  } catch (error) { /* 下一次轮询重试 */ }
}

async function loadRecentDownloads() {
  try {
    const result = await api('/api/downloads/recent');
    $('#download-recent-list').innerHTML = result.items.map((item) => `
      <div class="download-recent-item">
        <span class="download-id">JM${esc(item.id)}</span>
        <span class="download-title" title="${esc(item.title)}">${esc(item.title)}</span>
        <button class="ghost-btn download-redownload" data-id="${esc(item.id)}">再次下载</button>
      </div>`).join('') || '<p class="muted">还没有下载记录</p>';
    $$('#download-recent-list .download-redownload').forEach((button) => button.onclick = () => {
      $('#download-input').value = button.dataset.id;
      parseAndDownload();
    });
  } catch (error) { /* 静默 */ }
}

async function loadDiscover() {
  $('#discover-grid').innerHTML = '<div class="empty-state"><h3>正在在线检索…</h3><p>随机生成 3 个 JM 编号并下载封面，请稍候。</p></div>';
  try { state.discover = (await api('/api/discover')).items; renderDiscover(); } catch (error) { $('#discover-grid').innerHTML = '<div class="empty-state"><h3>在线检索失败</h3><p>请确认 JM 下载器网络可用后重试。</p></div>'; toast(error.message, true); }
}

function renderDiscover() {
  $('#discover-grid').innerHTML = state.discover.map((item, index) => `<article class="discover-card"><div><div class="discover-number">0${index + 1} / ONLINE CANDIDATE</div>${item.cover_url ? `<img class="discover-cover" src="${esc(item.cover_url)}" alt="">` : '<div class="discover-cover discover-cover-placeholder" aria-label="封面暂不可用">JM</div>'}<h3>${esc(item.title)}</h3><div class="discover-tags">${(item.tags || []).map((tag) => `<span class="tag">${esc(typeof tag === 'string' ? tag : tag.name || tag.title)}</span>`).join('')}</div></div><div class="discover-footer"><span class="muted">JM${esc(item.external_id)}</span><div class="bar-actions"><button class="ghost-btn discover-skip" data-id="${esc(item.external_id)}">跳过</button><button class="ghost-btn discover-hide" data-id="${esc(item.external_id)}" data-title="${esc(item.title)}">不再推荐</button><button class="primary-btn discover-download" data-id="${esc(item.external_id)}" data-title="${esc(item.title)}">开始下载</button></div></div></article>`).join('') || '<div class="empty-state"><h3>本轮没有有效候选</h3><p>随机编号可能不存在，请点击“换一组”重试。</p></div>';
  $$('.discover-download').forEach((button) => button.onclick = async () => {
    button.disabled = true; button.textContent = '已加入任务';
    try { await api('/api/discover/download', { method: 'POST', body: JSON.stringify({ external_id: button.dataset.id, title: button.dataset.title }) }); toast('下载任务已加入任务中心'); } catch (error) { button.disabled = false; button.textContent = '开始下载'; toast(error.message, true); }
  });
  $$('.discover-skip').forEach((button) => button.onclick = () => { state.discover = state.discover.filter((item) => item.external_id !== button.dataset.id); renderDiscover(); });
  $$('.discover-hide').forEach((button) => button.onclick = async () => {
    try { await api('/api/discover/not-recommended', { method: 'POST', body: JSON.stringify({ external_id: button.dataset.id, title: button.dataset.title }) }); state.discover = state.discover.filter((item) => item.external_id !== button.dataset.id); renderDiscover(); toast('已加入不再推荐'); } catch (error) { toast(error.message, true); }
  });
}

async function loadTasks() {
  if (state.view !== 'tasks') return false;
  try {
    const params = new URLSearchParams({ status: $('#task-status-filter').value, kind: $('#task-kind-filter').value });
    const result = await api(`/api/tasks?${params}`);
    if (state.view !== 'tasks') return false;
    renderTasks(result.tasks);
    return state.view === 'tasks' && result.tasks.some((task) => ['waiting', 'running'].includes(task.status)) ? 1800 : false;
  } catch (error) { toast(error.message, true); return state.view === 'tasks' ? 4000 : false; }
}

function taskLabel(task) { return ({ scan: '书库扫描', export: '7z 导出', download: 'JM 下载' }[task.kind] || task.kind); }
function taskStatus(task) { return ({ waiting: '等待中', running: '执行中', completed: '已完成', failed: '失败', cancelled: '已取消' }[task.status] || task.status); }
function formatDateTime(value) { const date = new Date(value); return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', { hour12: false }); }
function renderTasks(tasks) {
  $('#tasks-list').innerHTML = tasks.map((task) => { const progress = Math.max(0, Math.min(1, Number(task.progress) || 0)); return `<article class="task-row"><div><div class="task-kind">${taskLabel(task)} · ${taskStatus(task)}</div><div class="task-time">${esc(formatDateTime(task.created_at))}</div></div><div><div class="progress-track"><div class="progress-value" style="width:${Math.round(progress * 100)}%"></div></div><div class="task-current">${esc(task.current_file || task.error || '等待开始')}</div>${task.error ? `<div class="task-error">${esc(task.error)}</div>` : ''}</div><div class="task-actions">${['waiting', 'running'].includes(task.status) ? `<button class="ghost-btn task-cancel" data-id="${task.id}">取消</button>` : ''}${['failed', 'cancelled'].includes(task.status) ? `<button class="ghost-btn task-retry" data-id="${task.id}">重试</button>` : ''}${task.status === 'completed' && task.artifact_path ? `<a class="secondary-btn task-download" href="/api/tasks/${task.id}/artifact" download>下载到此设备</a><button class="secondary-btn task-reveal mac-only-action" data-id="${task.id}">在文件管理器中显示</button>` : ''}</div></article>`; }).join('') || '<div class="empty-state"><h3>还没有后台任务</h3><p>扫描、下载或导出后，任务会出现在这里。</p></div>';
  $$('.task-cancel').forEach((button) => button.onclick = () => taskAction(button.dataset.id, 'cancel'));
  $$('.task-retry').forEach((button) => button.onclick = () => taskAction(button.dataset.id, 'retry'));
  $$('.task-reveal').forEach((button) => button.onclick = () => taskAction(button.dataset.id, 'reveal'));
}

async function taskAction(id, action) {
  try { await api(`/api/tasks/${id}/${action}`, { method: 'POST' }); toast(action === 'cancel' ? '任务已请求取消' : action === 'retry' ? '已重新加入任务队列' : '已在文件管理器中定位'); if (state.view === 'tasks') void taskPoller.start(); } catch (error) { toast(error.message, true); }
}

async function exportSelected() {
  if (!state.selected.size) return toast('请先选择漫画', true);
  try { const result = await api('/api/export', { method: 'POST', body: JSON.stringify({ item_ids: [...state.selected] }) }); toast('导出任务已加入任务中心'); exitSelection(); showView('tasks'); } catch (error) { toast(error.message, true); }
}

async function bulkTagSelected() {
  if (!state.selected.size) return toast('请先选择漫画', true);
  const name = await showActionDialog({ title: '批量添加人工标签', message: `给选中的 ${state.selected.size} 本漫画添加什么标签？`, input: true, confirmLabel: '添加' });
  if (!name?.trim()) return;
  try {
    await api('/api/library/bulk-tags', { method: 'POST', body: JSON.stringify({ item_ids: [...state.selected], name: name.trim(), kind: 'topic' }) });
    await loadManualTags();
    toast(`已给 ${state.selected.size} 本漫画添加人工标签`);
    exitSelection();
    loadLibrary();
  } catch (error) { toast(error.message, true); }
}

function titleSummaryText(summary) {
  return `将更新 ${summary.updated || 0} 本 · 无变化 ${summary.unchanged || 0} · 空白跳过 ${summary.blank || 0} · 无法匹配 ${summary.unmatched || 0} · 重复冲突 ${summary.duplicate || 0} · 格式错误 ${summary.format_errors || 0}${summary.warnings ? ` · 警告 ${summary.warnings}` : ''}`;
}

function renderTitleImportPreview(result) {
  const summary = result.summary || {};
  $('#title-import-summary').textContent = titleSummaryText(summary);
  const rows = (result.changes || []).slice(0, 240);
  $('#title-import-preview').classList.remove('hidden');
  $('#title-import-preview').innerHTML = `<div class="title-preview-head"><strong>导入预览</strong><span class="muted">${rows.length}${(result.changes || []).length > rows.length ? ` / ${(result.changes || []).length}` : ''} 行</span></div><div class="title-preview-table-wrap"><table class="title-preview-table"><thead><tr><th>行</th><th>item_id</th><th>状态</th><th>修改前</th><th>修改后</th><th>说明</th></tr></thead><tbody>${rows.map((row) => `<tr><td>${esc(row.row_number)}</td><td><code>${esc(row.item_id)}</code></td><td><span class="preview-status preview-${row.status === '将更新' ? 'update' : row.status === '无变化' || row.status === '留空跳过' ? 'skip' : 'error'}">${esc(row.status)}</span></td><td>${esc(row.before || '')}</td><td>${esc(row.after || '')}</td><td>${esc(row.message || '')}</td></tr>`).join('') || '<tr><td colspan="6">没有可预览的数据行</td></tr>'}</tbody></table></div>`;
  $('#confirm-title-import').disabled = !result.can_confirm || !summary.updated;
}

async function previewTitleImport() {
  const file = $('#title-file').files?.[0];
  if (!file) return toast('请先选择 .xlsx 文件', true);
  const form = new FormData();
  form.append('file', file, file.name);
  try {
    const response = await fetch('/api/library/titles/import/preview', { method: 'POST', headers: { 'X-CSRF-Token': await ensureCsrf() }, body: form });
    const result = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(result.error || `请求失败（${response.status}）`);
    state.titleImportToken = result.import_token;
    renderTitleImportPreview(result);
    toast(result.can_confirm ? '预览完成，请检查后确认导入' : '预览发现格式错误，修正 Excel 后重新上传', !result.can_confirm);
  } catch (error) { toast(error.message, true); }
}

async function confirmTitleImport() {
  if (!state.titleImportToken) return toast('请先完成导入预览', true);
  try {
    const result = await api('/api/library/titles/import/confirm', { method: 'POST', body: JSON.stringify({ import_token: state.titleImportToken }) });
    state.titleImportToken = null;
    $('#title-file').value = '';
    $('#title-file-label').textContent = '选择处理后的 .xlsx 文件';
    $('#preview-title-import').disabled = true;
    $('#confirm-title-import').disabled = true;
    $('#title-import-preview').classList.add('hidden');
    $('#title-import-summary').textContent = '导入完成。可以继续导出或处理下一批名称。';
    toast(`导入完成：更新 ${result.updated} 本，跳过 ${result.skipped} 本`);
    loadLibrary();
  } catch (error) { toast(error.message, true); }
}

async function renderBackups() {
  try {
    const result = await api('/api/backups');
    $('#backups-list').innerHTML = result.backups.map((backup) => backup.valid === false ? `<div class="backup-row invalid"><div><strong>${esc(backup.path)}</strong><div class="backup-meta">${esc(backup.error || '备份文件无效')}</div></div></div>` : `<div class="backup-row"><div><strong>${esc(backup.created_at || backup.path)}</strong><div class="backup-meta">${backup.summary.items || 0} 本 · ${backup.summary.tags || 0} 个标签 · ${backup.summary.tasks || 0} 条任务</div></div><button class="secondary-btn restore-backup" data-path="${esc(backup.path)}">预览并恢复</button></div>`).join('') || '<p class="muted">还没有备份。</p>';
    $$('.restore-backup').forEach((button) => button.onclick = () => restoreBackup(button.dataset.path));
  } catch (error) { toast(error.message, true); }
}

async function renderAliases() {
  try {
    const result = await api('/api/aliases');
    $('#aliases-list').innerHTML = result.aliases.map((alias) => `<span class="tag ${esc(alias.kind)}">${esc(alias.alias)} → ${esc(alias.canonical_name)}</span>`).join('') || '<span class="muted">还没有别名规则</span>';
  } catch (error) { toast(error.message, true); }
}

async function addAlias() {
  const alias = $('#alias-input').value.trim();
  const canonical_name = $('#canonical-input').value.trim();
  if (!alias || !canonical_name) return toast('请填写别名和规范标签', true);
  try {
    await api('/api/aliases', { method: 'POST', body: JSON.stringify({ alias, canonical_name, kind: $('#alias-kind').value }) });
    $('#alias-input').value = ''; $('#canonical-input').value = '';
    toast('别名规则已保存，扫描任务已加入队列');
    renderAliases();
  } catch (error) { toast(error.message, true); }
}

async function restoreBackup(path) {
  try {
    const preview = await api('/api/backup/restore', { method: 'POST', body: JSON.stringify({ path }) });
    const summary = preview.preview.summary || {};
    const confirmed = await showActionDialog({ title: '确认恢复备份', message: `备份时间：${preview.preview.created_at}；内容：${summary.items || 0} 本、${summary.tags || 0} 个标签、${summary.tasks || 0} 条任务。恢复会覆盖当前 Web UI 数据。`, confirmLabel: '继续恢复' });
    if (!confirmed) return;
    await api('/api/backup/restore', { method: 'POST', body: JSON.stringify({ path, confirm: true }) });
    toast('恢复完成，正在刷新书库'); $('#backup-dialog').close(); await loadLibrary();
  } catch (error) { toast(error.message, true); }
}

async function loadScanStatus() {
  try {
    const result = await api('/api/scan/status');
    $('#scan-status').textContent = result.task ? '扫描进行中 · 可继续浏览已有内容' : result.last_scan_at ? `最近扫描：${result.last_scan_at}` : '等待首次扫描';
    if (!result.task && !state.items.length) loadLibrary();
    return state.view === 'library' ? (result.task ? 1800 : 6000) : false;
  } catch (error) { $('#scan-status').textContent = '扫描状态暂时不可用'; return state.view === 'library' ? 6000 : false; }
}

async function loadIncoming() {
  try {
    const result = await api('/api/incoming');
    $('#incoming-list').innerHTML = result.items.map((item) => `<article class="incoming-row"><div><strong>JM${esc(item.external_id || '?')}</strong><span>${esc(item.name)}</span><small>${esc(item.size_label)} · 最后修改 ${esc(item.modified_at)}</small></div><span class="status-skip">保留中 · 可重试</span></article>`).join('') || '<p class="muted">当前没有未完成下载。</p>';
  } catch (error) { toast(error.message, true); }
}

taskPoller = createExclusivePoller(async () => { await loadTasks(); await loadIncoming(); });
scanPoller = createExclusivePoller(loadScanStatus);

document.addEventListener('click', (event) => {
  const nav = event.target.closest('.nav-link');
  if (nav?.dataset.action === 'mobile-more') { $('#mobile-actions-dialog').showModal(); return; }
  if (nav?.dataset.view) showView(nav.dataset.view);
  const mobileView = event.target.closest('[data-mobile-view]');
  if (mobileView) { closeDialog('mobile-actions-dialog'); showView(mobileView.dataset.mobileView); }
});
$('#selection-mode').onclick = () => state.selectionMode ? exitSelection() : enterSelection();
$('#cancel-selection').onclick = exitSelection;
$('#export-selected').onclick = exportSelected;
$('#bulk-tag').onclick = bulkTagSelected;
$('#rescan').onclick = async () => { try { await api('/api/scan', { method: 'POST' }); toast('扫描任务已加入任务中心'); if (state.view === 'library') void scanPoller.start(); } catch (error) { toast(error.message, true); } };
$('#empty-rescan').onclick = $('#rescan').onclick;
$('#refresh-discover').onclick = loadDiscover;
$('#download-parse').onclick = parseAndDownload;
$('#download-clear').onclick = () => { $('#download-input').value = ''; state.downloadItems = []; renderDownloadList(); };
$('#open-backup').onclick = () => { $('#backup-dialog').showModal(); renderBackups(); renderAliases(); };
$('#mobile-open-backup').onclick = () => { closeDialog('mobile-actions-dialog'); $('#backup-dialog').showModal(); renderBackups(); renderAliases(); };
$('#mobile-rescan').onclick = () => { closeDialog('mobile-actions-dialog'); $('#rescan').click(); };
$('#close-mobile-actions').onclick = () => closeDialog('mobile-actions-dialog');
$('#create-backup').onclick = async () => { try { await api('/api/backup', { method: 'POST' }); toast('备份已创建'); renderBackups(); } catch (error) { toast(error.message, true); } };
$('#refresh-backups').onclick = renderBackups;
$('#add-alias').onclick = addAlias;
$('#search').oninput = (() => { let timer; return () => { clearTimeout(timer); state.libraryPage = 0; timer = setTimeout(loadLibrary, 220); }; })();
$('#rating-filter').onchange = () => { state.libraryPage = 0; loadLibrary(); };
$('#issue-filter').onchange = () => { state.libraryPage = 0; loadLibrary(); };
$('#sort').onchange = () => { state.libraryPage = 0; loadLibrary(); };
$('#library-prev').onclick = () => { if (state.libraryPage > 0) { state.libraryPage -= 1; loadLibrary(); } };
$('#library-next').onclick = () => { if (state.libraryPage < state.libraryPages - 1) { state.libraryPage += 1; loadLibrary(); } };
$('#hidden-prev').onclick = () => { if (state.hiddenPage > 0) { state.hiddenPage -= 1; loadHidden(); } };
$('#hidden-next').onclick = () => { if (state.hiddenPage < state.hiddenPages - 1) { state.hiddenPage += 1; loadHidden(); } };
$('#task-status-filter').onchange = () => void taskPoller.start();
$('#task-kind-filter').onchange = () => void taskPoller.start();
$('#clear-completed-tasks').onclick = async () => { try { const result = await api('/api/tasks/cleanup', { method: 'POST', body: JSON.stringify({ kind: $('#task-kind-filter').value }) }); toast(`已清理 ${result.removed} 条已完成任务`); void taskPoller.start(); } catch (error) { toast(error.message, true); } };
$('#export-titles').onclick = () => { window.location.href = '/api/library/titles/export'; toast('名称 Excel 已开始下载'); };
$('#title-file').onchange = () => { const file = $('#title-file').files?.[0]; $('#title-file-label').textContent = file ? file.name : '选择处理后的 .xlsx 文件'; $('#preview-title-import').disabled = !file; state.titleImportToken = null; $('#confirm-title-import').disabled = true; };
$('#preview-title-import').onclick = previewTitleImport;
$('#confirm-title-import').onclick = confirmTitleImport;
$('#tag-filter-input').addEventListener('change', (event) => selectManualTag(event.target.value));
$('#tag-filter-input').addEventListener('keydown', (event) => {
  if (event.key === 'Enter') { event.preventDefault(); selectManualTag(event.target.value); }
});
$('#tag-filter-chips').addEventListener('click', (event) => {
  const button = event.target.closest('.filter-chip-remove');
  if (!button) return;
  state.tagFilters = state.tagFilters.filter((tag) => tag !== button.dataset.tag);
  renderTagFilters();
  state.libraryPage = 0;
  loadLibrary();
});

const mobileFilterQuery = matchMedia('(max-width: 900px)');
function syncFilterPlacement() {
  const content = $('#mobile-filter-content');
  const toolbar = $('.toolbar');
  const tags = $('#tag-filter-control');
  const controls = $('.control-group');
  if (mobileFilterQuery.matches) {
    content.append(tags, controls);
  } else {
    toolbar.append(tags, controls);
    closeDialog('filter-dialog');
  }
}
mobileFilterQuery.addEventListener?.('change', syncFilterPlacement);
syncFilterPlacement();
$('#mobile-filter-toggle').onclick = () => $('#filter-dialog').showModal();
$('#close-filters').onclick = () => closeDialog('filter-dialog');
$('#apply-filters').onclick = () => { closeDialog('filter-dialog'); state.libraryPage = 0; loadLibrary(); };
$$('[data-close]').forEach((button) => button.onclick = () => closeDialog(button.dataset.close));
$$('dialog').forEach((dialog) => dialog.addEventListener('click', (event) => {
  if (event.target === dialog) {
    if (dialog.id === 'action-dialog') $('#action-cancel').click();
    else dialog.close();
  }
}));
document.addEventListener('keydown', (event) => {
  const target = event.target;
  const isEditable = target instanceof Element && target.closest('input, textarea, select, [contenteditable="true"]');
  if (isEditable) return;
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'f') { event.preventDefault(); $('#search').focus(); }
  if (event.key === '/' && document.activeElement?.tagName !== 'INPUT' && document.activeElement?.tagName !== 'TEXTAREA') { event.preventDefault(); $('#search').focus(); }
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'a' && state.selectionMode) { event.preventDefault(); (state.view === 'hidden' ? state.hiddenItems : state.items).forEach((item) => state.selected.add(item.id)); updateSelectionUI(); }
  if (event.key === 'Escape' && state.selectionMode) exitSelection();
  if (state.view !== 'library') return;
  if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
    event.preventDefault();
    const direction = event.key === 'ArrowLeft' ? -1 : 1;
    const nextPage = state.libraryPage + direction;
    if (nextPage >= 0 && nextPage < state.libraryPages) {
      state.libraryPage = nextPage;
      window.scrollTo({ top: 0, behavior: 'smooth' });
      loadLibrary();
    }
    return;
  }
  if (event.key === 'ArrowUp' || event.key === 'ArrowDown') {
    event.preventDefault();
    const distance = Math.max(240, Math.round(window.innerHeight * 0.78));
    window.scrollBy({ top: event.key === 'ArrowUp' ? -distance : distance, behavior: 'smooth' });
  }
});

renderTagFilters();
loadAuthStatus().catch(() => $('#remote-admin').classList.add('hidden'));
loadManualTags();
loadLibrary();
void scanPoller.start();

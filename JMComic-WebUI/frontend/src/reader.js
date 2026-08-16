import { VerticalRenderer } from './reader/vertical-renderer.js';

const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => [...document.querySelectorAll(selector)];
const esc = (value) => String(value ?? '').replace(/[&<>"']/g, (char) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[char]));
const params = new URLSearchParams(window.location.search);
const itemId = params.get('id');
let csrfToken = null;
const state = {
  item: null,
  pages: [],
  books: [],
  currentBookId: null,
  currentPage: 0,
  fitMode: 'size',
  spread: false,
  readingDirection: 'inherit',
  spreadCoverSingle: true,
  pointerStartX: null,
  pointerStartY: null,
  suppressStageClick: false,
  chromeTimer: null,
  noticeTimer: null,
  ratingClickTimer: null,
  readingLayout: 'paged',
  verticalRenderer: null,
  progress: null,
  progressTimer: null,
  initialProgress: null,
};

async function api(path, options = {}) {
  const method = String(options.method || 'GET').toUpperCase();
  if (!['GET', 'HEAD', 'OPTIONS'].includes(method) && !csrfToken) {
    const authResponse = await fetch('/api/auth/status', { cache: 'no-store' });
    const auth = await authResponse.json().catch(() => ({}));
    if (!auth.authenticated) {
      location.replace(`/pair.html?next=${encodeURIComponent(location.pathname + location.search)}`);
      throw new Error('设备需要重新配对');
    }
    csrfToken = auth.csrf_token;
  }
  const headers = { 'Content-Type': 'application/json', ...(options.headers || {}) };
  if (csrfToken && !['GET', 'HEAD', 'OPTIONS'].includes(method)) headers['X-CSRF-Token'] = csrfToken;
  const response = await fetch(path, { ...options, headers });
  const payload = await response.json().catch(() => ({}));
  if (response.status === 401) {
    location.replace(`/pair.html?next=${encodeURIComponent(location.pathname + location.search)}`);
    throw new Error('设备配对已失效');
  }
  if (!response.ok) throw new Error(payload.error || `请求失败（${response.status}）`);
  return payload;
}

function currentPages() {
  return state.pages.filter((page) => !state.currentBookId || page.book_id === state.currentBookId);
}

function currentBook() {
  return state.books.find((book) => book.id === state.currentBookId) || state.books[0];
}

function isVertical() { return state.readingLayout === 'vertical'; }

function updateLayoutControls() {
  document.body.classList.toggle('reader-layout-vertical', isVertical());
  $('#reader-layout').textContent = `阅读模式：${isVertical() ? '连续' : '分页'}`;
  $('#reader-help').textContent = isVertical() ? 'Space 翻一屏 · [ ] 切换章节 · Esc 返回书库' : '← → 切换页面 · Esc 返回书库';
  $('#previous-book').classList.toggle('hidden', !isVertical());
  $('#next-book').classList.toggle('hidden', !isVertical());
  $('#previous-book').disabled = !state.books.length || state.books.findIndex((book) => book.id === state.currentBookId) <= 0;
  $('#next-book').disabled = !state.books.length || state.books.findIndex((book) => book.id === state.currentBookId) >= state.books.length - 1;
}

function scheduleProgressSave(progress) {
  state.progress = progress;
  clearTimeout(state.progressTimer);
  state.progressTimer = setTimeout(() => saveProgress(), 1000);
}

async function saveProgress() {
  const progress = isVertical() ? state.verticalRenderer?.getProgress() : null;
  const value = progress || state.progress;
  if (!value || !itemId) return;
  state.progress = value;
  try {
    await api(`/api/library/${encodeURIComponent(itemId)}/progress`, { method: 'PUT', body: JSON.stringify({ layout: state.readingLayout, book_id: value.book_id || state.currentBookId || '', page_index: value.page_index, anchor_offset: value.anchor_offset || 0 }) });
  } catch (error) {
    // Progress persistence is intentionally non-blocking: a visible chapter must remain readable.
    showNotice(`阅读位置保存失败：${error.message}`, true);
  }
}

function destroyRenderer() {
  state.verticalRenderer?.destroy();
  state.verticalRenderer = null;
  clearTimeout(state.progressTimer);
}

function renderVertical(restoreProgress = null) {
  const pages = currentPages();
  destroyRenderer();
  if (!pages.length) return;
  const container = $('#reader-pages');
  container.classList.remove('hidden');
  $('#reader-loading').classList.add('hidden');
  $('#reader-error').classList.add('hidden');
  state.verticalRenderer = new VerticalRenderer({ container });
  state.verticalRenderer.mount({
    item: state.item,
    book: currentBook(),
    pages,
    initialProgress: restoreProgress,
    onProgress: (progress) => {
      $('#reader-page-count').textContent = `${currentBook()?.title || '当前话'} · ${Math.round(progress.percentage * 100)}%`;
      $('#reader-mode-status').textContent = `连续条漫 · ${currentBook()?.title || '当前话'}`;
      document.title = `${Math.round(progress.percentage * 100)}% · ${state.item.title}`;
      scheduleProgressSave(progress);
    },
    onNotice: showNotice,
    onReachEnd: () => $('#next-book').classList.toggle('hidden', state.books.findIndex((book) => book.id === state.currentBookId) >= state.books.length - 1),
  });
  updateLayoutControls();
  renderBookList();
  renderRating();
}

function effectiveReadingDirection() {
  return state.readingDirection === 'rtl' || (state.readingDirection === 'inherit' && state.item?.default_reading_direction === 'rtl') ? 'rtl' : 'ltr';
}

function directionLabel() {
  return effectiveReadingDirection() === 'rtl' ? '右 ← 左' : '左 → 右';
}

function ratingLabel(rating) {
  if (rating === 6) return '评分：5 星+';
  return rating ? `评分：${rating} 星` : '评分：未评分';
}

function ratingText(rating) {
  if (rating === 6) return '评分：5 星';
  return rating ? `评分：${rating} 星` : '评分：未评分';
}

function renderRating() {
  const rating = Math.max(0, Number(state.item?.rating) || 0);
  const visibleRating = Math.min(rating, 5);
  const isSpecialRating = rating === 6;
  $('#reader-rating-label-text').textContent = ratingText(rating);
  $('#reader-rating-label').setAttribute('aria-label', ratingLabel(rating));
  $('#reader-rating-plus-slot').classList.toggle('visible', isSpecialRating);
  $$('.reader-rating-button').forEach((button) => {
    const value = Number(button.dataset.rating);
    button.classList.toggle('active', value <= visibleRating);
    button.classList.toggle('special', isSpecialRating);
    button.querySelector('.reader-rating-glyph').textContent = isSpecialRating ? '♥' : '★';
    button.setAttribute('aria-checked', String(value === visibleRating && visibleRating > 0));
    button.title = value === 5 ? '单击 5 星，双击 5 星+' : `${value} 星`;
    button.setAttribute('aria-label', value === 5 ? '5 星；双击设置 5 星+' : `${value} 星`);
  });
  $('#reader-rating-clear').classList.toggle('active', rating === 0);
}

function clearRatingClickTimer() {
  clearTimeout(state.ratingClickTimer);
  state.ratingClickTimer = null;
}

function handleRatingClick(button) {
  const value = Number(button.dataset.rating);
  clearRatingClickTimer();
  if (value !== 5) {
    setRating(value);
    return;
  }
  state.ratingClickTimer = setTimeout(() => {
    state.ratingClickTimer = null;
    setRating(5);
  }, 280);
}

function handleRatingDoubleClick(button) {
  if (Number(button.dataset.rating) !== 5) return;
  clearRatingClickTimer();
  setRating(6);
}

function notifyRatingUpdated(rating) {
  if (window.opener && !window.opener.closed) {
    window.opener.postMessage({ type: 'jm-rating-updated', itemId, rating }, window.location.origin);
  }
}

async function setRating(rating) {
  clearRatingClickTimer();
  const buttons = [...$$('.reader-rating-button'), $('#reader-rating-clear')];
  buttons.forEach((button) => { button.disabled = true; });
  try {
    const saved = await api(`/api/library/${encodeURIComponent(itemId)}`, { method: 'PATCH', body: JSON.stringify({ rating }) });
    state.item = { ...state.item, ...saved };
    renderRating();
    notifyRatingUpdated(saved.rating);
    showNotice(saved.rating ? `已评分 ${ratingLabel(saved.rating).replace('评分：', '')}` : '已清除评分');
  } catch (error) {
    showNotice(`评分保存失败：${error.message}`, true);
  } finally {
    buttons.forEach((button) => { button.disabled = false; });
  }
}

function canShowSpread() {
  const pages = currentPages();
  const stage = $('#reader-stage');
  if (pages.length < 2 || !stage) return false;
  if (state.fitMode === 'width') return stage.clientWidth >= 700 && window.innerWidth >= 960;
  return stage.clientWidth >= 760 && window.innerWidth >= 1000;
}

function normalizePageIndex() {
  const pages = currentPages();
  if (!pages.length) { state.currentPage = 0; return; }
  state.currentPage = Math.max(0, Math.min(state.currentPage, pages.length - 1));
  if (state.spread && state.spreadCoverSingle && state.currentPage > 0) {
    state.currentPage = 1 + Math.floor((state.currentPage - 1) / 2) * 2;
  } else if (state.spread && !state.spreadCoverSingle && state.currentPage % 2 === 1) {
    state.currentPage -= 1;
  }
}

function pageLabel() {
  const pages = currentPages();
  if (!pages.length) return '0 / 0';
  const first = state.currentPage + 1;
  const shownCount = state.spread && !(state.spreadCoverSingle && state.currentPage === 0) ? 2 : 1;
  const last = Math.min(pages.length, state.currentPage + shownCount);
  return first === last ? `${first} / ${pages.length}` : `${first}–${last} / ${pages.length}`;
}

function renderBookList() {
  const wrap = $('#book-picker-wrap');
  const list = $('#book-list');
  if (!state.books.length || state.books.length <= 1) {
    wrap.classList.add('hidden');
    return;
  }
  wrap.classList.remove('hidden');
  list.innerHTML = state.books.map((book) => `<button class="book-option${book.id === state.currentBookId ? ' active' : ''}" type="button" role="menuitem" data-book-id="${esc(book.id)}"><span class="book-option-title" title="${esc(book.title)}">${esc(book.title)}</span><span class="book-option-count">${book.page_count}P</span></button>`).join('');
}

function renderThumbnails() {
  const pages = currentPages();
  const pageInput = $('#thumbnail-page-input');
  const pageRange = $('#thumbnail-page-range');
  const rangeLabel = pages.length ? `1–${pages.length}` : '无页面';
  pageInput.max = String(pages.length || 1);
  pageInput.placeholder = rangeLabel;
  pageInput.setAttribute('aria-label', pages.length ? `输入页码，范围 ${rangeLabel}` : '没有可跳转的页面');
  pageRange.textContent = pages.length ? `范围 ${rangeLabel}` : '没有可跳转页面';
  $('#thumbnail-grid').innerHTML = pages.map((page, index) => `<button class="thumbnail-button${index === state.currentPage ? ' active' : ''}" type="button" data-page-position="${index}" aria-label="第 ${index + 1} 页"><img src="${page.thumbnail_url || page.url}" alt="第 ${index + 1} 页" loading="lazy"><span>${index + 1}</span></button>`).join('');
}

function jumpToPage() {
  const pages = currentPages();
  const input = $('#thumbnail-page-input');
  const pageNumber = Number.parseInt(input.value, 10);
  if (!pages.length || !Number.isInteger(pageNumber) || pageNumber < 1 || pageNumber > pages.length) {
    showNotice(pages.length ? `请输入 1–${pages.length} 范围内的页码` : '当前没有可跳转的页面', true);
    input.focus();
    return;
  }
  state.currentPage = pageNumber - 1;
  scheduleProgressSave({ book_id: state.currentBookId || '', page_index: state.currentPage, anchor_offset: 0 });
  input.value = '';
  renderPage();
  keepChromeVisible();
}

function renderPage() {
  updateLayoutControls();
  if (isVertical()) { renderVertical(state.initialProgress); state.initialProgress = null; return; }
  destroyRenderer();
  const pages = currentPages();
  if (!pages.length) return;
  state.spread = canShowSpread();
  normalizePageIndex();
  const shownCount = state.spread && !(state.spreadCoverSingle && state.currentPage === 0) ? 2 : 1;
  const shownPages = pages.slice(state.currentPage, state.currentPage + shownCount);
  const visualPages = effectiveReadingDirection() === 'rtl' && shownPages.length === 2 ? [...shownPages].reverse() : shownPages;
  const pageContainer = $('#reader-pages');
  pageContainer.className = `reader-pages ${state.spread ? 'spread' : ''} fit-${state.fitMode}`;
  pageContainer.innerHTML = visualPages.map((page, index) => { const pageNumber = pages.indexOf(page) + 1; return `<img class="reader-image" src="${page.url}" alt="${esc(state.item.title)} · 第 ${pageNumber} 页" ${index ? 'loading="lazy"' : ''}>`; }).join('');
  pageContainer.classList.remove('hidden');
  $('#reader-loading').classList.add('hidden');
  $('#reader-error').classList.add('hidden');
  $('#reader-page-count').textContent = pageLabel();
  updateNavigation();
  $('#reading-direction').textContent = `阅读方向：${directionLabel()}`;
  renderRating();
  $('#reader-mode-status').textContent = state.fitMode === 'width' ? '适合界面宽度' : (state.spread ? '适合界面大小 · 双页' : '适合界面大小 · 单页');
  $('#fit-mode').title = state.fitMode === 'width' ? '当前：适合界面宽度，点击切换为适合界面大小' : '当前：适合界面大小，点击切换为适合界面宽度';
  document.title = `${pageLabel()} · ${state.item.title}`;
  if (!$('#thumbnail-panel').classList.contains('hidden')) renderThumbnails();
}

function movePage(direction) {
  const pages = currentPages();
  if (!pages.length || !canMovePage(direction)) return;
  const step = state.spread && !(state.spreadCoverSingle && state.currentPage === 0) ? 2 : 1;
  const nextPage = state.currentPage + direction * step;
  state.currentPage = Math.max(0, Math.min(pages.length - 1, nextPage));
  scheduleProgressSave({ book_id: state.currentBookId || '', page_index: state.currentPage, anchor_offset: 0 });
  renderPage();
}

function canMovePage(direction) {
  const pages = currentPages();
  if (!pages.length) return false;
  if (direction < 0) return state.currentPage > 0;
  const shownCount = state.spread && !(state.spreadCoverSingle && state.currentPage === 0) ? 2 : 1;
  return state.currentPage + shownCount < pages.length;
}

function updateNavigation() {
  const rtl = effectiveReadingDirection() === 'rtl';
  const leftAction = rtl ? '下一页' : '上一页';
  const rightAction = rtl ? '上一页' : '下一页';
  const leftDirection = rtl ? 1 : -1;
  const rightDirection = rtl ? -1 : 1;
  $('#previous-page').textContent = '<';
  $('#previous-page').setAttribute('aria-label', `左侧按钮：${leftAction}`);
  $('#previous-page').title = leftAction;
  $('#previous-page').disabled = !canMovePage(leftDirection);
  $('#next-page').textContent = '>';
  $('#next-page').setAttribute('aria-label', `右侧按钮：${rightAction}`);
  $('#next-page').title = rightAction;
  $('#next-page').disabled = !canMovePage(rightDirection);
}

function movePhysical(side) {
  const rtl = effectiveReadingDirection() === 'rtl';
  const isLeft = side === 'left';
  const logicalDirection = rtl ? (isLeft ? 1 : -1) : (isLeft ? -1 : 1);
  movePage(logicalDirection);
}

async function toggleReadingDirection() {
  const next = effectiveReadingDirection() === 'rtl' ? 'ltr' : 'rtl';
  try {
    const saved = await api(`/api/library/${encodeURIComponent(itemId)}`, { method: 'PATCH', body: JSON.stringify({ reading_direction: next }) });
    state.item = { ...state.item, ...saved };
    state.readingDirection = saved.reading_direction || next;
    renderPage();
    showNotice(`已设为${directionLabel()}`);
    keepChromeVisible();
  } catch (error) {
    // A settings-save failure must not discard pages that were loaded successfully.
    showNotice(`阅读方向保存失败：${error.message}`, true);
  }
}

function selectBook(bookId, { restoreProgress = false } = {}) {
  if (!state.books.some((book) => book.id === bookId)) return;
  if (isVertical()) saveProgress();
  else if (state.progress) saveProgress();
  state.currentBookId = bookId;
  state.currentPage = 0;
  state.initialProgress = restoreProgress ? state.initialProgress : null;
  $('#book-picker-wrap').classList.remove('open');
  $('#book-picker-button').setAttribute('aria-expanded', 'false');
  renderBookList();
  renderPage();
  keepChromeVisible();
}

function moveBook(delta) {
  const index = state.books.findIndex((book) => book.id === state.currentBookId);
  const next = state.books[index + delta];
  if (next) selectBook(next.id);
}

async function toggleReadingLayout() {
  const next = isVertical() ? 'paged' : 'vertical';
  if (isVertical()) await saveProgress();
  try {
    const saved = await api(`/api/library/${encodeURIComponent(itemId)}`, { method: 'PATCH', body: JSON.stringify({ reading_layout: next }) });
    state.item = { ...state.item, ...saved };
    state.readingLayout = saved.reading_layout || next;
    state.initialProgress = state.readingLayout === 'vertical' ? state.progress : null;
    renderPage();
    showNotice(`已切换为${isVertical() ? '连续条漫' : '传统分页'}`);
    keepChromeVisible();
  } catch (error) {
    showNotice(`阅读模式保存失败：${error.message}`, true);
  }
}

function toggleBookMenu() {
  const wrap = $('#book-picker-wrap');
  const open = !wrap.classList.contains('open');
  if (open) closePreview();
  wrap.classList.toggle('open', open);
  $('#book-picker-button').setAttribute('aria-expanded', String(open));
  keepChromeVisible();
}

function togglePreview() {
  const panel = $('#thumbnail-panel');
  const open = panel.classList.contains('hidden');
  if (open) {
    $('#book-picker-wrap').classList.remove('open');
    $('#book-picker-button').setAttribute('aria-expanded', 'false');
  }
  panel.classList.toggle('hidden', !open);
  $('#preview-button').setAttribute('aria-expanded', String(open));
  if (open) renderThumbnails();
  keepChromeVisible();
}

function closePreview() {
  $('#thumbnail-panel').classList.add('hidden');
  $('#preview-button').setAttribute('aria-expanded', 'false');
}

function scheduleChromeHide() {
  clearTimeout(state.chromeTimer);
  state.chromeTimer = setTimeout(() => {
    if ($('#reader-toolbar').matches(':hover') || $('.reader-topbar')?.matches(':hover') || !$('#thumbnail-panel').classList.contains('hidden')) {
      scheduleChromeHide();
      return;
    }
    document.body.classList.add('reader-chrome-hidden');
    setChromeInteractivity(true);
  }, 2800);
}

function showChrome() {
  document.body.classList.remove('reader-chrome-hidden');
  setChromeInteractivity(false);
  scheduleChromeHide();
}

function setChromeInteractivity(hidden) {
  ['.reader-topbar', '.reader-toolbar'].forEach((selector) => {
    const node = $(selector);
    if (!node) return;
    node.setAttribute('aria-hidden', String(hidden));
    if (hidden) {
      node.setAttribute('inert', '');
      node.querySelectorAll('a, button, input, select, textarea, [tabindex]').forEach((child) => {
        if (!child.dataset.readerTabindex) child.dataset.readerTabindex = child.hasAttribute('tabindex') ? child.getAttribute('tabindex') : 'auto';
        child.setAttribute('tabindex', '-1');
      });
    } else {
      node.removeAttribute('inert');
      node.querySelectorAll('[data-reader-tabindex]').forEach((child) => {
        const previous = child.dataset.readerTabindex;
        if (previous === 'auto') child.removeAttribute('tabindex');
        else child.setAttribute('tabindex', previous);
        delete child.dataset.readerTabindex;
      });
    }
    if ('inert' in node) node.inert = hidden;
  });
}

function keepChromeVisible() {
  // Controls may extend an already visible toolbar, but must never reveal it.
  if (!document.body.classList.contains('reader-chrome-hidden')) scheduleChromeHide();
}

function toggleChrome() {
  if (document.body.classList.contains('reader-chrome-hidden')) showChrome();
  else {
    clearTimeout(state.chromeTimer);
    document.body.classList.add('reader-chrome-hidden');
    setChromeInteractivity(true);
  }
}

function showError(message) {
  $('#reader-notice').classList.add('hidden');
  $('#reader-loading').classList.add('hidden');
  $('#reader-pages').classList.add('hidden');
  $('#reader-error').textContent = message;
  $('#reader-error').classList.remove('hidden');
}

function showNotice(message, isError = false) {
  const notice = $('#reader-notice');
  clearTimeout(state.noticeTimer);
  notice.textContent = message;
  notice.classList.toggle('error', isError);
  notice.classList.remove('hidden');
  state.noticeTimer = setTimeout(() => notice.classList.add('hidden'), 3200);
}

async function init() {
  if (!itemId) throw new Error('缺少漫画编号');
  state.item = await api(`/api/library/${encodeURIComponent(itemId)}`);
  state.pages = state.item.pages || [];
  state.readingDirection = state.item.reading_direction || 'inherit';
  state.spreadCoverSingle = state.item.spread_cover_single !== false;
  state.readingLayout = state.item.reading_layout === 'vertical' ? 'vertical' : 'paged';
  state.books = state.item.books?.length ? state.item.books : [{ id: '__all__', title: '全部页面', page_count: state.pages.length }];
  state.currentBookId = state.books[0].id;
  if (!state.pages.length) throw new Error('这本漫画没有可阅读的页面');
  $('#reader-title').textContent = state.item.title;
  const externalId = String(state.item.external_id || '').trim();
  const itemCode = externalId ? (externalId.startsWith('JM') ? externalId : `JM${externalId}`) : state.item.id;
  $('#reader-item-id').textContent = itemCode;
  $('#reader-item-id').setAttribute('aria-label', `作品编号 ${itemCode}`);
  $('#reader-item-id').title = `作品编号：${itemCode}`;
  try {
    const progress = await api(`/api/library/${encodeURIComponent(itemId)}/progress`);
    if (progress.book_id && state.books.some((book) => book.id === progress.book_id)) {
      state.currentBookId = progress.book_id;
      state.progress = progress;
      if (progress.layout === 'vertical') state.initialProgress = progress;
      else state.currentPage = Number(progress.page_index) || 0;
    }
  } catch (_) { /* A missing/old progress record is equivalent to a new reader. */ }
  renderBookList();
  renderPage();
  document.body.classList.add('reader-chrome-hidden');
  setChromeInteractivity(true);
}

$('#previous-page').onclick = () => { movePhysical('left'); keepChromeVisible(); };
$('#next-page').onclick = () => { movePhysical('right'); keepChromeVisible(); };
$('#fit-mode').onclick = () => { state.fitMode = state.fitMode === 'size' ? 'width' : 'size'; renderPage(); keepChromeVisible(); };
$('#reader-layout').onclick = toggleReadingLayout;
$('#reading-direction').onclick = toggleReadingDirection;
$$('.reader-rating-button').forEach((button) => {
  button.onclick = () => handleRatingClick(button);
  button.ondblclick = () => handleRatingDoubleClick(button);
});
$('#reader-rating-clear').onclick = () => { clearRatingClickTimer(); setRating(0); };
$('#book-picker-button').onclick = toggleBookMenu;
$('#preview-button').onclick = togglePreview;
$('#previous-book').onclick = () => moveBook(-1);
$('#next-book').onclick = () => moveBook(1);
$('#close-preview').onclick = closePreview;
$('#thumbnail-page-jump').onclick = jumpToPage;
$('#thumbnail-page-input').addEventListener('keydown', (event) => {
  event.stopPropagation();
  if (event.key === 'Enter') { event.preventDefault(); jumpToPage(); }
});
$('#book-list').onclick = (event) => {
  const option = event.target.closest('.book-option');
  if (option) selectBook(option.dataset.bookId);
};
$('#thumbnail-grid').onclick = (event) => {
  const thumbnail = event.target.closest('.thumbnail-button');
  if (!thumbnail) return;
  state.currentPage = Number(thumbnail.dataset.pagePosition);
  renderPage();
  keepChromeVisible();
};
$('#reader-chrome-reveal').addEventListener('pointerenter', showChrome);
$('#reader-stage').addEventListener('pointerdown', (event) => {
  state.pointerStartX = event.clientX;
  state.pointerStartY = event.clientY;
});
$('#reader-stage').addEventListener('pointerup', (event) => {
  if (state.pointerStartX === null) return;
  const deltaX = event.clientX - state.pointerStartX;
  const deltaY = event.clientY - state.pointerStartY;
  state.pointerStartX = null;
  state.pointerStartY = null;
  if (matchMedia('(pointer: coarse)').matches || Math.abs(deltaX) < 45 || Math.abs(deltaX) <= Math.abs(deltaY)) return;
  state.suppressStageClick = true;
  movePhysical(deltaX < 0 ? 'left' : 'right');
  keepChromeVisible();
});
$('#reader-stage').addEventListener('click', (event) => {
  if (state.suppressStageClick) {
    state.suppressStageClick = false;
    return;
  }
  if (event.target.closest('button, a, input, select, textarea')) return;
  if (isVertical()) {
    toggleChrome();
    return;
  }
  const bounds = $('#reader-stage').getBoundingClientRect();
  const position = (event.clientX - bounds.left) / Math.max(1, bounds.width);
  if (position < .32) movePhysical('left');
  else if (position > .68) movePhysical('right');
  else toggleChrome();
});
document.addEventListener('click', (event) => {
  if (!event.target.closest('#book-picker-wrap')) {
    $('#book-picker-wrap').classList.remove('open');
    $('#book-picker-button').setAttribute('aria-expanded', 'false');
  }
  if (!event.target.closest('#thumbnail-panel, #preview-button') && !$('#thumbnail-panel').classList.contains('hidden')) closePreview();
  if (!event.target.closest('#reader-stage')) keepChromeVisible();
});
document.addEventListener('keydown', (event) => {
  const target = event.target;
  if (target instanceof Element && target.closest('input, textarea, select, [contenteditable="true"]')) return;
  if (isVertical()) {
    const step = Math.max(320, window.innerHeight * .85);
    if (event.key === ' ' || event.key === 'PageDown') { event.preventDefault(); window.scrollBy({ top: event.shiftKey ? -step : step, behavior: 'smooth' }); return; }
    if (event.key === 'PageUp') { event.preventDefault(); window.scrollBy({ top: -step, behavior: 'smooth' }); return; }
    if (event.key === 'Home') { event.preventDefault(); window.scrollTo({ top: 0, behavior: 'smooth' }); return; }
    if (event.key === 'End') { event.preventDefault(); window.scrollTo({ top: document.documentElement.scrollHeight, behavior: 'smooth' }); return; }
    if (event.key === '[') { event.preventDefault(); moveBook(-1); return; }
    if (event.key === ']') { event.preventDefault(); moveBook(1); return; }
  } else {
    if (event.key === 'ArrowLeft') { event.preventDefault(); movePhysical('left'); return; }
    if (event.key === 'ArrowRight') { event.preventDefault(); movePhysical('right'); return; }
  }
  keepChromeVisible();
  if (event.key === 'Escape') {
    if (!$('#thumbnail-panel').classList.contains('hidden')) { closePreview(); return; }
    if ($('#book-picker-wrap').classList.contains('open')) { $('#book-picker-wrap').classList.remove('open'); return; }
    returnToLibrary();
  }
});

function returnToLibrary() {
  if (history.length > 1) history.back();
  else location.href = '/';
}
window.addEventListener('resize', () => { if (!isVertical()) renderPage(); });
window.addEventListener('pagehide', () => { saveProgress(); destroyRenderer(); });

init().catch((error) => showError(error.message));

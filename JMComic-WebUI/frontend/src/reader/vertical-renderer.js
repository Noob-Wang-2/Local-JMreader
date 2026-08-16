// Continuous-webtoon renderer.  It owns only the current chapter's nodes and
// listeners so reader.js can safely replace it during layout/chapter changes.
export class VerticalRenderer {
  constructor({ container, getViewportReferenceY = () => window.innerHeight * 0.2 }) {
    this.container = container;
    this.getViewportReferenceY = getViewportReferenceY;
    this.entries = [];
    this.observer = null;
    this.scrollHandler = null;
    this.resizeHandler = null;
    this.onProgress = null;
    this.onReachEnd = null;
    this.lastProgress = null;
  }

  mount({ item, book, pages, initialProgress, onProgress, onNotice, onReachEnd }) {
    this.destroy();
    this.onProgress = onProgress;
    this.onReachEnd = onReachEnd;
    this.container.className = 'reader-pages reader-pages-vertical';
    this.container.replaceChildren();
    const fragment = document.createDocumentFragment();
    this.entries = pages.map((page, index) => {
      const holder = document.createElement('article');
      holder.className = 'vertical-page';
      holder.dataset.pageIndex = String(page.page_index);
      holder.style.aspectRatio = '720 / 700';
      const image = document.createElement('img');
      image.className = 'reader-image';
      image.alt = `${item.title} · 第 ${index + 1} 页`;
      image.decoding = 'async';
      image.addEventListener('load', () => {
        if (image.naturalWidth && image.naturalHeight) holder.style.aspectRatio = `${image.naturalWidth} / ${image.naturalHeight}`;
        holder.classList.remove('vertical-page-error');
        this.reportProgress();
      });
      image.addEventListener('error', () => this.showError(holder, image, page, onNotice));
      holder.append(image);
      fragment.append(holder);
      return { page, holder, image, loaded: false };
    });
    this.container.append(fragment);
    this.observer = new IntersectionObserver((entries) => {
      for (const entry of entries) if (entry.isIntersecting) this.load(entry.target.dataset.pageIndex);
    }, { rootMargin: '250% 0px' });
    this.entries.forEach((entry) => this.observer.observe(entry.holder));
    this.entries.slice(0, 5).forEach((entry) => this.load(String(entry.page.page_index)));
    this.scrollHandler = () => this.reportProgress();
    this.resizeHandler = () => this.reportProgress();
    window.addEventListener('scroll', this.scrollHandler, { passive: true });
    window.addEventListener('resize', this.resizeHandler);
    if (initialProgress?.page_index !== undefined) {
      requestAnimationFrame(() => this.scrollToProgress(initialProgress));
    } else {
      window.scrollTo({ top: 0 });
    }
    this.reportProgress();
  }

  load(pageIndex, bustCache = false) {
    const entry = this.entries.find((candidate) => String(candidate.page.page_index) === String(pageIndex));
    if (!entry || (entry.loaded && !bustCache)) return;
    entry.loaded = true;
    entry.image.src = bustCache ? `${entry.page.url}${entry.page.url.includes('?') ? '&' : '?'}retry=${Date.now()}` : entry.page.url;
  }

  showError(holder, image, page, onNotice) {
    holder.classList.add('vertical-page-error');
    image.removeAttribute('src');
    const retry = document.createElement('button');
    retry.type = 'button';
    retry.className = 'vertical-retry';
    retry.textContent = `第 ${page.page_index + 1} 张加载失败 · 重试`;
    retry.onclick = () => {
      retry.remove();
      holder.replaceChildren(image);
      holder.classList.remove('vertical-page-error');
      const entry = this.entries.find((candidate) => candidate.page.page_index === page.page_index);
      if (entry) entry.loaded = false;
      this.load(page.page_index, true);
    };
    holder.replaceChildren(retry);
    onNotice?.(`第 ${page.page_index + 1} 张图片加载失败，可重试`, true);
  }

  getProgress() {
    if (!this.entries.length) return null;
    const referenceY = this.getViewportReferenceY();
    let closest = this.entries[0];
    let distance = Infinity;
    for (const entry of this.entries) {
      const rect = entry.holder.getBoundingClientRect();
      const nextDistance = Math.abs(rect.top - referenceY);
      if (nextDistance < distance) { closest = entry; distance = nextDistance; }
    }
    const rect = closest.holder.getBoundingClientRect();
    const anchorOffset = Math.max(-1, Math.min(1, (referenceY - rect.top) / Math.max(1, rect.height)));
    const contentRect = this.container.getBoundingClientRect();
    const denominator = Math.max(1, contentRect.height - window.innerHeight);
    const percentage = Math.max(0, Math.min(1, (referenceY - contentRect.top) / denominator));
    return { book_id: closest.page.book_id, page_index: closest.page.page_index, anchor_offset: anchorOffset, percentage };
  }

  reportProgress() {
    const progress = this.getProgress();
    if (!progress) return;
    this.lastProgress = progress;
    this.onProgress?.(progress);
    const bottom = this.container.getBoundingClientRect().bottom;
    if (bottom <= window.innerHeight * 1.3) this.onReachEnd?.();
  }

  scrollToProgress(progress) {
    const entry = this.entries.find((candidate) => candidate.page.page_index === progress.page_index) || this.entries[0];
    if (!entry) return;
    this.load(entry.page.page_index);
    const index = this.entries.indexOf(entry);
    this.entries.slice(Math.max(0, index - 3), index + 4).forEach((candidate) => this.load(candidate.page.page_index));
    const top = window.scrollY + entry.holder.getBoundingClientRect().top - this.getViewportReferenceY() + (Number(progress.anchor_offset) || 0) * entry.holder.offsetHeight;
    window.scrollTo({ top: Math.max(0, top) });
    requestAnimationFrame(() => this.reportProgress());
  }

  destroy() {
    this.observer?.disconnect();
    this.observer = null;
    if (this.scrollHandler) window.removeEventListener('scroll', this.scrollHandler);
    if (this.resizeHandler) window.removeEventListener('resize', this.resizeHandler);
    this.scrollHandler = null;
    this.resizeHandler = null;
    this.entries = [];
    this.container.replaceChildren();
  }
}

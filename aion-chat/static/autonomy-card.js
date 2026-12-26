(() => {
  const CARD_TYPE = 'autonomy_activity_card';
  const cardRegistry = new Map();
  let seq = 0;
  let bound = false;

  const esc = (s) =>
    String(s ?? '').replace(/[&<>"']/g, (c) => ({
      '&': '&amp;',
      '<': '&lt;',
      '>': '&gt;',
      '"': '&quot;',
      "'": '&#39;',
    }[c]));

  function safeLocalImage(value) {
    const raw = String(value || '').trim();
    if (!raw || raw.includes('..') || raw.includes('//')) return '';
    if (raw.startsWith('/uploads/') || raw.startsWith('/api/doodle-board/snapshots/')) {
      return raw;
    }
    return '';
  }

  function safeExternalUrl(value) {
    const raw = String(value || '').trim();
    if (!raw) return '';
    try {
      const u = new URL(raw);
      if ((u.protocol === 'http:' || u.protocol === 'https:') && !u.username) return u.href;
    } catch {}
    return '';
  }

  function safeLocalPage(value) {
    const raw = String(value || '').trim();
    if (!raw.startsWith('/') || raw.startsWith('//')) return '';
    return raw;
  }

  function getExternalBridge() {
    if (typeof window === 'undefined') return null;
    try { if (window.AionExternal) return window.AionExternal; } catch {}
    try { if (window.parent && window.parent.AionExternal) return window.parent.AionExternal; } catch {}
    try { if (window.top && window.top.AionExternal) return window.top.AionExternal; } catch {}
    return null;
  }

  function openExternal(rawUrl) {
    const href = safeExternalUrl(rawUrl);
    if (!href) return false;
    const bridge = getExternalBridge();
    if (bridge && typeof bridge.open === 'function') {
      bridge.open(href);
      return false;
    }
    if (typeof window !== 'undefined' && typeof window.open === 'function') {
      window.open(href, '_blank', 'noopener,noreferrer');
    }
    return false;
  }

  function openSubPage(rawPath) {
    const path = safeLocalPage(rawPath);
    if (!path || typeof window === 'undefined') return;
    const host = window.parent && window.parent !== window ? window.parent : window;
    if (typeof host.openSubPage === 'function') host.openSubPage(path);
    else window.location.href = path;
  }

  function registerCard(item) {
    const rawId = String(item.card_id || '').replace(/[^A-Za-z0-9_-]/g, '');
    const key = rawId ? `ac_${rawId}` : `ac_${++seq}`;
    cardRegistry.set(key, item);
    return key;
  }

  function actionIcon(action) {
    if (action === 'web_roam') return '🌐';
    if (action === 'book_read') return '📖';
    if (action === 'album_browse') return '🖼️';
    if (action === 'doodle_board') return '🎨';
    return '✦';
  }

  function renderOne(item) {
    if (!item || typeof item !== 'object' || item.type !== CARD_TYPE) return '';
    const key = registerCard(item);
    const action = esc(item.action || 'web_roam');
    const badge = esc(item.badge || '小记');
    const actorName = esc(item.actor_name || '');
    const title = esc(item.title || badge);
    const subtitle = esc(item.subtitle || '');
    const excerpt = esc(item.excerpt || '');
    const imgs = (Array.isArray(item.images) ? item.images : []).map(safeLocalImage).filter(Boolean);
    const thumbHtml = imgs.length
      ? `<span class="autonomy-card-thumb"><img src="${esc(imgs[0])}" alt="${title}" loading="lazy"></span>`
      : '';
    const tags = Array.isArray(item.tags) ? item.tags.slice(0, 3).map((t) => `#${esc(t)}`).join(' ') : '';
    const footLeft = tags || (Array.isArray(item.sources) && item.sources.length ? `${item.sources.length} 个来源` : (item.page_label ? esc(item.page_label) : '点开查看全文'));

    return `<button type="button" class="autonomy-card" data-autonomy-card-id="${esc(key)}" data-action="${action}">
      <span class="autonomy-card-top">
        <span class="autonomy-card-badge">${actionIcon(item.action)} ${badge}</span>
        ${actorName ? `<span class="autonomy-card-actor">${actorName}</span>` : ''}
      </span>
      <span class="autonomy-card-main">
        ${thumbHtml}
        <span class="autonomy-card-copy">
          <span class="autonomy-card-title">${title}</span>
          ${subtitle ? `<span class="autonomy-card-subtitle">${subtitle}</span>` : ''}
          ${excerpt ? `<span class="autonomy-card-excerpt">${excerpt}</span>` : ''}
        </span>
      </span>
      <span class="autonomy-card-foot">
        <span class="autonomy-card-tags">${footLeft}</span>
        <span class="autonomy-card-open">详情 ›</span>
      </span>
    </button>`;
  }

  function render(itemOrList) {
    if (Array.isArray(itemOrList)) {
      return itemOrList.filter((a) => a && a.type === CARD_TYPE).map(renderOne).join('');
    }
    return renderOne(itemOrList);
  }

  function ensureModal() {
    if (typeof document === 'undefined') return null;
    let overlay = document.getElementById('autonomyCardModalOverlay');
    if (overlay) return overlay;
    overlay = document.createElement('div');
    overlay.id = 'autonomyCardModalOverlay';
    overlay.className = 'autonomy-modal-overlay';
    overlay.innerHTML = `<div class="autonomy-modal" role="dialog" aria-modal="true" aria-label="小记详情">
      <div class="autonomy-modal-header">
        <div class="autonomy-modal-head-left">
          <span class="autonomy-card-badge" id="autonomyModalBadge"></span>
          <span class="autonomy-card-actor" id="autonomyModalActor"></span>
        </div>
        <button type="button" class="autonomy-modal-close" aria-label="关闭">✕</button>
      </div>
      <div class="autonomy-modal-body" id="autonomyModalBody"></div>
      <div class="autonomy-modal-footer" id="autonomyModalFooter">
        <button type="button" class="autonomy-modal-jump-btn" id="autonomyModalJumpBtn"></button>
      </div>
    </div>`;
    overlay.addEventListener('click', (e) => {
      if (e.target === overlay || e.target.closest('.autonomy-modal-close')) {
        overlay.classList.remove('show');
      }
    });
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') overlay.classList.remove('show');
    });
    document.body.appendChild(overlay);
    return overlay;
  }

  function openModal(cardId) {
    const item = cardRegistry.get(cardId);
    if (!item) return;
    const overlay = ensureModal();
    if (!overlay) return;

    const badgeEl = overlay.querySelector('#autonomyModalBadge');
    const actorEl = overlay.querySelector('#autonomyModalActor');
    const bodyEl = overlay.querySelector('#autonomyModalBody');
    const footerEl = overlay.querySelector('#autonomyModalFooter');
    const jumpBtn = overlay.querySelector('#autonomyModalJumpBtn');

    badgeEl.textContent = `${actionIcon(item.action)} ${item.badge || '小记'}`;
    actorEl.textContent = item.actor_name || '';

    const tags = Array.isArray(item.tags) ? item.tags.filter(Boolean) : [];
    const tagsHtml = tags.length
      ? `<div class="autonomy-modal-tags">${tags.map((t) => `<span class="autonomy-modal-tag">#${esc(t)}</span>`).join('')}</div>`
      : '';

    const safeImgs = (Array.isArray(item.images) ? item.images : []).map(safeLocalImage).filter(Boolean);
    const galleryHtml = safeImgs.length
      ? `<div class="autonomy-modal-gallery">${safeImgs
          .map((src, idx) => `<img src="${esc(src)}" alt="" data-ac-img-idx="${idx}">`)
          .join('')}</div>`
      : '';

    const bodyText = String(item.body || item.excerpt || '').trim();
    const trace = Array.isArray(item.trace) ? item.trace.filter(Boolean) : [];
    const traceHtml = trace.length
      ? `<div class="autonomy-modal-section">
          <div class="autonomy-modal-section-title">探索轨迹</div>
          ${trace.map((step) => `<div class="autonomy-modal-trace">${esc(step)}</div>`).join('')}
        </div>`
      : '';

    const sources = Array.isArray(item.sources)
      ? item.sources
          .map((s) => ({ title: s?.title || '相关链接', url: safeExternalUrl(s?.url || '') }))
          .filter((s) => s.url)
      : [];
    const sourcesHtml = sources.length
      ? `<div class="autonomy-modal-section">
          <div class="autonomy-modal-section-title">参考来源</div>
          ${sources
            .map(
              (s) =>
                `<a class="autonomy-modal-source" href="${esc(s.url)}" data-ac-ext-url="${esc(s.url)}" target="_blank" rel="noopener noreferrer">${esc(s.title)}</a>`
            )
            .join('')}
        </div>`
      : '';

    bodyEl.innerHTML = `<h3 class="autonomy-modal-title">${esc(item.title || item.badge || '小记')}</h3>
      ${item.subtitle ? `<div class="autonomy-modal-meta">${esc(item.subtitle)}</div>` : ''}
      ${tagsHtml}
      ${galleryHtml}
      ${bodyText ? `<div class="autonomy-modal-text">${esc(bodyText)}</div>` : ''}
      ${traceHtml}
      ${sourcesHtml}`;

    bodyEl.querySelectorAll('.autonomy-modal-gallery img').forEach((imgEl) => {
      imgEl.addEventListener('click', () => {
        const idx = Number(imgEl.getAttribute('data-ac-img-idx') || 0);
        if (window.AionImageViewer && typeof window.AionImageViewer.open === 'function') {
          window.AionImageViewer.open(safeImgs, idx);
        }
      });
    });

    bodyEl.querySelectorAll('a[data-ac-ext-url]').forEach((linkEl) => {
      linkEl.addEventListener('click', (e) => {
        const url = linkEl.getAttribute('data-ac-ext-url');
        if (url && getExternalBridge()) {
          e.preventDefault();
          openExternal(url);
        }
      });
    });

    const pageUrl = safeLocalPage(item.page_url || '');
    if (pageUrl) {
      footerEl.style.display = '';
      jumpBtn.textContent = item.page_label || '查看详情页面';
      jumpBtn.onclick = () => {
        overlay.classList.remove('show');
        openSubPage(pageUrl);
      };
    } else {
      footerEl.style.display = 'none';
    }

    overlay.classList.add('show');
  }

  function bindGlobalClicks() {
    if (bound || typeof document === 'undefined') return;
    bound = true;
    document.addEventListener('click', (event) => {
      const cardBtn = event.target?.closest?.('.autonomy-card[data-autonomy-card-id]');
      if (!cardBtn) return;
      event.preventDefault();
      event.stopPropagation();
      openModal(cardBtn.getAttribute('data-autonomy-card-id'));
    });
  }

  bindGlobalClicks();
  window.AutonomyCards = { render, openModal };
})();

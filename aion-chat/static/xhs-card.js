(() => {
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

  function safeImage(value) {
    const raw = String(value || '').trim();
    if (!raw) return '';
    if (
      (raw.startsWith('/uploads/xhs-cards/') || raw.startsWith('/uploads/xhs-images/')) &&
      !raw.includes('..') &&
      !raw.includes('//')
    ) {
      return raw;
    }
    try {
      const origin = typeof window !== 'undefined' && window.location ? window.location.origin : 'https://localhost';
      const u = new URL(raw, origin);
      if (u.protocol === 'https:' && !u.username) return u.href;
    } catch {}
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

  function registerCard(item) {
    const noteId = String(item.note_id || '').replace(/[^A-Za-z0-9_-]/g, '');
    const key = noteId ? `note_${noteId}` : `card_${++seq}`;
    cardRegistry.set(key, item);
    return key;
  }

  function renderOne(item) {
    if (!item || typeof item !== 'object' || item.type !== 'xhs_note_card') return '';
    const key = registerCard(item);
    const title = esc(item.title || '小红书笔记');
    const author = esc(item.author || '');
    const likes = item.likes && String(item.likes) !== '0' ? `♥ ${esc(item.likes)}` : '';
    const cover = safeImage(item.cover || (Array.isArray(item.images) ? item.images[0] : ''));
    const excerpt = esc(item.excerpt || '');
    const statusText = item.fetched === false ? '未完整抓取 · 点开看链接' : '点开看图文与热评';
    const thumb = cover
      ? `<img src="${esc(cover)}" alt="${title}" loading="lazy">`
      : '<span class="xhs-card-placeholder">小红书</span>';

    return `<button type="button" class="xhs-note-card" data-xhs-card-id="${esc(key)}">
      <div class="xhs-card-top">
        <span class="xhs-card-badge">小红书</span>
        ${likes ? `<span class="xhs-card-meta-likes">${likes}</span>` : ''}
      </div>
      <div class="xhs-card-main">
        <span class="xhs-card-thumb">${thumb}</span>
        <span class="xhs-card-copy">
          <span class="xhs-card-title">${title}</span>
          ${author ? `<span class="xhs-card-author">@${author}</span>` : ''}
          ${excerpt ? `<span class="xhs-card-excerpt">${excerpt}</span>` : ''}
        </span>
      </div>
      <div class="xhs-card-foot">
        <span>${statusText}</span>
        <span>详情 ›</span>
      </div>
    </button>`;
  }

  function render(itemOrList) {
    if (Array.isArray(itemOrList)) {
      return itemOrList.filter((a) => a && a.type === 'xhs_note_card').map(renderOne).join('');
    }
    return renderOne(itemOrList);
  }

  function ensureModal() {
    if (typeof document === 'undefined') return null;
    let overlay = document.getElementById('xhsCardModalOverlay');
    if (overlay) return overlay;
    overlay = document.createElement('div');
    overlay.id = 'xhsCardModalOverlay';
    overlay.className = 'xhs-modal-overlay';
    overlay.innerHTML = `<div class="xhs-modal" role="dialog" aria-modal="true" aria-label="小红书笔记详情">
      <div class="xhs-modal-header">
        <span class="xhs-card-badge">小红书笔记</span>
        <button type="button" class="xhs-modal-close" aria-label="关闭">✕</button>
      </div>
      <div class="xhs-modal-body" id="xhsModalBody"></div>
      <div class="xhs-modal-footer">
        <button type="button" class="xhs-modal-open-btn" id="xhsModalOpenBtn">在小红书中打开</button>
      </div>
    </div>`;
    overlay.addEventListener('click', (e) => {
      if (e.target === overlay || e.target.closest('.xhs-modal-close')) {
        overlay.classList.remove('show');
      }
    });
    document.body.appendChild(overlay);
    return overlay;
  }

  function openModal(cardId) {
    const item = cardRegistry.get(cardId);
    if (!item) return;
    const overlay = ensureModal();
    if (!overlay) return;
    const body = overlay.querySelector('#xhsModalBody');
    const openBtn = overlay.querySelector('#xhsModalOpenBtn');

    const safeImgs = (Array.isArray(item.images) ? item.images : [item.cover])
      .map(safeImage)
      .filter(Boolean);
    const galleryHtml = safeImgs.length
      ? `<div class="xhs-modal-gallery">${safeImgs
          .map((src, idx) => `<img src="${esc(src)}" alt="" data-xhs-img-idx="${idx}">`)
          .join('')}</div>`
      : '';
    const comments = Array.isArray(item.comments) ? item.comments : [];
    const commentsHtml = comments.length
      ? `<div class="xhs-modal-comments">
          <div class="xhs-modal-meta">热门评论</div>
          ${comments
            .slice(0, 8)
            .map(
              (c) =>
                `<div class="xhs-modal-comment"><strong>${esc(c.author || '路人')}：</strong>${esc(c.content || '')}</div>`
            )
            .join('')}
        </div>`
      : '';
    const metaParts = [];
    if (item.author) metaParts.push('作者：' + item.author);
    if (item.likes && String(item.likes) !== '0') metaParts.push('获赞：' + item.likes);
    if (item.note_type === 'video') metaParts.push('视频帖');

    body.innerHTML = `<h3 class="xhs-modal-title">${esc(item.title || '小红书笔记')}</h3>
      ${metaParts.length ? `<div class="xhs-modal-meta">${esc(metaParts.join(' · '))}</div>` : ''}
      ${galleryHtml}
      <div class="xhs-modal-desc">${esc(item.desc || item.excerpt || (item.fetch_note || '暂无正文摘录'))}</div>
      ${commentsHtml}`;

    body.querySelectorAll('.xhs-modal-gallery img').forEach((imgEl) => {
      imgEl.addEventListener('click', () => {
        const idx = Number(imgEl.getAttribute('data-xhs-img-idx') || 0);
        if (window.AionImageViewer && typeof window.AionImageViewer.open === 'function') {
          window.AionImageViewer.open(safeImgs, idx);
        }
      });
    });

    const targetUrl = safeExternalUrl(item.url || item.source_url || '');
    openBtn.style.display = targetUrl ? '' : 'none';
    openBtn.onclick = () => {
      if (targetUrl) openExternal(targetUrl);
    };
    overlay.classList.add('show');
  }

  function bindGlobalClicks() {
    if (bound || typeof document === 'undefined') return;
    bound = true;
    document.addEventListener('click', (event) => {
      const cardBtn = event.target?.closest?.('.xhs-note-card[data-xhs-card-id]');
      if (!cardBtn) return;
      event.preventDefault();
      openModal(cardBtn.getAttribute('data-xhs-card-id'));
    });
  }

  bindGlobalClicks();
  if (typeof window !== 'undefined') {
    window.XhsCards = { render, openModal, openExternal };
  }
})();

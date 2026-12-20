(() => {
  'use strict';

  const STORAGE_KEY = 'aion_opened_surprises_v1';
  const MAX_OPENED_IDS = 50;
  const cardRegistry = new Map();
  let seq = 0;
  let bound = false;
  let currentCard = null;

  const esc = (s) =>
    String(s ?? '').replace(/[&<>"']/g, (c) => ({
      '&': '&amp;',
      '<': '&lt;',
      '>': '&gt;',
      '"': '&quot;',
      "'": '&#39;',
    }[c]));

  function readOpenedIds() {
    try {
      const raw = window.localStorage?.getItem(STORAGE_KEY);
      if (!raw) return [];
      const parsed = JSON.parse(raw);
      return Array.isArray(parsed) ? parsed.filter((v) => typeof v === 'string' && v) : [];
    } catch {
      return [];
    }
  }

  function writeOpenedIds(ids) {
    try {
      window.localStorage?.setItem(STORAGE_KEY, JSON.stringify(ids.slice(-MAX_OPENED_IDS)));
    } catch {}
  }

  function isOpened(taskId) {
    const clean = String(taskId || '').trim();
    if (!clean) return false;
    return readOpenedIds().includes(clean);
  }

  function markOpened(taskId) {
    const clean = String(taskId || '').trim();
    if (!clean) return;
    const ids = readOpenedIds().filter((id) => id !== clean);
    ids.push(clean);
    writeOpenedIds(ids);
  }

  function safeLocalMedia(value) {
    const raw = String(value || '').trim();
    if (!raw || /[\x00-\x1f\x7f\\]/.test(raw)) return '';
    if (raw.includes('..') || raw.includes('//')) return '';
    if (raw.startsWith('/uploads/agy-handoff/') || raw.startsWith('/surprises/')) {
      return raw;
    }
    return '';
  }

  function safeOpenUrl(value, kind) {
    const raw = String(value || '').trim();
    if (!raw) return '';
    if (kind === 'external') {
      try {
        const u = new URL(raw);
        if ((u.protocol === 'http:' || u.protocol === 'https:') && !u.username) {
          return u.href;
        }
      } catch {}
      return '';
    }
    return safeLocalMedia(raw);
  }

  function thumbUrlFor(url) {
    const clean = safeLocalMedia(url);
    if (!clean) return '';
    if (clean.startsWith('/uploads/') && /\.(jpe?g|png|webp)$/i.test(clean)) {
      return '/api/chat-media/thumbnail?src=' + encodeURIComponent(clean);
    }
    return clean;
  }

  function getExternalBridge() {
    if (typeof window === 'undefined') return null;
    try { if (window.AionExternal) return window.AionExternal; } catch {}
    try { if (window.parent && window.parent.AionExternal) return window.parent.AionExternal; } catch {}
    try { if (window.top && window.top.AionExternal) return window.top.AionExternal; } catch {}
    return null;
  }

  function openOutside(rawUrl, kind) {
    const safeUrl = safeOpenUrl(rawUrl, kind);
    if (!safeUrl) return false;
    let resolvedHref = safeUrl;
    try {
      const origin = window.location?.origin || 'http://localhost';
      resolvedHref = new URL(safeUrl, origin).href;
    } catch {}
    const bridge = getExternalBridge();
    if (bridge && typeof bridge.open === 'function') {
      bridge.open(resolvedHref);
      return true;
    }
    if (typeof window.open === 'function') {
      window.open(safeUrl, '_blank', 'noopener,noreferrer');
      return true;
    }
    return false;
  }

  function registerCard(item) {
    const cleanId = String(item.task_id || '').replace(/[^A-Za-z0-9_-]/g, '');
    const key = cleanId || `surprise_${++seq}`;
    cardRegistry.set(key, item);
    return key;
  }

  function kindLabel(kind) {
    const map = {
      image: '画作 / 插画',
      html: '互动网页',
      pdf: 'PDF 刊物',
      video: '短片视频',
      audio: '专属音频',
      external: '外链推荐',
      scene: '现场留痕',
    };
    return map[kind] || '专属惊喜';
  }

  function renderOne(item) {
    if (!item || typeof item !== 'object' || item.type !== 'agy_surprise_card') return '';
    const key = registerCard(item);
    const actor = item.actor === 'connor' ? 'connor' : 'aion';
    const actorName = esc(item.actor_name || (actor === 'connor' ? 'Connor' : 'Aion'));
    const title = esc(item.title || '小惊喜');
    const opened = isOpened(item.task_id);
    const sealIcon = opened ? '✨' : '🎁';
    const stateText = opened ? '已拆开' : '未拆封';
    const hintText = opened ? '点击再次查看' : '轻点拆开惊喜（未点开不耗流量）';

    return `<button type="button" class="agy-surprise-card${opened ? ' is-opened' : ''}" data-agy-surprise-id="${esc(key)}" data-task-id="${esc(item.task_id || '')}" data-actor="${actor}">
      <div class="agy-surprise-top">
        <span class="agy-surprise-badge">来自 ${actorName}</span>
        <span class="agy-surprise-state">${stateText}</span>
      </div>
      <div class="agy-surprise-main">
        <span class="agy-surprise-seal" aria-hidden="true">${sealIcon}</span>
        <span class="agy-surprise-copy">
          <span class="agy-surprise-title">${title}</span>
          <span class="agy-surprise-hint">${hintText}</span>
        </span>
      </div>
      <div class="agy-surprise-foot">
        <span>${esc(kindLabel(item.open_kind))}</span>
        <span>${opened ? '查看 ›' : '拆开 ›'}</span>
      </div>
    </button>`;
  }

  function render(itemOrList) {
    if (Array.isArray(itemOrList)) {
      return itemOrList.filter((a) => a && a.type === 'agy_surprise_card').map(renderOne).join('');
    }
    return renderOne(itemOrList);
  }

  function syncCardButtonsOpened(taskId) {
    if (typeof document === 'undefined' || !taskId) return;
    document.querySelectorAll('.agy-surprise-card').forEach((btn) => {
      if (btn.getAttribute('data-task-id') !== taskId) return;
      btn.classList.add('is-opened');
      const stateEl = btn.querySelector('.agy-surprise-state');
      if (stateEl) stateEl.textContent = '已拆开';
      const sealEl = btn.querySelector('.agy-surprise-seal');
      if (sealEl) sealEl.textContent = '✨';
      const hintEl = btn.querySelector('.agy-surprise-hint');
      if (hintEl) hintEl.textContent = '点击再次查看';
      const footSpans = btn.querySelectorAll('.agy-surprise-foot span');
      if (footSpans.length >= 2) footSpans[footSpans.length - 1].textContent = '查看 ›';
    });
  }

  function closeModal() {
    if (typeof document === 'undefined') return;
    const overlay = document.getElementById('agySurpriseModalOverlay');
    if (!overlay) return;
    overlay.classList.remove('show');
    const modal = overlay.querySelector('.agy-surprise-modal');
    if (modal) modal.classList.remove('is-iframe-mode');
    const body = overlay.querySelector('#agySurpriseModalBody');
    if (body) body.innerHTML = '';
    const footer = overlay.querySelector('#agySurpriseModalFooter');
    if (footer) {
      footer.innerHTML = '';
      footer.style.display = 'none';
    }
    const backBtn = overlay.querySelector('#agySurpriseBackBtn');
    if (backBtn) backBtn.style.display = 'none';
    const newWinBtn = overlay.querySelector('#agySurpriseNewWinBtn');
    if (newWinBtn) newWinBtn.style.display = 'none';
    currentCard = null;
  }

  function ensureModal() {
    if (typeof document === 'undefined') return null;
    let overlay = document.getElementById('agySurpriseModalOverlay');
    if (overlay) return overlay;
    overlay = document.createElement('div');
    overlay.id = 'agySurpriseModalOverlay';
    overlay.className = 'agy-surprise-modal-overlay';
    overlay.innerHTML = `<div class="agy-surprise-modal" role="dialog" aria-modal="true" aria-label="专属惊喜">
      <div class="agy-surprise-modal-header">
        <div class="agy-surprise-modal-header-left">
          <button type="button" class="agy-surprise-icon-btn" id="agySurpriseBackBtn" style="display:none">← 返回</button>
          <span class="agy-surprise-badge" id="agySurpriseModalBadge">来自 Aion</span>
        </div>
        <div class="agy-surprise-modal-header-actions">
          <button type="button" class="agy-surprise-icon-btn" id="agySurpriseNewWinBtn" style="display:none">新窗口打开</button>
          <button type="button" class="agy-surprise-modal-close" aria-label="关闭">✕</button>
        </div>
      </div>
      <div class="agy-surprise-modal-body" id="agySurpriseModalBody"></div>
      <div class="agy-surprise-modal-footer" id="agySurpriseModalFooter" style="display:none"></div>
    </div>`;
    overlay.addEventListener('click', (e) => {
      if (e.target === overlay || e.target.closest('.agy-surprise-modal-close')) {
        closeModal();
      }
    });
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && overlay.classList.contains('show')) {
        closeModal();
      }
    });
    document.body.appendChild(overlay);
    return overlay;
  }

  function renderModalDetail(overlay, item) {
    const modal = overlay.querySelector('.agy-surprise-modal');
    const body = overlay.querySelector('#agySurpriseModalBody');
    const footer = overlay.querySelector('#agySurpriseModalFooter');
    const badge = overlay.querySelector('#agySurpriseModalBadge');
    const backBtn = overlay.querySelector('#agySurpriseBackBtn');
    const newWinBtn = overlay.querySelector('#agySurpriseNewWinBtn');

    if (modal) modal.classList.remove('is-iframe-mode');
    if (backBtn) backBtn.style.display = 'none';
    if (newWinBtn) newWinBtn.style.display = 'none';

    const actorName = item.actor_name || (item.actor === 'connor' ? 'Connor' : 'Aion');
    if (badge) badge.textContent = `来自 ${actorName}`;

    const kind = String(item.open_kind || 'scene');
    const previewImg = safeLocalMedia(item.preview_image);
    const openUrl = safeOpenUrl(item.open_url, kind);
    const fullImageUrl = (kind === 'image' && openUrl) ? openUrl : previewImg;

    let mediaHtml = '';
    if (kind === 'video' && openUrl) {
      mediaHtml = `<div class="agy-surprise-modal-media"><video class="agy-surprise-modal-video" controls playsinline preload="metadata" src="${esc(openUrl)}"></video></div>`;
    } else if (kind === 'audio' && openUrl) {
      const thumbPart = previewImg
        ? `<img class="agy-surprise-modal-img" src="${esc(thumbUrlFor(previewImg))}" data-original-src="${esc(previewImg)}" loading="eager" decoding="async" alt="${esc(item.title || '预览图')}">`
        : '';
      mediaHtml = `<div class="agy-surprise-modal-media">${thumbPart}<audio class="agy-surprise-modal-audio" controls preload="metadata" src="${esc(openUrl)}"></audio></div>`;
    } else if (fullImageUrl) {
      const initialSrc = thumbUrlFor(previewImg || fullImageUrl) || fullImageUrl;
      mediaHtml = `<div class="agy-surprise-modal-media"><img class="agy-surprise-modal-img" src="${esc(initialSrc)}" data-original-src="${esc(fullImageUrl)}" loading="eager" decoding="async" alt="${esc(item.title || '惊喜图')}"></div>`;
    }

    const summaryHtml = item.summary
      ? `<p class="agy-surprise-modal-summary">${esc(item.summary)}</p>`
      : '';

    body.innerHTML = `<h3 class="agy-surprise-modal-title">${esc(item.title || '小惊喜')}</h3>${mediaHtml}${summaryHtml}`;

    const imgEl = body.querySelector('.agy-surprise-modal-img');
    if (imgEl && fullImageUrl) {
      imgEl.addEventListener('error', () => {
        if (imgEl.dataset.fallbackDone) return;
        imgEl.dataset.fallbackDone = '1';
        imgEl.src = fullImageUrl;
      });
      imgEl.addEventListener('click', () => {
        if (window.AionImageViewer && typeof window.AionImageViewer.open === 'function') {
          window.AionImageViewer.open([fullImageUrl], 0);
        } else {
          openOutside(fullImageUrl, 'image');
        }
      });
    }

    footer.innerHTML = '';
    let primaryAction = null;
    if (kind === 'html' && openUrl) {
      primaryAction = {
        label: '打开互动网页',
        onClick: () => enterIframeMode(overlay, item, openUrl),
      };
    } else if (kind === 'pdf' && openUrl) {
      primaryAction = {
        label: '查看 PDF 刊物',
        onClick: () => openOutside(openUrl, 'pdf'),
      };
    } else if (kind === 'external' && openUrl) {
      primaryAction = {
        label: '打开链接',
        onClick: () => openOutside(openUrl, 'external'),
      };
    } else if ((kind === 'image' || kind === 'scene') && fullImageUrl) {
      primaryAction = {
        label: '放大 / 保存原图',
        onClick: () => {
          if (window.AionImageViewer && typeof window.AionImageViewer.open === 'function') {
            window.AionImageViewer.open([fullImageUrl], 0);
          } else {
            openOutside(fullImageUrl, 'image');
          }
        },
      };
    } else if ((kind === 'video' || kind === 'audio') && openUrl) {
      primaryAction = {
        label: '单独打开文件',
        onClick: () => openOutside(openUrl, kind),
      };
    }

    if (primaryAction) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'agy-surprise-modal-action-btn';
      btn.textContent = primaryAction.label;
      btn.onclick = primaryAction.onClick;
      footer.appendChild(btn);
      footer.style.display = 'flex';
    } else {
      footer.style.display = 'none';
    }
  }

  function enterIframeMode(overlay, item, openUrl) {
    const modal = overlay.querySelector('.agy-surprise-modal');
    const body = overlay.querySelector('#agySurpriseModalBody');
    const footer = overlay.querySelector('#agySurpriseModalFooter');
    const backBtn = overlay.querySelector('#agySurpriseBackBtn');
    const newWinBtn = overlay.querySelector('#agySurpriseNewWinBtn');

    if (modal) modal.classList.add('is-iframe-mode');
    if (footer) footer.style.display = 'none';
    if (backBtn) {
      backBtn.style.display = '';
      backBtn.onclick = () => renderModalDetail(overlay, item);
    }
    if (newWinBtn) {
      newWinBtn.style.display = '';
      newWinBtn.onclick = () => openOutside(openUrl, 'html');
    }
    body.innerHTML = `<iframe class="agy-surprise-iframe" src="${esc(openUrl)}" title="${esc(item.title || '互动惊喜')}" sandbox="allow-scripts allow-same-origin allow-forms allow-popups"></iframe>`;
  }

  function openModal(cardId) {
    const item = cardRegistry.get(cardId);
    if (!item) return;
    currentCard = item;
    if (item.task_id) {
      markOpened(item.task_id);
      syncCardButtonsOpened(item.task_id);
    }
    const overlay = ensureModal();
    if (!overlay) return;
    renderModalDetail(overlay, item);
    overlay.classList.add('show');
  }

  function bindGlobalClicks() {
    if (bound || typeof document === 'undefined') return;
    bound = true;
    document.addEventListener('click', (event) => {
      const cardBtn = event.target?.closest?.('.agy-surprise-card[data-agy-surprise-id]');
      if (!cardBtn) return;
      event.preventDefault();
      openModal(cardBtn.getAttribute('data-agy-surprise-id'));
    });
  }

  bindGlobalClicks();
  if (typeof window !== 'undefined') {
    window.AgySurpriseCards = { render, openModal, closeModal, markOpened, isOpened };
  }
})();

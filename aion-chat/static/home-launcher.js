(function () {
  'use strict';

  const Engine = window.HomeLayoutEngine;
  if (!Engine) {
    console.error('HomeLayoutEngine is required before home-launcher.js');
    return;
  }

  const HOME_GRID_ORDER_KEY = 'aion_home_grid_order_v1';
  const HOME_LAYOUT_V2_KEY = 'aion_home_layout_v2';
  const HOME_LAYOUT_KEY = 'aion_home_layout_v3';
  const HOME_LAYOUT_SYNC_URL = '/api/home/layout';

  const PAGE_COLUMNS = Engine.PAGE_COLUMNS;
  const PAGE_ROW_HEIGHT = 64;
  const PAGE_ROW_GAP = 8;

  let config = {
    apps: [],
    openApp: function () {},
    showToast: function () {},
  };

  let homeState = { version: 3, positions: {}, folders: {} };
  let currentRows = 3;
  let pageCapacity = 12;
  let pageCount = 3;
  let currentPage = 0;
  let cachedPageWidth = 0;

  let localLayoutFromStorage = false;
  let layoutSaveTimer = null;
  let layoutRevision = 0;
  let lastLayoutSyncAt = 0;
  let suppressClicksUntil = 0;
  let kitchenBadgeActive = false;

  let openFolderId = null;
  let pickerOpen = false;
  let pickerSelectedIds = new Set();
  let resizingFolderId = null;
  let quickMenuFolderId = null;

  let dropIndicatorEl = null;

  const resizeDragState = {
    active: false,
    folderId: null,
    pointerId: null,
    geom: null,
    anchorLeft: 0,
    anchorTop: 0,
    currentW: 1,
    currentH: 1,
    initialW: 1,
    initialH: 1,
    lastX: 0,
    lastY: 0,
    rafId: 0,
  };

  const gestureState = {
    pointerId: null,
    startX: 0,
    startY: 0,
    swiping: false,
    pageWidth: 0,
    currentDx: 0,
    samples: [],
    rafId: 0,
  };

  const dragState = {
    active: false,
    itemKey: null,
    extractFromFolderId: null,
    spanW: 1,
    spanH: 1,
    moved: false,
    pointerId: null,
    sourceCell: null,
    dropCell: null,
    dropMode: 'move',
    mergeTargetKey: null,
    mergeTargetEl: null,
    originEl: null,
    startX: 0,
    startY: 0,
    lastX: 0,
    lastY: 0,
    timer: null,
    ghost: null,
    edgeTarget: null,
    edgeTimer: null,
    rafId: 0,
    geom: null,
    occupancy: null,
  };

  const modalDragState = {
    active: false,
    folderId: null,
    appId: null,
    appIndex: -1,
    targetIndex: -1,
    pointerId: null,
    startX: 0,
    startY: 0,
    lastX: 0,
    lastY: 0,
    timer: null,
    ghost: null,
    cardRect: null,
    slotRects: [],
    originEl: null,
  };

  function escapeAttr(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;')
      .replace(/"/g, '&quot;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;');
  }

  function escapeHtml(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function clampNumber(value, min, max) {
    return Math.max(min, Math.min(max, value));
  }

  function getGridApps() {
    return config.apps.filter((app) => !app.dock);
  }

  function getGridAppIds() {
    return getGridApps().map((app) => app.id);
  }

  function getAppById(id) {
    return config.apps.find((app) => app.id === id) || null;
  }

  function getRowsPerPage() {
    const pages = document.getElementById('appPages');
    const height = pages?.clientHeight || 330;
    const verticalPadding = 24;
    const rows = Math.floor((height - verticalPadding + PAGE_ROW_GAP) / (PAGE_ROW_HEIGHT + PAGE_ROW_GAP));
    return Math.max(2, Math.min(6, rows || 3));
  }

  function buildSequentialLayout(ids) {
    const positions = {};
    ids.forEach((id, index) => {
      positions[id] = index;
    });
    return { version: 3, positions, folders: {} };
  }

  function hasLayoutData(payload) {
    if (!payload || typeof payload !== 'object') return false;
    const pos = payload.positions || {};
    const folders = payload.folders || {};
    const gridIds = new Set(getGridAppIds());
    const hasPos = Object.keys(pos).some((k) => {
      if (!Number.isInteger(Number(pos[k])) || Number(pos[k]) < 0) return false;
      return gridIds.has(k) || Engine.isFolderKey(k);
    });
    const hasFolder = Object.keys(folders).length > 0;
    return hasPos || hasFolder;
  }

  function loadLayout() {
    let raw = null;
    localLayoutFromStorage = false;

    try {
      const savedV3 = JSON.parse(localStorage.getItem(HOME_LAYOUT_KEY) || 'null');
      const extracted = Engine.extractLayoutPayload(savedV3);
      if (extracted && hasLayoutData(extracted)) {
        raw = extracted;
        localLayoutFromStorage = true;
      }
    } catch (_) {}

    if (!raw) {
      try {
        const savedV2 = JSON.parse(localStorage.getItem(HOME_LAYOUT_V2_KEY) || 'null');
        const extracted = Engine.extractLayoutPayload(savedV2);
        if (extracted && hasLayoutData(extracted)) {
          raw = extracted;
          localLayoutFromStorage = true;
        }
      } catch (_) {}
    }

    if (!raw) {
      try {
        const savedOrder = JSON.parse(localStorage.getItem(HOME_GRID_ORDER_KEY) || 'null');
        if (Array.isArray(savedOrder)) {
          raw = buildSequentialLayout(savedOrder);
          localLayoutFromStorage = true;
        }
      } catch (_) {}
    }

    currentRows = getRowsPerPage();
    homeState = Engine.normalizeHomeState(
      raw || buildSequentialLayout(getGridAppIds()),
      getGridAppIds(),
      currentRows
    );
  }

  function saveLayoutLocal() {
    localStorage.setItem(HOME_LAYOUT_KEY, JSON.stringify({
      version: 3,
      positions: homeState.positions,
      folders: homeState.folders,
    }));
    localLayoutFromStorage = true;
  }

  async function saveLayoutServer(snapshot) {
    try {
      await fetch(HOME_LAYOUT_SYNC_URL, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          version: 3,
          positions: snapshot.positions,
          folders: snapshot.folders,
        }),
      });
    } catch (_) {}
  }

  function scheduleLayoutServerSave() {
    const snapshot = {
      positions: { ...homeState.positions },
      folders: JSON.parse(JSON.stringify(homeState.folders || {})),
    };
    clearTimeout(layoutSaveTimer);
    layoutSaveTimer = setTimeout(() => saveLayoutServer(snapshot), 220);
  }

  function saveLayout() {
    saveLayoutLocal();
    scheduleLayoutServerSave();
  }

  async function syncLayoutFromServer(options = {}) {
    const revisionAtStart = layoutRevision;
    try {
      const res = await fetch(HOME_LAYOUT_SYNC_URL, { cache: 'no-store' });
      if (!res.ok) return;
      const payload = await res.json();
      const extracted = Engine.extractLayoutPayload(payload);
      if (!extracted || !hasLayoutData(extracted)) {
        if (localLayoutFromStorage) scheduleLayoutServerSave();
        return;
      }
      if (!options.force && (layoutRevision !== revisionAtStart || dragState.active || modalDragState.active)) return;
      const nextState = Engine.normalizeHomeState(extracted, getGridAppIds(), getRowsPerPage());
      if (!Engine.sameHomeState(homeState, nextState)) {
        homeState = nextState;
        saveLayoutLocal();
        renderGrid();
        if (openFolderId) {
          if (homeState.folders[openFolderId]) {
            renderFolderModal();
          } else {
            closeFolderModal();
          }
        }
      }
    } catch (_) {}
  }

  function requestLayoutSync() {
    const now = Date.now();
    if (now - lastLayoutSyncAt < 1500) return;
    lastLayoutSyncAt = now;
    syncLayoutFromServer();
  }

  function appBadgeId(appId, folderApps) {
    if (appId === 'moments') return 'id="momentsBadge"';
    if (appId === 'kitchen') return 'id="kitchenBadge"';
    if (Array.isArray(folderApps) && folderApps.includes('kitchen')) return 'id="kitchenBadge"';
    return '';
  }

  function appHTML(app, options = {}) {
    const disabled = !app.url;
    const isKitchen = app.id === 'kitchen';
    const badgeId = app.id === 'moments' ? 'id="momentsBadge"' : isKitchen ? 'id="kitchenBadge"' : '';
    const badgeShow = isKitchen && kitchenBadgeActive ? ' show' : '';
    const styleAttr = options.gridStyle ? `style="${options.gridStyle}"` : '';
    return `
      <button class="app-icon ${disabled ? 'disabled' : ''}"
         type="button"
         data-app-id="${escapeAttr(app.id)}"
         data-item-key="${escapeAttr(app.id)}"
         data-url="${escapeAttr(app.url || '')}"
         data-grid-app="${options.grid ? '1' : '0'}"
         ${options.grid ? `data-cell="${options.cell}"` : ''}
         ${styleAttr}
         aria-label="${escapeAttr(app.name)}">
        <div class="icon-img"><img src="${escapeAttr(app.icon)}" alt="${escapeAttr(app.name)}" draggable="false" decoding="async"><div class="badge-dot${badgeShow}" ${badgeId}></div></div>
        <span class="icon-label">${escapeHtml(app.name)}</span>
      </button>`;
  }

  function folderOverlayControlsHTML(folder, span) {
    let html = '';
    if (resizingFolderId === folder.id) {
      html += `
        <div class="folder-resize-toolbar" data-folder-toolbar="${escapeAttr(folder.id)}">
          <span class="folder-resize-badge">${span.w}×${span.h}</span>
          <button type="button" class="folder-resize-done-btn" data-resize-done="1">完成</button>
        </div>`;
    } else if (quickMenuFolderId === folder.id) {
      html += `
        <div class="folder-quick-bar" data-folder-quick="${escapeAttr(folder.id)}">
          <button type="button" class="folder-quick-btn primary" data-quick-resize="${escapeAttr(folder.id)}">调整大小</button>
          <button type="button" class="folder-quick-btn" data-quick-open="${escapeAttr(folder.id)}">展开编辑</button>
        </div>`;
    }
    return html;
  }

  function folderSmallHTML(folder, cellIndex, gridStyle, row = 0) {
    const apps = folder.apps.map(getAppById).filter(Boolean);
    const previewApps = apps.slice(0, 9);
    const hasKitchen = folder.apps.includes('kitchen');
    const badgeAttr = hasKitchen ? 'id="kitchenBadge"' : '';
    const badgeShow = hasKitchen && kitchenBadgeActive ? ' show' : '';
    const isResizing = resizingFolderId === folder.id;
    const span = { w: 1, h: 1 };
    const cardClasses = `folder-card folder-small${isResizing ? ' is-resizing' : ''}${row === 0 ? ' resize-toolbar-bottom' : ''}`;
    const handleHtml = isResizing
      ? `<div class="folder-resize-handle" data-resize-handle="${escapeAttr(folder.id)}" role="button" aria-label="拖拽调整文件夹大小">↘</div>`
      : '';

    return `
      <div class="${cardClasses}"
         role="button"
         tabindex="0"
         data-folder-id="${escapeAttr(folder.id)}"
         data-item-key="${escapeAttr(Engine.folderKey(folder.id))}"
         data-cell="${cellIndex}"
         data-span-w="1"
         data-span-h="1"
         style="${gridStyle}"
         aria-label="${escapeAttr(folder.name)} 文件夹">
        ${folderOverlayControlsHTML(folder, span)}
        <div class="folder-small-box">
          ${previewApps.map((app) => `<img class="folder-mini-icon" src="${escapeAttr(app.icon)}" alt="" draggable="false" decoding="async">`).join('')}
          <div class="badge-dot${badgeShow}" ${badgeAttr}></div>
          ${handleHtml}
        </div>
        <span class="icon-label">${escapeHtml(folder.name)}</span>
      </div>`;
  }

  function folderLargeHTML(folder, cellIndex, gridStyle, row = 0) {
    const apps = folder.apps.map(getAppById).filter(Boolean);
    const span = Engine.getFolderSpan(folder, currentRows);
    const spec = Engine.getFolderGridSpec(span.w, span.h);
    const hasOverflow = apps.length > spec.slots;
    const directApps = hasOverflow ? apps.slice(0, spec.slots - 1) : apps.slice(0, spec.slots);
    const overflowApps = hasOverflow ? apps.slice(spec.slots - 1, spec.slots + 3) : [];

    // Check if kitchen is hidden in overflow so #kitchenBadge stays visible
    const kitchenIdx = apps.findIndex((a) => a.id === 'kitchen');
    const kitchenInOverflow = hasOverflow && kitchenIdx >= (spec.slots - 1);

    const slotsHtml = directApps.map((app) => {
      const disabled = !app.url;
      const isKitchen = app.id === 'kitchen';
      const badgeAttr = isKitchen ? 'id="kitchenBadge"' : '';
      const badgeShow = isKitchen && kitchenBadgeActive ? ' show' : '';
      return `
        <button class="folder-large-app ${disabled ? 'disabled' : ''}"
           type="button"
           data-folder-app-id="${escapeAttr(app.id)}"
           data-url="${escapeAttr(app.url || '')}"
           aria-label="${escapeAttr(app.name)}">
          <div class="folder-large-app-img">
            <img src="${escapeAttr(app.icon)}" alt="${escapeAttr(app.name)}" draggable="false" decoding="async">
            <div class="badge-dot${badgeShow}" ${badgeAttr}></div>
          </div>
        </button>`;
    }).join('');

    let tailHtml = '';
    if (hasOverflow) {
      const badgeAttr = kitchenInOverflow ? 'id="kitchenBadge"' : '';
      const badgeShow = kitchenInOverflow && kitchenBadgeActive ? ' show' : '';
      tailHtml = `
        <button class="folder-more-btn"
           type="button"
           data-folder-more="1"
           data-folder-id="${escapeAttr(folder.id)}"
           aria-label="展开 ${escapeAttr(folder.name)} 全部应用">
          <div class="folder-more-chip">
            ${overflowApps.map((app) => `<img class="folder-more-mini" src="${escapeAttr(app.icon)}" alt="" draggable="false" decoding="async">`).join('')}
          </div>
          <div class="badge-dot${badgeShow}" ${badgeAttr}></div>
        </button>`;
    } else {
      const emptyCount = Math.max(0, spec.slots - directApps.length);
      tailHtml = '<div class="folder-large-empty-slot" aria-hidden="true"></div>'.repeat(emptyCount);
    }

    const isResizing = resizingFolderId === folder.id;
    const cardClasses = `folder-card folder-large${isResizing ? ' is-resizing' : ''}${row === 0 ? ' resize-toolbar-bottom' : ''}`;
    const boxStyle = `--folder-cols:${spec.cols};--folder-rows:${spec.rows};--folder-icon-size:${spec.iconPx}px;--folder-icon-radius:${spec.radiusPx}px;--folder-span-h:${span.h};--folder-box-max-w:${spec.maxBoxW}px;`;
    const handleHtml = isResizing
      ? `<div class="folder-resize-handle" data-resize-handle="${escapeAttr(folder.id)}" role="button" aria-label="拖拽调整文件夹大小">↘</div>`
      : '';

    return `
      <div class="${cardClasses}"
         data-folder-id="${escapeAttr(folder.id)}"
         data-item-key="${escapeAttr(Engine.folderKey(folder.id))}"
         data-cell="${cellIndex}"
         data-span-w="${span.w}"
         data-span-h="${span.h}"
         style="${gridStyle}">
        ${folderOverlayControlsHTML(folder, span)}
        <div class="folder-large-box" data-folder-box="${escapeAttr(folder.id)}" style="${boxStyle}">
          ${slotsHtml}${tailHtml}${handleHtml}
        </div>
        <button class="folder-large-label icon-label" type="button" data-folder-open="${escapeAttr(folder.id)}">${escapeHtml(folder.name)}</button>
      </div>`;
  }

  function renderDock() {
    const dock = document.getElementById('dock');
    if (!dock) return;
    const dockApps = config.apps.filter((app) => app.dock);
    dock.innerHTML = dockApps.map((app) => appHTML(app, { grid: false })).join('');
  }

  function ensureDropIndicator() {
    const pages = document.getElementById('appPages');
    if (!pages) return null;
    if (!dropIndicatorEl || dropIndicatorEl.parentElement !== pages) {
      dropIndicatorEl = document.createElement('div');
      dropIndicatorEl.className = 'drop-indicator';
      dropIndicatorEl.setAttribute('aria-hidden', 'true');
      pages.appendChild(dropIndicatorEl);
    }
    return dropIndicatorEl;
  }

  function renderGrid() {
    const existingKitchenBadge = document.getElementById('kitchenBadge');
    if (existingKitchenBadge) {
      kitchenBadgeActive = existingKitchenBadge.classList.contains('show');
    }

    const pagesEl = document.getElementById('appPages');
    const track = document.getElementById('appPagesTrack');
    const dots = document.getElementById('pageDots');
    if (!pagesEl || !track || !dots) return;

    currentRows = getRowsPerPage();
    document.documentElement.style.setProperty('--home-page-rows', String(currentRows));
    pageCapacity = PAGE_COLUMNS * currentRows;
    cachedPageWidth = pagesEl.clientWidth || window.innerWidth;

    homeState = Engine.normalizeHomeState(homeState, getGridAppIds(), currentRows);
    if (resizingFolderId && !homeState.folders[resizingFolderId]) resizingFolderId = null;
    if (quickMenuFolderId && !homeState.folders[quickMenuFolderId]) quickMenuFolderId = null;
    pageCount = Engine.getPageCountForState(homeState, currentRows);
    currentPage = Math.max(0, Math.min(currentPage, pageCount - 1));

    const pagesHtml = Array.from({ length: pageCount }, () => []);
    Object.keys(homeState.positions).forEach((key) => {
      const cell = homeState.positions[key];
      if (!Number.isInteger(cell) || cell < 0) return;
      const { page, row, col } = Engine.cellToCoords(cell, currentRows);
      if (page < 0 || page >= pageCount) return;

      if (Engine.isFolderKey(key)) {
        const fid = Engine.folderIdFromKey(key);
        const folder = homeState.folders[fid];
        if (!folder) return;
        const span = Engine.getFolderSpan(folder, currentRows);
        if (span.w > 1 || span.h > 1) {
          const gridStyle = `grid-column:${col + 1} / span ${span.w};grid-row:${row + 1} / span ${span.h};`;
          pagesHtml[page].push(folderLargeHTML(folder, cell, gridStyle, row));
        } else {
          const gridStyle = `grid-column:${col + 1};grid-row:${row + 1};`;
          pagesHtml[page].push(folderSmallHTML(folder, cell, gridStyle, row));
        }
      } else {
        const app = getAppById(key);
        if (!app || app.dock) return;
        const gridStyle = `grid-column:${col + 1};grid-row:${row + 1};`;
        pagesHtml[page].push(appHTML(app, { grid: true, cell, gridStyle }));
      }
    });

    track.innerHTML = pagesHtml.map((items, pageIndex) => (
      `<div class="app-page" data-page-index="${pageIndex}">${items.join('')}</div>`
    )).join('');

    dots.innerHTML = pageCount > 1
      ? Array.from({ length: pageCount }, (_, idx) => (
        `<button class="page-dot ${idx === currentPage ? 'active' : ''}" type="button" data-page="${idx}" aria-label="第 ${idx + 1} 页"></button>`
      )).join('')
      : '';

    ensureDropIndicator();
    updatePager(false);
  }

  function updatePager(animate = true, offsetPx = 0, durationMs = 240) {
    const pages = document.getElementById('appPages');
    const track = document.getElementById('appPagesTrack');
    const dots = document.getElementById('pageDots');
    if (!track) return;
    const pageWidth = cachedPageWidth || pages?.clientWidth || window.innerWidth;
    track.style.transition = animate
      ? `transform ${durationMs}ms cubic-bezier(0.22, 1, 0.36, 1)`
      : 'none';
    track.style.transform = `translate3d(${(-currentPage * pageWidth) + offsetPx}px, 0, 0)`;
    if (dots) {
      dots.querySelectorAll('.page-dot').forEach((dot) => {
        dot.classList.toggle('active', Number(dot.dataset.page) === currentPage);
      });
    }
  }

  function setCurrentPage(page, animate = true, durationMs = 240) {
    currentPage = Math.max(0, Math.min(page, pageCount - 1));
    updatePager(animate, 0, durationMs);
  }

  function clearLongPressTimer() {
    clearTimeout(dragState.timer);
    dragState.timer = null;
  }

  function clearEdgeTurnTimer() {
    clearTimeout(dragState.edgeTimer);
    dragState.edgeTimer = null;
    dragState.edgeTarget = null;
  }

  function enterFolderResizeMode(folderId) {
    const folder = homeState.folders[folderId];
    if (!folder) return;
    quickMenuFolderId = null;
    resizingFolderId = folderId;
    const anchor = homeState.positions[Engine.folderKey(folderId)];
    if (Number.isInteger(anchor)) {
      currentPage = Engine.cellToCoords(anchor, currentRows || getRowsPerPage()).page;
    }
    renderGrid();
    config.showToast('拖动右下角圆点调整大小');
  }

  function exitFolderResizeMode() {
    if (!resizingFolderId && !quickMenuFolderId) return;
    resizingFolderId = null;
    quickMenuFolderId = null;
    renderGrid();
  }

  function handleAppClick(e) {
    if (Date.now() < suppressClicksUntil) {
      e.preventDefault();
      return;
    }

    if (e.target.closest('[data-resize-done]')) {
      e.preventDefault();
      e.stopPropagation();
      exitFolderResizeMode();
      return;
    }

    const quickResizeBtn = e.target.closest('[data-quick-resize]');
    if (quickResizeBtn) {
      e.preventDefault();
      e.stopPropagation();
      enterFolderResizeMode(quickResizeBtn.dataset.quickResize);
      return;
    }

    const quickOpenBtn = e.target.closest('[data-quick-open]');
    if (quickOpenBtn) {
      e.preventDefault();
      e.stopPropagation();
      const fid = quickOpenBtn.dataset.quickOpen;
      quickMenuFolderId = null;
      renderGrid();
      openFolderModal(fid);
      return;
    }

    if (e.target.closest('.folder-resize-handle') || e.target.closest('.folder-resize-toolbar')) {
      e.preventDefault();
      return;
    }

    if (quickMenuFolderId) {
      quickMenuFolderId = null;
      renderGrid();
    }

    if (resizingFolderId && !e.target.closest(`.folder-card[data-folder-id="${CSS.escape(resizingFolderId)}"]`)) {
      resizingFolderId = null;
      renderGrid();
      return;
    }

    const largeAppBtn = e.target.closest('.folder-large-app');
    if (largeAppBtn) {
      e.preventDefault();
      const app = getAppById(largeAppBtn.dataset.folderAppId);
      if (!app) return;
      if (app.url) config.openApp(app.url);
      else config.showToast(`${app.name} — 还在做哦！😏`);
      return;
    }

    const moreBtn = e.target.closest('.folder-more-btn');
    if (moreBtn && moreBtn.dataset.folderId) {
      e.preventDefault();
      openFolderModal(moreBtn.dataset.folderId);
      return;
    }

    const folderLabel = e.target.closest('[data-folder-open]');
    if (folderLabel && folderLabel.dataset.folderOpen) {
      e.preventDefault();
      openFolderModal(folderLabel.dataset.folderOpen);
      return;
    }

    const smallFolder = e.target.closest('.folder-card.folder-small');
    if (smallFolder && smallFolder.dataset.folderId) {
      e.preventDefault();
      openFolderModal(smallFolder.dataset.folderId);
      return;
    }

    const largeFolderBox = e.target.closest('.folder-large-box');
    if (largeFolderBox && largeFolderBox.dataset.folderBox) {
      e.preventDefault();
      openFolderModal(largeFolderBox.dataset.folderBox);
      return;
    }

    const icon = e.target.closest('.app-icon');
    if (!icon) return;
    e.preventDefault();
    const app = getAppById(icon.dataset.appId);
    if (!app) return;
    if (app.url) {
      config.openApp(app.url);
    } else {
      config.showToast(`${app.name} — 还在做哦！😏`);
    }
  }

  function handleAppKeydown(e) {
    if (e.key !== 'Enter' && e.key !== ' ') return;
    const btn = e.target.closest('button, [role="button"]');
    if (!btn) return;
    e.preventDefault();
    btn.click();
  }

  function cachePageGeometry() {
    const pagesEl = document.getElementById('appPages');
    const activePage = pagesEl?.querySelector(`.app-page[data-page-index="${currentPage}"]`);
    const pagesRect = pagesEl.getBoundingClientRect();
    const style = getComputedStyle(activePage || pagesEl);
    const paddingLeft = parseFloat(style.paddingLeft) || 16;
    const paddingRight = parseFloat(style.paddingRight) || 16;
    const paddingBottom = parseFloat(style.paddingBottom) || 8;
    const rows = currentRows || getRowsPerPage();
    const colWidth = (pagesRect.width - paddingLeft - paddingRight) / PAGE_COLUMNS;
    const contentHeight = rows * PAGE_ROW_HEIGHT + Math.max(0, rows - 1) * PAGE_ROW_GAP;
    return {
      pagesLeft: pagesRect.left,
      pagesTop: pagesRect.top,
      startX: pagesRect.left + paddingLeft,
      startY: pagesRect.bottom - paddingBottom - contentHeight,
      localStartX: paddingLeft,
      localStartY: pagesRect.height - paddingBottom - contentHeight,
      colWidth,
      rowHeight: PAGE_ROW_HEIGHT,
      rowGap: PAGE_ROW_GAP,
      rows,
      contentHeight,
      viewportWidth: window.innerWidth || document.documentElement.clientWidth,
    };
  }

  function createDragGhostFromElement(el, width, height) {
    const ghost = el.cloneNode(true);
    ghost.classList.remove('is-drag-origin', 'is-merge-target');
    ghost.classList.add('drag-ghost');
    ghost.removeAttribute('style');
    ghost.querySelectorAll('[id]').forEach((node) => node.removeAttribute('id'));
    ghost.style.width = `${width}px`;
    ghost.style.height = `${height}px`;
    document.body.appendChild(ghost);
    return ghost;
  }

  function setGhostPosition(ghost, x, y, scale = 1.06) {
    if (!ghost) return;
    ghost.style.transform = `translate3d(${x}px, ${y}px, 0) translate(-50%, -50%) scale(${scale})`;
  }

  function handlePagesPointerDown(e) {
    if (e.button != null && e.button !== 0) return;
    if (openFolderId) return;

    const resizeHandle = e.target.closest('.folder-resize-handle');
    if (resizeHandle) {
      e.preventDefault();
      e.stopPropagation();
      const folderId = resizeHandle.dataset.resizeHandle;
      const folder = homeState.folders[folderId];
      if (!folder) return;
      const geom = cachePageGeometry();
      const anchorCell = homeState.positions[Engine.folderKey(folderId)] ?? 0;
      const coords = Engine.cellToCoords(anchorCell, geom.rows);
      const span = Engine.getFolderSpan(folder, geom.rows);
      resizeDragState.active = true;
      resizeDragState.folderId = folderId;
      resizeDragState.pointerId = e.pointerId;
      resizeDragState.geom = geom;
      resizeDragState.anchorLeft = geom.startX + coords.col * geom.colWidth;
      resizeDragState.anchorTop = geom.startY + coords.row * (geom.rowHeight + geom.rowGap);
      resizeDragState.currentW = span.w;
      resizeDragState.currentH = span.h;
      resizeDragState.initialW = span.w;
      resizeDragState.initialH = span.h;
      resizeDragState.lastX = e.clientX;
      resizeDragState.lastY = e.clientY;
      suppressClicksUntil = Date.now() + 500;
      return;
    }

    if (e.target.closest('.folder-resize-toolbar, .folder-quick-bar')) {
      return;
    }

    const pages = document.getElementById('appPages');
    gestureState.pointerId = e.pointerId;
    gestureState.startX = e.clientX;
    gestureState.startY = e.clientY;
    gestureState.swiping = false;
    gestureState.currentDx = 0;
    gestureState.pageWidth = pages?.clientWidth || window.innerWidth;
    cachedPageWidth = gestureState.pageWidth;
    gestureState.samples = [{ x: e.clientX, t: performance.now() }];

    const draggableEl = e.target.closest('.app-icon[data-grid-app="1"], .folder-card');
    if (!draggableEl) {
      dragState.itemKey = null;
      clearLongPressTimer();
      return;
    }

    const itemKey = draggableEl.dataset.itemKey;
    if (!itemKey) return;

    dragState.pointerId = e.pointerId;
    dragState.itemKey = itemKey;
    dragState.extractFromFolderId = null;
    dragState.spanW = Number(draggableEl.dataset.spanW) || 1;
    dragState.spanH = Number(draggableEl.dataset.spanH) || 1;
    dragState.moved = false;
    dragState.sourceCell = homeState.positions[itemKey];
    dragState.dropCell = dragState.sourceCell;
    dragState.startX = e.clientX;
    dragState.startY = e.clientY;
    dragState.lastX = e.clientX;
    dragState.lastY = e.clientY;

    clearLongPressTimer();
    dragState.timer = setTimeout(() => {
      startHomeDrag(draggableEl, itemKey, dragState.lastX, dragState.lastY, e.pointerId);
    }, 340);
  }

  function startHomeDrag(originEl, itemKey, x, y, pointerId) {
    if (dragState.pointerId !== pointerId || !itemKey) return;
    if (resizingFolderId || quickMenuFolderId) {
      resizingFolderId = null;
      quickMenuFolderId = null;
      renderGrid();
      const refreshedEl = document.querySelector(`#appPages [data-item-key="${CSS.escape(itemKey)}"]`);
      if (refreshedEl) originEl = refreshedEl;
    }
    const pages = document.getElementById('appPages');
    const rect = originEl.getBoundingClientRect();
    const geom = cachePageGeometry();
    const occupancy = Engine.buildOccupancyMap(homeState, geom.rows);

    const ghost = createDragGhostFromElement(originEl, rect.width, rect.height);
    setGhostPosition(ghost, x, y, 1.06);
    originEl.classList.add('is-drag-origin');

    dragState.active = true;
    dragState.itemKey = itemKey;
    dragState.spanW = Number(originEl.dataset.spanW) || 1;
    dragState.spanH = Number(originEl.dataset.spanH) || 1;
    dragState.moved = false;
    dragState.originEl = originEl;
    dragState.ghost = ghost;
    dragState.geom = geom;
    dragState.occupancy = occupancy;
    dragState.sourceCell = homeState.positions[itemKey];
    dragState.dropCell = dragState.sourceCell;
    dragState.dropMode = 'move';
    dragState.mergeTargetKey = null;
    dragState.mergeTargetEl = null;
    dragState.lastX = x;
    dragState.lastY = y;
    suppressClicksUntil = Date.now() + 500;

    try { pages.setPointerCapture(pointerId); } catch (_) {}
    pages.classList.add('dragging');
    applyDragVisuals();
    config.showToast(Engine.isFolderKey(itemKey) ? '拖动位置，或松手调整大小' : '拖动整理图标，松手保存');
  }

  function clearMergeTargetHighlight() {
    if (dragState.mergeTargetEl) {
      dragState.mergeTargetEl.classList.remove('is-merge-target');
      dragState.mergeTargetEl = null;
    }
  }

  function applyDragVisuals() {
    dragState.rafId = 0;
    if (!dragState.active || !dragState.geom) return;

    const x = dragState.lastX;
    const y = dragState.lastY;
    const geom = dragState.geom;
    setGhostPosition(dragState.ghost, x, y, 1.06);

    const relX = clampNumber(x - geom.startX, 0, geom.colWidth * PAGE_COLUMNS - 1);
    const relY = clampNumber(y - geom.startY, 0, geom.contentHeight - 1);
    const col = clampNumber(Math.floor(relX / geom.colWidth), 0, PAGE_COLUMNS - 1);
    const row = clampNumber(Math.floor(relY / (geom.rowHeight + geom.rowGap)), 0, geom.rows - 1);
    const rawCell = currentPage * pageCapacity + row * PAGE_COLUMNS + col;

    const isDraggingSingleApp = !Engine.isFolderKey(dragState.itemKey);
    const occupantKey = dragState.occupancy.cellToKey.get(rawCell);

    let nextMode = 'move';
    let nextMergeKey = null;

    if (isDraggingSingleApp && occupantKey && occupantKey !== dragState.itemKey) {
      if (Engine.isFolderKey(occupantKey)) {
        const occupantId = Engine.folderIdFromKey(occupantKey);
        const occupantFolder = homeState.folders[occupantId];
        if (occupantFolder?.size === 'large') {
          nextMode = 'merge-into';
          nextMergeKey = occupantKey;
        } else {
          const cx = geom.startX + (col + 0.5) * geom.colWidth;
          const cy = geom.startY + row * (geom.rowHeight + geom.rowGap) + 22.5;
          if (Math.hypot(x - cx, y - cy) <= 30) {
            nextMode = 'merge-into';
            nextMergeKey = occupantKey;
          }
        }
      } else {
        const cx = geom.startX + (col + 0.5) * geom.colWidth;
        const cy = geom.startY + row * (geom.rowHeight + geom.rowGap) + 22.5;
        if (Math.hypot(x - cx, y - cy) <= 28) {
          nextMode = 'merge-create';
          nextMergeKey = occupantKey;
        }
      }
    }

    dragState.dropMode = nextMode;
    dragState.mergeTargetKey = nextMergeKey;

    const indicator = ensureDropIndicator();
    if (nextMode === 'merge-into' || nextMode === 'merge-create') {
      if (indicator) indicator.classList.remove('visible');
      if (!dragState.mergeTargetEl || dragState.mergeTargetEl.dataset.itemKey !== nextMergeKey) {
        clearMergeTargetHighlight();
        const pagesEl = document.getElementById('appPages');
        const targetEl = pagesEl?.querySelector(`[data-item-key="${CSS.escape(nextMergeKey)}"]`);
        if (targetEl) {
          targetEl.classList.add('is-merge-target');
          dragState.mergeTargetEl = targetEl;
        }
      }
      dragState.dropCell = rawCell;
    } else {
      clearMergeTargetHighlight();
      const isMulti = dragState.spanW > 1 || dragState.spanH > 1;
      const targetCell = isMulti
        ? Engine.clampSpanAnchor(rawCell, dragState.spanW, dragState.spanH, geom.rows)
        : rawCell;
      dragState.dropCell = targetCell;
      if (indicator) {
        const coords = Engine.cellToCoords(targetCell, geom.rows);
        const indX = geom.localStartX + coords.col * geom.colWidth;
        const indY = geom.localStartY + coords.row * (geom.rowHeight + geom.rowGap);
        const indW = geom.colWidth * dragState.spanW;
        const indH = geom.rowHeight * dragState.spanH + (dragState.spanH - 1) * geom.rowGap;
        indicator.classList.toggle('is-large', isMulti);
        if (isMulti) {
          const spec = Engine.getFolderGridSpec(dragState.spanW, dragState.spanH);
          indicator.style.setProperty('--drop-span-h', String(dragState.spanH));
          indicator.style.setProperty('--drop-box-max-w', `${spec.maxBoxW}px`);
        }
        indicator.style.width = `${indW}px`;
        indicator.style.height = `${indH}px`;
        indicator.style.transform = `translate3d(${indX}px, ${indY}px, 0)`;
        indicator.classList.add('visible');
      }
    }

    scheduleDragPageTurn(x);
  }

  function scheduleDragFrame() {
    if (dragState.rafId) return;
    dragState.rafId = requestAnimationFrame(applyDragVisuals);
  }

  function scheduleSwipeFrame() {
    if (gestureState.rafId) return;
    gestureState.rafId = requestAnimationFrame(() => {
      gestureState.rafId = 0;
      if (!gestureState.swiping) return;
      const dx = gestureState.currentDx;
      const blockedEdge = (currentPage === 0 && dx > 0) || (currentPage === pageCount - 1 && dx < 0);
      updatePager(false, blockedEdge ? dx * 0.28 : dx);
    });
  }

  function handlePagesPointerMove(e) {
    if (gestureState.pointerId !== e.pointerId && !(dragState.active && dragState.pointerId === e.pointerId)) return;

    if (dragState.active && dragState.pointerId === e.pointerId) {
      e.preventDefault();
      if (!dragState.moved && Math.hypot(e.clientX - dragState.startX, e.clientY - dragState.startY) > 10) {
        dragState.moved = true;
      }
      dragState.lastX = e.clientX;
      dragState.lastY = e.clientY;
      scheduleDragFrame();
      return;
    }

    const dx = e.clientX - gestureState.startX;
    const dy = e.clientY - gestureState.startY;

    if (dragState.timer) {
      dragState.lastX = e.clientX;
      dragState.lastY = e.clientY;
      if (Math.hypot(dx, dy) > 12) clearLongPressTimer();
    }

    const now = performance.now();
    gestureState.samples.push({ x: e.clientX, t: now });
    while (gestureState.samples.length > 2 && now - gestureState.samples[0].t > 95) {
      gestureState.samples.shift();
    }

    if (!gestureState.swiping) {
      if (Math.abs(dx) < 10 || Math.abs(dx) <= Math.abs(dy) * 1.15) return;
      gestureState.swiping = true;
      try { document.getElementById('appPages').setPointerCapture(e.pointerId); } catch (_) {}
    }

    gestureState.currentDx = dx;
    e.preventDefault();
    scheduleSwipeFrame();
  }

  function scheduleDragPageTurn(x) {
    if (pageCount < 2 || !dragState.geom) return;
    const margin = 42;
    const width = dragState.geom.viewportWidth;
    let target = null;
    if (x < margin && currentPage > 0) target = currentPage - 1;
    if (x > width - margin && currentPage < pageCount - 1) target = currentPage + 1;
    if (target == null) {
      clearEdgeTurnTimer();
      return;
    }
    if (dragState.edgeTarget === target) return;
    clearEdgeTurnTimer();
    dragState.edgeTarget = target;
    dragState.edgeTimer = setTimeout(() => {
      if (!dragState.active) return;
      setCurrentPage(target, true, 220);
      clearEdgeTurnTimer();
      scheduleDragFrame();
    }, 450);
  }

  function handlePagesPointerUp(e) {
    if (gestureState.pointerId !== e.pointerId && !(dragState.active && dragState.pointerId === e.pointerId)) return;
    const pages = document.getElementById('appPages');
    clearLongPressTimer();

    if (dragState.active) {
      endHomeDrag(true);
      resetGesture(e.pointerId, pages);
      e.preventDefault();
      return;
    }

    if (gestureState.swiping) {
      if (gestureState.rafId) {
        cancelAnimationFrame(gestureState.rafId);
        gestureState.rafId = 0;
      }
      const dx = e.clientX - gestureState.startX;
      const pageWidth = gestureState.pageWidth || pages.clientWidth || window.innerWidth;
      const distThreshold = Math.min(96, pageWidth * 0.22);

      let vx = 0;
      if (gestureState.samples.length >= 2) {
        const first = gestureState.samples[0];
        const last = gestureState.samples[gestureState.samples.length - 1];
        const dt = last.t - first.t;
        if (dt > 8) vx = (last.x - first.x) / dt;
      }

      let targetPage = currentPage;
      const sameDir = (vx === 0) || ((vx < 0) === (dx < 0));
      if (Math.abs(dx) > distThreshold || (sameDir && Math.abs(vx) > 0.35 && Math.abs(dx) > 22)) {
        targetPage = currentPage + (dx < 0 ? 1 : -1);
      }
      targetPage = Math.max(0, Math.min(pageCount - 1, targetPage));

      const remaining = targetPage !== currentPage ? Math.max(0, pageWidth - Math.abs(dx)) : Math.abs(dx);
      const durationMs = clampNumber(Math.round(remaining / Math.max(0.8, Math.abs(vx))), 180, 280);
      setCurrentPage(targetPage, true, durationMs);
      suppressClicksUntil = Date.now() + 120;
      e.preventDefault();
    }
    resetGesture(e.pointerId, pages);
  }

  function resetGesture(pointerId, pages) {
    if (gestureState.rafId) {
      cancelAnimationFrame(gestureState.rafId);
      gestureState.rafId = 0;
    }
    gestureState.pointerId = null;
    gestureState.swiping = false;
    gestureState.samples = [];
    try { pages?.releasePointerCapture(pointerId); } catch (_) {}
  }

  function endHomeDrag(save) {
    const wasActive = dragState.active;
    const wasMoved = dragState.moved;
    const itemKey = dragState.itemKey;
    const extractFolderId = dragState.extractFromFolderId;
    const dropCell = dragState.dropCell;
    const dropMode = dragState.dropMode;
    const mergeTargetKey = dragState.mergeTargetKey;

    clearLongPressTimer();
    clearEdgeTurnTimer();
    if (dragState.rafId) {
      cancelAnimationFrame(dragState.rafId);
      dragState.rafId = 0;
    }
    if (dragState.originEl) {
      dragState.originEl.classList.remove('is-drag-origin');
      dragState.originEl = null;
    }
    clearMergeTargetHighlight();
    if (dropIndicatorEl) dropIndicatorEl.classList.remove('visible');
    dragState.ghost?.remove();

    dragState.active = false;
    dragState.itemKey = null;
    dragState.extractFromFolderId = null;
    dragState.spanW = 1;
    dragState.spanH = 1;
    dragState.moved = false;
    dragState.pointerId = null;
    dragState.sourceCell = null;
    dragState.dropCell = null;
    dragState.dropMode = 'move';
    dragState.mergeTargetKey = null;
    dragState.ghost = null;
    dragState.geom = null;
    dragState.occupancy = null;

    document.getElementById('appPages')?.classList.remove('dragging');

    if (save && wasActive && itemKey && !extractFolderId && Engine.isFolderKey(itemKey) && !wasMoved) {
      quickMenuFolderId = Engine.folderIdFromKey(itemKey);
      suppressClicksUntil = Date.now() + 120;
      renderGrid();
      return;
    }

    if (save && wasActive && itemKey) {
      const rows = currentRows || getRowsPerPage();
      const gridIds = getGridAppIds();
      let toastMsg = '图标位置已保存';

      if (extractFolderId) {
        if (dropMode === 'merge-into' && mergeTargetKey) {
          const destFolderId = Engine.folderIdFromKey(mergeTargetKey);
          if (destFolderId && destFolderId !== extractFolderId) {
            homeState = Engine.addAppToFolder(homeState, destFolderId, itemKey, gridIds, rows);
            toastMsg = '已移入文件夹';
          }
        } else {
          homeState = Engine.removeAppFromFolder(homeState, extractFolderId, itemKey, dropCell, gridIds, rows);
          toastMsg = homeState.folders[extractFolderId] ? '已移出文件夹' : '文件夹已解散';
        }
      } else if (dropMode === 'merge-create' && mergeTargetKey) {
        homeState = Engine.createFolderFromApps(homeState, mergeTargetKey, itemKey, gridIds, rows);
        toastMsg = '已新建文件夹';
      } else if (dropMode === 'merge-into' && mergeTargetKey) {
        const folderId = Engine.folderIdFromKey(mergeTargetKey);
        if (folderId) {
          homeState = Engine.addAppToFolder(homeState, folderId, itemKey, gridIds, rows);
          toastMsg = '已放入文件夹';
        }
      } else if (Number.isInteger(dropCell)) {
        homeState = Engine.moveItemToCell(homeState, itemKey, dropCell, gridIds, rows);
      }

      layoutRevision += 1;
      saveLayout();
      suppressClicksUntil = Date.now() + 120;
      config.showToast(toastMsg);
    }

    renderGrid();
  }

  /* ── Expanded Folder Modal ── */

  function openFolderModal(folderId) {
    const folder = homeState.folders[folderId];
    if (!folder) return;
    quickMenuFolderId = null;
    if (resizingFolderId) {
      resizingFolderId = null;
      renderGrid();
    }
    openFolderId = folderId;
    pickerOpen = false;
    pickerSelectedIds = new Set(folder.apps);
    renderFolderModal();
    const overlay = document.getElementById('folderOverlay');
    if (overlay) overlay.classList.add('show');
  }

  function closeFolderModal(skipNameCommit = false) {
    if (!skipNameCommit && openFolderId && homeState.folders[openFolderId]) {
      const nameInput = document.getElementById('folderNameInput');
      if (nameInput && nameInput.value.trim() !== homeState.folders[openFolderId].name) {
        commitFolderRename(nameInput.value);
      }
    }
    openFolderId = null;
    pickerOpen = false;
    const overlay = document.getElementById('folderOverlay');
    if (overlay) overlay.classList.remove('show');
  }

  function commitFolderRename(rawName) {
    if (!openFolderId || !homeState.folders[openFolderId]) return;
    const nextState = Engine.renameFolder(homeState, openFolderId, rawName);
    if (!Engine.sameHomeState(homeState, nextState)) {
      homeState = nextState;
      layoutRevision += 1;
      saveLayout();
      renderGrid();
    }
    const nameInput = document.getElementById('folderNameInput');
    if (nameInput && homeState.folders[openFolderId]) {
      nameInput.value = homeState.folders[openFolderId].name;
    }
  }

  function renderFolderModal() {
    const folder = openFolderId ? homeState.folders[openFolderId] : null;
    if (!folder) return;

    const nameInput = document.getElementById('folderNameInput');
    const sizePresetsEl = document.getElementById('folderSizePresets');
    const addBtn = document.getElementById('folderAddBtn');
    const modalBody = document.getElementById('folderModalBody');
    const modalGrid = document.getElementById('folderModalGrid');
    const pickerPanel = document.getElementById('folderPickerPanel');
    const pickerList = document.getElementById('folderPickerList');

    if (nameInput && document.activeElement !== nameInput) {
      nameInput.value = folder.name;
    }
    if (sizePresetsEl) {
      const rows = currentRows || getRowsPerPage();
      const curSpan = Engine.getFolderSpan(folder, rows);
      const presets = [
        { w: 1, h: 1, label: '1×1' },
        { w: 2, h: 2, label: '2×2' },
        { w: 3, h: 2, label: '3×2' },
        { w: 4, h: 2, label: '4×2' },
      ];
      if (rows >= 3) {
        presets.push(
          { w: 2, h: 3, label: '2×3' },
          { w: 3, h: 3, label: '3×3' },
          { w: 4, h: 3, label: '4×3' },
        );
      }
      sizePresetsEl.innerHTML = presets.map((p) => {
        const active = curSpan.w === p.w && curSpan.h === p.h;
        return `<button type="button" class="folder-size-chip ${active ? 'active' : ''}" data-preset-w="${p.w}" data-preset-h="${p.h}">${p.label}</button>`;
      }).join('');
    }
    if (addBtn) {
      addBtn.textContent = pickerOpen ? '取消添加' : '+ 添加';
    }
    if (modalBody) {
      modalBody.classList.toggle('picking', pickerOpen);
    }
    if (pickerPanel) {
      pickerPanel.classList.toggle('show', pickerOpen);
    }

    if (modalGrid) {
      const apps = folder.apps.map(getAppById).filter(Boolean);
      modalGrid.innerHTML = apps.map((app, index) => {
        const disabled = !app.url;
        return `
          <button class="folder-modal-app ${disabled ? 'disabled' : ''}"
             type="button"
             data-modal-app-id="${escapeAttr(app.id)}"
             data-modal-index="${index}"
             data-url="${escapeAttr(app.url || '')}"
             aria-label="${escapeAttr(app.name)}">
            <div class="icon-img"><img src="${escapeAttr(app.icon)}" alt="${escapeAttr(app.name)}" draggable="false" decoding="async"></div>
            <span class="icon-label">${escapeHtml(app.name)}</span>
          </button>`;
      }).join('');
    }

    if (pickerOpen && pickerList) {
      // Eligible apps: apps already in this folder + loose apps on Home grid
      const inOtherFolders = new Set();
      Object.keys(homeState.folders).forEach((fid) => {
        if (fid === folder.id) return;
        homeState.folders[fid].apps.forEach((aid) => inOtherFolders.add(aid));
      });
      const eligible = getGridApps().filter((app) => !inOtherFolders.has(app.id));
      pickerList.innerHTML = eligible.map((app) => {
        const selected = pickerSelectedIds.has(app.id);
        return `
          <button class="folder-picker-item ${selected ? 'selected' : ''}"
             type="button"
             data-picker-app-id="${escapeAttr(app.id)}">
            <span class="folder-picker-check">${selected ? '✓' : ''}</span>
            <img src="${escapeAttr(app.icon)}" alt="${escapeAttr(app.name)}" draggable="false" decoding="async">
            <span>${escapeHtml(app.name)}</span>
          </button>`;
      }).join('');
    }
  }

  function handleFolderPresetSelect(w, h) {
    if (!openFolderId || !homeState.folders[openFolderId]) return;
    const rows = currentRows || getRowsPerPage();
    homeState = Engine.setFolderSpan(homeState, openFolderId, w, h, getGridAppIds(), rows);
    layoutRevision += 1;
    saveLayout();
    const anchor = homeState.positions[Engine.folderKey(openFolderId)];
    if (Number.isInteger(anchor)) {
      currentPage = Engine.cellToCoords(anchor, rows).page;
    }
    renderGrid();
    renderFolderModal();
    const actual = Engine.getFolderSpan(homeState.folders[openFolderId], rows);
    config.showToast(actual.w === 1 && actual.h === 1 ? '已切换为小文件夹' : `已切换为 ${actual.w}×${actual.h} 大文件夹`);
  }

  function applyResizeStep() {
    resizeDragState.rafId = 0;
    if (!resizeDragState.active || !resizeDragState.geom) return;
    const folderId = resizeDragState.folderId;
    if (!homeState.folders[folderId]) return;

    const geom = resizeDragState.geom;
    const rows = currentRows || getRowsPerPage();
    const rawW = (resizeDragState.lastX - resizeDragState.anchorLeft) / geom.colWidth;
    const rawH = (resizeDragState.lastY - resizeDragState.anchorTop) / (geom.rowHeight + geom.rowGap);
    const snapped = Engine.snapResizeSpan(rawW, rawH, rows);

    if (snapped.w !== resizeDragState.currentW || snapped.h !== resizeDragState.currentH) {
      homeState = Engine.setFolderSpan(homeState, folderId, snapped.w, snapped.h, getGridAppIds(), rows);
      resizeDragState.currentW = snapped.w;
      resizeDragState.currentH = snapped.h;
      const newAnchor = homeState.positions[Engine.folderKey(folderId)];
      if (Number.isInteger(newAnchor)) {
        const coords = Engine.cellToCoords(newAnchor, rows);
        resizeDragState.anchorLeft = geom.startX + coords.col * geom.colWidth;
        resizeDragState.anchorTop = geom.startY + coords.row * (geom.rowHeight + geom.rowGap);
      }
      layoutRevision += 1;
      saveLayout();
      renderGrid();
    }
  }

  function scheduleResizeFrame() {
    if (resizeDragState.rafId) return;
    resizeDragState.rafId = requestAnimationFrame(applyResizeStep);
  }

  function handleFolderPickerDone() {
    if (!openFolderId || !homeState.folders[openFolderId]) return;
    const folder = homeState.folders[openFolderId];
    const preserved = folder.apps.filter((id) => pickerSelectedIds.has(id));
    const added = Array.from(pickerSelectedIds).filter((id) => !preserved.includes(id));
    const nextApps = preserved.concat(added);

    homeState = Engine.setFolderApps(homeState, openFolderId, nextApps, getGridAppIds(), currentRows || getRowsPerPage());
    layoutRevision += 1;
    saveLayout();
    renderGrid();

    if (!homeState.folders[openFolderId]) {
      closeFolderModal(true);
      config.showToast('文件夹已自动解散');
      return;
    }
    pickerOpen = false;
    renderFolderModal();
    config.showToast('文件夹应用已更新');
  }

  /* ── Expanded Folder Modal Drag (Reorder & Extract to Home Grid) ── */

  function clearModalLongPressTimer() {
    clearTimeout(modalDragState.timer);
    modalDragState.timer = null;
  }

  function handleFolderGridPointerDown(e) {
    if (e.button != null && e.button !== 0) return;
    if (!openFolderId || pickerOpen) return;
    const itemBtn = e.target.closest('.folder-modal-app');
    if (!itemBtn) return;

    const appId = itemBtn.dataset.modalAppId;
    const appIndex = Number(itemBtn.dataset.modalIndex);
    if (!appId || !Number.isInteger(appIndex)) return;

    modalDragState.pointerId = e.pointerId;
    modalDragState.folderId = openFolderId;
    modalDragState.appId = appId;
    modalDragState.appIndex = appIndex;
    modalDragState.targetIndex = appIndex;
    modalDragState.startX = e.clientX;
    modalDragState.startY = e.clientY;
    modalDragState.lastX = e.clientX;
    modalDragState.lastY = e.clientY;

    clearModalLongPressTimer();
    modalDragState.timer = setTimeout(() => {
      startModalAppDrag(itemBtn, appId, appIndex, modalDragState.lastX, modalDragState.lastY, e.pointerId);
    }, 300);
  }

  function startModalAppDrag(originEl, appId, appIndex, x, y, pointerId) {
    if (modalDragState.pointerId !== pointerId || !openFolderId) return;
    const card = document.getElementById('folderModalCard');
    const grid = document.getElementById('folderModalGrid');
    if (!card || !grid) return;

    const rect = originEl.getBoundingClientRect();
    const ghost = createDragGhostFromElement(originEl, rect.width, rect.height);
    setGhostPosition(ghost, x, y, 1.08);
    originEl.classList.add('is-drag-origin');

    modalDragState.active = true;
    modalDragState.originEl = originEl;
    modalDragState.ghost = ghost;
    modalDragState.cardRect = card.getBoundingClientRect();
    modalDragState.slotRects = Array.from(grid.querySelectorAll('.folder-modal-app')).map((el) => ({
      index: Number(el.dataset.modalIndex),
      rect: el.getBoundingClientRect(),
    }));
    suppressClicksUntil = Date.now() + 500;
  }

  function handleWindowPointerMove(e) {
    if (resizeDragState.active && resizeDragState.pointerId === e.pointerId) {
      e.preventDefault();
      resizeDragState.lastX = e.clientX;
      resizeDragState.lastY = e.clientY;
      scheduleResizeFrame();
      return;
    }
    if (dragState.active && dragState.pointerId === e.pointerId && dragState.extractFromFolderId) {
      e.preventDefault();
      dragState.lastX = e.clientX;
      dragState.lastY = e.clientY;
      scheduleDragFrame();
      return;
    }
    if (!modalDragState.active && !modalDragState.timer) return;
    if (modalDragState.pointerId !== e.pointerId) return;

    if (!modalDragState.active) {
      modalDragState.lastX = e.clientX;
      modalDragState.lastY = e.clientY;
      if (Math.hypot(e.clientX - modalDragState.startX, e.clientY - modalDragState.startY) > 12) {
        clearModalLongPressTimer();
      }
      return;
    }

    e.preventDefault();
    modalDragState.lastX = e.clientX;
    modalDragState.lastY = e.clientY;
    setGhostPosition(modalDragState.ghost, e.clientX, e.clientY, 1.08);

    // Check if dragged outside modal card -> transition seamlessly into Home grid drag
    const cr = modalDragState.cardRect;
    if (cr && (
      e.clientX < cr.left ||
      e.clientX > cr.right ||
      e.clientY < cr.top ||
      e.clientY > cr.bottom
    )) {
      transitionModalDragToHomeGrid(e);
      return;
    }

    // Reorder hover target inside modal
    for (let i = 0; i < modalDragState.slotRects.length; i += 1) {
      const slot = modalDragState.slotRects[i];
      if (
        e.clientX >= slot.rect.left && e.clientX <= slot.rect.right &&
        e.clientY >= slot.rect.top && e.clientY <= slot.rect.bottom
      ) {
        if (slot.index !== modalDragState.targetIndex) {
          modalDragState.targetIndex = slot.index;
          homeState = Engine.reorderFolderApps(homeState, modalDragState.folderId, modalDragState.appIndex, slot.index);
          modalDragState.appIndex = slot.index;
          renderFolderModal();
          const newOrigin = document.querySelector(`#folderModalGrid [data-modal-app-id="${CSS.escape(modalDragState.appId)}"]`);
          if (newOrigin) {
            newOrigin.classList.add('is-drag-origin');
            modalDragState.originEl = newOrigin;
          }
        }
        break;
      }
    }
  }

  function transitionModalDragToHomeGrid(e) {
    const folderId = modalDragState.folderId;
    const appId = modalDragState.appId;
    const ghost = modalDragState.ghost;
    const pointerId = modalDragState.pointerId;

    // Clean up modal drag state without destroying ghost
    clearModalLongPressTimer();
    if (modalDragState.originEl) {
      modalDragState.originEl.classList.remove('is-drag-origin');
      modalDragState.originEl = null;
    }
    modalDragState.active = false;
    modalDragState.folderId = null;
    modalDragState.appId = null;
    modalDragState.pointerId = null;
    modalDragState.ghost = null;
    modalDragState.cardRect = null;
    modalDragState.slotRects = [];

    closeFolderModal(true);

    // Hand off directly to Home grid dragState
    const pages = document.getElementById('appPages');
    const geom = cachePageGeometry();
    const occupancy = Engine.buildOccupancyMap(homeState, geom.rows);

    dragState.active = true;
    dragState.itemKey = appId;
    dragState.extractFromFolderId = folderId;
    dragState.spanW = 1;
    dragState.spanH = 1;
    dragState.moved = true;
    dragState.pointerId = pointerId;
    dragState.originEl = null;
    dragState.ghost = ghost;
    dragState.geom = geom;
    dragState.occupancy = occupancy;
    dragState.sourceCell = null;
    dragState.dropCell = null;
    dragState.dropMode = 'move';
    dragState.mergeTargetKey = null;
    dragState.mergeTargetEl = null;
    dragState.lastX = e.clientX;
    dragState.lastY = e.clientY;
    gestureState.pointerId = pointerId;
    suppressClicksUntil = Date.now() + 500;

    try { pages?.setPointerCapture(pointerId); } catch (_) {}
    pages?.classList.add('dragging');
    applyDragVisuals();
    config.showToast('拖到桌面空格，松手移出文件夹');
  }

  function finishModalDrag(save) {
    const wasActive = modalDragState.active;
    const folderId = modalDragState.folderId;
    clearModalLongPressTimer();
    if (modalDragState.originEl) {
      modalDragState.originEl.classList.remove('is-drag-origin');
      modalDragState.originEl = null;
    }
    modalDragState.ghost?.remove();
    modalDragState.active = false;
    modalDragState.folderId = null;
    modalDragState.appId = null;
    modalDragState.pointerId = null;
    modalDragState.ghost = null;
    modalDragState.cardRect = null;
    modalDragState.slotRects = [];

    if (save && wasActive && folderId && homeState.folders[folderId]) {
      layoutRevision += 1;
      saveLayout();
      renderGrid();
      renderFolderModal();
      suppressClicksUntil = Date.now() + 120;
    }
  }

  function handleWindowPointerUp(e) {
    if (resizeDragState.active && resizeDragState.pointerId === e.pointerId) {
      e.preventDefault();
      resizeDragState.lastX = e.clientX;
      resizeDragState.lastY = e.clientY;
      if (resizeDragState.rafId) {
        cancelAnimationFrame(resizeDragState.rafId);
        resizeDragState.rafId = 0;
      }
      applyResizeStep();
      const changed = resizeDragState.currentW !== resizeDragState.initialW || resizeDragState.currentH !== resizeDragState.initialH;
      const finalW = resizeDragState.currentW;
      const finalH = resizeDragState.currentH;
      resizeDragState.active = false;
      resizeDragState.folderId = null;
      resizeDragState.pointerId = null;
      resizeDragState.geom = null;
      suppressClicksUntil = Date.now() + 120;
      if (changed) {
        config.showToast(finalW === 1 && finalH === 1 ? '已收起为小文件夹' : `文件夹已调整为 ${finalW}×${finalH}`);
      }
      return;
    }
    if (dragState.active && dragState.pointerId === e.pointerId && dragState.extractFromFolderId) {
      endHomeDrag(true);
      resetGesture(e.pointerId, document.getElementById('appPages'));
      e.preventDefault();
      return;
    }
    if (modalDragState.pointerId !== e.pointerId) return;
    clearModalLongPressTimer();
    if (modalDragState.active) {
      finishModalDrag(true);
    } else {
      modalDragState.pointerId = null;
    }
  }

  function init(options) {
    config = {
      apps: Array.isArray(options?.apps) ? options.apps : [],
      openApp: typeof options?.openApp === 'function' ? options.openApp : function () {},
      showToast: typeof options?.showToast === 'function' ? options.showToast : function () {},
    };

    const pagesEl = document.getElementById('appPages');
    if (pagesEl) {
      pagesEl.style.setProperty('--home-row-height', `${PAGE_ROW_HEIGHT}px`);
      pagesEl.style.setProperty('--home-row-gap', `${PAGE_ROW_GAP}px`);
    }

    loadLayout();
    renderDock();
    renderGrid();
    syncLayoutFromServer();

    if (pagesEl) {
      pagesEl.addEventListener('pointerdown', handlePagesPointerDown);
      pagesEl.addEventListener('pointermove', handlePagesPointerMove);
      pagesEl.addEventListener('pointerup', handlePagesPointerUp);
      pagesEl.addEventListener('pointercancel', (e) => {
        if (dragState.active) endHomeDrag(false);
        resetGesture(e.pointerId, pagesEl);
      });
      pagesEl.addEventListener('contextmenu', (e) => e.preventDefault());
      pagesEl.addEventListener('click', handleAppClick);
      pagesEl.addEventListener('keydown', handleAppKeydown);

      let lastResizeRows = currentRows;
      new ResizeObserver(() => {
        const nextRows = getRowsPerPage();
        const nextWidth = pagesEl.clientWidth || window.innerWidth;
        if (nextRows !== lastResizeRows) {
          lastResizeRows = nextRows;
          renderGrid();
        } else if (nextWidth !== cachedPageWidth) {
          cachedPageWidth = nextWidth;
          updatePager(false);
        }
      }).observe(pagesEl);
    }

    const dockEl = document.getElementById('dock');
    if (dockEl) {
      dockEl.addEventListener('click', handleAppClick);
      dockEl.addEventListener('keydown', handleAppKeydown);
    }

    const dotsEl = document.getElementById('pageDots');
    if (dotsEl) {
      dotsEl.addEventListener('click', (e) => {
        const dot = e.target.closest('.page-dot');
        if (dot) setCurrentPage(Number(dot.dataset.page), true);
      });
    }

    const folderOverlay = document.getElementById('folderOverlay');
    if (folderOverlay) {
      folderOverlay.addEventListener('contextmenu', (e) => e.preventDefault());
      folderOverlay.addEventListener('click', (e) => {
        if (e.target.id === 'folderOverlay') closeFolderModal();
      });
    }

    const folderNameInput = document.getElementById('folderNameInput');
    if (folderNameInput) {
      folderNameInput.addEventListener('blur', () => commitFolderRename(folderNameInput.value));
      folderNameInput.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') {
          e.preventDefault();
          commitFolderRename(folderNameInput.value);
          folderNameInput.blur();
        }
      });
    }

    document.getElementById('folderSizePresets')?.addEventListener('click', (e) => {
      const chip = e.target.closest('[data-preset-w]');
      if (!chip) return;
      handleFolderPresetSelect(Number(chip.dataset.presetW), Number(chip.dataset.presetH));
    });
    document.getElementById('folderResizeModeBtn')?.addEventListener('click', () => {
      if (!openFolderId || !homeState.folders[openFolderId]) return;
      const fid = openFolderId;
      closeFolderModal();
      enterFolderResizeMode(fid);
    });
    document.getElementById('folderAddBtn')?.addEventListener('click', () => {
      if (!openFolderId || !homeState.folders[openFolderId]) return;
      pickerOpen = !pickerOpen;
      if (pickerOpen) pickerSelectedIds = new Set(homeState.folders[openFolderId].apps);
      renderFolderModal();
    });
    document.getElementById('folderPickerDoneBtn')?.addEventListener('click', handleFolderPickerDone);

    const folderPickerList = document.getElementById('folderPickerList');
    if (folderPickerList) {
      folderPickerList.addEventListener('click', (e) => {
        const item = e.target.closest('[data-picker-app-id]');
        if (!item) return;
        const appId = item.dataset.pickerAppId;
        if (pickerSelectedIds.has(appId)) pickerSelectedIds.delete(appId);
        else pickerSelectedIds.add(appId);
        renderFolderModal();
      });
    }

    const folderModalGrid = document.getElementById('folderModalGrid');
    if (folderModalGrid) {
      folderModalGrid.addEventListener('pointerdown', handleFolderGridPointerDown);
      folderModalGrid.addEventListener('click', (e) => {
        if (Date.now() < suppressClicksUntil) {
          e.preventDefault();
          return;
        }
        const btn = e.target.closest('.folder-modal-app');
        if (!btn) return;
        const app = getAppById(btn.dataset.modalAppId);
        if (!app) return;
        if (app.url) {
          closeFolderModal();
          config.openApp(app.url);
        } else {
          config.showToast(`${app.name} — 还在做哦！😏`);
        }
      });
    }

    window.addEventListener('pointermove', handleWindowPointerMove);
    window.addEventListener('pointerup', handleWindowPointerUp);
    window.addEventListener('pointercancel', (e) => {
      if (resizeDragState.active && resizeDragState.pointerId === e.pointerId) {
        if (resizeDragState.rafId) cancelAnimationFrame(resizeDragState.rafId);
        resizeDragState.active = false;
        resizeDragState.folderId = null;
        resizeDragState.pointerId = null;
        resizeDragState.geom = null;
      }
      if (modalDragState.pointerId === e.pointerId) finishModalDrag(false);
    });

    document.addEventListener('click', (e) => {
      if (resizingFolderId && !e.target.closest(`.folder-card[data-folder-id="${CSS.escape(resizingFolderId)}"]`) && !e.target.closest('#folderResizeModeBtn')) {
        exitFolderResizeMode();
      } else if (quickMenuFolderId && !e.target.closest('.folder-quick-bar') && Date.now() >= suppressClicksUntil) {
        quickMenuFolderId = null;
        renderGrid();
      }
    });

    window.addEventListener('focus', requestLayoutSync);
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden) requestLayoutSync();
    });
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') {
        if (openFolderId) closeFolderModal();
        else if (resizingFolderId || quickMenuFolderId) exitFolderResizeMode();
      }
    });
  }

  window.HomeLauncher = {
    init,
    renderGrid,
    setCurrentPage,
    openFolderModal,
    closeFolderModal,
    enterFolderResizeMode,
    exitFolderResizeMode,
    getState: () => JSON.parse(JSON.stringify(homeState)),
  };
})();

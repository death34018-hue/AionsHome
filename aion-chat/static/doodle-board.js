(() => {
  'use strict';

  const BOARD_W = 900;
  const BOARD_H = 1200;

  const {
    clampView,
    getPinchMetrics,
    computePinchView,
    computeWheelZoom,
    shouldDiscardStrokeOnMultiTouch,
    strokeMinStepForScale,
  } = window.DoodleBoardViewport;

  const HAND_FONTS = {
    user: '"STKaiti", "KaiTi", "FangSong", "Segoe Print", cursive, sans-serif',
    aion: '"STFangsong", "FangSong", "KaiTi", "Georgia", serif',
    connor: '"YouYuan", "KaiTi", "Comic Sans MS", cursive, sans-serif',
  };

  const PIXEL_STUDIO_PALETTE = [
    { key: 'B', color: '#382c26' },
    { key: 'R', color: '#ef5350' },
    { key: 'O', color: '#ff9f43' },
    { key: 'Y', color: '#ffd166' },
    { key: 'G', color: '#58b368' },
    { key: 'C', color: '#48dbfb' },
    { key: 'U', color: '#5b7bb4' },
    { key: 'P', color: '#ff8fa3' },
    { key: 'V', color: '#a675f5' },
    { key: 'W', color: '#fff9f0' },
    { key: 'K', color: '#8d5b4c' },
  ];

  const state = {
    board: null,
    themes: {},
    actors: { user: '你', aion: 'Aion', connor: 'Connor' },
    magnets: [],
    wallCount: 0,
    mode: 'draw',
    brush: 'wobbly',
    strokeColor: '#3d312a',
    strokeWidth: 7,
    eraserWidth: 24,
    selectedItemId: null,
    editingNoteItemId: null,
    pendingNotePos: null,
    noteStyle: 'sticky',
    notePaper: '#fff3b8',
    drawingStroke: null,
    strokeMeta: null,
    dragState: null,
    pinchState: null,
    panState: null,
    pendingTap: null,
    multiTouchLock: false,
    view: { scale: 1, tx: 0, ty: 0 },
    animatingItems: new Map(),
    animRaf: null,
    summoning: false,
    studioGrid: Array.from({ length: 16 }, () => Array(16).fill('.')),
    studioBrushKey: 'R',
    studioPainting: false,
    ws: null,
  };

  const canvasSlot = document.getElementById('canvasSlot');
  const boardFrame = document.getElementById('boardFrame');
  const zoomHud = document.getElementById('zoomHud');
  const zoomPercentLabel = document.getElementById('zoomPercentLabel');
  const canvas = document.getElementById('doodleCanvas');
  const ctx = canvas.getContext('2d');
  const strokeCanvas = document.createElement('canvas');
  strokeCanvas.width = BOARD_W;
  strokeCanvas.height = BOARD_H;
  const strokeCtx = strokeCanvas.getContext('2d');

  function getFrameBaseSize() {
    return {
      width: boardFrame?.offsetWidth || canvas.offsetWidth || 1,
      height: boardFrame?.offsetHeight || canvas.offsetHeight || 1,
    };
  }

  function applyViewTransform() {
    if (!canvasSlot || !boardFrame) return;
    const base = getFrameBaseSize();
    state.view = clampView(state.view, {
      slotWidth: canvasSlot.clientWidth,
      slotHeight: canvasSlot.clientHeight,
      frameWidth: base.width,
      frameHeight: base.height,
    });
    const isZoomed = state.view.scale > 1.01;
    boardFrame.style.transform = state.view.scale <= 1.001
      ? ''
      : `translate(${state.view.tx}px, ${state.view.ty}px) scale(${state.view.scale})`;
    if (zoomHud) zoomHud.classList.toggle('hidden', !isZoomed);
    if (zoomPercentLabel) zoomPercentLabel.textContent = `${Math.round(state.view.scale * 100)}%`;
  }

  function resetViewport() {
    state.view = { scale: 1, tx: 0, ty: 0 };
    applyViewTransform();
  }

  function fitBoardFrame() {
    if (!canvasSlot) return;
    const availW = Math.max(120, canvasSlot.clientWidth - 20);
    const availH = Math.max(160, canvasSlot.clientHeight - 20);
    let targetW = availW;
    let targetH = Math.round((targetW * BOARD_H) / BOARD_W);
    if (targetH > availH) {
      targetH = availH;
      targetW = Math.round((targetH * BOARD_W) / BOARD_H);
    }
    canvas.style.width = `${targetW}px`;
    canvas.style.height = `${targetH}px`;
    applyViewTransform();
  }

  function showToast(msg) {
    const el = document.getElementById('doodleToast');
    el.textContent = msg;
    el.classList.remove('hidden');
    clearTimeout(showToast._timer);
    showToast._timer = setTimeout(() => el.classList.add('hidden'), 2400);
  }

  async function apiJson(url, options = {}) {
    const res = await fetch(url, {
      headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
      ...options,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      throw new Error(data.detail || `请求失败 (${res.status})`);
    }
    return data;
  }

  function mulberry32(seed) {
    let a = (seed >>> 0) || 1;
    return () => {
      a = (a + 0x6d2b79f5) | 0;
      let t = Math.imul(a ^ (a >>> 15), 1 | a);
      t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  function wobblyPoints(points, wobble, seed, closed) {
    if (!Array.isArray(points) || points.length < 2) return points || [];
    const pts = points.map(p => [Number(p[0]), Number(p[1])]);
    if (closed && (pts[0][0] !== pts[pts.length - 1][0] || pts[0][1] !== pts[pts.length - 1][1])) {
      pts.push(pts[0]);
    }
    if (!wobble || wobble <= 0.01) return pts;
    const rng = mulberry32(seed || 1);
    const out = [];
    const amp = Math.min(6.0, wobble * 2.2);
    for (let i = 0; i < pts.length - 1; i++) {
      const [x0, y0] = pts[i];
      const [x1, y1] = pts[i + 1];
      const dist = Math.hypot(x1 - x0, y1 - y0);
      const steps = Math.max(1, Math.min(14, Math.floor(dist / 22) + 1));
      for (let s = 0; s < steps; s++) {
        const t = s / steps;
        let px = x0 + (x1 - x0) * t;
        let py = y0 + (y1 - y0) * t;
        if (!(i === 0 && s === 0)) {
          px += (rng() - 0.5) * 2 * amp;
          py += (rng() - 0.5) * 2 * amp;
        }
        out.push([px, py]);
      }
    }
    out.push(pts[pts.length - 1]);
    return out;
  }

  function drawBoardSurface(themeKey) {
    const palette = {
      'cream-fridge': { bg: '#fdf7ee', accent: '#f1dec8' },
      'warm-cork': { bg: '#dfba8c', accent: '#c89b66' },
      'linen-note': { bg: '#f8f4ea', accent: '#e3dccd' },
      'chalk-green': { bg: '#2b4238', accent: '#3b594c' },
    }[themeKey] || { bg: '#fdf7ee', accent: '#f1dec8' };

    ctx.fillStyle = palette.bg;
    ctx.fillRect(0, 0, BOARD_W, BOARD_H);

    if (themeKey === 'linen-note') {
      ctx.save();
      ctx.strokeStyle = 'rgba(182, 169, 146, 0.36)';
      ctx.lineWidth = 1;
      for (let x = 36; x < BOARD_W; x += 36) {
        ctx.beginPath();
        ctx.moveTo(x, 0);
        ctx.lineTo(x, BOARD_H);
        ctx.stroke();
      }
      for (let y = 36; y < BOARD_H; y += 36) {
        ctx.beginPath();
        ctx.moveTo(0, y);
        ctx.lineTo(BOARD_W, y);
        ctx.stroke();
      }
      ctx.restore();
    } else if (themeKey === 'warm-cork') {
      ctx.save();
      const rng = mulberry32(20261129);
      for (let i = 0; i < 380; i++) {
        const cx = rng() * BOARD_W;
        const cy = rng() * BOARD_H;
        const r = 1.2 + rng() * 2.5;
        ctx.fillStyle = rng() > 0.45 ? 'rgba(156, 114, 68, 0.17)' : 'rgba(244, 214, 174, 0.16)';
        ctx.beginPath();
        ctx.arc(cx, cy, r, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.restore();
    } else if (themeKey === 'chalk-green') {
      ctx.save();
      const rng = mulberry32(88421);
      ctx.fillStyle = 'rgba(255, 255, 255, 0.035)';
      for (let i = 0; i < 70; i++) {
        ctx.beginPath();
        ctx.ellipse(rng() * BOARD_W, rng() * BOARD_H, 18 + rng() * 60, 10 + rng() * 35, 0, 0, Math.PI * 2);
        ctx.fill();
      }
      ctx.restore();
    } else {
      ctx.save();
      ctx.fillStyle = 'rgba(255, 255, 255, 0.48)';
      ctx.fillRect(0, 0, 18, BOARD_H);
      ctx.strokeStyle = 'rgba(222, 200, 175, 0.6)';
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.moveTo(18, 0);
      ctx.lineTo(18, BOARD_H);
      ctx.stroke();
      ctx.restore();
    }
  }

  function drawStrokeItem(targetCtx, payload, progress = 1) {
    const rawPts = payload.points || [];
    if (rawPts.length < 2) return;
    const brush = payload.brush || 'marker';
    const isEraser = brush === 'eraser';
    const wobble = isEraser ? 0 : Number(payload.wobble || 0);
    const seed = Number(payload.seed || 1);
    const width = Number(payload.width || 6);
    const color = payload.color || '#3d312a';
    const closed = isEraser ? false : Boolean(payload.closed);
    const fill = isEraser ? '' : (payload.fill || '');

    const fullPts = wobblyPoints(rawPts, wobble, seed, closed);
    const limit = progress >= 1 ? fullPts.length : Math.max(2, Math.floor(fullPts.length * progress));
    const pts = fullPts.slice(0, limit);

    targetCtx.save();
    targetCtx.lineCap = 'round';
    targetCtx.lineJoin = 'round';
    if (isEraser) {
      targetCtx.globalCompositeOperation = 'destination-out';
      targetCtx.globalAlpha = 1;
    } else {
      targetCtx.globalCompositeOperation = 'source-over';
      targetCtx.globalAlpha = brush === 'highlighter' ? 0.42 : (brush === 'crayon' || brush === 'pencil' ? 0.86 : 0.98);
    }

    if (closed && fill && progress >= 0.95 && pts.length >= 3) {
      targetCtx.beginPath();
      targetCtx.moveTo(pts[0][0], pts[0][1]);
      for (let i = 1; i < pts.length; i++) targetCtx.lineTo(pts[i][0], pts[i][1]);
      targetCtx.closePath();
      targetCtx.fillStyle = fill;
      targetCtx.save();
      targetCtx.globalAlpha = 0.65;
      targetCtx.fill();
      targetCtx.restore();
    }

    targetCtx.beginPath();
    targetCtx.moveTo(pts[0][0], pts[0][1]);
    for (let i = 1; i < pts.length; i++) targetCtx.lineTo(pts[i][0], pts[i][1]);
    targetCtx.strokeStyle = isEraser ? '#000000' : color;
    targetCtx.lineWidth = width;
    targetCtx.stroke();

    if (!isEraser && (brush === 'wobbly' || brush === 'crayon') && wobble > 0.2) {
      const pts2 = wobblyPoints(rawPts, Math.max(0.5, wobble * 0.75), seed + 7919, closed).slice(0, limit);
      if (pts2.length >= 2) {
        targetCtx.beginPath();
        targetCtx.moveTo(pts2[0][0], pts2[0][1]);
        for (let i = 1; i < pts2.length; i++) targetCtx.lineTo(pts2[i][0], pts2[i][1]);
        targetCtx.globalAlpha = 0.4;
        targetCtx.lineWidth = Math.max(1, width * 0.5);
        targetCtx.stroke();
      }
    }
    targetCtx.restore();
  }

  function renderMagnetToOffscreen(payload) {
    const size = Number(payload.size || 16);
    const scale = Number(payload.scale || 6);
    const grid = payload.grid || [];
    const palette = payload.palette || {};
    const pad = 8;
    const total = size * scale + pad * 2;
    const off = document.createElement('canvas');
    off.width = total;
    off.height = total;
    const octx = off.getContext('2d');
    octx.imageSmoothingEnabled = false;

    octx.fillStyle = 'rgba(255, 255, 255, 0.94)';
    for (let r = 0; r < size; r++) {
      const row = grid[r] || '';
      for (let c = 0; c < size; c++) {
        const ch = row[c] || '.';
        if (ch === '.' || !palette[ch]) continue;
        octx.fillRect(pad + c * scale - 3, pad + r * scale - 3, scale + 6, scale + 6);
      }
    }
    for (let r = 0; r < size; r++) {
      const row = grid[r] || '';
      for (let c = 0; c < size; c++) {
        const ch = row[c] || '.';
        if (ch === '.' || !palette[ch]) continue;
        octx.fillStyle = palette[ch];
        octx.fillRect(pad + c * scale, pad + r * scale, scale, scale);
      }
    }
    return off;
  }

  function drawPixelMagnetItem(item, isSelected) {
    const payload = item.payload || {};
    const off = renderMagnetToOffscreen(payload);
    const cx = Number(payload.x || BOARD_W / 2);
    const cy = Number(payload.y || BOARD_H / 2);
    const rot = (Number(payload.rotation || 0) * Math.PI) / 180;

    ctx.save();
    ctx.translate(cx, cy);
    ctx.rotate(rot);
    ctx.shadowColor = 'rgba(42, 28, 20, 0.24)';
    ctx.shadowBlur = 10;
    ctx.shadowOffsetX = 3;
    ctx.shadowOffsetY = 5;
    ctx.drawImage(off, -off.width / 2, -off.height / 2);
    ctx.shadowColor = 'transparent';

    if (isSelected) {
      ctx.strokeStyle = '#ef7d57';
      ctx.lineWidth = 3;
      ctx.setLineDash([8, 5]);
      ctx.strokeRect(-off.width / 2 - 4, -off.height / 2 - 4, off.width + 8, off.height + 8);
    }
    ctx.restore();
    return { w: off.width, h: off.height };
  }

  function wrapNoteLines(text, fontSpec, maxWidth) {
    ctx.save();
    ctx.font = fontSpec;
    const lines = [];
    for (const para of String(text || '').split('\n')) {
      if (!para) {
        lines.push('');
        continue;
      }
      let cur = '';
      for (const ch of para) {
        const cand = cur + ch;
        if (ctx.measureText(cand).width > maxWidth && cur) {
          lines.push(cur);
          cur = ch;
        } else {
          cur = cand;
        }
      }
      if (cur) lines.push(cur);
    }
    ctx.restore();
    return lines.length ? lines : [''];
  }

  function drawRoundRect(x, y, w, h, r) {
    ctx.beginPath();
    ctx.moveTo(x + r, y);
    ctx.arcTo(x + w, y, x + w, y + h, r);
    ctx.arcTo(x + w, y + h, x, y + h, r);
    ctx.arcTo(x, y + h, x, y, r);
    ctx.arcTo(x, y, x + w, y, r);
    ctx.closePath();
  }

  function measureNoteBox(payload) {
    const fontSize = Math.min(22, Number(payload.font_size || 18));
    const fontFamily = HAND_FONTS[payload.font_style] || HAND_FONTS.user;
    const fontSpec = `${fontSize}px ${fontFamily}`;
    const maxWidth = Math.min(185, Number(payload.max_width || 165));
    const lines = wrapNoteLines(payload.text || '', fontSpec, maxWidth);
    const style = payload.style || 'sticky';

    ctx.save();
    ctx.font = fontSpec;
    let maxW = 40;
    for (const line of lines) {
      maxW = Math.max(maxW, ctx.measureText(line || ' ').width);
    }
    ctx.restore();

    const padX = style === 'ink' ? 8 : 12;
    const padY = style === 'ink' ? 6 : 10;
    const lineH = fontSize + 6;
    const w = Math.max(72, Math.ceil(maxW + padX * 2));
    const h = Math.max(40, Math.ceil(lines.length * lineH + padY * 2));
    return { w, h, padX, padY, lineH, lines, fontSpec };
  }

  function drawNoteItem(item, isSelected) {
    const payload = item.payload || {};
    const style = payload.style || 'sticky';
    const box = measureNoteBox(payload);
    const cx = Number(payload.x || BOARD_W / 2);
    const cy = Number(payload.y || BOARD_H / 2);
    const rot = (Number(payload.rotation || 0) * Math.PI) / 180;

    ctx.save();
    ctx.translate(cx, cy);
    ctx.rotate(rot);

    const bx = -box.w / 2;
    const by = -box.h / 2;

    if (style === 'sticky' || style === 'tape') {
      ctx.save();
      ctx.shadowColor = 'rgba(42, 28, 20, 0.16)';
      ctx.shadowBlur = 8;
      ctx.shadowOffsetX = 2;
      ctx.shadowOffsetY = 4;
      drawRoundRect(bx, by, box.w, box.h, style === 'sticky' ? 8 : 5);
      ctx.fillStyle = payload.paper_color || '#fff3b8';
      ctx.fill();
      ctx.restore();

      drawRoundRect(bx, by, box.w, box.h, style === 'sticky' ? 8 : 5);
      ctx.strokeStyle = 'rgba(155, 130, 102, 0.45)';
      ctx.lineWidth = 1.2;
      ctx.stroke();

      if (style === 'sticky') {
        const tapeW = Math.min(52, Math.max(30, box.w / 3));
        ctx.fillStyle = 'rgba(246, 224, 186, 0.78)';
        ctx.fillRect(-tapeW / 2, by - 6, tapeW, 12);
      }
    }

    ctx.font = box.fontSpec;
    ctx.fillStyle = payload.ink_color || '#3d312a';
    ctx.textBaseline = 'top';
    let ty = by + box.padY;
    for (const line of box.lines) {
      ctx.fillText(line, bx + box.padX, ty);
      ty += box.lineH;
    }

    if (isSelected) {
      ctx.strokeStyle = '#ef7d57';
      ctx.lineWidth = 3;
      ctx.setLineDash([8, 5]);
      ctx.strokeRect(bx - 5, by - 5, box.w + 10, box.h + 10);
    }
    ctx.restore();
    return { w: box.w, h: box.h };
  }

  function renderCanvas() {
    if (!state.board) return;
    drawBoardSurface(state.board.theme || 'cream-fridge');
    const items = state.board.items || [];
    const now = performance.now();
    let keepAnimating = false;

    strokeCtx.clearRect(0, 0, BOARD_W, BOARD_H);
    for (const item of items) {
      if (item.kind !== 'stroke') continue;
      let progress = 1;
      const animStart = state.animatingItems.get(item.id);
      if (animStart !== undefined) {
        progress = Math.min(1, (now - animStart) / 480);
        if (progress < 1) keepAnimating = true;
        else state.animatingItems.delete(item.id);
      }
      drawStrokeItem(strokeCtx, item.payload, progress);
    }
    if (state.drawingStroke) {
      drawStrokeItem(strokeCtx, state.drawingStroke, 1);
    }
    ctx.drawImage(strokeCanvas, 0, 0);

    for (const item of items) {
      const isSelected = item.id === state.selectedItemId && state.mode === 'move';
      if (item.kind === 'pixel_magnet') {
        drawPixelMagnetItem(item, isSelected);
      } else if (item.kind === 'note') {
        drawNoteItem(item, isSelected);
      }
    }

    if (keepAnimating) {
      state.animRaf = requestAnimationFrame(renderCanvas);
    } else {
      state.animRaf = null;
    }
  }

  function triggerAnimation(itemIds) {
    const start = performance.now();
    itemIds.forEach((id, idx) => state.animatingItems.set(id, start + idx * 90));
    if (!state.animRaf) state.animRaf = requestAnimationFrame(renderCanvas);
  }

  function canvasPoint(evt) {
    const rect = canvas.getBoundingClientRect();
    const x = ((evt.clientX - rect.left) / rect.width) * BOARD_W;
    const y = ((evt.clientY - rect.top) / rect.height) * BOARD_H;
    return [Math.max(0, Math.min(BOARD_W, Math.round(x * 10) / 10)), Math.max(0, Math.min(BOARD_H, Math.round(y * 10) / 10))];
  }

  function hitTestItem(px, py) {
    const items = state.board?.items || [];
    for (let i = items.length - 1; i >= 0; i--) {
      const item = items[i];
      if (item.kind !== 'pixel_magnet' && item.kind !== 'note') continue;
      const p = item.payload || {};
      const cx = Number(p.x || 0);
      const cy = Number(p.y || 0);
      let w = 110;
      let h = 110;
      if (item.kind === 'pixel_magnet') {
        const s = Number(p.size || 16) * Number(p.scale || 6) + 16;
        w = s;
        h = s;
      } else {
        const box = measureNoteBox(p);
        w = box.w;
        h = box.h;
      }
      const halfW = item.kind === 'note' ? Math.max(w / 2 + 18, 56) : (w / 2 + 14);
      const halfH = item.kind === 'note' ? Math.max(h / 2 + 18, 44) : (h / 2 + 14);
      if (Math.abs(px - cx) <= halfW && Math.abs(py - cy) <= halfH) {
        return item;
      }
    }
    return null;
  }

  function updateSelectionUI() {
    const bar = document.getElementById('selectionBar');
    const item = (state.board?.items || []).find(it => it.id === state.selectedItemId);
    if (!item || state.mode !== 'move') {
      bar.classList.add('hidden');
      return;
    }
    bar.classList.remove('hidden');
    document.getElementById('selectionLabel').textContent =
      item.kind === 'pixel_magnet' ? (item.payload?.title || '像素磁贴') : '手写便签';
    document.getElementById('selEditBtn').classList.toggle('hidden', item.kind !== 'note');
  }

  function updateBrushPreview() {
    const dot = document.getElementById('toolColorDot');
    const preview = document.getElementById('thicknessPreview');
    const slider = document.getElementById('strokeWidthRange');
    const isErase = state.mode === 'erase';
    const currentWidth = isErase ? state.eraserWidth : state.strokeWidth;
    if (slider && Number(slider.value) !== currentWidth) slider.value = String(currentWidth);
    dot.style.background = state.strokeColor;
    preview.style.background = isErase ? '#d8cec4' : state.strokeColor;
    const px = Math.max(4, Math.min(26, currentWidth));
    preview.style.width = `${px}px`;
    preview.style.height = `${px}px`;
  }

  function updateUndoRedoButtons() {
    const undoBtn = document.getElementById('undoBtn');
    const redoBtn = document.getElementById('redoBtn');
    if (undoBtn) undoBtn.disabled = !(state.board?.items?.length > 0);
    if (redoBtn) redoBtn.disabled = !(state.board?.redo_count > 0);
  }

  function renderMagnetQuickStrip() {
    const strip = document.getElementById('magnetQuickStrip');
    strip.innerHTML = '';
    for (const mag of state.magnets) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'magnet-chip';
      const iconCanvas = renderMagnetToOffscreen({ ...mag, scale: 2 });
      iconCanvas.style.width = '28px';
      iconCanvas.style.height = '28px';
      btn.appendChild(iconCanvas);
      const label = document.createElement('span');
      label.textContent = mag.title || '磁贴';
      btn.appendChild(label);
      btn.addEventListener('click', async () => {
        await placeMagnetOnBoard(mag);
        closeDrawer();
      });
      strip.appendChild(btn);
    }
  }

  function escapeHtml(value) {
    return String(value ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;');
  }

  function renderCommentAndActivity() {
    const activity = state.board?.activity || [];
    const badgeEl = document.getElementById('commentBadge');
    const textEl = document.getElementById('commentText');
    const listEl = document.getElementById('activityList');

    badgeEl.className = 'comment-badge';
    if (!activity.length) {
      badgeEl.textContent = '留言';
      textEl.textContent = '画几笔吧，随时都可以喊我和 Connor 来看～';
      listEl.innerHTML = '<div class="activity-row">还没有涂鸦记录，快画第一笔吧。</div>';
      return;
    }

    const withComment = activity.find(a => (a.comment || '').trim());
    const target = withComment || activity[0];
    const actorName = state.actors[target.actor] || state.actors.user;
    if (target.actor === 'aion') badgeEl.classList.add('actor-aion');
    if (target.actor === 'connor') badgeEl.classList.add('actor-connor');

    if ((target.comment || '').trim()) {
      badgeEl.textContent = actorName;
      textEl.textContent = target.comment;
    } else {
      badgeEl.textContent = '动态';
      textEl.textContent = target.summary;
    }

    listEl.innerHTML = activity.map(act => {
      const dateStr = new Date((act.created_at || 0) * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
      return `<div class="activity-row">
        <div><strong>${escapeHtml(act.summary)}</strong> · <span style="color:var(--muted)">${dateStr}</span></div>
        ${act.comment ? `<div class="activity-quote">「${escapeHtml(act.comment)}」</div>` : ''}
      </div>`;
    }).join('');
  }

  function applyStatePayload(payload, { animateNew = false, prevIds = null } = {}) {
    const prevBoardId = state.board?.id;
    if (payload.themes) state.themes = payload.themes;
    if (payload.actors) state.actors = payload.actors;
    if (payload.magnets) state.magnets = payload.magnets;
    if (typeof payload.wall_count === 'number') state.wallCount = payload.wall_count;
    if (payload.board) state.board = payload.board;
    if (payload.board && prevBoardId && payload.board.id !== prevBoardId) {
      resetViewport();
    }

    document.getElementById('boardTitleInput').value = state.board?.title || '今日冰箱门';
    document.getElementById('wallCountBadge').textContent = String(state.wallCount);
    document.getElementById('summonAionBtn').textContent = `喊 ${state.actors.aion} 画`;
    document.getElementById('summonConnorBtn').textContent = `喊 ${state.actors.connor} 画`;

    const currentTheme = state.board?.theme || 'cream-fridge';
    document.querySelectorAll('#themeCardGrid .theme-card').forEach(btn => {
      btn.classList.toggle('active', btn.dataset.themeKey === currentTheme);
    });

    renderMagnetQuickStrip();
    renderCommentAndActivity();
    updateSelectionUI();
    updateBrushPreview();
    updateUndoRedoButtons();
    fitBoardFrame();

    if (animateNew && prevIds && state.board?.items) {
      const addedIds = state.board.items.filter(it => !prevIds.has(it.id) && it.kind === 'stroke').map(it => it.id);
      if (addedIds.length) triggerAnimation(addedIds);
    }
    renderCanvas();
  }

  async function refreshState({ animateNew = false } = {}) {
    const prevIds = new Set((state.board?.items || []).map(it => it.id));
    const data = await apiJson('/api/doodle-board/state');
    applyStatePayload(data, { animateNew, prevIds });
  }

  async function placeMagnetOnBoard(mag, pos = null) {
    if (!state.board) return;
    const x = pos ? pos[0] : 220 + Math.random() * 460;
    const y = pos ? pos[1] : 220 + Math.random() * 720;
    const rotation = Math.round((Math.random() - 0.5) * 16);
    const data = await apiJson(`/api/doodle-board/boards/${state.board.id}/items`, {
      method: 'POST',
      body: JSON.stringify({
        kind: 'pixel_magnet',
        author: 'user',
        payload: {
          title: mag.title,
          size: mag.size || 16,
          palette: mag.palette,
          grid: mag.grid,
          x,
          y,
          scale: 6,
          rotation,
          magnet_style: 'fridge',
        },
      }),
    });
    state.board = data.board;
    state.selectedItemId = data.item.id;
    updateUndoRedoButtons();
    renderCanvas();
    showToast(`贴上了「${mag.title}」`);
  }

  function setMode(nextMode) {
    state.mode = nextMode;
    document.querySelectorAll('.main-tool-row .tool-btn[data-mode]').forEach(btn => {
      btn.classList.toggle('active', btn.dataset.mode === nextMode);
    });
    canvas.style.cursor = nextMode === 'move' ? 'grab' : ((nextMode === 'draw' || nextMode === 'erase') ? 'crosshair' : 'pointer');
    updateBrushPreview();
    updateSelectionUI();
    renderCanvas();
  }

  function openDrawer(sectionId = null) {
    document.getElementById('toolDrawerBackdrop').classList.remove('hidden');
    if (sectionId) {
      const el = document.getElementById(sectionId);
      if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  }

  function closeDrawer() {
    document.getElementById('toolDrawerBackdrop').classList.add('hidden');
  }

  function openModal(id) {
    document.getElementById(id).classList.remove('hidden');
  }

  function closeModal(id) {
    document.getElementById(id).classList.add('hidden');
  }

  function openNoteModal({ editItem = null, pos = null } = {}) {
    state.editingNoteItemId = editItem ? editItem.id : null;
    state.pendingNotePos = pos;
    document.getElementById('noteModalTitle').textContent = editItem ? '修改便签' : '贴一张手写便签';
    document.getElementById('noteConfirmBtn').textContent = editItem ? '保存修改' : '贴上画板';
    document.getElementById('noteTextInput').value = editItem ? (editItem.payload?.text || '') : '';
    state.noteStyle = editItem?.payload?.style || state.noteStyle || 'sticky';
    state.notePaper = editItem?.payload?.paper_color || state.notePaper || '#fff3b8';

    document.querySelectorAll('#noteStyleRow .choice-chip').forEach(el => {
      el.classList.toggle('active', el.dataset.noteStyle === state.noteStyle);
    });
    document.querySelectorAll('#notePaperRow .swatch').forEach(el => {
      el.classList.toggle('active', el.dataset.paper === state.notePaper);
    });
    openModal('noteModal');
    setTimeout(() => document.getElementById('noteTextInput').focus(), 60);
  }

  /* ── 像素磁贴工坊 ── */
  function initPixelStudio() {
    const gridEl = document.getElementById('pixelEditorGrid');
    const palEl = document.getElementById('pixelPaletteRow');

    gridEl.innerHTML = '';
    for (let r = 0; r < 16; r++) {
      for (let c = 0; c < 16; c++) {
        const cell = document.createElement('div');
        cell.className = 'pixel-cell';
        cell.dataset.r = String(r);
        cell.dataset.c = String(c);
        gridEl.appendChild(cell);
      }
    }

    palEl.innerHTML = '';
    PIXEL_STUDIO_PALETTE.forEach(entry => {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = `swatch ${entry.key === state.studioBrushKey ? 'active' : ''}`;
      btn.style.background = entry.color;
      btn.dataset.key = entry.key;
      btn.addEventListener('click', () => {
        state.studioBrushKey = entry.key;
        document.querySelectorAll('#pixelPaletteRow .swatch').forEach(s => s.classList.toggle('active', s.dataset.key === entry.key));
      });
      palEl.appendChild(btn);
    });

    function paintAtClient(clientX, clientY) {
      const el = document.elementFromPoint(clientX, clientY);
      if (!el || !el.classList.contains('pixel-cell')) return;
      const r = Number(el.dataset.r);
      const c = Number(el.dataset.c);
      state.studioGrid[r][c] = state.studioBrushKey;
      const found = PIXEL_STUDIO_PALETTE.find(p => p.key === state.studioBrushKey);
      el.style.background = found ? found.color : 'transparent';
    }

    gridEl.addEventListener('pointerdown', evt => {
      evt.preventDefault();
      state.studioPainting = true;
      paintAtClient(evt.clientX, evt.clientY);
    });
    window.addEventListener('pointermove', evt => {
      if (state.studioPainting) paintAtClient(evt.clientX, evt.clientY);
    });
    window.addEventListener('pointerup', () => { state.studioPainting = false; });

    document.getElementById('pixelEraserBtn').addEventListener('click', () => {
      state.studioBrushKey = '.';
      document.querySelectorAll('#pixelPaletteRow .swatch').forEach(s => s.classList.remove('active'));
    });

    document.getElementById('pixelClearBtn').addEventListener('click', () => {
      state.studioGrid = Array.from({ length: 16 }, () => Array(16).fill('.'));
      gridEl.querySelectorAll('.pixel-cell').forEach(cell => { cell.style.background = 'transparent'; });
    });

    document.getElementById('pixelSaveAndStickBtn').addEventListener('click', async () => {
      const title = document.getElementById('pixelTitleInput').value.trim() || '我的小磁贴';
      const rows = state.studioGrid.map(r => r.join(''));
      if (rows.every(r => /^\.+$/.test(r))) {
        showToast('先画几个像素点再保存哦');
        return;
      }
      const palette = {};
      PIXEL_STUDIO_PALETTE.forEach(p => { palette[p.key] = p.color; });
      try {
        const res = await apiJson('/api/doodle-board/magnets', {
          method: 'POST',
          body: JSON.stringify({ title, author: 'user', size: 16, palette, grid: rows }),
        });
        state.magnets = res.magnets;
        renderMagnetQuickStrip();
        await placeMagnetOnBoard(res.magnet);
        closeModal('pixelStudioModal');
      } catch (err) {
        showToast(err.message);
      }
    });
  }

  /* ── 纪念墙 ── */
  async function openMemoryWall() {
    openModal('wallModal');
    const gallery = document.getElementById('wallGallery');
    gallery.innerHTML = '<div style="padding:20px;color:var(--muted)">正在翻开纪念墙…</div>';
    try {
      const data = await apiJson('/api/doodle-board/wall');
      state.wallCount = data.total;
      document.getElementById('wallCountBadge').textContent = String(data.total);
      if (!data.boards.length) {
        gallery.innerHTML = '<div style="padding:20px;color:var(--muted)">纪念墙还是空的，画满一块就点右上角「存墙」收进来吧。</div>';
        return;
      }
      gallery.innerHTML = '';
      for (const b of data.boards) {
        const card = document.createElement('div');
        card.className = 'wall-card';
        const timeStr = b.archived_at ? new Date(b.archived_at * 1000).toLocaleDateString() : '';
        const byName = state.actors[b.archived_by] || state.actors.user;
        card.innerHTML = `
          <img class="wall-thumb" src="${escapeHtml(b.snapshot_url)}" alt="${escapeHtml(b.title)}">
          <div class="wall-info">
            <div class="wall-title">${escapeHtml(b.title)}</div>
            <div class="wall-meta">${escapeHtml(byName)} 存墙 · ${timeStr} · ${b.item_count} 个元素</div>
            ${b.archived_note ? `<div class="wall-note">「${escapeHtml(b.archived_note)}」</div>` : ''}
            <div class="wall-actions">
              <button type="button" data-restore="${escapeHtml(b.id)}">挂回画板</button>
              <button type="button" class="danger" data-del="${escapeHtml(b.id)}">删除</button>
            </div>
          </div>`;
        card.querySelector('[data-restore]').addEventListener('click', async () => {
          const res = await apiJson(`/api/doodle-board/wall/${b.id}/restore`, { method: 'POST' });
          applyStatePayload(res);
          closeModal('wallModal');
          showToast(`已挂回《${b.title}》`);
        });
        card.querySelector('[data-del]').addEventListener('click', async () => {
          if (!confirm(`确定要从纪念墙删掉《${b.title}》吗？`)) return;
          const res = await apiJson(`/api/doodle-board/wall/${b.id}`, { method: 'DELETE' });
          state.wallCount = res.wall_count;
          document.getElementById('wallCountBadge').textContent = String(res.wall_count);
          card.remove();
        });
        gallery.appendChild(card);
      }
    } catch (err) {
      gallery.innerHTML = `<div style="padding:20px;color:#c93b36">${escapeHtml(err.message)}</div>`;
    }
  }

  /* ── 召唤 AI 来画 ── */
  async function summon(target) {
    if (state.summoning || !state.board) return;
    state.summoning = true;
    const btns = document.querySelectorAll('.summon-btn');
    btns.forEach(b => { b.disabled = true; });
    const promptInput = document.getElementById('summonPromptInput');
    const prompt = promptInput.value.trim();
    const whoLabel = target === 'both' ? `${state.actors.aion} 和 ${state.actors.connor}` : state.actors[target];
    showToast(`正在喊 ${whoLabel} 过来看画板…`);

    try {
      const snapshotDataUrl = canvas.toDataURL('image/png');
      const prevIds = new Set((state.board?.items || []).map(it => it.id));
      const res = await apiJson('/api/doodle-board/summon', {
        method: 'POST',
        body: JSON.stringify({ target, prompt, canvas_data_url: snapshotDataUrl }),
      });
      promptInput.value = '';
      document.getElementById('summonPromptRow').classList.add('hidden');
      document.getElementById('togglePromptBtn').classList.remove('active');
      applyStatePayload(res, { animateNew: true, prevIds });

      if ((res.turns || []).some(t => t.opened_new_canvas)) {
        showToast('他们把旧画存进了纪念墙，并开了一张新画布！');
      }
    } catch (err) {
      showToast(err.message || '喊人失败了，稍后再试试');
    } finally {
      state.summoning = false;
      btns.forEach(b => { b.disabled = false; });
    }
  }

  async function commitStroke(stroke) {
    if (!stroke || !state.board) return;
    if (stroke.points.length < 2) {
      const [x, y] = stroke.points[0];
      stroke.points.push([Math.min(BOARD_W, x + 2), Math.min(BOARD_H, y + 2)]);
    }
    try {
      const res = await apiJson(`/api/doodle-board/boards/${state.board.id}/items`, {
        method: 'POST',
        body: JSON.stringify({ kind: 'stroke', author: 'user', payload: stroke }),
      });
      state.board = res.board;
      updateUndoRedoButtons();
      renderCanvas();
    } catch (err) {
      showToast(err.message);
      renderCanvas();
    }
  }

  /* ── 画布指针事件 ── */
  function bindCanvasEvents() {
    const activePointers = new Map();

    function beginPinch() {
      const pts = [...activePointers.values()];
      if (pts.length < 2) return;
      const { distance, mid } = getPinchMetrics(pts[0], pts[1], canvasSlot.getBoundingClientRect());
      state.pinchState = {
        scale: state.view.scale,
        tx: state.view.tx,
        ty: state.view.ty,
        startDist: distance,
        startMid: mid,
      };
    }

    function isPointInsideCanvas(clientX, clientY) {
      const rect = canvas.getBoundingClientRect();
      return clientX >= rect.left && clientX <= rect.right && clientY >= rect.top && clientY <= rect.bottom;
    }

    canvasSlot.addEventListener('pointerdown', evt => {
      if (!state.board) return;
      if (evt.pointerType === 'mouse' && evt.button !== 0) return;
      if (evt.target.closest('.selection-bar, .zoom-hud')) return;

      activePointers.set(evt.pointerId, { x: evt.clientX, y: evt.clientY });
      try {
        canvasSlot.setPointerCapture(evt.pointerId);
      } catch {}

      if (activePointers.size >= 2) {
        state.pendingTap = null;
        state.panState = null;
        state.multiTouchLock = true;

        if (state.drawingStroke) {
          const stroke = state.drawingStroke;
          const meta = state.strokeMeta;
          state.drawingStroke = null;
          state.strokeMeta = null;
          if (shouldDiscardStrokeOnMultiTouch(meta, performance.now())) {
            renderCanvas();
          } else {
            commitStroke(stroke);
          }
        }

        if (state.dragState) {
          state.dragState.item.payload.x = state.dragState.origX;
          state.dragState.item.payload.y = state.dragState.origY;
          state.dragState = null;
          renderCanvas();
        }

        beginPinch();
        return;
      }

      if (state.multiTouchLock) return;

      const onCanvas = evt.target === canvas || isPointInsideCanvas(evt.clientX, evt.clientY);
      const pt = canvasPoint(evt);

      if (state.mode === 'draw' || state.mode === 'erase') {
        if (!onCanvas) return;
        const isErase = state.mode === 'erase';
        state.drawingStroke = {
          points: [pt],
          color: state.strokeColor,
          width: isErase ? state.eraserWidth : state.strokeWidth,
          brush: isErase ? 'eraser' : state.brush,
          wobble: isErase ? 0 : (state.brush === 'wobbly' ? 1.15 : (state.brush === 'crayon' ? 0.55 : 0)),
          seed: Math.floor(Math.random() * 900000) + 1,
          closed: false,
          fill: '',
        };
        state.strokeMeta = {
          pointerId: evt.pointerId,
          startedAt: performance.now(),
          startClientX: evt.clientX,
          startClientY: evt.clientY,
          maxClientDist: 0,
        };
        renderCanvas();
        return;
      }

      if (state.mode === 'note') {
        if (!onCanvas) return;
        state.pendingTap = {
          pointerId: evt.pointerId,
          mode: 'note',
          startX: evt.clientX,
          startY: evt.clientY,
          pt,
        };
        return;
      }

      if (state.mode === 'magnet') {
        if (!onCanvas) return;
        state.pendingTap = {
          pointerId: evt.pointerId,
          mode: 'magnet',
          startX: evt.clientX,
          startY: evt.clientY,
        };
        return;
      }

      if (state.mode === 'move') {
        const hit = onCanvas ? hitTestItem(pt[0], pt[1]) : null;
        state.selectedItemId = hit ? hit.id : null;
        updateSelectionUI();
        renderCanvas();
        if (hit) {
          const origX = Number(hit.payload.x || pt[0]);
          const origY = Number(hit.payload.y || pt[1]);
          state.dragState = {
            pointerId: evt.pointerId,
            item: hit,
            origX,
            origY,
            offsetX: origX - pt[0],
            offsetY: origY - pt[1],
          };
        } else if (state.view.scale > 1.01) {
          state.panState = {
            pointerId: evt.pointerId,
            startX: evt.clientX,
            startY: evt.clientY,
            startTx: state.view.tx,
            startTy: state.view.ty,
          };
        }
      }
    });

    canvasSlot.addEventListener('pointermove', evt => {
      if (!activePointers.has(evt.pointerId)) return;
      activePointers.set(evt.pointerId, { x: evt.clientX, y: evt.clientY });

      if (activePointers.size >= 2 && state.pinchState) {
        state.view = computePinchView(
          state.pinchState,
          [...activePointers.values()].slice(0, 2),
          canvasSlot.getBoundingClientRect(),
          getFrameBaseSize()
        );
        applyViewTransform();
        return;
      }

      if (state.multiTouchLock) return;

      if (state.drawingStroke && state.strokeMeta?.pointerId === evt.pointerId) {
        const pt = canvasPoint(evt);
        state.strokeMeta.maxClientDist = Math.max(
          state.strokeMeta.maxClientDist,
          Math.hypot(evt.clientX - state.strokeMeta.startClientX, evt.clientY - state.strokeMeta.startClientY)
        );
        const pts = state.drawingStroke.points;
        const last = pts[pts.length - 1];
        const minStep = strokeMinStepForScale(state.view.scale);
        if (Math.hypot(pt[0] - last[0], pt[1] - last[1]) >= minStep) {
          pts.push(pt);
          renderCanvas();
        }
      } else if (state.dragState && state.dragState.pointerId === evt.pointerId) {
        const pt = canvasPoint(evt);
        state.dragState.item.payload.x = Math.max(48, Math.min(BOARD_W - 48, pt[0] + state.dragState.offsetX));
        state.dragState.item.payload.y = Math.max(48, Math.min(BOARD_H - 48, pt[1] + state.dragState.offsetY));
        renderCanvas();
      } else if (state.panState && state.panState.pointerId === evt.pointerId) {
        const base = getFrameBaseSize();
        state.view = clampView(
          {
            scale: state.view.scale,
            tx: state.panState.startTx + (evt.clientX - state.panState.startX),
            ty: state.panState.startTy + (evt.clientY - state.panState.startY),
          },
          {
            slotWidth: canvasSlot.clientWidth,
            slotHeight: canvasSlot.clientHeight,
            frameWidth: base.width,
            frameHeight: base.height,
          }
        );
        applyViewTransform();
      } else if (state.pendingTap && state.pendingTap.pointerId === evt.pointerId) {
        if (Math.hypot(evt.clientX - state.pendingTap.startX, evt.clientY - state.pendingTap.startY) > 14) {
          state.pendingTap = null;
        }
      }
    });

    async function finishPointer(evt) {
      if (!activePointers.has(evt.pointerId)) return;
      activePointers.delete(evt.pointerId);

      if (activePointers.size >= 2) {
        beginPinch();
        return;
      }
      if (activePointers.size === 1) {
        state.pinchState = null;
        return;
      }

      if (state.multiTouchLock) {
        state.multiTouchLock = false;
        state.pinchState = null;
        state.panState = null;
        state.pendingTap = null;
        return;
      }

      state.panState = null;

      if (state.pendingTap) {
        const tap = state.pendingTap;
        state.pendingTap = null;
        if (evt.type === 'pointerup') {
          if (tap.mode === 'note') openNoteModal({ pos: tap.pt });
          else if (tap.mode === 'magnet') openDrawer('drawerMagnetSection');
        }
      }

      if (state.drawingStroke) {
        const stroke = state.drawingStroke;
        const meta = state.strokeMeta;
        state.drawingStroke = null;
        state.strokeMeta = null;
        if (evt.type === 'pointerup' || !shouldDiscardStrokeOnMultiTouch(meta, performance.now())) {
          await commitStroke(stroke);
        } else {
          renderCanvas();
        }
      }

      if (state.dragState) {
        const moved = state.dragState.item;
        state.dragState = null;
        try {
          const res = await apiJson(`/api/doodle-board/boards/${state.board.id}/items/${moved.id}`, {
            method: 'PATCH',
            body: JSON.stringify({ payload: { x: moved.payload.x, y: moved.payload.y } }),
          });
          state.board = res.board;
          updateUndoRedoButtons();
          renderCanvas();
        } catch (err) {
          showToast(err.message);
        }
      }
    }

    canvasSlot.addEventListener('pointerup', finishPointer);
    canvasSlot.addEventListener('pointercancel', finishPointer);
    canvasSlot.addEventListener('lostpointercapture', finishPointer);

    canvasSlot.addEventListener('wheel', evt => {
      if (!state.board) return;
      if (evt.target.closest('.selection-bar, .zoom-hud')) return;
      evt.preventDefault();
      state.view = computeWheelZoom(state.view, evt, canvasSlot.getBoundingClientRect(), getFrameBaseSize());
      applyViewTransform();
    }, { passive: false });

    canvasSlot.addEventListener('gesturestart', evt => evt.preventDefault());
    canvasSlot.addEventListener('gesturechange', evt => evt.preventDefault());
  }

  /* ── WebSocket 实时同步 ── */
  function connectWs() {
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const dot = document.getElementById('wsStatusDot');
    let ws;
    try {
      ws = new WebSocket(`${proto}//${location.host}/ws`);
    } catch {
      return;
    }
    state.ws = ws;
    ws.addEventListener('open', () => dot.classList.add('connected'));
    ws.addEventListener('close', () => {
      dot.classList.remove('connected');
      setTimeout(connectWs, 3500);
    });
    ws.addEventListener('message', evt => {
      try {
        const msg = JSON.parse(evt.data);
        if (msg.type === 'doodle_board_updated' && !state.drawingStroke && !state.dragState && !state.pinchState && !state.panState) {
          refreshState({ animateNew: msg.data?.reason === 'ai_summon' });
        }
      } catch {}
    });
  }

  async function rotateSelected(delta) {
    const item = (state.board?.items || []).find(it => it.id === state.selectedItemId);
    if (!item || !state.board) return;
    const nextRot = Number(item.payload?.rotation || 0) + delta;
    const res = await apiJson(`/api/doodle-board/boards/${state.board.id}/items/${item.id}`, {
      method: 'PATCH',
      body: JSON.stringify({ payload: { rotation: nextRot } }),
    });
    state.board = res.board;
    renderCanvas();
  }

  /* ── 绑定控件 ── */
  function bindUi() {
    document.getElementById('backBtn').addEventListener('click', () => {
      if (typeof navigateSubPageBack === 'function') {
        navigateSubPageBack();
      } else if (window.parent !== window && typeof window.parent.openSubPage === 'function') {
        window.parent.openSubPage('/');
      } else {
        location.href = '/';
      }
    });

    const titleInput = document.getElementById('boardTitleInput');
    titleInput.addEventListener('change', async () => {
      if (!state.board) return;
      const data = await apiJson(`/api/doodle-board/boards/${state.board.id}`, {
        method: 'PATCH',
        body: JSON.stringify({ title: titleInput.value.trim() || '今日冰箱门' }),
      });
      applyStatePayload(data);
    });

    document.getElementById('togglePromptBtn').addEventListener('click', () => {
      const row = document.getElementById('summonPromptRow');
      const btn = document.getElementById('togglePromptBtn');
      const willShow = row.classList.contains('hidden');
      row.classList.toggle('hidden', !willShow);
      btn.classList.toggle('active', willShow);
      if (willShow) document.getElementById('summonPromptInput').focus();
    });

    document.getElementById('modeDrawBtn').addEventListener('click', () => {
      if (state.mode === 'draw') openDrawer('drawerBrushSection');
      else setMode('draw');
    });
    document.getElementById('modeEraseBtn').addEventListener('click', () => {
      if (state.mode === 'erase') openDrawer('drawerColorSection');
      else setMode('erase');
    });
    document.getElementById('modeMagnetBtn').addEventListener('click', () => {
      openDrawer('drawerMagnetSection');
    });
    document.getElementById('modeNoteBtn').addEventListener('click', () => {
      setMode('note');
      openNoteModal();
    });
    document.getElementById('modeMoveBtn').addEventListener('click', () => {
      setMode(state.mode === 'move' ? 'draw' : 'move');
    });
    document.getElementById('openDrawerBtn').addEventListener('click', () => openDrawer());
    document.getElementById('closeDrawerBtn').addEventListener('click', closeDrawer);
    document.getElementById('toolDrawerBackdrop').addEventListener('click', evt => {
      if (evt.target === evt.currentTarget) closeDrawer();
    });

    document.querySelectorAll('#themeCardGrid .theme-card').forEach(btn => {
      btn.addEventListener('click', async () => {
        if (!state.board) return;
        const data = await apiJson(`/api/doodle-board/boards/${state.board.id}`, {
          method: 'PATCH',
          body: JSON.stringify({ theme: btn.dataset.themeKey }),
        });
        applyStatePayload(data);
      });
    });

    document.querySelectorAll('.brush-chip').forEach(btn => {
      btn.addEventListener('click', () => {
        state.brush = btn.dataset.brush;
        document.querySelectorAll('.brush-chip').forEach(b => b.classList.toggle('active', b === btn));
        setMode('draw');
      });
    });

    document.querySelectorAll('#strokeColorSwatches .swatch').forEach(btn => {
      btn.addEventListener('click', () => {
        state.strokeColor = btn.dataset.color;
        document.querySelectorAll('#strokeColorSwatches .swatch').forEach(b => b.classList.toggle('active', b === btn));
        updateBrushPreview();
        setMode('draw');
      });
    });

    document.getElementById('customStrokeColor').addEventListener('input', evt => {
      state.strokeColor = evt.target.value;
      document.querySelectorAll('#strokeColorSwatches .swatch').forEach(b => b.classList.remove('active'));
      updateBrushPreview();
      setMode('draw');
    });

    document.getElementById('strokeWidthRange').addEventListener('input', evt => {
      const val = Number(evt.target.value) || 7;
      if (state.mode === 'erase') state.eraserWidth = Math.max(4, val);
      else state.strokeWidth = Math.min(28, val);
      updateBrushPreview();
    });

    document.getElementById('undoBtn').addEventListener('click', async () => {
      if (!state.board) return;
      const res = await apiJson(`/api/doodle-board/boards/${state.board.id}/undo`, {
        method: 'POST',
        body: JSON.stringify({}),
      });
      state.board = res.board;
      updateUndoRedoButtons();
      renderCanvas();
      if (res.removed) {
        showToast('已撤回，点「重做」可找回');
      }
    });

    document.getElementById('redoBtn').addEventListener('click', async () => {
      if (!state.board) return;
      const res = await apiJson(`/api/doodle-board/boards/${state.board.id}/redo`, {
        method: 'POST',
      });
      state.board = res.board;
      updateUndoRedoButtons();
      renderCanvas();
      if (res.restored) {
        showToast('已恢复刚撤回的内容');
      }
    });

    document.getElementById('clearBtn').addEventListener('click', async () => {
      if (!state.board) return;
      if (!confirm('确定要清空当前画布吗？（想留念的话可以先点右上角「存墙」哦）')) return;
      const res = await apiJson(`/api/doodle-board/boards/${state.board.id}/clear`, { method: 'POST' });
      state.board = res.board;
      state.selectedItemId = null;
      updateSelectionUI();
      updateUndoRedoButtons();
      renderCanvas();
      closeDrawer();
    });

    document.getElementById('openPixelStudioBtn').addEventListener('click', () => {
      closeDrawer();
      openModal('pixelStudioModal');
    });

    document.querySelectorAll('#noteStyleRow .choice-chip').forEach(btn => {
      btn.addEventListener('click', () => {
        state.noteStyle = btn.dataset.noteStyle;
        document.querySelectorAll('#noteStyleRow .choice-chip').forEach(b => b.classList.toggle('active', b === btn));
      });
    });
    document.querySelectorAll('#notePaperRow .swatch').forEach(btn => {
      btn.addEventListener('click', () => {
        state.notePaper = btn.dataset.paper;
        document.querySelectorAll('#notePaperRow .swatch').forEach(b => b.classList.toggle('active', b === btn));
      });
    });

    document.getElementById('noteConfirmBtn').addEventListener('click', async () => {
      const text = document.getElementById('noteTextInput').value.trim();
      if (!text) {
        showToast('写点内容再贴吧');
        return;
      }
      if (state.editingNoteItemId) {
        const res = await apiJson(`/api/doodle-board/boards/${state.board.id}/items/${state.editingNoteItemId}`, {
          method: 'PATCH',
          body: JSON.stringify({
            payload: { text, style: state.noteStyle, paper_color: state.notePaper },
          }),
        });
        state.board = res.board;
      } else {
        const pos = state.pendingNotePos || [220 + Math.random() * 460, 220 + Math.random() * 720];
        const res = await apiJson(`/api/doodle-board/boards/${state.board.id}/items`, {
          method: 'POST',
          body: JSON.stringify({
            kind: 'note',
            author: 'user',
            payload: {
              text,
              x: pos[0],
              y: pos[1],
              rotation: Math.round((Math.random() - 0.5) * 10),
              style: state.noteStyle,
              paper_color: state.notePaper,
              font_style: 'user',
              font_size: 18,
              max_width: 165,
            },
          }),
        });
        state.board = res.board;
        state.selectedItemId = res.item.id;
      }
      closeModal('noteModal');
      updateUndoRedoButtons();
      setMode('move');
    });

    document.getElementById('selRotateLeftBtn').addEventListener('click', () => rotateSelected(-8));
    document.getElementById('selRotateRightBtn').addEventListener('click', () => rotateSelected(8));
    document.getElementById('selEditBtn').addEventListener('click', () => {
      const item = (state.board?.items || []).find(it => it.id === state.selectedItemId);
      if (item && item.kind === 'note') openNoteModal({ editItem: item });
    });
    document.getElementById('selDeleteBtn').addEventListener('click', async () => {
      if (!state.selectedItemId || !state.board) return;
      const res = await apiJson(`/api/doodle-board/boards/${state.board.id}/items/${state.selectedItemId}`, {
        method: 'DELETE',
      });
      state.board = res.board;
      state.selectedItemId = null;
      updateSelectionUI();
      updateUndoRedoButtons();
      renderCanvas();
      showToast('已删掉，点「重做」可找回');
    });

    document.getElementById('archiveNewBtn').addEventListener('click', () => {
      document.getElementById('archiveTitleInput').value = state.board?.title || '今日冰箱门';
      document.getElementById('archiveNoteInput').value = '';
      document.getElementById('newBoardTitleInput').value = '新的涂鸦板';
      document.getElementById('newBoardThemeSelect').value = state.board?.theme || 'cream-fridge';
      openModal('archiveModal');
    });

    document.getElementById('confirmArchiveBtn').addEventListener('click', async () => {
      if (!state.board) return;
      try {
        const snapshotDataUrl = canvas.toDataURL('image/png');
        const res = await apiJson(`/api/doodle-board/boards/${state.board.id}/archive-and-new`, {
          method: 'POST',
          body: JSON.stringify({
            actor: 'user',
            archive_title: document.getElementById('archiveTitleInput').value.trim(),
            archive_note: document.getElementById('archiveNoteInput').value.trim(),
            new_title: document.getElementById('newBoardTitleInput').value.trim() || '新的涂鸦板',
            new_theme: document.getElementById('newBoardThemeSelect').value,
            snapshot_data_url: snapshotDataUrl,
          }),
        });
        applyStatePayload(res);
        closeModal('archiveModal');
        showToast('已存进纪念墙，换好新画布啦');
      } catch (err) {
        showToast(err.message);
      }
    });

    document.getElementById('wallBtn').addEventListener('click', openMemoryWall);
    document.getElementById('commentStrip').addEventListener('click', () => openModal('activityModal'));

    document.querySelectorAll('[data-close-modal]').forEach(btn => {
      btn.addEventListener('click', () => closeModal(btn.dataset.closeModal));
    });

    document.getElementById('summonAionBtn').addEventListener('click', () => summon('aion'));
    document.getElementById('summonConnorBtn').addEventListener('click', () => summon('connor'));
    document.getElementById('summonBothBtn').addEventListener('click', () => summon('both'));
    document.getElementById('zoomResetBtn')?.addEventListener('click', resetViewport);
  }

  initPixelStudio();
  bindCanvasEvents();
  bindUi();
  fitBoardFrame();
  if (typeof ResizeObserver === 'function') {
    new ResizeObserver(fitBoardFrame).observe(document.getElementById('canvasSlot'));
  }
  window.addEventListener('resize', fitBoardFrame);
  connectWs();
  refreshState().catch(err => showToast(err.message));
})();

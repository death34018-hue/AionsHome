(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) {
    module.exports = api;
  }
  root.HomeLayoutEngine = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  const PAGE_COLUMNS = 4;
  const MIN_FREE_PAGES = 3;
  const FOLDER_PREFIX = 'folder:';
  const MAX_FOLDER_NAME_LEN = 16;
  const LARGE_FOLDER_DIRECT_SLOTS = 9;
  const MAX_FOLDER_SPAN_W = 4;
  const MAX_FOLDER_SPAN_H = 3;
  const MAX_CELL_INDEX = 4095;

  const FOLDER_GRID_SPECS = {
    '2x2': { cols: 3, rows: 3, slots: 9, iconPx: 32, radiusPx: 8, maxBoxW: 156 },
    '3x2': { cols: 4, rows: 2, slots: 8, iconPx: 44, radiusPx: 12, maxBoxW: 252 },
    '4x2': { cols: 5, rows: 2, slots: 10, iconPx: 44, radiusPx: 12, maxBoxW: 348 },
    '2x3': { cols: 3, rows: 3, slots: 9, iconPx: 42, radiusPx: 11, maxBoxW: 166 },
    '3x3': { cols: 3, rows: 3, slots: 9, iconPx: 48, radiusPx: 13, maxBoxW: 252 },
    '4x3': { cols: 4, rows: 3, slots: 12, iconPx: 48, radiusPx: 13, maxBoxW: 348 },
  };

  function isFolderKey(key) {
    return typeof key === 'string' && key.startsWith(FOLDER_PREFIX) && key.length > FOLDER_PREFIX.length;
  }

  function folderKey(id) {
    return `${FOLDER_PREFIX}${id}`;
  }

  function folderIdFromKey(key) {
    return isFolderKey(key) ? key.slice(FOLDER_PREFIX.length) : null;
  }

  function sanitizeFolderName(name) {
    const trimmed = typeof name === 'string' ? name.trim() : '';
    return trimmed ? trimmed.slice(0, MAX_FOLDER_NAME_LEN) : '文件夹';
  }

  function extractLayoutPayload(payload) {
    if (!payload || typeof payload !== 'object') return null;
    if (payload.version !== 2 && payload.version !== 3) return null;
    if (!payload.positions || typeof payload.positions !== 'object') return null;
    const folders = payload.version === 3 && payload.folders && typeof payload.folders === 'object'
      ? payload.folders
      : {};
    return {
      version: 3,
      positions: payload.positions,
      folders,
    };
  }

  function normalizeRows(rows) {
    const n = Number(rows);
    if (!Number.isFinite(n) || n < 2) return 2;
    return Math.min(6, Math.floor(n));
  }

  function getFolderGridSpec(spanW, spanH) {
    const key = `${spanW}x${spanH}`;
    return FOLDER_GRID_SPECS[key] || FOLDER_GRID_SPECS['2x2'];
  }

  function normalizeFolderSpan(size, rawW, rawH, rows) {
    const maxH = Math.min(MAX_FOLDER_SPAN_H, normalizeRows(rows));
    const wNum = Number(rawW);
    const hNum = Number(rawH);
    const isMultiBySpan = (Number.isFinite(wNum) && wNum >= 2) || (Number.isFinite(hNum) && hNum >= 2);
    if (size !== 'large' && !isMultiBySpan) {
      return { size: 'small', spanW: 1, spanH: 1 };
    }
    const spanW = Number.isFinite(wNum) && wNum >= 2
      ? Math.max(2, Math.min(PAGE_COLUMNS, Math.round(wNum)))
      : 2;
    const spanH = Number.isFinite(hNum) && hNum >= 2
      ? Math.max(2, Math.min(maxH, Math.round(hNum)))
      : 2;
    return { size: 'large', spanW, spanH };
  }

  function getFolderSpan(folder, rows) {
    const norm = normalizeFolderSpan(folder?.size, folder?.spanW, folder?.spanH, rows);
    return { w: norm.spanW, h: norm.spanH };
  }

  function snapResizeSpan(rawW, rawH, rows) {
    const maxH = Math.min(MAX_FOLDER_SPAN_H, normalizeRows(rows));
    const w = Math.max(1, Math.min(PAGE_COLUMNS, Math.round(Number(rawW) || 1)));
    const h = Math.max(1, Math.min(maxH, Math.round(Number(rawH) || 1)));
    if (w <= 1 && h <= 1) {
      return { w: 1, h: 1 };
    }
    return { w: Math.max(2, w), h: Math.max(2, h) };
  }

  function parseSpanArg(spanOrIsLarge) {
    if (typeof spanOrIsLarge === 'boolean') {
      return spanOrIsLarge ? { w: 2, h: 2 } : { w: 1, h: 1 };
    }
    if (spanOrIsLarge && typeof spanOrIsLarge === 'object') {
      const w = Math.max(1, Math.min(PAGE_COLUMNS, Math.floor(Number(spanOrIsLarge.w) || 1)));
      const h = Math.max(1, Math.min(MAX_FOLDER_SPAN_H, Math.floor(Number(spanOrIsLarge.h) || 1)));
      return { w, h };
    }
    return { w: 1, h: 1 };
  }

  function cellToCoords(cell, rows) {
    const safeRows = normalizeRows(rows);
    const capacity = PAGE_COLUMNS * safeRows;
    const safeCell = Math.max(0, Math.floor(Number(cell) || 0));
    const page = Math.floor(safeCell / capacity);
    const offset = safeCell % capacity;
    const row = Math.floor(offset / PAGE_COLUMNS);
    const col = offset % PAGE_COLUMNS;
    return { page, row, col };
  }

  function coordsToCell(page, row, col, rows) {
    const safeRows = normalizeRows(rows);
    const capacity = PAGE_COLUMNS * safeRows;
    return Math.max(0, page) * capacity + Math.max(0, row) * PAGE_COLUMNS + Math.max(0, col);
  }

  function clampSpanAnchor(cell, spanW, spanH, rows) {
    const safeRows = normalizeRows(rows);
    const w = Math.max(1, Math.min(PAGE_COLUMNS, Math.floor(Number(spanW) || 1)));
    const h = Math.max(1, Math.min(safeRows, Math.floor(Number(spanH) || 1)));
    const { page, row, col } = cellToCoords(cell, safeRows);
    const clampedCol = Math.max(0, Math.min(PAGE_COLUMNS - w, col));
    const clampedRow = Math.max(0, Math.min(safeRows - h, row));
    return coordsToCell(page, clampedRow, clampedCol, safeRows);
  }

  function clampLargeAnchor(cell, rows) {
    return clampSpanAnchor(cell, 2, 2, rows);
  }

  function getFootprintCells(cell, spanOrIsLarge, rows) {
    const safeRows = normalizeRows(rows);
    const safeCell = Math.floor(Number(cell));
    if (!Number.isInteger(safeCell) || safeCell < 0 || safeCell > MAX_CELL_INDEX) {
      return [];
    }
    const { w, h } = parseSpanArg(spanOrIsLarge);
    if (w === 1 && h === 1) {
      return [safeCell];
    }
    const { row, col } = cellToCoords(safeCell, safeRows);
    if (col > PAGE_COLUMNS - w || row > safeRows - h) {
      return [];
    }
    const cells = [];
    for (let dr = 0; dr < h; dr += 1) {
      for (let dc = 0; dc < w; dc += 1) {
        cells.push(safeCell + dr * PAGE_COLUMNS + dc);
      }
    }
    return cells;
  }

  function isFootprintFree(usedCells, cells) {
    if (!cells || !cells.length) return false;
    for (let i = 0; i < cells.length; i += 1) {
      if (usedCells.has(cells[i])) return false;
    }
    return true;
  }

  function findNearestFreeAnchor(usedCells, preferredCell, spanOrIsLarge, rows) {
    const safeRows = normalizeRows(rows);
    const safePreferred = Number.isInteger(Number(preferredCell)) && Number(preferredCell) >= 0
      ? Number(preferredCell)
      : 0;
    const span = parseSpanArg(spanOrIsLarge);
    const isMulti = span.w > 1 || span.h > 1;
    const baseCell = isMulti ? clampSpanAnchor(safePreferred, span.w, span.h, safeRows) : safePreferred;
    const pref = cellToCoords(baseCell, safeRows);
    const maxCol = Math.max(0, PAGE_COLUMNS - span.w);
    const maxRow = Math.max(0, safeRows - span.h);
    const capacity = PAGE_COLUMNS * safeRows;
    const maxPage = Math.max(pref.page + 4, Math.floor(MAX_CELL_INDEX / capacity));

    // Search preferred page first, then outward by page distance, then spatial distance
    const pageOrder = [pref.page];
    for (let delta = 1; delta <= maxPage; delta += 1) {
      if (pref.page + delta <= maxPage) pageOrder.push(pref.page + delta);
      if (pref.page - delta >= 0) pageOrder.push(pref.page - delta);
    }

    for (let pIdx = 0; pIdx < pageOrder.length; pIdx += 1) {
      const page = pageOrder[pIdx];
      const candidates = [];
      for (let r = 0; r <= maxRow; r += 1) {
        for (let c = 0; c <= maxCol; c += 1) {
          const cell = coordsToCell(page, r, c, safeRows);
          if (cell > MAX_CELL_INDEX) continue;
          const dist = page === pref.page
            ? Math.abs(r - pref.row) * 1.1 + Math.abs(c - pref.col)
            : r * PAGE_COLUMNS + c;
          candidates.push({ cell, dist });
        }
      }
      candidates.sort((a, b) => a.dist - b.dist || a.cell - b.cell);
      for (let i = 0; i < candidates.length; i += 1) {
        const footprint = getFootprintCells(candidates[i].cell, span, safeRows);
        if (isFootprintFree(usedCells, footprint)) {
          return candidates[i].cell;
        }
      }
    }

    return baseCell;
  }

  function cloneRawState(state) {
    const positions = {};
    if (state && state.positions && typeof state.positions === 'object') {
      Object.keys(state.positions).forEach((key) => {
        positions[key] = state.positions[key];
      });
    }
    const folders = {};
    if (state && state.folders && typeof state.folders === 'object') {
      Object.keys(state.folders).forEach((id) => {
        const f = state.folders[id];
        if (f && typeof f === 'object') {
          const normSpan = normalizeFolderSpan(f.size, f.spanW, f.spanH, MAX_FOLDER_SPAN_H);
          folders[id] = {
            id,
            name: f.name,
            size: normSpan.size,
            spanW: normSpan.spanW,
            spanH: normSpan.spanH,
            apps: Array.isArray(f.apps) ? f.apps.slice() : [],
          };
        }
      });
    }
    return { version: 3, positions, folders };
  }

  function normalizeHomeState(rawState, gridAppIds, rows) {
    const safeRows = normalizeRows(rows);
    const appIds = Array.isArray(gridAppIds) ? gridAppIds.slice() : [];
    const allowedAppIds = new Set(appIds);
    const rawPositions = (rawState && rawState.positions && typeof rawState.positions === 'object')
      ? rawState.positions
      : {};
    const rawFolders = (rawState && rawState.folders && typeof rawState.folders === 'object')
      ? rawState.folders
      : {};

    const claimedApps = new Set();
    const validFolders = {};
    const dissolvedSingleAppHints = {};

    Object.keys(rawFolders).forEach((rawId) => {
      const id = typeof rawId === 'string' ? rawId.trim() : '';
      const rawFolder = rawFolders[rawId];
      if (!id || !rawFolder || typeof rawFolder !== 'object') return;
      const apps = [];
      const rawList = Array.isArray(rawFolder.apps) ? rawFolder.apps : [];
      rawList.forEach((appId) => {
        if (typeof appId !== 'string') return;
        if (!allowedAppIds.has(appId) || claimedApps.has(appId)) return;
        claimedApps.add(appId);
        apps.push(appId);
      });

      if (apps.length === 0) return;
      if (apps.length === 1) {
        const singleId = apps[0];
        const hintCell = Number(rawPositions[folderKey(id)]);
        if (Number.isInteger(hintCell) && hintCell >= 0) {
          dissolvedSingleAppHints[singleId] = hintCell;
        }
        claimedApps.delete(singleId);
        return;
      }

      const spanNorm = normalizeFolderSpan(rawFolder.size, rawFolder.spanW, rawFolder.spanH, safeRows);
      validFolders[id] = {
        id,
        name: sanitizeFolderName(rawFolder.name),
        size: spanNorm.size,
        spanW: spanNorm.spanW,
        spanH: spanNorm.spanH,
        apps,
      };
    });

    const positions = {};
    const usedCells = new Set();
    let highestUsed = -1;

    function occupyFootprint(key, anchorCell, footprint) {
      positions[key] = anchorCell;
      footprint.forEach((c) => {
        usedCells.add(c);
        if (c > highestUsed) highestUsed = c;
      });
    }

    // Place folders first (larger multi-cell folders first so footprints claim priority cleanly)
    const folderIds = Object.keys(validFolders).sort((a, b) => {
      const areaA = validFolders[a].spanW * validFolders[a].spanH;
      const areaB = validFolders[b].spanW * validFolders[b].spanH;
      if (areaA !== areaB) return areaB - areaA;
      const aPos = Number(rawPositions[folderKey(a)]);
      const bPos = Number(rawPositions[folderKey(b)]);
      const aVal = Number.isInteger(aPos) && aPos >= 0 ? aPos : MAX_CELL_INDEX + 1;
      const bVal = Number.isInteger(bPos) && bPos >= 0 ? bPos : MAX_CELL_INDEX + 1;
      return aVal - bVal;
    });

    folderIds.forEach((id) => {
      const f = validFolders[id];
      const key = folderKey(id);
      const span = { w: f.spanW, h: f.spanH };
      const isMulti = span.w > 1 || span.h > 1;
      const rawCell = Number(rawPositions[key]);
      let anchor = Number.isInteger(rawCell) && rawCell >= 0 && rawCell <= MAX_CELL_INDEX
        ? rawCell
        : Math.max(0, highestUsed + 1);
      if (isMulti) {
        anchor = clampSpanAnchor(anchor, span.w, span.h, safeRows);
      }
      let footprint = getFootprintCells(anchor, span, safeRows);
      if (!isFootprintFree(usedCells, footprint)) {
        anchor = findNearestFreeAnchor(usedCells, anchor, span, safeRows);
        footprint = getFootprintCells(anchor, span, safeRows);
      }
      occupyFootprint(key, anchor, footprint);
    });

    // Place loose apps that already have a valid free cell
    const looseAppIds = appIds.filter((id) => !claimedApps.has(id));
    looseAppIds.forEach((id) => {
      const candidate = id in dissolvedSingleAppHints
        ? dissolvedSingleAppHints[id]
        : Number(rawPositions[id]);
      if (Number.isInteger(candidate) && candidate >= 0 && candidate <= MAX_CELL_INDEX && !usedCells.has(candidate)) {
        occupyFootprint(id, candidate, [candidate]);
      }
    });

    // Place remaining loose apps (unassigned or displaced by resize/collision)
    looseAppIds.forEach((id) => {
      if (id in positions) return;
      const rawCell = id in dissolvedSingleAppHints
        ? dissolvedSingleAppHints[id]
        : Number(rawPositions[id]);
      const preferred = Number.isInteger(rawCell) && rawCell >= 0 && rawCell <= MAX_CELL_INDEX
        ? rawCell
        : (id === 'qq-social' ? 0 : highestUsed + 1);
      const cell = findNearestFreeAnchor(usedCells, preferred, false, safeRows);
      occupyFootprint(id, cell, [cell]);
    });

    return {
      version: 3,
      positions,
      folders: validFolders,
    };
  }

  function sameHomeState(a, b) {
    if (!a || !b) return false;
    const posA = a.positions || {};
    const posB = b.positions || {};
    const keysA = Object.keys(posA).sort();
    const keysB = Object.keys(posB).sort();
    if (keysA.length !== keysB.length) return false;
    for (let i = 0; i < keysA.length; i += 1) {
      const k = keysA[i];
      if (k !== keysB[i] || Number(posA[k]) !== Number(posB[k])) return false;
    }

    const foldA = a.folders || {};
    const foldB = b.folders || {};
    const fKeysA = Object.keys(foldA).sort();
    const fKeysB = Object.keys(foldB).sort();
    if (fKeysA.length !== fKeysB.length) return false;
    for (let i = 0; i < fKeysA.length; i += 1) {
      const id = fKeysA[i];
      if (id !== fKeysB[i]) return false;
      const fa = foldA[id];
      const fb = foldB[id];
      if (!fa || !fb) return false;
      if (fa.name !== fb.name || fa.size !== fb.size) return false;
      if ((fa.spanW || 1) !== (fb.spanW || 1) || (fa.spanH || 1) !== (fb.spanH || 1)) return false;
      if (!Array.isArray(fa.apps) || !Array.isArray(fb.apps) || fa.apps.length !== fb.apps.length) return false;
      for (let j = 0; j < fa.apps.length; j += 1) {
        if (fa.apps[j] !== fb.apps[j]) return false;
      }
    }
    return true;
  }

  function buildOccupancyMap(state, rows) {
    const safeRows = normalizeRows(rows);
    const cellToKey = new Map();
    const keyToAnchor = new Map();
    const positions = (state && state.positions) || {};
    const folders = (state && state.folders) || {};

    Object.keys(positions).forEach((key) => {
      const anchor = positions[key];
      if (!Number.isInteger(anchor) || anchor < 0) return;
      keyToAnchor.set(key, anchor);
      const folder = isFolderKey(key) ? folders[folderIdFromKey(key)] : null;
      const span = folder ? getFolderSpan(folder, safeRows) : { w: 1, h: 1 };
      const footprint = getFootprintCells(anchor, span, safeRows);
      footprint.forEach((cell) => {
        cellToKey.set(cell, key);
      });
    });

    return { cellToKey, keyToAnchor };
  }

  function getHighestUsedCellForState(state, rows, extraCells = []) {
    const safeRows = normalizeRows(rows);
    const positions = (state && state.positions) || {};
    const folders = (state && state.folders) || {};
    let highest = -1;

    Object.keys(positions).forEach((key) => {
      const anchor = positions[key];
      if (!Number.isInteger(anchor) || anchor < 0) return;
      const folder = isFolderKey(key) ? folders[folderIdFromKey(key)] : null;
      const span = folder ? getFolderSpan(folder, safeRows) : { w: 1, h: 1 };
      const footprint = getFootprintCells(anchor, span, safeRows);
      footprint.forEach((c) => {
        if (c > highest) highest = c;
      });
    });

    if (Array.isArray(extraCells)) {
      extraCells.forEach((c) => {
        if (Number.isInteger(c) && c > highest) highest = c;
      });
    }
    return highest;
  }

  function getPageCountForState(state, rows, extraCells = []) {
    const safeRows = normalizeRows(rows);
    const capacity = PAGE_COLUMNS * safeRows;
    const highest = getHighestUsedCellForState(state, safeRows, extraCells);
    const usedPages = highest >= 0 ? Math.floor(highest / capacity) + 1 : 1;
    return Math.max(MIN_FREE_PAGES, usedPages + 1);
  }

  function moveItemToCell(state, itemKey, targetCell, gridAppIds, rows) {
    const safeRows = normalizeRows(rows);
    const next = cloneRawState(state);
    if (!itemKey || !Number.isInteger(targetCell) || targetCell < 0 || targetCell > MAX_CELL_INDEX) {
      return normalizeHomeState(next, gridAppIds, safeRows);
    }

    const folder = isFolderKey(itemKey) ? next.folders[folderIdFromKey(itemKey)] : null;
    const itemSpan = folder ? getFolderSpan(folder, safeRows) : { w: 1, h: 1 };
    const isMulti = itemSpan.w > 1 || itemSpan.h > 1;
    const { cellToKey } = buildOccupancyMap(next, safeRows);

    if (!isMulti) {
      const sourceCell = next.positions[itemKey];
      const occupantKey = cellToKey.get(targetCell);

      if (!occupantKey || occupantKey === itemKey) {
        next.positions[itemKey] = targetCell;
      } else {
        const occFolder = isFolderKey(occupantKey) ? next.folders[folderIdFromKey(occupantKey)] : null;
        const occSpan = occFolder ? getFolderSpan(occFolder, safeRows) : { w: 1, h: 1 };
        if (occSpan.w > 1 || occSpan.h > 1) {
          // Relocate 1x1 item to nearest free cell without disturbing the multi-cell folder
          const usedWithoutItem = new Set();
          cellToKey.forEach((k, c) => {
            if (k !== itemKey) usedWithoutItem.add(c);
          });
          next.positions[itemKey] = findNearestFreeAnchor(usedWithoutItem, targetCell, false, safeRows);
        } else {
          // 1x1 <-> 1x1 swap
          if (Number.isInteger(sourceCell)) {
            next.positions[occupantKey] = sourceCell;
          } else {
            delete next.positions[occupantKey];
          }
          next.positions[itemKey] = targetCell;
        }
      }
      return normalizeHomeState(next, gridAppIds, safeRows);
    }

    // Moving a multi-cell enlarged folder
    const sourceCell = next.positions[itemKey];
    const sourceFootprint = Number.isInteger(sourceCell)
      ? getFootprintCells(clampSpanAnchor(sourceCell, itemSpan.w, itemSpan.h, safeRows), itemSpan, safeRows)
      : [];

    const usedByOtherMulti = new Set();
    Object.keys(next.folders).forEach((fid) => {
      const fKey = folderKey(fid);
      if (fKey === itemKey) return;
      const otherSpan = getFolderSpan(next.folders[fid], safeRows);
      if (otherSpan.w <= 1 && otherSpan.h <= 1) return;
      const anchor = next.positions[fKey];
      if (Number.isInteger(anchor)) {
        getFootprintCells(anchor, otherSpan, safeRows).forEach((c) => usedByOtherMulti.add(c));
      }
    });

    const clampedTarget = clampSpanAnchor(targetCell, itemSpan.w, itemSpan.h, safeRows);
    const resolvedAnchor = findNearestFreeAnchor(usedByOtherMulti, clampedTarget, itemSpan, safeRows);
    const finalFootprint = getFootprintCells(resolvedAnchor, itemSpan, safeRows);
    const finalSet = new Set(finalFootprint);

    // Collect displaced 1x1 items occupying any cell of finalFootprint
    const displacedKeys = [];
    const seenDisplaced = new Set();
    finalFootprint.forEach((c) => {
      const k = cellToKey.get(c);
      if (k && k !== itemKey && !seenDisplaced.has(k)) {
        seenDisplaced.add(k);
        displacedKeys.push({ key: k, oldCell: next.positions[k] });
      }
    });

    next.positions[itemKey] = resolvedAnchor;

    // Build currently occupied set excluding displaced items
    const displacedSet = new Set(displacedKeys.map((d) => d.key));
    const occupied = new Set(finalFootprint);
    Object.keys(next.positions).forEach((k) => {
      if (k === itemKey || displacedSet.has(k)) return;
      const anchor = next.positions[k];
      if (!Number.isInteger(anchor)) return;
      const kf = isFolderKey(k) ? next.folders[folderIdFromKey(k)] : null;
      const kSpan = kf ? getFolderSpan(kf, safeRows) : { w: 1, h: 1 };
      getFootprintCells(anchor, kSpan, safeRows).forEach((c) => occupied.add(c));
    });

    // Prefer vacating 1x1 items into the freed cells from the folder's previous footprint
    const sourceVacated = sourceFootprint.filter((c) => !finalSet.has(c) && !occupied.has(c));

    displacedKeys.forEach((item) => {
      if (sourceVacated.length > 0) {
        const slot = sourceVacated.shift();
        next.positions[item.key] = slot;
        occupied.add(slot);
      } else {
        const nearest = findNearestFreeAnchor(occupied, item.oldCell, false, safeRows);
        next.positions[item.key] = nearest;
        occupied.add(nearest);
      }
    });

    return normalizeHomeState(next, gridAppIds, safeRows);
  }

  function createFolderFromApps(state, targetAppId, draggedAppId, gridAppIds, rows, folderId) {
    const safeRows = normalizeRows(rows);
    const next = cloneRawState(state);
    if (!targetAppId || !draggedAppId || targetAppId === draggedAppId) {
      return normalizeHomeState(next, gridAppIds, safeRows);
    }
    const targetCell = next.positions[targetAppId];
    if (!Number.isInteger(targetCell)) {
      return normalizeHomeState(next, gridAppIds, safeRows);
    }
    const id = (typeof folderId === 'string' && folderId.trim())
      ? folderId.trim().slice(0, 64)
      : `f_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 6)}`;

    delete next.positions[targetAppId];
    delete next.positions[draggedAppId];

    // Also remove if either app happened to be in another folder
    Object.keys(next.folders).forEach((fid) => {
      next.folders[fid].apps = next.folders[fid].apps.filter(
        (app) => app !== targetAppId && app !== draggedAppId
      );
    });

    next.folders[id] = {
      id,
      name: '文件夹',
      size: 'small',
      spanW: 1,
      spanH: 1,
      apps: [targetAppId, draggedAppId],
    };
    next.positions[folderKey(id)] = targetCell;

    return normalizeHomeState(next, gridAppIds, safeRows);
  }

  function addAppToFolder(state, folderId, appId, gridAppIds, rows) {
    const safeRows = normalizeRows(rows);
    const next = cloneRawState(state);
    const folder = next.folders[folderId];
    if (!folder || !appId) {
      return normalizeHomeState(next, gridAppIds, safeRows);
    }
    delete next.positions[appId];
    Object.keys(next.folders).forEach((fid) => {
      if (fid !== folderId) {
        next.folders[fid].apps = next.folders[fid].apps.filter((id) => id !== appId);
      }
    });
    if (!folder.apps.includes(appId)) {
      folder.apps.push(appId);
    }
    return normalizeHomeState(next, gridAppIds, safeRows);
  }

  function removeAppFromFolder(state, folderId, appId, targetCell, gridAppIds, rows) {
    const safeRows = normalizeRows(rows);
    const next = cloneRawState(state);
    const folder = next.folders[folderId];
    if (!folder || !folder.apps.includes(appId)) {
      return normalizeHomeState(next, gridAppIds, safeRows);
    }

    folder.apps = folder.apps.filter((id) => id !== appId);
    const fKey = folderKey(folderId);
    const folderAnchor = next.positions[fKey];

    // If folder dissolves down to 1 app, let normalizeHomeState dissolve it cleanly,
    // while placing the extracted app at targetCell (or nearest free cell if occupied).
    const simulatedForOccupancy = cloneRawState(next);
    if (folder.apps.length <= 1) {
      // Keep folderAnchor reserved if 1 app remains so dissolved app inherits it
      if (folder.apps.length === 0) {
        delete simulatedForOccupancy.positions[fKey];
        delete simulatedForOccupancy.folders[folderId];
      } else {
        simulatedForOccupancy.folders[folderId].size = 'small';
        simulatedForOccupancy.folders[folderId].spanW = 1;
        simulatedForOccupancy.folders[folderId].spanH = 1;
      }
    }
    const { cellToKey } = buildOccupancyMap(simulatedForOccupancy, safeRows);
    const usedCells = new Set(cellToKey.keys());

    let destCell = Number.isInteger(targetCell) && targetCell >= 0 && targetCell <= MAX_CELL_INDEX
      ? targetCell
      : (Number.isInteger(folderAnchor) ? folderAnchor : 0);

    if (usedCells.has(destCell)) {
      destCell = findNearestFreeAnchor(usedCells, destCell, false, safeRows);
    }
    next.positions[appId] = destCell;

    return normalizeHomeState(next, gridAppIds, safeRows);
  }

  function reorderFolderApps(state, folderId, fromIndex, toIndex) {
    const next = cloneRawState(state);
    const folder = next.folders[folderId];
    if (!folder) return next;
    const len = folder.apps.length;
    if (
      !Number.isInteger(fromIndex) || !Number.isInteger(toIndex) ||
      fromIndex < 0 || fromIndex >= len || toIndex < 0 || toIndex >= len ||
      fromIndex === toIndex
    ) {
      return next;
    }
    const [moved] = folder.apps.splice(fromIndex, 1);
    folder.apps.splice(toIndex, 0, moved);
    return next;
  }

  function renameFolder(state, folderId, nextName) {
    const next = cloneRawState(state);
    const folder = next.folders[folderId];
    if (!folder) return next;
    folder.name = sanitizeFolderName(nextName);
    return next;
  }

  function setFolderSpan(state, folderId, spanW, spanH, gridAppIds, rows) {
    const safeRows = normalizeRows(rows);
    const next = cloneRawState(state);
    const folder = next.folders[folderId];
    if (!folder) return normalizeHomeState(next, gridAppIds, safeRows);

    const snapped = snapResizeSpan(spanW, spanH, safeRows);
    const fKey = folderKey(folderId);

    if (snapped.w === 1 && snapped.h === 1) {
      folder.size = 'small';
      folder.spanW = 1;
      folder.spanH = 1;
      return normalizeHomeState(next, gridAppIds, safeRows);
    }

    const curCell = Number.isInteger(next.positions[fKey]) ? next.positions[fKey] : 0;
    const preferred = clampSpanAnchor(curCell, snapped.w, snapped.h, safeRows);

    const usedByOtherMulti = new Set();
    Object.keys(next.folders).forEach((fid) => {
      if (fid === folderId) return;
      const otherSpan = getFolderSpan(next.folders[fid], safeRows);
      if (otherSpan.w <= 1 && otherSpan.h <= 1) return;
      const anchor = next.positions[folderKey(fid)];
      if (Number.isInteger(anchor)) {
        getFootprintCells(anchor, otherSpan, safeRows).forEach((c) => usedByOtherMulti.add(c));
      }
    });

    const resolvedAnchor = findNearestFreeAnchor(usedByOtherMulti, preferred, snapped, safeRows);
    folder.size = 'large';
    folder.spanW = snapped.w;
    folder.spanH = snapped.h;
    next.positions[fKey] = resolvedAnchor;
    return normalizeHomeState(next, gridAppIds, safeRows);
  }

  function toggleFolderSize(state, folderId, nextSize, gridAppIds, rows) {
    return nextSize === 'large'
      ? setFolderSpan(state, folderId, 2, 2, gridAppIds, rows)
      : setFolderSpan(state, folderId, 1, 1, gridAppIds, rows);
  }

  function setFolderApps(state, folderId, nextAppIds, gridAppIds, rows) {
    const safeRows = normalizeRows(rows);
    const next = cloneRawState(state);
    const folder = next.folders[folderId];
    if (!folder) return normalizeHomeState(next, gridAppIds, safeRows);

    const allowed = new Set(Array.isArray(gridAppIds) ? gridAppIds : []);
    const deduped = [];
    const seen = new Set();
    (Array.isArray(nextAppIds) ? nextAppIds : []).forEach((id) => {
      if (typeof id === 'string' && allowed.has(id) && !seen.has(id)) {
        seen.add(id);
        deduped.push(id);
      }
    });

    const oldApps = folder.apps.slice();
    const addedApps = deduped.filter((id) => !oldApps.includes(id));
    const removedApps = oldApps.filter((id) => !seen.has(id));

    // Remove newly added apps from loose positions or other folders
    addedApps.forEach((id) => {
      delete next.positions[id];
      Object.keys(next.folders).forEach((fid) => {
        if (fid !== folderId) {
          next.folders[fid].apps = next.folders[fid].apps.filter((a) => a !== id);
        }
      });
    });

    const fKey = folderKey(folderId);
    const folderAnchor = Number.isInteger(next.positions[fKey]) ? next.positions[fKey] : 0;
    folder.apps = deduped;

    // Give removed apps a position hint near the folder so normalizeHomeState places them at nearest free cells
    removedApps.forEach((id) => {
      next.positions[id] = folderAnchor;
    });

    return normalizeHomeState(next, gridAppIds, safeRows);
  }

  return {
    PAGE_COLUMNS,
    MIN_FREE_PAGES,
    FOLDER_PREFIX,
    MAX_FOLDER_NAME_LEN,
    LARGE_FOLDER_DIRECT_SLOTS,
    MAX_FOLDER_SPAN_W,
    MAX_FOLDER_SPAN_H,
    isFolderKey,
    folderKey,
    folderIdFromKey,
    sanitizeFolderName,
    extractLayoutPayload,
    getFolderGridSpec,
    normalizeFolderSpan,
    getFolderSpan,
    snapResizeSpan,
    cellToCoords,
    coordsToCell,
    clampSpanAnchor,
    clampLargeAnchor,
    getFootprintCells,
    findNearestFreeAnchor,
    normalizeHomeState,
    sameHomeState,
    buildOccupancyMap,
    getPageCountForState,
    moveItemToCell,
    createFolderFromApps,
    addAppToFolder,
    removeAppFromFolder,
    reorderFolderApps,
    renameFolder,
    setFolderSpan,
    toggleFolderSize,
    setFolderApps,
  };
});

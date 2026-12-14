'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const Engine = require('./static/home-layout-engine.js');

const GRID_APPS = [
  'qq-social', 'music-box', 'music-station', 'album',
  'image-studio', 'taobao', 'lounge-friends', 'lounge-board',
  'xhs-lite', 'wishes', 'doodle-board', 'worldbook',
  'theater', 'english-corner', 'settings', 'usage',
];

function makeSeqState(apps = GRID_APPS) {
  const positions = {};
  apps.forEach((id, idx) => { positions[id] = idx; });
  return Engine.normalizeHomeState({ version: 3, positions, folders: {} }, apps, 4);
}

test('extractLayoutPayload migrates v2 to v3 and rejects invalid payloads', () => {
  assert.equal(Engine.extractLayoutPayload(null), null);
  assert.equal(Engine.extractLayoutPayload({ version: 1, positions: {} }), null);
  assert.deepEqual(
    Engine.extractLayoutPayload({ version: 2, positions: { album: 1 } }),
    { version: 3, positions: { album: 1 }, folders: {} },
  );
});

test('createFolderFromApps, addAppToFolder, removeAppFromFolder, and single-app dissolve', () => {
  let state = makeSeqState();
  state = Engine.createFolderFromApps(state, 'music-box', 'album', GRID_APPS, 4, 'f1');
  assert.equal(state.positions['folder:f1'], 1);
  assert.equal(state.positions['music-box'], undefined);
  assert.equal(state.positions['album'], undefined);
  assert.deepEqual(state.folders.f1, {
    id: 'f1',
    name: '文件夹',
    size: 'small',
    spanW: 1,
    spanH: 1,
    apps: ['music-box', 'album'],
  });

  state = Engine.addAppToFolder(state, 'f1', 'taobao', GRID_APPS, 4);
  assert.deepEqual(state.folders.f1.apps, ['music-box', 'album', 'taobao']);
  assert.equal(state.positions['taobao'], undefined);

  // Remove one app to an empty slot
  state = Engine.removeAppFromFolder(state, 'f1', 'taobao', 17, GRID_APPS, 4);
  assert.equal(state.positions['taobao'], 17);
  assert.deepEqual(state.folders.f1.apps, ['music-box', 'album']);

  // Remove another app -> folder has 1 left and dissolves into folder anchor cell (1)
  state = Engine.removeAppFromFolder(state, 'f1', 'album', 18, GRID_APPS, 4);
  assert.equal(state.folders.f1, undefined);
  assert.equal(state.positions['folder:f1'], undefined);
  assert.equal(state.positions['music-box'], 1);
  assert.equal(state.positions['album'], 18);
});

test('toggleFolderSize clamps 2x2 large folder on right/bottom edges and displaces colliding 1x1 apps', () => {
  let state = makeSeqState();
  state = Engine.createFolderFromApps(state, 'album', 'music-station', GRID_APPS, 4, 'edge');
  // 'album' was at cell 3 (col 3, row 0) -> clamping 2x2 with rows=4 snaps to col=2, row=0 -> cell 2
  state = Engine.toggleFolderSize(state, 'edge', 'large', GRID_APPS, 4);
  assert.equal(state.folders.edge.size, 'large');
  assert.equal(state.positions['folder:edge'], 2);

  // Footprint of cell 2 (4 cols, 4 rows) is [2, 3, 6, 7]
  const occ = Engine.buildOccupancyMap(state, 4);
  assert.equal(occ.cellToKey.get(2), 'folder:edge');
  assert.equal(occ.cellToKey.get(3), 'folder:edge');
  assert.equal(occ.cellToKey.get(6), 'folder:edge');
  assert.equal(occ.cellToKey.get(7), 'folder:edge');

  // Every grid app must either be in a folder or occupy a non-colliding cell
  const seenCells = new Set();
  for (const id of GRID_APPS) {
    const inFolder = state.folders.edge.apps.includes(id);
    if (!inFolder) {
      const c = state.positions[id];
      assert.ok(Number.isInteger(c) && c >= 0);
      assert.equal([2, 3, 6, 7].includes(c), false);
      assert.equal(seenCells.has(c), false);
      seenCells.add(c);
    }
  }
});

test('moveItemToCell moves 2x2 large folder cleanly and vacates colliding 1x1 items', () => {
  let state = makeSeqState();
  state = Engine.createFolderFromApps(state, 'qq-social', 'music-box', GRID_APPS, 4, 'big');
  state = Engine.toggleFolderSize(state, 'big', 'large', GRID_APPS, 4);
  // Move 2x2 folder from cell 0 to cell 8 (row 2, col 0 -> footprint [8, 9, 12, 13])
  state = Engine.moveItemToCell(state, 'folder:big', 8, GRID_APPS, 4);
  assert.equal(state.positions['folder:big'], 8);

  const occ = Engine.buildOccupancyMap(state, 4);
  for (const c of [8, 9, 12, 13]) {
    assert.equal(occ.cellToKey.get(c), 'folder:big');
  }
  // No lost apps
  const accounted = new Set([...state.folders.big.apps, ...Object.keys(state.positions).filter((k) => !Engine.isFolderKey(k))]);
  assert.equal(accounted.size, GRID_APPS.length);
});

test('reorderFolderApps, renameFolder, setFolderApps, and shrink-rows multi-device safety', () => {
  let state = makeSeqState();
  state = Engine.createFolderFromApps(state, 'qq-social', 'music-box', GRID_APPS, 4, 'f1');
  state = Engine.setFolderApps(state, 'f1', ['qq-social', 'music-box', 'album', 'taobao'], GRID_APPS, 4);
  assert.deepEqual(state.folders.f1.apps, ['qq-social', 'music-box', 'album', 'taobao']);
  assert.equal(state.positions['album'], undefined);
  assert.equal(state.positions['taobao'], undefined);

  state = Engine.reorderFolderApps(state, 'f1', 0, 3);
  assert.deepEqual(state.folders.f1.apps, ['music-box', 'album', 'taobao', 'qq-social']);

  state = Engine.renameFolder(state, 'f1', '   ');
  assert.equal(state.folders.f1.name, '文件夹');
  state = Engine.renameFolder(state, 'f1', '我的常用工具合集测试超出十六个字符截断');
  assert.equal(state.folders.f1.name.length, Engine.MAX_FOLDER_NAME_LEN);

  // Switch to large at row 2 on a 4-row screen (cell 8), then shrink device rows to 2
  state = Engine.toggleFolderSize(state, 'f1', 'large', GRID_APPS, 4);
  state = Engine.moveItemToCell(state, 'folder:f1', 8, GRID_APPS, 4);
  const shrunk = Engine.normalizeHomeState(state, GRID_APPS, 2);
  const coords = Engine.cellToCoords(shrunk.positions['folder:f1'], 2);
  assert.ok(coords.col <= 2 && coords.row <= 0, `clamped for 2 rows: ${JSON.stringify(coords)}`);

  // Batch setFolderApps down to 1 app dissolves folder
  const dissolved = Engine.setFolderApps(shrunk, 'f1', ['music-box'], GRID_APPS, 2);
  assert.equal(dissolved.folders.f1, undefined);
  assert.ok(Number.isInteger(dissolved.positions['music-box']));
  assert.ok(Number.isInteger(dissolved.positions['qq-social']));
});

test('setFolderSpan supports 3x2, 4x2, 3x3, 4x3, snapResizeSpan, moveItemToCell 3x3, and shrink-rows clamping', () => {
  assert.deepEqual(Engine.snapResizeSpan(1, 1, 4), { w: 1, h: 1 });
  assert.deepEqual(Engine.snapResizeSpan(2, 1, 4), { w: 2, h: 2 });
  assert.deepEqual(Engine.snapResizeSpan(1, 2, 4), { w: 2, h: 2 });
  assert.deepEqual(Engine.snapResizeSpan(3, 3, 4), { w: 3, h: 3 });
  assert.deepEqual(Engine.snapResizeSpan(5, 5, 4), { w: 4, h: 3 });
  assert.deepEqual(Engine.snapResizeSpan(3, 3, 2), { w: 3, h: 2 });

  let state = makeSeqState();
  state = Engine.createFolderFromApps(state, 'album', 'music-station', GRID_APPS, 4, 'wide');
  // At cell 3 (col 3, row 0), expanding to 3x2 should clamp anchor to col 1, row 0 -> cell 1
  state = Engine.setFolderSpan(state, 'wide', 3, 2, GRID_APPS, 4);
  assert.equal(state.folders.wide.size, 'large');
  assert.equal(state.folders.wide.spanW, 3);
  assert.equal(state.folders.wide.spanH, 2);
  assert.equal(state.positions['folder:wide'], 1);

  // Expand to 3x3 and check footprint [1,2,3, 5,6,7, 9,10,11]
  state = Engine.setFolderSpan(state, 'wide', 3, 3, GRID_APPS, 4);
  let occ = Engine.buildOccupancyMap(state, 4);
  for (const c of [1, 2, 3, 5, 6, 7, 9, 10, 11]) {
    assert.equal(occ.cellToKey.get(c), 'folder:wide');
  }

  // Move 3x3 folder to cell 4 (col 0, row 1) -> footprint [4,5,6, 8,9,10, 12,13,14]
  state = Engine.moveItemToCell(state, 'folder:wide', 4, GRID_APPS, 4);
  assert.equal(state.positions['folder:wide'], 4);
  occ = Engine.buildOccupancyMap(state, 4);
  for (const c of [4, 5, 6, 8, 9, 10, 12, 13, 14]) {
    assert.equal(occ.cellToKey.get(c), 'folder:wide');
  }

  // 4x2 and 4x3 snap to col 0
  state = Engine.setFolderSpan(state, 'wide', 4, 2, GRID_APPS, 4);
  assert.equal(state.folders.wide.spanW, 4);
  assert.equal(state.folders.wide.spanH, 2);
  assert.equal(Engine.cellToCoords(state.positions['folder:wide'], 4).col, 0);

  state = Engine.setFolderSpan(state, 'wide', 4, 3, GRID_APPS, 4);
  assert.equal(state.folders.wide.spanW, 4);
  assert.equal(state.folders.wide.spanH, 3);

  // Multi-device shrink from rows=4 to rows=2 clamps 4x3 down to 4x2 safely
  const shrunk = Engine.normalizeHomeState(state, GRID_APPS, 2);
  assert.equal(shrunk.folders.wide.spanW, 4);
  assert.equal(shrunk.folders.wide.spanH, 2);
  assert.equal(Engine.cellToCoords(shrunk.positions['folder:wide'], 2).row, 0);
});

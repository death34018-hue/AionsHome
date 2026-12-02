const test = require('node:test');
const assert = require('node:assert/strict');

const {
  MIN_SCALE,
  MAX_SCALE,
  clampView,
  getPinchMetrics,
  computePinchView,
  computeWheelZoom,
  shouldDiscardStrokeOnMultiTouch,
  strokeMinStepForScale,
} = require('./static/doodle-board-viewport.js');

const SLOT_RECT = { left: 0, top: 0, width: 380, height: 500 };
const FRAME_SIZE = { width: 360, height: 480 };

test('pinch zoom-in scales proportionally and keeps the initial pinch midpoint anchored', () => {
  const p1Start = { x: 140, y: 200 };
  const p2Start = { x: 240, y: 200 };
  const { distance, mid } = getPinchMetrics(p1Start, p2Start, SLOT_RECT);
  const startState = {
    scale: 1,
    tx: 0,
    ty: 0,
    startDist: distance,
    startMid: mid,
  };

  // Spread fingers symmetrically by 2x around the same midpoint (190, 200) -> slot-relative (0, -50).
  const next = computePinchView(
    startState,
    [{ x: 90, y: 200 }, { x: 290, y: 200 }],
    SLOT_RECT,
    FRAME_SIZE
  );

  assert.equal(next.scale, 2);
  // Anchor invariant: point at slot-relative (0, -50) stayed at (0, -50) after scaling 1x -> 2x.
  const boardCoordBeforeY = (mid.y - startState.ty) / startState.scale;
  const boardCoordAfterY = (mid.y - next.ty) / next.scale;
  assert.ok(Math.abs(boardCoordBeforeY - boardCoordAfterY) < 1e-6);
  assert.equal(next.tx, 0);
  assert.equal(next.ty, 50);
});

test('pinch pan translates zoomed viewport and clamps within reachable bounds', () => {
  const p1Start = { x: 150, y: 200 };
  const p2Start = { x: 250, y: 200 };
  const { distance, mid } = getPinchMetrics(p1Start, p2Start, SLOT_RECT);
  const startState = {
    scale: 2,
    tx: 0,
    ty: 0,
    startDist: distance,
    startMid: mid,
  };

  // Drag both fingers 80px right and 60px down while keeping distance constant.
  const panned = computePinchView(
    startState,
    [{ x: 230, y: 260 }, { x: 330, y: 260 }],
    SLOT_RECT,
    FRAME_SIZE
  );
  assert.equal(panned.scale, 2);
  assert.equal(panned.tx, 80);
  assert.equal(panned.ty, 60);

  // Drag way past the edge; clampView must keep the board inside reachable bounds.
  const clamped = computePinchView(
    startState,
    [{ x: 2000, y: 2000 }, { x: 2100, y: 2000 }],
    SLOT_RECT,
    FRAME_SIZE
  );
  // edgePad at 2x is min(36, 60) = 36; maxX = (360*2 - 380)/2 + 36 = 206; maxY = (480*2 - 500)/2 + 36 = 266.
  assert.equal(clamped.tx, 206);
  assert.equal(clamped.ty, 266);
});

test('pinch zoom-out to or below 1x snaps cleanly to origin', () => {
  const p1Start = { x: 100, y: 200 };
  const p2Start = { x: 300, y: 200 };
  const { distance, mid } = getPinchMetrics(p1Start, p2Start, SLOT_RECT);
  const startState = {
    scale: 2,
    tx: 110,
    ty: -95,
    startDist: distance,
    startMid: mid,
  };

  // Halve distance -> 1x, and even further -> clamped to MIN_SCALE = 1.
  const zoomedOut = computePinchView(
    startState,
    [{ x: 175, y: 200 }, { x: 225, y: 200 }],
    SLOT_RECT,
    FRAME_SIZE
  );
  assert.deepEqual(zoomedOut, { scale: MIN_SCALE, tx: 0, ty: 0 });
});

test('scale clamps at MAX_SCALE while still allowing pan', () => {
  const p1Start = { x: 180, y: 250 };
  const p2Start = { x: 200, y: 250 };
  const { distance, mid } = getPinchMetrics(p1Start, p2Start, SLOT_RECT);
  const startState = {
    scale: 3,
    tx: 0,
    ty: 0,
    startDist: distance,
    startMid: mid,
  };

  // 10x distance would yield 30x, clamped to MAX_SCALE (5x), while shifting midpoint by +40px X.
  const maxed = computePinchView(
    startState,
    [{ x: 130, y: 250 }, { x: 330, y: 250 }],
    SLOT_RECT,
    FRAME_SIZE
  );
  assert.equal(maxed.scale, MAX_SCALE);
  assert.equal(maxed.tx, 40);
  assert.equal(maxed.ty, 0);
});

test('wheel zoom anchors around cursor point and resets cleanly at 1x', () => {
  const cursor = { clientX: 290, clientY: 150, deltaY: -350 };
  const zoomed = computeWheelZoom({ scale: 1, tx: 0, ty: 0 }, cursor, SLOT_RECT, FRAME_SIZE);
  assert.ok(zoomed.scale > 1.5);

  const ptX = cursor.clientX - SLOT_RECT.width / 2;
  const ptY = cursor.clientY - SLOT_RECT.height / 2;
  assert.ok(Math.abs(ptX - (ptX - zoomed.tx) / zoomed.scale) < 1e-6);
  assert.ok(Math.abs(ptY - (ptY - zoomed.ty) / zoomed.scale) < 1e-6);

  const reset = computeWheelZoom(zoomed, { clientX: 290, clientY: 150, deltaY: 2000 }, SLOT_RECT, FRAME_SIZE);
  assert.deepEqual(reset, { scale: 1, tx: 0, ty: 0 });
});

test('shouldDiscardStrokeOnMultiTouch rejects brief stagger taps but keeps real strokes', () => {
  assert.equal(shouldDiscardStrokeOnMultiTouch(null, 1000), true);
  assert.equal(shouldDiscardStrokeOnMultiTouch({ startedAt: 1000, maxClientDist: 6 }, 1120), true);
  assert.equal(shouldDiscardStrokeOnMultiTouch({ startedAt: 1000, maxClientDist: 40 }, 1120), false);
  assert.equal(shouldDiscardStrokeOnMultiTouch({ startedAt: 1000, maxClientDist: 10 }, 1350), false);
});

test('strokeMinStepForScale tightens sampling at higher zoom levels with a floor', () => {
  assert.equal(strokeMinStepForScale(1), 4);
  assert.equal(strokeMinStepForScale(2), 2);
  assert.equal(strokeMinStepForScale(5), 1.2);
  assert.equal(clampView({ scale: 0.4, tx: 90, ty: -90 }, { slotWidth: 380, slotHeight: 500, frameWidth: 360, frameHeight: 480 }).scale, 1);
});

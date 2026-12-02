((root, factory) => {
  const api = factory();
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
  if (root) {
    root.DoodleBoardViewport = api;
  }
})(typeof globalThis !== 'undefined' ? globalThis : this, () => {
  'use strict';

  const MIN_SCALE = 1;
  const MAX_SCALE = 5;

  function clamp(value, min, max) {
    return Math.max(min, Math.min(max, value));
  }

  function clampView(view, metrics) {
    const rawScale = Number(view?.scale);
    const scale = clamp(Number.isFinite(rawScale) ? rawScale : 1, MIN_SCALE, MAX_SCALE);
    if (scale <= 1.001) {
      return { scale: 1, tx: 0, ty: 0 };
    }

    const slotWidth = Math.max(1, Number(metrics?.slotWidth || 1));
    const slotHeight = Math.max(1, Number(metrics?.slotHeight || 1));
    const frameWidth = Math.max(1, Number(metrics?.frameWidth || slotWidth));
    const frameHeight = Math.max(1, Number(metrics?.frameHeight || slotHeight));

    const edgePad = Math.min(36, Math.max(0, (scale - 1) * 60));
    const maxX = Math.max(0, (frameWidth * scale - slotWidth) / 2 + edgePad);
    const maxY = Math.max(0, (frameHeight * scale - slotHeight) / 2 + edgePad);

    const tx = clamp(Number(view?.tx || 0), -maxX, maxX);
    const ty = clamp(Number(view?.ty || 0), -maxY, maxY);
    return { scale, tx, ty };
  }

  function getSlotRelativePoint(clientX, clientY, slotRect) {
    return {
      x: clientX - slotRect.left - slotRect.width / 2,
      y: clientY - slotRect.top - slotRect.height / 2,
    };
  }

  function getPinchMetrics(p1, p2, slotRect) {
    const distance = Math.max(1, Math.hypot(p2.x - p1.x, p2.y - p1.y));
    const mid = getSlotRelativePoint((p1.x + p2.x) / 2, (p1.y + p2.y) / 2, slotRect);
    return { distance, mid };
  }

  function computePinchView(startState, currentPointers, slotRect, frameSize) {
    const [p1, p2] = currentPointers;
    const { distance, mid } = getPinchMetrics(p1, p2, slotRect);
    const startScale = clamp(Number(startState?.scale || 1), MIN_SCALE, MAX_SCALE);
    const startDist = Math.max(1, Number(startState?.startDist || 1));
    const nextScale = clamp(startScale * (distance / startDist), MIN_SCALE, MAX_SCALE);
    const ratio = nextScale / startScale;

    const nextTx = mid.x - (startState.startMid.x - startState.tx) * ratio;
    const nextTy = mid.y - (startState.startMid.y - startState.ty) * ratio;

    return clampView(
      { scale: nextScale, tx: nextTx, ty: nextTy },
      {
        slotWidth: slotRect.width,
        slotHeight: slotRect.height,
        frameWidth: frameSize.width,
        frameHeight: frameSize.height,
      }
    );
  }

  function computeWheelZoom(view, wheelEvent, slotRect, frameSize) {
    const prevScale = clamp(Number(view?.scale || 1), MIN_SCALE, MAX_SCALE);
    const nextScale = clamp(prevScale * Math.exp(-Number(wheelEvent.deltaY || 0) * 0.002), MIN_SCALE, MAX_SCALE);
    const pt = getSlotRelativePoint(wheelEvent.clientX, wheelEvent.clientY, slotRect);
    const ratio = nextScale / prevScale;

    const nextTx = pt.x - (pt.x - Number(view?.tx || 0)) * ratio;
    const nextTy = pt.y - (pt.y - Number(view?.ty || 0)) * ratio;

    return clampView(
      { scale: nextScale, tx: nextTx, ty: nextTy },
      {
        slotWidth: slotRect.width,
        slotHeight: slotRect.height,
        frameWidth: frameSize.width,
        frameHeight: frameSize.height,
      }
    );
  }

  function shouldDiscardStrokeOnMultiTouch(strokeMeta, nowMs) {
    if (!strokeMeta) return true;
    const elapsed = nowMs - Number(strokeMeta.startedAt || 0);
    const dist = Number(strokeMeta.maxClientDist || 0);
    return elapsed < 260 && dist < 28;
  }

  function strokeMinStepForScale(scale) {
    return Math.max(1.2, 4 / Math.max(1, Number(scale) || 1));
  }

  return {
    MIN_SCALE,
    MAX_SCALE,
    clamp,
    clampView,
    getSlotRelativePoint,
    getPinchMetrics,
    computePinchView,
    computeWheelZoom,
    shouldDiscardStrokeOnMultiTouch,
    strokeMinStepForScale,
  };
});

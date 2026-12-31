import * as THREE from 'three';

export const AION_PRESET_CONFIG = {
  crop: { x: 0.200, y: 0.0, w: 0.469, h: 0.488 },
  landmarks: {
    leftEye: { x: 0.367, y: 0.300 },
    rightEye: { x: 0.528, y: 0.266 },
    mouth: { x: 0.478, y: 0.424 },
    chin: { x: 0.511, y: 0.506 },
  },
};

export function cloneConfig(cfg) {
  return {
    crop: { ...cfg.crop },
    landmarks: {
      leftEye: { ...cfg.landmarks.leftEye },
      rightEye: { ...cfg.landmarks.rightEye },
      mouth: { ...cfg.landmarks.mouth },
      chin: { ...cfg.landmarks.chin },
    },
  };
}

function clamp(v, min, max) {
  return Math.max(min, Math.min(max, v));
}

function smoothstep(edge0, edge1, x) {
  const t = clamp((x - edge0) / (edge1 - edge0), 0, 1);
  return t * t * (3 - 2 * t);
}

/**
 * Computes a clamped rectangular crop in source image pixel coordinates.
 */
export function computeCropRect(imgW, imgH, crop) {
  const w = clamp(crop?.w ?? 0.65, 0.12, 1.0);
  const h = clamp(crop?.h ?? 0.75, 0.12, 1.0);
  const x = clamp(crop?.x ?? 0.175, 0, 1.0 - w);
  const y = clamp(crop?.y ?? 0.05, 0, 1.0 - h);
  const sx = x * imgW;
  const sy = y * imgH;
  const sw = w * imgW;
  const sh = h * imgH;
  return {
    sx,
    sy,
    sw,
    sh,
    x,
    y,
    w,
    h,
    aspect: sw / Math.max(1, sh),
  };
}

/**
 * Keeps facial landmark pins glued to the same physical photo points when crop resizes/moves.
 */
export function remapLandmarksForCrop(landmarks, oldRect, newRect) {
  const out = {};
  for (const key of ['leftEye', 'rightEye', 'mouth', 'chin']) {
    const lm = landmarks[key];
    const px = oldRect.sx + lm.x * oldRect.sw;
    const py = oldRect.sy + lm.y * oldRect.sh;
    out[key] = {
      x: clamp((px - newRect.sx) / Math.max(1, newRect.sw), 0.04, 0.96),
      y: clamp((py - newRect.sy) / Math.max(1, newRect.sh), 0.04, 0.96),
    };
  }
  return out;
}

/**
 * Reshapes the crop rectangle around its center to match targetAspect cleanly within image bounds.
 */
export function applyAspectPreset(imgW, imgH, currentCrop, targetAspect) {
  const cur = computeCropRect(imgW, imgH, currentCrop);
  const cx = cur.sx + cur.sw * 0.5;
  const cy = cur.sy + cur.sh * 0.5;

  let sh = clamp(cur.sh, imgH * 0.22, imgH);
  let sw = sh * targetAspect;
  if (sw > imgW) {
    sw = imgW;
    sh = sw / targetAspect;
  }
  if (sh > imgH) {
    sh = imgH;
    sw = sh * targetAspect;
  }

  const w = clamp(sw / imgW, 0.12, 1.0);
  const h = clamp(sh / imgH, 0.12, 1.0);
  const x = clamp(cx / imgW - w * 0.5, 0, 1.0 - w);
  const y = clamp(cy / imgH - h * 0.5, 0, 1.0 - h);
  return { x, y, w, h };
}

/**
 * Estimates initial rectangular crop & facial landmark positions for any uploaded portrait.
 */
export async function autoEstimateConfig(img) {
  const w = img.naturalWidth || img.width || 512;
  const h = img.naturalHeight || img.height || 512;
  const imgAspect = w / Math.max(1, h);

  // Default vertical 3:4 portrait framing
  const targetAspect = imgAspect < 0.9 ? 0.72 : 0.78;
  let defaultH = imgAspect < 0.9 ? 0.74 : 0.88;
  let defaultW = (defaultH * h * targetAspect) / Math.max(1, w);
  if (defaultW > 0.92) {
    defaultW = 0.92;
    defaultH = clamp((defaultW * w) / (targetAspect * Math.max(1, h)), 0.2, 0.96);
  }
  const defaultCrop = {
    x: clamp(0.5 - defaultW * 0.5, 0, 1 - defaultW),
    y: clamp(imgAspect < 0.9 ? 0.04 : 0.06, 0, 1 - defaultH),
    w: defaultW,
    h: defaultH,
  };

  const fallback = {
    crop: defaultCrop,
    landmarks: {
      leftEye: { x: 0.39, y: 0.34 },
      rightEye: { x: 0.61, y: 0.34 },
      mouth: { x: 0.50, y: 0.52 },
      chin: { x: 0.50, y: 0.63 },
    },
  };

  // Smart lightweight luminance/alpha head-top heuristic when FaceDetector is unavailable
  try {
    const S = 96;
    const probe = document.createElement('canvas');
    probe.width = S;
    probe.height = S;
    const pctx = probe.getContext('2d', { willReadFrequently: true });
    pctx.clearRect(0, 0, S, S);
    pctx.drawImage(img, 0, 0, S, S);
    const pdata = pctx.getImageData(0, 0, S, S).data;

    let transCount = 0;
    for (let i = 0; i < S * S; i++) {
      if (pdata[i * 4 + 3] < 240) transCount++;
    }
    const useAlpha = transCount > S * S * 0.02;

    const isFg = (idx) => {
      const o = idx * 4;
      if (useAlpha) return pdata[o + 3] > 28;
      const lum = (0.299 * pdata[o] + 0.587 * pdata[o + 1] + 0.114 * pdata[o + 2]) / 255;
      return lum > 0.075;
    };

    let topRow = S;
    let botRow = -1;
    for (let y = 0; y < S; y++) {
      let rowHits = 0;
      for (let x = 0; x < S; x++) {
        if (isFg(y * S + x)) rowHits++;
      }
      if (rowHits >= 3) {
        if (topRow === S) topRow = y;
        botRow = y;
      }
    }

    if (botRow > topRow + 10) {
      const topY = topRow / S;
      const subjectH = (botRow - topRow) / S;
      const headBandEnd = Math.min(S - 1, Math.round(topRow + (botRow - topRow) * 0.28));
      let sumX = 0;
      let countX = 0;
      let minX = S;
      let maxX = 0;
      for (let y = topRow; y <= headBandEnd; y++) {
        for (let x = 0; x < S; x++) {
          if (isFg(y * S + x)) {
            sumX += x;
            countX++;
            if (x < minX) minX = x;
            if (x > maxX) maxX = x;
          }
        }
      }

      if (countX > 12) {
        const headCx = clamp(sumX / countX / S, 0.18, 0.82);
        const headSpanW = Math.max(0.14, (maxX - minX) / S);
        const headH = clamp(Math.max(subjectH * 0.28, headSpanW * 1.15), 0.18, 0.58);
        const rect = computeCropRect(w, h, defaultCrop);
        const toCrop = (ix, iy) => ({
          x: clamp((ix * w - rect.sx) / Math.max(1, rect.sw), 0.10, 0.90),
          y: clamp((iy * h - rect.sy) / Math.max(1, rect.sh), 0.08, 0.92),
        });
        const halfEye = clamp(headSpanW * 0.22, 0.04, 0.14);
        fallback.landmarks = {
          leftEye: toCrop(headCx - halfEye, topY + headH * 0.42),
          rightEye: toCrop(headCx + halfEye, topY + headH * 0.42),
          mouth: toCrop(headCx, topY + headH * 0.72),
          chin: toCrop(headCx, topY + headH * 0.90),
        };
      }
    }
  } catch {
    // Keep clean default fallback if probe fails
  }

  if (typeof window !== 'undefined' && 'FaceDetector' in window) {
    try {
      const detector = new window.FaceDetector({ fastMode: true, maxDetectedFaces: 1 });
      const faces = await Promise.race([
        detector.detect(img),
        new Promise((resolve) => setTimeout(() => resolve(null), 500)),
      ]);
      if (faces && faces.length > 0) {
        const box = faces[0].boundingBox;
        const faceSize = Math.max(box.width, box.height);
        const targetSw = clamp(faceSize * 1.75, w * 0.2, w * 0.96);
        const targetSh = clamp(targetSw / 0.72, h * 0.24, h * 0.96);
        const sw = Math.min(w, targetSh * 0.72);
        const sh = targetSh;

        const cw = clamp(sw / w, 0.14, 1.0);
        const ch = clamp(sh / h, 0.14, 1.0);
        const cx = (box.x + box.width * 0.5) / w;
        const cy = (box.y + box.height * 0.72) / h;
        const crop = {
          x: clamp(cx - cw * 0.5, 0, 1 - cw),
          y: clamp(cy - ch * 0.42, 0, 1 - ch),
          w: cw,
          h: ch,
        };
        const rect = computeCropRect(w, h, crop);

        const toCrop = (px, py) => ({
          x: clamp((px - rect.sx) / rect.sw, 0.08, 0.92),
          y: clamp((py - rect.sy) / rect.sh, 0.08, 0.92),
        });

        let leftEye = toCrop(box.x + box.width * 0.34, box.y + box.height * 0.36);
        let rightEye = toCrop(box.x + box.width * 0.66, box.y + box.height * 0.36);
        let mouth = toCrop(box.x + box.width * 0.5, box.y + box.height * 0.74);
        const chin = toCrop(box.x + box.width * 0.5, box.y + box.height * 0.98);

        if (Array.isArray(faces[0].landmarks)) {
          const eyes = [];
          for (const lm of faces[0].landmarks) {
            if (lm.type === 'eye' && lm.locations?.length) {
              eyes.push(toCrop(lm.locations[0].x, lm.locations[0].y));
            } else if (lm.type === 'mouth' && lm.locations?.length) {
              mouth = toCrop(lm.locations[0].x, lm.locations[0].y);
            }
          }
          if (eyes.length >= 2) {
            eyes.sort((a, b) => a.x - b.x);
            leftEye = eyes[0];
            rightEye = eyes[1];
          }
        }

        return {
          crop,
          landmarks: { leftEye, rightEye, mouth, chin },
        };
      }
    } catch {
      // Fall back cleanly if FaceDetector fails on this platform/image
    }
  }

  return fallback;
}

/**
 * Generates GPU-ready portrait & anatomical depth/rigging DataTextures for any aspect ratio.
 */
export function processPortraitToTextures(img, config) {
  const imgW = img.naturalWidth || img.width;
  const imgH = img.naturalHeight || img.height;
  const { sx, sy, sw, sh, aspect } = computeCropRect(imgW, imgH, config.crop);

  const texW = clamp(Math.round(320 * Math.sqrt(aspect)), 200, 384);
  const texH = clamp(Math.round(320 / Math.sqrt(aspect)), 200, 448);

  const canvas = document.createElement('canvas');
  canvas.width = texW;
  canvas.height = texH;
  const ctx = canvas.getContext('2d', { willReadFrequently: true });
  ctx.clearRect(0, 0, texW, texH);
  ctx.drawImage(img, sx, sy, sw, sh, 0, 0, texW, texH);

  const src = ctx.getImageData(0, 0, texW, texH).data;

  // Composite onto deep holo-dark backdrop for crisp sidebar thumbnail preview
  const prevCanvas = document.createElement('canvas');
  prevCanvas.width = texW;
  prevCanvas.height = texH;
  const prevCtx = prevCanvas.getContext('2d');
  prevCtx.fillStyle = '#040b14';
  prevCtx.fillRect(0, 0, texW, texH);
  prevCtx.drawImage(canvas, 0, 0);
  const previewDataUrl = prevCanvas.toDataURL('image/jpeg', 0.88);

  const total = texW * texH;
  const rawLuma = new Float32Array(total);
  const alphaArr = new Float32Array(total);
  let transparentCount = 0;

  for (let i = 0; i < total; i++) {
    const o = i * 4;
    const a = src[o + 3] / 255.0;
    alphaArr[i] = a;
    if (a < 0.95) transparentCount++;
    rawLuma[i] = ((0.299 * src[o] + 0.587 * src[o + 1] + 0.114 * src[o + 2]) / 255.0) * a;
  }
  const hasTransparency = transparentCount > total * 0.01;

  // Separable 5-tap Gaussian blur for smooth anatomical + luminance depth blending
  const tmpBlur = new Float32Array(total);
  const smoothLuma = new Float32Array(total);
  const k = [0.06, 0.24, 0.4, 0.24, 0.06];

  for (let y = 0; y < texH; y++) {
    const rowOff = y * texW;
    for (let x = 0; x < texW; x++) {
      let acc = 0;
      for (let d = -2; d <= 2; d++) {
        const xx = clamp(x + d, 0, texW - 1);
        acc += rawLuma[rowOff + xx] * k[d + 2];
      }
      tmpBlur[rowOff + x] = acc;
    }
  }
  for (let y = 0; y < texH; y++) {
    for (let x = 0; x < texW; x++) {
      let acc = 0;
      for (let d = -2; d <= 2; d++) {
        const yy = clamp(y + d, 0, texH - 1);
        acc += tmpBlur[yy * texW + x] * k[d + 2];
      }
      smoothLuma[y * texW + x] = acc;
    }
  }

  // Head coordinate frame in physical aspect-corrected space (nx * aspect, ny)
  const { leftEye, rightEye, mouth, chin } = config.landmarks;
  const eyeMidPx = ((leftEye.x + rightEye.x) * 0.5) * aspect;
  const eyeMidPy = (leftEye.y + rightEye.y) * 0.5;
  const edx = (rightEye.x - leftEye.x) * aspect;
  const edy = rightEye.y - leftEye.y;
  const iod = Math.max(0.06, Math.hypot(edx, edy));
  const cosR = edx / iod;
  const sinR = edy / iod;

  const toHeadLocal = (nx, ny) => {
    const dx = nx * aspect - eyeMidPx;
    const dy = ny - eyeMidPy;
    return {
      ux: (dx * cosR + dy * sinR) / iod,
      uy: (-dx * sinR + dy * cosR) / iod,
    };
  };

  const mouthLocal = toHeadLocal(mouth.x, mouth.y);
  const chinLocal = toHeadLocal(chin.x, chin.y);
  const leftEyeLocal = toHeadLocal(leftEye.x, leftEye.y);
  const rightEyeLocal = toHeadLocal(rightEye.x, rightEye.y);

  // Adaptive histogram normalization inside face ROI
  const hist = new Uint32Array(256);
  let roiCount = 0;
  for (let y = 0; y < texH; y++) {
    const ny = (y + 0.5) / texH;
    for (let x = 0; x < texW; x++) {
      const nx = (x + 0.5) / texW;
      const { ux, uy } = toHeadLocal(nx, ny);
      const d = Math.hypot(ux / 1.35, (uy - 0.38) / 1.75);
      if (d <= 1.0) {
        const bin = clamp(Math.floor(rawLuma[y * texW + x] * 255), 0, 255);
        hist[bin]++;
        roiCount++;
      }
    }
  }

  let loLuma = 0.06;
  let hiLuma = 0.92;
  if (roiCount > 40) {
    const loTarget = roiCount * 0.04;
    const hiTarget = roiCount * 0.985;
    let cum = 0;
    for (let b = 0; b < 256; b++) {
      cum += hist[b];
      if (cum >= loTarget) {
        loLuma = b / 255.0;
        break;
      }
    }
    cum = 0;
    for (let b = 0; b < 256; b++) {
      cum += hist[b];
      if (cum >= hiTarget) {
        hiLuma = b / 255.0;
        break;
      }
    }
    if (hiLuma - loLuma < 0.25) {
      loLuma = Math.max(0, loLuma - 0.12);
      hiLuma = Math.min(1, hiLuma + 0.12);
    }
  }

  const portraitData = new Uint8Array(total * 4);
  const depthData = new Uint8Array(total * 4);

  const noseTipY = mouthLocal.uy * 0.72;
  const mouthY = mouthLocal.uy;
  const chinY = Math.max(mouthY + 0.28, chinLocal.uy);

  for (let y = 0; y < texH; y++) {
    const ny = (y + 0.5) / texH;
    const ym = Math.max(0, y - 1);
    const yp = Math.min(texH - 1, y + 1);

    for (let x = 0; x < texW; x++) {
      const idx = y * texW + x;
      const nx = (x + 0.5) / texW;
      const xm = Math.max(0, x - 1);
      const xp = Math.min(texW - 1, x + 1);

      const luma = rawLuma[idx];
      const sLuma = smoothLuma[idx];

      // Enhanced contrast luminance
      const normL = clamp((luma - loLuma) / Math.max(0.15, hiLuma - loLuma), 0, 1);
      const enhLuma = clamp(Math.pow(normL, 0.88) * 0.94 + 0.06 * luma, 0, 1);

      // Sobel edge detector
      const tl = rawLuma[ym * texW + xm];
      const tc = rawLuma[ym * texW + x];
      const tr = rawLuma[ym * texW + xp];
      const ml = rawLuma[y * texW + xm];
      const mr = rawLuma[y * texW + xp];
      const bl = rawLuma[yp * texW + xm];
      const bc = rawLuma[yp * texW + x];
      const br = rawLuma[yp * texW + xp];

      const gx = -tl - 2 * ml - bl + tr + 2 * mr + br;
      const gy = -tl - 2 * tc - tr + bl + 2 * bc + br;
      const edgeMag = clamp(Math.hypot(gx, gy) * 1.45, 0, 1);
      const crispEdge = smoothstep(0.08, 0.62, edgeMag);

      // Head-aligned local coordinates
      const { ux, uy } = toHeadLocal(nx, ny);

      // Head + face envelope used only to anchor sculpted facial depth (no longer clips figure!)
      const faceRadY = uy < 0 ? 1.85 : Math.max(1.55, chinY + 0.22);
      const headEllip = Math.hypot(ux / 1.38, (uy - 0.16) / faceRadY);
      const headCore = 1.0 - smoothstep(0.84, 1.24, headEllip);

      // Foreground mask: pixel-exact alpha for transparent PNGs, full-figure preservation for opaque images
      const fgMask = hasTransparency
        ? alphaArr[idx]
        : smoothstep(0.012, 0.068, Math.max(luma, crispEdge * 0.75));

      // Anatomical 3D head-dome depth prior
      const domeR2 = (ux / 1.58) ** 2 + ((uy - 0.35) / 2.05) ** 2;
      const headDome = Math.sqrt(Math.max(0, 1.0 - Math.min(1.0, domeR2 * 0.78))) * 0.62;

      const noseXEnv = Math.exp(-((ux / 0.26) ** 2));
      const noseYEnv = smoothstep(-0.12, 0.22, uy) * (1.0 - smoothstep(noseTipY + 0.04, noseTipY + 0.28, uy));
      const noseTip = Math.exp(-((ux / 0.23) ** 2 + ((uy - noseTipY) / 0.20) ** 2));
      const noseRelief = noseXEnv * noseYEnv * 0.22 + noseTip * 0.18;

      const cheekL = Math.exp(-(((ux + 0.62) / 0.42) ** 2 + ((uy - 0.52) / 0.40) ** 2));
      const cheekR = Math.exp(-(((ux - 0.62) / 0.42) ** 2 + ((uy - 0.52) / 0.40) ** 2));
      const brow = Math.exp(-((ux / 0.85) ** 2 + ((uy + 0.20) / 0.18) ** 2)) * 0.09;

      const dLEye = Math.hypot((ux - leftEyeLocal.ux) / 0.32, (uy - leftEyeLocal.uy) / 0.20);
      const dREye = Math.hypot((ux - rightEyeLocal.ux) / 0.32, (uy - rightEyeLocal.uy) / 0.20);
      const socketRecess = (Math.exp(-(dLEye * dLEye)) + Math.exp(-(dREye * dREye))) * -0.09;
      const eyeballBulge =
        (Math.exp(-(((ux - leftEyeLocal.ux) / 0.14) ** 2 + ((uy - leftEyeLocal.uy) / 0.11) ** 2)) +
          Math.exp(-(((ux - rightEyeLocal.ux) / 0.14) ** 2 + ((uy - rightEyeLocal.uy) / 0.11) ** 2))) *
        0.045;

      const lipCenterX = mouthLocal.ux;
      const upperLip = Math.exp(-(((ux - lipCenterX) / 0.34) ** 2 + ((uy - (mouthY - 0.06)) / 0.09) ** 2)) * 0.11;
      const lowerLip = Math.exp(-(((ux - lipCenterX) / 0.30) ** 2 + ((uy - (mouthY + 0.08)) / 0.09) ** 2)) * 0.10;
      const chinBulge = Math.exp(-(((ux - chinLocal.ux * 0.6) / 0.42) ** 2 + ((uy - (chinY - 0.10)) / 0.26) ** 2)) * 0.13;

      // Wide continuous body curvature so extended hair, shoulders, and arms keep rich 3D depth
      const bodyCurve = Math.sqrt(Math.max(0, 1.0 - Math.min(1.0, ((nx - 0.5) / 0.75) ** 2))) * 0.34;
      const facialFeatures =
        (noseRelief + (cheekL + cheekR) * 0.09 + brow + socketRecess + eyeballBulge + upperLip + lowerLip + chinBulge) *
        headCore;

      const anatomicalDepth = clamp(Math.max(headDome * headCore, bodyCurve) + facialFeatures, 0, 1);

      const detailLuma = smoothstep(0.04, 0.92, sLuma);
      const hybridDepth = clamp(
        (anatomicalDepth * (0.35 + 0.33 * headCore) + detailLuma * (0.50 - 0.18 * headCore)) * (0.25 + 0.75 * fgMask),
        0,
        1
      );

      // Eye blink mask (G channel)
      const blinkLE = Math.exp(-(((ux - leftEyeLocal.ux) / 0.27) ** 2 + ((uy - leftEyeLocal.uy) / 0.135) ** 2));
      const blinkRE = Math.exp(-(((ux - rightEyeLocal.ux) / 0.27) ** 2 + ((uy - rightEyeLocal.uy) / 0.135) ** 2));
      const eyeBlinkMask = clamp(Math.max(blinkLE, blinkRE), 0, 1);

      // Jaw articulation weight (B channel): smooth hinged lower lip + chin without pulling neck/collar
      const jawTop = smoothstep(mouthY - 0.01, mouthY + 0.13, uy);
      const jawBottom = 1.0 - smoothstep(chinY + 0.02, chinY + 0.32, uy);
      const jawSide = Math.exp(-(((ux - mouthLocal.ux) / 0.54) ** 2));
      const jawWeight = clamp(jawTop * jawBottom * jawSide, 0, 1);

      // Head-torso decoupling mask (A channel): isolates head/neck micro-motion from anchored shoulders
      const headVertical = 1.0 - smoothstep(chinY + 0.06, chinY + 0.56, uy);
      const headHorizontal = 1.0 - smoothstep(1.18, 1.68, Math.abs(ux));
      const headMask = clamp(headVertical * headHorizontal, 0, 1);

      const o = idx * 4;
      portraitData[o] = Math.round(enhLuma * 255);
      portraitData[o + 1] = Math.round(crispEdge * 255);
      portraitData[o + 2] = Math.round(fgMask * 255);
      portraitData[o + 3] = Math.round(luma * 255);

      depthData[o] = Math.round(hybridDepth * 255);
      depthData[o + 1] = Math.round(eyeBlinkMask * 255);
      depthData[o + 2] = Math.round(jawWeight * 255);
      depthData[o + 3] = Math.round(headMask * 255);
    }
  }

  const portraitTex = new THREE.DataTexture(portraitData, texW, texH, THREE.RGBAFormat, THREE.UnsignedByteType);
  portraitTex.flipY = false;
  portraitTex.minFilter = THREE.LinearFilter;
  portraitTex.magFilter = THREE.LinearFilter;
  portraitTex.wrapS = THREE.ClampToEdgeWrapping;
  portraitTex.wrapT = THREE.ClampToEdgeWrapping;
  portraitTex.needsUpdate = true;

  const depthTex = new THREE.DataTexture(depthData, texW, texH, THREE.RGBAFormat, THREE.UnsignedByteType);
  depthTex.flipY = false;
  depthTex.minFilter = THREE.LinearFilter;
  depthTex.magFilter = THREE.LinearFilter;
  depthTex.wrapS = THREE.ClampToEdgeWrapping;
  depthTex.wrapT = THREE.ClampToEdgeWrapping;
  depthTex.needsUpdate = true;

  const faceMetrics = {
    iod,
    cosR,
    sinR,
    mouthToChin: Math.max(0.18, chinY - mouthY) * iod,
  };

  return { portraitTex, depthTex, previewDataUrl, aspect, faceMetrics };
}

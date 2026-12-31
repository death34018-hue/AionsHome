import './style.css';
import {
  AION_PRESET_CONFIG,
  applyAspectPreset,
  autoEstimateConfig,
  cloneConfig,
  computeCropRect,
  processPortraitToTextures,
  remapLandmarksForCrop,
} from './photoProcessor.js';
import { SpeechMotionEngine } from './speechEngine.js';
import { SciFiAmbientEngine } from './ambientAudio.js';
import { createAvatarController } from './avatarController.js';
import { startAvatarBridge } from './bridge.js';
import { SLOT_COUNT, deleteSlot, loadAllSlots, saveSlot } from './slotStore.js';
import { VikiHologramEngine } from './vikiEngine.js';

const viewportEl = document.getElementById('viewport');
const engine = new VikiHologramEngine(viewportEl);
const speech = new SpeechMotionEngine();
const ambient = new SciFiAmbientEngine();

// App portrait & 6-slot state
const ACTIVE_SLOT_STORAGE_KEY = 'viki_active_slot_id';
const slots = new Map();
let activeSlotId = 1;
let pendingUploadSlotId = null;
let saveTimer = null;
let lastPreviewDataUrl = '';
let isTransientPortrait = false;
let externalCharacterName = '';

let currentImage = null;
let currentIsPreset = true;
let currentConfig = cloneConfig(AION_PRESET_CONFIG);

// DOM references
const statusDotEl = document.getElementById('status-dot');
const statusTextEl = document.getElementById('status-text');
const controlPanelEl = document.getElementById('control-panel');
const panelToggleBtn = document.getElementById('btn-panel-toggle');
const collapseBtn = document.getElementById('btn-collapse');

const slotGridEl = document.getElementById('slot-grid');
const inputSlotName = document.getElementById('input-slot-name');
const btnSaveSlotName = document.getElementById('btn-save-slot-name');
const btnClearSlot = document.getElementById('btn-clear-slot');
const btnUploadPhoto = document.getElementById('btn-upload-photo');
const inputPhoto = document.getElementById('input-photo');
const btnOpenCalib = document.getElementById('btn-open-calibrator');
const hudToastEl = document.getElementById('hud-toast');

const btnSimSpeech = document.getElementById('btn-simulate-speech');
const simulateLabel = document.getElementById('simulate-label');
const btnDisperse = document.getElementById('btn-disperse');
const inputDialogue = document.getElementById('input-dialogue');
const btnSpeakLine = document.getElementById('btn-speak-line');
const chkTts = document.getElementById('chk-tts');
const btnMic = document.getElementById('btn-mic');
const btnBlink = document.getElementById('btn-blink');
const btnScan = document.getElementById('btn-scan');
const chkGaze = document.getElementById('chk-gaze');
const chkCore = document.getElementById('chk-core');
const chkLoopScan = document.getElementById('chk-loop-scan');
const chkTechHud = document.getElementById('chk-tech-hud');
const chkGlitch = document.getElementById('chk-glitch');
const chkEcoFps = document.getElementById('chk-eco-fps');
const chkAmbient = document.getElementById('chk-ambient');
const ambientStatusEl = document.getElementById('ambient-status');
const rngAmbientVol = document.getElementById('rng-ambient-vol');
const valAmbientVol = document.getElementById('val-ambient-vol');
const bridgeDotEl = document.getElementById('bridge-dot');
const bridgeStatusTextEl = document.getElementById('bridge-status-text');
const btnCopyApi = document.getElementById('btn-copy-api');

const btnFullscreen = document.getElementById('btn-fullscreen');
const btnHideHud = document.getElementById('btn-hide-hud');
const btnResetCam = document.getElementById('btn-reset-cam');
const dropOverlay = document.getElementById('drop-overlay');

// Calibrator DOM
const calibModal = document.getElementById('calibrator-modal');
const calibCanvas = document.getElementById('calibrator-canvas');
const calibCtx = calibCanvas.getContext('2d');
const valCropAspect = document.getElementById('val-crop-aspect');

let toastTimer = null;
function showToast(msg, isError = false) {
  if (!hudToastEl) return;
  hudToastEl.textContent = msg;
  hudToastEl.classList.toggle('error', Boolean(isError));
  hudToastEl.classList.remove('hidden');
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    hudToastEl.classList.add('hidden');
  }, 3200);
}

function readFileAsDataUrl(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(reader.error || new Error('FileReader failed'));
    reader.readAsDataURL(file);
  });
}

function createBuiltinSlot() {
  return {
    id: 1,
    name: 'Aion 预设',
    isBuiltin: true,
    imageDataUrl: null,
    thumbDataUrl: '',
    config: cloneConfig(AION_PRESET_CONFIG),
  };
}

function renderSlotGrid() {
  if (!slotGridEl) return;
  slotGridEl.innerHTML = '';

  for (let id = 1; id <= SLOT_COUNT; id++) {
    const slot = slots.get(id);
    const card = document.createElement('button');
    card.type = 'button';
    card.className = `slot-card${slot ? '' : ' empty'}${id === activeSlotId ? ' active' : ''}`;
    card.setAttribute('data-slot-id', String(id));

    const badge = document.createElement('span');
    badge.className = 'slot-badge';
    badge.textContent = String(id);
    card.appendChild(badge);

    if (slot) {
      const img = document.createElement('img');
      img.alt = slot.name || `槽位 ${id}`;
      img.src = slot.thumbDataUrl || '/aion-default.jpg';
      card.appendChild(img);

      const bar = document.createElement('span');
      bar.className = 'slot-name-bar';
      bar.textContent = slot.name || `形象 ${id}`;
      card.appendChild(bar);
      card.title = `点击切换到「${slot.name}」(快捷键 ${id})`;
    } else {
      const plus = document.createElement('span');
      plus.className = 'slot-empty-plus';
      plus.textContent = '+';
      const label = document.createElement('span');
      label.className = 'slot-empty-label';
      label.textContent = `槽位 ${id}`;
      card.appendChild(plus);
      card.appendChild(label);
      card.title = `点击上传照片到槽位 ${id}`;
    }

    card.addEventListener('click', () => {
      if (slots.has(id)) {
        activateSlot(id, { quickSwitch: true });
      } else {
        pendingUploadSlotId = id;
        inputPhoto.value = '';
        inputPhoto.click();
      }
    });

    slotGridEl.appendChild(card);
  }
}

function applyPortraitToEngine() {
  if (!currentImage) return;
  const { portraitTex, depthTex, previewDataUrl, aspect, faceMetrics } = processPortraitToTextures(
    currentImage,
    currentConfig
  );
  lastPreviewDataUrl = previewDataUrl;
  engine.setPortraitData(portraitTex, depthTex, currentConfig.landmarks, aspect, faceMetrics);

  const activeSlot = slots.get(activeSlotId);
  if (activeSlot && !isTransientPortrait) {
    activeSlot.thumbDataUrl = previewDataUrl;
    const activeImg = slotGridEl?.querySelector(`.slot-card[data-slot-id="${activeSlotId}"] img`);
    if (activeImg) activeImg.src = previewDataUrl;
  }
}

async function persistActiveSlotNow() {
  if (isTransientPortrait) return;
  const slot = slots.get(activeSlotId);
  if (!slot) return;
  slot.config = cloneConfig(currentConfig);
  if (lastPreviewDataUrl) slot.thumbDataUrl = lastPreviewDataUrl;
  await saveSlot({
    ...slot,
    config: cloneConfig(slot.config),
  });
}

function scheduleSaveActiveSlot() {
  if (saveTimer) clearTimeout(saveTimer);
  saveTimer = setTimeout(() => {
    saveTimer = null;
    persistActiveSlotNow().catch((err) => console.error('Failed to auto-save slot:', err));
  }, 220);
}

function flushSaveActiveSlot() {
  if (saveTimer) {
    clearTimeout(saveTimer);
    saveTimer = null;
  }
  persistActiveSlotNow().catch((err) => console.error('Failed to save slot:', err));
}

function loadImageUrl(url) {
  return new Promise((resolve, reject) => {
    const img = new Image();
    if (!url.startsWith('data:') && !url.startsWith('blob:')) {
      img.crossOrigin = 'anonymous';
    }
    img.onload = async () => {
      try {
        await img.decode?.();
      } catch {
        // Ignore decode rejection if image dimensions are already ready
      }
      resolve(img);
    };
    img.onerror = (err) => reject(err);
    img.src = url;
  });
}

async function activateSlot(slotId, { quickSwitch = true, silent = false } = {}) {
  const slot = slots.get(slotId);
  if (!slot) return false;

  activeSlotId = slotId;
  isTransientPortrait = false;
  externalCharacterName = '';
  try {
    localStorage.setItem(ACTIVE_SLOT_STORAGE_KEY, String(slotId));
  } catch {
    // ignore
  }

  if (inputSlotName) inputSlotName.value = slot.name || `形象 ${slotId}`;
  if (btnClearSlot) btnClearSlot.textContent = slotId === 1 ? '恢复默认' : '清空槽位';

  try {
    const srcUrl = slot.isBuiltin ? '/aion-default.jpg' : slot.imageDataUrl;
    const img = await loadImageUrl(srcUrl);
    currentImage = img;
    currentIsPreset = Boolean(slot.isBuiltin);
    currentConfig = cloneConfig(slot.config);
    applyPortraitToEngine();
    renderSlotGrid();
    syncCalibratorUI();
    if (quickSwitch) {
      engine.triggerQuickSwitch();
    }
    if (!silent) {
      showToast(`已切换至槽位 ${slotId} · ${slot.name}`);
    }
    return true;
  } catch (err) {
    console.error(`Failed to activate slot ${slotId}:`, err);
    showToast(`槽位 ${slotId} 加载失败`, true);
    return false;
  }
}

async function initSlots() {
  const saved = await loadAllSlots();
  slots.clear();
  for (const rec of saved) {
    if (rec && rec.id >= 1 && rec.id <= SLOT_COUNT && rec.config) {
      slots.set(rec.id, rec);
    }
  }
  if (!slots.has(1)) {
    slots.set(1, createBuiltinSlot());
  }

  let savedActive = 1;
  try {
    savedActive = parseInt(localStorage.getItem(ACTIVE_SLOT_STORAGE_KEY) || '1', 10);
  } catch {
    savedActive = 1;
  }
  const startId = slots.has(savedActive) ? savedActive : 1;
  renderSlotGrid();
  await activateSlot(startId, { quickSwitch: false, silent: true });
}

async function loadUserPhotoFile(file, explicitSlotId = null) {
  if (!file) return;
  const isImageType =
    file.type.startsWith('image/') ||
    file.type === '' ||
    /\.(png|jpe?g|webp|gif|bmp|avif|jfif)$/i.test(file.name || '');

  if (!isImageType) {
    showToast('请选择图片文件（JPG / PNG / WebP）', true);
    return;
  }

  const targetId = explicitSlotId ?? pendingUploadSlotId ?? activeSlotId;
  pendingUploadSlotId = null;

  showToast(`正在解析并存入槽位 ${targetId}…`);
  try {
    const dataUrl = await readFileAsDataUrl(file);
    const img = await loadImageUrl(dataUrl);
    const existing = slots.get(targetId);
    const cleanBase = (file.name || '').replace(/\.[^.]+$/, '').trim().slice(0, 14);
    const slotName =
      existing && !existing.isBuiltin && existing.name
        ? existing.name
        : cleanBase || `形象 ${targetId}`;

    activeSlotId = targetId;
    isTransientPortrait = false;
    externalCharacterName = '';
    try {
      localStorage.setItem(ACTIVE_SLOT_STORAGE_KEY, String(targetId));
    } catch {
      // ignore
    }

    currentImage = img;
    currentIsPreset = false;
    currentConfig = await autoEstimateConfig(img);

    const record = {
      id: targetId,
      name: slotName,
      isBuiltin: false,
      imageDataUrl: dataUrl,
      thumbDataUrl: '',
      config: cloneConfig(currentConfig),
    };
    slots.set(targetId, record);

    applyPortraitToEngine();
    record.thumbDataUrl = lastPreviewDataUrl;
    await saveSlot({ ...record, config: cloneConfig(record.config) });

    if (inputSlotName) inputSlotName.value = record.name;
    if (btnClearSlot) btnClearSlot.textContent = targetId === 1 ? '恢复默认' : '清空槽位';

    renderSlotGrid();
    syncCalibratorUI();
    engine.triggerAssembleFromCloud();
    showToast(`已存入槽位 ${targetId} · ${record.name}（可点校准对齐五官）`);
  } catch (err) {
    console.error('Failed to process uploaded photo:', err);
    showToast('照片解析失败，请换一张常见格式图片重试', true);
  }
}

let lastSpeechState = {
  simulating: false,
  phraseActive: false,
  micActive: false,
  audioActive: false,
  isSpeaking: false,
};
let isDispersedTarget = false;
let isDozingTarget = false;
let activePresenceState = 'idle';

function refreshHudStatus() {
  statusDotEl.classList.toggle('speaking', lastSpeechState.isSpeaking);
  if (isDispersedTarget) {
    statusTextEl.textContent = 'DISPERSED';
  } else if (lastSpeechState.audioActive) {
    statusTextEl.textContent = 'TTS AUDIO';
  } else if (lastSpeechState.micActive) {
    statusTextEl.textContent = 'VOICE REACTIVE';
  } else if (lastSpeechState.phraseActive || lastSpeechState.simulating) {
    statusTextEl.textContent = 'SPEAKING';
  } else if (activePresenceState === 'thinking' && engine.features.presenceState) {
    statusTextEl.textContent = 'THINKING';
  } else if (activePresenceState === 'listening' && engine.features.presenceState) {
    statusTextEl.textContent = 'LISTENING';
  } else if (isDozingTarget && engine.features.idleChoreography) {
    statusTextEl.textContent = 'LOW POWER';
  } else {
    statusTextEl.textContent = 'STANDBY';
  }
}

// Speech state feedback
speech.onStateChange = (st) => {
  lastSpeechState = st;
  btnSimSpeech.classList.toggle('active', st.simulating);
  simulateLabel.textContent = st.simulating ? '停止「假装说话」' : '开启「假装说话」';
  btnMic.classList.toggle('active', st.micActive);
  btnMic.textContent = st.micActive ? '关闭声控' : '麦克风声控';
  refreshHudStatus();
};

engine.onDisperseChange = (dispersed) => {
  isDispersedTarget = dispersed;
  btnDisperse.classList.toggle('active', dispersed);
  btnDisperse.textContent = dispersed ? '粒子汇聚 (D)' : '粒子散开 (D)';
  refreshHudStatus();
};

// Panel & HUD toggles
function setPanelCollapsed(collapsed) {
  controlPanelEl.classList.toggle('collapsed', collapsed);
}

panelToggleBtn.addEventListener('click', () => setPanelCollapsed(false));
collapseBtn.addEventListener('click', () => setPanelCollapsed(true));

btnHideHud.addEventListener('click', () => {
  document.body.classList.toggle('hud-hidden');
});

btnFullscreen.addEventListener('click', () => {
  if (!document.fullscreenElement) {
    document.documentElement.requestFullscreen?.().catch(() => {});
  } else {
    document.exitFullscreen?.().catch(() => {});
  }
});

btnResetCam.addEventListener('click', () => engine.resetCamera());

// Portrait & slot controls
async function saveActiveSlotName() {
  const slot = slots.get(activeSlotId);
  if (!slot || !inputSlotName) return;
  const nextName = inputSlotName.value.trim().slice(0, 16) || `形象 ${activeSlotId}`;
  slot.name = nextName;
  inputSlotName.value = nextName;
  await saveSlot({ ...slot, config: cloneConfig(slot.config) });
  renderSlotGrid();
  showToast(`槽位 ${activeSlotId} 已命名为「${nextName}」`);
}

btnSaveSlotName.addEventListener('click', () => {
  saveActiveSlotName();
});

inputSlotName.addEventListener('keydown', (e) => {
  if (e.key === 'Enter') {
    e.preventDefault();
    saveActiveSlotName();
  }
});

btnClearSlot.addEventListener('click', async () => {
  if (activeSlotId === 1) {
    await deleteSlot(1);
    slots.set(1, createBuiltinSlot());
    await activateSlot(1, { quickSwitch: true, silent: true });
    showToast('槽位 1 已恢复默认 Aion');
  } else {
    const clearedId = activeSlotId;
    await deleteSlot(clearedId);
    slots.delete(clearedId);
    const fallbackId = Array.from(slots.keys()).sort((a, b) => a - b)[0] || 1;
    if (!slots.has(fallbackId)) slots.set(1, createBuiltinSlot());
    await activateSlot(fallbackId, { quickSwitch: true, silent: true });
    showToast(`已清空槽位 ${clearedId}`);
  }
});

btnUploadPhoto.addEventListener('click', () => {
  pendingUploadSlotId = activeSlotId;
  inputPhoto.value = '';
  inputPhoto.click();
});
inputPhoto.addEventListener('change', async (e) => {
  const file = e.target.files?.[0];
  try {
    if (file) await loadUserPhotoFile(file);
  } finally {
    pendingUploadSlotId = null;
    inputPhoto.value = '';
  }
});

// Paste image support (Ctrl+V)
window.addEventListener('paste', (e) => {
  const items = e.clipboardData?.items;
  if (!items) return;
  for (const item of items) {
    if (item.type?.startsWith('image/')) {
      const file = item.getAsFile();
      if (file) {
        pendingUploadSlotId = null;
        loadUserPhotoFile(file);
        break;
      }
    }
  }
});

// Drag & Drop anywhere on window
let dragCounter = 0;
window.addEventListener('dragenter', (e) => {
  e.preventDefault();
  dragCounter++;
  dropOverlay.classList.remove('hidden');
});
window.addEventListener('dragleave', (e) => {
  e.preventDefault();
  dragCounter = Math.max(0, dragCounter - 1);
  if (dragCounter === 0) dropOverlay.classList.add('hidden');
});
window.addEventListener('dragover', (e) => e.preventDefault());
window.addEventListener('drop', (e) => {
  e.preventDefault();
  dragCounter = 0;
  dropOverlay.classList.add('hidden');
  const file = e.dataTransfer?.files?.[0];
  if (file) {
    pendingUploadSlotId = null;
    loadUserPhotoFile(file);
  }
});

// Speech & interaction controls
btnSimSpeech.addEventListener('click', () => {
  speech.toggleSimulatedSpeech();
});

btnDisperse.addEventListener('click', () => {
  engine.toggleDisperse();
});

btnSpeakLine.addEventListener('click', () => {
  avatarController.speakText(inputDialogue.value, { useVoice: chkTts.checked });
});

inputDialogue.addEventListener('keydown', (e) => {
  if (e.key === 'Enter') {
    avatarController.speakText(inputDialogue.value, { useVoice: chkTts.checked });
  }
});

document.querySelectorAll('.chip').forEach((chip) => {
  chip.addEventListener('click', () => {
    const line = chip.getAttribute('data-line') || '';
    inputDialogue.value = line;
    avatarController.speakText(line, { useVoice: chkTts.checked });
  });
});

btnMic.addEventListener('click', async () => {
  try {
    await speech.toggleMic();
  } catch (err) {
    alert(err?.message || '无法开启麦克风，请检查浏览器权限。');
  }
});

btnBlink.addEventListener('click', () => speech.triggerBlink());
btnScan.addEventListener('click', () => engine.triggerScanPulse());
chkGaze.addEventListener('change', (e) => {
  engine.params.gazeFollow = e.target.checked;
});
chkCore.addEventListener('change', (e) => {
  engine.updateParam('showCore', e.target.checked);
});
chkLoopScan.addEventListener('change', (e) => {
  engine.updateParam('loopScan', e.target.checked);
});
chkTechHud.addEventListener('change', (e) => {
  engine.updateParam('showTechHud', e.target.checked);
});
chkGlitch.addEventListener('change', (e) => {
  engine.updateParam('microGlitch', e.target.checked);
});
chkEcoFps?.addEventListener('change', (e) => {
  engine.updateParam('ecoFps', e.target.checked);
});

// Theme pills
document.querySelectorAll('.theme-pill').forEach((pill) => {
  pill.addEventListener('click', () => {
    document.querySelectorAll('.theme-pill').forEach((p) => p.classList.remove('active'));
    pill.classList.add('active');
    engine.setTheme(pill.getAttribute('data-theme'));
  });
});

// Parameter sliders
function bindSlider(rangeId, valId, paramKey) {
  const rangeEl = document.getElementById(rangeId);
  const valEl = document.getElementById(valId);
  rangeEl.addEventListener('input', () => {
    const val = parseFloat(rangeEl.value);
    valEl.textContent = val.toFixed(2);
    engine.updateParam(paramKey, val);
  });
}

bindSlider('rng-shard-scale', 'val-shard-scale', 'shardScale');
bindSlider('rng-expr-amp', 'val-expr-amp', 'expressionAmp');
bindSlider('rng-relief', 'val-relief', 'reliefDepth');
bindSlider('rng-brightness', 'val-brightness', 'brightness');
bindSlider('rng-bloom', 'val-bloom', 'bloomStrength');
bindSlider('rng-mouth-amp', 'val-mouth-amp', 'mouthAmp');
bindSlider('rng-core', 'val-core', 'coreEnergy');
bindSlider('rng-scan-speed', 'val-scan-speed', 'scanSpeed');
bindSlider('rng-scan-intensity', 'val-scan-intensity', 'scanIntensity');

// Keyboard shortcuts
window.addEventListener('keydown', (e) => {
  if (e.target && ['INPUT', 'TEXTAREA'].includes(e.target.tagName)) return;
  if (e.key === 'h' || e.key === 'H') {
    document.body.classList.toggle('hud-hidden');
  } else if (e.key === 'f' || e.key === 'F') {
    btnFullscreen.click();
  } else if (e.code === 'Space') {
    e.preventDefault();
    speech.toggleSimulatedSpeech();
  } else if (e.key === 'b' || e.key === 'B') {
    speech.triggerBlink();
  } else if (e.key === 'm' || e.key === 'M') {
    ambient.toggle().then((st) => {
      syncAmbientUI();
      showToast(st.enabled ? '科幻环境音已开启' : '科幻环境音已关闭');
    });
  } else if (e.key === 'd' || e.key === 'D') {
    engine.toggleDisperse();
  } else if (/^[1-6]$/.test(e.key)) {
    const id = parseInt(e.key, 10);
    if (slots.has(id)) {
      activateSlot(id, { quickSwitch: true });
    } else {
      showToast(`槽位 ${id} 还是空的，点击网格「+」即可上传照片`);
    }
  }
});

// ================= Interactive 2D Calibrator =================
const PIN_DEFS = [
  { key: 'leftEye', label: '左眼', color: '#56e8ff' },
  { key: 'rightEye', label: '右眼', color: '#6cffc0' },
  { key: 'mouth', label: '嘴部', color: '#ffbe55' },
  { key: 'chin', label: '下颌', color: '#ff6b8b' },
];

const HANDLE_CURSORS = {
  nw: 'nwse-resize',
  se: 'nwse-resize',
  ne: 'nesw-resize',
  sw: 'nesw-resize',
  n: 'ns-resize',
  s: 'ns-resize',
  e: 'ew-resize',
  w: 'ew-resize',
};

let calibLayout = { dx: 0, dy: 0, dw: 420, dh: 420 };
let activeDrag = null;

function getCropCanvasMetrics() {
  const iw = currentImage.naturalWidth || currentImage.width;
  const ih = currentImage.naturalHeight || currentImage.height;
  const rect = computeCropRect(iw, ih, currentConfig.crop);
  const { dx, dy, dw, dh } = calibLayout;
  const rx = dx + (rect.sx / iw) * dw;
  const ry = dy + (rect.sy / ih) * dh;
  const rw = (rect.sw / iw) * dw;
  const rh = (rect.sh / ih) * dh;
  const handles = [
    { id: 'nw', x: rx, y: ry },
    { id: 'n', x: rx + rw * 0.5, y: ry },
    { id: 'ne', x: rx + rw, y: ry },
    { id: 'e', x: rx + rw, y: ry + rh * 0.5 },
    { id: 'se', x: rx + rw, y: ry + rh },
    { id: 's', x: rx + rw * 0.5, y: ry + rh },
    { id: 'sw', x: rx, y: ry + rh },
    { id: 'w', x: rx, y: ry + rh * 0.5 },
  ];
  return { iw, ih, rect, rx, ry, rw, rh, handles };
}

function formatAspectLabel(aspect) {
  if (Math.abs(aspect - 9 / 16) < 0.04) return `9:16 竖屏长条 (${aspect.toFixed(2)})`;
  if (Math.abs(aspect - 3 / 4) < 0.05) return `3:4 竖版 (${aspect.toFixed(2)})`;
  if (Math.abs(aspect - 1) < 0.05) return `1:1 方形 (${aspect.toFixed(2)})`;
  if (aspect < 0.72) return `竖屏长条 (${aspect.toFixed(2)})`;
  if (aspect > 1.1) return `横版 (${aspect.toFixed(2)})`;
  return `自定义 (${aspect.toFixed(2)})`;
}

function syncCalibratorUI() {
  if (currentImage && valCropAspect) {
    const iw = currentImage.naturalWidth || currentImage.width;
    const ih = currentImage.naturalHeight || currentImage.height;
    const rect = computeCropRect(iw, ih, currentConfig.crop);
    valCropAspect.textContent = formatAspectLabel(rect.aspect);
  }
  if (!calibModal.classList.contains('hidden')) {
    drawCalibrator();
  }
}

function drawCalibrator() {
  if (!currentImage) return;
  const cw = calibCanvas.width;
  const ch = calibCanvas.height;
  calibCtx.clearRect(0, 0, cw, ch);

  const iw = currentImage.naturalWidth || currentImage.width;
  const ih = currentImage.naturalHeight || currentImage.height;
  const scale = Math.min((cw - 24) / iw, (ch - 24) / ih);
  const dw = iw * scale;
  const dh = ih * scale;
  const dx = (cw - dw) * 0.5;
  const dy = (ch - dh) * 0.5;
  calibLayout = { dx, dy, dw, dh };

  calibCtx.drawImage(currentImage, dx, dy, dw, dh);

  const { rx, ry, rw, rh, handles } = getCropCanvasMetrics();

  // Darken outside rectangular crop box
  calibCtx.fillStyle = 'rgba(1, 5, 12, 0.58)';
  calibCtx.fillRect(dx, dy, dw, ry - dy);
  calibCtx.fillRect(dx, ry + rh, dw, dy + dh - (ry + rh));
  calibCtx.fillRect(dx, ry, rx - dx, rh);
  calibCtx.fillRect(rx + rw, ry, dx + dw - (rx + rw), rh);

  // Crop border
  calibCtx.strokeStyle = '#68e4ff';
  calibCtx.lineWidth = 1.6;
  calibCtx.strokeRect(rx, ry, rw, rh);

  // Subtle rule-of-thirds / crosshair lines
  calibCtx.strokeStyle = 'rgba(104, 228, 255, 0.22)';
  calibCtx.lineWidth = 1;
  calibCtx.beginPath();
  calibCtx.moveTo(rx + rw * 0.5, ry);
  calibCtx.lineTo(rx + rw * 0.5, ry + rh);
  calibCtx.moveTo(rx, ry + rh * 0.5);
  calibCtx.lineTo(rx + rw, ry + rh * 0.5);
  calibCtx.stroke();

  // 8 resize handles
  for (const h of handles) {
    calibCtx.fillStyle = '#071829';
    calibCtx.strokeStyle = '#8ef0ff';
    calibCtx.lineWidth = 1.6;
    calibCtx.fillRect(h.x - 4.5, h.y - 4.5, 9, 9);
    calibCtx.strokeRect(h.x - 4.5, h.y - 4.5, 9, 9);
  }

  // Subtle dashed golden mouth-oval guide oriented along the eye line
  const lEye = currentConfig.landmarks.leftEye;
  const rEye = currentConfig.landmarks.rightEye;
  const mouthLm = currentConfig.landmarks.mouth;
  const iodPx = Math.max(14, Math.hypot((rEye.x - lEye.x) * rw, (rEye.y - lEye.y) * rh));
  const roll = Math.atan2((rEye.y - lEye.y) * rh, (rEye.x - lEye.x) * rw);
  calibCtx.save();
  calibCtx.translate(rx + mouthLm.x * rw, ry + mouthLm.y * rh);
  calibCtx.rotate(roll);
  calibCtx.setLineDash([4, 3]);
  calibCtx.strokeStyle = 'rgba(255, 190, 85, 0.78)';
  calibCtx.lineWidth = 1.4;
  calibCtx.beginPath();
  calibCtx.ellipse(0, 0, iodPx * 0.31, iodPx * 0.13, 0, 0, Math.PI * 2);
  calibCtx.stroke();
  calibCtx.restore();

  // Landmark pins
  for (const pin of PIN_DEFS) {
    const lm = currentConfig.landmarks[pin.key];
    const px = rx + lm.x * rw;
    const py = ry + lm.y * rh;

    calibCtx.beginPath();
    calibCtx.arc(px, py, 7, 0, Math.PI * 2);
    calibCtx.fillStyle = pin.color;
    calibCtx.fill();
    calibCtx.lineWidth = 2;
    calibCtx.strokeStyle = '#020812';
    calibCtx.stroke();

    calibCtx.font = '11px sans-serif';
    calibCtx.fillStyle = '#ffffff';
    calibCtx.fillText(pin.label, px + 10, py + 4);
  }
}

function getCanvasCoords(e) {
  const r = calibCanvas.getBoundingClientRect();
  return {
    x: ((e.clientX - r.left) / Math.max(1, r.width)) * calibCanvas.width,
    y: ((e.clientY - r.top) / Math.max(1, r.height)) * calibCanvas.height,
  };
}

function hitTestCalibrator(pt) {
  const { rx, ry, rw, rh, handles } = getCropCanvasMetrics();
  for (const pin of PIN_DEFS) {
    const lm = currentConfig.landmarks[pin.key];
    const px = rx + lm.x * rw;
    const py = ry + lm.y * rh;
    if (Math.hypot(pt.x - px, pt.y - py) <= 12) {
      return { type: 'pin', key: pin.key, cursor: 'grab' };
    }
  }
  for (const h of handles) {
    if (Math.hypot(pt.x - h.x, pt.y - h.y) <= 10) {
      return { type: 'handle', handle: h.id, cursor: HANDLE_CURSORS[h.id] };
    }
  }
  if (pt.x >= rx && pt.x <= rx + rw && pt.y >= ry && pt.y <= ry + rh) {
    return { type: 'crop', cursor: 'move' };
  }
  return { type: 'none', cursor: 'default' };
}

calibCanvas.addEventListener('pointerdown', (e) => {
  if (!currentImage) return;
  const pt = getCanvasCoords(e);
  const hit = hitTestCalibrator(pt);
  if (hit.type === 'none') return;

  const iw = currentImage.naturalWidth || currentImage.width;
  const ih = currentImage.naturalHeight || currentImage.height;
  const origRect = computeCropRect(iw, ih, currentConfig.crop);
  activeDrag = {
    ...hit,
    startX: pt.x,
    startY: pt.y,
    origRect,
    origLandmarks: cloneConfig(currentConfig).landmarks,
  };
  calibCanvas.setPointerCapture(e.pointerId);
  calibCanvas.style.cursor = hit.type === 'pin' ? 'grabbing' : hit.cursor;
});

calibCanvas.addEventListener('pointermove', (e) => {
  if (!currentImage) return;
  const pt = getCanvasCoords(e);
  if (!activeDrag) {
    calibCanvas.style.cursor = hitTestCalibrator(pt).cursor;
    return;
  }

  const iw = currentImage.naturalWidth || currentImage.width;
  const ih = currentImage.naturalHeight || currentImage.height;
  const { dw, dh } = calibLayout;

  if (activeDrag.type === 'pin') {
    const { rx, ry, rw, rh } = getCropCanvasMetrics();
    const lm = currentConfig.landmarks[activeDrag.key];
    lm.x = Math.max(0.04, Math.min(0.96, (pt.x - rx) / Math.max(1, rw)));
    lm.y = Math.max(0.04, Math.min(0.96, (pt.y - ry) / Math.max(1, rh)));
  } else {
    const du = (pt.x - activeDrag.startX) / Math.max(1, dw);
    const dv = (pt.y - activeDrag.startY) / Math.max(1, dh);
    const orig = activeDrag.origRect;
    const MIN = 0.14;
    let nx = orig.x;
    let ny = orig.y;
    let nw = orig.w;
    let nh = orig.h;

    if (activeDrag.type === 'crop') {
      nx = Math.max(0, Math.min(1.0 - orig.w, orig.x + du));
      ny = Math.max(0, Math.min(1.0 - orig.h, orig.y + dv));
    } else if (activeDrag.type === 'handle') {
      const h = activeDrag.handle;
      if (h.includes('w')) {
        nx = Math.max(0, Math.min(orig.x + orig.w - MIN, orig.x + du));
        nw = orig.x + orig.w - nx;
      }
      if (h.includes('e')) {
        nw = Math.max(MIN, Math.min(1.0 - orig.x, orig.w + du));
      }
      if (h.includes('n')) {
        ny = Math.max(0, Math.min(orig.y + orig.h - MIN, orig.y + dv));
        nh = orig.y + orig.h - ny;
      }
      if (h.includes('s')) {
        nh = Math.max(MIN, Math.min(1.0 - orig.y, orig.h + dv));
      }
    }

    const newCrop = { x: nx, y: ny, w: nw, h: nh };
    const newRect = computeCropRect(iw, ih, newCrop);
    currentConfig.crop = { x: newRect.x, y: newRect.y, w: newRect.w, h: newRect.h };
    currentConfig.landmarks = remapLandmarksForCrop(activeDrag.origLandmarks, orig, newRect);
    if (valCropAspect) valCropAspect.textContent = formatAspectLabel(newRect.aspect);
  }

  drawCalibrator();
  applyPortraitToEngine();
  scheduleSaveActiveSlot();
});

calibCanvas.addEventListener('pointerup', (e) => {
  if (activeDrag) {
    activeDrag = null;
    calibCanvas.releasePointerCapture?.(e.pointerId);
    calibCanvas.style.cursor = 'default';
    flushSaveActiveSlot();
  }
});

document.querySelectorAll('.aspect-btn').forEach((btn) => {
  btn.addEventListener('click', () => {
    if (!currentImage) return;
    const iw = currentImage.naturalWidth || currentImage.width;
    const ih = currentImage.naturalHeight || currentImage.height;
    const oldRect = computeCropRect(iw, ih, currentConfig.crop);
    const mode = btn.getAttribute('data-aspect');

    const newCrop =
      mode === 'full'
        ? { x: 0, y: 0, w: 1, h: 1 }
        : applyAspectPreset(iw, ih, currentConfig.crop, parseFloat(mode));
    const newRect = computeCropRect(iw, ih, newCrop);

    currentConfig.landmarks = remapLandmarksForCrop(currentConfig.landmarks, oldRect, newRect);
    currentConfig.crop = { x: newRect.x, y: newRect.y, w: newRect.w, h: newRect.h };

    syncCalibratorUI();
    applyPortraitToEngine();
    scheduleSaveActiveSlot();
  });
});

btnOpenCalib.addEventListener('click', () => {
  calibModal.classList.remove('hidden');
  syncCalibratorUI();
  drawCalibrator();
});

document.getElementById('btn-close-calibrator').addEventListener('click', () => {
  flushSaveActiveSlot();
  calibModal.classList.add('hidden');
});
document.getElementById('btn-done-calib').addEventListener('click', () => {
  flushSaveActiveSlot();
  calibModal.classList.add('hidden');
  showToast(`槽位 ${activeSlotId} 校准已自动保存`);
});

document.getElementById('btn-auto-detect').addEventListener('click', async () => {
  if (!currentImage) return;
  currentConfig = await autoEstimateConfig(currentImage);
  syncCalibratorUI();
  applyPortraitToEngine();
  scheduleSaveActiveSlot();
});

document.getElementById('btn-reset-calib').addEventListener('click', async () => {
  if (!currentImage) return;
  currentConfig = currentIsPreset ? cloneConfig(AION_PRESET_CONFIG) : await autoEstimateConfig(currentImage);
  syncCalibratorUI();
  applyPortraitToEngine();
  scheduleSaveActiveSlot();
});

// ================= Ambient Audio & External Companion Bridge =================
function syncAmbientUI() {
  const st = ambient.getState();
  if (chkAmbient) chkAmbient.checked = st.enabled;
  if (rngAmbientVol) rngAmbientVol.value = st.volume.toFixed(2);
  if (valAmbientVol) valAmbientVol.textContent = st.volume.toFixed(2);
  if (ambientStatusEl) {
    ambientStatusEl.classList.toggle('active', st.enabled && st.running);
    if (!st.enabled) {
      ambientStatusEl.textContent = '已静音';
    } else if (st.running) {
      ambientStatusEl.textContent = '循环播放中';
    } else {
      ambientStatusEl.textContent = '轻触屏幕唤醒';
    }
  }
}

ambient.onStateChange = () => {
  syncAmbientUI();
};

chkAmbient?.addEventListener('change', async (e) => {
  await ambient.setEnabled(e.target.checked);
  syncAmbientUI();
});

rngAmbientVol?.addEventListener('input', (e) => {
  const v = parseFloat(e.target.value);
  ambient.setVolume(v);
  if (valAmbientVol) valAmbientVol.textContent = v.toFixed(2);
});

syncAmbientUI();
ambient.armAutoUnlock();

function applyThemeSelection(themeKey) {
  const pills = document.querySelectorAll('.theme-pill');
  pills.forEach((p) => {
    p.classList.toggle('active', p.getAttribute('data-theme') === themeKey);
  });
  engine.setTheme(themeKey);
}

async function loadExternalImage(urlOrDataUrl, opts = {}) {
  const targetSlot = opts.saveToSlot ? parseInt(String(opts.saveToSlot), 10) : null;
  const img = await loadImageUrl(urlOrDataUrl);
  const est = await autoEstimateConfig(img);

  if (opts.crop) {
    est.crop = { ...est.crop, ...opts.crop };
  }
  if (opts.landmarks) {
    est.landmarks = { ...est.landmarks, ...opts.landmarks };
  }

  currentImage = img;
  currentIsPreset = false;
  currentConfig = cloneConfig(est);

  if (targetSlot && targetSlot >= 1 && targetSlot <= SLOT_COUNT) {
    isTransientPortrait = false;
    externalCharacterName = '';
    activeSlotId = targetSlot;
    try {
      localStorage.setItem(ACTIVE_SLOT_STORAGE_KEY, String(targetSlot));
    } catch {
      // ignore
    }
    const slotName = (opts.name || `形象 ${targetSlot}`).trim().slice(0, 16);
    const record = {
      id: targetSlot,
      name: slotName,
      isBuiltin: false,
      imageDataUrl: urlOrDataUrl,
      thumbDataUrl: '',
      config: cloneConfig(currentConfig),
    };
    slots.set(targetSlot, record);
    applyPortraitToEngine();
    record.thumbDataUrl = lastPreviewDataUrl;
    await saveSlot({ ...record, config: cloneConfig(record.config) });
    if (inputSlotName) inputSlotName.value = record.name;
    renderSlotGrid();
  } else {
    isTransientPortrait = true;
    externalCharacterName = (opts.name || '外部形象').trim().slice(0, 24);
    applyPortraitToEngine();
  }

  syncCalibratorUI();
  if (opts.quickSwitch !== false) {
    engine.triggerQuickSwitch();
  }
  return true;
}

const avatarController = createAvatarController({
  engine,
  speech,
  ambient,
  slotApi: {
    activateSlot,
    loadExternalImage,
    getSlotsSummary: () =>
      Array.from(slots.values())
        .sort((a, b) => a.id - b.id)
        .map((s) => ({
          id: s.id,
          name: s.name || `形象 ${s.id}`,
          isBuiltin: Boolean(s.isBuiltin),
          active: !isTransientPortrait && s.id === activeSlotId,
        })),
    getActiveMeta: () => {
      const slot = slots.get(activeSlotId);
      return {
        activeSlotId: isTransientPortrait ? null : activeSlotId,
        characterName: isTransientPortrait ? externalCharacterName || '外部形象' : slot?.name || `形象 ${activeSlotId}`,
        isTransient: isTransientPortrait,
        preferredTheme: isTransientPortrait ? null : slot?.preferredTheme || null,
        entranceStyle: isTransientPortrait ? null : slot?.entranceStyle || null,
      };
    },
  },
  uiApi: {
    setTheme: applyThemeSelection,
    setHudHidden: (hidden) => document.body.classList.toggle('hud-hidden', Boolean(hidden)),
    isHudHidden: () => document.body.classList.contains('hud-hidden'),
    setPanelCollapsed,
    isPanelCollapsed: () => controlPanelEl.classList.contains('collapsed'),
    setDialogueText: (text) => {
      if (inputDialogue) inputDialogue.value = String(text || '');
    },
    syncAmbientUI,
    syncFeaturesUI,
    syncPresenceUI,
    syncMoodUI,
  },
});

// ================= 6 Expressive FX UI & Independent Toggles =================
const FX_CHECKBOX_MAP = {
  presenceState: 'chk-fx-presence',
  moodSystem: 'chk-fx-mood',
  spatialSubtitle: 'chk-fx-subtitle',
  touchInteraction: 'chk-fx-touch',
  idleChoreography: 'chk-fx-idle',
  entranceEffect: 'chk-fx-entrance',
};

let selectedEntranceStyle = 'vortex';

function syncFeaturesUI(flags = avatarController.getFeatures()) {
  for (const [key, id] of Object.entries(FX_CHECKBOX_MAP)) {
    const chk = document.getElementById(id);
    if (chk) chk.checked = Boolean(flags[key]);
    const card = document.querySelector(`.fx-card[data-fx-card="${key}"]`);
    if (card) card.classList.toggle('disabled', !flags[key]);
  }
}

function syncPresenceUI(state = 'idle') {
  activePresenceState = state;
  document.querySelectorAll('[data-presence]').forEach((btn) => {
    btn.classList.toggle('active', btn.getAttribute('data-presence') === state);
  });
  refreshHudStatus();
}

function syncMoodUI(mood = 'calm') {
  document.querySelectorAll('[data-mood]').forEach((btn) => {
    btn.classList.toggle('active', btn.getAttribute('data-mood') === mood);
  });
}

function syncEntrancePillUI(style = 'vortex') {
  selectedEntranceStyle = style;
  document.querySelectorAll('[data-entrance]').forEach((btn) => {
    btn.classList.toggle('active', btn.getAttribute('data-entrance') === style);
  });
}

for (const [key, id] of Object.entries(FX_CHECKBOX_MAP)) {
  const chk = document.getElementById(id);
  chk?.addEventListener('change', (e) => {
    avatarController.setFeatures({ [key]: e.target.checked });
  });
}

document.querySelectorAll('[data-presence]').forEach((btn) => {
  btn.addEventListener('click', () => {
    avatarController.setPresence(btn.getAttribute('data-presence'));
  });
});

document.querySelectorAll('[data-mood]').forEach((btn) => {
  btn.addEventListener('click', () => {
    avatarController.setMood(btn.getAttribute('data-mood'));
  });
});

document.getElementById('btn-fx-sub-preview')?.addEventListener('click', () => {
  const line = (inputDialogue?.value || '').trim() || '逻辑校验完成，全息空间字幕已就绪。';
  avatarController.showSubtitle(line, { durationMs: 4200 });
});

document.getElementById('btn-fx-sub-clear')?.addEventListener('click', () => {
  avatarController.clearSubtitle();
});

document.getElementById('btn-fx-poke')?.addEventListener('click', () => {
  avatarController.triggerInteraction('poke');
});

document.getElementById('btn-fx-pat')?.addEventListener('click', () => {
  avatarController.triggerInteraction('pat');
});

document.getElementById('btn-fx-idle-act')?.addEventListener('click', () => {
  avatarController.triggerIdleAction('random');
});

document.getElementById('btn-fx-doze')?.addEventListener('click', () => {
  avatarController.triggerIdleAction('toggleDoze');
});

document.querySelectorAll('[data-entrance]').forEach((btn) => {
  btn.addEventListener('click', () => {
    const style = btn.getAttribute('data-entrance');
    syncEntrancePillUI(style);
    avatarController.triggerEntrance(style);
  });
});

document.getElementById('btn-bind-slot-style')?.addEventListener('click', async () => {
  if (isTransientPortrait) {
    showToast('当前为临时外部形象，请先切到 1~6 号槽位再绑定', true);
    return;
  }
  const slot = slots.get(activeSlotId);
  if (!slot) return;
  slot.preferredTheme = engine.params.theme;
  slot.entranceStyle = selectedEntranceStyle;
  await saveSlot({ ...slot, config: cloneConfig(slot.config) });
  showToast(`已将主题「${engine.params.theme}」与出场「${selectedEntranceStyle}」绑定到槽位 ${activeSlotId}`);
});

engine.onRequestBlink = () => speech.triggerBlink();
engine.onDozeChange = (dozing) => {
  isDozingTarget = Boolean(dozing);
  refreshHudStatus();
};
engine.onInteraction = (evt) => {
  ambient.playTransitionCue(evt.type === 'pat' ? 'pat' : 'poke');
  avatarController.emit('interaction', evt);
  const label = evt.type === 'pat' ? '摸头反馈' : '戳脸反馈';
  showToast(`${label} (${evt.zone}) · 已触发涟漪与事件回调`);
};

avatarController.on('characterChange', () => {
  const slot = !isTransientPortrait ? slots.get(activeSlotId) : null;
  if (slot?.entranceStyle) {
    syncEntrancePillUI(slot.entranceStyle);
  }
});

syncFeaturesUI();
syncPresenceUI(engine.presenceState);
syncMoodUI(engine.mood);

speech.onSpeechStart = () => avatarController.emit('speechStart', avatarController.getState());
speech.onSpeechEnd = () => avatarController.emit('speechEnd', avatarController.getState());

if (typeof window !== 'undefined') {
  window.VikiAvatar = avatarController;
}

const bridge = startAvatarBridge(avatarController, {
  onStatusChange: (status) => {
    const connected = status === 'connected';
    bridgeDotEl?.classList.toggle('connected', connected);
    if (bridgeStatusTextEl) {
      bridgeStatusTextEl.textContent = connected
        ? '桥接接口: 已连接本地 HTTP/SSE'
        : '桥接接口: 独立模式 (postMessage / JS API 可用)';
    }
  },
});

btnCopyApi?.addEventListener('click', async () => {
  const endpoint = `${window.location.origin}/api/command`;
  try {
    await navigator.clipboard.writeText(endpoint);
    showToast(`已复制接口地址: ${endpoint}`);
  } catch {
    showToast(`接口地址: ${endpoint}`);
  }
});

// ================= Animation Loop (Smart Eco Frame-Pacing) =================
const startTime = performance.now();
let lastRenderAt = startTime;
let lastPointerMoveAt = startTime;

const markInteractive = () => {
  lastPointerMoveAt = performance.now();
};
window.addEventListener('pointermove', markInteractive, { passive: true });
window.addEventListener('pointerdown', markInteractive, { passive: true });
window.addEventListener('keydown', markInteractive, { passive: true });

function animate(now) {
  requestAnimationFrame(animate);
  if (document.hidden) {
    lastRenderAt = now;
    return;
  }

  if (engine.params.ecoFps) {
    const isDispersing = engine.dispersePhase > 0.02 && engine.dispersePhase < 0.98;
    const isHighActivity =
      speech.state.isSpeaking ||
      isDispersing ||
      engine._entranceProgress < 0.99 ||
      engine._rippleTime >= 0 ||
      engine._listenBlend > 0.05 ||
      engine._thinkBlend > 0.05 ||
      now - lastPointerMoveAt < 2500 ||
      Boolean(engine.idleDirector.activeGesture);

    const minFrameMs = isHighActivity ? 1000 / 62 : 1000 / 31;
    if (now - lastRenderAt < minFrameMs) {
      return;
    }
  }

  const dt = Math.min(0.05, Math.max(0.001, (now - lastRenderAt) * 0.001));
  const elapsed = (now - startTime) * 0.001;
  lastRenderAt = now;

  const speechState = speech.update(dt, elapsed);
  ambient.update(dt, {
    isSpeaking: speechState.isSpeaking,
    speechEnergy: speechState.speechEnergy,
    disperseValue: engine.disperseValue,
  });
  engine.render(dt, elapsed, speechState);
}

initSlots().then(async () => {
  await bridge.applyUrlOverrides();
  avatarController.markReady();
});
requestAnimationFrame(animate);

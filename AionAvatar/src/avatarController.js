import { MOOD_PRESETS } from './vikiEngine.js';

const FEATURE_FLAGS_STORAGE_KEY = 'viki_feature_flags_v1';

export const DEFAULT_FEATURES = {
  presenceState: true,
  moodSystem: true,
  spatialSubtitle: true,
  touchInteraction: true,
  idleChoreography: true,
  entranceEffect: true,
};

function loadStoredFeatures() {
  try {
    const raw = localStorage.getItem(FEATURE_FLAGS_STORAGE_KEY);
    if (!raw) return { ...DEFAULT_FEATURES };
    const parsed = JSON.parse(raw);
    const out = { ...DEFAULT_FEATURES };
    for (const k of Object.keys(DEFAULT_FEATURES)) {
      if (typeof parsed?.[k] === 'boolean') {
        out[k] = parsed[k];
      }
    }
    return out;
  } catch {
    return { ...DEFAULT_FEATURES };
  }
}

function saveStoredFeatures(flags) {
  try {
    localStorage.setItem(FEATURE_FLAGS_STORAGE_KEY, JSON.stringify(flags));
  } catch {
    // ignore storage errors
  }
}

/**
 * Unified programmatic controller for external AI companion integration
 * and standalone manual controls with per-feature toggle flags.
 */
export function createAvatarController({ engine, speech, ambient, slotApi, uiApi }) {
  const listeners = new Map();
  let isReady = false;
  let moodTimer = null;
  const features = loadStoredFeatures();
  engine.setFeatures(features);

  function on(event, handler) {
    if (typeof handler !== 'function') return () => {};
    if (!listeners.has(event)) listeners.set(event, new Set());
    listeners.get(event).add(handler);
    return () => off(event, handler);
  }

  function off(event, handler) {
    const set = listeners.get(event);
    if (set) set.delete(handler);
  }

  function emit(event, detail = {}) {
    const set = listeners.get(event);
    if (!set) return;
    for (const fn of Array.from(set)) {
      try {
        fn(detail);
      } catch (err) {
        console.error(`[VikiAvatar] listener error for "${event}":`, err);
      }
    }
  }

  function getFeatures() {
    return { ...features };
  }

  function setFeatures(patch = {}) {
    if (!patch || typeof patch !== 'object') return getFeatures();
    for (const key of Object.keys(DEFAULT_FEATURES)) {
      if (patch[key] !== undefined) {
        features[key] = Boolean(patch[key]);
      }
    }
    saveStoredFeatures(features);
    engine.setFeatures(features);
    if (!features.moodSystem) {
      if (moodTimer) {
        clearTimeout(moodTimer);
        moodTimer = null;
      }
      ambient.setMoodShift(0);
    }
    uiApi.syncFeaturesUI?.(features);
    uiApi.syncPresenceUI?.(engine.presenceState);
    uiApi.syncMoodUI?.(engine.mood);
    emit('featuresChange', getFeatures());
    emit('stateChange', getState());
    return getFeatures();
  }

  function getCharacters() {
    return slotApi.getSlotsSummary();
  }

  function getState() {
    const meta = slotApi.getActiveMeta();
    return {
      ready: isReady,
      activeSlotId: meta.activeSlotId,
      characterName: meta.characterName,
      isTransient: meta.isTransient,
      theme: engine.params.theme,
      presence: engine.presenceState,
      mood: engine.mood,
      features: getFeatures(),
      isSpeaking: Boolean(speech.state.isSpeaking),
      audioActive: Boolean(speech.audioActive),
      phraseActive: Boolean(speech.phraseActive),
      simulating: Boolean(speech.simulating),
      micActive: Boolean(speech.micActive),
      dispersed: engine.disperseTarget >= 0.5,
      hudHidden: uiApi.isHudHidden(),
      panelCollapsed: uiApi.isPanelCollapsed(),
      ambient: ambient.getState(),
    };
  }

  function setTheme(themeKey) {
    if (!themeKey || typeof themeKey !== 'string') return getState();
    uiApi.setTheme(themeKey);
    const st = getState();
    emit('stateChange', st);
    return st;
  }

  function setPresence(state = 'idle') {
    if (!features.presenceState) {
      return { ok: false, skipped: true, reason: 'feature_disabled', state: getState() };
    }
    const next = engine.setPresence(state);
    uiApi.syncPresenceUI?.(next);
    const st = getState();
    emit('stateChange', st);
    return { ok: true, presence: next, state: st };
  }

  function setMood(moodKey = 'calm', options = {}) {
    if (!features.moodSystem) {
      return { ok: false, skipped: true, reason: 'feature_disabled', state: getState() };
    }
    if (moodTimer) {
      clearTimeout(moodTimer);
      moodTimer = null;
    }
    const applied = engine.setMood(moodKey);
    const preset = MOOD_PRESETS[applied] || MOOD_PRESETS.calm;
    ambient.setMoodShift(preset.chordShift || 0);
    uiApi.syncMoodUI?.(applied);

    const dur = Number(options?.durationMs);
    if (Number.isFinite(dur) && dur > 0 && applied !== 'calm') {
      moodTimer = setTimeout(() => {
        moodTimer = null;
        if (features.moodSystem) {
          setMood('calm');
        }
      }, dur);
    }

    const st = getState();
    emit('stateChange', st);
    return { ok: true, mood: applied, state: st };
  }

  function showSubtitle(text = '', options = {}) {
    if (!features.spatialSubtitle) {
      return { ok: false, skipped: true, reason: 'feature_disabled' };
    }
    const meta = slotApi.getActiveMeta();
    engine.setSubtitle(text, {
      speaker: options.speaker || meta.characterName,
      durationMs: options.durationMs,
    });
    return { ok: true };
  }

  function clearSubtitle() {
    engine.clearSubtitle();
    return { ok: true };
  }

  function triggerInteraction(type = 'poke', options = {}) {
    if (!features.touchInteraction) {
      return { ok: false, skipped: true, reason: 'feature_disabled' };
    }
    const evt = engine.triggerInteraction(type, { ...options, silent: true });
    if (evt) {
      ambient.playTransitionCue(evt.type === 'pat' ? 'pat' : 'poke');
      emit('interaction', evt);
    }
    return { ok: Boolean(evt), interaction: evt };
  }

  function triggerIdleAction(action = 'random') {
    if (!features.idleChoreography) {
      return { ok: false, skipped: true, reason: 'feature_disabled' };
    }
    const act = engine.triggerIdleAction(action);
    if (act === 'wake') {
      ambient.playTransitionCue('wake');
    } else if (act === 'doze') {
      ambient.playTransitionCue('disperse');
    }
    return { ok: Boolean(act), action: act, state: getState() };
  }

  function triggerEntrance(style = 'vortex') {
    if (!features.entranceEffect) {
      engine.triggerQuickSwitch();
      return { ok: false, skipped: true, reason: 'feature_disabled' };
    }
    const applied = engine.triggerEntrance(style);
    if (applied === 'print') ambient.playTransitionCue('print');
    else if (applied === 'rain') ambient.playTransitionCue('rain');
    else ambient.playTransitionCue('switch');
    return { ok: true, style: applied, state: getState() };
  }

  async function switchCharacter(target, options = {}) {
    const opts =
      target && typeof target === 'object' && !Array.isArray(target)
        ? { ...target, ...options }
        : { ...(options || {}), target };

    engine.notifyActivity();
    const wasDispersed = engine.disperseTarget >= 0.5;
    const quickSwitch = opts.quickSwitch !== false;
    const rawSlot = opts.slot ?? opts.slotId ?? (typeof opts.target === 'number' ? opts.target : null);
    const rawName =
      opts.name ??
      opts.character ??
      (typeof opts.target === 'string' ? opts.target : null);

    let switched = false;

    if (opts.imageUrl || opts.imageDataUrl) {
      const src = opts.imageDataUrl || opts.imageUrl;
      switched = await slotApi.loadExternalImage(src, {
        name: rawName || '外部形象',
        saveToSlot: opts.saveToSlot ?? null,
        crop: opts.crop,
        landmarks: opts.landmarks,
        quickSwitch,
      });
    } else {
      const list = slotApi.getSlotsSummary();
      let targetSlotId = null;

      if (rawSlot !== null && rawSlot !== undefined) {
        const num = parseInt(String(rawSlot), 10);
        if (Number.isFinite(num)) {
          targetSlotId = num;
        }
      } else {
        const seen = new Set();
        const candidates = [];
        const rawCandidates = [
          ...(Array.isArray(opts.candidates) ? opts.candidates : []),
          rawName,
        ];
        for (const item of rawCandidates) {
          if (item === null || item === undefined) continue;
          const trimmed = String(item).trim();
          if (!trimmed) continue;
          const lower = trimmed.toLowerCase();
          if (seen.has(lower)) continue;
          seen.add(lower);
          candidates.push(trimmed);
        }

        for (const candidate of candidates) {
          if (/^[1-6]$/.test(candidate)) {
            targetSlotId = parseInt(candidate, 10);
            break;
          }
        }

        if (targetSlotId === null) {
          for (const candidate of candidates) {
            const lower = candidate.toLowerCase();
            const exact = list.find((s) => (s.name || '').trim().toLowerCase() === lower);
            if (exact) {
              targetSlotId = exact.id;
              break;
            }
          }
        }

        if (targetSlotId === null) {
          for (const candidate of candidates) {
            const lower = candidate.toLowerCase();
            const partial = list.find((s) => (s.name || '').toLowerCase().includes(lower));
            if (partial) {
              targetSlotId = partial.id;
              break;
            }
          }
        }
      }

      if (targetSlotId === null && opts.fallbackSlot !== undefined && opts.fallbackSlot !== null) {
        const fb = parseInt(String(opts.fallbackSlot), 10);
        if (Number.isFinite(fb) && list.some((s) => s.id === fb)) {
          targetSlotId = fb;
        }
      }

      const currentMeta = slotApi.getActiveMeta();
      if (
        opts.skipIfSame &&
        targetSlotId !== null &&
        !currentMeta.isTransient &&
        currentMeta.activeSlotId === targetSlotId
      ) {
        if (opts.theme && opts.theme !== engine.params.theme) {
          uiApi.setTheme(opts.theme);
        }
        if (wasDispersed) {
          setDispersed(false);
        }
        return { ok: true, unchanged: true, reassembled: wasDispersed, state: getState() };
      }

      if (targetSlotId !== null) {
        switched = await slotApi.activateSlot(targetSlotId, {
          quickSwitch: !wasDispersed && quickSwitch,
          silent: true,
        });
      }
    }

    const activeMeta = slotApi.getActiveMeta();
    const effectiveTheme =
      opts.theme || (features.entranceEffect ? activeMeta.preferredTheme : null);
    if (effectiveTheme) {
      uiApi.setTheme(effectiveTheme);
    }

    if (switched) {
      const entStyle =
        opts.entranceStyle ||
        opts.entrance ||
        (features.entranceEffect ? activeMeta.entranceStyle : null);
      if (features.entranceEffect && entStyle) {
        const applied = engine.triggerEntrance(entStyle);
        if (applied === 'print') ambient.playTransitionCue('print');
        else if (applied === 'rain') ambient.playTransitionCue('rain');
        else ambient.playTransitionCue('switch');
      } else {
        if (engine.disperseTarget >= 0.5) {
          engine.setDispersed(false);
        }
        ambient.playTransitionCue('switch');
      }
    }

    const st = getState();
    emit('characterChange', st);
    emit('stateChange', st);
    return { ok: switched, state: st };
  }

  async function _applyPreSpeechContext(opts) {
    if (!opts || typeof opts !== 'object') return;
    engine.notifyActivity();
    if (
      opts.character !== undefined ||
      opts.candidates !== undefined ||
      opts.fallbackSlot !== undefined ||
      opts.slot !== undefined ||
      opts.slotId !== undefined ||
      opts.imageUrl !== undefined ||
      opts.imageDataUrl !== undefined
    ) {
      await switchCharacter({
        character: opts.character,
        candidates: opts.candidates,
        fallbackSlot: opts.fallbackSlot,
        skipIfSame: opts.skipIfSame,
        slot: opts.slot ?? opts.slotId,
        imageUrl: opts.imageUrl,
        imageDataUrl: opts.imageDataUrl,
        theme: opts.theme,
        entranceStyle: opts.entranceStyle,
        quickSwitch: opts.quickSwitch,
      });
    } else if (opts.theme) {
      setTheme(opts.theme);
    }

    if (engine.disperseTarget >= 0.5) {
      setDispersed(false);
    }

    if (opts.mood && features.moodSystem) {
      setMood(opts.mood, { durationMs: opts.moodDurationMs });
    }
  }

  async function speakAudio(sourceOrPayload, options = {}) {
    let source = sourceOrPayload;
    let opts = options || {};
    if (
      sourceOrPayload &&
      typeof sourceOrPayload === 'object' &&
      !(typeof Blob !== 'undefined' && sourceOrPayload instanceof Blob) &&
      !(sourceOrPayload instanceof ArrayBuffer) &&
      !ArrayBuffer.isView(sourceOrPayload) &&
      !(typeof HTMLAudioElement !== 'undefined' && sourceOrPayload instanceof HTMLAudioElement)
    ) {
      opts = { ...sourceOrPayload, ...opts };
      if (opts.audioBase64) {
        const mime = opts.mimeType || 'audio/mpeg';
        source = opts.audioBase64.startsWith('data:')
          ? opts.audioBase64
          : `data:${mime};base64,${opts.audioBase64}`;
      } else {
        source = opts.url || opts.audioUrl || opts.src;
      }
    }

    await _applyPreSpeechContext(opts);
    const subText = opts.subtitle ?? opts.text;
    if (subText && features.spatialSubtitle) {
      showSubtitle(subText, { durationMs: opts.durationMs, speaker: opts.speaker });
    }
    return speech.playAudio(source, {
      volume: opts.volume,
      base64: Boolean(opts.base64),
    });
  }

  async function speakText(textOrPayload, options = {}) {
    let text = textOrPayload;
    let opts = options || {};
    if (textOrPayload && typeof textOrPayload === 'object') {
      opts = { ...textOrPayload, ...opts };
      text = opts.text ?? opts.line ?? '';
    }
    await _applyPreSpeechContext(opts);
    const clean = String(text || '');
    uiApi.setDialogueText?.(clean);
    if (clean && features.spatialSubtitle) {
      showSubtitle(opts.subtitle ?? clean, {
        durationMs: opts.durationMs,
        speaker: opts.speaker,
      });
    }
    return speech.speakText(clean, {
      useVoice: Boolean(opts.useVoice),
      durationMs: opts.durationMs,
    });
  }

  async function setSpeaking(active, options = {}) {
    const enabled = Boolean(active);
    if (!enabled) {
      speech.stopAll();
      const st = getState();
      emit('stateChange', st);
      return st;
    }
    await _applyPreSpeechContext(options);
    if ((options.subtitle || options.text) && features.spatialSubtitle) {
      showSubtitle(options.subtitle || options.text, {
        durationMs: options.durationMs,
        speaker: options.speaker,
      });
    }
    speech.setSimulatedSpeech(true);
    const st = getState();
    emit('stateChange', st);
    return st;
  }

  function setSpeechLevel(level, mouthWide = 0, ttlMs = 350, options = {}) {
    engine.notifyActivity();
    speech.setSpeechLevel(level, mouthWide, ttlMs, options);
  }

  function stopSpeaking(options = {}) {
    speech.stopAll();
    if (options?.clearSubtitle) {
      clearSubtitle();
    }
    if (options?.disperse) {
      return setDispersed(true);
    }
    const st = getState();
    emit('stateChange', st);
    return st;
  }

  function setDispersed(dispersed) {
    engine.notifyActivity();
    const next = Boolean(dispersed);
    engine.setDispersed(next);
    if (next) ambient.playTransitionCue('disperse');
    const st = getState();
    emit('stateChange', st);
    return st;
  }

  function triggerScan() {
    engine.notifyActivity();
    engine.triggerScanPulse();
    return getState();
  }

  function triggerBlink() {
    speech.triggerBlink();
    return getState();
  }

  function resetCamera() {
    engine.resetCamera();
    return getState();
  }

  function setHudHidden(hidden) {
    uiApi.setHudHidden(Boolean(hidden));
    const st = getState();
    emit('stateChange', st);
    return st;
  }

  function setPanelCollapsed(collapsed) {
    uiApi.setPanelCollapsed(Boolean(collapsed));
    const st = getState();
    emit('stateChange', st);
    return st;
  }

  async function setAmbient({ enabled, volume } = {}) {
    if (volume !== undefined) {
      ambient.setVolume(volume);
    }
    if (enabled !== undefined) {
      await ambient.setEnabled(Boolean(enabled));
    }
    uiApi.syncAmbientUI?.();
    const st = getState();
    emit('stateChange', st);
    return st;
  }

  async function dispatch(action, payload = {}) {
    const p = payload && typeof payload === 'object' ? payload : {};
    switch (action) {
      case 'setFeatures':
        return setFeatures(p.features && typeof p.features === 'object' ? p.features : p);
      case 'getFeatures':
        return getFeatures();
      case 'setPresence':
        return setPresence(p.state ?? p.presence ?? p.value ?? 'idle');
      case 'setMood':
        return setMood(p.mood ?? p.value ?? 'calm', p);
      case 'showSubtitle':
        return showSubtitle(p.text ?? p.subtitle ?? '', p);
      case 'clearSubtitle':
        return clearSubtitle();
      case 'triggerInteraction':
        return triggerInteraction(p.type ?? p.kind ?? 'poke', p);
      case 'triggerIdleAction':
        return triggerIdleAction(p.action ?? p.type ?? 'random');
      case 'triggerEntrance':
        return triggerEntrance(p.style ?? p.entranceStyle ?? 'vortex');
      case 'switchCharacter':
        return switchCharacter(p);
      case 'speakAudio':
        return speakAudio(p);
      case 'speakText':
        return speakText(p);
      case 'setSpeaking':
        return setSpeaking(p.active ?? true, p);
      case 'setSpeechLevel':
        setSpeechLevel(p.level ?? 0, p.mouthWide ?? 0, p.ttlMs ?? 350, {
          mouthRound: p.mouthRound,
          mouthPress: p.mouthPress,
        });
        return getState();
      case 'stopSpeaking':
        return stopSpeaking(p);
      case 'setTheme':
        return setTheme(p.theme ?? p.themeKey ?? p.value);
      case 'setDispersed':
        return setDispersed(p.dispersed ?? p.active ?? true);
      case 'triggerScan':
        return triggerScan();
      case 'triggerBlink':
        return triggerBlink();
      case 'resetCamera':
        return resetCamera();
      case 'setHudHidden':
        return setHudHidden(p.hidden ?? true);
      case 'setPanelCollapsed':
        return setPanelCollapsed(p.collapsed ?? true);
      case 'setAmbient':
        return setAmbient(p);
      case 'getState':
        return getState();
      case 'getCharacters':
        return getCharacters();
      default:
        throw new Error(`Unknown VikiAvatar action: ${action}`);
    }
  }

  function markReady() {
    isReady = true;
    const st = getState();
    emit('ready', st);
    emit('stateChange', st);
  }

  return {
    on,
    off,
    emit,
    markReady,
    getState,
    getCharacters,
    getFeatures,
    setFeatures,
    setPresence,
    setMood,
    showSubtitle,
    clearSubtitle,
    triggerInteraction,
    triggerIdleAction,
    triggerEntrance,
    switchCharacter,
    speakAudio,
    speakText,
    setSpeaking,
    setSpeechLevel,
    stopSpeaking,
    setTheme,
    setDispersed,
    triggerScan,
    triggerBlink,
    resetCamera,
    setHudHidden,
    setPanelCollapsed,
    setAmbient,
    dispatch,
  };
}

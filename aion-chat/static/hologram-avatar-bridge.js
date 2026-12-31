(function(root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root && !root.AionHologramAvatar) {
    const instance = api.createHologramAvatarBridge({
      fetchImpl: typeof root.fetch === 'function' ? (...args) => root.fetch(...args) : null,
      setTimeoutImpl: typeof root.setTimeout === 'function' ? (...args) => root.setTimeout(...args) : setTimeout,
      clearTimeoutImpl: typeof root.clearTimeout === 'function' ? (...args) => root.clearTimeout(...args) : clearTimeout,
    });
    root.AionHologramAvatar = instance;
    if (typeof root.addEventListener === 'function') {
      root.addEventListener('pagehide', () => instance.notifyTTSEnd({ immediate: true }));
    }
  }
})(typeof window !== 'undefined' ? window : null, function() {
  function normalizeSpeaker(speaker) {
    return String(speaker || '').trim().toLowerCase() === 'connor' ? 'connor' : 'aion';
  }

  function resolveDurationMs(durationMs, audio) {
    const explicit = Number(durationMs);
    if (Number.isFinite(explicit) && explicit > 0) {
      return Math.round(explicit);
    }
    const audioDur = Number(audio?.duration);
    if (Number.isFinite(audioDur) && audioDur > 0.1) {
      return Math.round(audioDur * 1000);
    }
    return null;
  }

  function createHologramAvatarBridge(options = {}) {
    const fetchImpl = options.fetchImpl || null;
    const setTimeoutImpl = options.setTimeoutImpl || setTimeout;
    const clearTimeoutImpl = options.clearTimeoutImpl || clearTimeout;
    const endpoint = options.endpoint || '/api/hologram-avatar/tts';
    const stopDebounceMs = options.stopDebounceMs ?? 120;

    let stopTimer = null;

    function clearStopTimer() {
      if (stopTimer !== null) {
        clearTimeoutImpl(stopTimer);
        stopTimer = null;
      }
    }

    function postEvent(body) {
      if (typeof fetchImpl !== 'function') return;
      try {
        const result = fetchImpl(endpoint, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        });
        if (result && typeof result.catch === 'function') {
          result.catch(() => {});
        }
      } catch (_) {
        // Fail-open: never disturb TTS playback when avatar relay is unavailable.
      }
    }

    function notifyTTSStart(params = {}) {
      clearStopTimer();
      const speaker = normalizeSpeaker(params.speaker);
      const speakerName = String(params.speakerName || '').trim();
      const text = String(params.text || '').trim();
      const durationMs = resolveDurationMs(params.durationMs, params.audio);
      postEvent({
        event: 'start',
        speaker,
        speaker_name: speakerName,
        text,
        duration_ms: durationMs,
      });
    }

    function notifyTTSEnd(optionsArg = {}) {
      clearStopTimer();
      const immediate = Boolean(optionsArg?.immediate);
      if (immediate) {
        postEvent({ event: 'stop' });
        return;
      }
      stopTimer = setTimeoutImpl(() => {
        stopTimer = null;
        postEvent({ event: 'stop' });
      }, stopDebounceMs);
    }

    return {
      normalizeSpeaker,
      notifyTTSStart,
      notifyTTSEnd,
    };
  }

  return {
    normalizeSpeaker,
    createHologramAvatarBridge,
  };
});

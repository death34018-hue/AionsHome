/**
 * External control bridge for URL embed params, iframe/popup postMessage,
 * and Vite local HTTP/SSE streaming commands.
 */
export function startAvatarBridge(controller, { onStatusChange } = {}) {
  let statePushTimer = null;
  let reconnectTimer = null;
  let eventSource = null;
  let failCount = 0;
  let destroyed = false;

  const isFileProtocol = typeof window !== 'undefined' && window.location.protocol === 'file:';
  const params =
    typeof window !== 'undefined' ? new URLSearchParams(window.location.search) : new URLSearchParams();

  async function applyUrlOverrides() {
    const embed = params.get('embed');
    const hud = params.get('hud');
    const panel = params.get('panel');
    const slot = params.get('slot');
    const character = params.get('character');
    const theme = params.get('theme');
    const ambient = params.get('ambient');
    const volume = params.get('volume');
    const mood = params.get('mood');
    const presence = params.get('presence');

    const featurePatch = {};
    const paramToFlag = {
      presence: null,
      subtitle: 'spatialSubtitle',
      idle: 'idleChoreography',
      touch: 'touchInteraction',
      entrance: 'entranceEffect',
      moodfx: 'moodSystem',
    };
    for (const [qp, flag] of Object.entries(paramToFlag)) {
      const val = params.get(qp);
      if (flag && val !== null) {
        featurePatch[flag] = !(val === '0' || val === 'false');
      }
    }
    if (Object.keys(featurePatch).length > 0) {
      controller.setFeatures(featurePatch);
    }

    if (embed === '1' || embed === 'true') {
      controller.setPanelCollapsed(true);
      if (hud === null) {
        controller.setHudHidden(false);
      }
    }
    if (hud !== null) {
      controller.setHudHidden(hud === '0' || hud === 'false');
    }
    if (panel !== null) {
      controller.setPanelCollapsed(panel === '0' || panel === 'false');
    }
    if (theme) {
      controller.setTheme(theme);
    }
    if (ambient !== null || volume !== null) {
      await controller.setAmbient({
        enabled: ambient !== null ? !(ambient === '0' || ambient === 'false') : undefined,
        volume: volume !== null ? parseFloat(volume) : undefined,
      });
    }
    if (slot || character) {
      await controller.switchCharacter({
        slot: slot || undefined,
        character: character || undefined,
        quickSwitch: false,
      });
    }
    if (mood) {
      controller.setMood(mood);
    }
    if (presence && ['idle', 'listening', 'thinking'].includes(presence)) {
      controller.setPresence(presence);
    }
  }

  function postToTargets(type, detail) {
    if (typeof window === 'undefined') return;
    const msg = { source: 'viki-avatar', type, detail };
    try {
      if (window.parent && window.parent !== window) {
        window.parent.postMessage(msg, '*');
      }
    } catch {
      // ignore cross-origin postMessage restrictions
    }
    try {
      if (window.opener && !window.opener.closed) {
        window.opener.postMessage(msg, '*');
      }
    } catch {
      // ignore
    }
  }

  function schedulePushSnapshot() {
    if (isFileProtocol || params.get('bridge') === '0') return;
    if (statePushTimer) clearTimeout(statePushTimer);
    statePushTimer = setTimeout(() => {
      statePushTimer = null;
      fetch('/api/state', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          state: controller.getState(),
          characters: controller.getCharacters(),
        }),
      }).catch(() => {});
    }, 120);
  }

  // Subscribe to controller lifecycle & forward events
  const unsubReady = controller.on('ready', (st) => {
    postToTargets('ready', st);
    schedulePushSnapshot();
  });
  const unsubSpeechStart = controller.on('speechStart', (st) => {
    postToTargets('speechStart', st);
    schedulePushSnapshot();
  });
  const unsubSpeechEnd = controller.on('speechEnd', (st) => {
    postToTargets('speechEnd', st);
    schedulePushSnapshot();
  });
  const unsubChar = controller.on('characterChange', (st) => {
    postToTargets('characterChange', st);
    schedulePushSnapshot();
  });
  const unsubState = controller.on('stateChange', (st) => {
    postToTargets('stateChange', st);
    schedulePushSnapshot();
  });
  const unsubFeatures = controller.on('featuresChange', (flags) => {
    postToTargets('featuresChange', flags);
    schedulePushSnapshot();
  });
  const unsubInteraction = controller.on('interaction', (evt) => {
    postToTargets('interaction', evt);
    if (!isFileProtocol && params.get('bridge') !== '0') {
      fetch('/api/interaction', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(evt),
      }).catch(() => {});
    }
  });

  // 1. iframe / popup postMessage receiver
  async function handleMessage(event) {
    const data = event.data;
    if (!data || typeof data !== 'object') return;
    const isVikiCmd = data.source === 'viki-host' || data.type === 'viki:command';
    if (!isVikiCmd) return;

    const id = data.id ?? null;
    const action = data.action;
    const payload = data.payload && typeof data.payload === 'object' ? data.payload : data;

    try {
      const result = await controller.dispatch(action, payload);
      const reply = { source: 'viki-avatar', type: 'response', id, ok: true, result };
      event.source?.postMessage?.(reply, event.origin === 'null' ? '*' : event.origin || '*');
    } catch (err) {
      const reply = {
        source: 'viki-avatar',
        type: 'response',
        id,
        ok: false,
        error: err?.message || String(err),
      };
      event.source?.postMessage?.(reply, event.origin === 'null' ? '*' : event.origin || '*');
    }
  }

  if (typeof window !== 'undefined') {
    window.addEventListener('message', handleMessage);
  }

  // 2. Vite local SSE command receiver
  function connectSse() {
    if (destroyed || isFileProtocol || params.get('bridge') === '0' || typeof EventSource === 'undefined') {
      onStatusChange?.('standalone');
      return;
    }

    const es = new EventSource('/api/events');
    eventSource = es;

    es.onopen = () => {
      failCount = 0;
      onStatusChange?.('connected');
      schedulePushSnapshot();
    };

    let commandChain = Promise.resolve();
    es.addEventListener('command', (evt) => {
      commandChain = commandChain
        .then(async () => {
          const msg = JSON.parse(evt.data);
          if (msg && msg.action) {
            await controller.dispatch(msg.action, msg.payload || {});
          }
        })
        .catch((err) => {
          console.warn('[VikiBridge] Failed to handle SSE command:', err);
        });
    });

    es.onerror = () => {
      failCount++;
      if (failCount >= 3) {
        es.close();
        eventSource = null;
        onStatusChange?.('standalone');
        if (!destroyed && !reconnectTimer) {
          reconnectTimer = setTimeout(() => {
            reconnectTimer = null;
            failCount = 0;
            connectSse();
          }, 5000);
        }
      }
    };
  }

  connectSse();

  function dispose() {
    destroyed = true;
    if (statePushTimer) clearTimeout(statePushTimer);
    if (reconnectTimer) {
      clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
    unsubReady();
    unsubSpeechStart();
    unsubSpeechEnd();
    unsubChar();
    unsubState();
    unsubFeatures();
    unsubInteraction();
    if (typeof window !== 'undefined') {
      window.removeEventListener('message', handleMessage);
    }
    if (eventSource) {
      eventSource.close();
      eventSource = null;
    }
  }

  return { applyUrlOverrides, dispose };
}

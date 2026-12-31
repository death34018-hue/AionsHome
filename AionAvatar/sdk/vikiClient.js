/**
 * Lightweight zero-dependency client SDK for driving the V.I.K.I. / Aion Hologram Avatar
 * from an external AI companion project via either:
 *   - HTTP REST + SSE bridge (`mode: 'http'`, default `http://127.0.0.1:5173`)
 *   - Embedded iframe / popup (`mode: 'iframe'`)
 */
export class VikiCompanionClient {
  constructor(options = {}) {
    this.mode = options.mode || (options.iframe ? 'iframe' : 'http');
    this.baseUrl = (options.baseUrl || 'http://127.0.0.1:5173').replace(/\/+$/, '');
    this.iframe = options.iframe || null;
    this.targetWindow = options.targetWindow || null;
    this.targetOrigin = options.targetOrigin || '*';
    this.timeoutMs = options.timeoutMs ?? 8000;

    this._seq = 0;
    this._pending = new Map();
    this._listeners = new Map();

    if (typeof window !== 'undefined') {
      this._onMessage = (event) => {
        const data = event.data;
        if (!data || data.source !== 'viki-avatar') return;

        if (data.type === 'response' && data.id != null && this._pending.has(data.id)) {
          const { resolve, reject, timer } = this._pending.get(data.id);
          clearTimeout(timer);
          this._pending.delete(data.id);
          if (data.ok) resolve(data.result);
          else reject(new Error(data.error || 'VikiAvatar command failed'));
          return;
        }

        if (data.type && data.type !== 'response') {
          const set = this._listeners.get(data.type);
          if (set) {
            for (const fn of Array.from(set)) fn(data.detail);
          }
        }
      };
      window.addEventListener('message', this._onMessage);
    }
  }

  on(event, handler) {
    if (!this._listeners.has(event)) this._listeners.set(event, new Set());
    this._listeners.get(event).add(handler);
    return () => this._listeners.get(event)?.delete(handler);
  }

  async send(action, payload = {}) {
    if (this.mode === 'iframe') {
      const win = this.targetWindow || this.iframe?.contentWindow;
      if (!win) throw new Error('Target iframe/window is not ready');
      const id = ++this._seq;
      return new Promise((resolve, reject) => {
        const timer = setTimeout(() => {
          this._pending.delete(id);
          reject(new Error(`VikiAvatar postMessage timeout: ${action}`));
        }, this.timeoutMs);
        this._pending.set(id, { resolve, reject, timer });
        win.postMessage({ source: 'viki-host', id, action, payload }, this.targetOrigin);
      });
    }

    const resp = await fetch(`${this.baseUrl}/api/command`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ action, payload }),
    });
    const json = await resp.json();
    if (!resp.ok || !json.ok) {
      throw new Error(json.error || `HTTP ${resp.status}`);
    }
    return json;
  }

  /** Switch character by slot number (1-6), name, or { slot, name, imageUrl, theme }. */
  switchCharacter(target, options = {}) {
    const payload =
      target && typeof target === 'object'
        ? { ...target, ...options }
        : typeof target === 'number'
          ? { slot: target, ...options }
          : { character: target, ...options };
    return this.send('switchCharacter', payload);
  }

  /** Play external TTS audio (URL, data URI, or base64) with real-time lip-sync. */
  speakAudio(urlOrPayload, options = {}) {
    const payload =
      urlOrPayload && typeof urlOrPayload === 'object'
        ? { ...urlOrPayload, ...options }
        : { url: urlOrPayload, ...options };
    return this.send('speakAudio', payload);
  }

  /** Drive syllable-synced mouth motion from text (optional durationMs or browser TTS). */
  speakText(text, options = {}) {
    const payload =
      text && typeof text === 'object' ? { ...text, ...options } : { text, ...options };
    return this.send('speakText', payload);
  }

  /** Simple speaking on/off toggle (e.g. while external TTS plays on the companion side). */
  setSpeaking(active = true, options = {}) {
    return this.send('setSpeaking', { active, ...options });
  }

  /** Stream real-time RMS speech level (0..1) from an external audio pipeline. */
  setSpeechLevel(level, mouthWide = 0, ttlMs = 350) {
    return this.send('setSpeechLevel', { level, mouthWide, ttlMs });
  }

  stopSpeaking() {
    return this.send('stopSpeaking');
  }

  setTheme(theme) {
    return this.send('setTheme', { theme });
  }

  setAmbient({ enabled, volume } = {}) {
    return this.send('setAmbient', { enabled, volume });
  }

  getFeatures() {
    return this.send('getFeatures');
  }

  setFeatures(features = {}) {
    return this.send('setFeatures', features);
  }

  setPresence(state = 'idle') {
    return this.send('setPresence', { state });
  }

  setMood(mood = 'calm', options = {}) {
    return this.send('setMood', { mood, ...options });
  }

  showSubtitle(text, options = {}) {
    return this.send('showSubtitle', { text, ...options });
  }

  clearSubtitle() {
    return this.send('clearSubtitle');
  }

  triggerInteraction(type = 'poke', options = {}) {
    return this.send('triggerInteraction', { type, ...options });
  }

  triggerIdleAction(action = 'random') {
    return this.send('triggerIdleAction', { action });
  }

  triggerEntrance(style = 'vortex') {
    return this.send('triggerEntrance', { style });
  }

  async getInteractions(since = 0) {
    const resp = await fetch(`${this.baseUrl}/api/interactions?since=${Number(since) || 0}`);
    return resp.json();
  }

  setDispersed(dispersed = true) {
    return this.send('setDispersed', { dispersed });
  }

  triggerBlink() {
    return this.send('triggerBlink');
  }

  triggerScan() {
    return this.send('triggerScan');
  }

  async getStatus() {
    if (this.mode === 'iframe') {
      return this.send('getState');
    }
    const resp = await fetch(`${this.baseUrl}/api/status`);
    return resp.json();
  }

  dispose() {
    if (typeof window !== 'undefined' && this._onMessage) {
      window.removeEventListener('message', this._onMessage);
    }
    for (const { timer } of this._pending.values()) clearTimeout(timer);
    this._pending.clear();
  }
}

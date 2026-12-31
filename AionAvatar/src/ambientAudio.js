const STORAGE_ENABLED_KEY = 'viki_ambient_enabled';
const STORAGE_VOLUME_KEY = 'viki_ambient_volume';

const CHIME_FREQS = [659.25, 880.0, 987.77, 1174.66, 1318.51];

function clamp(v, min, max) {
  return Math.max(min, Math.min(max, v));
}

function readStoredBool(key, fallback) {
  try {
    const raw = localStorage.getItem(key);
    if (raw === null) return fallback;
    return raw === 'true';
  } catch {
    return fallback;
  }
}

function readStoredFloat(key, fallback) {
  try {
    const raw = localStorage.getItem(key);
    if (raw === null) return fallback;
    const val = parseFloat(raw);
    return Number.isFinite(val) ? clamp(val, 0, 1) : fallback;
  } catch {
    return fallback;
  }
}

/**
 * Procedural gentle sci-fi holographic chamber background soundscape using Web Audio API.
 * Zero external audio assets required; fades seamlessly and ducks gently when speaking.
 */
export class SciFiAmbientEngine {
  constructor() {
    this.enabled = readStoredBool(STORAGE_ENABLED_KEY, true);
    this.volume = readStoredFloat(STORAGE_VOLUME_KEY, 0.38);
    this.running = false;
    this.awaitingGesture = false;

    this._ctx = null;
    this._masterGain = null;
    this._duckGain = null;
    this._padFilter = null;
    this._shimmerInput = null;

    this._nodes = [];
    this._padOscs = [];
    this._timers = new Set();
    this._chimeTimeout = null;
    this._unlockBound = false;
    this._unlockHandler = null;

    this._duckCurrent = 1.0;
    this._filterBoost = 0;

    this.onStateChange = null;
  }

  _persist() {
    try {
      localStorage.setItem(STORAGE_ENABLED_KEY, String(this.enabled));
      localStorage.setItem(STORAGE_VOLUME_KEY, String(this.volume));
    } catch {
      // Ignore storage errors
    }
  }

  _notify() {
    if (typeof this.onStateChange === 'function') {
      this.onStateChange(this.getState());
    }
  }

  getState() {
    return {
      enabled: this.enabled,
      volume: this.volume,
      running: this.running,
      awaitingGesture: this.awaitingGesture,
    };
  }

  _targetMasterGain() {
    // Gentle ceiling (~0.20) so it always stays soft and non-intrusive
    return clamp(this.volume, 0, 1) * 0.2;
  }

  armAutoUnlock() {
    if (typeof window === 'undefined' || this._unlockBound) return;

    const unlock = async () => {
      if (!this.enabled) {
        this.awaitingGesture = false;
        this._removeUnlockListeners();
        this._notify();
        return;
      }
      await this.start();
      if (this.running) {
        this._removeUnlockListeners();
      }
    };

    this._unlockHandler = unlock;
    this._unlockBound = true;
    window.addEventListener('pointerdown', unlock, { passive: true });
    window.addEventListener('keydown', unlock, { passive: true });
    window.addEventListener('touchstart', unlock, { passive: true });

    if (this.enabled) {
      this.start().then((ok) => {
        if (ok) this._removeUnlockListeners();
      });
    }
  }

  _removeUnlockListeners() {
    if (typeof window === 'undefined' || !this._unlockBound || !this._unlockHandler) return;
    window.removeEventListener('pointerdown', this._unlockHandler);
    window.removeEventListener('keydown', this._unlockHandler);
    window.removeEventListener('touchstart', this._unlockHandler);
    this._unlockBound = false;
    this._unlockHandler = null;
  }

  _buildGraph(ctx) {
    if (this._masterGain) return;

    const masterGain = ctx.createGain();
    masterGain.gain.setValueAtTime(0.0001, ctx.currentTime);

    const duckGain = ctx.createGain();
    duckGain.gain.setValueAtTime(1.0, ctx.currentTime);

    masterGain.connect(duckGain);
    duckGain.connect(ctx.destination);

    this._masterGain = masterGain;
    this._duckGain = duckGain;

    // Layer 1: Sub-chamber fifth drone (65.41 Hz C2 sine + 98.00 Hz G2 soft triangle)
    const droneFilter = ctx.createBiquadFilter();
    droneFilter.type = 'lowpass';
    droneFilter.frequency.setValueAtTime(210, ctx.currentTime);
    droneFilter.Q.setValueAtTime(0.7, ctx.currentTime);

    const droneGain = ctx.createGain();
    droneGain.gain.setValueAtTime(0.28, ctx.currentTime);

    const droneLfo = ctx.createOscillator();
    droneLfo.type = 'sine';
    droneLfo.frequency.setValueAtTime(0.065, ctx.currentTime);
    const droneLfoAmt = ctx.createGain();
    droneLfoAmt.gain.setValueAtTime(42, ctx.currentTime);
    droneLfo.connect(droneLfoAmt);
    droneLfoAmt.connect(droneFilter.frequency);

    const c2 = ctx.createOscillator();
    c2.type = 'sine';
    c2.frequency.setValueAtTime(65.41, ctx.currentTime);
    const c2Gain = ctx.createGain();
    c2Gain.gain.setValueAtTime(0.65, ctx.currentTime);
    c2.connect(c2Gain);
    c2Gain.connect(droneFilter);

    const g2 = ctx.createOscillator();
    g2.type = 'triangle';
    g2.frequency.setValueAtTime(98.0, ctx.currentTime);
    const g2Gain = ctx.createGain();
    g2Gain.gain.setValueAtTime(0.28, ctx.currentTime);
    g2.connect(g2Gain);
    g2Gain.connect(droneFilter);

    droneFilter.connect(droneGain);
    droneGain.connect(masterGain);

    c2.start();
    g2.start();
    droneLfo.start();
    this._nodes.push(c2, g2, droneLfo);

    // Layer 2: Glassy hologram pad (D3 146.83, A3 220, E4 329.63)
    const padFilter = ctx.createBiquadFilter();
    padFilter.type = 'lowpass';
    padFilter.frequency.setValueAtTime(520, ctx.currentTime);
    padFilter.Q.setValueAtTime(0.9, ctx.currentTime);
    this._padFilter = padFilter;

    const padGain = ctx.createGain();
    padGain.gain.setValueAtTime(0.22, ctx.currentTime);
    padFilter.connect(padGain);
    padGain.connect(masterGain);

    const padLfo = ctx.createOscillator();
    padLfo.type = 'sine';
    padLfo.frequency.setValueAtTime(0.045, ctx.currentTime);
    const padLfoAmt = ctx.createGain();
    padLfoAmt.gain.setValueAtTime(210, ctx.currentTime);
    padLfo.connect(padLfoAmt);
    padLfoAmt.connect(padFilter.frequency);
    padLfo.start();
    this._nodes.push(padLfo);

    const padVoices = [
      { freq: 146.83, detune: -1.1, pan: -0.25, gain: 0.44 },
      { freq: 220.0, detune: 0.8, pan: 0.0, gain: 0.34 },
      { freq: 329.63, detune: 1.2, pan: 0.25, gain: 0.24 },
    ];
    for (const v of padVoices) {
      const osc = ctx.createOscillator();
      osc.type = 'sine';
      osc.frequency.setValueAtTime(v.freq, ctx.currentTime);
      osc.detune.setValueAtTime(v.detune * 8, ctx.currentTime);

      const g = ctx.createGain();
      g.gain.setValueAtTime(v.gain, ctx.currentTime);

      if (typeof ctx.createStereoPanner === 'function') {
        const panner = ctx.createStereoPanner();
        panner.pan.setValueAtTime(v.pan, ctx.currentTime);
        osc.connect(g);
        g.connect(panner);
        panner.connect(padFilter);
      } else {
        osc.connect(g);
        g.connect(padFilter);
      }

      osc.start();
      this._nodes.push(osc);
      this._padOscs.push({ osc, baseDetune: v.detune * 8 });
    }

    // Layer 3: Chamber air (4-second seamless pink/brown-filtered noise buffer)
    const sampleRate = ctx.sampleRate || 44100;
    const len = sampleRate * 4;
    const noiseBuf = ctx.createBuffer(1, len, sampleRate);
    const data = noiseBuf.getChannelData(0);
    let b0 = 0, b1 = 0, b2 = 0;
    for (let i = 0; i < len; i++) {
      const white = Math.random() * 2 - 1;
      b0 = 0.99765 * b0 + white * 0.099046;
      b1 = 0.96300 * b1 + white * 0.2965164;
      b2 = 0.57000 * b2 + white * 1.0526913;
      data[i] = (b0 + b1 + b2 + white * 0.1848) * 0.06;
    }
    // Crossfade start & end 256 samples for click-free loop
    const fadeSamples = 256;
    for (let i = 0; i < fadeSamples; i++) {
      const t = i / fadeSamples;
      const tailIdx = len - fadeSamples + i;
      const blended = data[tailIdx] * (1 - t) + data[i] * t;
      data[i] = blended;
      data[tailIdx] = blended;
    }

    const noiseSrc = ctx.createBufferSource();
    noiseSrc.buffer = noiseBuf;
    noiseSrc.loop = true;

    const airFilter = ctx.createBiquadFilter();
    airFilter.type = 'bandpass';
    airFilter.frequency.setValueAtTime(620, ctx.currentTime);
    airFilter.Q.setValueAtTime(1.4, ctx.currentTime);

    const airGain = ctx.createGain();
    airGain.gain.setValueAtTime(0.065, ctx.currentTime);

    noiseSrc.connect(airFilter);
    airFilter.connect(airGain);
    airGain.connect(masterGain);
    noiseSrc.start();
    this._nodes.push(noiseSrc);

    // Layer 4: Stereo shimmer delay bus for crystalline chimes & transition cues
    const shimmerIn = ctx.createGain();
    shimmerIn.gain.setValueAtTime(1.0, ctx.currentTime);
    this._shimmerInput = shimmerIn;

    const delayL = ctx.createDelay(1.0);
    delayL.delayTime.setValueAtTime(0.38, ctx.currentTime);
    const delayR = ctx.createDelay(1.0);
    delayR.delayTime.setValueAtTime(0.51, ctx.currentTime);

    const fbFilter = ctx.createBiquadFilter();
    fbFilter.type = 'lowpass';
    fbFilter.frequency.setValueAtTime(1600, ctx.currentTime);

    const fbGain = ctx.createGain();
    fbGain.gain.setValueAtTime(0.26, ctx.currentTime);

    const wetGain = ctx.createGain();
    wetGain.gain.setValueAtTime(0.24, ctx.currentTime);

    shimmerIn.connect(masterGain);
    shimmerIn.connect(delayL);
    delayL.connect(fbFilter);
    fbFilter.connect(fbGain);
    fbGain.connect(delayR);
    delayR.connect(delayL);
    delayL.connect(wetGain);
    delayR.connect(wetGain);
    wetGain.connect(masterGain);
  }

  _scheduleNextChime() {
    if (this._chimeTimeout) {
      clearTimeout(this._chimeTimeout);
      this._chimeTimeout = null;
    }
    if (!this.enabled || !this.running) return;
    const delayMs = 8000 + Math.random() * 7000;
    this._chimeTimeout = setTimeout(() => {
      this._chimeTimeout = null;
      if (this.enabled && this.running) {
        this._triggerChimeNote();
        this._scheduleNextChime();
      }
    }, delayMs);
  }

  _triggerChimeNote(freqOverride = null, peakGain = 0.09) {
    const ctx = this._ctx;
    if (!ctx || !this._shimmerInput || ctx.state !== 'running') return;
    const now = ctx.currentTime;
    const freq = freqOverride ?? CHIME_FREQS[Math.floor(Math.random() * CHIME_FREQS.length)];

    const osc = ctx.createOscillator();
    osc.type = 'sine';
    osc.frequency.setValueAtTime(freq, now);

    const env = ctx.createGain();
    env.gain.setValueAtTime(0.0001, now);
    env.gain.linearRampToValueAtTime(peakGain, now + 0.35);
    env.gain.exponentialRampToValueAtTime(0.0001, now + 2.85);

    if (typeof ctx.createStereoPanner === 'function') {
      const pan = ctx.createStereoPanner();
      pan.pan.setValueAtTime((Math.random() - 0.5) * 0.7, now);
      osc.connect(env);
      env.connect(pan);
      pan.connect(this._shimmerInput);
    } else {
      osc.connect(env);
      env.connect(this._shimmerInput);
    }

    osc.start(now);
    osc.stop(now + 2.95);
  }

  async start() {
    if (!this.enabled) return false;
    if (typeof window === 'undefined') return false;
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (!AudioCtx) return false;

    if (!this._ctx) {
      this._ctx = new AudioCtx();
    }

    try {
      if (this._ctx.state === 'suspended') {
        await this._ctx.resume();
      }
    } catch {
      // Browser autoplay restriction until user gesture
    }

    if (this._ctx.state !== 'running') {
      this.running = false;
      this.awaitingGesture = true;
      this._notify();
      return false;
    }

    this._buildGraph(this._ctx);
    const now = this._ctx.currentTime;
    const g = this._masterGain.gain;
    g.cancelScheduledValues(now);
    g.setValueAtTime(Math.max(0.0001, g.value), now);
    g.linearRampToValueAtTime(Math.max(0.0001, this._targetMasterGain()), now + 1.2);

    this.running = true;
    this.awaitingGesture = false;
    this._scheduleNextChime();
    this._notify();
    return true;
  }

  stop() {
    if (this._chimeTimeout) {
      clearTimeout(this._chimeTimeout);
      this._chimeTimeout = null;
    }
    this.running = false;
    this.awaitingGesture = false;

    if (this._ctx && this._masterGain) {
      const now = this._ctx.currentTime;
      const g = this._masterGain.gain;
      g.cancelScheduledValues(now);
      g.setValueAtTime(Math.max(0.0001, g.value), now);
      g.linearRampToValueAtTime(0.0001, now + 0.45);
    }
    this._notify();
  }

  async setEnabled(enabled) {
    this.enabled = Boolean(enabled);
    this._persist();
    if (this.enabled) {
      const ok = await this.start();
      if (!ok) this.armAutoUnlock();
    } else {
      this.stop();
    }
    this._notify();
    return this.getState();
  }

  async toggle() {
    return this.setEnabled(!this.enabled);
  }

  setVolume(vol) {
    const next = clamp(Number(vol), 0, 1);
    if (!Number.isFinite(next)) return;
    this.volume = next;
    this._persist();
    if (this._ctx && this._masterGain && this.enabled && this.running) {
      const now = this._ctx.currentTime;
      this._masterGain.gain.setTargetAtTime(Math.max(0.0001, this._targetMasterGain()), now, 0.08);
    }
    this._notify();
  }

  setMoodShift(semitones = 0) {
    if (!this._ctx || !this._padOscs.length) return;
    const shiftCents = clamp(Number(semitones) || 0, -5, 5) * 100;
    const now = this._ctx.currentTime;
    for (const item of this._padOscs) {
      item.osc.detune.setTargetAtTime(item.baseDetune + shiftCents, now, 0.45);
    }
  }

  playTransitionCue(kind = 'switch') {
    if (!this.enabled || !this.running || !this._ctx || this._ctx.state !== 'running') return;
    const scheduleNote = (freq, gain, delayMs) => {
      const t = setTimeout(() => {
        this._timers.delete(t);
        this._triggerChimeNote(freq, gain);
      }, delayMs);
      this._timers.add(t);
    };

    if (kind === 'disperse') {
      this._triggerChimeNote(587.33, 0.075);
      scheduleNote(880.0, 0.065, 110);
    } else if (kind === 'poke') {
      this._triggerChimeNote(1046.5, 0.065);
    } else if (kind === 'pat') {
      this._triggerChimeNote(523.25, 0.06);
      scheduleNote(783.99, 0.055, 85);
    } else if (kind === 'print') {
      this._triggerChimeNote(523.25, 0.055);
      scheduleNote(659.25, 0.055, 120);
      scheduleNote(987.77, 0.06, 250);
    } else if (kind === 'rain') {
      this._triggerChimeNote(1318.51, 0.05);
      scheduleNote(1046.5, 0.055, 100);
      scheduleNote(783.99, 0.06, 210);
    } else if (kind === 'wake') {
      this._triggerChimeNote(440.0, 0.055);
      scheduleNote(880.0, 0.065, 95);
    } else {
      this._triggerChimeNote(659.25, 0.07);
      scheduleNote(987.77, 0.065, 95);
    }
  }

  update(dt, { isSpeaking = false, speechEnergy = 0, disperseValue = 0 } = {}) {
    if (!this._ctx || !this._duckGain || !this.running) return;
    const safeDt = Math.min(0.05, Math.max(0.001, dt || 0.016));

    const targetDuck = isSpeaking ? 0.56 - Math.min(0.12, speechEnergy * 0.12) : 1.0;
    const duckSpeed = isSpeaking ? 6.5 : 2.2;
    this._duckCurrent += (targetDuck - this._duckCurrent) * (1 - Math.exp(-safeDt * duckSpeed));
    this._duckGain.gain.setTargetAtTime(this._duckCurrent, this._ctx.currentTime, 0.04);

    if (this._padFilter) {
      const targetBoost = clamp(disperseValue, 0, 1) * 260;
      this._filterBoost += (targetBoost - this._filterBoost) * (1 - Math.exp(-safeDt * 3.0));
      this._padFilter.frequency.setTargetAtTime(520 + this._filterBoost, this._ctx.currentTime, 0.08);
    }
  }

  dispose() {
    this.stop();
    this._removeUnlockListeners();
    for (const t of this._timers) clearTimeout(t);
    this._timers.clear();
    for (const node of this._nodes) {
      try {
        node.stop?.();
      } catch {
        // ignore
      }
      try {
        node.disconnect?.();
      } catch {
        // ignore
      }
    }
    this._nodes = [];
    if (this._ctx) {
      this._ctx.close().catch(() => {});
      this._ctx = null;
    }
  }
}

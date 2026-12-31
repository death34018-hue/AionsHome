function clamp(v, min, max) {
  return Math.max(min, Math.min(max, v));
}

function lerp(a, b, t) {
  return a + (b - a) * t;
}

function decodeBase64ToArrayBuffer(rawBase64) {
  const clean = rawBase64.includes(',') ? rawBase64.split(',').pop() : rawBase64;
  const binary = atob(clean.trim());
  const bytes = new Uint8Array(binary.length);
  for (let i = 0; i < binary.length; i++) {
    bytes[i] = binary.charCodeAt(i);
  }
  return bytes.buffer;
}

// Common CJK character phonetic buckets for realistic 5-viseme text lip-sync
const CJK_ROUND_CHARS = new Set(
  '我你他她它哦喔噢啊喔都多说做坐走口头后手好高老早号小少到道跑找保抱报包老好要叫笑校跳掉鸟了么着过火国果错落作所托拖脱缩锁若弱'
);
const CJK_SPREAD_CHARS = new Set(
  '一七亿以已意意义艺易衣依医疑移姨椅你几己记机级极奇期齐气起器其西希吸息习洗喜戏系细地第低滴底提题体替力立里理礼李你呢丽离'
);
const CJK_BILABIAL_CHARS = new Set(
  '不别把被本比笔闭避必变便表标病并帮棒白百败拜买卖慢满忙毛帽么没每美门们梦名明命妈马骂吗嘛怕爬拍排牌盘旁胖跑泡配佩盆朋碰片平凭'
);
const CJK_SIBILANT_CHARS = new Set(
  '是时事十石实识世式示室市视试似四思死私丝斯司自字子紫仔资姿滋次此词辞刺三散伞四色森僧删山闪散商上赏尚少稍烧设社射身深神生声胜师诗'
);

function classifyCjkViseme(ch, code) {
  if (CJK_BILABIAL_CHARS.has(ch)) {
    return { amp: 0.48, wide: 0.05, round: 0.0, onsetPress: 0.72 };
  }
  if (CJK_ROUND_CHARS.has(ch)) {
    return { amp: 0.48, wide: -0.22, round: 0.76, onsetPress: 0.12 };
  }
  if (CJK_SPREAD_CHARS.has(ch)) {
    return { amp: 0.36, wide: 0.62, round: 0.0, onsetPress: 0.08 };
  }
  if (CJK_SIBILANT_CHARS.has(ch)) {
    return { amp: 0.22, wide: 0.24, round: 0.0, onsetPress: 0.16 };
  }
  // Fallback phonetic distribution by codepoint so unknown characters vary naturally
  const bucket = code % 5;
  if (bucket === 0) return { amp: 0.72, wide: 0.08, round: 0.0, onsetPress: 0.12 };
  if (bucket === 1) return { amp: 0.44, wide: 0.56, round: 0.0, onsetPress: 0.10 };
  if (bucket === 2) return { amp: 0.46, wide: -0.20, round: 0.68, onsetPress: 0.12 };
  if (bucket === 3) return { amp: 0.28, wide: 0.20, round: 0.0, onsetPress: 0.56 };
  return { amp: 0.60, wide: 0.16, round: 0.15, onsetPress: 0.14 };
}

function detectTextCue(clean) {
  if (!clean) return null;
  if (/[?？]/.test(clean)) return { kind: 'question', weight: 0.9 };
  if (/哼|笨|别乱动|不许|坏|才不是|切/.test(clean)) return { kind: 'playful', weight: 0.95 };
  if (/早安|晚安|宝宝|小鬣狗|乖|我在|陪你|喜欢|抱/.test(clean)) return { kind: 'gentle', weight: 0.9 };
  if (/……|\.\.\.|思考|校准|检验|变量/.test(clean)) return { kind: 'thoughtful', weight: 0.85 };
  return null;
}

function buildPhoneticTimeline(clean) {
  const timeline = [];
  let t = 0.04;
  let sylCount = 0;

  let i = 0;
  while (i < clean.length) {
    const ch = clean[i];
    if (/\s/.test(ch)) {
      t += 0.055;
      i++;
      continue;
    }
    if (/[，,、；;]/.test(ch)) {
      timeline.push({ start: t, end: t + 0.20, amp: 0.02, wide: 0, round: 0, press: 0.32, isPause: true, accent: false });
      t += 0.22;
      i++;
      continue;
    }
    if (/[。.!！?？…]/.test(ch)) {
      timeline.push({ start: t, end: t + 0.34, amp: 0.02, wide: 0, round: 0, press: 0.36, isPause: true, accent: false });
      t += 0.36;
      i++;
      continue;
    }

    // ASCII / Latin phoneme tokenization
    if (/[a-zA-Z]/.test(ch)) {
      const pair = clean.slice(i, i + 2).toLowerCase();
      const lower = ch.toLowerCase();
      let step = 1;
      let dur = 0.115;
      let seg = { amp: 0.54, wide: 0.1, round: 0, press: 0 };

      if (/^(sh|ch|th)$/.test(pair)) {
        step = 2;
        dur = 0.12;
        seg = { amp: 0.16, wide: 0.18, round: 0, press: 0 };
      } else if (/^[mbp]$/.test(lower)) {
        dur = 0.095;
        seg = { amp: 0.03, wide: 0, round: 0, press: 0.68 };
      } else if (/^[ouw]$/.test(lower)) {
        dur = 0.145;
        seg = { amp: 0.46, wide: -0.25, round: 0.78, press: 0 };
      } else if (/^[eiy]$/.test(lower)) {
        dur = 0.135;
        seg = { amp: 0.40, wide: 0.62, round: 0, press: 0 };
      } else if (/^[fvsz]$/.test(lower)) {
        dur = 0.11;
        seg = { amp: 0.16, wide: 0.18, round: 0, press: 0 };
      } else if (lower === 'a') {
        dur = 0.155;
        seg = { amp: 0.74, wide: 0.08, round: 0, press: 0 };
      } else {
        dur = 0.105;
        seg = { amp: 0.34, wide: 0.08, round: 0.08, press: 0.1 };
      }

      const accent = sylCount % 4 === 0 && seg.amp > 0.3;
      timeline.push({ start: t, end: t + dur, ...seg, accent });
      t += dur + 0.025;
      sylCount++;
      i += step;
      continue;
    }

    // CJK syllable with 2-part onset+nucleus envelope
    const code = ch.charCodeAt(0);
    const dur = 0.165 + (code % 4) * 0.02;
    const vis = classifyCjkViseme(ch, code);
    const accent = sylCount % 3 === 0 || (sylCount > 0 && sylCount % 5 === 2);

    timeline.push({
      start: t,
      end: t + dur,
      amp: vis.amp,
      wide: vis.wide,
      round: vis.round,
      press: 0,
      onsetPress: vis.onsetPress,
      cjkTwoPart: true,
      accent,
    });
    t += dur + 0.038;
    sylCount++;
    i++;
  }

  return { timeline, totalDur: t + 0.18 };
}

/**
 * Generates natural speaking mouth kinematics (5-viseme formants & phonetic sequencing),
 * asymmetric physiological blinks, breathing, and prosody-driven head micro-gestures.
 */
export class SpeechMotionEngine {
  constructor() {
    this.simulating = false;
    this.micActive = false;
    this.audioActive = false;

    this.phraseActive = false;
    this.phraseTimeline = [];
    this.phraseElapsed = 0;
    this.phraseDuration = 0;
    this._phraseResolve = null;
    this._activeTextCue = null;

    // Blink state
    this.nextBlinkAt = 2.8;
    this.blinkPhase = -1;
    this.blinkDuration = 0.175;
    this.pendingDoubleBlink = false;

    // Acoustic pulse phase & envelope trackers
    this.speechWave = 0;
    this._fastEnv = 0;
    this._slowEnv = 0;
    this._accentEnv = 0;
    this._accentCooldown = 0;

    // Organic 5-viseme syllable state machine for simulated speech
    this._syllablePhase = 0;
    this._syllableDur = 0.18;
    this._syllableAmp = 0.65;
    this._syllableWide = 0.15;
    this._syllableRound = 0.0;
    this._syllablePress = 0.0;
    this._syllablePause = false;
    this._syllablesRemaining = 5;

    // Phrase-level poised head stance (replaces continuous sine bobbing)
    this._stanceYaw = 0;
    this._stanceTilt = 0;
    this._nextStanceAt = 1.6;
    this._lastPhraseSegIdx = -1;

    // Smoothed output channels
    this.state = {
      jawOpen: 0,
      mouthWide: 0,
      mouthRound: 0,
      mouthPress: 0,
      speechEnergy: 0,
      speechWave: 0,
      accentPulse: 0,
      textCue: null,
      blink: 0,
      breath: 0,
      headNodX: 0,
      headNodY: 0,
      headTiltZ: 0,
      isSpeaking: false,
    };

    // Web Audio mic resources
    this._audioCtx = null;
    this._analyser = null;
    this._micStream = null;
    this._freqData = null;

    // External TTS playback resources
    this._ttsCtx = null;
    this._ttsAnalyser = null;
    this._ttsFreqData = null;
    this._ttsBufferSource = null;
    this._ttsGain = null;
    this._ttsHtmlAudio = null;
    this._ttsElementSources = new WeakMap();
    this._audioFallbackSynth = false;
    this._audioResolve = null;
    this._audioPlayToken = 0;

    // External streamed RMS speech level
    this._extLevel = 0;
    this._extWide = 0;
    this._extRound = 0;
    this._extPress = 0;
    this._extExpiresAt = 0;

    this._wasSpeaking = false;

    this.onStateChange = null;
    this.onSpeechStart = null;
    this.onSpeechEnd = null;
  }

  _ensureTtsContext() {
    if (!this._ttsCtx) {
      const AudioCtx = window.AudioContext || window.webkitAudioContext;
      this._ttsCtx = new AudioCtx();
    }
    if (this._ttsCtx.state === 'suspended') {
      this._ttsCtx.resume().catch(() => {});
    }
    if (!this._ttsAnalyser) {
      this._ttsAnalyser = this._ttsCtx.createAnalyser();
      this._ttsAnalyser.fftSize = 1024;
      this._ttsAnalyser.smoothingTimeConstant = 0.34;
      this._ttsFreqData = new Uint8Array(this._ttsAnalyser.frequencyBinCount);
    }
    return this._ttsCtx;
  }

  _bandAvg(freqData, hzPerBin, minHz, maxHz) {
    const start = clamp(Math.floor(minHz / hzPerBin), 1, freqData.length - 1);
    const end = clamp(Math.ceil(maxHz / hzPerBin), start + 1, freqData.length);
    let sum = 0;
    for (let i = start; i < end; i++) {
      sum += freqData[i];
    }
    return sum / Math.max(1, (end - start) * 255);
  }

  _analyzeSpectrum(analyser, freqData, safeDt, noiseGate = 0.038) {
    analyser.getByteFrequencyData(freqData);
    const sampleRate = analyser.context?.sampleRate || 48000;
    const hzPerBin = sampleRate / Math.max(256, analyser.fftSize || 1024);

    const bandLow = this._bandAvg(freqData, hzPerBin, 90, 320);
    const bandF1 = this._bandAvg(freqData, hzPerBin, 320, 950);
    const bandF2Lo = this._bandAvg(freqData, hzPerBin, 950, 1850);
    const bandF2Hi = this._bandAvg(freqData, hzPerBin, 1850, 3400);
    const bandFric = this._bandAvg(freqData, hzPerBin, 3400, 7500);

    const rawLevel = bandF1 * 1.45 + bandF2Lo * 0.95 + bandF2Hi * 0.72 + bandLow * 0.55 + bandFric * 0.38;
    const rms = clamp((rawLevel - noiseGate) * 2.15, 0, 1);

    // Fast & slow envelopes for transient stress & consonant closure detection
    this._fastEnv = lerp(this._fastEnv, rms, 1 - Math.exp(-safeDt * 24.0));
    this._slowEnv = lerp(this._slowEnv, rms, 1 - Math.exp(-safeDt * 4.2));

    if (rms - this._slowEnv > 0.13 && this._accentCooldown <= 0) {
      this._accentEnv = Math.max(this._accentEnv, clamp((rms - this._slowEnv) * 3.2, 0.45, 1.0));
      this._accentCooldown = 0.26;
    }

    let targetJaw = 0;
    let targetWide = 0;
    let targetRound = 0;
    let targetPress = 0;

    const isVoicedDip = this._slowEnv > 0.14 && this._fastEnv < this._slowEnv * 0.58;
    const isBilabialHum = bandLow > (bandF1 + bandF2Hi) * 0.85 && rms > 0.04;

    if (isVoicedDip || isBilabialHum) {
      targetJaw = 0.02;
      targetPress = clamp(0.45 + (1.0 - rms) * 0.27, 0.45, 0.72);
    } else if (bandFric > bandF1 * 0.85 && rms > 0.05) {
      // Sibilants & fricatives (S / SH / F / X)
      targetJaw = clamp(rms * 0.25, 0.05, 0.20);
      targetWide = 0.22;
      targetRound = 0;
    } else if (rms > 0.04) {
      // Vowel nuclei: F1 controls aperture, F2 balance distinguishes spread vs round
      targetJaw = clamp((bandF1 * 1.45 + rms * 0.52) * 0.72, 0.05, 0.95);
      const roundRatio = clamp(((bandF2Lo + bandLow * 0.8) - bandF2Hi * 1.15) * 3.1, 0, 1);
      targetRound = roundRatio;
      const rawWide = clamp((bandF2Hi - bandF2Lo * 0.55) * 2.6, -0.4, 0.82);
      targetWide = targetRound > 0.2 ? lerp(rawWide, -0.22, targetRound * 0.75) : rawWide;
    }

    return {
      targetJaw,
      targetWide,
      targetRound,
      targetPress,
      targetEnergy: rms,
      activeSpeaking: rms > 0.065,
    };
  }

  _stepSyllableViseme(safeDt) {
    this._syllablePhase += safeDt / Math.max(0.05, this._syllableDur);
    if (this._syllablePhase >= 1) {
      this._syllablePhase = 0;
      if (this._syllablePause) {
        this._syllablePause = false;
        this._syllablesRemaining = 4 + Math.floor(Math.random() * 4);
      } else {
        this._syllablesRemaining--;
        if (this._syllablesRemaining <= 0) {
          this._syllablePause = true;
          this._syllableDur = 0.22 + Math.random() * 0.22;
        }
      }

      if (!this._syllablePause) {
        this._syllableDur = 0.14 + Math.random() * 0.12;
        const kindRoll = Math.random();
        if (kindRoll < 0.15) {
          // Bilabial closure M/B/P
          this._syllableAmp = 0.04;
          this._syllableWide = 0.0;
          this._syllableRound = 0.0;
          this._syllablePress = 0.64;
        } else if (kindRoll < 0.36) {
          // Rounded vowel O/U
          this._syllableAmp = 0.44 + Math.random() * 0.16;
          this._syllableWide = -0.24;
          this._syllableRound = 0.72;
          this._syllablePress = 0.0;
        } else if (kindRoll < 0.58) {
          // Spread vowel E/I
          this._syllableAmp = 0.36 + Math.random() * 0.16;
          this._syllableWide = 0.58;
          this._syllableRound = 0.0;
          this._syllablePress = 0.0;
        } else if (kindRoll < 0.72) {
          // Sibilant / fricative
          this._syllableAmp = 0.17;
          this._syllableWide = 0.20;
          this._syllableRound = 0.0;
          this._syllablePress = 0.0;
        } else {
          // Open stressed vowel A
          this._syllableAmp = 0.62 + Math.random() * 0.22;
          this._syllableWide = 0.08;
          this._syllableRound = 0.0;
          this._syllablePress = 0.0;
          if (this._accentCooldown <= 0) {
            this._accentEnv = Math.max(this._accentEnv, 0.72);
            this._accentCooldown = 0.32;
          }
        }
      }
    }

    if (this._syllablePause) {
      return { targetJaw: 0.02, targetWide: 0.0, targetRound: 0.0, targetPress: 0.22, targetEnergy: 0.14 };
    }
    const env = Math.sin(this._syllablePhase * Math.PI);
    const viseme = Math.pow(Math.max(0, env), 0.78);
    return {
      targetJaw: 0.02 + this._syllableAmp * viseme,
      targetWide: this._syllableWide * viseme,
      targetRound: this._syllableRound * viseme,
      targetPress: this._syllablePress * viseme,
      targetEnergy: clamp(0.22 + Math.max(this._syllableAmp, this._syllablePress * 0.45) * viseme * 0.74, 0, 1),
    };
  }

  setSimulatedSpeech(active) {
    this.simulating = Boolean(active);
    if (this.simulating) {
      this._stanceYaw = (Math.random() - 0.5) * 0.036;
      this._stanceTilt = (Math.random() - 0.5) * 0.024;
    }
    this._notify();
  }

  toggleSimulatedSpeech() {
    this.setSimulatedSpeech(!this.simulating);
    return this.simulating;
  }

  triggerBlink() {
    if (this.blinkPhase < 0) {
      this.blinkPhase = 0;
      this.blinkDuration = 0.175;
    }
  }

  /**
   * Drives realistic 5-viseme syllable bursts from arbitrary text, optionally with browser TTS.
   */
  speakText(text, options = false) {
    const opts = typeof options === 'boolean' ? { useVoice: options } : options || {};
    const useVoice = Boolean(opts.useVoice);
    const durationMs = Number(opts.durationMs);
    const clean = (text || '').trim();
    if (!clean) return Promise.resolve({ completed: false });

    this.stopAudio();
    this.stopPhrase();

    const built = buildPhoneticTimeline(clean);
    const timeline = built.timeline;
    let totalDur = built.totalDur;

    if (timeline.length === 0) return Promise.resolve({ completed: false });

    if (Number.isFinite(durationMs) && durationMs > 0) {
      const targetSec = Math.max(0.25, durationMs / 1000);
      const scale = targetSec / Math.max(0.05, totalDur);
      for (const seg of timeline) {
        seg.start *= scale;
        seg.end *= scale;
      }
      totalDur = targetSec;
    }

    this.phraseTimeline = timeline;
    this.phraseDuration = totalDur;
    this.phraseElapsed = 0;
    this.phraseActive = true;
    this._lastPhraseSegIdx = -1;
    this._activeTextCue = detectTextCue(clean);
    this._stanceYaw = (Math.random() - 0.5) * 0.04;
    this._stanceTilt = (Math.random() - 0.5) * 0.026;

    const donePromise = new Promise((resolve) => {
      this._phraseResolve = resolve;
    });

    if (useVoice && typeof window !== 'undefined' && 'speechSynthesis' in window) {
      try {
        window.speechSynthesis.cancel();
        const utter = new SpeechSynthesisUtterance(clean);
        utter.lang = 'zh-CN';
        utter.rate = 0.96;
        utter.pitch = 0.84;
        const voices = window.speechSynthesis.getVoices();
        const zhVoice = voices.find((v) => /zh|cmn|chinese/i.test(v.lang));
        if (zhVoice) utter.voice = zhVoice;
        utter.onend = () => {
          if (this.phraseActive) {
            const resolve = this._phraseResolve;
            this._phraseResolve = null;
            this.phraseActive = false;
            this._activeTextCue = null;
            this._notify();
            if (resolve) resolve({ completed: true });
          }
        };
        window.speechSynthesis.speak(utter);
      } catch {
        // Ignore TTS platform errors; visual articulation continues
      }
    }

    this._notify();
    return donePromise;
  }

  stopPhrase() {
    const resolve = this._phraseResolve;
    this._phraseResolve = null;

    this.phraseActive = false;
    this.phraseTimeline = [];
    this.phraseElapsed = 0;
    this.phraseDuration = 0;
    this._lastPhraseSegIdx = -1;
    this._activeTextCue = null;
    if (typeof window !== 'undefined' && 'speechSynthesis' in window) {
      try {
        window.speechSynthesis.cancel();
      } catch {
        // ignore
      }
    }
    this._notify();
    if (resolve) resolve({ completed: false });
  }

  /**
   * Plays an external TTS audio source (URL, data URI, base64, Blob, ArrayBuffer, or HTMLAudioElement)
   * and drives real-time 5-viseme lip-sync via Web Audio AnalyserNode.
   */
  async playAudio(source, options = {}) {
    if (!source) return { completed: false };

    this.stopAudio();
    this.stopPhrase();
    this.simulating = false;

    const token = ++this._audioPlayToken;
    const volume = clamp(options.volume ?? 1.0, 0, 1.5);

    const resolveDone = (completed) => {
      const res = this._audioResolve;
      this._audioResolve = null;
      if (res) res({ completed });
    };

    const playPromise = new Promise((resolve) => {
      this._audioResolve = resolve;
    });

    const playViaElementFallback = (elOrUrl, isElement) => {
      if (token !== this._audioPlayToken) {
        resolveDone(false);
        return;
      }

      const audio = isElement ? elOrUrl : new Audio(elOrUrl);
      if (!isElement && /^https?:/i.test(elOrUrl)) {
        audio.crossOrigin = 'anonymous';
      }
      audio.volume = clamp(volume, 0, 1);
      this._ttsHtmlAudio = audio;

      let connectedAnalyser = false;
      try {
        const ctx = this._ensureTtsContext();
        let srcNode = this._ttsElementSources.get(audio);
        if (!srcNode) {
          srcNode = ctx.createMediaElementSource(audio);
          this._ttsElementSources.set(audio, srcNode);
        }
        srcNode.disconnect();
        const gainNode = ctx.createGain();
        gainNode.gain.setValueAtTime(volume, ctx.currentTime);
        srcNode.connect(gainNode);
        gainNode.connect(this._ttsAnalyser);
        this._ttsAnalyser.connect(ctx.destination);
        this._ttsGain = gainNode;
        connectedAnalyser = true;
      } catch {
        connectedAnalyser = false;
      }

      this._audioFallbackSynth = !connectedAnalyser;

      const cleanup = (completed) => {
        audio.removeEventListener('playing', onPlaying);
        audio.removeEventListener('ended', onEnded);
        audio.removeEventListener('error', onError);
        if (token === this._audioPlayToken) {
          this.audioActive = false;
          this._audioFallbackSynth = false;
          this._ttsHtmlAudio = null;
          this._notify();
        }
        resolveDone(completed);
      };

      const onPlaying = () => {
        if (token !== this._audioPlayToken) return;
        this.audioActive = true;
        this._notify();
      };
      const onEnded = () => cleanup(true);
      const onError = () => cleanup(false);

      audio.addEventListener('playing', onPlaying);
      audio.addEventListener('ended', onEnded);
      audio.addEventListener('error', onError);

      this.audioActive = true;
      this._notify();

      Promise.resolve(audio.play()).catch(() => cleanup(false));
    };

    if (typeof HTMLAudioElement !== 'undefined' && source instanceof HTMLAudioElement) {
      playViaElementFallback(source, true);
      return playPromise;
    }

    let arrayBuffer = null;
    let urlForFallback = null;

    try {
      if (source instanceof ArrayBuffer) {
        arrayBuffer = source.slice(0);
      } else if (ArrayBuffer.isView(source)) {
        arrayBuffer = source.buffer.slice(source.byteOffset, source.byteOffset + source.byteLength);
      } else if (typeof Blob !== 'undefined' && source instanceof Blob) {
        arrayBuffer = await source.arrayBuffer();
      } else if (typeof source === 'string') {
        const trimmed = source.trim();
        if (options.base64 || trimmed.startsWith('data:')) {
          arrayBuffer = decodeBase64ToArrayBuffer(trimmed);
        } else {
          urlForFallback = trimmed;
          const resp = await fetch(trimmed);
          if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
          arrayBuffer = await resp.arrayBuffer();
        }
      }
    } catch {
      if (urlForFallback) {
        playViaElementFallback(urlForFallback, false);
        return playPromise;
      }
      resolveDone(false);
      return playPromise;
    }

    if (token !== this._audioPlayToken || !arrayBuffer) {
      resolveDone(false);
      return playPromise;
    }

    try {
      const ctx = this._ensureTtsContext();
      const audioBuffer = await ctx.decodeAudioData(arrayBuffer);
      if (token !== this._audioPlayToken) {
        resolveDone(false);
        return playPromise;
      }

      const bufSrc = ctx.createBufferSource();
      bufSrc.buffer = audioBuffer;

      const gainNode = ctx.createGain();
      gainNode.gain.setValueAtTime(volume, ctx.currentTime);

      bufSrc.connect(gainNode);
      gainNode.connect(this._ttsAnalyser);
      try {
        this._ttsAnalyser.disconnect();
      } catch {
        // ignore
      }
      this._ttsAnalyser.connect(ctx.destination);

      this._ttsBufferSource = bufSrc;
      this._ttsGain = gainNode;
      this._audioFallbackSynth = false;
      this.audioActive = true;
      this._notify();

      bufSrc.onended = () => {
        if (token !== this._audioPlayToken) return;
        this.audioActive = false;
        this._ttsBufferSource = null;
        this._notify();
        resolveDone(true);
      };

      bufSrc.start(0);
    } catch {
      if (urlForFallback) {
        playViaElementFallback(urlForFallback, false);
      } else {
        resolveDone(false);
      }
    }

    return playPromise;
  }

  stopAudio() {
    this._audioPlayToken++;
    const resolve = this._audioResolve;
    this._audioResolve = null;

    if (this._ttsBufferSource) {
      try {
        this._ttsBufferSource.onended = null;
        this._ttsBufferSource.stop();
        this._ttsBufferSource.disconnect();
      } catch {
        // ignore
      }
      this._ttsBufferSource = null;
    }

    if (this._ttsHtmlAudio) {
      try {
        this._ttsHtmlAudio.pause();
        this._ttsHtmlAudio.currentTime = 0;
      } catch {
        // ignore
      }
      this._ttsHtmlAudio = null;
    }

    this.audioActive = false;
    this._audioFallbackSynth = false;
    this._notify();
    if (resolve) resolve({ completed: false });
  }

  /**
   * Streams external RMS speech amplitude (0..1) from a host TTS engine.
   * Automatically decays to 0 after ttlMs if no fresh update arrives.
   */
  setSpeechLevel(level, mouthWide = 0, ttlMs = 350, options = {}) {
    const val = clamp(Number(level) || 0, 0, 1);
    this._extLevel = val;
    this._extWide = clamp(Number(mouthWide) || 0, -0.6, 0.85);
    this._extRound = clamp(Number(options?.mouthRound) || 0, 0, 1);
    this._extPress = clamp(Number(options?.mouthPress) || 0, 0, 1);
    this._extExpiresAt = val > 0.01 ? performance.now() + Math.max(50, Number(ttlMs) || 350) : 0;
  }

  stopAll() {
    this.simulating = false;
    this._extLevel = 0;
    this._extWide = 0;
    this._extRound = 0;
    this._extPress = 0;
    this._extExpiresAt = 0;
    this.stopAudio();
    this.stopPhrase();
    this._notify();
  }

  async toggleMic() {
    if (this.micActive) {
      this.stopMic();
      return false;
    }

    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      throw new Error('当前浏览器不支持麦克风权限接口');
    }

    const stream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true },
    });
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    const ctx = new AudioCtx();
    const source = ctx.createMediaStreamSource(stream);
    const analyser = ctx.createAnalyser();
    analyser.fftSize = 1024;
    analyser.smoothingTimeConstant = 0.34;
    source.connect(analyser);

    this._audioCtx = ctx;
    this._analyser = analyser;
    this._micStream = stream;
    this._freqData = new Uint8Array(analyser.frequencyBinCount);
    this.micActive = true;
    this._notify();
    return true;
  }

  stopMic() {
    this.micActive = false;
    if (this._micStream) {
      this._micStream.getTracks().forEach((tr) => tr.stop());
      this._micStream = null;
    }
    if (this._audioCtx) {
      this._audioCtx.close().catch(() => {});
      this._audioCtx = null;
    }
    this._analyser = null;
    this._freqData = null;
    this._notify();
  }

  _notify() {
    if (typeof this.onStateChange === 'function') {
      this.onStateChange({
        simulating: this.simulating,
        phraseActive: this.phraseActive,
        micActive: this.micActive,
        audioActive: this.audioActive,
        isSpeaking: this.simulating || this.phraseActive || this.micActive || this.audioActive,
      });
    }
  }

  update(dt, elapsed) {
    const safeDt = Math.min(0.05, Math.max(0.001, dt));

    if (this._accentCooldown > 0) {
      this._accentCooldown = Math.max(0, this._accentCooldown - safeDt);
    }
    this._accentEnv *= Math.exp(-safeDt * 6.5);

    // 1. Asymmetric physiological blinking (fast close, brief hold, smooth exponential reopen)
    if (elapsed >= this.nextBlinkAt && this.blinkPhase < 0) {
      this.blinkPhase = 0;
      this.blinkDuration = 0.175;
      this.pendingDoubleBlink = Math.random() < 0.18;
      this.nextBlinkAt = elapsed + (this.pendingDoubleBlink ? 0.28 : 2.9 + Math.random() * 2.9);
    }

    let blink = 0;
    if (this.blinkPhase >= 0) {
      this.blinkPhase += safeDt / this.blinkDuration;
      if (this.blinkPhase >= 1) {
        this.blinkPhase = -1;
        blink = 0;
        if (this.pendingDoubleBlink) {
          this.pendingDoubleBlink = false;
          this.nextBlinkAt = elapsed + 0.11;
        }
      } else {
        const p = this.blinkPhase;
        if (p < 0.30) {
          blink = Math.sin((p / 0.30) * Math.PI * 0.5);
        } else if (p < 0.40) {
          blink = 1.0;
        } else {
          const u = (p - 0.40) / 0.60;
          blink = Math.pow(Math.max(0, 1.0 - u), 1.65);
        }
        blink = clamp(blink, 0, 1);
      }
    }

    // 2. Determine target 5-viseme mouth & speech channels
    let targetJaw = 0;
    let targetWide = 0;
    let targetRound = 0;
    let targetPress = 0;
    let targetEnergy = 0;
    let activeSpeaking = false;

    const nowMs = performance.now();
    const extActive = this._extExpiresAt > nowMs && this._extLevel > 0.01;
    if (!extActive && this._extExpiresAt !== 0) {
      this._extLevel = 0;
      this._extRound = 0;
      this._extPress = 0;
      this._extExpiresAt = 0;
    }

    if (this.audioActive) {
      if (!this._audioFallbackSynth && this._ttsAnalyser && this._ttsFreqData) {
        const res = this._analyzeSpectrum(this._ttsAnalyser, this._ttsFreqData, safeDt, 0.032);
        targetJaw = res.targetJaw;
        targetWide = res.targetWide;
        targetRound = res.targetRound;
        targetPress = res.targetPress;
        targetEnergy = Math.max(0.14, res.targetEnergy);
        activeSpeaking = true;
      } else {
        const res = this._stepSyllableViseme(safeDt);
        targetJaw = res.targetJaw;
        targetWide = res.targetWide;
        targetRound = res.targetRound;
        targetPress = res.targetPress;
        targetEnergy = res.targetEnergy;
        activeSpeaking = true;
      }
    } else if (extActive) {
      targetJaw = clamp(this._extLevel * 0.88, 0, 1);
      targetWide = this._extWide;
      targetRound = this._extRound;
      targetPress = this._extPress;
      targetEnergy = this._extLevel;
      activeSpeaking = this._extLevel > 0.06;
    } else if (this.micActive && this._analyser && this._freqData) {
      const res = this._analyzeSpectrum(this._analyser, this._freqData, safeDt, 0.042);
      targetJaw = res.targetJaw;
      targetWide = res.targetWide;
      targetRound = res.targetRound;
      targetPress = res.targetPress;
      targetEnergy = res.targetEnergy;
      activeSpeaking = res.activeSpeaking;
    } else if (this.phraseActive) {
      this.phraseElapsed += safeDt;
      if (this.phraseElapsed >= this.phraseDuration) {
        const resolve = this._phraseResolve;
        this._phraseResolve = null;
        this.phraseActive = false;
        this._activeTextCue = null;
        this._notify();
        if (resolve) resolve({ completed: true });
      } else {
        activeSpeaking = true;
        for (let i = 0; i < this.phraseTimeline.length; i++) {
          const seg = this.phraseTimeline[i];
          if (this.phraseElapsed >= seg.start && this.phraseElapsed <= seg.end) {
            if (i !== this._lastPhraseSegIdx) {
              this._lastPhraseSegIdx = i;
              if (seg.accent && this._accentCooldown <= 0) {
                this._accentEnv = Math.max(this._accentEnv, 0.82);
                this._accentCooldown = 0.28;
              }
              if (seg.isPause) {
                this._stanceYaw = (Math.random() - 0.5) * 0.044;
                this._stanceTilt = (Math.random() - 0.5) * 0.028;
              }
            }

            const u = clamp((this.phraseElapsed - seg.start) / Math.max(0.01, seg.end - seg.start), 0, 1);
            if (seg.isPause) {
              const pEnv = Math.sin(u * Math.PI);
              targetJaw = 0.02;
              targetPress = seg.press * pEnv;
              targetEnergy = 0.14;
            } else if (seg.cjkTwoPart) {
              if (u < 0.26) {
                const cu = u / 0.26;
                const onsetEnv = Math.sin(cu * Math.PI);
                targetPress = (seg.onsetPress || 0.12) * onsetEnv;
                targetJaw = lerp(0.03, seg.amp * 0.42, cu);
                targetWide = seg.wide * 0.35 * cu;
                targetRound = seg.round * 0.35 * cu;
                targetEnergy = clamp(0.24 + seg.amp * 0.35 * cu, 0, 1);
              } else {
                const nu = (u - 0.26) / 0.74;
                const nucEnv = Math.pow(Math.max(0, Math.sin(nu * Math.PI)), 0.72);
                targetJaw = seg.amp * nucEnv;
                targetWide = seg.wide * nucEnv;
                targetRound = seg.round * nucEnv;
                targetPress = 0;
                targetEnergy = clamp(0.28 + seg.amp * nucEnv * 0.68, 0, 1);
              }
            } else {
              const env = Math.sin(u * Math.PI);
              const syllabic = Math.pow(Math.max(0, env), 0.74);
              targetJaw = seg.amp * syllabic;
              targetWide = seg.wide * syllabic;
              targetRound = seg.round * syllabic;
              targetPress = seg.press * syllabic;
              targetEnergy = clamp(0.26 + Math.max(seg.amp, seg.press * 0.45) * syllabic * 0.68, 0, 1);
            }
            break;
          }
        }
        if (targetEnergy === 0) {
          targetEnergy = 0.14;
        }
      }
    } else if (this.simulating) {
      activeSpeaking = true;
      const res = this._stepSyllableViseme(safeDt);
      targetJaw = res.targetJaw;
      targetWide = res.targetWide;
      targetRound = res.targetRound;
      targetPress = res.targetPress;
      targetEnergy = res.targetEnergy;
    }

    // Soft-knee compression for natural mouth ceiling
    const softJaw = Math.tanh(targetJaw * 1.18) * 0.90;

    const attack = 1 - Math.exp(-safeDt * 19.0);
    const release = 1 - Math.exp(-safeDt * 12.5);
    this.state.jawOpen = lerp(this.state.jawOpen, softJaw, softJaw > this.state.jawOpen ? attack : release);
    this.state.mouthWide = lerp(this.state.mouthWide, targetWide, 1 - Math.exp(-safeDt * 13.5));
    this.state.mouthRound = lerp(this.state.mouthRound, targetRound, 1 - Math.exp(-safeDt * 14.0));
    this.state.mouthPress = lerp(this.state.mouthPress, targetPress, 1 - Math.exp(-safeDt * 18.0));
    this.state.speechEnergy = lerp(this.state.speechEnergy, targetEnergy, 1 - Math.exp(-safeDt * 10.5));
    this.state.accentPulse = clamp(this._accentEnv, 0, 1);
    this.state.textCue = this.phraseActive ? this._activeTextCue : null;

    if (this.state.speechEnergy > 0.04) {
      this.speechWave += safeDt * (1.3 + this.state.speechEnergy * 2.2);
    }

    // 3. Breathing and prosody-driven head kinematics (zero metronome sine bobbing)
    const breath = Math.sin(elapsed * 1.15) * 0.5 + Math.sin(elapsed * 2.3) * 0.15;

    if (activeSpeaking && elapsed >= this._nextStanceAt) {
      this._stanceYaw = (Math.random() - 0.5) * 0.046;
      this._stanceTilt = (Math.random() - 0.5) * 0.030;
      this._nextStanceAt = elapsed + 1.8 + Math.random() * 2.0;
    }

    const talkActivity = activeSpeaking ? clamp(0.35 + this.state.speechEnergy, 0, 1) : 0;
    const targetNodX = talkActivity * (this._accentEnv * 0.022 - 0.004);
    const targetNodY = activeSpeaking ? this._stanceYaw * (0.65 + talkActivity * 0.35) : 0;
    const targetTiltZ = activeSpeaking ? this._stanceTilt * (0.65 + talkActivity * 0.35) : 0;

    this.state.blink = blink;
    this.state.breath = breath;
    this.state.speechWave = this.speechWave;
    this.state.headNodX = lerp(this.state.headNodX, targetNodX, 1 - Math.exp(-safeDt * 6.5));
    this.state.headNodY = lerp(this.state.headNodY, targetNodY, 1 - Math.exp(-safeDt * 3.2));
    this.state.headTiltZ = lerp(this.state.headTiltZ, targetTiltZ, 1 - Math.exp(-safeDt * 3.2));
    this.state.isSpeaking = activeSpeaking || this.state.speechEnergy > 0.08;

    if (this.state.isSpeaking && !this._wasSpeaking) {
      this._wasSpeaking = true;
      this.onSpeechStart?.();
    } else if (!this.state.isSpeaking && this._wasSpeaking) {
      this._wasSpeaking = false;
      this.onSpeechEnd?.();
    }

    return this.state;
  }

  dispose() {
    this.stopAll();
    this.stopMic();
    if (this._ttsCtx) {
      this._ttsCtx.close().catch(() => {});
      this._ttsCtx = null;
    }
  }
}

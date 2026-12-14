(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.MusicSynthEngine = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  function midiToFreq(midi) {
    return 440 * Math.pow(2, (midi - 69) / 12);
  }

  function buildImpulseResponse(ctx, duration = 2.8, decay = 2.6) {
    const sr = ctx.sampleRate;
    const length = Math.max(1, Math.floor(sr * duration));
    const impulse = ctx.createBuffer(2, length, sr);
    for (let ch = 0; ch < 2; ch++) {
      const data = impulse.getChannelData(ch);
      let lp = 0;
      let seed = ch === 0 ? 1234567 : 89101112;
      for (let i = 0; i < length; i++) {
        seed = (seed * 1664525 + 1013904223) >>> 0;
        const white = (seed / 4294967296) * 2 - 1;
        const env = Math.pow(1 - i / length, decay);
        lp = lp * 0.72 + white * 0.28;
        data[i] = lp * env * 0.65;
      }
    }
    return impulse;
  }

  function createAudioEngine(ctx, options = {}) {
    const isOffline = Boolean(options.isOffline);
    const baseBeat = Number(options.baseBeat) > 0 ? Number(options.baseBeat) : 60 / 74;
    const initialVol = Number.isFinite(Number(options.volume)) ? Number(options.volume) : 0.85;

    const masterGain = ctx.createGain();
    masterGain.gain.value = 0.85;

    const compressor = ctx.createDynamicsCompressor();
    compressor.threshold.value = -14;
    compressor.knee.value = 18;
    compressor.ratio.value = 3;
    compressor.attack.value = 0.01;
    compressor.release.value = 0.2;

    const lowShelf = ctx.createBiquadFilter();
    lowShelf.type = 'lowshelf';
    lowShelf.frequency.value = 180;
    lowShelf.gain.value = 1.5;

    const volumeGain = ctx.createGain();
    volumeGain.gain.value = Math.max(0, Math.min(1.5, initialVol));

    const dryBus = ctx.createGain();
    dryBus.gain.value = 0.88;

    const reverbSend = ctx.createGain();
    reverbSend.gain.value = 0.34;

    const convolver = ctx.createConvolver();
    convolver.buffer = buildImpulseResponse(ctx, 2.8, 2.6);

    const delayInput = ctx.createGain();
    delayInput.gain.value = 0.26;
    const delayNode = ctx.createDelay(1.0);
    delayNode.delayTime.value = Math.min(0.95, baseBeat * 0.5);
    const delayFilter = ctx.createBiquadFilter();
    delayFilter.type = 'lowpass';
    delayFilter.frequency.value = 2400;
    const delayFeedback = ctx.createGain();
    delayFeedback.gain.value = 0.22;

    delayInput.connect(delayNode);
    delayNode.connect(delayFilter);
    delayFilter.connect(delayFeedback);
    delayFeedback.connect(delayNode);
    delayFilter.connect(dryBus);
    delayFilter.connect(reverbSend);

    dryBus.connect(masterGain);
    reverbSend.connect(convolver);
    convolver.connect(masterGain);

    masterGain.connect(compressor);
    compressor.connect(lowShelf);
    lowShelf.connect(volumeGain);

    let analyser = null;
    if (!isOffline && typeof ctx.createAnalyser === 'function') {
      analyser = ctx.createAnalyser();
      analyser.fftSize = 512;
      analyser.smoothingTimeConstant = 0.84;
      volumeGain.connect(analyser);
      analyser.connect(ctx.destination);
    } else {
      volumeGain.connect(ctx.destination);
    }

    // Pre-baked 25ms felt hammer noise buffer
    const noiseLen = Math.max(1, Math.floor(ctx.sampleRate * 0.025));
    const noiseBuffer = ctx.createBuffer(1, noiseLen, ctx.sampleRate);
    const nd = noiseBuffer.getChannelData(0);
    let nSeed = 424242;
    for (let i = 0; i < noiseLen; i++) {
      nSeed = (nSeed * 1664525 + 1013904223) >>> 0;
      const env = 1 - i / noiseLen;
      nd[i] = ((nSeed / 4294967296) * 2 - 1) * env * env;
    }

    const activeVoices = new Set();

    function registerVoice(gainNode, stopNodes, endTime) {
      const voice = {
        fadeOut(now) {
          try {
            gainNode.gain.cancelScheduledValues(now);
            gainNode.gain.setValueAtTime(Math.max(gainNode.gain.value, 0.0001), now);
            gainNode.gain.exponentialRampToValueAtTime(0.0001, now + 0.05);
            for (const n of stopNodes) {
              try {
                n.stop(now + 0.06);
              } catch (_) {}
            }
          } catch (_) {}
          activeVoices.delete(voice);
        },
      };
      activeVoices.add(voice);
      if (!isOffline) {
        const ms = Math.max(50, (endTime - ctx.currentTime) * 1000 + 100);
        setTimeout(() => activeVoices.delete(voice), ms);
      }
    }

    function stopAllVoices() {
      const now = ctx.currentTime;
      for (const v of Array.from(activeVoices)) {
        v.fadeOut(now);
      }
    }

    function setVolume(vol) {
      const clamped = Math.max(0, Math.min(1.5, Number(vol) || 0));
      if (typeof volumeGain.gain.setTargetAtTime === 'function') {
        volumeGain.gain.setTargetAtTime(clamped, ctx.currentTime, 0.015);
      } else {
        volumeGain.gain.value = clamped;
      }
    }

    function playPianoNote(t, duration, midi, vel) {
      const safeDur = Math.max(0.12, duration);
      const freq = midiToFreq(midi);
      const endT = t + safeDur + 1.45;
      const voiceGain = ctx.createGain();
      const filter = ctx.createBiquadFilter();
      filter.type = 'lowpass';
      filter.Q.value = 0.7;

      const startCutoff = Math.min(4800, 900 + vel * 2600);
      const settleCutoff = Math.max(200, 420 + vel * 450);
      filter.frequency.setValueAtTime(startCutoff, t);
      filter.frequency.exponentialRampToValueAtTime(settleCutoff, t + 0.9);

      const oscTri = ctx.createOscillator();
      oscTri.type = 'triangle';
      oscTri.frequency.setValueAtTime(freq, t);

      const oscUni = ctx.createOscillator();
      oscUni.type = 'sine';
      oscUni.frequency.setValueAtTime(freq, t);
      oscUni.detune.setValueAtTime(2.2, t);

      const oscH2 = ctx.createOscillator();
      oscH2.type = 'sine';
      oscH2.frequency.setValueAtTime(freq * 2, t);
      const h2Gain = ctx.createGain();
      h2Gain.gain.setValueAtTime(0.28, t);
      h2Gain.gain.exponentialRampToValueAtTime(0.02, t + Math.max(0.1, Math.min(1.2, safeDur * 0.8)));

      const oscH3 = ctx.createOscillator();
      oscH3.type = 'sine';
      oscH3.frequency.setValueAtTime(freq * 3, t);
      const h3Gain = ctx.createGain();
      h3Gain.gain.setValueAtTime(0.09, t);
      h3Gain.gain.exponentialRampToValueAtTime(0.004, t + 0.45);

      const hammerSrc = ctx.createBufferSource();
      hammerSrc.buffer = noiseBuffer;
      const hammerBp = ctx.createBiquadFilter();
      hammerBp.type = 'bandpass';
      hammerBp.frequency.value = 600;
      hammerBp.Q.value = 1.2;
      const hammerGain = ctx.createGain();
      hammerGain.gain.value = vel * 0.025;
      hammerSrc.connect(hammerBp);
      hammerBp.connect(hammerGain);
      hammerGain.connect(voiceGain);

      const peakAmp = Math.max(0.001, 0.16 * vel);
      voiceGain.gain.setValueAtTime(0.0001, t);
      voiceGain.gain.linearRampToValueAtTime(peakAmp, t + 0.012);
      voiceGain.gain.exponentialRampToValueAtTime(Math.max(0.0002, peakAmp * 0.35), t + Math.min(safeDur, 1.0) + 0.25);
      voiceGain.gain.exponentialRampToValueAtTime(0.0001, endT);

      oscTri.connect(filter);
      oscUni.connect(filter);
      oscH2.connect(h2Gain);
      h2Gain.connect(filter);
      oscH3.connect(h3Gain);
      h3Gain.connect(filter);

      filter.connect(voiceGain);
      voiceGain.connect(dryBus);
      voiceGain.connect(reverbSend);

      const stopNodes = [oscTri, oscUni, oscH2, oscH3, hammerSrc];
      for (const n of stopNodes) n.start(t);
      oscTri.stop(endT + 0.04);
      oscUni.stop(endT + 0.04);
      oscH2.stop(endT + 0.04);
      oscH3.stop(endT + 0.04);
      hammerSrc.stop(t + 0.024);

      registerVoice(voiceGain, stopNodes, endT);
    }

    function playPadNote(t, duration, midi, vel) {
      const safeDur = Math.max(0.2, duration);
      const freq = midiToFreq(midi);
      const endT = t + safeDur + 1.4;
      const voiceGain = ctx.createGain();

      const filter = ctx.createBiquadFilter();
      filter.type = 'lowpass';
      filter.Q.value = 0.6;
      filter.frequency.setValueAtTime(580, t);
      filter.frequency.linearRampToValueAtTime(880, t + Math.min(safeDur * 0.6, 1.4));
      filter.frequency.linearRampToValueAtTime(520, endT);

      const osc1 = ctx.createOscillator();
      osc1.type = 'sawtooth';
      osc1.frequency.setValueAtTime(freq, t);
      osc1.detune.setValueAtTime(-5, t);

      const osc2 = ctx.createOscillator();
      osc2.type = 'sawtooth';
      osc2.frequency.setValueAtTime(freq, t);
      osc2.detune.setValueAtTime(5, t);

      const osc3 = ctx.createOscillator();
      osc3.type = 'triangle';
      osc3.frequency.setValueAtTime(freq, t);

      const peakAmp = Math.max(0.001, 0.045 * (vel / 0.35));
      const attackEnd = t + Math.min(0.65, safeDur * 0.45);
      const sustainEnd = Math.max(attackEnd + 0.05, t + Math.max(0.7, safeDur * 0.85));
      voiceGain.gain.setValueAtTime(0.0001, t);
      voiceGain.gain.linearRampToValueAtTime(peakAmp, attackEnd);
      voiceGain.gain.setValueAtTime(peakAmp * 0.9, sustainEnd);
      voiceGain.gain.exponentialRampToValueAtTime(0.0001, endT);

      osc1.connect(filter);
      osc2.connect(filter);
      osc3.connect(filter);
      filter.connect(voiceGain);
      voiceGain.connect(dryBus);
      voiceGain.connect(reverbSend);

      const stopNodes = [osc1, osc2, osc3];
      for (const n of stopNodes) {
        n.start(t);
        n.stop(endT + 0.04);
      }
      registerVoice(voiceGain, stopNodes, endT);
    }

    function playCelestaNote(t, duration, midi, vel, boost = 1.0) {
      const freq = midiToFreq(midi);
      const endT = t + Math.max(duration, 2.2);
      const voiceGain = ctx.createGain();

      const osc1 = ctx.createOscillator();
      osc1.type = 'sine';
      osc1.frequency.setValueAtTime(freq, t);

      const osc2 = ctx.createOscillator();
      osc2.type = 'sine';
      osc2.frequency.setValueAtTime(freq * 2, t);
      const g2 = ctx.createGain();
      g2.gain.setValueAtTime(0.18, t);
      g2.gain.exponentialRampToValueAtTime(0.01, t + 0.9);

      const osc3 = ctx.createOscillator();
      osc3.type = 'sine';
      osc3.frequency.setValueAtTime(freq * 3, t);
      const g3 = ctx.createGain();
      g3.gain.setValueAtTime(0.14, t);
      g3.gain.exponentialRampToValueAtTime(0.002, t + 0.3);

      const peakAmp = Math.max(0.001, 0.11 * vel * boost);
      voiceGain.gain.setValueAtTime(0.0001, t);
      voiceGain.gain.linearRampToValueAtTime(peakAmp, t + 0.004);
      voiceGain.gain.exponentialRampToValueAtTime(0.0001, endT);

      osc1.connect(voiceGain);
      osc2.connect(g2);
      g2.connect(voiceGain);
      osc3.connect(g3);
      g3.connect(voiceGain);

      voiceGain.connect(dryBus);
      voiceGain.connect(reverbSend);
      voiceGain.connect(delayInput);

      const stopNodes = [osc1, osc2, osc3];
      for (const n of stopNodes) {
        n.start(t);
        n.stop(endT + 0.04);
      }
      registerVoice(voiceGain, stopNodes, endT);
    }

    function playBassNote(t, duration, midi, vel) {
      const safeDur = Math.max(0.15, duration);
      const freq = midiToFreq(midi);
      const endT = t + safeDur + 0.6;
      const voiceGain = ctx.createGain();

      const filter = ctx.createBiquadFilter();
      filter.type = 'lowpass';
      filter.frequency.value = 320;

      const oscTri = ctx.createOscillator();
      oscTri.type = 'triangle';
      oscTri.frequency.setValueAtTime(freq, t);

      const oscSub = ctx.createOscillator();
      oscSub.type = 'sine';
      oscSub.frequency.setValueAtTime(freq, t);

      const peakAmp = Math.max(0.001, 0.18 * vel);
      const sustainEnd = Math.max(t + 0.1, t + safeDur * 0.8);
      voiceGain.gain.setValueAtTime(0.0001, t);
      voiceGain.gain.linearRampToValueAtTime(peakAmp, t + 0.08);
      voiceGain.gain.setValueAtTime(peakAmp * 0.85, sustainEnd);
      voiceGain.gain.exponentialRampToValueAtTime(0.0001, endT);

      oscTri.connect(filter);
      oscSub.connect(filter);
      filter.connect(voiceGain);
      voiceGain.connect(dryBus);
      voiceGain.connect(reverbSend);

      const stopNodes = [oscTri, oscSub];
      for (const n of stopNodes) {
        n.start(t);
        n.stop(endT + 0.04);
      }
      registerVoice(voiceGain, stopNodes, endT);
    }

    function triggerEvent(ev, whenSec, timbreMode = 'ensemble') {
      if (timbreMode === 'piano') {
        if (ev.inst === 'piano') {
          playPianoNote(whenSec, ev.duration, ev.midi, ev.vel);
        }
      } else if (timbreMode === 'musicbox') {
        if (ev.inst === 'piano') {
          const shifted = ev.midi < 54 ? ev.midi + 12 : ev.midi;
          playCelestaNote(whenSec, Math.min(ev.duration, 2.0), shifted, ev.vel * 0.9, 1.15);
        } else if (ev.inst === 'celesta') {
          playCelestaNote(whenSec, ev.duration, ev.midi, ev.vel, 1.0);
        }
      } else {
        if (ev.inst === 'piano') playPianoNote(whenSec, ev.duration, ev.midi, ev.vel);
        else if (ev.inst === 'pad') playPadNote(whenSec, ev.duration, ev.midi, ev.vel);
        else if (ev.inst === 'celesta') playCelestaNote(whenSec, ev.duration, ev.midi, ev.vel, 1.0);
        else if (ev.inst === 'bass') playBassNote(whenSec, ev.duration, ev.midi, ev.vel);
      }
    }

    return { analyser, triggerEvent, stopAllVoices, setVolume };
  }

  function findEventIndexAt(events, t) {
    let lo = 0;
    let hi = events.length;
    while (lo < hi) {
      const mid = (lo + hi) >> 1;
      if (events[mid].time < t) lo = mid + 1;
      else hi = mid;
    }
    return lo;
  }

  function createScorePlayer(compiledScore, options = {}) {
    const events = compiledScore?.events || [];
    const sections = compiledScore?.sections || [];
    const barTimes = compiledScore?.barTimes || [0];
    const totalDuration = Math.max(0.5, Number(compiledScore?.totalDuration || 1));
    const baseBeat = compiledScore?.meta?.baseBeat || 60 / 74;

    let isPlaying = false;
    let isLoop = Boolean(options.loop);
    let timbreMode = options.timbre || compiledScore?.meta?.timbre || 'ensemble';
    let volume = Number.isFinite(Number(options.volume)) ? Number(options.volume) : 0.85;
    let songOffset = 0;
    let playStartAudioTime = 0;
    let nextEventIdx = 0;
    let schedulerTimer = null;
    let audioCtx = null;
    let engine = null;

    function notifyState() {
      if (typeof options.onStateChange === 'function') {
        options.onStateChange(getState());
      }
    }

    function ensureContext() {
      if (!audioCtx) {
        const AudioCtx = options.AudioContextClass || (typeof window !== 'undefined' && (window.AudioContext || window.webkitAudioContext));
        if (!AudioCtx) throw new Error('当前浏览器不支持 Web Audio');
        audioCtx = new AudioCtx();
        const factory = options.createEngine || createAudioEngine;
        engine = factory(audioCtx, { isOffline: false, baseBeat, volume });
      }
      if (typeof audioCtx.resume === 'function' && audioCtx.state === 'suspended') {
        audioCtx.resume();
      }
    }

    function getCurrentTime() {
      if (!isPlaying || !audioCtx) return songOffset;
      return Math.min(totalDuration, Math.max(0, songOffset + (audioCtx.currentTime - playStartAudioTime)));
    }

    function getSectionName(t = getCurrentTime()) {
      for (let i = sections.length - 1; i >= 0; i--) {
        if (t >= sections[i].startTime - 0.05) return sections[i].name;
      }
      return sections[0]?.name || '';
    }

    function getCurrentBar(t = getCurrentTime()) {
      const totalBars = Math.max(1, barTimes.length - 2);
      for (let b = totalBars; b >= 1; b--) {
        if (t >= barTimes[b] - 0.02) return b;
      }
      return 1;
    }

    function schedulerTick() {
      if (!isPlaying || !audioCtx) return;
      const now = audioCtx.currentTime;
      const currentSongT = songOffset + (now - playStartAudioTime);
      const lookaheadSongT = currentSongT + 0.12;

      while (nextEventIdx < events.length && events[nextEventIdx].time <= lookaheadSongT) {
        const ev = events[nextEventIdx];
        const when = playStartAudioTime + (ev.time - songOffset);
        if (when >= now - 0.02) {
          engine.triggerEvent(ev, Math.max(now, when), timbreMode);
        }
        nextEventIdx++;
      }

      if (currentSongT >= totalDuration) {
        if (isLoop) {
          songOffset = 0;
          playStartAudioTime = now;
          nextEventIdx = 0;
          notifyState();
        } else {
          pause(true);
          if (typeof options.onEnded === 'function') {
            options.onEnded();
          }
        }
      }
    }

    function play() {
      ensureContext();
      if (songOffset >= totalDuration - 0.1) {
        songOffset = 0;
      }
      isPlaying = true;
      playStartAudioTime = audioCtx.currentTime;
      nextEventIdx = findEventIndexAt(events, songOffset);
      engine.setVolume(volume);
      schedulerTick();
      clearInterval(schedulerTimer);
      schedulerTimer = setInterval(schedulerTick, 25);
      notifyState();
    }

    function pause(resetToStart = false) {
      if (isPlaying && audioCtx) {
        songOffset = resetToStart ? 0 : getCurrentTime();
      } else if (resetToStart) {
        songOffset = 0;
      }
      isPlaying = false;
      clearInterval(schedulerTimer);
      schedulerTimer = null;
      if (engine) engine.stopAllVoices();
      notifyState();
    }

    function stop() {
      pause(true);
    }

    function restart() {
      songOffset = 0;
      nextEventIdx = 0;
      if (engine) engine.stopAllVoices();
      play();
    }

    function seekTo(targetSec) {
      const clamped = Math.max(0, Math.min(totalDuration, Number(targetSec) || 0));
      songOffset = clamped;
      nextEventIdx = findEventIndexAt(events, clamped);
      if (engine) engine.stopAllVoices();
      if (isPlaying && audioCtx) {
        playStartAudioTime = audioCtx.currentTime;
        schedulerTick();
      }
      notifyState();
    }

    function setLoop(loop) {
      isLoop = Boolean(loop);
      notifyState();
    }

    function setTimbre(mode) {
      if (!['ensemble', 'piano', 'musicbox'].includes(mode) || mode === timbreMode) return;
      timbreMode = mode;
      if (isPlaying && engine && audioCtx) {
        songOffset = getCurrentTime();
        playStartAudioTime = audioCtx.currentTime;
        nextEventIdx = findEventIndexAt(events, songOffset);
        engine.stopAllVoices();
        schedulerTick();
      }
      notifyState();
    }

    function setVolume(vol) {
      volume = Math.max(0, Math.min(1.5, Number(vol) || 0));
      if (engine) engine.setVolume(volume);
    }

    function getState() {
      const currentTime = getCurrentTime();
      return {
        playing: isPlaying,
        loop: isLoop,
        timbre: timbreMode,
        volume,
        currentTime,
        totalDuration,
        bar: getCurrentBar(currentTime),
        section: getSectionName(currentTime),
      };
    }

    function getAnalyser() {
      return engine ? engine.analyser : null;
    }

    function destroy() {
      stop();
      if (audioCtx && typeof audioCtx.close === 'function') {
        try {
          audioCtx.close();
        } catch (_) {}
      }
      audioCtx = null;
      engine = null;
    }

    return {
      play,
      pause,
      stop,
      restart,
      seekTo,
      setLoop,
      setTimbre,
      setVolume,
      getCurrentTime,
      getSectionName,
      getCurrentBar,
      getState,
      getAnalyser,
      schedulerTick,
      destroy,
    };
  }

  function encodeWavBuffer(buffer) {
    const numChannels = 2;
    const sampleRate = buffer.sampleRate;
    const length = buffer.length;
    const dataBytes = length * numChannels * 2;
    const arrayBuffer = new ArrayBuffer(44 + dataBytes);
    const view = new DataView(arrayBuffer);

    function writeStr(offset, str) {
      for (let i = 0; i < str.length; i++) view.setUint8(offset + i, str.charCodeAt(i));
    }

    writeStr(0, 'RIFF');
    view.setUint32(4, 36 + dataBytes, true);
    writeStr(8, 'WAVE');
    writeStr(12, 'fmt ');
    view.setUint32(16, 16, true);
    view.setUint16(20, 1, true);
    view.setUint16(22, numChannels, true);
    view.setUint32(24, sampleRate, true);
    view.setUint32(28, sampleRate * numChannels * 2, true);
    view.setUint16(32, numChannels * 2, true);
    view.setUint16(34, 16, true);
    writeStr(36, 'data');
    view.setUint32(40, dataBytes, true);

    const ch0 = buffer.getChannelData(0);
    const ch1 = buffer.numberOfChannels > 1 ? buffer.getChannelData(1) : ch0;
    let offset = 44;
    for (let i = 0; i < length; i++) {
      const s0 = Math.max(-1, Math.min(1, ch0[i]));
      const s1 = Math.max(-1, Math.min(1, ch1[i]));
      view.setInt16(offset, s0 < 0 ? s0 * 0x8000 : s0 * 0x7fff, true);
      view.setInt16(offset + 2, s1 < 0 ? s1 * 0x8000 : s1 * 0x7fff, true);
      offset += 4;
    }
    return arrayBuffer;
  }

  function encodeWavStereo(buffer) {
    const arrayBuffer = encodeWavBuffer(buffer);
    return new Blob([arrayBuffer], { type: 'audio/wav' });
  }

  async function exportScoreToWav(compiledScore, options = {}) {
    const OfflineCtx = options.OfflineAudioContextClass ||
      (typeof window !== 'undefined' && (window.OfflineAudioContext || window.webkitOfflineAudioContext));
    if (!OfflineCtx) throw new Error('当前浏览器不支持离线导出 WAV');

    const sr = options.sampleRate || 44100;
    const timbreMode = options.timbreMode || compiledScore?.meta?.timbre || 'ensemble';
    const totalSamples = Math.max(1, Math.ceil((compiledScore.totalDuration || 1) * sr));
    const offCtx = new OfflineCtx(2, totalSamples, sr);
    const offEngine = createAudioEngine(offCtx, {
      isOffline: true,
      baseBeat: compiledScore?.meta?.baseBeat || 60 / 74,
      volume: 1.0,
    });
    for (const ev of compiledScore.events || []) {
      offEngine.triggerEvent(ev, ev.time, timbreMode);
    }
    const rendered = await offCtx.startRendering();
    return encodeWavStereo(rendered);
  }

  function downloadWavBlob(blob, filename = 'music.wav') {
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 4000);
  }

  function createPianoRollRenderer(canvas) {
    const particles = [];
    let lastParticleEventIdx = 0;
    let lastTime = -1;
    let waveData = null;

    function readColors() {
      if (typeof getComputedStyle !== 'function' || typeof document === 'undefined') {
        return {
          primary: '#e6b87c',
          c1: '#f0c78e',
          c2: '#84c2b8',
          c3: '#d69ef7',
          border: 'rgba(255,255,255,0.12)',
        };
      }
      const cs = getComputedStyle(document.documentElement);
      const accent = cs.getPropertyValue('--accent').trim();
      const accent2 = cs.getPropertyValue('--accent2').trim();
      return {
        primary: accent || '#e6b87c',
        c1: '#f0c78e',
        c2: accent2 || '#84c2b8',
        c3: '#d69ef7',
        border: 'rgba(255,255,255,0.10)',
      };
    }

    function spawnParticles(ev, width, height, colors) {
      const yNorm = 1 - Math.max(0, Math.min(1, (ev.midi - 37) / 50));
      const y = 16 + yNorm * (height - 32);
      const count = ev.inst === 'celesta' ? 3 : 1;
      for (let i = 0; i < count; i++) {
        particles.push({
          x: width * 0.34 + (Math.random() - 0.5) * 14,
          y: y + (Math.random() - 0.5) * 8,
          vx: -0.35 - Math.random() * 0.45,
          vy: (Math.random() - 0.5) * 0.35 - 0.12,
          r: (1.4 + (ev.vel || 0.5) * 2.2) * (ev.inst === 'celesta' ? 1.1 : 0.9),
          life: 1.0,
          decay: 0.014 + Math.random() * 0.01,
          color: ev.inst === 'celesta' ? colors.c3 : (ev.inst === 'pad' || ev.inst === 'bass' ? colors.c2 : colors.c1),
        });
      }
      if (particles.length > 90) particles.splice(0, particles.length - 90);
    }

    function renderFrame({ compiledScore, currentTime = 0, isPlaying = false, timbreMode = 'ensemble', analyser = null, resetParticles = false }) {
      if (!canvas || !canvas.clientWidth) return;
      const dpr = Math.min((typeof window !== 'undefined' && window.devicePixelRatio) || 1, 2);
      const w = Math.max(200, Math.floor(canvas.clientWidth * dpr));
      const h = Math.max(80, Math.floor((canvas.clientHeight || 136) * dpr));
      if (canvas.width !== w || canvas.height !== h) {
        canvas.width = w;
        canvas.height = h;
      }
      const c2d = canvas.getContext('2d');
      if (!c2d) return;

      const colors = readColors();
      const events = compiledScore?.events || [];
      const minMidi = compiledScore?.minMidi ?? 37;
      const maxMidi = compiledScore?.maxMidi ?? 87;

      if (resetParticles || currentTime < lastTime - 0.25) {
        particles.length = 0;
        lastParticleEventIdx = findEventIndexAt(events, currentTime);
      }
      lastTime = currentTime;

      c2d.clearRect(0, 0, w, h);

      // Subtle pitch guide lines
      c2d.save();
      c2d.strokeStyle = colors.border;
      c2d.lineWidth = Math.max(1, dpr * 0.6);
      c2d.globalAlpha = 0.45;
      for (let i = 1; i <= 4; i++) {
        const ly = (h / 5) * i;
        c2d.beginPath();
        c2d.moveTo(0, ly);
        c2d.lineTo(w, ly);
        c2d.stroke();
      }
      c2d.restore();

      // Playhead line at 34% width
      const playX = w * 0.34;
      c2d.save();
      c2d.strokeStyle = colors.primary;
      c2d.globalAlpha = isPlaying ? 0.5 : 0.25;
      c2d.lineWidth = Math.max(1, dpr);
      c2d.beginPath();
      c2d.moveTo(playX, 8 * dpr);
      c2d.lineTo(playX, h - 8 * dpr);
      c2d.stroke();
      c2d.restore();

      // Piano-roll notes [-3.2s .. +5.8s]
      const pxPerSec = (w * 0.66) / 5.8;
      const midiSpan = Math.max(12, maxMidi - minMidi);

      for (let i = 0; i < events.length; i++) {
        const ev = events[i];
        if (timbreMode === 'piano' && ev.inst !== 'piano') continue;
        if (timbreMode === 'musicbox' && ev.inst !== 'piano' && ev.inst !== 'celesta') continue;

        const dt = ev.time - currentTime;
        if (dt > 6.2 || dt + ev.duration < -3.6) continue;

        const x = playX + dt * pxPerSec;
        const noteW = Math.max(6 * dpr, Math.min(ev.duration, 3.8) * pxPerSec);
        const yNorm = 1 - Math.max(0, Math.min(1, (ev.midi - minMidi) / midiSpan));
        const y = 14 * dpr + yNorm * (h - 28 * dpr);
        const barH = (ev.inst === 'pad' ? 4.5 : (ev.inst === 'celesta' ? 3 : 3.8)) * dpr;

        const isActive = isPlaying && currentTime >= ev.time && currentTime <= ev.time + Math.min(ev.duration, 1.8);
        c2d.save();
        c2d.fillStyle = ev.inst === 'celesta' ? colors.c3 : (ev.inst === 'pad' || ev.inst === 'bass' ? colors.c2 : colors.c1);
        c2d.globalAlpha = isActive ? 0.96 : (dt < 0 ? 0.28 : 0.5);
        if (isActive) {
          c2d.shadowColor = c2d.fillStyle;
          c2d.shadowBlur = 10 * dpr;
        }
        c2d.beginPath();
        if (typeof c2d.roundRect === 'function') {
          c2d.roundRect(x, y - barH / 2, noteW, barH, barH / 2);
        } else {
          c2d.rect(x, y - barH / 2, noteW, barH);
        }
        c2d.fill();
        c2d.restore();
      }

      if (isPlaying) {
        while (lastParticleEventIdx < events.length && events[lastParticleEventIdx].time <= currentTime) {
          const ev = events[lastParticleEventIdx];
          if (ev.time >= currentTime - 0.15) {
            spawnParticles(ev, w, h, colors);
          }
          lastParticleEventIdx++;
        }
      }

      for (let i = particles.length - 1; i >= 0; i--) {
        const p = particles[i];
        p.x += p.vx * dpr;
        p.y += p.vy * dpr;
        p.life -= p.decay;
        if (p.life <= 0) {
          particles.splice(i, 1);
          continue;
        }
        c2d.save();
        c2d.fillStyle = p.color;
        c2d.globalAlpha = p.life * 0.72;
        c2d.beginPath();
        c2d.arc(p.x, p.y, p.r * dpr, 0, Math.PI * 2);
        c2d.fill();
        c2d.restore();
      }

      // Real-time audio waveform ribbon
      c2d.save();
      c2d.strokeStyle = colors.primary;
      c2d.lineWidth = 1.5 * dpr;
      c2d.globalAlpha = isPlaying ? 0.65 : 0.32;
      c2d.beginPath();
      if (isPlaying && analyser) {
        const len = analyser.frequencyBinCount;
        if (!waveData || waveData.length !== len) waveData = new Uint8Array(len);
        analyser.getByteTimeDomainData(waveData);
        const slice = w / len;
        for (let i = 0; i < len; i++) {
          const v = (waveData[i] - 128) / 128;
          const py = h * 0.52 + v * (h * 0.34);
          const px = i * slice;
          if (i === 0) c2d.moveTo(px, py);
          else c2d.lineTo(px, py);
        }
      } else {
        const nowSec = (typeof performance !== 'undefined' ? performance.now() : Date.now()) * 0.0012;
        const steps = 64;
        for (let i = 0; i <= steps; i++) {
          const ratio = i / steps;
          const px = ratio * w;
          const env = Math.sin(ratio * Math.PI);
          const py = h * 0.52 + Math.sin(ratio * 7 + nowSec) * Math.cos(ratio * 3 - nowSec * 0.6) * (5.5 * dpr) * env;
          if (i === 0) c2d.moveTo(px, py);
          else c2d.lineTo(px, py);
        }
      }
      c2d.stroke();
      c2d.restore();
    }

    return { renderFrame };
  }

  return {
    midiToFreq,
    buildImpulseResponse,
    createAudioEngine,
    createScorePlayer,
    encodeWavBuffer,
    encodeWavStereo,
    exportScoreToWav,
    downloadWavBlob,
    createPianoRollRenderer,
  };
});

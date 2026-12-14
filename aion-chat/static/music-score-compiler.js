(function (root, factory) {
  const api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.MusicScoreCompiler = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';

  const VALID_METERS = new Set(['4/4', '3/4', '6/8']);
  const VALID_TIMBRES = new Set(['ensemble', 'piano', 'musicbox']);
  const NOTE_BASE = { C: 0, D: 2, E: 4, F: 5, G: 7, A: 9, B: 11 };

  const CHORD_INTERVALS = {
    '': [0, 4, 7],
    maj: [0, 4, 7],
    M: [0, 4, 7],
    m: [0, 3, 7],
    min: [0, 3, 7],
    '-': [0, 3, 7],
    maj7: [0, 4, 7, 11],
    M7: [0, 4, 7, 11],
    maj9: [0, 4, 7, 11, 14],
    M9: [0, 4, 7, 11, 14],
    maj13: [0, 4, 7, 11, 14, 21],
    M13: [0, 4, 7, 11, 14, 21],
    m7: [0, 3, 7, 10],
    min7: [0, 3, 7, 10],
    m9: [0, 3, 7, 10, 14],
    min9: [0, 3, 7, 10, 14],
    m11: [0, 3, 7, 10, 14, 17],
    '7': [0, 4, 7, 10],
    '9': [0, 4, 7, 10, 14],
    '13': [0, 4, 7, 10, 14, 21],
    sus4: [0, 5, 7],
    sus2: [0, 2, 7],
    '7sus4': [0, 5, 7, 10],
    '9sus4': [0, 5, 7, 10, 14],
    '13sus4': [0, 5, 7, 10, 14, 21],
    add9: [0, 4, 7, 14],
    add2: [0, 4, 7, 14],
    madd9: [0, 3, 7, 14],
    '6': [0, 4, 7, 9],
    m6: [0, 3, 7, 9],
    '6/9': [0, 4, 7, 9, 14],
    dim: [0, 3, 6],
    dim7: [0, 3, 6, 9],
    m7b5: [0, 3, 6, 10],
    'ø7': [0, 3, 6, 10],
    'ø': [0, 3, 6, 10],
    aug: [0, 4, 8],
    '+': [0, 4, 8],
    '5': [0, 7],
  };

  function clamp(value, min, max) {
    return Math.max(min, Math.min(max, value));
  }

  function midiToFreq(midi) {
    return 440 * Math.pow(2, (midi - 69) / 12);
  }

  function normalizePitchStr(raw) {
    return String(raw || '')
      .trim()
      .replace(/♭/g, 'b')
      .replace(/♯/g, '#');
  }

  function parsePitchClass(token) {
    const clean = normalizePitchStr(token);
    const match = /^([A-Ga-g])([#b]?)$/.exec(clean);
    if (!match) return null;
    const base = NOTE_BASE[match[1].toUpperCase()];
    const acc = match[2] === '#' ? 1 : match[2] === 'b' ? -1 : 0;
    return ((base + acc) % 12 + 12) % 12;
  }

  function noteNameToMidi(value) {
    if (typeof value === 'number' && Number.isFinite(value)) {
      const n = Math.round(value);
      return n >= 24 && n <= 108 ? n : null;
    }
    if (typeof value !== 'string') return null;
    const trimmed = normalizePitchStr(value);
    if (/^\d+$/.test(trimmed)) {
      const n = Number(trimmed);
      return n >= 24 && n <= 108 ? n : null;
    }
    const match = /^([A-Ga-g])([#b]?)(-?\d)$/.exec(trimmed);
    if (!match) return null;
    const base = NOTE_BASE[match[1].toUpperCase()];
    const acc = match[2] === '#' ? 1 : match[2] === 'b' ? -1 : 0;
    const octave = Number(match[3]);
    const midi = (octave + 1) * 12 + base + acc;
    return midi >= 24 && midi <= 108 ? midi : null;
  }

  function parseChord(symbol) {
    const clean = normalizePitchStr(symbol).replace(/\s+/g, '');
    if (!clean) {
      return { rootPc: 0, bassPc: 0, intervals: [0, 4, 7], symbol: 'C' };
    }
    const match = /^([A-Ga-g][#b]?)(.*?)(?:\/([A-Ga-g][#b]?))?$/.exec(clean);
    if (!match) {
      return { rootPc: 0, bassPc: 0, intervals: [0, 4, 7], symbol: clean };
    }
    const rootPc = parsePitchClass(match[1]);
    if (rootPc === null) {
      return { rootPc: 0, bassPc: 0, intervals: [0, 4, 7], symbol: clean };
    }
    const qualityRaw = match[2] || '';
    let bassPc = rootPc;
    let effectiveQuality = qualityRaw;
    // Handle '6/9' specially when regex split '/9' wouldn't match bass (since bass must be A-G)
    const slashBass = match[3] ? parsePitchClass(match[3]) : null;
    if (slashBass !== null) {
      bassPc = slashBass;
    }
    let intervals = CHORD_INTERVALS[effectiveQuality];
    if (!intervals) {
      const lower = effectiveQuality.toLowerCase();
      if (CHORD_INTERVALS[lower]) {
        intervals = CHORD_INTERVALS[lower];
      } else if (lower.startsWith('min') || (lower.startsWith('m') && !lower.startsWith('maj'))) {
        intervals = CHORD_INTERVALS.m;
      } else {
        intervals = CHORD_INTERVALS[''];
      }
    }
    return {
      rootPc,
      bassPc,
      intervals: intervals.slice(),
      symbol: clean,
    };
  }

  function parseScore(input) {
    let obj = input;
    if (typeof input === 'string') {
      const trimmed = input.trim();
      if (!trimmed.startsWith('{')) return null;
      try {
        obj = JSON.parse(trimmed);
      } catch (_) {
        return null;
      }
    }
    if (!obj || typeof obj !== 'object' || Array.isArray(obj)) return null;
    return JSON.parse(JSON.stringify(obj));
  }

  function isNocturneScore(input) {
    const obj = parseScore(input);
    if (!obj) return false;
    if (obj.format === 'nocturne-v1' || obj.format === 'score-v1') return true;
    if (Array.isArray(obj.sections) && obj.sections.length > 0) return true;
    if (Array.isArray(obj.bars) && obj.bars.length > 0) return true;
    return false;
  }

  function normalizeSections(obj) {
    if (Array.isArray(obj.sections) && obj.sections.length > 0) {
      return obj.sections;
    }
    if (Array.isArray(obj.bars) && obj.bars.length > 0) {
      return [{ name: '主题', bars: obj.bars }];
    }
    return null;
  }

  function normalizeBar(rawBar) {
    if (typeof rawBar === 'string') {
      return { c: rawBar };
    }
    if (!rawBar || typeof rawBar !== 'object' || Array.isArray(rawBar)) return null;
    return rawBar;
  }

  function validateScore(input) {
    const obj = parseScore(input);
    if (!obj) {
      return { ok: false, error: '乐谱需要是有效的 JSON 对象。' };
    }
    const rawSections = normalizeSections(obj);
    if (!rawSections) {
      return { ok: false, error: '乐谱缺少有效的 sections 或 bars。' };
    }
    if (rawSections.length < 1 || rawSections.length > 16) {
      return { ok: false, error: '段落数量需在 1 到 16 之间。' };
    }

    const bpm = obj.bpm === undefined ? 76 : Number(obj.bpm);
    if (!Number.isFinite(bpm) || bpm < 30 || bpm > 240) {
      return { ok: false, error: '速度 bpm 需在 30 到 240 之间。' };
    }
    const meter = obj.meter === undefined ? '4/4' : String(obj.meter).trim();
    if (!VALID_METERS.has(meter)) {
      return { ok: false, error: '拍号 meter 仅支持 4/4、3/4 或 6/8。' };
    }
    const timbre = obj.timbre === undefined ? 'ensemble' : String(obj.timbre).trim();
    if (!VALID_TIMBRES.has(timbre)) {
      return { ok: false, error: '音色 timbre 仅支持 ensemble、piano 或 musicbox。' };
    }
    const tail = clamp(obj.tail === undefined ? 3.2 : Number(obj.tail) || 3.2, 1.0, 6.0);
    const title = String(obj.title || '写给你的小曲').trim().slice(0, 100) || '写给你的小曲';
    const subtitle = String(obj.subtitle || '').trim().slice(0, 80);
    const key = String(obj.key || '').trim().slice(0, 16);
    const style = String(obj.style || 'nocturne').trim().slice(0, 24) || 'nocturne';

    let totalBars = 0;
    const sections = [];
    for (let sIdx = 0; sIdx < rawSections.length; sIdx++) {
      const sec = rawSections[sIdx];
      if (!sec || typeof sec !== 'object' || !Array.isArray(sec.bars) || sec.bars.length === 0) {
        return { ok: false, error: `第 ${sIdx + 1} 段缺少 bars 小节列表。` };
      }
      const bars = [];
      for (let bIdx = 0; bIdx < sec.bars.length; bIdx++) {
        const bar = normalizeBar(sec.bars[bIdx]);
        if (!bar) {
          return { ok: false, error: `第 ${sIdx + 1} 段第 ${bIdx + 1} 小节格式无效。` };
        }
        const chordVal = bar.c !== undefined ? bar.c : bar.chord;
        const melodyVal = bar.m !== undefined ? bar.m : bar.melody;
        const sparkVal = bar.spark !== undefined ? bar.spark : bar.celesta;
        const hasChord = typeof chordVal === 'string'
          ? chordVal.trim().length > 0
          : Array.isArray(chordVal) && chordVal.length > 0;
        const hasMelody = Array.isArray(melodyVal) && melodyVal.length > 0;
        const hasSpark = Array.isArray(sparkVal) && sparkVal.length > 0;
        if (!hasChord && !hasMelody && !hasSpark) {
          return { ok: false, error: `第 ${sIdx + 1} 段第 ${bIdx + 1} 小节至少需要和弦或旋律。` };
        }
        bars.push(bar);
        totalBars++;
        if (totalBars > 128) {
          return { ok: false, error: '总小节数不能超过 128 小节。' };
        }
      }
      sections.push({
        ...sec,
        name: String(sec.name || `段落 ${sIdx + 1}`).trim().slice(0, 40) || `段落 ${sIdx + 1}`,
        bars,
      });
    }

    const normalized = {
      format: 'nocturne-v1',
      title,
      ...(subtitle ? { subtitle } : {}),
      ...(key ? { key } : {}),
      bpm: Math.round(bpm * 10) / 10,
      meter,
      timbre,
      style,
      tail,
      sections,
    };

    const compiled = compileScore(normalized);
    return {
      ok: true,
      score: normalized,
      summary: {
        title,
        subtitle,
        key,
        bpm: normalized.bpm,
        meter,
        sectionCount: sections.length,
        barCount: totalBars,
        durationSec: Math.round(compiled.totalDuration),
      },
    };
  }

  function nearestMidiInRange(pc, low, high, target = null) {
    let best = null;
    let bestDist = Infinity;
    for (let m = low; m <= high; m++) {
      if (((m % 12) + 12) % 12 !== pc) continue;
      if (target === null) return m;
      const dist = Math.abs(m - target);
      if (dist < bestDist) {
        bestDist = dist;
        best = m;
      }
    }
    if (best !== null) return best;
    const base = Math.floor(low / 12) * 12 + pc;
    return base < low ? base + 12 : base;
  }

  function buildChordVoicing(chordInput, pedalMidi, prevPadCenter) {
    const parsed = typeof chordInput === 'string' ? parseChord(chordInput) : chordInput;
    const { rootPc, bassPc, intervals } = parsed;

    let bassMidi;
    let secondMidi;
    if (pedalMidi !== null) {
      bassMidi = clamp(pedalMidi, 36, 48);
      secondMidi = nearestMidiInRange(rootPc, Math.max(46, bassMidi + 7), 57, bassMidi + 12);
      if (secondMidi - bassMidi < 5) secondMidi += 12;
    } else {
      bassMidi = nearestMidiInRange(bassPc, 38, 49, 44);
      const fifthPc = (rootPc + (intervals.includes(6) ? 6 : 7)) % 12;
      const anchorPc = bassPc === rootPc ? fifthPc : rootPc;
      secondMidi = nearestMidiInRange(anchorPc, bassMidi + 5, bassMidi + 14, bassMidi + 7);
    }

    // Build 4 ascending warm middle-register chord tones (MIDI 53..69)
    // Prioritize color tones (3rd, 7th, 9th, 6th/13th) alongside 5th & root
    const sortedColorPcs = [];
    const priorityOrder = [14, 11, 10, 9, 21, 17, 4, 3, 5, 2, 7, 6, 8, 0];
    for (const iv of priorityOrder) {
      if (intervals.includes(iv)) {
        const pc = (rootPc + iv) % 12;
        if (!sortedColorPcs.includes(pc)) sortedColorPcs.push(pc);
      }
    }
    for (const iv of intervals) {
      const pc = (rootPc + iv) % 12;
      if (!sortedColorPcs.includes(pc)) sortedColorPcs.push(pc);
    }

    const upperPool = [];
    for (let m = 53; m <= 69; m++) {
      const pc = ((m % 12) + 12) % 12;
      if (sortedColorPcs.includes(pc)) upperPool.push(m);
    }

    // Pick 4 well-spaced ascending notes in 53..69
    const upperTones = [];
    const targetSlots = [55, 59, 63, 66];
    for (const slot of targetSlots) {
      let pick = null;
      let bestScore = Infinity;
      for (const cand of upperPool) {
        if (upperTones.includes(cand)) continue;
        if (upperTones.length && cand <= upperTones[upperTones.length - 1]) continue;
        const pc = ((cand % 12) + 12) % 12;
        const prio = sortedColorPcs.indexOf(pc);
        const score = Math.abs(cand - slot) + prio * 0.45;
        if (score < bestScore) {
          bestScore = score;
          pick = cand;
        }
      }
      if (pick !== null) upperTones.push(pick);
    }
    while (upperTones.length < 4) {
      const base = upperTones.length ? upperTones[upperTones.length - 1] + 3 : 56;
      upperTones.push(clamp(base, 53, 69));
    }

    // Voice-led pad notes in 51..70 around prevPadCenter (~60)
    const padCenter = prevPadCenter || 60;
    const padNotes = [];
    const padPcs = sortedColorPcs.slice(0, 4);
    while (padPcs.length < 4) padPcs.push((rootPc + (padPcs.length === 1 ? 7 : 0)) % 12);
    for (let i = 0; i < 4; i++) {
      const target = padCenter - 5 + i * 3.5;
      let cand = nearestMidiInRange(padPcs[i], 51, 70, target);
      while (padNotes.includes(cand) && cand + 12 <= 72) cand += 12;
      if (!padNotes.includes(cand)) padNotes.push(cand);
    }
    padNotes.sort((a, b) => a - b);

    return { bassMidi, secondMidi, upperTones, padNotes };
  }

  function parseNoteTuple(item, defaultVel = 0.6) {
    if (Array.isArray(item)) {
      const beat = Number(item[0]);
      const midi = noteNameToMidi(item[1]);
      const dur = Number(item[2]);
      const vel = item[3] !== undefined ? Number(item[3]) : defaultVel;
      const rub = item[4] !== undefined ? Number(item[4]) : 0.012;
      if (!Number.isFinite(beat) || midi === null || !Number.isFinite(dur)) return null;
      return { beat, midi, dur, vel: clamp(vel, 0.1, 0.95), rub };
    }
    if (item && typeof item === 'object') {
      const beat = Number(item.b !== undefined ? item.b : item.beat);
      const pitchVal = item.n !== undefined ? item.n : (item.note !== undefined ? item.note : item.pitch);
      const midi = noteNameToMidi(pitchVal);
      const dur = Number(item.d !== undefined ? item.d : (item.dur !== undefined ? item.dur : 1));
      const vel = item.v !== undefined ? Number(item.v) : (item.vel !== undefined ? Number(item.vel) : defaultVel);
      const rub = item.rub !== undefined ? Number(item.rub) : 0.012;
      if (!Number.isFinite(beat) || midi === null || !Number.isFinite(dur)) return null;
      return { beat, midi, dur, vel: clamp(vel, 0.1, 0.95), rub };
    }
    return null;
  }

  function defaultTextureForStyle(style) {
    if (style === 'waltz') return 'waltz';
    if (style === 'lullaby') return 'alberti';
    if (style === 'cinematic') return 'chords';
    return 'arpeggio';
  }

  function defaultLayersForDynamics(dynamics) {
    if (dynamics < 0.72) return ['piano'];
    if (dynamics < 0.95) return ['piano', 'pad'];
    return ['piano', 'pad', 'bass'];
  }

  function compileScore(input) {
    const raw = parseScore(input);
    if (!raw) throw new Error('Invalid score JSON');
    const rawSections = normalizeSections(raw);
    if (!rawSections || !rawSections.length) throw new Error('Score has no sections');

    const bpm = clamp(Number(raw.bpm || 76), 30, 240);
    const meter = VALID_METERS.has(raw.meter) ? raw.meter : '4/4';
    const timbre = VALID_TIMBRES.has(raw.timbre) ? raw.timbre : 'ensemble';
    const style = String(raw.style || 'nocturne');
    const tail = clamp(Number(raw.tail === undefined ? 3.2 : raw.tail), 1.0, 6.0);
    const beatsPerBar = meter === '4/4' ? 4 : 3;
    const baseBeat = 60 / bpm;

    // Flatten bars with section context
    const flatBars = [];
    const sectionMeta = [];
    let barCounter = 0;

    for (let sIdx = 0; sIdx < rawSections.length; sIdx++) {
      const sec = rawSections[sIdx];
      const startBar = barCounter + 1;
      const secBars = sec.bars || [];
      const secTexture = sec.texture || defaultTextureForStyle(style);
      const secDynamics = clamp(Number(sec.dynamics === undefined ? 0.85 : sec.dynamics), 0.35, 1.35);
      const secLayers = Array.isArray(sec.layers) ? sec.layers : defaultLayersForDynamics(secDynamics);
      const secPedal = sec.pedal !== undefined ? noteNameToMidi(sec.pedal) : null;
      const hasExplicitSpark = secBars.some(b => {
        const nb = normalizeBar(b);
        const sp = nb && (nb.spark !== undefined ? nb.spark : nb.celesta);
        return Array.isArray(sp) && sp.length > 0;
      });

      for (let i = 0; i < secBars.length; i++) {
        barCounter++;
        const barObj = normalizeBar(secBars[i]) || {};
        const isLastInSection = i === secBars.length - 1;
        flatBars.push({
          bar: barCounter,
          sectionIndex: sIdx,
          barInSection: i,
          isLastInSection,
          raw: barObj,
          texture: barObj.texture || secTexture,
          dynamics: clamp(Number(barObj.dynamics === undefined ? secDynamics : barObj.dynamics), 0.35, 1.35),
          layers: Array.isArray(barObj.layers) ? barObj.layers : secLayers,
          pedalMidi: barObj.pedal !== undefined ? noteNameToMidi(barObj.pedal) : secPedal,
          autoCelesta: !hasExplicitSpark && (Array.isArray(barObj.layers) ? barObj.layers : secLayers).includes('celesta'),
        });
      }
      sectionMeta.push({
        name: String(sec.name || `段落 ${sIdx + 1}`),
        startBar,
        endBar: barCounter,
      });
    }

    const totalBars = flatBars.length;
    const barFactors = new Array(totalBars + 1).fill(1.0);
    for (let idx = 0; idx < totalBars; idx++) {
      const info = flatBars[idx];
      const explicitRit = info.raw.rit;
      if (typeof explicitRit === 'number' && Number.isFinite(explicitRit)) {
        barFactors[info.bar] = clamp(explicitRit, 0.7, 1.8);
      } else if (info.bar === totalBars) {
        barFactors[info.bar] = 1.14;
      } else if (info.isLastInSection) {
        barFactors[info.bar] = 1.03;
      }
    }

    const barTimes = [0]; // index 1 = bar 1 startTime, index totalBars+1 = musicEnd
    let accTime = 0;
    for (let b = 1; b <= totalBars; b++) {
      barTimes[b] = accTime;
      accTime += beatsPerBar * baseBeat * barFactors[b];
    }
    barTimes[totalBars + 1] = accTime;

    const sections = sectionMeta.map(sec => ({
      name: sec.name,
      startBar: sec.startBar,
      endBar: sec.endBar,
      startTime: barTimes[sec.startBar],
      endTime: barTimes[sec.endBar + 1],
    }));

    const events = [];
    let prevPadCenter = 60;

    function pushNote(inst, bar, beat, durBeats, midi, vel, rubatoSec = 0) {
      if (!Number.isFinite(midi)) return;
      const clampedMidi = clamp(Math.round(midi), 36, 96);
      const factor = barFactors[bar] || 1.0;
      const time = Math.max(0, barTimes[bar] + beat * baseBeat * factor + rubatoSec);
      const duration = Math.max(0.12, durBeats * baseBeat * factor);
      events.push({
        inst,
        time,
        duration,
        midi: clampedMidi,
        vel: clamp(vel, 0.1, 0.95),
        bar,
      });
    }

    function emitAccompaniment(barInfo, chordSegments) {
      const { bar, texture, dynamics, pedalMidi } = barInfo;
      if (texture === 'none') return;
      const velBase = clamp(0.43 * dynamics, 0.22, 0.62);

      if (texture === 'coda-roll') {
        const seg = chordSegments[0];
        const v = seg.voicing;
        const roll = [v.bassMidi, v.secondMidi, ...v.upperTones];
        const topRoot = nearestMidiInRange(seg.chord.rootPc, 70, 82, 74);
        if (topRoot > roll[roll.length - 1]) roll.push(topRoot);
        roll.forEach((m, idx) => {
          pushNote('piano', bar, idx * 0.14, 4.2, m, 0.32 + idx * 0.02, idx * 0.01);
        });
        return;
      }

      if (texture === 'chords' || texture === 'block') {
        for (const seg of chordSegments) {
          const v = seg.voicing;
          const stack = [v.bassMidi, v.secondMidi, ...v.upperTones];
          stack.forEach((m, idx) => {
            pushNote('piano', bar, seg.startBeat, seg.durBeats * 0.92, m, velBase * (idx === 0 ? 1.05 : 0.9), idx * 0.018);
          });
        }
        return;
      }

      if (texture === 'minimal' || texture === 'sparse') {
        for (const seg of chordSegments) {
          const v = seg.voicing;
          pushNote('piano', bar, seg.startBeat, seg.durBeats * 0.9, v.bassMidi, velBase * 1.02, 0);
          pushNote('piano', bar, seg.startBeat + 0.02, seg.durBeats * 0.85, v.secondMidi, velBase * 0.85, 0.012);
          if (seg.durBeats >= 2.5) {
            pushNote('piano', bar, seg.startBeat + 2.0, seg.durBeats - 1.8, v.upperTones[1], velBase * 0.78, 0.008);
          }
        }
        return;
      }

      if (texture === 'waltz') {
        const v = chordSegments[0].voicing;
        pushNote('piano', bar, 0, Math.min(beatsPerBar - 0.2, 2.8), v.bassMidi, velBase * 1.05, 0);
        const triad = v.upperTones.slice(0, 3);
        const beatSlots = beatsPerBar === 4 ? [1, 2, 3] : [1, 2];
        beatSlots.forEach((bSlot, sIdx) => {
          if (sIdx === 1 && beatsPerBar === 4) {
            pushNote('piano', bar, bSlot, 1.4, v.secondMidi, velBase * 0.82, 0.004);
            return;
          }
          const scale = sIdx === 0 ? 0.88 : 0.72;
          triad.forEach((m, nIdx) => {
            pushNote('piano', bar, bSlot, 1.2, m, velBase * scale, nIdx * 0.015);
          });
        });
        return;
      }

      if (texture === 'alberti') {
        for (const seg of chordSegments) {
          const v = seg.voicing;
          const pat = [v.bassMidi, v.upperTones[2], v.upperTones[0], v.upperTones[2]];
          const steps = Math.max(2, Math.round(seg.durBeats * 2));
          for (let i = 0; i < steps; i++) {
            const m = pat[i % pat.length];
            const accent = i % 4 === 0 ? 0.06 : (i % 2 === 1 ? -0.05 : 0);
            pushNote('piano', bar, seg.startBeat + i * 0.5, i % 4 === 0 ? 1.8 : 0.9, m, velBase + accent, i * 0.003 - 0.004);
          }
        }
        return;
      }

      // Default: lush 'arpeggio'
      if (chordSegments.length === 1) {
        const v = chordSegments[0].voicing;
        const pattern = beatsPerBar === 4
          ? [v.bassMidi, v.secondMidi, v.upperTones[0], v.upperTones[1], v.upperTones[2], v.upperTones[3], v.upperTones[2], v.upperTones[1]]
          : [v.bassMidi, v.secondMidi, v.upperTones[0], v.upperTones[1], v.upperTones[2], v.upperTones[1]];
        const pedalDur = pedalMidi !== null ? 3.2 : 2.6;
        for (let i = 0; i < pattern.length; i++) {
          const beat = i * 0.5;
          const accent = i === 0 ? 0.08 : (i === 4 ? 0.04 : (i % 2 === 1 ? -0.05 : 0));
          const rubato = i * 0.004 - 0.006;
          const dur = i === 0 ? Math.max(2.8, beatsPerBar - 0.2) : pedalDur;
          pushNote('piano', bar, beat, dur, pattern[i], velBase + accent, rubato);
        }
      } else {
        for (const seg of chordSegments) {
          const v = seg.voicing;
          const segNotes = [v.bassMidi, v.secondMidi, v.upperTones[0], v.upperTones[1], v.upperTones[2], v.upperTones[1]];
          const steps = Math.max(2, Math.round(seg.durBeats * 2));
          for (let i = 0; i < steps; i++) {
            const m = segNotes[i % segNotes.length];
            const accent = i === 0 ? 0.07 : (i % 2 === 1 ? -0.04 : 0);
            pushNote('piano', bar, seg.startBeat + i * 0.5, i === 0 ? seg.durBeats : 1.8, m, velBase + accent, i * 0.004 - 0.005);
          }
        }
      }
    }

    for (const barInfo of flatBars) {
      const { bar, raw: bRaw, layers, dynamics, pedalMidi, autoCelesta, barInSection } = barInfo;
      const chordRaw = bRaw.c !== undefined ? bRaw.c : bRaw.chord;
      let chordList = [];
      if (typeof chordRaw === 'string' && chordRaw.trim()) {
        chordList = [chordRaw.trim()];
      } else if (Array.isArray(chordRaw)) {
        chordList = chordRaw.filter(x => typeof x === 'string' && x.trim()).map(x => x.trim());
      }

      const chordSegments = chordList.map((sym, idx) => {
        const parsed = parseChord(sym);
        const voicing = buildChordVoicing(parsed, pedalMidi, prevPadCenter);
        prevPadCenter = voicing.padNotes.reduce((a, b) => a + b, 0) / voicing.padNotes.length;
        const segDur = beatsPerBar / chordList.length;
        return {
          chord: parsed,
          voicing,
          startBeat: idx * segDur,
          durBeats: segDur,
        };
      });

      if (layers.includes('piano')) {
        if (chordSegments.length > 0) {
          emitAccompaniment(barInfo, chordSegments);
        }
        const melRaw = bRaw.m !== undefined ? bRaw.m : bRaw.melody;
        if (Array.isArray(melRaw)) {
          const defaultMelVel = clamp(0.62 * dynamics, 0.38, 0.84);
          for (const item of melRaw) {
            const note = parseNoteTuple(item, defaultMelVel);
            if (!note) continue;
            pushNote('piano', bar, note.beat, note.dur, note.midi, note.vel, note.rub);
          }
        }
      }

      if (layers.includes('pad') && chordSegments.length > 0) {
        const padVel = clamp(0.34 * dynamics, 0.2, 0.45);
        for (const seg of chordSegments) {
          for (const m of seg.voicing.padNotes) {
            pushNote('pad', bar, seg.startBeat, seg.durBeats, m, padVel, 0.01);
          }
        }
      }

      if (layers.includes('bass') && chordSegments.length > 0) {
        const bassVel = clamp(0.50 * dynamics, 0.34, 0.62);
        for (const seg of chordSegments) {
          pushNote('bass', bar, seg.startBeat, Math.max(0.8, seg.durBeats - 0.15), seg.voicing.bassMidi, bassVel, 0);
        }
      }

      const sparkRaw = bRaw.spark !== undefined ? bRaw.spark : bRaw.celesta;
      if (Array.isArray(sparkRaw) && sparkRaw.length > 0) {
        const defaultSparkVel = clamp(0.28 * dynamics, 0.16, 0.42);
        for (const item of sparkRaw) {
          const note = parseNoteTuple(item, defaultSparkVel);
          if (!note) continue;
          pushNote('celesta', bar, note.beat, Math.max(1.8, note.dur), note.midi, note.vel, note.rub);
        }
      } else if (autoCelesta && chordSegments.length > 0 && barInSection % 2 === 1) {
        const seg = chordSegments[0];
        const colorTone = seg.voicing.upperTones[2] + 12;
        const celMidi = clamp(colorTone, 72, 86);
        pushNote('celesta', bar, 2.0, 2.2, celMidi, clamp(0.24 * dynamics, 0.16, 0.36), 0.012);
      }
    }

    events.sort((a, b) => a.time - b.time);

    let minMidi = 84;
    let maxMidi = 48;
    for (const ev of events) {
      if (ev.midi < minMidi) minMidi = ev.midi;
      if (ev.midi > maxMidi) maxMidi = ev.midi;
    }
    if (minMidi > maxMidi) {
      minMidi = 37;
      maxMidi = 87;
    } else {
      minMidi = Math.max(28, minMidi - 2);
      maxMidi = Math.min(98, maxMidi + 2);
    }

    const totalDuration = barTimes[totalBars + 1] + tail;
    return {
      meta: {
        title: String(raw.title || '写给你的小曲'),
        subtitle: String(raw.subtitle || ''),
        key: String(raw.key || ''),
        bpm,
        meter,
        timbre,
        style,
        tail,
        totalBars,
        baseBeat,
      },
      sections,
      barTimes,
      events,
      totalDuration,
      minMidi,
      maxMidi,
    };
  }

  return {
    isNocturneScore,
    parseScore,
    validateScore,
    compileScore,
    parseChord,
    noteNameToMidi,
    midiToFreq,
  };
});

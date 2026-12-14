'use strict';

const assert = require('node:assert/strict');
const test = require('node:test');

const compiler = require('./static/music-score-compiler.js');
const presets = require('./static/music-score-presets.js');
const synth = require('./static/music-synth-engine.js');

test('parseChord handles extended, slash, diminished, and fallback chords', () => {
  const dbmaj9 = compiler.parseChord('Dbmaj9');
  assert.equal(dbmaj9.rootPc, 1);
  assert.equal(dbmaj9.bassPc, 1);
  assert.deepEqual(dbmaj9.intervals, [0, 4, 7, 11, 14]);

  const fm7c = compiler.parseChord('Fm7/C');
  assert.equal(fm7c.rootPc, 5);
  assert.equal(fm7c.bassPc, 0);
  assert.deepEqual(fm7c.intervals, [0, 3, 7, 10]);

  const gbm6 = compiler.parseChord('Gbm6');
  assert.equal(gbm6.rootPc, 6);
  assert.deepEqual(gbm6.intervals, [0, 3, 7, 9]);

  const sus = compiler.parseChord('A♭13sus4');
  assert.equal(sus.rootPc, 8);
  assert.deepEqual(sus.intervals, [0, 5, 7, 10, 14, 21]);

  const halfDim = compiler.parseChord('Em7b5');
  assert.equal(halfDim.rootPc, 4);
  assert.deepEqual(halfDim.intervals, [0, 3, 6, 10]);

  const dim7 = compiler.parseChord('Cdim7');
  assert.deepEqual(dim7.intervals, [0, 3, 6, 9]);

  const unknownMin = compiler.parseChord('GmWeird99');
  assert.equal(unknownMin.rootPc, 7);
  assert.deepEqual(unknownMin.intervals, [0, 3, 7]);
});

test('compileScore expands textures, split bars, pedal bass, 3/4 waltz, and auto-celesta', () => {
  const score = {
    format: 'nocturne-v1',
    title: '微光测试',
    bpm: 80,
    meter: '3/4',
    timbre: 'ensemble',
    sections: [
      {
        name: '圆舞',
        texture: 'waltz',
        layers: ['piano', 'pad', 'bass', 'celesta'],
        dynamics: 0.9,
        bars: [
          { c: 'Cmaj7', m: [[0, 'E5', 2]] },
          { c: 'Am9', m: [[0, 'C5', 2]] },
        ],
      },
      {
        name: '流动',
        texture: 'alberti',
        layers: ['piano'],
        pedal: 'C2',
        bars: [
          { c: ['Fmaj7', 'G7'], m: [[0, 'A4', 1.5], [1.5, 'B4', 1.5]] },
          { c: 'Cmaj9', texture: 'coda-roll' },
        ],
      },
    ],
  };

  const valid = compiler.validateScore(score);
  assert.equal(valid.ok, true);
  assert.equal(valid.summary.barCount, 4);

  const compiled = compiler.compileScore(score);
  const insts = new Set(compiled.events.map(e => e.inst));
  assert.ok(insts.has('piano'));
  assert.ok(insts.has('pad'));
  assert.ok(insts.has('bass'));
  assert.ok(insts.has('celesta'));

  for (let i = 1; i < compiled.events.length; i++) {
    assert.ok(compiled.events[i].time >= compiled.events[i - 1].time);
  }
  const bar3Bass = compiled.events.filter(e => e.bar === 3 && e.inst === 'piano').map(e => e.midi);
  assert.ok(bar3Bass.includes(36)); // pedal C2 = 36
});

test('NOCTURNE_PRESET compiles into a full 28-bar 5-section arrangement', () => {
  const check = compiler.validateScore(presets.NOCTURNE_PRESET);
  assert.equal(check.ok, true);
  assert.equal(check.summary.title, '月色私藏');
  assert.equal(check.summary.sectionCount, 5);
  assert.equal(check.summary.barCount, 28);

  const compiled = compiler.compileScore(presets.NOCTURNE_PRESET);
  assert.equal(compiled.sections.length, 5);
  assert.ok(compiled.totalDuration > 90 && compiled.totalDuration < 100);
  assert.ok(compiled.events.length > 250);
  for (const ev of compiled.events) {
    assert.ok(ev.midi >= 36 && ev.midi <= 96);
    assert.ok(ev.duration >= 0.12);
  }
  // Bar 22 Gbm6 retains natural A5 (MIDI 81) melody peak
  const bar22Melodies = compiled.events.filter(e => e.bar === 22 && e.inst === 'piano').map(e => e.midi);
  assert.ok(bar22Melodies.includes(81));
});

test('encodeWavBuffer writes valid 16-bit stereo RIFF/WAVE PCM with clamping', () => {
  const ch0 = new Float32Array([0, 0.5, 2.0, -2.0]);
  const ch1 = new Float32Array([0, -0.5, -1.0, 1.0]);
  const fakeBuffer = {
    sampleRate: 44100,
    length: 4,
    numberOfChannels: 2,
    getChannelData: ch => (ch === 0 ? ch0 : ch1),
  };

  const ab = synth.encodeWavBuffer(fakeBuffer);
  assert.equal(ab.byteLength, 44 + 4 * 2 * 2);
  const view = new DataView(ab);
  const header = String.fromCharCode(
    view.getUint8(0), view.getUint8(1), view.getUint8(2), view.getUint8(3),
    view.getUint8(8), view.getUint8(9), view.getUint8(10), view.getUint8(11)
  );
  assert.equal(header, 'RIFFWAVE');
  assert.equal(view.getUint16(22, true), 2);
  assert.equal(view.getUint32(24, true), 44100);
  assert.equal(view.getUint16(34, true), 16);
  // Clamped +2.0 -> 32767, -2.0 -> -32768
  assert.equal(view.getInt16(44 + 2 * 4, true), 32767);
  assert.equal(view.getInt16(44 + 3 * 4, true), -32768);
});

test('createScorePlayer schedules lookahead notes, seeks, switches timbre, and fires onEnded', () => {
  const compiled = compiler.compileScore({
    format: 'nocturne-v1',
    title: '短曲',
    bpm: 120,
    tail: 1.0,
    sections: [{ name: 'A', bars: [{ c: 'C', m: [[0, 'C5', 1]] }] }],
  });

  let fakeNow = 10;
  let stoppedCount = 0;
  const triggered = [];
  let ended = 0;

  class FakeAudioCtx {
    constructor() { this.state = 'running'; }
    get currentTime() { return fakeNow; }
    resume() { this.state = 'running'; }
    close() {}
  }

  const player = synth.createScorePlayer(compiled, {
    AudioContextClass: FakeAudioCtx,
    createEngine: () => ({
      analyser: null,
      triggerEvent: (ev, when, mode) => triggered.push({ ev, when, mode }),
      stopAllVoices: () => { stoppedCount++; },
      setVolume: () => {},
    }),
    onEnded: () => { ended++; },
  });

  player.play();
  assert.ok(triggered.length > 0);
  assert.equal(triggered[0].mode, 'ensemble');

  player.setTimbre('musicbox');
  assert.ok(stoppedCount >= 1);

  player.seekTo(1.0);
  assert.equal(player.getCurrentTime(), 1.0);

  // Advance clock past totalDuration -> triggers onEnded
  fakeNow = 20;
  player.schedulerTick();
  assert.equal(ended, 1);
  assert.equal(player.getState().playing, false);
  player.destroy();
});

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

test('remote TTS off stops queued speech and updates playback presence', () => {
  const source = fs.readFileSync(path.join(__dirname, 'static/chatroom.js'), 'utf8');
  const start = source.indexOf('function crApplySettingsSync(');
  const calls = [];
  const context = vm.createContext({
    crTtsEnabled: true, crTtsAionVoice: 'a', crTtsConnorVoice: 'c',
    crTtsAcceptAfter: 0, crTtsPlaybackActiveAt: 0,
    chatroomModel: 'a', chatroomConnorModel: 'c', chatroomReplyOrder: 'random', currentRoom: null,
    applyChatroomNames() {}, crApplyRandomModelConfig() {}, crApplyAmbientVoiceConfig() {}, updateHeaderActions() {}, renderRoomList() {},
    document: {getElementById: () => ({classList: {contains: () => false}})},
    crStopTTS: () => calls.push('stop'), crSendTTSState: () => calls.push('sync'),
  });
  vm.runInContext(source.slice(start, source.indexOf('\n}', start) + 2), context);
  context.crApplySettingsSync({config: {tts_enabled: false}});
  assert.equal(context.crTtsEnabled, false);
  assert.deepEqual(calls, ['stop', 'sync']);
  assert.ok(context.crTtsAcceptAfter > 0, 'old buffered chunks must be rejected');
});

test('background Android pages yield new speech to the native service', () => {
  for (const [file, name] of [['chat.js', 'isTTSPlaybackAllowed'], ['chatroom.js', 'crTtsPlaybackAllowed']]) {
    const source = fs.readFileSync(path.join(__dirname, 'static', file), 'utf8');
    const start = source.indexOf(`function ${name}(`);
    const context = vm.createContext({window: {AionTtsAudio: {isForeground: () => false}}});
    vm.runInContext(source.slice(start, source.indexOf('\n}', start) + 2), context);
    assert.equal(context[name](), false, file);
    context.window.AionTtsAudio.isForeground = () => true;
    assert.equal(context[name](), true);
    context.window = {};
    assert.equal(context[name](), true, 'browser playback stays available');
  }
});

test('private and room messages retain speech ownership across synthesis gaps', async () => {
  for (const room of [false, true]) {
    const events = [];
    const audio = {
      beginSpeech() { if (!this.held) { this.held = true; events.push('begin'); } },
      endSpeech() { if (this.held) { this.held = false; events.push('end'); } },
      play() { events.push(this.src); return Promise.resolve(); },
      pause() {},
    };
    const context = vm.createContext({
      ttsEnabled: true, ttsPlaying: false, ttsChunkQueues: {}, ttsPlayOrder: [],
      ttsAudio: audio, ttsManualStop: false, ttsSuppressedMsgIds: new Set(),
      ttsAcceptAfter: 0, _clientId: 'phone', voiceInCall: false, window: {},
      shouldAcceptTTSMsg: () => true, clearTTSResumeTimer() {},
      _notifyVoiceCallPrivateTTSStart() {}, _notifyVoiceCallPrivateTTSEnd() {},
      crCreateHiddenAudio: () => audio, crGetParentAudio: () => null,
      crAmbientPauseForTts() {}, crAmbientResumeAfterTts() {},
      crNotifyVoiceCallTTSStart() {}, crNotifyVoiceCallTTSChunkEnd() {}, crNotifyVoiceCallTTSEnd() {},
    });
    const source = fs.readFileSync(path.join(__dirname, 'static', room ? 'chatroom.js' : 'chat.js'), 'utf8');
    const start = source.indexOf(room ? 'const _ttsEngine = (function()' : 'function enqueueTTSChunk(');
    const end = source.indexOf(room ? 'let crTtsAudio' : '// 重听 TTS 音频', start);
    vm.runInContext(source.slice(start, end), context);
    const enqueue = room
      ? (...args) => vm.runInContext('_ttsEngine', context).enqueue(...args)
      : (...args) => context.enqueueTTSChunk(...args);
    const finish = room
      ? id => vm.runInContext('_ttsEngine', context).finish(id)
      : id => context.finishTTSForMsg(id);
    enqueue('message', 0, '/message-0');
    enqueue('later', 0, '/later-0');
    audio.onended();
    assert.deepEqual(events, ['begin', '/message-0'], room ? 'room gap' : 'private gap');
    enqueue('message', 1, '/message-1');
    finish('message');
    assert.deepEqual(events, ['begin', '/message-0', '/message-1']);
    audio.onended();
    assert.deepEqual(events, ['begin', '/message-0', '/message-1', 'end', 'begin', '/later-0']);
    finish('later');
    audio.onended();
    assert.equal(events.at(-1), 'end');

    enqueue('interrupted', 0, '/interrupted');
    audio.onended();
    assert.equal(audio.held, true);
    if (room) vm.runInContext('_ttsEngine.connectionLost()', context);
    else context.finishPendingTTS();
    assert.equal(audio.held, false, 'a dropped socket must release an unfinished message');
  }
});

test('an abnormal reply suppresses late audio and stops its queued playback', () => {
  for (const [file, name, orderName, suppressName, stopName] of [
    ['chat.js', 'cancelTTSMessage', 'ttsPlayOrder', 'suppressTTSMsg', 'stopLiveTTSQueue'],
    ['chatroom.js', 'crCancelTTSMessage', '_ttsEngine', 'crSuppressTTSMsg', 'crStopTTS'],
  ]) {
    const source = fs.readFileSync(path.join(__dirname, 'static', file), 'utf8');
    const start = source.indexOf(`function ${name}(`);
    const end = source.indexOf('\n}', start) + 2;
    const suppressed = new Set();
    let stops = 0;
    const context = vm.createContext({
      [orderName]: orderName === '_ttsEngine' ? { playOrder: ['bad'] } : ['bad'],
      [suppressName]: id => suppressed.add(id),
      [stopName]: () => { stops++; },
    });
    vm.runInContext(source.slice(start, end), context);
    context[name]('unrelated');
    assert.equal(stops, 0);
    context[name]('bad');
    assert.equal(stops, 1);
    assert.ok(suppressed.has('bad'));
    const pending = ['good', 'bad'];
    context[orderName] = orderName === '_ttsEngine'
      ? { playOrder: pending, chunkQueues: { bad: {} } } : pending;
    context.ttsChunkQueues = { bad: {} };
    context[name]('bad');
    assert.equal(stops, 1, 'must not interrupt the other speaker');
    assert.deepEqual(pending, ['good']);
  }
});

test('phone TTS settings reach the background service even without a page socket', () => {
  for (const [file, name, state] of [
    ['chat.js', '_sendTTSState', {ws: null, ttsEnabled: true, ttsVoiceId: 'voice', ttsPlaybackActiveAt: 20, _clientId: 'private'}],
    ['chatroom.js', 'crSendTTSState', {currentRoom: {type: 'group'}, crWs: null, crTtsEnabled: true, crCurrentTTSVoice: () => 'voice', crTtsPlaybackActiveAt: 30, crAmbientClientId: 'room'}],
  ]) {
    const source = fs.readFileSync(path.join(__dirname, 'static', file), 'utf8');
    const start = source.indexOf(`function ${name}(`);
    const end = source.indexOf('\n}', start) + 2;
    const sent = [];
    const context = vm.createContext({ ...state, window: {
      AionTtsAudio: { setAutoPlaybackState: (...args) => sent.push(args) },
    }});
    vm.runInContext(source.slice(start, end), context);
    context[name]();
    assert.equal(sent.length, 1, file);
    assert.equal(sent[0][0], true);
    assert.equal(sent[0][1], 'voice');
  }
});

test('a late completion marker cannot re-enable cancelled message audio', () => {
  for (const [file, name, blocked, client, acceptAfter] of [
    ['chat.js', 'finishTTSForMsg', 'ttsSuppressedMsgIds', '_clientId', 'ttsAcceptAfter'],
    ['chatroom.js', 'crFinishTTSForMsg', 'crSuppressedTTSMsgIds', 'crAmbientClientId', 'crTtsAcceptAfter'],
  ]) {
    const source = fs.readFileSync(path.join(__dirname, 'static', file), 'utf8');
    const start = source.indexOf(`function ${name}(`);
    const suppressed = new Set(['bad']);
    const context = vm.createContext({ currentRoom: {type: 'group'}, [blocked]: suppressed, [client]: 'phone', [acceptAfter]: 0 });
    vm.runInContext(source.slice(start, source.indexOf('\n}', start) + 2), context);
    context[name]('bad', 1, 'phone');
    assert.ok(suppressed.has('bad'));
  }
});

test('private TTS finishes a missing first segment and unblocks the next message', async () => {
  const source = fs.readFileSync(path.join(__dirname, 'static/chat.js'), 'utf8');
  const start = source.indexOf('function enqueueTTSChunk(');
  const end = source.indexOf('// 重听 TTS 音频', start);
  const played = [];
  const audio = { play() { played.push(this.src); return Promise.resolve(); } };
  const context = vm.createContext({
    ttsEnabled: true, ttsPlaying: false, ttsChunkQueues: {}, ttsPlayOrder: [],
    ttsAudio: audio, ttsManualStop: false, ttsSuppressedMsgIds: new Set(),
    ttsAcceptAfter: 0, _clientId: 'desktop', voiceInCall: false, window: {},
    shouldAcceptTTSMsg: () => true, clearTTSResumeTimer() {},
    _notifyVoiceCallPrivateTTSStart() {}, _notifyVoiceCallPrivateTTSEnd() {},
  });
  vm.runInContext(source.slice(start, end), context);
  context.enqueueTTSChunk('message', 1, '/segment1', 1, 'desktop');
  context.enqueueTTSChunk('next', 0, '/next', 1, 'desktop');
  assert.deepEqual(played, []);
  context.finishTTSForMsg('message', 2, 'desktop');
  await Promise.resolve();
  assert.deepEqual(played, ['/segment1']);
  audio.onended();
  await Promise.resolve();
  assert.deepEqual(played, ['/segment1', '/next']);
});

test('chatroom ignores another device copy without marking its segment as played', () => {
  const source = fs.readFileSync(path.join(__dirname, 'static/chatroom.js'), 'utf8');
  const start = source.indexOf('function crEnqueueTTSChunk(');
  const end = source.indexOf('async function crPlayNextTTSChunk(', start);
  const queued = [];
  const context = vm.createContext({
    currentRoom: {type: 'group'}, crTtsEnabled: true, window: {}, crSeenTTSChunks: new Set(),
    crShouldAcceptTTSMsg: (_id, _time, target) => target === 'phone',
    _ttsEngine: { enqueue: (...args) => queued.push(args) },
  });
  vm.runInContext(source.slice(start, end), context);
  context.crEnqueueTTSChunk('message', 0, '/segment0', 1, 'desktop');
  context.crEnqueueTTSChunk('message', 0, '/segment0', 1, 'phone');
  context.crEnqueueTTSChunk('message', 0, '/segment0', 1, 'phone');
  assert.equal(queued.length, 1);
  context.currentRoom.type = 'peer_dm';
  context.crEnqueueTTSChunk('other', 0, '/segment0', 2, 'phone');
  assert.equal(queued.length, 1);
});

test('expressive clip follows ordinary audio and works with full reading off', async () => {
  const source = fs.readFileSync(path.join(__dirname, 'static/chat.js'), 'utf8');
  const start = source.indexOf('function enqueueTTSChunk(');
  const end = source.indexOf('// 重听 TTS 音频', start);
  const played = [];
  const audio = { play() { played.push(this.src); return Promise.resolve(); } };
  const context = vm.createContext({
    ttsEnabled: true, ttsPlaying: false, ttsChunkQueues: {}, ttsPlayOrder: [],
    ttsAudio: audio, ttsManualStop: false, ttsSuppressedMsgIds: new Set(),
    ttsAcceptAfter: 0, _clientId: 'desktop', voiceInCall: false, window: {},
    shouldAcceptTTSMsg: () => true, clearTTSResumeTimer() {},
    _notifyVoiceCallPrivateTTSStart() {}, _notifyVoiceCallPrivateTTSEnd() {},
  });
  vm.runInContext(source.slice(start, end), context);
  context.enqueueTTSChunk('m', 0, '/ordinary', 1, 'desktop');
  context.finishTTSForMsg('m', 2, 'desktop');
  context.enqueueTTSChunk('m_expressive', 0, '/expressive', 3, 'desktop', '台词', true, 'm');
  context.finishTTSForMsg('m_expressive', 3, 'desktop');
  assert.deepEqual(played, ['/ordinary']);
  audio.onended();
  await Promise.resolve();
  assert.deepEqual(played, ['/ordinary', '/expressive']);
  audio.onended();
  context.ttsEnabled = false;
  context.enqueueTTSChunk('normal-off', 0, '/must-not-play', 4, 'desktop');
  context.enqueueTTSChunk('voice-only', 0, '/voice-only', 4, 'desktop', '台词', true);
  assert.deepEqual(played, ['/ordinary', '/expressive', '/voice-only']);
});

test('expressive buttons toggle off and switch immediately on both chat surfaces', () => {
  for (const room of [false, true]) {
    const audio = {src: ''};
    const queued = [];
    let stops = 0;
    const context = vm.createContext({window: {}, ttsAudio: audio, ttsPlaying: false,
      _ttsEngine: {audio, playing: false}, _clientId: 'private', crAmbientClientId: 'room',
      finishTTSForMsg() {}, crFinishTTSForMsg() {},
    });
    const stop = () => { stops++; audio.src = ''; context.ttsPlaying = false; context._ttsEngine.playing = false; };
    const enqueue = (id, seq, url) => { queued.push({id, url}); audio.src = 'http://localhost' + url; context.ttsPlaying = true; context._ttsEngine.playing = true; };
    Object.assign(context, {stopLiveTTSQueue: stop, crStopTTS: stop, enqueueTTSChunk: enqueue, crEnqueueTTSChunk: enqueue});
    vm.runInContext(fs.readFileSync(path.join(__dirname, 'static/expressive-voice.js'), 'utf8'), context);
    const source = fs.readFileSync(path.join(__dirname, 'static', room ? 'chatroom.js' : 'chat.js'), 'utf8');
    vm.runInContext(source.slice(source.lastIndexOf('let expressiveReplaySequence = 0;')), context);
    const first = {dataset: {voiceUrl: '/api/tts/audio/first_expressive'}};
    const second = {dataset: {voiceUrl: '/api/tts/audio/second_expressive'}};
    const voice = context.window.ExpressiveVoice;
    voice.play(first);
    voice.play(first);
    assert.equal(queued.length, 1);
    assert.equal(audio.src, '');
    voice.play(first);
    voice.play(second);
    assert.equal(queued.length, 3);
    assert.equal(audio.src, 'http://localhost/api/tts/audio/second_expressive');
    assert.equal(stops, 4);
    assert.equal(new Set(queued.map(q => q.id)).size, 3);
    context.ttsPlaying = false; context._ttsEngine.playing = false;
    voice.play(second);
    assert.equal(queued.length, 4, 'completed audio can be replayed');
  }
});

function createFakeTimers() {
  let nextId = 1;
  const tasks = new Map();
  return {
    tasks,
    setTimeout(fn, delay) {
      const id = nextId++;
      tasks.set(id, { id, fn, delay });
      return id;
    },
    clearTimeout(id) {
      tasks.delete(id);
    },
    runAllMatching(minDelay = 0) {
      for (const task of Array.from(tasks.values())) {
        if (task.delay >= minDelay && tasks.has(task.id)) {
          tasks.delete(task.id);
          task.fn();
        }
      }
    },
  };
}

test('missing segment or tts_done times out after 60s and unblocks next message', async () => {
  for (const room of [false, true]) {
    const timers = createFakeTimers();
    const played = [];
    const suppressed = new Set();
    const audio = {
      paused: true,
      ended: false,
      src: '',
      beginSpeech() { this.held = true; },
      endSpeech() { this.held = false; },
      play() {
        this.paused = false;
        played.push(this.src);
        this.onplaying?.();
        return Promise.resolve();
      },
      pause() { this.paused = true; },
    };
    const context = vm.createContext({
      setTimeout: timers.setTimeout,
      clearTimeout: timers.clearTimeout,
      ttsEnabled: true, ttsPlaying: false, ttsChunkQueues: {}, ttsPlayOrder: [],
      ttsAudio: audio, ttsManualStop: false, ttsSuppressedMsgIds: suppressed,
      ttsAcceptAfter: 0, _clientId: 'phone', voiceInCall: false, window: {},
      shouldAcceptTTSMsg: id => !suppressed.has(id),
      suppressTTSMsg: id => suppressed.add(id),
      clearTTSResumeTimer() {},
      _notifyVoiceCallPrivateTTSStart() {}, _notifyVoiceCallPrivateTTSEnd() {},
      crCreateHiddenAudio: () => audio, crGetParentAudio: () => null,
      crSuppressedTTSMsgIds: suppressed,
      crSuppressTTSMsg: id => suppressed.add(id),
      crAmbientPauseForTts() {}, crAmbientResumeAfterTts() {},
      crNotifyVoiceCallTTSStart() {}, crNotifyVoiceCallTTSChunkEnd() {}, crNotifyVoiceCallTTSEnd() {},
    });
    const source = fs.readFileSync(path.join(__dirname, 'static', room ? 'chatroom.js' : 'chat.js'), 'utf8');
    const start = source.indexOf(room ? 'const _ttsEngine = (function()' : 'function enqueueTTSChunk(');
    const end = source.indexOf(room ? 'let crTtsAudio' : '// 重听 TTS 音频', start);
    vm.runInContext(source.slice(start, end), context);

    const enqueue = room
      ? (...args) => vm.runInContext('_ttsEngine', context).enqueue(...args)
      : (...args) => context.enqueueTTSChunk(...args);

    // Head message has seq=0 played, but never receives seq=1 or tts_done.
    enqueue('stuck-msg', 0, '/stuck-0');
    audio.onended();
    enqueue('next-msg', 0, '/next-0');
    assert.deepEqual(played, ['/stuck-0'], room ? 'room waits on head' : 'private waits on head');
    const waitTimers = Array.from(timers.tasks.values());
    assert.equal(waitTimers.length, 1);
    assert.equal(waitTimers[0].delay, 60000);

    // Another message arriving behind must not reset the existing 60s timer.
    enqueue('third-msg', 0, '/third-0');
    assert.equal(timers.tasks.size, 1);
    assert.equal(Array.from(timers.tasks.values())[0].id, waitTimers[0].id);

    timers.runAllMatching(60000);
    await Promise.resolve();
    assert.deepEqual(played, ['/stuck-0', '/next-0']);
    assert.ok(suppressed.has('stuck-msg'));
  }
});

test('stalled playback start times out after 60s and advances to next message', async () => {
  for (const room of [false, true]) {
    const timers = createFakeTimers();
    const played = [];
    const suppressed = new Set();
    let failFirst = true;
    const audio = {
      paused: true,
      ended: false,
      src: '',
      beginSpeech() { this.held = true; },
      endSpeech() { this.held = false; },
      play() {
        played.push(this.src);
        if (failFirst) {
          failFirst = false;
          return Promise.reject(new Error('stalled'));
        }
        this.paused = false;
        this.onplaying?.();
        return Promise.resolve();
      },
      pause() { this.paused = true; },
    };
    const context = vm.createContext({
      setTimeout: timers.setTimeout,
      clearTimeout: timers.clearTimeout,
      ttsEnabled: true, ttsPlaying: false, ttsChunkQueues: {}, ttsPlayOrder: [],
      ttsAudio: audio, ttsManualStop: false, ttsSuppressedMsgIds: suppressed,
      ttsAcceptAfter: 0, _clientId: 'phone', voiceInCall: false, window: {},
      shouldAcceptTTSMsg: id => !suppressed.has(id),
      suppressTTSMsg: id => suppressed.add(id),
      clearTTSResumeTimer() {},
      scheduleTTSResume() {},
      _notifyVoiceCallPrivateTTSStart() {}, _notifyVoiceCallPrivateTTSEnd() {},
      crCreateHiddenAudio: () => audio, crGetParentAudio: () => null,
      crSuppressedTTSMsgIds: suppressed,
      crSuppressTTSMsg: id => suppressed.add(id),
      crReportAudioPlayFailure() {},
      crAmbientPauseForTts() {}, crAmbientResumeAfterTts() {},
      crNotifyVoiceCallTTSStart() {}, crNotifyVoiceCallTTSChunkEnd() {}, crNotifyVoiceCallTTSEnd() {},
    });
    const source = fs.readFileSync(path.join(__dirname, 'static', room ? 'chatroom.js' : 'chat.js'), 'utf8');
    const start = source.indexOf(room ? 'const _ttsEngine = (function()' : 'function enqueueTTSChunk(');
    const end = source.indexOf(room ? 'let crTtsAudio' : '// 重听 TTS 音频', start);
    vm.runInContext(source.slice(start, end), context);

    const enqueue = room
      ? (...args) => vm.runInContext('_ttsEngine', context).enqueue(...args)
      : (...args) => context.enqueueTTSChunk(...args);

    enqueue('bad-play', 0, '/bad-0');
    enqueue('good-play', 0, '/good-0');
    await Promise.resolve();
    assert.deepEqual(played, ['/bad-0']);
    timers.runAllMatching(60000);
    await Promise.resolve();
    assert.deepEqual(played, ['/bad-0', '/good-0']);
    assert.ok(suppressed.has('bad-play'));
  }
});

test('brief minimize keeps active TTS playing while long background discards stale queue', async () => {
  for (const room of [false, true]) {
    const source = fs.readFileSync(path.join(__dirname, 'static', room ? 'chatroom.js' : 'chat.js'), 'utf8');
    const sliceStart = source.indexOf(room ? 'const _ttsEngine = (function()' : 'function enqueueTTSChunk(');
    const sliceEnd = source.indexOf(room ? 'let crTtsAudio' : '// 重听 TTS 音频', sliceStart);
    const fgStart = source.indexOf('window.onAionAppForegroundChanged =');
    const fgEnd = source.indexOf(room ? '\nfunction crCurrentTTSVoice(' : '\ndocument.addEventListener(\'visibilitychange\'', fgStart);

    // 1) Brief minimize / app-switch (< 60s): s0 and s1 keep playing seamlessly, and wedged head without tts_done does not block later messages.
    {
      let nowMs = 100000;
      let stoppedNative = 0;
      let pausedAudio = 0;
      let foreground = true;
      const played = [];
      const suppressed = new Set();
      const audio = {
        paused: true,
        ended: false,
        src: '',
        beginSpeech() { this.held = true; },
        endSpeech() { this.held = false; },
        play() {
          this.paused = false;
          played.push(this.src);
          this.onplaying?.();
          return Promise.resolve();
        },
        pause() { this.paused = true; pausedAudio++; },
      };
      const context = vm.createContext({
        Date: { now: () => nowMs },
        window: { AionTtsAudio: { isForeground: () => foreground, stopAutoPlayback: () => { stoppedNative++; } } },
        document: { hidden: false },
        _aionAppForeground: true,
        crAppForeground: true,
        ttsEnabled: true, ttsPlaying: false, ttsChunkQueues: {}, ttsPlayOrder: [],
        ttsAudio: audio, ttsManualStop: false, ttsSuppressedMsgIds: suppressed,
        ttsAcceptAfter: 0, _clientId: 'phone', voiceInCall: false,
        crTtsAcceptAfter: 0,
        persistentSubPageFrames: new Map(),
        activeSubPageFrame: null,
        shouldAcceptTTSMsg: id => !suppressed.has(id),
        suppressTTSMsg: id => suppressed.add(id),
        clearTTSResumeTimer() {},
        reportPhoneHomePage() {},
        _sendTTSState() {},
        notifySubPageLifecycle() {},
        _notifyVoiceCallPrivateTTSStart() {}, _notifyVoiceCallPrivateTTSEnd() {},
        crCreateHiddenAudio: () => audio, crGetParentAudio: () => null,
        crSuppressedTTSMsgIds: suppressed,
        crSuppressTTSMsg: id => suppressed.add(id),
        crAmbientPauseForTts() {}, crAmbientResumeAfterTts() {},
        crNotifyVoiceCallTTSStart() {}, crNotifyVoiceCallTTSChunkEnd() {}, crNotifyVoiceCallTTSEnd() {},
        crSendTTSState() {}, crAmbientSyncRunning: () => Promise.resolve(),
      });
      vm.runInContext(source.slice(sliceStart, sliceEnd) + '\n' + source.slice(fgStart, fgEnd), context);

      const enqueue = room
        ? (...args) => vm.runInContext('_ttsEngine', context).enqueue(...args)
        : (...args) => context.enqueueTTSChunk(...args);

      enqueue('m1', 0, '/m1-s0');
      enqueue('m1', 1, '/m1-s1');
      assert.deepEqual(played, ['/m1-s0']);

      // Minimize app while s0 is playing and s1 is queued; switch to another app for 10s.
      foreground = false;
      context.window.onAionAppForegroundChanged(false);
      assert.equal(pausedAudio, 0, 'backgrounding must not pause active speech');
      assert.equal(stoppedNative, 0, 'backgrounding must not stop native service');

      nowMs += 10000;
      audio.onended();
      await Promise.resolve();
      assert.deepEqual(played, ['/m1-s0', '/m1-s1'], 'queued s1 still plays during brief minimize');

      // Return after 15s (< 60s): active playback continues undisturbed, and m1 won't wedge later messages.
      nowMs += 5000;
      foreground = true;
      context.window.onAionAppForegroundChanged(true);
      assert.equal(pausedAudio, 0, 'returning quickly must not cut off active speech');
      assert.equal(stoppedNative, 0, 'returning quickly must not kill native audio');
      audio.onended();
      await Promise.resolve();

      enqueue('m2', 0, '/m2-s0');
      assert.deepEqual(played, ['/m1-s0', '/m1-s1', '/m2-s0'], 'm1 without tts_done must not block m2');
    }

    // 2) Long background (>= 60s): stale unplayed queue is discarded instead of catch-up replaying.
    {
      let nowMs = 200000;
      let foreground = true;
      const played = [];
      const suppressed = new Set();
      const audio = {
        paused: true,
        ended: false,
        src: '',
        beginSpeech() { this.held = true; },
        endSpeech() { this.held = false; },
        play() {
          this.paused = false;
          played.push(this.src);
          this.onplaying?.();
          return Promise.resolve();
        },
        pause() { this.paused = true; },
      };
      const context = vm.createContext({
        Date: { now: () => nowMs },
        window: { AionTtsAudio: { isForeground: () => foreground, stopAutoPlayback() {} } },
        document: { hidden: false },
        _aionAppForeground: true,
        crAppForeground: true,
        ttsEnabled: true, ttsPlaying: false, ttsChunkQueues: {}, ttsPlayOrder: [],
        ttsAudio: audio, ttsManualStop: false, ttsSuppressedMsgIds: suppressed,
        ttsAcceptAfter: 0, _clientId: 'phone', voiceInCall: false,
        crTtsAcceptAfter: 0,
        persistentSubPageFrames: new Map(),
        activeSubPageFrame: null,
        shouldAcceptTTSMsg: id => !suppressed.has(id),
        suppressTTSMsg: id => suppressed.add(id),
        clearTTSResumeTimer() {},
        reportPhoneHomePage() {},
        _sendTTSState() {},
        notifySubPageLifecycle() {},
        _notifyVoiceCallPrivateTTSStart() {}, _notifyVoiceCallPrivateTTSEnd() {},
        crCreateHiddenAudio: () => audio, crGetParentAudio: () => null,
        crSuppressedTTSMsgIds: suppressed,
        crSuppressTTSMsg: id => suppressed.add(id),
        crAmbientPauseForTts() {}, crAmbientResumeAfterTts() {},
        crNotifyVoiceCallTTSStart() {}, crNotifyVoiceCallTTSChunkEnd() {}, crNotifyVoiceCallTTSEnd() {},
        crSendTTSState() {}, crAmbientSyncRunning: () => Promise.resolve(),
      });
      vm.runInContext(source.slice(sliceStart, sliceEnd) + '\n' + source.slice(fgStart, fgEnd), context);

      const enqueue = room
        ? (...args) => vm.runInContext('_ttsEngine', context).enqueue(...args)
        : (...args) => context.enqueueTTSChunk(...args);

      enqueue('stale-msg', 0, '/stale-0');
      enqueue('stale-msg', 1, '/stale-1');
      assert.deepEqual(played, ['/stale-0']);

      foreground = false;
      context.window.onAionAppForegroundChanged(false);
      nowMs += 61000;
      foreground = true;
      context.window.onAionAppForegroundChanged(true);

      // Even if a postponed onended fires right after WebView wakes up, stale-1 must NOT replay.
      audio.onended();
      await Promise.resolve();
      assert.deepEqual(played, ['/stale-0'], 'stale queued chunks must not replay after >= 60s background');
      assert.ok(suppressed.has('stale-msg'));
    }
  }
});

test('clicking kitchen card links opens subpage instead of unloading chat TTS', async () => {
  const source = fs.readFileSync(path.join(__dirname, 'static/kitchen-cards.js'), 'utf8');

  function mountKitchenCards(win) {
    let clickHandler = null;
    const context = vm.createContext({
      window: win,
      document: {
        readyState: 'loading',
        addEventListener(type, fn) { if (type === 'click') clickHandler = fn; },
      },
    });
    win.addEventListener = () => {};
    vm.runInContext(source, context);
    return clickHandler;
  }

  function makeClickEvent(selectorMatch, href, overrides = {}) {
    const link = { getAttribute: name => (name === 'href' ? href : null) };
    const event = {
      defaultPrevented: false,
      button: 0,
      metaKey: false,
      ctrlKey: false,
      shiftKey: false,
      altKey: false,
      prevented: false,
      stopped: false,
      target: { closest: selector => (selector === selectorMatch ? link : null) },
      preventDefault() { this.prevented = true; },
      stopPropagation() { this.stopped = true; },
      ...overrides,
    };
    return event;
  }

  // Private chat shell: routes directly through window.openSubPage
  const openedPrivate = [];
  const privateWin = { openSubPage: url => openedPrivate.push(url) };
  privateWin.parent = privateWin;
  const privateClick = mountKitchenCards(privateWin);
  const updatedEvent = makeClickEvent('a.kc-updated[href], a.kc-link[href]', '/kitchen');
  await privateClick(updatedEvent);
  assert.deepEqual(openedPrivate, ['/kitchen']);
  assert.equal(updatedEvent.prevented, true);
  assert.equal(updatedEvent.stopped, true);

  // Modifier click keeps browser default (e.g. open in new tab)
  const modEvent = makeClickEvent('a.kc-updated[href], a.kc-link[href]', '/kitchen', { ctrlKey: true });
  await privateClick(modEvent);
  assert.equal(modEvent.prevented, false);
  assert.deepEqual(openedPrivate, ['/kitchen']);

  // Embedded chatroom iframe: routes through window.parent.openSubPage
  const openedParent = [];
  const parentWin = { openSubPage: url => openedParent.push(url) };
  const childWin = { parent: parentWin };
  const childClick = mountKitchenCards(childWin);
  const linkEvent = makeClickEvent('a.kc-updated[href], a.kc-link[href]', '/kitchen');
  await childClick(linkEvent);
  assert.deepEqual(openedParent, ['/kitchen']);
  assert.equal(linkEvent.prevented, true);

  // Standalone tab without subpage shell keeps normal link navigation
  const standaloneWin = {};
  standaloneWin.parent = standaloneWin;
  const standaloneClick = mountKitchenCards(standaloneWin);
  const plainEvent = makeClickEvent('a.kc-updated[href], a.kc-link[href]', '/kitchen');
  await standaloneClick(plainEvent);
  assert.equal(plainEvent.prevented, false);
});

test('backgrounding hands off unplayed segments over WS and keeps only current clip', async () => {
  for (const room of [false, true]) {
    const source = fs.readFileSync(path.join(__dirname, 'static', room ? 'chatroom.js' : 'chat.js'), 'utf8');
    const played = [];
    const sent = [];
    const suppressed = new Set();
    let foreground = true;
    const audio = {
      paused: true,
      ended: false,
      src: '',
      beginSpeech() { this.held = true; },
      endSpeech() { this.held = false; },
      play() {
        this.paused = false;
        played.push(this.src);
        this.onplaying?.();
        return Promise.resolve();
      },
      pause() { this.paused = true; },
    };
    const fakeWs = { readyState: 1, send(data) { sent.push(JSON.parse(data)); } };
    const context = vm.createContext({
      WebSocket: { OPEN: 1 },
      ws: fakeWs,
      crWs: fakeWs,
      _clientId: 'phone',
      crAmbientClientId: 'phone',
      currentRoom: { type: 'group' },
      window: { AionTtsAudio: { isForeground: () => foreground, stopAutoPlayback() {} } },
      document: { hidden: false },
      _aionAppForeground: true,
      crAppForeground: true,
      ttsEnabled: true, ttsPlaying: false, ttsChunkQueues: {}, ttsPlayOrder: [],
      ttsAudio: audio, ttsManualStop: false, ttsSuppressedMsgIds: suppressed,
      ttsAcceptAfter: 0, voiceInCall: false,
      crTtsEnabled: true, crSeenTTSChunks: new Set(), crSeenTTSDone: new Set(),
      crTtsAcceptAfter: 0, crSuppressedTTSMsgIds: suppressed,
      persistentSubPageFrames: new Map(), activeSubPageFrame: null,
      shouldAcceptTTSMsg: id => !suppressed.has(id),
      suppressTTSMsg: id => suppressed.add(id),
      crShouldAcceptTTSMsg: id => !suppressed.has(id),
      crSuppressTTSMsg: id => suppressed.add(id),
      clearTTSResumeTimer() {},
      reportPhoneHomePage() {}, _sendTTSState() {}, notifySubPageLifecycle() {},
      _notifyVoiceCallPrivateTTSStart() {}, _notifyVoiceCallPrivateTTSEnd() {},
      crCreateHiddenAudio: () => audio, crGetParentAudio: () => null,
      crAmbientPauseForTts() {}, crAmbientResumeAfterTts() {},
      crNotifyVoiceCallTTSStart() {}, crNotifyVoiceCallTTSChunkEnd() {}, crNotifyVoiceCallTTSEnd() {},
      crSendTTSState() {}, crAmbientSyncRunning: () => Promise.resolve(),
    });

    if (room) {
      const helperStart = source.indexOf('const crHandedOffTTSMsgIds =');
      const helperEnd = source.indexOf('const crIsEmbedded =', helperStart);
      const engineStart = source.indexOf('const _ttsEngine = (function()');
      const engineEnd = source.indexOf('let crTtsAudio', engineStart);
      const fgStart = source.indexOf('window.onAionAppForegroundChanged =');
      const fgEnd = source.indexOf('\nfunction crCurrentTTSVoice(', fgStart);
      const enqStart = source.indexOf('function crEnqueueTTSChunk(');
      const enqEnd = source.indexOf('window.ChatroomVoiceCallAdapter =', enqStart);
      const allowStart = source.indexOf('function crTtsPlaybackAllowed(');
      const allowEnd = source.indexOf('let crAppForeground =', allowStart);
      vm.runInContext([
        source.slice(helperStart, helperEnd),
        source.slice(engineStart, engineEnd),
        source.slice(allowStart, allowEnd),
        source.slice(fgStart, fgEnd),
        source.slice(enqStart, enqEnd),
      ].join('\n'), context);
    } else {
      const allowStart = source.indexOf('function isTTSPlaybackAllowed(');
      const allowEnd = source.indexOf('function stopLiveTTSQueue(', allowStart);
      const sliceStart = source.indexOf('function enqueueTTSChunk(');
      const sliceEnd = source.indexOf('// 重听 TTS 音频', sliceStart);
      const fgStart = source.indexOf('window.onAionAppForegroundChanged =');
      const fgEnd = source.indexOf('\ndocument.addEventListener(\'visibilitychange\'', fgStart);
      vm.runInContext([
        source.slice(allowStart, allowEnd),
        source.slice(sliceStart, sliceEnd),
        source.slice(fgStart, fgEnd),
      ].join('\n'), context);
    }

    const enqueue = room ? context.crEnqueueTTSChunk : context.enqueueTTSChunk;
    const finish = room ? context.crFinishTTSForMsg : context.finishTTSForMsg;

    enqueue('aion-msg', 0, '/aion-0', 1, 'phone', 's0');
    enqueue('aion-msg', 1, '/aion-1', 1, 'phone', 's1');
    enqueue('aion-msg', 2, '/aion-2', 1, 'phone', 's2');
    assert.deepEqual(played, ['/aion-0']);

    foreground = false;
    context.window.onAionAppForegroundChanged(false);

    assert.equal(sent.length, 1, 'handoff should be sent once');
    assert.equal(sent[0].type, 'tts_handoff_background');
    assert.deepEqual(sent[0].items, [{
      msg_id: 'aion-msg',
      base_seq: 1,
      finished: false,
      chunks: [
        { seq: 1, url: '/aion-1', text: 's1' },
        { seq: 2, url: '/aion-2', text: 's2' },
      ],
    }]);

    // When s0 finishes in WebView, s1 and s2 must NOT play locally.
    audio.onended();
    await Promise.resolve();
    assert.deepEqual(played, ['/aion-0']);
    assert.equal(audio.held, false, 'WebView must release speech ownership after s0');

    // Late in-flight chunk and tts_done arriving while backgrounded forward over handoff.
    enqueue('aion-msg', 3, '/aion-3', 1, 'phone', 's3');
    finish('aion-msg', 2, 'phone');
    assert.deepEqual(played, ['/aion-0']);
    assert.equal(sent.length, 3);
    assert.deepEqual(sent[1], {
      type: 'tts_handoff_background',
      items: [{ msg_id: 'aion-msg', base_seq: 3, finished: false, chunks: [{ seq: 3, url: '/aion-3', text: 's3' }] }],
    });
    assert.deepEqual(sent[2], {
      type: 'tts_handoff_background',
      items: [{ msg_id: 'aion-msg', finished: true, chunks: [] }],
    });
  }
});

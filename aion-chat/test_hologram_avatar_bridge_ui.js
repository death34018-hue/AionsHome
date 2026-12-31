const assert = require('node:assert/strict');
const path = require('node:path');
const test = require('node:test');
const { pathToFileURL } = require('node:url');

const bridgeMod = require(path.join(__dirname, 'static/hologram-avatar-bridge.js'));

function createFakeTimers() {
  let nextId = 1;
  const scheduled = new Map();
  return {
    scheduled,
    setTimeoutImpl(fn, ms) {
      const id = nextId++;
      scheduled.set(id, { fn, ms });
      return id;
    },
    clearTimeoutImpl(id) {
      scheduled.delete(id);
    },
    flushAll() {
      const entries = Array.from(scheduled.entries());
      scheduled.clear();
      for (const [, item] of entries) item.fn();
    },
  };
}

test('hologram avatar bridge normalizes speakers, extracts duration, and debounces stop', () => {
  const calls = [];
  const timers = createFakeTimers();
  const bridge = bridgeMod.createHologramAvatarBridge({
    fetchImpl(url, opts) {
      calls.push({ url, body: JSON.parse(opts.body) });
      return Promise.resolve({ ok: true });
    },
    setTimeoutImpl: timers.setTimeoutImpl,
    clearTimeoutImpl: timers.clearTimeoutImpl,
    stopDebounceMs: 120,
  });

  bridge.notifyTTSStart({
    speaker: 'assistant',
    speakerName: 'Aion',
    text: '你好',
    audio: { duration: 2.345 },
  });
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, '/api/hologram-avatar/tts');
  assert.deepEqual(calls[0].body, {
    event: 'start',
    speaker: 'aion',
    speaker_name: 'Aion',
    text: '你好',
    duration_ms: 2345,
  });

  // Debounced stop cancelled by next chunk start
  bridge.notifyTTSEnd();
  assert.equal(timers.scheduled.size, 1);
  bridge.notifyTTSStart({
    speaker: 'connor',
    speakerName: 'Connor',
    text: '下一句',
    durationMs: 1500,
  });
  assert.equal(timers.scheduled.size, 0);
  assert.equal(calls.length, 2);
  assert.equal(calls[1].body.speaker, 'connor');
  assert.equal(calls[1].body.duration_ms, 1500);

  // Debounced stop fires when flushed
  bridge.notifyTTSEnd();
  timers.flushAll();
  assert.equal(calls.length, 3);
  assert.deepEqual(calls[2].body, { event: 'stop' });

  // Immediate stop bypasses debounce
  bridge.notifyTTSEnd({ immediate: true });
  assert.equal(timers.scheduled.size, 0);
  assert.equal(calls.length, 4);
  assert.deepEqual(calls[3].body, { event: 'stop' });
});

test('hologram avatar bridge swallows fetch rejections silently', async () => {
  const bridge = bridgeMod.createHologramAvatarBridge({
    fetchImpl() {
      return Promise.reject(new Error('network down'));
    },
  });
  assert.doesNotThrow(() => {
    bridge.notifyTTSStart({ speaker: 'aion', text: '不会报错' });
    bridge.notifyTTSEnd({ immediate: true });
  });
  await new Promise((r) => setImmediate(r));
});

test('avatarController resolves candidates before fallbackSlot and honors skipIfSame', async () => {
  const controllerPath = path.join(__dirname, '../AionAvatar/src/avatarController.js');
  const { createAvatarController } = await import(pathToFileURL(controllerPath).href);

  const activations = [];
  const entrances = [];
  let activeSlotId = 1;
  const slots = [
    { id: 1, name: 'Aion 预设', isBuiltin: true },
    { id: 3, name: 'Connor 主形象', isBuiltin: false },
    { id: 2, name: '备用槽位', isBuiltin: false },
  ];

  const controller = createAvatarController({
    engine: {
      params: { theme: 'aion' },
      presenceState: 'idle',
      mood: 'calm',
      disperseTarget: 0,
      setFeatures() {},
      notifyActivity() {},
      triggerEntrance(style) {
        entrances.push(style);
        return style;
      },
      triggerQuickSwitch() {},
    },
    speech: {
      state: { isSpeaking: false },
      audioActive: false,
      phraseActive: false,
      simulating: false,
      micActive: false,
    },
    ambient: {
      getState: () => ({ enabled: false }),
      setMoodShift() {},
      playTransitionCue() {},
    },
    slotApi: {
      getSlotsSummary: () => slots,
      getActiveMeta: () => ({
        activeSlotId,
        characterName: slots.find((s) => s.id === activeSlotId)?.name || '',
        isTransient: false,
        preferredTheme: null,
        entranceStyle: null,
      }),
      async activateSlot(id) {
        activations.push(id);
        activeSlotId = id;
        return true;
      },
      async loadExternalImage() {
        return true;
      },
    },
    uiApi: {
      setTheme() {},
      isHudHidden: () => false,
      isPanelCollapsed: () => false,
    },
  });

  // Same slot with skipIfSame does NOT reactivate
  const resSame = await controller.switchCharacter({
    candidates: ['Aion', '艾昂'],
    fallbackSlot: 1,
    skipIfSame: true,
  });
  assert.equal(resSame.ok, true);
  assert.equal(resSame.unchanged, true);
  assert.deepEqual(activations, []);

  // Candidate name matches slot 3 BEFORE fallbackSlot 2
  const resConnor = await controller.switchCharacter({
    candidates: ['Connor', '康纳'],
    fallbackSlot: 2,
    skipIfSame: true,
  });
  assert.equal(resConnor.ok, true);
  assert.deepEqual(activations, [3]);
  assert.equal(activeSlotId, 3);

  // Repeating Connor skips re-activation
  const resConnorAgain = await controller.switchCharacter({
    candidates: ['Connor'],
    fallbackSlot: 2,
    skipIfSame: true,
  });
  assert.equal(resConnorAgain.unchanged, true);
  assert.deepEqual(activations, [3]);

  // Unknown name falls back to fallbackSlot 2
  const resFallback = await controller.switchCharacter({
    candidates: ['未知角色'],
    fallbackSlot: 2,
    skipIfSame: true,
  });
  assert.equal(resFallback.ok, true);
  assert.deepEqual(activations, [3, 2]);
});

test('avatarController disperses on stop and coalesces smoothly on next speech', async () => {
  const controllerPath = path.join(__dirname, '../AionAvatar/src/avatarController.js');
  const { createAvatarController } = await import(pathToFileURL(controllerPath).href);

  const activations = [];
  const disperseCalls = [];
  let clearedSubtitle = 0;
  let stoppedAll = 0;
  let activeSlotId = 1;
  const slots = [
    { id: 1, name: 'Aion 预设', isBuiltin: true },
    { id: 2, name: 'Connor', isBuiltin: false },
  ];

  const engine = {
    params: { theme: 'aion' },
    presenceState: 'idle',
    mood: 'calm',
    disperseTarget: 0,
    setFeatures() {},
    notifyActivity() {},
    setDispersed(val) {
      disperseCalls.push(Boolean(val));
      this.disperseTarget = val ? 1 : 0;
    },
    clearSubtitle() {
      clearedSubtitle++;
    },
    setSubtitle() {},
    triggerEntrance(style) {
      return style;
    },
    triggerQuickSwitch() {},
  };

  const controller = createAvatarController({
    engine,
    speech: {
      state: { isSpeaking: false },
      audioActive: false,
      phraseActive: false,
      simulating: false,
      micActive: false,
      stopAll() {
        stoppedAll++;
      },
      speakText() {
        return Promise.resolve({ completed: true });
      },
    },
    ambient: {
      getState: () => ({ enabled: false }),
      setMoodShift() {},
      playTransitionCue() {},
    },
    slotApi: {
      getSlotsSummary: () => slots,
      getActiveMeta: () => ({
        activeSlotId,
        characterName: slots.find((s) => s.id === activeSlotId)?.name || '',
        isTransient: false,
        preferredTheme: null,
        entranceStyle: null,
      }),
      async activateSlot(id, opts) {
        activations.push({ id, quickSwitch: opts?.quickSwitch });
        activeSlotId = id;
        return true;
      },
      async loadExternalImage() {
        return true;
      },
    },
    uiApi: {
      setTheme() {},
      isHudHidden: () => false,
      isPanelCollapsed: () => false,
    },
  });

  // Stop with disperse & clearSubtitle behaves like pressing D
  await controller.dispatch('stopSpeaking', { disperse: true, clearSubtitle: true });
  assert.equal(stoppedAll, 1);
  assert.equal(clearedSubtitle, 1);
  assert.equal(engine.disperseTarget, 1);

  // Same speaker speaking again coalesces smoothly without reloading textures
  await controller.speakText({
    candidates: ['Aion'],
    fallbackSlot: 1,
    skipIfSame: true,
    text: '我回来了',
  });
  assert.equal(activations.length, 0);
  assert.equal(engine.disperseTarget, 0);

  // Disperse again, then different speaker switches without quickSwitch snap and coalesces
  await controller.dispatch('stopSpeaking', { disperse: true, clearSubtitle: true });
  assert.equal(engine.disperseTarget, 1);
  await controller.speakText({
    candidates: ['Connor'],
    fallbackSlot: 2,
    skipIfSame: true,
    text: '换我了',
  });
  assert.deepEqual(activations, [{ id: 2, quickSwitch: false }]);
  assert.equal(engine.disperseTarget, 0);
});

test('chat.js enqueueTTSChunk honors explicit sender for proactive Connor ids', async () => {
  const fs = require('node:fs');
  const vm = require('node:vm');

  const avatarCalls = [];
  const audio = {
    src: '',
    ended: false,
    beginSpeech() {},
    endSpeech() {},
    play() {
      return Promise.resolve();
    },
    pause() {},
  };
  const source = fs.readFileSync(path.join(__dirname, 'static/chat.js'), 'utf8');
  const start = source.indexOf('function enqueueTTSChunk(');
  const end = source.indexOf('// 重听 TTS 音频', start);

  const context = vm.createContext({
    ttsEnabled: true,
    ttsPlaying: false,
    ttsChunkQueues: {},
    ttsPlayOrder: [],
    ttsAudio: audio,
    ttsManualStop: false,
    ttsSuppressedMsgIds: new Set(),
    ttsAcceptAfter: 0,
    _clientId: 'desktop',
    voiceInCall: false,
    shouldAcceptTTSMsg: () => true,
    clearTTSResumeTimer() {},
    _notifyVoiceCallPrivateTTSStart() {},
    _notifyVoiceCallPrivateTTSEnd() {},
    window: {
      AionHologramAvatar: {
        notifyTTSStart(payload) {
          avatarCalls.push(payload);
        },
        notifyTTSEnd() {},
      },
    },
  });
  vm.runInContext(source.slice(start, end), context);

  context.enqueueTTSChunk('cm_12345_cr', 0, '/api/tts/audio/cm_12345_cr_s0', 0, '', '哨兵唤醒', false, '', 'connor');
  await new Promise((r) => setImmediate(r));
  assert.equal(avatarCalls.length, 1);
  assert.equal(avatarCalls[0].speaker, 'connor');
  assert.equal(avatarCalls[0].text, '哨兵唤醒');
});

test('chatroom expressive voice strips suffix and forwards button to resolve Connor', () => {
  const fs = require('node:fs');
  const vm = require('node:vm');

  const crSource = fs.readFileSync(path.join(__dirname, 'static/chatroom.js'), 'utf8');
  const evSource = fs.readFileSync(path.join(__dirname, 'static/expressive-voice.js'), 'utf8');

  const fnStart = crSource.indexOf('function crSenderForTTSMsg(');
  const fnEnd = crSource.indexOf('\n}', fnStart) + 2;
  const cfgStart = crSource.indexOf('let expressiveReplaySequence = 0;');

  const enqueued = [];
  const win = {};
  const ctx = vm.createContext({
    window: win,
    crTtsMsgSenders: { cm_999_c: 'connor', cm_888_cr: 'connor' },
    crMessagesById: {},
    currentRoom: { type: 'group' },
    crAmbientClientId: 'desktop',
    _ttsEngine: { audio: {}, playing: false },
    crStopTTS() {},
    crEnqueueTTSChunk(...args) {
      enqueued.push(args);
    },
    crFinishTTSForMsg() {},
  });

  vm.runInContext(evSource, ctx);
  vm.runInContext(crSource.slice(fnStart, fnEnd), ctx);
  vm.runInContext(crSource.slice(cfgStart), ctx);

  assert.equal(ctx.crSenderForTTSMsg('cm_999_c_expressive'), 'connor');
  assert.equal(ctx.crSenderForTTSMsg('cm_888_cr_expressive'), 'connor');

  // Button click inside Connor's bubble forwards button element and resolves Connor
  const fakeButton = {
    dataset: {
      voiceUrl: '/api/tts/audio/cm_888_cr_expressive',
      voiceText: 'I am here.',
    },
    closest: (sel) => (sel === '[data-msg-id]' ? { dataset: { msgId: 'cm_888_cr' } } : null),
  };
  win.ExpressiveVoice.play(fakeButton);
  assert.equal(enqueued.length, 1);
  assert.equal(enqueued[0][8], 'connor');

  // Fallback URL parsing without DOM wrapper still resolves Connor
  const fakeButtonNoDom = {
    dataset: {
      voiceUrl: '/api/tts/audio/cm_999_c_expressive',
      voiceText: 'Still here.',
    },
    closest: () => null,
  };
  win.ExpressiveVoice.play(fakeButtonNoDom);
  assert.equal(enqueued.length, 2);
  assert.equal(enqueued[1][8], 'connor');
});

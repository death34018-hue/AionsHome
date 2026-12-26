const { test } = require('node:test');
const assert = require('node:assert/strict');
const { createTimeline, createSpeechSegments } = require('./static/ambient-timeline.js');

test('five minute timeline merges continuous sounds and keeps capture times', () => {
  let now = 1000000;
  const log = createTimeline(() => now);
  log.add({ kind: 'cough', start: now - 299000, end: now - 298000 });
  log.add({ kind: 'humming', start: now - 5000, end: now - 4000 });
  log.add({ kind: 'humming', start: now - 4000, end: now - 3000 });
  log.add({ kind: 'speech', start: now - 2000, end: now - 1000, text: '盐放多了' });
  assert.equal(log.events().length, 3);
  assert.equal(log.events()[1].end - log.events()[1].start, 2000);
  assert.match(log.text(), /说：盐放多了/);
  now += 4000;
  assert.equal(log.events().length, 2);
  assert.equal(log.events()[1].start, 998000);
});

test('late speech is ordered by capture time; separate humming bursts stay separate', () => {
  const log = createTimeline(() => 1000000);
  log.add({ kind: 'humming', start: 990000, end: 991000 });
  log.add({ kind: 'humming', start: 995000, end: 996000 });
  log.add({ kind: 'speech', start: 992000, end: 994000, text: '刚才说的话' });
  assert.deepEqual(log.events().map(e => e.kind), ['humming', 'speech', 'humming']);
});

test('only speech reaches ASR; reset discards unfinished speech during TTS', () => {
  const clips = [];
  const segments = createSpeechSegments(clip => clips.push(clip));
  const frame = (kind, start) => ({ kind, start, end: start + 975, pcm: kind });
  segments.push(frame('humming', 0));
  segments.push(frame('cough', 975));
  assert.equal(clips.length, 0);
  segments.push(frame('speech', 1950));
  segments.push(frame('speech', 2925));
  segments.push(frame('background', 3900));
  assert.equal(clips.length, 1);
  assert.equal(clips[0].start, 1950);
  assert.ok(!clips[0].chunks.includes('humming'));
  segments.push(frame('speech', 4875));
  segments.reset();
  segments.push(frame('background', 5850));
  assert.equal(clips.length, 1);
});

test('speech segments tolerate a brief quiet frame when maxSilenceFrames is 2', () => {
  const clips = [];
  const segments = createSpeechSegments(clip => clips.push(clip), { maxSilenceFrames: 2, maxDurationMs: 18000 });
  const frame = (kind, start) => ({ kind, start, end: start + 975, pcm: `${kind}_${start}` });
  segments.push(frame('speech', 0));
  segments.push(frame('background', 975));
  assert.equal(clips.length, 0);
  assert.equal(segments.isActive(), true);
  segments.push(frame('speech', 1950));
  segments.push(frame('background', 2925));
  assert.equal(clips.length, 0);
  segments.push(frame('background', 3900));
  assert.equal(clips.length, 1);
  assert.equal(segments.isActive(), false);
  assert.equal(clips[0].chunks.length, 5);
});

const fs = require('node:fs');
const vm = require('node:vm');
function ambientPage() {
  let now = 1000000;
  const calls = [], timers = [];
  const source = fs.readFileSync(`${__dirname}/static/chatroom.js`, 'utf8').replace(/\r\n/g, '\n');
  const storage = { getItem: () => null, setItem() {} };
  const context = vm.createContext({
    Date: class extends Date { static now() { return now; } }, console, Promise, AbortController, RegExp,
    window: { AionLocalVoice: { cancelTranscriptions() {} } }, sessionStorage: storage, localStorage: storage,
    CR_AMBIENT_LOCAL_ARMED_KEY: 'test', crAmbientClientId: 'test',
    currentRoom: { id: 'group', type: 'group' }, _ttsEngine: { playing: false, playOrder: [] },
    AionAmbientTimeline: { createTimeline, createSpeechSegments },
    document: { getElementById: () => null }, _getNativeBridge: () => null,
    crAmbientSetStatus() {}, crAmbientUpdateToggleView() {}, toast() {},
    crName: s => s,
    setTimeout: fn => { timers.push(fn); return timers.length; }, clearTimeout() {}, clearInterval() {},
    crAmbientEvaluate: async (text, forced, options = {}) => calls.push({ text, forced, targetSpeaker: options.targetSpeaker || '', triggerKind: options.triggerKind || '' }),
    crAmbientSyncRunning: async () => calls.push('resume'),
    crAmbientIsCapturing: () => true,
  });
  const run = code => vm.runInContext(code, context);
  run(source.slice(source.indexOf('let crAmbientVoiceEnabled'), source.indexOf('let crAmbientResumeRetryTimer') + 'let crAmbientResumeRetryTimer = null;'.length));
  function load(name) {
    const declaration = source.includes(`async function ${name}(`) ? `async function ${name}(` : `function ${name}(`;
    const start = source.indexOf(declaration);
    assert.ok(start >= 0, name);
    run(source.slice(start, source.indexOf('\n}\n', start) + 3));
  }
  for (const name of ['crAmbientDesired', 'crAmbientCanRun', 'crAmbientTtsIsPlaying', 'crAmbientSoundNativeBridge',
    'crAmbientGetTimeline', 'crAmbientRecordEvent', 'crAmbientBufferText', 'crAmbientUpdateBufferView',
    'crAmbientMaybeEvaluate', 'crAmbientHandleTranscript', 'crAmbientNormalizePhrase', 'crAmbientSplitPhrases',
    'crAmbientTextHasPhrase', 'crAmbientMatchWakeTarget', 'crAmbientTextHasWakeWord', 'crAmbientTextHasStopWord',
    'crAmbientRemoveWakeWord', 'crAmbientResetWakeState', 'crAmbientIsSpeechInProgress', 'crAmbientPlayWakeChime', 'crAmbientPlayConfirmChime',
    'crAmbientFlushWakeCollection', 'crAmbientScheduleWakeFlush', 'crAmbientActivateFollowupIfReady',
    'crAmbientPauseForTts', 'crAmbientResumeAfterTts', 'crAmbientStop', 'crAmbientHandleBlob']) {
    load(name);
  }
  run("crAmbientVoiceEnabled=true; crAmbientLocalArmed=true; crAmbientOwned=true; crAmbientWakeWord='老公'; crAmbientStopWord='再见'; crAmbientIntervalSec=20; crAmbientGetTimeline()");
  return { run, load, context, calls, timers, advance: ms => { now += ms; } };
}

test('sound-only events reach the sentinel on interval, wake word bypass stays intact', async () => {
  const { run, calls, advance, timers } = ambientPage();
  advance(1000);
  run("crAmbientRecordEvent({kind:'humming',start:Date.now(),end:Date.now()})");
  await run('crAmbientMaybeEvaluate()');
  assert.equal(calls.length, 0);
  advance(20000);
  await run('crAmbientMaybeEvaluate()');
  assert.deepEqual(calls, [{ text: '', forced: false, targetSpeaker: '', triggerKind: '' }]);
  await run("crAmbientHandleTranscript('老公，盐放多了怎么办')");
  assert.equal(calls.length, 1);
  await timers.at(-1)();
  assert.equal(calls[1].forced, true);
  assert.equal(calls[1].targetSpeaker, 'auto');
  assert.match(calls[1].text, /盐放多了/);
});

test('dedicated wake words route to aion, connor, both, or auto ignoring punctuation', () => {
  const { run } = ambientPage();
  run("crAmbientAionWakeWord='蟒蛇同学'; crAmbientConnorWakeWord='大灰狼同学'; crAmbientWakeWord='老公,亲爱的'");
  assert.equal(run("crAmbientMatchWakeTarget('蟒蛇，同学在吗')?.target"), 'aion');
  assert.equal(run("crAmbientMatchWakeTarget('大灰狼同学出来')?.target"), 'connor');
  assert.equal(run("crAmbientMatchWakeTarget('蟒蛇同学和大灰狼同学一起来')?.target"), 'both');
  assert.equal(run("crAmbientMatchWakeTarget('老公！老公！')?.target"), 'auto');
  assert.equal(run("crAmbientMatchWakeTarget('亲爱的帮我看看')?.target"), 'auto');
  assert.equal(run("crAmbientRemoveWakeWord('蟒蛇，同学，盐放多了')"), '盐放多了');
  assert.equal(run("crAmbientMatchWakeTarget('今天天气不错')"), null);
});

test('wake collection merges multiple utterances and stop word cancels it', async () => {
  const { run, calls, timers } = ambientPage();
  run("crAmbientAionWakeWord='蟒蛇同学'");
  await run("crAmbientHandleTranscript('蟒蛇同学')");
  assert.ok(run('crAmbientWakePendingUntil') > 0);
  await run("crAmbientHandleTranscript('我今天遇到一件超离谱的事')");
  await run("crAmbientHandleTranscript('然后他又把咖啡洒了')");
  assert.equal(calls.length, 0);
  await timers.at(-1)();
  assert.equal(calls.length, 1);
  assert.equal(calls[0].forced, true);
  assert.equal(calls[0].targetSpeaker, 'aion');
  assert.equal(calls[0].triggerKind, 'dedicated_wake');
  assert.match(calls[0].text, /超离谱的事 然后他又把咖啡洒了/);

  await run("crAmbientHandleTranscript('蟒蛇同学，等等')");
  await run("crAmbientHandleTranscript('再见')");
  assert.equal(run('crAmbientWakeFragments.length'), 0);
  assert.equal(run('crAmbientWakePendingUntil'), 0);
});

test('followup window defaults off for single-turn wake and still works when enabled', async () => {
  const { run, calls, timers, advance } = ambientPage();
  assert.equal(run('crAmbientFollowupSec'), 0);
  run("crAmbientPendingFollowup={room:'group',target:'connor',armedAt:Date.now(),replyDone:true}");
  assert.equal(run('crAmbientActivateFollowupIfReady()'), false);
  await run("crAmbientHandleTranscript('碎碎念和叮叮当当')");
  assert.equal(calls.length, 0);
  assert.equal(run('crAmbientGetTimeline().events().at(-1).text'), '碎碎念和叮叮当当');

  run("crAmbientFollowupSec=15; crAmbientPendingFollowup={room:'group',target:'connor',armedAt:Date.now(),replyDone:true}");
  assert.equal(run('crAmbientActivateFollowupIfReady()'), true);
  assert.equal(run('crAmbientFollowupTarget'), 'connor');
  await run("crAmbientHandleTranscript('那你觉得明天去不去')");
  await timers.at(-1)();
  assert.equal(calls[0].forced, true);
  assert.equal(calls[0].targetSpeaker, 'connor');
  assert.equal(calls[0].triggerKind, 'followup');

  run("crAmbientPendingFollowup={room:'group',target:'aion',armedAt:Date.now(),replyDone:true}");
  run('crAmbientActivateFollowupIfReady()');
  advance(16000);
  await run("crAmbientHandleTranscript('普通聊天')");
  assert.equal(calls.length, 1);
});

test('wake_only suppresses sentinel, skips non-wake transcript storage, and sends empty events', async () => {
  const { run, load, context, calls, advance, timers } = ambientPage();
  run("crAmbientMode='wake_only'; crAmbientAionWakeWord='蟒蛇同学'; crAmbientMinChars=40; crAmbientIntervalSec=20");
  advance(1000);
  await run("crAmbientHandleTranscript('短剧台词碎碎念别理我')");
  assert.equal(run('crAmbientGetTimeline().events().length'), 0);
  advance(30000);
  await run('crAmbientMaybeEvaluate()');
  assert.equal(calls.length, 0);

  const bodies = [];
  Object.assign(context, {
    API: '/api/chatroom', chatroomModel: 'a', chatroomConnorModel: 'b',
    crTtsEnabled: false, crTtsAionVoice: '', crTtsConnorVoice: '',
    crAmbientSourceInfo: () => ({ source: 'test', label: 'test' }),
    fetch: async (_, options) => {
      bodies.push(JSON.parse(options.body));
      return { json: async () => ({ triggered: false }) };
    },
  });
  load('crAmbientEvaluate');
  await run("crAmbientHandleTranscript('蟒蛇同学，帮我看看这个')");
  await timers.at(-1)();
  assert.equal(bodies.length, 1);
  assert.equal(bodies[0].forced, true);
  assert.deepEqual(bodies[0].events, []);

  run("crAmbientMode='party'; crAmbientMinChars=80; crAmbientIntervalSec=120; crAmbientLastCheckAt=Date.now()-15000");
  run("crAmbientLastSpeechEndAt=Date.now()-3000");
  run("crAmbientRecordEvent({kind:'speech',start:Date.now()-4000,end:Date.now()-3000,text:'哈哈哈刚刚那只猫居然直接把桌上的水杯推下去摔碎啦太好笑了真的离谱啊大家都在笑死了呢而且它还一脸无辜地盯着我看呢'})");
  await run('crAmbientMaybeEvaluate()');
  assert.equal(bodies.length, 2);
  assert.equal(bodies[1].forced, false);
});

test('confirm chime plays only when forced wake succeeds', async () => {
  const { run, load, context } = ambientPage();
  let chimes = 0;
  let nextResp = { triggered: true, speaker: 'aion' };
  Object.assign(context, {
    API: '/api/chatroom', chatroomModel: 'a', chatroomConnorModel: 'b',
    crTtsEnabled: false, crTtsAionVoice: '', crTtsConnorVoice: '',
    crAmbientSourceInfo: () => ({ source: 'test', label: 'test' }),
    crAmbientPlayConfirmChime: () => { chimes++; },
    fetch: async () => ({ json: async () => nextResp }),
  });
  load('crAmbientEvaluate');
  await run("crAmbientEvaluate('你好', true, { targetSpeaker: 'aion', triggerKind: 'dedicated_wake' })");
  assert.equal(chimes, 1);
  await run("crAmbientEvaluate('你好', false)");
  assert.equal(chimes, 1);
  nextResp = { triggered: false, skipped: 'cooldown' };
  await run("crAmbientEvaluate('你好', true)");
  assert.equal(chimes, 1);
});

test('TTS preserves history, discards late ASR and waits through playback gaps', async () => {
  const { run, context, timers, calls } = ambientPage();
  run("crAmbientRecordEvent({kind:'cough',start:999000,end:999500})");
  let finish;
  context.clip = { size: 1000 };
  context.crAmbientTranscribe = () => new Promise(resolve => { finish = resolve; });
  const pending = run('crAmbientHandleBlob(clip, 1, 999000, 1000000)');
  run('crAmbientPauseForTts()');
  finish('这是扬声器回声');
  await pending;
  assert.equal(run('crAmbientGetTimeline().events().length'), 1);
  run("_ttsEngine.playOrder=['unfinished-message']; crAmbientResumeAfterTts()");
  assert.equal(timers.length, 0);
  run('_ttsEngine.playOrder=[]; crReplayActive=true; crAmbientResumeAfterTts()');
  assert.equal(timers.length, 0);
  run('crReplayActive=false');
  run('_ttsEngine.playOrder=[]; crAmbientResumeAfterTts()');
  assert.equal(timers.length, 1);
  // A new message starts while the tail-delay timer is pending.
  run('_ttsEngine.playing=true');
  await timers[0]();
  assert.equal(calls.length, 0);
  assert.equal(run('crAmbientPausedForTts'), true);
  run('_ttsEngine.playing=false; crAmbientResumeAfterTts()');
  await timers[1]();
  assert.deepEqual(calls, ['resume']);
});

test('stopping cloud transcription aborts the request without a retry', async () => {
  const source = fs.readFileSync(`${__dirname}/static/chatroom.js`, 'utf8').replace(/\r\n/g, '\n');
  const start = source.indexOf('async function crAmbientTranscribe(');
  let calls = 0, signal;
  const context = vm.createContext({ console, FormData, window: {},
    fetch: (_, options) => {
      calls++;
      signal = options.signal;
      return new Promise((resolve, reject) => signal?.addEventListener('abort', () => reject(signal.reason)));
    }
  });
  vm.runInContext(source.slice(start, source.indexOf('\nfunction crAmbientNormalizePhrase', start)), context);
  context.clip = new Blob(['audio'], { type: 'audio/wav' });
  context.controller = new AbortController();
  const pending = vm.runInContext('crAmbientTranscribe(clip, controller.signal)', context);
  assert.ok(signal, 'ASR fetch must receive the cancellation signal');
  context.controller.abort();
  await assert.rejects(pending, /abort/i);
  assert.equal(calls, 1);
});

test('a wake word heard while the sentinel is pending is dispatched afterwards', async () => {
  const { run, load, context, timers } = ambientPage();
  const requests = [];
  let resolveFirst;
  Object.assign(context, { API: '/api/chatroom', chatroomModel: 'a', chatroomConnorModel: 'b',
    crTtsEnabled: false, crTtsAionVoice: '', crTtsConnorVoice: '',
    crAmbientSourceInfo: () => ({ source: 'test', label: 'test' }),
    fetch: async (_, options) => {
      requests.push(JSON.parse(options.body));
      if (requests.length === 1) await new Promise(resolve => { resolveFirst = resolve; });
      return { json: async () => ({ triggered: false }) };
    }
  });
  load('crAmbientEvaluate');
  const ordinary = run("crAmbientEvaluate('', false)");
  await run("crAmbientHandleTranscript('老公，盐放多了怎么办')");
  await timers.at(-1)();
  resolveFirst();
  await ordinary;
  assert.deepEqual(requests.map(r => r.forced), [false, true]);
  assert.match(requests[1].transcript, /盐放多了/);
});

test('a transcript finishing after switching rooms does not enter the new timeline', async () => {
  const { run, context } = ambientPage();
  let finish;
  context.clip = { size: 1000 };
  context.crAmbientTranscribe = () => new Promise(resolve => { finish = resolve; });
  const pending = run('crAmbientHandleBlob(clip, 1, 999000, 1000000)');
  run("currentRoom={id:'other',type:'group'}");
  finish('之前房间的话');
  await pending;
  assert.equal(run('crAmbientGetTimeline().events().length'), 0);
});

test('standalone fillers do not enter history or consume a wake; meaningful speech stays', async () => {
  const { run, calls, advance, timers } = ambientPage();
  for (const text of ['嗯', '哦。', '嗯，哦……', '呃…啊？']) {
    await run(`crAmbientHandleTranscript(${JSON.stringify(text)})`);
  }
  advance(21000);
  await run('crAmbientMaybeEvaluate()');
  assert.equal(run('crAmbientGetTimeline().events().length'), 0);
  assert.equal(calls.length, 0);
  await run("crAmbientHandleTranscript('老公')");
  const wakeUntil = run('crAmbientWakePendingUntil');
  await run("crAmbientHandleTranscript('嗯嗯')");
  assert.equal(run('crAmbientWakePendingUntil'), wakeUntil);
  await run("crAmbientHandleTranscript('嗯，盐放多了')");
  await timers.at(-1)();
  assert.equal(calls[0].forced, true);
  assert.equal(run('crAmbientGetTimeline().events().at(-1).text'), '嗯，盐放多了');
  // Even a filler can be an explicitly configured control word.
  run("crAmbientWakeWord='嗯'");
  await run("crAmbientHandleTranscript('嗯')");
  assert.ok(run('crAmbientWakePendingUntil') > 0);
});

const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

async function main() {
  const requests = [];
  let completeStop;
  const context = {
    window: {}, AbortController, setTimeout, clearTimeout,
    fetch: async (url, options) => {
      requests.push({ url, options });
      if (url.includes('/abort?')) return new Promise(resolve => { completeStop = () => resolve({ ok: true, json: async () => ({ ok: true, stopped: true, messages: [], message_ids: [] }) }); });
      return { ok: true, json: async () => ({ active: false }) };
    },
  };
  vm.createContext(context);
  vm.runInContext(fs.readFileSync(`${__dirname}/static/generation-control.js`, 'utf8'), context);
  const Controller = context.window.ChatGenerationControl;
  const preparation = [];
  const progress = new Controller({ surface: 'private', baseUrl: id => `/rooms/${id}`,
    onPreparing: (sender, generation) => preparation.push([sender, generation.id]) });
  const preparing = progress.begin('progress');
  await progress.fetch(preparing, '/send', { method: 'POST' });
  assert.equal(preparation.at(-1)?.[0], '', 'preparation must appear before model start');
  progress.accepts({ type: 'preparing', sender: 'connor', generation_id: preparing.id }, preparing);
  assert.equal(preparation.at(-1)[0], 'connor');
  progress.accepts({ type: 'start', id: 'reply', generation_id: preparing.id }, preparing);
  assert.equal(preparation.at(-1)[0], null, 'real start removes preparation');
  const savedFetch = context.fetch;
  context.fetch = async () => { throw new Error('offline'); };
  await assert.rejects(progress.fetch(preparing, '/send', {}), /offline/);
  assert.equal(preparation.at(-1)[0], null, 'HTTP failure removes preparation');
  context.fetch = savedFetch;
  requests.length = 0;
  let stopped = 0, finished = 0;
  const control = new Controller({ surface: 'chatroom', baseUrl: id => `/rooms/${id}`, onStop: () => stopped++, onFinish: () => finished++ });
  const old = control.begin('old-room');
  await control.fetch(old, '/send', { method: 'POST' });
  assert.equal(requests[0].options.headers['X-Generation-Id'], old.id);
  assert.equal(requests[0].options.headers['X-Generation-Target'], 'old-room');
  const stopping = control.stop();
  assert.equal(stopped, 1);
  assert.equal(old.controller.signal.aborted, true);
  assert.equal(control.accepts({ generation_id: old.id, type: 'tts_chunk' }), false);
  assert.equal(control.accepts({ type: 'chunk' }, old), false);
  const next = control.begin('new-room');
  completeStop();
  await stopping;
  assert.equal(control.active, next);
  assert.equal(next.controller.signal.aborted, false);
  assert.equal(finished, 0);
  assert.match(requests[1].url, /^\/rooms\/old-room\/abort\?generation_id=/);
  await control.finish(old);
  assert.equal(control.active, next);
  await control.finish(next);
  assert.equal(control.active, null);
  assert.equal(finished, 1);

  const retry = control.begin('retry-room');
  context.fetch = async () => { throw new Error('offline'); };
  await control.stop();
  assert.equal(control.retryStop, retry);
  assert.equal(finished, 1, 'network failure must not claim backend completion');

  // 1. remoteFinish aborts stalled fetch/SSE, clears active & matching retryStop
  let remoteFinishes = 0;
  let finishes = 0;
  const weak = new Controller({
    surface: 'chatroom',
    baseUrl: id => `/rooms/${id}`,
    onRemoteFinish: () => remoteFinishes++,
    onFinish: () => finishes++,
  });
  const stalled = weak.begin('weak-room');
  weak.remoteFinish({ surface: 'chatroom', generation_id: stalled.id, message_ids: ['m1'] });
  assert.equal(stalled.completed, true);
  assert.equal(stalled.controller.signal.aborted, true);
  assert.equal(weak.active, null);
  assert.equal(remoteFinishes, 1);
  assert.equal(finishes, 1);
  assert.ok(stalled.messageIds.has('m1'));

  // 2. reconcileActive detects active: false and closes stalled generation
  context.fetch = async (url) => {
    if (url.includes('/generation-status?')) {
      return { ok: true, json: async () => ({ active: false, message_ids: ['m2'] }) };
    }
    return { ok: true, json: async () => ({ ok: true, stopped: true, messages: [], message_ids: [] }) };
  };
  const stalledByNet = weak.begin('weak-room');
  const reconciled = await weak.reconcileActive({ force: true });
  assert.equal(reconciled, true);
  assert.equal(weak.active, null);
  assert.equal(stalledByNet.completed, true);
  assert.equal(stalledByNet.controller.signal.aborted, true);
  assert.ok(stalledByNet.messageIds.has('m2'));

  // 3. finish() recovers automatically after transient status error instead of locking permanently
  let statusAttempts = 0;
  let finishErrors = 0;
  const recovering = new Controller({
    surface: 'private',
    baseUrl: id => `/convs/${id}`,
    onFinish: () => finishes++,
    onError: () => finishErrors++,
  });
  context.fetch = async () => {
    statusAttempts++;
    if (statusAttempts === 1) throw new Error('temporary network drop');
    return { ok: true, json: async () => ({ active: false, message_ids: [] }) };
  };
  const genRecover = recovering.begin('conv-1');
  genRecover.errorDelay = 20;
  const beforeFinishes = finishes;
  await recovering.finish(genRecover);
  assert.equal(finishErrors, 1);
  assert.equal(recovering.active, genRecover);
  await new Promise(resolve => setTimeout(resolve, 60));
  assert.equal(recovering.active, null, 'finish retry should unlock active after network returns');
  assert.equal(finishes, beforeFinishes + 1);

  // 4. stop() failure sets retryStop, allows starting next generation, and reconciles retryStop in background
  context.fetch = async () => { throw new Error('offline'); };
  const stoppedOffline = recovering.begin('conv-2');
  await recovering.stop();
  assert.equal(recovering.retryStop, stoppedOffline);
  const nextWhileOffline = recovering.begin('conv-2');
  assert.equal(recovering.active, nextWhileOffline);
  context.fetch = async (url) => {
    if (url.includes('/abort?')) {
      return { ok: true, json: async () => ({ ok: true, stopped: true, messages: [], message_ids: [] }) };
    }
    return { ok: true, json: async () => ({ active: true, message_ids: [] }) };
  };
  await recovering.reconcileActive({ force: true });
  await new Promise(resolve => setTimeout(resolve, 20));
  assert.equal(recovering.retryStop, null, 'retryStop should clear when network recovers');

  // 5. readChunk rejects with SSE_STALL_TIMEOUT on stalled stream
  const neverReader = { read: () => new Promise(() => {}) };
  await assert.rejects(
    Controller.readChunk(neverReader, 20),
    err => err && err.code === 'SSE_STALL_TIMEOUT'
  );

  console.log('generation control: cancellation, late events, new-send isolation, weak-network recovery and retry passed');
}

main().catch(error => { console.error(error); process.exitCode = 1; });

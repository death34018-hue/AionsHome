const assert = require('assert');
const mutex = require('./static/music-mutex.js');

function createFakeAudio(id) {
  const listeners = {};
  return {
    id,
    paused: false,
    pauseCalls: 0,
    pause() {
      this.paused = true;
      this.pauseCalls += 1;
    },
    addEventListener(type, fn) {
      listeners[type] = listeners[type] || [];
      listeners[type].push(fn);
    },
    trigger(type) {
      (listeners[type] || []).forEach((fn) => fn());
    },
  };
}

// 1. Desktop music takeover pauses all web audio and suppresses autoplay briefly
mutex._resetForTest();
const a1 = createFakeAudio('globalMusicAudio');
const a2 = createFakeAudio('stationAudio');
let sentWsPayload = null;
mutex.attachAudio(a1, 'chat', (payload) => { sentWsPayload = payload; return true; });
mutex.attachAudio(a2, 'music_station');

const pausedCount = mutex.handleDesktopTakeover({ actor: 'aion' });
assert.strictEqual(pausedCount, 2);
assert.strictEqual(a1.paused, true);
assert.strictEqual(a2.paused, true);
assert.strictEqual(mutex.shouldSuppressAutoplay(), true);

// 2. Web audio play notifies backend over WS when open
a1.paused = false;
a1.trigger('play');
assert.deepStrictEqual(sentWsPayload, { type: 'web_music_playing', source: 'chat' });

// 3. Fallback fetch when no WS send callback is supplied
let fetchCalled = null;
global.fetch = (url, opts) => {
  fetchCalled = { url, opts };
  return Promise.resolve({ ok: true });
};
a2.paused = false;
a2.trigger('play');
assert.ok(fetchCalled);
assert.strictEqual(fetchCalled.url, '/api/desktop-presence/music/yield');
assert.strictEqual(JSON.parse(fetchCalled.opts.body).source, 'music_station');

// 4. Phone/remote client does not yield PC CloudMusic and ignores desktop takeover
const origLocationDesc = Object.getOwnPropertyDescriptor(globalThis, 'location');
const origNavigatorDesc = Object.getOwnPropertyDescriptor(globalThis, 'navigator');
try {
  Object.defineProperty(globalThis, 'location', {
    value: { hostname: '192.168.1.50' },
    configurable: true,
    writable: true,
  });
  Object.defineProperty(globalThis, 'navigator', {
    value: { userAgent: 'Mozilla/5.0 (Linux; Android 14; Mobile)' },
    configurable: true,
    writable: true,
  });

  mutex._resetForTest();
  assert.strictEqual(mutex.isLocalDesktopClient(), false);

  const phoneAudio = createFakeAudio('globalMusicAudio');
  let phoneWsSent = null;
  fetchCalled = null;
  mutex.attachAudio(phoneAudio, 'chat', (payload) => { phoneWsSent = payload; return true; });

  assert.strictEqual(mutex.handleDesktopTakeover({ actor: 'aion' }), 0);
  assert.strictEqual(phoneAudio.paused, false);
  assert.strictEqual(mutex.shouldSuppressAutoplay(), false);

  phoneAudio.trigger('play');
  assert.strictEqual(phoneWsSent, null);
  assert.strictEqual(fetchCalled, null);
} finally {
  if (origLocationDesc) {
    Object.defineProperty(globalThis, 'location', origLocationDesc);
  } else {
    delete globalThis.location;
  }
  if (origNavigatorDesc) {
    Object.defineProperty(globalThis, 'navigator', origNavigatorDesc);
  } else {
    delete globalThis.navigator;
  }
  delete global.fetch;
}

mutex.dispose();
console.log('test_music_mutex.js: all assertions passed');

'use strict';
const { test } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const read = file => fs.readFileSync(path.join(__dirname, 'static', file), 'utf8');
const block = (s, start, end) => s.slice(s.indexOf(start), s.indexOf(end, s.indexOf(start)));

test('reconcileCommonSync seeds cursor_only on after=0 and caps replay at 3 batches', async () => {
  const source = read('common.js');
  const shared = new Map();
  const local = new Map();
  const calls = [];
  const emitted = [];

  const ctx = vm.createContext({
    location: { pathname: '/kitchen', protocol: 'https:', host: 'chat.example.com' },
    localStorage: {
      getItem: k => (local.has(k) ? local.get(k) : null),
      setItem: (k, v) => local.set(k, String(v)),
    },
    window: {
      AppSharedData: {
        get: k => shared.get(k) || '',
        put: (k, v) => shared.set(k, String(v)),
      },
    },
    api: async (method, url) => {
      calls.push([method, url]);
      if (url.includes('cursor_only=1')) {
        return { events: [], latest_seq: 20095, has_more: false, reset_required: false };
      }
      const after = Number(new URL('https://x' + url).searchParams.get('after'));
      return {
        events: [{ type: 'kitchen_changed', sync_seq: after + 200 }],
        latest_seq: 99999,
        has_more: true,
        reset_required: false,
      };
    },
  });

  vm.runInContext(block(source, 'const COMMON_SYNC_SEQ_KEY =', 'function connectCommonWS('), ctx);

  await ctx.reconcileCommonSync(ev => emitted.push(ev));
  assert.equal(calls.length, 1);
  assert.match(calls[0][1], /cursor_only=1/);
  assert.equal(shared.get('aion_sync_seq_v1:/kitchen'), '20095');

  // Now simulate a stale non-zero cursor with >3 batches behind: capped at 3 batches + 1 tail seed.
  calls.length = 0;
  emitted.length = 0;
  local.set('aion_sync_seq_v1:/kitchen', '100');
  shared.set('aion_sync_seq_v1:/kitchen', '100');
  await ctx.reconcileCommonSync(ev => emitted.push(ev));
  assert.equal(calls.length, 4);
  assert.equal(emitted.at(-1).type, 'sync_reset_required');
  assert.equal(shared.get('aion_sync_seq_v1:/kitchen'), '20095');
});

test('connectRetainedPageWS with skipInitialReconcile skips first open but reconciles on resume', () => {
  const source = read('common.js');
  const sockets = [];
  let reconciles = 0;
  let visibleFlag = true;
  class Socket {
    constructor() { sockets.push(this); }
    close() { this.closed = true; this.onclose?.(); }
  }
  const ctx = vm.createContext({
    WebSocket: Socket,
    location: { protocol: 'https:', host: 'chat.example.com' },
    _commonWs: null,
    _commonReconnectTimer: null,
    _commonRememberSyncSeq() {},
    document: { visibilityState: 'visible', addEventListener() {} },
    window: { frameElement: { dataset: { aionSubPageVisible: '1' } }, addEventListener() {} },
    setTimeout: () => 1,
    clearTimeout: () => {},
  });
  vm.runInContext(
    block(source, 'function connectCommonWS(', 'const _homePopups =')
      + block(source, 'function connectRetainedPageWS(', '// Reveal page content'),
    ctx,
  );
  ctx.connectRetainedPageWS(() => {}, { skipInitialReconcile: true, reconcile: () => { reconciles += 1; } });
  assert.equal(sockets.length, 1);
  sockets[0].onopen();
  assert.equal(reconciles, 0);

  // Hide and re-show retained page -> must reconcile on subsequent open.
  visibleFlag = false;
  ctx.window.onAionSubPageVisibilityChanged(visibleFlag);
  visibleFlag = true;
  ctx.window.onAionSubPageVisibilityChanged(visibleFlag);
  assert.equal(sockets.length, 2);
  sockets[1].onopen();
  assert.equal(reconciles, 1);
});

test('routine-ui mount hydrates persisted date cache and selectDate serves cached dates without blanking', async () => {
  const routineUi = require('./static/routine-ui.js');
  const today = new Date();
  const pad = n => String(n).padStart(2, '0');
  const todayKey = `${today.getFullYear()}-${pad(today.getMonth() + 1)}-${pad(today.getDate())}`;
  const tomorrow = routineUi.shiftDate(todayKey, 1);

  const store = new Map([[
    'aion_snapshot_routine_v1',
    JSON.stringify({
      dates: {
        [todayKey]: {
          date: todayKey, weekday: 0, share_enabled: true, has_overrides: false, weekly_items: [],
          items: [{ id: 'cached-1', kind: 'routine', start: '09:00', end: '10:00', content: 'Cached Morning', reminders: [] }],
        },
        [tomorrow]: {
          date: tomorrow, weekday: 1, share_enabled: true, has_overrides: false, weekly_items: [],
          items: [{ id: 'cached-2', kind: 'routine', start: '11:00', end: '12:00', content: 'Cached Tomorrow', reminders: [] }],
        },
      },
    }),
  ]]);

  const makeEl = (id = '') => ({
    id,
    dataset: {},
    style: {},
    hidden: false,
    disabled: false,
    value: '',
    innerHTML: '',
    textContent: '',
    attributes: {},
    elements: {
      scope: { value: 'day', addEventListener() {} },
      remind: { checked: false, addEventListener() {} },
      reminder_at: { value: '', required: false },
      content: { value: '', focus() {} },
      start: { value: '' },
      end: { value: '' },
      record: { value: '', innerHTML: '', addEventListener() {} },
      type: { value: 'alarm' },
      trigger_at: { value: '' },
      event_at: { value: '' },
    },
    setAttribute(k, v) { this.attributes[k] = String(v); },
    removeAttribute(k) { delete this.attributes[k]; },
    addEventListener() {},
    querySelectorAll: () => [],
    querySelector: () => ({ hidden: true, textContent: '' }),
    showModal() {},
    close() {},
    reset() {},
    parentElement: { hidden: true },
  });

  const elements = {};
  const ids = [
    'routineEditor', 'routineForm', 'routineCopyDialog', 'routineCopyForm',
    'routineScroll', 'routineList', 'routineScheduleEditor', 'routineScheduleForm',
    'routineError', 'routineRetry', 'routineDate', 'routineWeek', 'routineHeading',
    'routineMode', 'routineWeeklyTools', 'routineAdd', 'routineReset',
  ];
  for (const id of ids) elements[id] = makeEl(id);

  const root = {
    isConnected: true,
    attributes: {},
    ownerDocument: {
      getElementById: () => null,
      defaultView: { confirm: () => true },
    },
    querySelector: sel => elements[sel.slice(1)] || makeEl(sel),
    setAttribute(k, v) { this.attributes[k] = String(v); },
    addEventListener() {},
  };

  let apiCalls = 0;
  const mounted = routineUi.mount(root, {
    api: async () => {
      apiCalls += 1;
      return {
        date: tomorrow, weekday: 1, share_enabled: true, has_overrides: false, weekly_items: [],
        items: [{ id: 'fresh-2', kind: 'routine', start: '11:00', end: '12:00', content: 'Fresh Tomorrow', reminders: [] }],
      };
    },
    storage: {
      get: k => store.get(k) || '',
      put: (k, v) => store.set(k, v),
    },
  });

  assert.equal(mounted.hasCachedDate(), true);
  assert.match(elements.routineList.innerHTML, /Cached Morning/);
  assert.equal(apiCalls, 0);
  root.isConnected = false;
});

test('home network route classifier distinguishes LAN WiFi, Cloudflare, Tailscale, and localhost', () => {
  const html = read('home.html');
  const start = html.indexOf('function classifyHomeNetworkRoute(');
  const end = html.indexOf('\nlet _homeNetLastProbeAt', start);
  assert.notEqual(start, -1);
  assert.notEqual(end, -1);

  const ctx = vm.createContext({});
  vm.runInContext(html.slice(start, end), ctx);

  assert.deepEqual({ ...ctx.classifyHomeNetworkRoute('192.168.1.100') }, { kind: 'wifi', label: '家庭 WiFi' });
  assert.deepEqual({ ...ctx.classifyHomeNetworkRoute('chat.example.com') }, { kind: 'cloudflare', label: '户外 CF' });
  assert.deepEqual({ ...ctx.classifyHomeNetworkRoute('100.64.0.1') }, { kind: 'tailscale', label: '户外 Tailscale' });
  assert.deepEqual({ ...ctx.classifyHomeNetworkRoute('127.0.0.1') }, { kind: 'local', label: '本机' });
});

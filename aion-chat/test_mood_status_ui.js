const assert = require('assert');
const mood = require('./static/mood-status.js');

// Pure formatting helpers
assert.strictEqual(mood.formatRemaining(1000 + 30 * 60, 1000), '30m');
assert.strictEqual(mood.formatRemaining(1000 + 6 * 3600, 1000), '6h');
assert.strictEqual(mood.formatRemaining(1000 + 26 * 3600, 1000), '1d2h');
assert.strictEqual(mood.formatRemaining(999, 1000), '');

assert.strictEqual(
  mood.formatStatusLine({ mood_label: '心情不好', text: '有点累' }),
  '心情不好 · 有点累'
);
assert.strictEqual(mood.formatStatusLine({ mood_label: '求抱抱', text: '' }), '求抱抱');
assert.strictEqual(mood.formatStatusLine({ mood_label: '', text: '想静静' }), '想静静');

assert.strictEqual(mood.normalizeHoursInput('8', 12), 8);
assert.strictEqual(mood.normalizeHoursInput('0.1', 12), 12);
assert.strictEqual(mood.normalizeHoursInput('999', 12), 12);

// Lightweight DOM test for controller rendering & expiration
class FakeClassList {
  constructor() { this.set = new Set(); }
  add(...names) { names.forEach(n => this.set.add(n)); }
  remove(...names) { names.forEach(n => this.set.delete(n)); }
  toggle(name, force) {
    const next = force === undefined ? !this.set.has(name) : Boolean(force);
    if (next) this.set.add(name); else this.set.delete(name);
    return next;
  }
  contains(name) { return this.set.has(name); }
}

class FakeElement {
  constructor(tag) {
    this.tagName = tag.toUpperCase();
    this.children = [];
    this.dataset = {};
    this.attributes = {};
    this.listeners = {};
    this.classList = new FakeClassList();
    this.textContent = '';
    this.value = '';
    this.hidden = false;
    this.disabled = false;
    this.id = '';
  }
  set className(val) {
    this.classList = new FakeClassList();
    String(val || '').split(/\s+/).filter(Boolean).forEach(c => this.classList.add(c));
  }
  get className() { return Array.from(this.classList.set).join(' '); }
  setAttribute(k, v) { this.attributes[k] = String(v); }
  appendChild(el) { this.children.push(el); return el; }
  append(...els) { els.forEach(el => this.children.push(el)); }
  replaceChildren(...els) { this.children = [...els]; }
  addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
  click() { (this.listeners.click || []).forEach(fn => fn({ target: this })); }
}

const mount = new FakeElement('div');
const overlay = new FakeElement('div');
const fakeDoc = {
  getElementById(id) {
    if (id === 'moodStatusMount') return mount;
    if (id === 'moodModalOverlay') return overlay;
    return null;
  },
  createElement(tag) { return new FakeElement(tag); },
  addEventListener() {},
};

let savedPayload = null;
const fakeFetch = async (url, init = {}) => {
  if (init.method === 'POST') {
    savedPayload = JSON.parse(init.body);
    return {
      ok: true,
      async json() {
        return {
          active: {
            id: 'mood_1',
            ...savedPayload,
            created_at: 1000,
            expires_at: 1000 + savedPayload.duration_hours * 3600,
            cleared_at: null,
          },
          history: [{
            id: 'mood_1',
            ...savedPayload,
            created_at: 1000,
            expires_at: 1000 + savedPayload.duration_hours * 3600,
            cleared_at: null,
          }],
          default_duration_hours: savedPayload.duration_hours,
          history_limit: 20,
        };
      },
    };
  }
  return { ok: true, async json() { return { active: null, history: [], default_duration_hours: 12, history_limit: 20 }; } };
};

const toasts = [];
const ctrl = mood.createMoodStatusController({
  document: fakeDoc,
  fetch: fakeFetch,
  onToast: (msg) => toasts.push(msg),
});

assert.ok(ctrl, 'controller should initialize');
const pill = mount.children[0];
assert.strictEqual(pill.classList.contains('is-empty'), true);

// Apply active snapshot and verify rendered text & expiration
ctrl.applySnapshot({
  active: {
    id: 'mood_1',
    emoji: '🌧️',
    mood_label: '心情不好',
    text: '想歇一会儿',
    duration_hours: 12,
    created_at: 1000,
    expires_at: 1000 + 12 * 3600,
    cleared_at: null,
  },
  history: [],
  default_duration_hours: 12,
  history_limit: 20,
});
ctrl.renderPill(1000 + 3600);
assert.strictEqual(pill.classList.contains('is-empty'), false);
assert.strictEqual(pill.children[0].textContent, '🌧️');
assert.strictEqual(pill.children[1].textContent, '心情不好 · 想歇一会儿');
assert.strictEqual(pill.children[2].textContent, '11h');

// After expiration, pill automatically returns to empty state
ctrl.renderPill(1000 + 12 * 3600 + 10);
assert.strictEqual(pill.classList.contains('is-empty'), true);

console.log('test_mood_status_ui.js passed');

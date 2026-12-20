const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function makeElement(tag = 'div') {
  const attrs = {};
  let _innerHTML = '';
  const el = {
    tagName: tag.toUpperCase(),
    id: '',
    className: '',
    get innerHTML() { return _innerHTML; },
    set innerHTML(v) {
      _innerHTML = String(v ?? '');
      if (!_innerHTML) this.children = [];
    },
    textContent: '',
    style: {},
    dataset: {},
    children: [],
    classList: {
      set: new Set(),
      add(c) { this.set.add(c); },
      remove(c) { this.set.delete(c); },
      contains(c) { return this.set.has(c); },
    },
    appendChild(child) {
      this.children.push(child);
      return child;
    },
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return attrs[k] ?? null; },
    addEventListener() {},
    querySelector(sel) {
      if (sel === '.agy-surprise-modal') return el._modal || (el._modal = makeElement('div'));
      if (sel === '#agySurpriseModalBody') return el._body || (el._body = makeElement('div'));
      if (sel === '#agySurpriseModalFooter') return el._footer || (el._footer = makeElement('div'));
      if (sel === '#agySurpriseModalBadge') return el._badge || (el._badge = makeElement('span'));
      if (sel === '#agySurpriseBackBtn') return el._back || (el._back = makeElement('button'));
      if (sel === '#agySurpriseNewWinBtn') return el._newwin || (el._newwin = makeElement('button'));
      if (sel === '.agy-surprise-modal-img') {
        const m = el._body?.innerHTML?.match(/class="agy-surprise-modal-img"[^>]*src="([^"]+)"/);
        if (!m) return null;
        return el._img || (el._img = makeElement('img'));
      }
      return null;
    },
    querySelectorAll() { return []; },
    closest() { return null; },
  };
  return el;
}

const byId = {};
const storageMap = new Map();
const viewerCalls = [];
const openedExternal = [];

const context = {
  window: {
    location: { origin: 'https://home.local' },
    localStorage: {
      getItem(k) { return storageMap.has(k) ? storageMap.get(k) : null; },
      setItem(k, v) { storageMap.set(k, String(v)); },
    },
    open(url) { openedExternal.push(url); },
    AionImageViewer: {
      open(urls, idx) { viewerCalls.push({ urls, idx }); },
    },
  },
  document: {
    body: makeElement('body'),
    getElementById(id) { return byId[id] || null; },
    createElement(tag) {
      const el = makeElement(tag);
      return new Proxy(el, {
        set(target, prop, val) {
          target[prop] = val;
          if (prop === 'id' && val) byId[val] = target;
          return true;
        },
      });
    },
    querySelectorAll() { return []; },
    addEventListener() {},
  },
  URL,
};
context.window.document = context.document;

vm.runInNewContext(fs.readFileSync('static/agy-surprise-card.js', 'utf8'), context);
const Cards = context.window.AgySurpriseCards;
assert.ok(Cards, 'AgySurpriseCards should be exposed');

// 1) Sealed card renders pure HTML without preloading any media
const imageCardHtml = Cards.render({
  type: 'agy_surprise_card',
  task_id: 'agy_comic_1',
  actor: 'aion',
  actor_name: 'Aion',
  title: '<script>alert(1)</script> 四格漫',
  summary: '吐槽小麻雀',
  preview_image: '/uploads/agy-handoff/comic_r1.jpg',
  open_url: '/surprises/2026-12-18_comic/comic.jpg',
  open_kind: 'image',
});

assert.ok(imageCardHtml.includes('class="agy-surprise-card"'));
assert.ok(imageCardHtml.includes('未拆封'));
assert.ok(imageCardHtml.includes('来自 Aion'));
assert.ok(imageCardHtml.includes('&lt;script&gt;alert(1)&lt;/script&gt;'));
assert.ok(!/<img|<video|<audio|<iframe/i.test(imageCardHtml), 'Unopened card must not preload media tags');
assert.ok(!imageCardHtml.includes('/uploads/agy-handoff/comic_r1.jpg'), 'Preview image URL must not appear in sealed HTML');

// 2) Opening image card marks opened, loads thumbnail, and exposes zoom/save original action
Cards.openModal('agy_comic_1');
assert.equal(Cards.isOpened('agy_comic_1'), true);
const overlay = byId.agySurpriseModalOverlay;
assert.ok(overlay.classList.contains('show'));
const bodyHtml = overlay._body.innerHTML;
assert.ok(bodyHtml.includes('/api/chat-media/thumbnail?src=%2Fuploads%2Fagy-handoff%2Fcomic_r1.jpg'));
assert.ok(bodyHtml.includes('data-original-src="/surprises/2026-12-18_comic/comic.jpg"'));
assert.equal(overlay._footer.children.length, 1);
overlay._footer.children[0].onclick();
assert.equal(viewerCalls.length, 1);
assert.deepEqual(Array.from(viewerCalls[0].urls), ['/surprises/2026-12-18_comic/comic.jpg']);

// Re-rendering the same task now shows opened state
const rerendered = Cards.render({
  type: 'agy_surprise_card',
  task_id: 'agy_comic_1',
  actor: 'aion',
  actor_name: 'Aion',
  title: '四格漫',
  open_kind: 'image',
});
assert.ok(rerendered.includes('is-opened'));
assert.ok(rerendered.includes('已拆开'));

// 3) Interactive HTML card switches into iframe mode and clears iframe on close
Cards.render({
  type: 'agy_surprise_card',
  task_id: 'agy_html_1',
  actor: 'connor',
  actor_name: 'Connor',
  title: '互动网页',
  summary: '小挂件',
  open_url: '/surprises/2026-12-18_game/index.html',
  open_kind: 'html',
});
Cards.openModal('agy_html_1');
assert.equal(overlay._footer.children[0].textContent, '打开互动网页');
overlay._footer.children[0].onclick();
assert.ok(overlay._modal.classList.contains('is-iframe-mode'));
assert.ok(overlay._body.innerHTML.includes('<iframe'));
assert.ok(overlay._body.innerHTML.includes('src="/surprises/2026-12-18_game/index.html"'));

Cards.closeModal();
assert.equal(overlay.classList.contains('show'), false);
assert.equal(overlay._modal.classList.contains('is-iframe-mode'), false);
assert.equal(overlay._body.innerHTML, '');

// 4) Unsafe URLs are ignored
Cards.render({
  type: 'agy_surprise_card',
  task_id: 'agy_bad_1',
  actor: 'aion',
  actor_name: 'Aion',
  title: '恶意URL',
  preview_image: '/uploads/../secret.jpg',
  open_url: 'javascript:alert(1)',
  open_kind: 'external',
});
Cards.openModal('agy_bad_1');
assert.ok(!overlay._body.innerHTML.includes('javascript:'));
assert.ok(!overlay._body.innerHTML.includes('secret.jpg'));
assert.equal(overlay._footer.children.length, 0);

console.log('test_agy_surprise_card_ui.js passed');

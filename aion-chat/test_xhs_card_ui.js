const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

function makeElement(tag = 'div') {
  const attrs = {};
  const el = {
    tagName: tag.toUpperCase(),
    id: '',
    className: '',
    innerHTML: '',
    textContent: '',
    style: {},
    classList: {
      set: new Set(),
      add(c) { this.set.add(c); },
      remove(c) { this.set.delete(c); },
      contains(c) { return this.set.has(c); },
    },
    children: [],
    appendChild(child) { this.children.push(child); return child; },
    setAttribute(k, v) { attrs[k] = String(v); },
    getAttribute(k) { return attrs[k] || null; },
    addEventListener() {},
    querySelector(sel) {
      if (sel === '#xhsModalBody') return el._body || (el._body = makeElement('div'));
      if (sel === '#xhsModalOpenBtn') return el._btn || (el._btn = makeElement('button'));
      return null;
    },
    querySelectorAll() { return []; },
    closest() { return null; },
  };
  return el;
}

const byId = {};
const context = {
  window: { location: { origin: 'https://home.local' }, open: () => {} },
  document: {
    body: makeElement('body'),
    getElementById(id) { return byId[id] || null; },
    createElement(tag) {
      const el = makeElement(tag);
      const origSet = Object.getOwnPropertyDescriptor(el, 'id');
      return new Proxy(el, {
        set(target, prop, val) {
          target[prop] = val;
          if (prop === 'id' && val) byId[val] = el;
          return true;
        },
      });
    },
    addEventListener() {},
  },
  URL,
};
context.window.document = context.document;

vm.runInNewContext(fs.readFileSync('static/xhs-card.js', 'utf8'), context);
const XhsCards = context.window.XhsCards;

const rendered = XhsCards.render({
  type: 'xhs_note_card',
  note_id: '6b8888880000000000000001',
  url: 'https://www.xiaohongshu.com/explore/6b8888880000000000000001',
  title: '<script>alert(1)</script> 好玩的帖子',
  author: '<b>作者</b>',
  likes: '128',
  cover: '/uploads/xhs-cards/abc.jpg',
  images: ['/uploads/xhs-cards/abc.jpg', 'javascript:alert(2)'],
  excerpt: '摘录内容',
  desc: '正文详情',
  comments: [{ author: '路人', content: '<img src=x>', likes: '3' }],
  fetched: true,
});

assert.ok(rendered.includes('class="xhs-note-card"'));
assert.ok(rendered.includes('data-xhs-card-id="note_6b8888880000000000000001"'));
assert.ok(rendered.includes('&lt;script&gt;alert(1)&lt;/script&gt;'));
assert.ok(rendered.includes('/uploads/xhs-cards/abc.jpg'));
assert.ok(!rendered.includes('javascript:'));
assert.equal(XhsCards.render({ type: 'image', url: '/uploads/a.jpg' }), '');

const unsafeCover = XhsCards.render({
  type: 'xhs_note_card',
  note_id: '6b8888880000000000000002',
  url: 'javascript:alert(1)',
  title: '安全降级卡片',
  cover: 'javascript:alert(2)',
  fetched: false,
});
assert.ok(!unsafeCover.includes('javascript:'));
assert.ok(unsafeCover.includes('未完整抓取'));
assert.ok(unsafeCover.includes('xhs-card-placeholder'));

XhsCards.openModal('note_6b8888880000000000000001');
const overlay = byId.xhsCardModalOverlay;
assert.ok(overlay.classList.contains('show'));
const bodyHtml = overlay.querySelector('#xhsModalBody').innerHTML;
assert.ok(bodyHtml.includes('&lt;img src=x&gt;'));
assert.ok(!bodyHtml.includes('javascript:'));

console.log('xhs-card UI: escaping, safe urls, modal rendering and isolation OK');

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const context = { URL, window: { location: { href: 'https://chat.test/chat', origin: 'https://chat.test' } } };
vm.runInNewContext(fs.readFileSync(`${__dirname}/static/chat-image-preview.js`, 'utf8'), context);
const preview = context.window.ChatImagePreview;

test('local attachment previews are lazy thumbnails, with original URL retained', () => {
  const attrs = preview.attributes('/uploads/photo.jpg');
  assert.match(attrs, /src="\/api\/chat-media\/thumbnail\?src=/);
  assert.match(attrs, /data-original-src="\/uploads\/photo.jpg"/);
  assert.match(attrs, /loading="lazy"/);
  assert.equal(preview.original({ dataset: { originalSrc: '/uploads/photo.jpg' }, src: '/thumb' }), '/uploads/photo.jpg');
  assert.equal(preview.original({ src: '/original' }), '/original');
  assert.match(preview.attributes('/uploads/a" onload="alert(1).jpg'), /&quot;/);
});

test('local blob cache hit bypasses thumbnail endpoint while preserving data-original-src', () => {
  const cachedCtx = {
    URL,
    window: {
      location: { href: 'https://chat.test/chat', origin: 'https://chat.test' },
      ChatImageUpload: {
        getLocalUrl: path => (path === '/uploads/just-sent.jpg' ? 'blob:https://chat.test/local-123' : ''),
      },
    },
  };
  vm.runInNewContext(fs.readFileSync(`${__dirname}/static/chat-image-preview.js`, 'utf8'), cachedCtx);
  const cachedPreview = cachedCtx.window.ChatImagePreview;
  const hitAttrs = cachedPreview.attributes('/uploads/just-sent.jpg');
  assert.match(hitAttrs, /src="blob:https:\/\/chat\.test\/local-123"/);
  assert.match(hitAttrs, /data-original-src="\/uploads\/just-sent\.jpg"/);
  const missAttrs = cachedPreview.attributes('/uploads/older.jpg');
  assert.match(missAttrs, /src="\/api\/chat-media\/thumbnail\?src=/);
});

test('remote images and GIFs retain their source and still load lazily', () => {
  for (const url of ['https://other.test/a.jpg', '/uploads/moving.gif']) {
    assert.ok(preview.attributes(url).startsWith(`src="${url}"`));
    assert.match(preview.attributes(url), /loading="lazy"/);
  }
});

test('both chat click and long-press handlers use the original image', () => {
  for (const name of ['chat', 'chatroom']) {
    const source = fs.readFileSync(`${__dirname}/static/${name}.js`, 'utf8');
    const open = source.match(/function openImageFromElement\([^]*?\r?\n\}/)[0];
    const attrs = source.match(/function imageInteractionAttrs\([^]*?\r?\n\}/)[0];
    const calls = [];
    const ctx = { window: context.window, ChatImagePreview: preview, imageLongPressSuppressClickUntil: 0, openImageViewer: url => calls.push(url) };
    vm.runInNewContext(`${open}\n${attrs}`, ctx);
    ctx.openImageFromElement(null, { dataset: { originalSrc: '/uploads/original.jpg' }, src: '/thumbnail' });
    assert.deepEqual(calls, ['/uploads/original.jpg']);
    assert.match(ctx.imageInteractionAttrs(), /original\(this\)/);
  }
});

test('reusableAttachmentUrl validates same-origin upload paths, unwraps thumbnails, and blocks traversal', () => {
  assert.equal(preview.reusableAttachmentUrl('/uploads/photo.jpg?size=original'), '/uploads/photo.jpg');
  assert.equal(preview.reusableAttachmentUrl('https://chat.test/uploads/album/pic.png'), '/uploads/album/pic.png');
  assert.equal(preview.reusableAttachmentUrl('/cr-uploads/2026-11-22/img.webp'), '/cr-uploads/2026-11-22/img.webp');
  assert.equal(preview.reusableAttachmentUrl('/screenshots/cam.jpg'), '/screenshots/cam.jpg');
  assert.equal(preview.reusableAttachmentUrl('/uploads/a%20b.png'), '/uploads/a b.png');
  assert.equal(
    preview.reusableAttachmentUrl('/api/chat-media/thumbnail?src=%2Fuploads%2Fthumb.jpg'),
    '/uploads/thumb.jpg',
  );
  assert.equal(preview.reusableAttachmentUrl('https://other.test/uploads/x.jpg'), '');
  assert.equal(preview.reusableAttachmentUrl('/public/wallpaper/bg.jpg'), '');
  assert.equal(preview.reusableAttachmentUrl('/uploads/%2e%2e/secret.jpg'), '');
});

test('quoteToAttachments reuses local paths without re-uploading, deduplicates, and uploads external URLs', async () => {
  const uploaded = [];
  let fetchCalls = 0;
  let renders = 0;
  const ctx = {
    URL,
    File,
    fetch: async url => {
      fetchCalls++;
      assert.equal(url, 'https://other.test/remote.png');
      return new Response(new Uint8Array([1, 2, 3]), { headers: { 'Content-Type': 'image/png' } });
    },
    window: {
      location: { href: 'https://chat.test/chat', origin: 'https://chat.test' },
      ChatImageUpload: {
        add: async (endpoint, file, list, render) => {
          uploaded.push({ endpoint, name: file.name, type: file.type });
          list.push({ url: '/uploads/rehosted.png', type: file.type, name: file.name, uploading: false });
          render();
        },
      },
    },
  };
  vm.runInNewContext(fs.readFileSync(`${__dirname}/static/chat-image-preview.js`, 'utf8'), ctx);
  const localPreview = ctx.window.ChatImagePreview;
  const pending = [];
  const render = () => { renders++; };

  const first = await localPreview.quoteToAttachments('/uploads/album/a.png?v=1', pending, render, '/api/upload');
  assert.deepEqual({ ...first }, { url: '/uploads/album/a.png', reused: true });
  assert.equal(fetchCalls, 0);
  assert.equal(uploaded.length, 0);
  assert.equal(renders, 1);
  assert.equal(pending[0].url, '/uploads/album/a.png');
  assert.equal(pending[0].type, 'image/png');
  assert.equal(pending[0].previewUrl, undefined);

  const duplicate = await localPreview.quoteToAttachments('/uploads/album/a.png', pending, render, '/api/upload');
  assert.deepEqual({ ...duplicate }, { url: '/uploads/album/a.png', reused: true });
  assert.equal(pending.length, 1);
  assert.equal(renders, 1);

  const remote = await localPreview.quoteToAttachments('https://other.test/remote.png', pending, render, '/api/upload');
  assert.deepEqual({ ...remote }, { url: '/uploads/rehosted.png', reused: false });
  assert.equal(fetchCalls, 1);
  assert.deepEqual(uploaded, [{ endpoint: '/api/upload', name: 'remote.png', type: 'image/png' }]);
  assert.equal(pending.length, 2);
  assert.equal(renders, 2);
});

function createMenuHarness({ shouldFailQuote = false } = {}) {
  const buttons = [];
  let overlayNode = null;
  const events = [];
  const makeNode = tag => {
    const node = {
      tagName: tag.toUpperCase(),
      children: [],
      className: '',
      textContent: '',
      disabled: false,
      classList: { add: () => {} },
      append: (...items) => node.children.push(...items),
      remove: () => {
        if (node === overlayNode) overlayNode = null;
      },
    };
    if (tag === 'button') buttons.push(node);
    return node;
  };
  const ctx = {
    URL,
    File,
    matchMedia: () => ({ matches: false }),
    requestAnimationFrame: fn => fn(),
    document: {
      querySelector: selector => (selector === '.image-save-menu-overlay' ? overlayNode : null),
      createElement: makeNode,
      body: {
        append: node => {
          overlayNode = node;
        },
      },
    },
    window: {
      location: { href: 'https://chat.test/chat', origin: 'https://chat.test' },
      AionImageViewer: {
        saveOriginal: async () => {},
        close: () => { events.push('closeViewer'); },
      },
      ChatImageAlbum: { createButton: () => makeNode('button') },
    },
  };
  ctx.window.document = ctx.document;
  vm.runInNewContext(fs.readFileSync(`${__dirname}/static/chat-image-preview.js`, 'utf8'), ctx);
  return {
    preview: ctx.window.ChatImagePreview,
    buttons,
    events,
    hasOverlay: () => overlayNode !== null,
    failQuote: shouldFailQuote,
  };
}

test('showSaveMenu renders 引用图片 only when onQuote is supplied, closes viewer before focusing, and supports retry', async () => {
  const plain = createMenuHarness();
  plain.preview.showSaveMenu('/uploads/a.jpg', () => {});
  assert.equal(plain.buttons.some(btn => btn.textContent === '引用图片'), false);

  const quotable = createMenuHarness();
  quotable.preview.showSaveMenu('/uploads/a.jpg', () => {}, {
    onQuote: async url => { quotable.events.push(`quote:${url}`); },
    onQuoted: () => { quotable.events.push('onQuoted'); },
  });
  const quoteBtn = quotable.buttons.find(btn => btn.textContent === '引用图片');
  assert.ok(quoteBtn);
  await quoteBtn.onclick();
  assert.deepEqual(quotable.events, ['quote:/uploads/a.jpg', 'closeViewer', 'onQuoted']);
  assert.equal(quotable.hasOverlay(), false);

  const failing = createMenuHarness();
  failing.preview.showSaveMenu('/uploads/a.jpg', () => {}, {
    onQuote: async () => { throw new Error('network'); },
    onQuoted: () => { failing.events.push('shouldNotRun'); },
  });
  const failBtn = failing.buttons.find(btn => btn.textContent === '引用图片');
  await failBtn.onclick();
  assert.equal(failBtn.textContent, '引用失败，点此重试');
  assert.equal(failBtn.disabled, false);
  assert.equal(failing.hasOverlay(), true);
  assert.deepEqual(failing.events, []);
});

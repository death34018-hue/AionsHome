const { test, before, after } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');

let browser, page;
before(async () => {
  browser = await chromium.launch({ headless: true });
  page = await browser.newPage();
  await page.route('http://image-upload.test/', route => route.fulfill({ body: '<html></html>', contentType: 'text/html' }));
  await page.goto('http://image-upload.test/');
  const script = path.join(__dirname, 'static/chat-image-upload.js');
  if (fs.existsSync(script)) await page.addScriptTag({ path: script });
});
after(async () => { await browser?.close(); });

test('large phone-sized image is compressed locally to at most 200 KiB', async () => {
  assert.equal(await page.evaluate(() => typeof window.ChatImageUpload), 'object');
  const result = await page.evaluate(async () => {
    const canvas = document.createElement('canvas');
    canvas.width = 4000; canvas.height = 3000;
    const ctx = canvas.getContext('2d');
    const pixels = ctx.createImageData(canvas.width, canvas.height);
    let seed = 42;
    for (let i = 0; i < pixels.data.length; i += 4) {
      seed = (seed * 1664525 + 1013904223) >>> 0;
      pixels.data[i] = seed & 255;
      pixels.data[i + 1] = (seed >>> 8) & 255;
      pixels.data[i + 2] = (seed >>> 16) & 255;
      pixels.data[i + 3] = 255;
    }
    ctx.putImageData(pixels, 0, 0);
    const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/jpeg', 0.96));
    window.largePhoto = new File([blob], 'phone.jpg', { type: blob.type });
    const output = await ChatImageUpload.compress(largePhoto);
    const decoded = await createImageBitmap(output);
    const result = { before: blob.size, after: output.size, width: decoded.width, height: decoded.height, type: output.type };
    decoded.close();
    return result;
  });
  assert.ok(result.before > 4 * 1024 * 1024);
  assert.ok(result.after <= 200 * 1024);
  assert.ok(Math.max(result.width, result.height) <= 1280);
  assert.equal(result.width / result.height, 4 / 3);
  assert.equal(result.type, 'image/jpeg');
  console.log('Phone photo compression:', result);
});

test('small images, GIFs and non-images retain their original bytes', async () => {
  const unchanged = await page.evaluate(async () => {
    const files = [new File(['small'], 'small.png', { type: 'image/png' }), new File([new Uint8Array(600000)], 'animation.gif', { type: 'image/gif' }), new File(['voice'], 'voice.webm', { type: 'audio/webm' })];
    return Promise.all(files.map(async file => await ChatImageUpload.compress(file) === file));
  });
  assert.deepEqual(unchanged, [true, true, true]);
});

test('a silently skipped image draw recovers actual pixels instead of exporting a white JPEG', async () => {
  const pixel = await page.evaluate(async () => {
    const originalDraw = CanvasRenderingContext2D.prototype.drawImage;
    // Reproduce the mobile failure while keeping bitmap decoding and JPEG encoding real.
    CanvasRenderingContext2D.prototype.drawImage = function (source, ...args) {
      if (source instanceof HTMLImageElement) return;
      return originalDraw.call(this, source, ...args);
    };
    try {
      const output = await ChatImageUpload.compress(largePhoto);
      const bitmap = await createImageBitmap(output);
      const canvas = document.createElement('canvas');
      canvas.width = canvas.height = 1;
      const ctx = canvas.getContext('2d');
      ctx.drawImage(bitmap, 0, 0, 1, 1);
      bitmap.close();
      return Array.from(ctx.getImageData(0, 0, 1, 1).data);
    } finally {
      CanvasRenderingContext2D.prototype.drawImage = originalDraw;
    }
  });
  assert.ok(pixel.slice(0, 3).every(value => value < 220), `compression lost the image: ${pixel}`);
  assert.equal(pixel[3], 255);
});

test('failed image drawing never uploads a blank replacement', async () => {
  let requests = 0;
  await page.route('**/api/broken-image/upload', route => {
    requests++;
    return route.fulfill({ json: { url: '/uploads/blank.jpg' } });
  });
  const result = await page.evaluate(async () => {
    const originalDraw = CanvasRenderingContext2D.prototype.drawImage;
    const list = [];
    let error = '';
    CanvasRenderingContext2D.prototype.drawImage = function () {};
    try {
      await ChatImageUpload.add('/api/broken-image/upload', largePhoto, list, () => {});
    } catch (e) {
      error = e.message;
    } finally {
      CanvasRenderingContext2D.prototype.drawImage = originalDraw;
      list.forEach(ChatImageUpload.release);
    }
    return { count: list.length, error };
  });
  assert.equal(requests, 0, 'a failed draw must not reach the upload endpoint');
  assert.equal(result.count, 0);
  assert.match(result.error, /图片.*(处理|读取|解码|压缩)/);
});

test('HTML decoder fallback keeps white pictures and composites transparent backgrounds correctly', async () => {
  const results = await page.evaluate(async () => {
    const originalDecode = window.createImageBitmap;
    const results = [];
    try {
      window.createImageBitmap = async () => { throw new Error('unsupported decoder'); };
      for (const white of [true, false]) {
        const canvas = document.createElement('canvas');
        canvas.width = canvas.height = 400;
        const ctx = canvas.getContext('2d');
        ctx.fillStyle = white ? '#fff' : '#f00';
        if (white) ctx.fillRect(0, 0, 400, 400);
        else ctx.fillRect(100, 100, 200, 200);
        const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'));
        const file = new File([blob, new Uint8Array(420000)], 'picture.png', { type: 'image/png' });
        const output = await ChatImageUpload.compress(file);
        const bitmap = await originalDecode(output);
        ctx.clearRect(0, 0, 400, 400);
        ctx.drawImage(bitmap, 0, 0);
        bitmap.close();
        results.push({
          corner: Array.from(ctx.getImageData(0, 0, 1, 1).data),
          center: Array.from(ctx.getImageData(200, 200, 1, 1).data),
        });
      }
      return results;
    } finally {
      window.createImageBitmap = originalDecode;
    }
  });
  for (const result of results) assert.deepEqual(result.corner, [255, 255, 255, 255]);
  assert.deepEqual(results[0].center, [255, 255, 255, 255]);
  assert.ok(results[1].center[0] > 250 && results[1].center[1] < 5 && results[1].center[2] < 5);
});

test('preview exists before upload, request carries only compressed file, and local + native caches are seeded', async () => {
  let bytes = 0;
  await page.route('**/api/upload', async route => {
    bytes = route.request().postDataBuffer().length;
    await route.fulfill({ json: { url: '/uploads/test.jpg', type: 'image/jpeg', name: 'phone.jpg' } });
  });
  const result = await page.evaluate(async () => {
    ChatImageUpload.clearLocalCache();
    const seededNative = [];
    window.AppMediaCache = {
      putBase64: (path, type, b64) => seededNative.push({ path, type, len: b64.length }),
    };
    const list = [], states = [];
    await ChatImageUpload.add('/api/upload', largePhoto, list, () => states.push({ uploading: !!list[0]?.uploading, preview: list[0]?.previewUrl, url: list[0]?.url }));
    const item = list[0];
    const localBeforeRelease = ChatImageUpload.getLocalUrl('/uploads/test.jpg');
    ChatImageUpload.release(item);
    const localAfterRelease = ChatImageUpload.getLocalUrl('/uploads/test.jpg');
    await new Promise(resolve => setTimeout(resolve, 40));
    delete window.AppMediaCache;
    return {
      states,
      url: item.url,
      uploading: item.uploading,
      uploaded: item.uploaded,
      localBeforeRelease,
      localAfterRelease,
      seededNative,
    };
  });
  assert.ok(bytes <= 210 * 1024);
  assert.equal(result.states[0].uploading, true);
  assert.match(result.states[0].preview, /^blob:/);
  assert.equal(result.states[0].url, undefined);
  assert.equal(result.url, '/uploads/test.jpg');
  assert.equal(result.uploading, false);
  assert.equal(result.uploaded, true);
  assert.match(result.localBeforeRelease, /^blob:/);
  assert.equal(result.localAfterRelease, result.localBeforeRelease);
  assert.equal(result.seededNative.length, 1);
  assert.equal(result.seededNative[0].path, '/uploads/test.jpg');
  assert.equal(result.seededNative[0].type, 'image/jpeg');
  assert.ok(result.seededNative[0].len > 100);
});

test('transient 524 retries automatically once and succeeds; persistent failure keeps item for manual retry', async () => {
  let attempt = 0;
  await page.route('**/api/upload-flaky', route => {
    attempt++;
    if (attempt === 1) {
      return route.fulfill({ status: 524, contentType: 'text/html', body: '<html>timeout</html>' });
    }
    return route.fulfill({ json: { url: '/uploads/recovered.jpg', type: 'image/jpeg' } });
  });
  const autoRecovered = await page.evaluate(async () => {
    const list = [], statuses = [];
    await ChatImageUpload.add('/api/upload-flaky', new File(['small'], 'small.jpg', { type: 'image/jpeg' }), list, () => {
      if (list[0]) statuses.push(list[0].status);
    }, { retryDelayMs: 10 });
    const item = list[0];
    ChatImageUpload.release(item);
    return { url: item.url, uploaded: item.uploaded, statuses };
  });
  assert.equal(attempt, 2);
  assert.equal(autoRecovered.url, '/uploads/recovered.jpg');
  assert.equal(autoRecovered.uploaded, true);
  assert.ok(autoRecovered.statuses.includes('重试中…'));

  let failPhase = true;
  await page.route('**/api/upload-manual', route => {
    if (failPhase) {
      return route.fulfill({ status: 524, contentType: 'text/html', body: '<html>timeout</html>' });
    }
    return route.fulfill({ json: { url: '/uploads/manual-ok.jpg', type: 'image/jpeg' } });
  });
  const failedState = await page.evaluate(async () => {
    const list = [];
    let errorMsg = '';
    try {
      await ChatImageUpload.add('/api/upload-manual', new File(['small'], 'small.jpg', { type: 'image/jpeg' }), list, () => {}, { retryDelayMs: 10 });
    } catch (e) {
      errorMsg = e.message;
    }
    window.__retryList = list;
    return { count: list.length, failed: list[0]?.failed, uploading: list[0]?.uploading, status: list[0]?.status, errorMsg };
  });
  assert.equal(failedState.count, 1);
  assert.equal(failedState.failed, true);
  assert.equal(failedState.uploading, false);
  assert.equal(failedState.status, '失败·点重试');
  assert.match(failedState.errorMsg, /524/);
  assert.doesNotMatch(failedState.errorMsg, /Unexpected|<html>/);

  failPhase = false;
  const retriedState = await page.evaluate(async () => {
    const list = window.__retryList;
    await ChatImageUpload.retry(list[0], list, () => {}, { retryDelayMs: 10 });
    const item = list[0];
    ChatImageUpload.release(item);
    delete window.__retryList;
    return { count: list.length, failed: item.failed, uploaded: item.uploaded, url: item.url };
  });
  assert.equal(retriedState.count, 1);
  assert.equal(retriedState.failed, false);
  assert.equal(retriedState.uploaded, true);
  assert.equal(retriedState.url, '/uploads/manual-ok.jpg');
});

test('local blob cache evicts oldest entries beyond 24 items and addMany handles batch files', async () => {
  let uploadCount = 0;
  await page.route('**/api/upload-batch', route => {
    uploadCount++;
    return route.fulfill({ json: { url: `/uploads/batch_${uploadCount}.jpg`, type: 'image/jpeg' } });
  });
  const batchResult = await page.evaluate(async () => {
    ChatImageUpload.clearLocalCache();
    for (let i = 1; i <= 26; i++) {
      ChatImageUpload.rememberLocal(`/uploads/lru_${i}.jpg`, new Blob([`img-${i}`], { type: 'image/jpeg' }));
    }
    const evictedFirst = ChatImageUpload.getLocalUrl('/uploads/lru_1.jpg');
    const evictedSecond = ChatImageUpload.getLocalUrl('/uploads/lru_2.jpg');
    const keptThird = ChatImageUpload.getLocalUrl('/uploads/lru_3.jpg');
    const keptLast = ChatImageUpload.getLocalUrl('/uploads/lru_26.jpg');
    const list = [];
    const files = [
      new File(['a'], 'a.jpg', { type: 'image/jpeg' }),
      new File(['b'], 'b.jpg', { type: 'image/jpeg' }),
      new File(['c'], 'c.jpg', { type: 'image/jpeg' }),
    ];
    await ChatImageUpload.addMany('/api/upload-batch', files, list, () => {}, { concurrency: 2, retryDelayMs: 10 });
    const urls = list.map(item => item.url);
    list.forEach(ChatImageUpload.release);
    ChatImageUpload.clearLocalCache();
    return { evictedFirst, evictedSecond, keptThird, keptLast, urls };
  });
  assert.equal(batchResult.evictedFirst, '');
  assert.equal(batchResult.evictedSecond, '');
  assert.match(batchResult.keptThird, /^blob:/);
  assert.match(batchResult.keptLast, /^blob:/);
  assert.equal(batchResult.urls.length, 3);
});

test('removing an image while compressing never uploads or restores it', async () => {
  let requests = 0;
  await page.route('**/api/upload', route => { requests++; return route.fulfill({ json: { url: '/uploads/test.jpg' } }); });
  const count = await page.evaluate(async () => {
    const list = [];
    const pending = ChatImageUpload.add('/api/upload', largePhoto, list, () => {});
    ChatImageUpload.release(list[0]);
    list.splice(0, 1);
    await pending;
    return list.length;
  });
  assert.equal(count, 0);
  assert.equal(requests, 0);
});

test('both chat file selectors display local previews and allow removing attachments', async () => {
  await page.route('**/api/**/upload', route => route.fulfill({ json: { url: '/uploads/test.jpg', type: 'image/jpeg' } }));
  await page.route('**/api/upload', route => route.fulfill({ json: { url: '/uploads/test.jpg', type: 'image/jpeg' } }));
  for (const room of [false, true]) {
    const source = fs.readFileSync(path.join(__dirname, `static/${room ? 'chatroom' : 'chat'}.js`), 'utf8');
    const selector = room ? 'handleChatroomFileSelect' : 'handleFileSelect';
    const remove = room ? 'removeChatroomAttachment' : 'removeAttachment';
    const functions = [selector, 'renderPreview', remove].map(name => {
      const match = source.match(new RegExp(`(?:async )?function ${name}\\([^]*?\\r?\\n\\}`));
      assert.ok(match, name);
      return match[0];
    }).join('\n');
    const result = await page.evaluate(async ({ functions, selector, remove }) => {
      document.body.innerHTML = '<div id="previewArea"></div>';
      window.$ = id => document.getElementById(id);
      window.esc = window.escHtml = value => String(value).replaceAll('"', '&quot;');
      window.API = '/api/chatroom';
      window.pendingAttachments = [];
      window.alert = window.toast = message => { throw new Error(message); };
      (0, eval)(functions);
      const input = { files: [largePhoto], value: 'selected' };
      await window[selector](input);
      const result = { reset: input.value, count: pendingAttachments.length, src: document.querySelector('#previewArea img').src, uploading: pendingAttachments[0].uploading };
      window[remove](0);
      result.removed = pendingAttachments.length === 0 && document.getElementById('previewArea').innerHTML === '';
      return result;
    }, { functions, selector, remove });
    assert.equal(result.reset, '');
    assert.equal(result.count, 1);
    assert.match(result.src, /^blob:/);
    assert.equal(result.uploading, false);
    assert.equal(result.removed, true);
  }
});

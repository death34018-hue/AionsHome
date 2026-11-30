const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');

const SAMPLE_SVG = '<svg xmlns="http://www.w3.org/2000/svg" width="320" height="320"><rect width="320" height="320" fill="teal"/></svg>';

function makePhoto(id) {
  return {
    id,
    title: `照片${id}`,
    url: `/uploads/album/${id}.svg`,
    thumbnail_url: `/api/album/photos/${id}/thumbnail`,
    taken_on: '2026-11-24',
    source: 'upload',
    favorite: false,
    album_id: 'family',
  };
}

async function setupAlbumPage(t, initialIds, handlers = {}) {
  const browser = await chromium.launch({ headless: true, channel: 'chrome' });
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 390, height: 780 } });
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));

  let photos = initialIds.map(makePhoto);
  const albums = [
    { id: 'family', name: '家庭相册' },
    { id: 'aion', name: 'Aion相册' },
    { id: 'connor', name: 'Connor相册' },
  ];

  await page.route('http://album.test/**', async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.pathname === '/album') {
      return route.fulfill({ path: path.join(__dirname, 'static/album.html'), contentType: 'text/html' });
    }
    if (url.pathname.startsWith('/static/')) {
      return route.fulfill({ path: path.join(__dirname, url.pathname) });
    }
    if (url.pathname === '/api/album/photos' && request.method() === 'GET') {
      return route.fulfill({ json: { total: photos.length, photos, albums } });
    }
    if (url.pathname === '/api/album/photos/delete' && request.method() === 'POST' && handlers.onBatchDelete) {
      return handlers.onBatchDelete(route, request, {
        getPhotos: () => photos,
        setPhotos: next => { photos = next; },
      });
    }
    if (url.pathname.startsWith('/api/album/photos/') && request.method() === 'DELETE' && handlers.onSingleDelete) {
      const id = url.pathname.split('/').pop();
      return handlers.onSingleDelete(route, id, {
        getPhotos: () => photos,
        setPhotos: next => { photos = next; },
      });
    }
    if (url.pathname.endsWith('/thumbnail') || url.pathname.endsWith('.svg')) {
      return route.fulfill({ contentType: 'image/svg+xml', body: SAMPLE_SVG });
    }
    return route.fulfill({ status: 404, json: { detail: 'not found' } });
  });

  await page.goto('http://album.test/album');
  await page.waitForFunction(() => document.querySelectorAll('.photo-card').length > 0);
  return { page, errors };
}

test('batch delete supports cancel, preserves selection on error, and purges selected photos on retry', async t => {
  const deleteBodies = [];
  let failOnce = true;

  const { page, errors } = await setupAlbumPage(t, ['p1', 'p2', 'p3'], {
    onBatchDelete: async (route, request, store) => {
      const payload = request.postDataJSON();
      deleteBodies.push(payload);
      if (failOnce) {
        failOnce = false;
        return route.fulfill({ status: 500, json: { detail: '磁盘忙' } });
      }
      const gone = new Set(payload.photo_ids);
      store.setPhotos(store.getPhotos().filter(photo => !gone.has(photo.id)));
      return route.fulfill({
        json: { ok: true, deleted_ids: payload.photo_ids, deleted: payload.photo_ids.length, skipped: 0, freed_bytes: 3145728 },
      });
    },
  });

  assert.equal(await page.locator('#photoCount').textContent(), '3 张照片 · 从新到旧');
  await page.locator('#selectButton').click();
  await page.locator('.photo-card[data-photo-id="p1"]').click();
  await page.locator('.photo-card[data-photo-id="p2"]').click();
  assert.equal(await page.locator('#selectionCount').textContent(), '已选 2 张');
  assert.equal(await page.locator('#batchDeleteButton').isDisabled(), false);

  await page.locator('#batchDeleteButton').click();
  assert.equal(await page.locator('#batchDeleteDialog').evaluate(d => d.open), true);
  assert.match(await page.locator('#batchDeleteSummary').textContent(), /2 张/);
  await page.locator('#cancelBatchDeleteButton').click();
  assert.equal(await page.locator('#batchDeleteDialog').evaluate(d => d.open), false);
  assert.equal(deleteBodies.length, 0);
  assert.equal(await page.locator('#selectionCount').textContent(), '已选 2 张');

  await page.locator('#batchDeleteButton').click();
  await page.locator('#confirmBatchDeleteButton').click();
  await page.waitForFunction(() => document.getElementById('batchDeleteMessage').textContent.includes('磁盘忙'));
  assert.equal(await page.locator('#batchDeleteDialog').evaluate(d => d.open), true);
  assert.equal(await page.locator('#selectionCount').textContent(), '已选 2 张');

  await page.locator('#confirmBatchDeleteButton').click();
  await page.waitForFunction(() => !document.getElementById('batchDeleteDialog').open);
  await page.waitForFunction(() => document.querySelectorAll('.photo-card').length === 1);

  assert.deepEqual(deleteBodies, [{ photo_ids: ['p1', 'p2'] }, { photo_ids: ['p1', 'p2'] }]);
  assert.equal(await page.locator('#selectionBar').isHidden(), true);
  assert.equal(await page.locator('#photoCount').textContent(), '1 张照片 · 从新到旧');
  assert.match(await page.locator('#notice').textContent(), /已彻底删除 2 张照片，释放 3\.0 MB/);
  assert.deepEqual(errors, []);
});

test('single photo delete removes record and files, closes viewer, and reports freed bytes', async t => {
  const deletedIds = [];

  const { page, errors } = await setupAlbumPage(t, ['p1', 'p2'], {
    onSingleDelete: async (route, id, store) => {
      deletedIds.push(id);
      store.setPhotos(store.getPhotos().filter(photo => photo.id !== id));
      return route.fulfill({ json: { ok: true, deleted: 1, freed_bytes: 2097152, files_deleted: true } });
    },
  });

  await page.locator('.photo-card[data-photo-id="p1"]').click();
  await page.locator('#fullImage').evaluate(img => img.decode());
  await page.locator('#imageStage').click({ position: { x: 195, y: 350 } });
  await page.locator('#removeButton').click();
  assert.equal(await page.locator('#removeDialog').evaluate(d => d.open), true);
  assert.equal(await page.locator('#removeHeading').textContent(), '彻底删除这张照片？');

  await page.locator('#cancelRemoveButton').click();
  assert.equal(await page.locator('#removeDialog').evaluate(d => d.open), false);
  assert.deepEqual(deletedIds, []);

  await page.locator('#removeButton').click();
  await page.locator('#confirmRemoveButton').click();
  await page.waitForFunction(() => !document.getElementById('photoDialog').open);
  await page.waitForFunction(() => document.querySelectorAll('.photo-card').length === 1);

  assert.deepEqual(deletedIds, ['p1']);
  assert.equal(await page.locator('#photoCount').textContent(), '1 张照片 · 从新到旧');
  assert.match(await page.locator('#notice').textContent(), /已彻底删除这张照片，释放 2\.0 MB/);
  assert.deepEqual(errors, []);
});

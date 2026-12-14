'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

let playwright;
try {
  playwright = require('playwright');
} catch {
  playwright = require(path.join(__dirname, '..', 'Connor-BrowserTool', 'node_modules', 'playwright'));
}
const { chromium } = playwright;

const ONE_PIXEL_PNG = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a9uoAAAAASUVORK5CYII=',
  'base64',
);

async function launchBrowser() {
  try {
    return await chromium.launch({ channel: 'chrome', headless: true });
  } catch {
    return await chromium.launch({ headless: true });
  }
}

async function setupHomeRoutes(page, serverState, navigatedUrls) {
  const staticDir = path.join(__dirname, 'static');
  await page.route('http://home.test/**', async (route) => {
    const req = route.request();
    const url = new URL(req.url());
    const pathname = url.pathname;

    if (pathname === '/' || pathname === '/home') {
      const html = fs.readFileSync(path.join(staticDir, 'home.html'), 'utf8');
      return route.fulfill({ status: 200, contentType: 'text/html; charset=utf-8', body: html });
    }

    if (pathname === '/api/home/layout') {
      if (req.method() === 'PUT') {
        const body = JSON.parse(req.postData() || '{}');
        serverState.savedPuts.push(body);
        serverState.layout = body;
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({ ok: true, layout: body }),
        });
      }
      return route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify(serverState.layout),
      });
    }

    if (pathname === '/api/network-check/ping') {
      return route.fulfill({ status: 200, contentType: 'application/json', body: '{"ok":true}' });
    }

    if (pathname.startsWith('/api/')) {
      return route.fulfill({ status: 200, contentType: 'application/json', body: '{}' });
    }

    if (pathname.startsWith('/static/')) {
      const rel = pathname.replace(/^\/static\//, '');
      const full = path.join(staticDir, rel);
      if (rel.endsWith('.css') && fs.existsSync(full)) {
        return route.fulfill({ status: 200, contentType: 'text/css; charset=utf-8', body: fs.readFileSync(full, 'utf8') });
      }
      if (rel.endsWith('.js') && fs.existsSync(full)) {
        return route.fulfill({ status: 200, contentType: 'application/javascript; charset=utf-8', body: fs.readFileSync(full, 'utf8') });
      }
      if (pathname.endsWith('.png')) {
        return route.fulfill({ status: 200, contentType: 'image/png', body: ONE_PIXEL_PNG });
      }
      return route.fulfill({ status: 200, contentType: 'application/javascript; charset=utf-8', body: '' });
    }

    if (pathname.startsWith('/public/')) {
      if (pathname.endsWith('.svg')) {
        return route.fulfill({
          status: 200,
          contentType: 'image/svg+xml',
          body: '<svg xmlns="http://www.w3.org/2000/svg" width="45" height="45"><rect width="45" height="45" fill="#ff8359"/></svg>',
        });
      }
      return route.fulfill({ status: 200, contentType: 'image/png', body: ONE_PIXEL_PNG });
    }

    if (pathname === '/sw.js' || pathname.startsWith('/lounge-board/')) {
      return route.fulfill({ status: 200, contentType: 'application/javascript; charset=utf-8', body: '' });
    }

    if (pathname === '/manifest.json') {
      return route.fulfill({ status: 200, contentType: 'application/json', body: '{}' });
    }

    navigatedUrls.push(pathname);
    return route.fulfill({ status: 200, contentType: 'text/html; charset=utf-8', body: '<html><body>app</body></html>' });
  });
}

test('Home launcher: zero DOM teardown during drag, velocity swipe, 1x1 & 9-icon 2x2 folders', async () => {
  const browser = await launchBrowser();
  try {
    const context = await browser.newContext({ viewport: { width: 390, height: 844 } });
    const page = await context.newPage();
    const serverState = {
      layout: { version: 3, positions: {}, folders: {} },
      savedPuts: [],
    };
    const navigatedUrls = [];
    await setupHomeRoutes(page, serverState, navigatedUrls);

    await page.goto('http://home.test/');
    await page.waitForSelector('.app-page[data-page-index="0"] .app-icon[data-app-id="qq-social"]');

    // 1. Velocity swipe flick from page 0 to page 1
    const pagesBox = await page.locator('#appPages').boundingBox();
    const swipeY = pagesBox.y + pagesBox.height / 2;
    await page.mouse.move(340, swipeY);
    await page.mouse.down();
    await page.mouse.move(280, swipeY, { steps: 2 });
    await page.mouse.move(190, swipeY, { steps: 2 });
    await page.mouse.up();
    await page.waitForTimeout(320);

    const activeDotAfterSwipe = await page.locator('.page-dot.active').getAttribute('data-page');
    assert.equal(activeDotAfterSwipe, '1', 'velocity flick should turn to page 1');

    // Swipe back to page 0
    await page.mouse.move(50, swipeY);
    await page.mouse.down();
    await page.mouse.move(140, swipeY, { steps: 2 });
    await page.mouse.move(250, swipeY, { steps: 2 });
    await page.mouse.up();
    await page.waitForTimeout(320);
    assert.equal(await page.locator('.page-dot.active').getAttribute('data-page'), '0');

    // 2. Install MutationObserver on #appPagesTrack and drag music-box onto qq-social
    await page.evaluate(() => {
      window.__trackRemovalsDuringDrag = 0;
      const track = document.getElementById('appPagesTrack');
      window.__dragObserver = new MutationObserver((mutations) => {
        if (!document.getElementById('appPages')?.classList.contains('dragging')) return;
        for (const m of mutations) {
          if (m.removedNodes && m.removedNodes.length > 0) {
            window.__trackRemovalsDuringDrag += m.removedNodes.length;
          }
        }
      });
      window.__dragObserver.observe(track, { childList: true, subtree: true });
    });

    const qqBox = await page.locator('.app-page[data-page-index="0"] .app-icon[data-app-id="qq-social"]').boundingBox();
    const mbBox = await page.locator('.app-page[data-page-index="0"] .app-icon[data-app-id="music-box"]').boundingBox();

    const startX = mbBox.x + mbBox.width / 2;
    const startY = mbBox.y + mbBox.height / 2;
    const qqCenterX = qqBox.x + qqBox.width / 2;
    const qqCenterY = qqBox.y + 22;

    await page.mouse.move(startX, startY);
    await page.mouse.down();
    await page.waitForTimeout(400); // > 340ms long-press threshold
    // Move across multiple points before settling onto qq-social
    await page.mouse.move(startX + 40, startY + 50, { steps: 5 });
    await page.mouse.move(startX + 80, startY + 10, { steps: 5 });
    await page.mouse.move(qqCenterX, qqCenterY, { steps: 6 });

    const removalsDuringDrag = await page.evaluate(() => window.__trackRemovalsDuringDrag);
    assert.equal(removalsDuringDrag, 0, 'drag must not remove/recreate DOM nodes inside #appPagesTrack');
    assert.equal(
      await page.locator('.app-page[data-page-index="0"] .app-icon[data-app-id="qq-social"]').evaluate((el) => el.classList.contains('is-merge-target')),
      true,
      'hovering target app should highlight merge target',
    );

    await page.mouse.up();
    await page.waitForTimeout(300); // wait for debounced PUT save

    // 3. Verify 1x1 small folder was created and persisted
    const smallFolder = page.locator('.app-page[data-page-index="0"] .folder-card.folder-small');
    assert.equal(await smallFolder.count(), 1);
    const folderId = await smallFolder.getAttribute('data-folder-id');
    assert.ok(serverState.savedPuts.length >= 1);
    const latestPut = serverState.savedPuts[serverState.savedPuts.length - 1];
    assert.equal(latestPut.version, 3);
    assert.deepEqual(latestPut.folders[folderId].apps, ['qq-social', 'music-box']);

    // 4. Open folder overlay, rename, batch-add up to 9 apps, and toggle to 2x2 large folder
    await smallFolder.click();
    await page.waitForSelector('#folderOverlay.show');

    const nameInput = page.locator('#folderNameInput');
    await nameInput.fill('常用工具');
    await nameInput.press('Enter');
    await page.waitForTimeout(60);

    await page.locator('#folderAddBtn').click();
    await page.waitForSelector('#folderPickerPanel.show');

    const toSelect = ['music-station', 'album', 'image-studio', 'taobao', 'lounge-friends', 'lounge-board', 'xhs-lite'];
    for (const appId of toSelect) {
      await page.locator(`#folderPickerList [data-picker-app-id="${appId}"]`).click();
    }
    await page.locator('#folderPickerDoneBtn').click();
    await page.waitForSelector('#folderModalGrid .folder-modal-app');
    assert.equal(await page.locator('#folderModalGrid .folder-modal-app').count(), 9);

    // Toggle to 2x2 large folder via preset chip
    await page.locator('#folderSizePresets [data-preset-w="2"][data-preset-h="2"]').click();
    await page.locator('#folderOverlay').click({ position: { x: 10, y: 10 } });
    await page.waitForTimeout(260);

    const largeFolder = page.locator(`.folder-card.folder-large[data-folder-id="${folderId}"]`);
    assert.equal(await largeFolder.count(), 1);
    assert.equal(await largeFolder.locator('.folder-large-label').textContent(), '常用工具');
    assert.equal(await largeFolder.locator('.folder-large-app').count(), 9);
    assert.equal(await largeFolder.locator('.folder-more-btn').count(), 0);

    // 4b. Switch to 3x3 via modal preset -> larger card & larger icons (>= 44px)
    const box2x2 = await largeFolder.locator('.folder-large-box').boundingBox();
    await largeFolder.locator('.folder-large-label').click();
    await page.waitForSelector('#folderOverlay.show');
    await page.locator('#folderSizePresets [data-preset-w="3"][data-preset-h="3"]').click();
    await page.locator('#folderOverlay').click({ position: { x: 10, y: 10 } });
    await page.waitForTimeout(260);

    assert.equal(await largeFolder.getAttribute('data-span-w'), '3');
    assert.equal(await largeFolder.getAttribute('data-span-h'), '3');
    assert.equal(await largeFolder.locator('.folder-large-app').count(), 9);
    const box3x3 = await largeFolder.locator('.folder-large-box').boundingBox();
    assert.ok(box3x3.width > box2x2.width + 40, `3x3 box should be wider than 2x2 (${box3x3.width} vs ${box2x2.width})`);
    assert.ok(box3x3.height > box2x2.height + 40, `3x3 box should be taller than 2x2 (${box3x3.height} vs ${box2x2.height})`);
    const icon3x3Box = await largeFolder.locator('.folder-large-app-img').first().boundingBox();
    assert.ok(icon3x3Box.width >= 44, `3x3 direct-tap icons should be >= 44px, got ${icon3x3Box.width}`);

    // 4c. Click '桌面拉大' -> enter .is-resizing mode -> drag handle to resize to 2x2 then 4x3
    await largeFolder.locator('.folder-large-label').click();
    await page.waitForSelector('#folderOverlay.show');
    await page.locator('#folderResizeModeBtn').click();
    await page.waitForSelector(`.folder-card.is-resizing[data-folder-id="${folderId}"] .folder-resize-handle`);

    const handleBox1 = await largeFolder.locator('.folder-resize-handle').boundingBox();
    const hx = handleBox1.x + handleBox1.width / 2;
    const hy = handleBox1.y + handleBox1.height / 2;
    // Drag right+down to stretch to 4x3
    await page.mouse.move(hx, hy);
    await page.mouse.down();
    await page.mouse.move(365, hy + 10, { steps: 10 });
    await page.mouse.up();
    await page.waitForTimeout(320);

    assert.equal(await largeFolder.getAttribute('data-span-w'), '4', 'dragging handle right should resize to 4 columns');
    assert.equal(await largeFolder.getAttribute('data-span-h'), '3', 'dragging handle should maintain/stretch 3 rows');
    const lastPutAfterResize = serverState.savedPuts[serverState.savedPuts.length - 1];
    assert.equal(lastPutAfterResize.folders[folderId].spanW, 4);
    assert.equal(lastPutAfterResize.folders[folderId].spanH, 3);

    // Exit resize mode via Done button
    await largeFolder.locator('.folder-resize-done-btn').click();
    await page.waitForTimeout(100);
    assert.equal(await page.locator('.folder-card.is-resizing').count(), 0);

    // Switch back to 2x2 for the 10th-app overflow test
    await largeFolder.locator('.folder-large-label').click();
    await page.waitForSelector('#folderOverlay.show');
    await page.locator('#folderSizePresets [data-preset-w="2"][data-preset-h="2"]').click();
    await page.locator('#folderOverlay').click({ position: { x: 10, y: 10 } });
    await page.waitForTimeout(260);

    // 5. Add a 10th app -> 8 direct-tap slots + 9th "more" cluster button
    await largeFolder.locator('.folder-large-label').click();
    await page.waitForSelector('#folderOverlay.show');
    await page.locator('#folderAddBtn').click();
    await page.locator('#folderPickerList [data-picker-app-id="wishes"]').click();
    await page.locator('#folderPickerDoneBtn').click();
    await page.locator('#folderOverlay').click({ position: { x: 10, y: 10 } });
    await page.waitForTimeout(260);

    assert.equal(await largeFolder.locator('.folder-large-app').count(), 8);
    assert.equal(await largeFolder.locator('.folder-more-btn').count(), 1);

    // Clicking the 9th "more" cluster opens #folderOverlay
    await largeFolder.locator('.folder-more-btn').click();
    await page.waitForSelector('#folderOverlay.show');

    // 6. Drag an app ('wishes') out of expanded folder modal back to Home grid
    const wishesModalBtn = page.locator('#folderModalGrid [data-modal-app-id="wishes"]');
    const wishesBox = await wishesModalBtn.boundingBox();
    const wx = wishesBox.x + wishesBox.width / 2;
    const wy = wishesBox.y + wishesBox.height / 2;

    await page.mouse.move(wx, wy);
    await page.mouse.down();
    await page.waitForTimeout(360); // > 300ms modal long-press threshold
    // Drag outside modal card to bottom area of Home grid
    await page.mouse.move(280, 700, { steps: 10 });
    await page.mouse.up();
    await page.waitForTimeout(260);

    assert.equal(await page.locator('#folderOverlay.show').count(), 0, 'overlay should close after extracting');
    assert.equal(await largeFolder.locator('.folder-large-app').count(), 9, 'folder now has 9 direct apps');
    assert.equal(await page.locator('.app-icon[data-app-id="wishes"]').count(), 1, 'wishes is back on Home grid');

    // 7. Batch remove apps down to 1 -> folder auto-dissolves
    await largeFolder.locator('.folder-large-label').click();
    await page.waitForSelector('#folderOverlay.show');
    await page.locator('#folderAddBtn').click();
    for (const appId of ['music-box', ...toSelect]) {
      await page.locator(`#folderPickerList [data-picker-app-id="${appId}"]`).click();
    }
    await page.locator('#folderPickerDoneBtn').click();
    await page.waitForTimeout(260);

    assert.equal(await page.locator('#folderOverlay.show').count(), 0);
    assert.equal(await page.locator('.folder-card').count(), 0, 'folder should dissolve when 1 app remains');
    assert.equal(await page.locator('.app-icon[data-app-id="qq-social"]').count(), 1);

    // Re-create a 2x2 large folder and verify tapping a direct-tap icon launches its URL directly
    await page.evaluate(() => {
      // Wait cleanly for previous state, then reload with a pre-saved 2x2 large folder to verify direct tap
    });
    serverState.layout = {
      version: 3,
      positions: { 'folder:direct': 0, 'folder:smallDark': 12 },
      folders: {
        direct: {
          id: 'direct',
          name: '直点测试',
          size: 'large',
          spanW: 3,
          spanH: 3,
          apps: ['qq-social', 'music-box', 'album'],
        },
        smallDark: {
          id: 'smallDark',
          name: '暗夜小夹',
          size: 'small',
          spanW: 1,
          spanH: 1,
          apps: ['taobao', 'wishes'],
        },
      },
    };
    const page2 = await context.newPage();
    await setupHomeRoutes(page2, serverState, navigatedUrls);
    await page2.goto('http://home.test/');
    await page2.waitForSelector('.folder-card.folder-large[data-folder-id="direct"]');

    // 8. Verify dark-mode neutral transparent frosted glass (no blue tint) on net pill and folders
    await page2.evaluate(() => {
      document.documentElement.dataset.theme = 'dark';
      document.body.dataset.theme = 'dark';
    });
    const darkColors = await page2.evaluate(() => {
      function parseRgba(str) {
        const m = String(str || '').match(/rgba?\((\d+),\s*(\d+),\s*(\d+)(?:,\s*([\d.]+))?\)/);
        if (!m) return null;
        return {
          r: Number(m[1]),
          g: Number(m[2]),
          b: Number(m[3]),
          a: m[4] === undefined ? 1 : Number(m[4]),
        };
      }
      return {
        netPill: parseRgba(getComputedStyle(document.getElementById('homeNetPill')).backgroundColor),
        smallBox: parseRgba(getComputedStyle(document.querySelector('.folder-small-box')).backgroundColor),
        largeBox: parseRgba(getComputedStyle(document.querySelector('.folder-large-box')).backgroundColor),
      };
    });
    for (const [name, rgba] of Object.entries(darkColors)) {
      assert.ok(rgba, `${name} backgroundColor should be parseable`);
      assert.equal(rgba.r, rgba.g, `${name} should have neutral R===G, got ${JSON.stringify(rgba)}`);
      assert.equal(rgba.g, rgba.b, `${name} should have neutral G===B (no blue tint), got ${JSON.stringify(rgba)}`);
      assert.ok(rgba.a > 0 && rgba.a <= 0.25, `${name} should be transparent glass alpha <= 0.25, got ${rgba.a}`);
    }

    await page2.locator('.folder-large-app[data-folder-app-id="music-box"]').click();
    await page2.waitForTimeout(350);
    assert.equal(navigatedUrls.includes('/music-box'), true, 'tapping icon in 3x3 large folder should directly navigate to /music-box');
  } finally {
    await browser.close();
  }
});

'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
let playwright;
try {
  playwright = require('playwright');
} catch {
  playwright = require(path.join(__dirname, '..', 'Connor-BrowserTool', 'node_modules', 'playwright'));
}
const { chromium } = playwright;

async function launchBrowser() {
  try {
    return await chromium.launch({ channel: 'chrome', headless: true });
  } catch {
    return await chromium.launch({ headless: true });
  }
}

const ONE_PIXEL_PNG = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a9uoAAAAASUVORK5CYII=',
  'base64',
);

async function installWebSocketStub(page) {
  await page.addInitScript(() => {
    window.WebSocket = class {
      static OPEN = 1;
      readyState = 1;
      constructor() {
        window.testSocket = this;
        setTimeout(() => this.onopen?.(), 0);
      }
      send() {}
      close() {}
    };
  });
}

async function assertButtonsAreTopmostAtCenter(page, selector, expectedLabels) {
  const result = await page.evaluate(sel => {
    const buttons = Array.from(document.querySelectorAll(sel));
    return buttons.map(btn => {
      const rect = btn.getBoundingClientRect();
      const cx = rect.left + rect.width / 2;
      const cy = rect.top + rect.height / 2;
      const hit = document.elementFromPoint(cx, cy);
      return {
        text: btn.textContent.trim(),
        width: rect.width,
        height: rect.height,
        hitInsideButton: Boolean(hit && (hit === btn || btn.contains(hit))),
        hitTag: hit ? hit.tagName : null,
        hitClass: hit ? String(hit.className || '') : '',
      };
    });
  }, selector);

  assert.deepEqual(
    result.map(item => item.text),
    expectedLabels,
    `expected buttons ${JSON.stringify(expectedLabels)}, got ${JSON.stringify(result)}`,
  );
  for (const item of result) {
    assert.ok(item.width > 0 && item.height > 0, `button "${item.text}" should have non-zero size`);
    assert.equal(
      item.hitInsideButton,
      true,
      `button "${item.text}" was covered at its center by <${item.hitTag} class="${item.hitClass}">`,
    );
  }
}

test('chatroom message dropdown stays clickable above subsequent AI and reaction-stamped messages', async () => {
  const browser = await launchBrowser();
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 840 }, timezoneId: 'Asia/Shanghai' });
    const deletedIds = [];
    const groupRoom = { id: 'group', type: 'group', title: '群聊窗口' };
    let messages = [
      {
        id: 'msg_aion_1',
        room_id: 'group',
        sender: 'aion',
        created_at: 1796366580,
        content: 'Aion 本次回复未完成，请重试。',
        read_receipts: [{ actor: 'user', silent_skip: true }],
      },
      {
        id: 'msg_connor_2',
        room_id: 'group',
        sender: 'connor',
        created_at: 1796366640,
        content:
          '哈哈哈哈你看，被问到心坎上，喜滋滋地就答应了。\n' +
          '但我得纠正一下——他刚才说晾出来的时候没说清楚，其实后面还有好长一段话。\n' +
          'Aion 查岗看见我，喜不喜欢不知道，反正菜单绝对不能被这行字压在底下。',
        reactions: [{ actor: 'user', emoji: '😏' }],
        read_receipts: [{ actor: 'user', silent_skip: true }],
      },
    ];

    await installWebSocketStub(page);
    await page.route('**/*', async route => {
      const req = route.request();
      const { pathname } = new URL(req.url());
      if (pathname === '/chatroom') return route.fulfill({ path: path.join(__dirname, 'static/chatroom.html') });
      if (pathname.startsWith('/static/')) return route.fulfill({ path: path.join(__dirname, pathname.slice(1)) });
      if (pathname.startsWith('/public/')) return route.fulfill({ contentType: 'image/png', body: ONE_PIXEL_PNG });
      if (pathname === '/api/chatroom/config') return route.fulfill({ json: { ai_name: 'Aion', connor_name: 'Connor' } });
      if (pathname === '/api/chatroom/rooms') return route.fulfill({ json: [groupRoom] });
      if (pathname === '/api/chatroom/rooms/group/messages') return route.fulfill({ json: messages });
      if (pathname === '/api/timeline/chat') return route.fulfill({ json: { items: [] } });
      if (pathname.startsWith('/api/chatroom/messages/') && req.method() === 'DELETE') {
        const deletedId = pathname.split('/').pop();
        deletedIds.push(deletedId);
        messages = messages.filter(m => m.id !== deletedId);
        return route.fulfill({ json: { ok: true } });
      }
      if (pathname.startsWith('/api/')) return route.fulfill({ json: {} });
      return route.fulfill({ status: 204 });
    });

    await page.goto('http://room.test/chatroom');
    await page.locator('[data-msg-id="msg_aion_1"]').waitFor();
    await page.locator('[data-msg-id="msg_connor_2"]').waitFor();

    const firstRow = page.locator('[data-msg-id="msg_aion_1"]');
    await firstRow.click();
    await firstRow.locator('.msg-menu-btn').click();
    await firstRow.locator('.msg-menu-dropdown.show').waitFor();
    assert.equal(await firstRow.evaluate(el => el.classList.contains('menu-open')), true);

    await assertButtonsAreTopmostAtCenter(
      page,
      '[data-msg-id="msg_aion_1"] .msg-menu-dropdown.show button',
      ['编辑', '重新生成', '删除'],
    );

    await firstRow.locator('.msg-menu-dropdown.show button.danger').click();
    await page.waitForFunction(() => !document.querySelector('[data-msg-id="msg_aion_1"]'));
    assert.deepEqual(deletedIds, ['msg_aion_1']);
  } finally {
    await browser.close();
  }
});

test('chatroom system-event-msg dropdown stays clickable above subsequent AI message', async () => {
  const browser = await launchBrowser();
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 840 }, timezoneId: 'Asia/Shanghai' });
    const deletedIds = [];
    const groupRoom = { id: 'group', type: 'group', title: '群聊窗口' };
    let messages = [
      {
        id: 'sys_1',
        room_id: 'group',
        sender: 'system',
        created_at: 1796366500,
        content: '系统提示：这是一条需要被删除的通知。',
      },
      {
        id: 'msg_connor_after_sys',
        room_id: 'group',
        sender: 'connor',
        created_at: 1796366640,
        content: '紧跟在系统提示后面的长消息文本，用来确认系统消息菜单不会被下面这条 AI 消息压住。',
        read_receipts: [{ actor: 'user', silent_skip: true }],
      },
    ];

    await installWebSocketStub(page);
    await page.route('**/*', async route => {
      const req = route.request();
      const { pathname } = new URL(req.url());
      if (pathname === '/chatroom') return route.fulfill({ path: path.join(__dirname, 'static/chatroom.html') });
      if (pathname.startsWith('/static/')) return route.fulfill({ path: path.join(__dirname, pathname.slice(1)) });
      if (pathname.startsWith('/public/')) return route.fulfill({ contentType: 'image/png', body: ONE_PIXEL_PNG });
      if (pathname === '/api/chatroom/config') return route.fulfill({ json: { ai_name: 'Aion', connor_name: 'Connor' } });
      if (pathname === '/api/chatroom/rooms') return route.fulfill({ json: [groupRoom] });
      if (pathname === '/api/chatroom/rooms/group/messages') return route.fulfill({ json: messages });
      if (pathname === '/api/timeline/chat') return route.fulfill({ json: { items: [] } });
      if (pathname.startsWith('/api/chatroom/messages/') && req.method() === 'DELETE') {
        const deletedId = pathname.split('/').pop();
        deletedIds.push(deletedId);
        messages = messages.filter(m => m.id !== deletedId);
        return route.fulfill({ json: { ok: true } });
      }
      if (pathname.startsWith('/api/')) return route.fulfill({ json: {} });
      return route.fulfill({ status: 204 });
    });

    await page.goto('http://room.test/chatroom');
    const sysRow = page.locator('[data-msg-id="sys_1"]');
    await sysRow.waitFor();
    await page.locator('[data-msg-id="msg_connor_after_sys"]').waitFor();

    await sysRow.click();
    await sysRow.locator('.msg-menu-btn').click();
    await sysRow.locator('.msg-menu-dropdown.show').waitFor();
    assert.equal(await sysRow.evaluate(el => el.classList.contains('menu-open')), true);

    await assertButtonsAreTopmostAtCenter(
      page,
      '[data-msg-id="sys_1"] .msg-menu-dropdown.show button',
      ['删除'],
    );

    await sysRow.locator('.msg-menu-dropdown.show button.danger').click();
    await page.waitForFunction(() => !document.querySelector('[data-msg-id="sys_1"]'));
    assert.deepEqual(deletedIds, ['sys_1']);
  } finally {
    await browser.close();
  }
});

test('private chat message dropdown stays clickable above subsequent assistant message and clears menu-open on close', async () => {
  const browser = await launchBrowser();
  try {
    const page = await browser.newPage({ viewport: { width: 390, height: 840 }, timezoneId: 'Asia/Shanghai' });
    const conv = { id: 'conv_1', title: '私聊测试' };
    const messages = [
      {
        id: 'p_ai_1',
        conv_id: 'conv_1',
        role: 'assistant',
        created_at: 1796366580,
        content: '第一条私聊回复。',
        read_receipts: [{ actor: 'user', silent_skip: true }],
      },
      {
        id: 'p_ai_2',
        conv_id: 'conv_1',
        role: 'assistant',
        created_at: 1796366640,
        content: '第二条紧随其后的多行私聊回复，用来覆盖第一条消息菜单下拉出来的区域，验证菜单仍然在最上层且可点击。',
        read_receipts: [{ actor: 'user', silent_skip: true }],
      },
    ];

    await installWebSocketStub(page);
    await page.route('**/*', async route => {
      const req = route.request();
      const { pathname } = new URL(req.url());
      if (pathname === '/chat') return route.fulfill({ path: path.join(__dirname, 'static/chat.html') });
      if (pathname.startsWith('/static/')) return route.fulfill({ path: path.join(__dirname, pathname.slice(1)) });
      if (pathname.startsWith('/public/')) return route.fulfill({ contentType: 'image/png', body: ONE_PIXEL_PNG });
      if (pathname === '/api/models') return route.fulfill({ json: { models: [{ key: 'm1', label: 'M1' }], default: 'm1' } });
      if (pathname === '/api/worldbook') return route.fulfill({ json: { user_name: '宝宝', ai_name: 'Aion' } });
      if (pathname === '/api/conversations') return route.fulfill({ json: [conv] });
      if (pathname === '/api/conversations/conv_1/messages') return route.fulfill({ json: messages });
      if (pathname === '/api/chatroom/config') return route.fulfill({ json: { ai_name: 'Aion', connor_name: 'Connor' } });
      if (pathname === '/api/sync/changes') return route.fulfill({ json: { cursor: 0, changes: [] } });
      if (pathname === '/api/proactive-companionship') return route.fulfill({ json: {} });
      if (pathname.startsWith('/api/')) return route.fulfill({ json: {} });
      return route.fulfill({ status: 204 });
    });

    await page.goto('http://chat.test/chat?conv=conv_1');
    const firstRow = page.locator('#m_p_ai_1');
    await firstRow.waitFor();
    await page.locator('#m_p_ai_2').waitFor();

    await firstRow.click();
    await firstRow.locator('.msg-dots').click();
    await page.locator('#menu_p_ai_1.show').waitFor();
    assert.equal(await firstRow.evaluate(el => el.classList.contains('menu-open')), true);

    await assertButtonsAreTopmostAtCenter(
      page,
      '#menu_p_ai_1.show button',
      ['编辑', '重新生成', '删除', '复制', '⭐ 星标'],
    );

    await page.locator('#messages').click({ position: { x: 10, y: 10 } });
    await page.waitForFunction(() => !document.querySelector('#menu_p_ai_1.show'));
    assert.equal(await firstRow.evaluate(el => el.classList.contains('menu-open')), false);
  } finally {
    await browser.close();
  }
});

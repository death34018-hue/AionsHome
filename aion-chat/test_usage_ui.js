const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const test = require('node:test');

const usageSource = fs.readFileSync(`${__dirname}/static/usage.js`, 'utf8');

function createElement(tagName, dataset = {}) {
  let childNodes = [];
  const attributes = new Map();
  const listeners = new Map();
  const node = {
    nodeType: 1,
    tagName: tagName.toUpperCase(),
    className: '',
    dataset: { ...dataset },
    style: {},
    disabled: false,
    dateTime: '',
    get children() {
      return childNodes.filter(child => child.nodeType === 1);
    },
    get textContent() {
      return childNodes.map(child => child.textContent).join('');
    },
    set textContent(value) {
      if (value === '' || value === null || value === undefined) {
        childNodes = [];
      } else {
        childNodes = [{ nodeType: 3, textContent: String(value) }];
      }
    },
    append(...items) {
      for (const item of items) {
        childNodes.push(
          typeof item === 'string' ? { nodeType: 3, textContent: item } : item,
        );
      }
    },
    replaceChildren(...items) {
      childNodes = [];
      node.append(...items);
    },
    setAttribute(name, value) {
      attributes.set(name, String(value));
    },
    getAttribute(name) {
      return attributes.has(name) ? attributes.get(name) : null;
    },
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    },
    click() {
      for (const fn of listeners.get('click') || []) fn({ target: node });
    },
  };
  return node;
}

async function flush() {
  for (let i = 0; i < 6; i++) {
    await new Promise(resolve => setImmediate(resolve));
  }
}

function mountUsagePage(apiImpl, initialStorage = {}) {
  const storage = new Map(Object.entries(initialStorage));
  const buttons = [
    createElement('button', { source: 'agy' }),
    createElement('button', { source: 'codex' }),
  ];
  const elements = {
    quotaTitle: createElement('h1'),
    quotas: createElement('div'),
    usageStatus: createElement('p'),
    updatedAt: createElement('span'),
    refreshUsage: createElement('button'),
  };
  const docListeners = new Map();
  const context = {
    Intl,
    Date,
    Math,
    Number,
    Set,
    Array,
    console,
    setInterval: () => 1,
    api: apiImpl,
    $: id => elements[id] || null,
    localStorage: {
      getItem: key => (storage.has(key) ? storage.get(key) : null),
      setItem: (key, value) => storage.set(key, String(value)),
    },
    document: {
      hidden: false,
      querySelectorAll: selector => (selector === '.switcher button' ? buttons : []),
      getElementById: id => elements[id] || null,
      createElement: tag => createElement(tag),
      addEventListener: (type, fn) => {
        if (!docListeners.has(type)) docListeners.set(type, []);
        docListeners.get(type).push(fn);
      },
    },
  };
  vm.runInNewContext(usageSource, context, { filename: 'static/usage.js' });
  return { buttons, elements, storage };
}

function findByClass(root, className) {
  const matches = [];
  for (const child of root.children) {
    if (child.className.split(/\s+/).includes(className)) matches.push(child);
    matches.push(...findByClass(child, className));
  }
  return matches;
}

test('renders all AGY quota pools directly in main panel without 4 argon special-casing', async () => {
  const updatedAt = '2026-11-24T05:00:00Z';
  const resetAt = new Date(Date.now() + 90 * 60000).toISOString();
  const { buttons, elements } = mountUsagePage(async (method, url) => {
    assert.equal(method, 'GET');
    assert.equal(url, '/api/usage');
    return {
      agy: {
        display_name: 'Aion',
        updated_at: updatedAt,
        error: null,
        groups: [
          {
            name: 'Gemini Models',
            buckets: [{ window: '5h', remaining: 82.345, reset_at: resetAt }],
          },
          {
            name: 'Claude and GPT models',
            buckets: [{ window: 'weekly', remaining: 64.5, reset_at: null }],
          },
          {
            name: 'Gemini 4 Neon',
            buckets: [{ window: '5h', remaining: 100, reset_at: null }],
          },
        ],
      },
      codex: { display_name: 'Connor', updated_at: null, error: null, groups: [] },
    };
  });

  await flush();

  assert.equal(buttons[0].textContent, 'Aion');
  assert.equal(buttons[1].textContent, 'Connor');
  assert.equal(elements.quotaTitle.textContent, 'AGY 额度');
  assert.equal(elements.usageStatus.textContent, '');

  const sections = elements.quotas.children;
  assert.equal(sections.length, 3);
  assert.deepEqual(
    sections.map(section => section.className),
    ['quota-group', 'quota-group', 'quota-group'],
  );
  assert.deepEqual(
    sections.map(section => section.children[0].textContent),
    ['Gemini', 'Claude 和 GPT', 'Gemini 4 Neon'],
  );

  const numbers = findByClass(elements.quotas, 'number').map(node => node.textContent);
  assert.deepEqual(numbers, ['82.34%', '64.50%', '100.00%']);

  const meterWidths = findByClass(elements.quotas, 'meter').map(bar => bar.children[0].style.width);
  assert.deepEqual(meterWidths, ['82.345%', '64.5%', '100%']);
});

test('shows unqueried and empty-pool status messages for AGY', async () => {
  const unqueried = mountUsagePage(async () => ({
    agy: { updated_at: null, error: null, groups: [] },
    codex: { updated_at: null, error: null, groups: [] },
  }));
  await flush();
  assert.equal(unqueried.elements.usageStatus.textContent, '尚未查询');
  assert.equal(unqueried.elements.quotas.children.length, 0);

  const emptyPools = mountUsagePage(async () => ({
    agy: { updated_at: '2026-11-24T05:00:00Z', error: null, groups: [] },
    codex: { updated_at: null, error: null, groups: [] },
  }));
  await flush();
  assert.equal(emptyPools.elements.usageStatus.textContent, '暂未返回额度');
  assert.equal(emptyPools.elements.quotas.children.length, 0);
});

test('switching to codex renders flat quota rows and persists preference', async () => {
  const { buttons, elements, storage } = mountUsagePage(async () => ({
    agy: {
      updated_at: '2026-11-24T05:00:00Z',
      error: null,
      groups: [{ name: 'Gemini Models', buckets: [{ window: '5h', remaining: 90, reset_at: null }] }],
    },
    codex: {
      updated_at: '2026-11-24T05:01:00Z',
      error: null,
      groups: [{
        name: 'Codex',
        buckets: [
          { window: '5h', remaining: 88, reset_at: null },
          { window: 'weekly', remaining: 73, reset_at: null },
        ],
      }],
    },
  }));

  await flush();
  buttons[1].click();

  assert.equal(storage.get('aion_usage_source'), 'codex');
  assert.equal(buttons[1].getAttribute('aria-pressed'), 'true');
  assert.equal(elements.quotaTitle.textContent, 'Codex CLI');
  assert.equal(elements.quotas.children.length, 2);
  assert.deepEqual(
    elements.quotas.children.map(node => node.className),
    ['quota', 'quota'],
  );
  assert.deepEqual(
    findByClass(elements.quotas, 'number').map(node => node.textContent),
    ['88%', '73%'],
  );
});

test('refresh updates AGY pools on success and retains previous pools on failure', async () => {
  const calls = [];
  let failNext = false;
  const { elements } = mountUsagePage(async (method, url) => {
    calls.push([method, url]);
    if (method === 'GET') {
      return {
        agy: {
          updated_at: '2026-11-24T05:00:00Z',
          error: null,
          groups: [{ name: 'Gemini Models', buckets: [{ window: '5h', remaining: 50, reset_at: null }] }],
        },
        codex: { updated_at: null, error: null, groups: [] },
      };
    }
    if (failNext) {
      throw new Error('network error');
    }
    return {
      updated_at: '2026-11-24T05:05:00Z',
      error: null,
      groups: [
        { name: 'Gemini Models', buckets: [{ window: '5h', remaining: 95, reset_at: null }] },
        { name: 'Claude and GPT models', buckets: [{ window: 'weekly', remaining: 80, reset_at: null }] },
      ],
    };
  });

  await flush();
  assert.equal(elements.refreshUsage.disabled, false);

  elements.refreshUsage.click();
  await flush();

  assert.deepEqual(calls, [['GET', '/api/usage'], ['POST', '/api/usage/agy/refresh']]);
  assert.equal(elements.quotas.children.length, 2);
  assert.deepEqual(
    findByClass(elements.quotas, 'number').map(node => node.textContent),
    ['95.00%', '80.00%'],
  );
  assert.equal(elements.usageStatus.textContent, '');

  failNext = true;
  elements.refreshUsage.click();
  await flush();

  assert.equal(elements.quotas.children.length, 2);
  assert.deepEqual(
    findByClass(elements.quotas, 'number').map(node => node.textContent),
    ['95.00%', '80.00%'],
  );
  assert.equal(elements.usageStatus.textContent, '用量查询未完成，请稍后再试，显示上次成功结果。');
});

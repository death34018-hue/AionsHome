const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, 'static', 'settings.html'), 'utf8');
const inlineScripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]);
assert.equal(inlineScripts.length, 3, 'Expected 3 inline script blocks in settings.html');

function createHarness(apiHandler, initialSaveDisabled) {
  const elements = new Map();
  const toasts = [];
  const errors = [];
  const puts = [];

  function makeElement(id) {
    if (!elements.has(id)) {
      elements.set(id, {
        id,
        value: '',
        checked: false,
        disabled: id === 'saveAllSettingsBtn' ? initialSaveDisabled : false,
        hidden: false,
        open: false,
        textContent: '',
        innerHTML: '',
        selectedIndex: 0,
        style: {},
        classList: { toggle() {}, add() {}, remove() {} },
        dataset: {},
        append() {},
        replaceChildren() {},
        querySelector() { return null; },
        querySelectorAll() { return []; },
        addEventListener() {},
        focus() {},
        scrollIntoView() {},
      });
    }
    return elements.get(id);
  }

  const context = {
    $: makeElement,
    document: {
      getElementById: makeElement,
      createElement: () => makeElement(`_tmp_${Math.random()}`),
      createDocumentFragment: () => ({ append() {}, appendChild() {} }),
      querySelector: () => null,
      querySelectorAll: () => [],
      addEventListener() {},
    },
    window: {
      addEventListener() {},
      AionLocalVoice: { mode: () => 'cloud', setMode() {}, available: () => false },
    },
    location: { search: '', hash: '', href: '/settings' },
    URLSearchParams,
    URL,
    localStorage: { removeItem() {} },
    connectCommonWS() {},
    showToast(msg) { toasts.push(String(msg)); },
    api(method, url, body) {
      if (method === 'PUT') puts.push({ url, body });
      return apiHandler(method, url, body);
    },
    console: { log() {}, warn() {}, error: (...args) => errors.push(args.map(a => a && a.stack ? a.stack : String(a))) },
    setTimeout,
    clearTimeout,
    AbortController,
    fetch: async () => { throw new Error('unexpected fetch'); },
  };
  context.window.document = context.document;
  vm.createContext(context);
  return { context, makeElement, toasts, errors, puts };
}

async function flush() {
  for (let i = 0; i < 6; i++) {
    await new Promise(resolve => setImmediate(resolve));
  }
}

async function testFastSettingsResponseInitializesAllFieldsAndUnlocksSave() {
  const saved = {
    gemini_key: 'g-key',
    image_gen_provider: 'flowai',
    flowai_image_model: 'gpt_image2_5_flare',
    minimax_extra_voices: [{ name: '英文成熟女性', voice_id: 'English_Graceful_Lady' }],
    tavily_api_key: 'tavily-present',
    netease_music_u: 'music-u-present',
    luckin_mcp_enabled: false,
    luckin_mcp_token: 'luckin-present',
    luckin_default_longitude: '116.401204',
    luckin_default_latitude: '40.046752',
    custom_model_routes: [
      { id: 'r1', name: 'deepseek', base_url: 'https://api.deepseek.com', api_key: 'k', models: [{ key: 'deepseek-flash', model: 'deepseek-flash' }] },
      { id: 'r2', name: 'flowWall', base_url: 'https://www.flowwall.ai/v1', api_key: 'k', models: [{ key: 'Flow-neon', model: 'gemini-neon' }] },
    ],
    agy_strip_prompt: true,
  };

  // Resolve synchronously before microtasks settle to reproduce the cross-script race.
  const harness = createHarness((method, url) => {
    if (method === 'GET' && url === '/api/settings') {
      return { then(resolve) { resolve(saved); return this; }, catch() { return this; } };
    }
    return Promise.resolve({ ok: true });
  }, true);

  for (const script of inlineScripts) {
    vm.runInContext(script, harness.context);
  }
  await flush();

  assert.equal(harness.errors.length, 0, `Unexpected init errors: ${JSON.stringify(harness.errors)}`);
  assert.equal(harness.makeElement('saveAllSettingsBtn').disabled, false, 'Save button should unlock after init');
  assert.equal(harness.context.minimaxExtraVoices.length, 1);
  assert.equal(harness.makeElement('tavilyApiKeyInput').value, 'tavily-present');
  assert.equal(harness.makeElement('neteaseMusicUInput').value, 'music-u-present');
  assert.equal(harness.makeElement('luckinMcpTokenInput').value, 'luckin-present');
  assert.equal(harness.context.customModelRoutes.length, 2);
  assert.equal(harness.makeElement('agyStripPromptInput').checked, true);
  console.log('fast settings response init test passed');
}

async function testFailedOrPendingLoadBlocksSave() {
  const failed = createHarness((method, url) => {
    if (method === 'GET' && url === '/api/settings') {
      return Promise.reject(new Error('network error'));
    }
    return Promise.resolve({ ok: true });
  }, true);

  for (const script of inlineScripts) {
    vm.runInContext(script, failed.context);
  }
  await flush();

  assert.equal(failed.makeElement('saveAllSettingsBtn').disabled, true, 'Save button must stay disabled on init failure');
  assert.ok(failed.toasts.some(t => t.includes('锁定保存')), 'Failure toast should explain save lock');

  await failed.context.saveSettings();
  assert.equal(failed.puts.length, 0, 'saveSettings must not PUT /api/settings when init failed');

  const pending = createHarness(() => new Promise(() => {}), true);
  for (const script of inlineScripts) {
    vm.runInContext(script, pending.context);
  }
  await flush();

  assert.equal(pending.makeElement('saveAllSettingsBtn').disabled, true, 'Save button must stay disabled while loading');
  await pending.context.saveSettings();
  assert.equal(pending.puts.length, 0, 'saveSettings must not PUT /api/settings before init completes');
  console.log('failed/pending load save-lock test passed');
}

(async () => {
  await testFastSettingsResponseInitializesAllFieldsAndUnlocksSave();
  await testFailedOrPendingLoadBlocksSave();
})().catch(err => {
  console.error(err);
  process.exitCode = 1;
});

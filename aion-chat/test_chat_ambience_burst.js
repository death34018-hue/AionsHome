'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');

function createBurstTestEnv({ theme = 'dark', width = 390, height = 844 } = {}) {
  const storage = new Map();
  const listeners = new Map();
  const activeRafs = new Map();
  const rafQueue = [];
  let rafSeq = 0;

  function makeElement(tag) {
    const classes = new Set();
    const attrs = {};
    const props = {};
    const children = [];
    const el = {
      tagName: tag.toUpperCase(),
      style: {
        setProperty(k, v) { props[k] = String(v); },
        removeProperty(k) { delete props[k]; },
        getPropertyValue(k) { return props[k] || ''; }
      },
      dataset: {},
      children,
      className: '',
      width: 0,
      height: 0,
      offsetTop: 0,
      offsetHeight: tag === 'header' ? 56 : 0,
      clientWidth: width,
      clientHeight: height,
      _textContent: '',
      _innerHTML: '',
      set textContent(v) { el._textContent = String(v); },
      get textContent() { return el._textContent; },
      set innerHTML(v) {
        el._innerHTML = String(v);
        if (v === '') children.length = 0;
      },
      get innerHTML() { return el._innerHTML; },
      classList: {
        add: x => classes.add(x),
        remove: x => classes.delete(x),
        toggle: (x, f) => (f ? classes.add(x) : classes.delete(x)),
        contains: x => classes.has(x)
      },
      setAttribute(k, v) { attrs[k] = String(v); },
      getAttribute(k) { return attrs[k]; },
      removeAttribute(k) { delete attrs[k]; },
      prepend(child) { children.unshift(child); },
      append(...nodes) {
        for (const node of nodes) {
          node.parentNode = el;
          children.push(node);
        }
      },
      remove() {
        if (!el.parentNode) return;
        const idx = el.parentNode.children.indexOf(el);
        if (idx >= 0) el.parentNode.children.splice(idx, 1);
        el.parentNode = null;
      },
      addEventListener() {},
      querySelector(sel) {
        if (sel === '.chat-header') return headerEl;
        return null;
      },
      querySelectorAll() { return []; },
      getContext(type) {
        if (type !== '2d') return null;
        return {
          font: '',
          textAlign: 'left',
          textBaseline: 'alphabetic',
          fillStyle: '#000',
          strokeStyle: '#000',
          lineWidth: 1,
          lineCap: 'butt',
          lineJoin: 'miter',
          globalAlpha: 1,
          globalCompositeOperation: 'source-over',
          createImageData: (w, h) => ({ width: w, height: h, data: new Uint8ClampedArray(w * h * 4) }),
          putImageData() {},
          drawImage() {},
          fillText() {},
          strokeText() {},
          getImageData(x, y, w, h) {
            const data = new Uint8ClampedArray(w * h * 4);
            // 在文字采样区域点亮若干像素，验证采样链路真实生效
            for (let py = 30; py < 70; py += 6) {
              for (let px = 40; px < w - 40; px += 6) {
                data[(py * w + px) * 4 + 3] = 255;
              }
            }
            return { width: w, height: h, data };
          },
          setTransform() {},
          clearRect() {},
          scale() {},
          translate() {},
          fillRect() {},
          beginPath() {},
          closePath() {},
          moveTo() {},
          lineTo() {},
          quadraticCurveTo() {},
          arc() {},
          fill() {},
          stroke() {},
          createRadialGradient: () => ({ addColorStop() {} }),
          createLinearGradient: () => ({ addColorStop() {} })
        };
      }
    };
    return el;
  }

  const headerEl = makeElement('header');
  headerEl.className = 'chat-header';
  headerEl.offsetHeight = 60;

  const area = makeElement('div');
  area.className = 'chat-area';
  const body = makeElement('body');
  body.dataset.theme = theme;

  let resizeCb = null;
  const doc = {
    hidden: false,
    body,
    createElement: makeElement,
    getElementById: () => null,
    querySelector: sel => (sel === '.chat-area' ? area : null),
    querySelectorAll: () => [],
    addEventListener(type, fn) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(fn);
    }
  };

  const context = {
    console, Math, Number, String, Boolean, Array, Object, JSON, Promise, RegExp,
    devicePixelRatio: 2,
    innerWidth: width,
    localStorage: {
      getItem: k => (storage.has(k) ? storage.get(k) : null),
      setItem: (k, v) => storage.set(k, String(v))
    },
    document: doc,
    matchMedia: () => ({ matches: width >= 769, addEventListener() {} }),
    ResizeObserver: class {
      constructor(cb) { resizeCb = cb; }
      observe() {}
    },
    IntersectionObserver: class { observe() {} },
    MutationObserver: class { observe() {} },
    Image: class {},
    requestAnimationFrame(cb) {
      const id = ++rafSeq;
      activeRafs.set(id, cb);
      rafQueue.push({ id, cb });
      return id;
    },
    cancelAnimationFrame(id) {
      activeRafs.delete(id);
    },
    setTimeout: () => 1,
    clearTimeout() {},
    addEventListener() {}
  };
  context.window = context;
  context.window.AionAmbienceSync = { save() {} };

  vm.createContext(context);
  vm.runInContext(fs.readFileSync(path.join(__dirname, 'static/chat-ambience.js'), 'utf8'), context);
  resizeCb?.();

  const burstLayer = area.children.find(c => c.className === 'chat-ambience-burst-layer');
  const burstCanvas = burstLayer.children.find(c => c.className === 'chat-ambience-burst-canvas');
  const bannerHost = burstLayer.children.find(c => c.className === 'chat-ambience-banner-host');
  const burstCtx = burstCanvas.getContext('2d');

  let simNow = 100;
  function stepFrames(totalSeconds, stepMs = 80) {
    const endAt = simNow + totalSeconds * 1000;
    while (simNow <= endAt && rafQueue.length) {
      const batch = rafQueue.splice(0, rafQueue.length);
      for (const item of batch) {
        if (activeRafs.has(item.id)) {
          activeRafs.delete(item.id);
          item.cb(simNow);
        }
      }
      simNow += stepMs;
    }
  }

  function triggerVisibility(hidden) {
    doc.hidden = hidden;
    for (const fn of listeners.get('visibilitychange') || []) fn();
  }

  return {
    api: context.window.AionChatAmbience,
    burstCanvas,
    burstCtx,
    bannerHost,
    activeRafs,
    stepFrames,
    triggerVisibility
  };
}

test('all three bursts run ~30s and release canvas and rAF upon completion', () => {
  for (const [burstName, text] of [
    ['fireworks', '生日快乐'],
    ['confetti', '恭贺新春'],
    ['meteor', '']
  ]) {
    const env = createBurstTestEnv();
    env.api.applyRemote({ burst: burstName, burst_text: text });
    assert.ok(env.burstCanvas.width > 0 && env.burstCanvas.height > 0, `${burstName} did not size canvas`);
    assert.ok(env.activeRafs.size > 0, `${burstName} did not schedule rAF`);

    // 25 秒时仍处于 30 秒播放周期内
    env.stepFrames(25);
    assert.ok(env.activeRafs.size > 0, `${burstName} ended too early before 25s`);
    assert.ok(env.burstCanvas.width > 0, `${burstName} released canvas before 25s`);

    // 超过 33 秒后应已彻底收尾并释放画布和 rAF
    env.stepFrames(10);
    assert.equal(env.activeRafs.size, 0, `${burstName} rAF still active after completion`);
    assert.equal(env.burstCanvas.width, 0, `${burstName} burstCanvas.width not zeroed`);
    assert.equal(env.burstCanvas.height, 0, `${burstName} burstCanvas.height not zeroed`);
    assert.equal(env.bannerHost.children.length, 0, `${burstName} banner not cleaned up`);
    assert.equal(env.burstCtx.globalCompositeOperation, 'source-over', `${burstName} composite op leaked`);
  }
});

test('confetti docks banner below header mid-show and uses safe textContent', () => {
  const env = createBurstTestEnv();
  const payload = '<b>新春</b>';
  env.api.applyRemote({ burst: 'confetti', burst_text: payload });

  assert.equal(env.bannerHost.children.length, 1);
  const banner = env.bannerHost.children[0];
  assert.ok(banner.textContent.includes(payload));

  env.stepFrames(1.2);
  const popTransform = banner.style.transform;
  assert.equal(banner.style.opacity, '1');

  // 4.5 秒后应已吸附到顶栏下方，纵坐标明显小于开场居中位置
  env.stepFrames(3.6);
  const dockTransform = banner.style.transform;
  assert.notEqual(dockTransform, popTransform);
  const popY = Number(/translateY\(([-\d.]+)px\)/.exec(popTransform)[1]);
  const dockY = Number(/translateY\(([-\d.]+)px\)/.exec(dockTransform)[1]);
  assert.ok(dockY < popY && dockY >= 60, `unexpected dockY=${dockY} vs popY=${popY}`);

  // 播完后彻底清理
  env.stepFrames(30);
  assert.equal(env.bannerHost.children.length, 0);
});

test('hiding page immediately stops rAF, zeroes burstCanvas, and removes active banner', () => {
  const env = createBurstTestEnv();
  env.api.applyRemote({ burst: 'confetti', burst_text: '周年快乐' });
  env.stepFrames(1);
  assert.ok(env.activeRafs.size > 0);
  assert.ok(env.burstCanvas.width > 0);
  assert.equal(env.bannerHost.children.length, 1);

  env.triggerVisibility(true);
  assert.equal(env.activeRafs.size, 0);
  assert.equal(env.burstCanvas.width, 0);
  assert.equal(env.burstCanvas.height, 0);
  assert.equal(env.bannerHost.children.length, 0);
});

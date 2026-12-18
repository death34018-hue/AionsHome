const assert = require('node:assert/strict');
const { test } = require('node:test');
const { populate } = require('./static/tts-voices.js');

function selectElement() {
  const doc = { createElement: tag => ({ tag, children: [], appendChild(n) { this.children.push(n); } }) };
  return {
    ...doc.createElement('select'), ownerDocument: doc,
    replaceChildren() { this.children = []; },
    get options() { return this.children.flatMap(n => n.tag === 'optgroup' ? n.children : [n]); },
  };
}
const voices = [
  { uri: 'speech:existing', customName: '原来的声音' },
  { uri: 'minimax:CloneVoice001', customName: 'MiniMax · 配置中的 AI' },
  { uri: 'edge:zh-CN-XiaoxiaoNeural', customName: 'Edge 免费 · 晓晓 · 女声' },
];

test('chat/theater picker keeps either saved route and labels both', () => {
  const select = selectElement();
  for (const voice of voices) {
    assert.equal(populate(select, voices, voice.uri), voice.uri);
  }
  assert.deepEqual(select.children.map(n => n.label), ['硅基流动', 'MiniMax', 'Edge 免费']);
  assert.equal(select.options[1].textContent, 'MiniMax · 配置中的 AI');
  assert.equal(select.options[2].textContent, 'Edge 免费 · 晓晓 · 女声');
});

test('provider outage does not silently switch the saved route', () => {
  const select = selectElement();
  assert.equal(populate(select, [voices[2]], voices[0].uri), voices[0].uri);
  assert.equal(select.options.length, 2);
  assert.equal(populate(select, [voices[2]], ''), voices[2].uri);
});

test('removing a free favorite clears the selection without choosing a paid voice', () => {
  const select = selectElement();
  assert.equal(populate(select, [voices[0]], voices[2].uri), '');
  assert.equal(select.options.length, 2);
});

test('renamed siliconflow voice shows custom alias while preserving selected uri', () => {
  const select = selectElement();
  const renamed = [
    { uri: 'speech:existing', customName: '温柔男声', originalName: 'speech:existing', alias: '温柔男声' },
    voices[1],
  ];
  assert.equal(populate(select, renamed, 'speech:existing'), 'speech:existing');
  assert.equal(select.options[0].value, 'speech:existing');
  assert.equal(select.options[0].textContent, '硅基流动 · 温柔男声');
});

const test = require('node:test');
const assert = require('node:assert/strict');
const T = require('../transcript.js');

test('speakerLayout places user on right and marks spectator role only when watching', () => {
  const watchingGame = { players: ['aion', 'connor'] };
  const playingGame = { players: ['user', 'aion'] };

  assert.deepEqual(T.speakerLayout('user', watchingGame), {
    isRight: true,
    role: '桌边观战',
    tone: 'user',
  });
  assert.deepEqual(T.speakerLayout('user', playingGame), {
    isRight: true,
    role: '',
    tone: 'user',
  });
  assert.deepEqual(T.speakerLayout('aion', watchingGame), {
    isRight: false,
    role: '',
    tone: 'aion',
  });
  assert.deepEqual(T.speakerLayout('connor', watchingGame), {
    isRight: false,
    role: '',
    tone: 'connor',
  });
});

test('formatMessageStamp handles pre-break shot 0, positive shots, missing fields, and multiRack', () => {
  const ts = 1796877252; // 2026-12-10 12:34:12 +08:00
  assert.equal(T.formatMessageStamp({ rack: 1, shot: 0, created_at: ts }, false), '开球前 · 12:34');
  assert.equal(T.formatMessageStamp({ rack: 2, shot: 14, created_at: ts }, true), '第 2 局 · 第 14 杆 · 12:34');
  assert.equal(T.formatMessageStamp({ rack: 1 }, false), '');
  assert.equal(T.formatMessageStamp({ rack: 1, shot: 5 }, false), '第 5 杆');
});

test('filterMessages filters by rack or returns all messages', () => {
  const messages = [
    { id: '1', rack: 1, text: 'a' },
    { id: '2', rack: 2, text: 'b' },
    { id: '3', rack: 1, text: 'c' },
  ];
  assert.deepEqual(T.filterMessages(messages, 'all').map(m => m.id), ['1', '2', '3']);
  assert.deepEqual(T.filterMessages(messages, 1).map(m => m.id), ['1', '3']);
  assert.deepEqual(T.filterMessages(messages, 2).map(m => m.id), ['2']);
});

test('summarizeMatch handles completed single game and legacy/incomplete games safely', () => {
  const single = T.summarizeMatch({
    players: ['aion', 'connor'],
    names: { user: '小鬣狗', aion: 'Aion', connor: 'Connor' },
    score: [1, 0],
    rack: 1,
    match: { format: 'single', status: 'completed', winner: 0 },
    state: {
      shotCount: 28,
      groups: ['solids', 'stripes'],
      result: { winner: 0, reason: '合法打进最后的黑八' },
    },
    potted_balls: [[7, 1, 8], [13, 14]],
    result_reports: [{ rack: 1, winner: 0, shots: 28, reason: '合法打进最后的黑八' }],
    messages: [{ rack: 1, shot: 0, created_at: 1796877252 }],
  });
  assert.equal(single.winnerSeat, 0);
  assert.equal(single.formatLabel, '单局制 · 28 杆');
  assert.equal(single.outcomeText, 'Aion 获胜 · 合法打进最后的黑八');
  assert.deepEqual(single.groups, ['全色', '花色']);
  assert.deepEqual(single.racks, [1]);

  const legacy = T.summarizeMatch({
    players: ['user', 'aion'],
    score: [0, 0],
    status: 'paused',
    rack: 1,
    messages: [],
  });
  assert.equal(legacy.winnerSeat, null);
  assert.equal(legacy.outcomeText, '对局暂停中');
  assert.deepEqual(legacy.pottedBalls, [[], []]);
});

test('wrapTextLines preserves explicit blank lines and wraps CJK + ASCII text within width', () => {
  const measure = str => Array.from(str).reduce((sum, ch) => sum + (/[\x00-\x7f]/.test(ch) ? 10 : 20), 0);
  const lines = T.wrapTextLines('第一段哈哈\n\nHello world 测试换行', 100, measure);
  assert.equal(lines[0], '第一段哈哈');
  assert.equal(lines[1], '');
  assert.ok(lines.length >= 4);
  for (const line of lines) {
    assert.ok(measure(line) <= 100, `Line exceeded maxWidth: ${line}`);
  }
});

test('computeExportScale stays crisp at 2x for normal height and caps safely for very tall transcripts', () => {
  assert.equal(T.computeExportScale(2400, 2, 14000), 2);
  assert.equal(T.computeExportScale(10000, 2, 14000), 1.4);
  assert.equal(T.computeExportScale(20000, 2, 14000), 1);
});

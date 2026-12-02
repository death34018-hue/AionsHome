const assert = require('assert');
const mr = require('./static/message-reactions.js');

// 1. Emoji wins over read receipt for the same actor (mutually exclusive)
{
  const items = mr.buildBadgeItems(
    {
      id: 'm1',
      reactions: [{ actor: 'aion', emoji: '💗' }],
      read_receipts: [{ actor: 'aion', silent_skip: true }],
    },
    { aion: 'Aion', connor: 'Connor' }
  );
  assert.strictEqual(items.length, 1);
  assert.strictEqual(items[0].actor, 'aion');
  assert.strictEqual(items[0].kind, 'emoji');
  assert.strictEqual(items[0].emoji, '💗');
}

// 2. Normal read without silent_skip produces no badge
{
  const items = mr.buildBadgeItems(
    {
      id: 'm2',
      reactions: [],
      read_receipts: [{ actor: 'aion', silent_skip: false }],
    },
    { aion: 'Aion' }
  );
  assert.strictEqual(items.length, 0);
  assert.strictEqual(mr.renderFooterHtml({ id: 'm2', reactions: [], read_receipts: [{ actor: 'aion', silent_skip: false }] }), '');
}

// 3. Group chat mixed: Aion silent-skip (green 已读) + Connor emoji (blue 🐶)
{
  const msg = {
    id: 'cm1',
    reactions: [{ actor: 'connor', emoji: '🐶' }],
    read_receipts: [{ actor: 'aion', silent_skip: true }],
  };
  const items = mr.buildBadgeItems(msg, { aion: 'Aion', connor: 'Connor' });
  assert.strictEqual(items.length, 2);
  assert.strictEqual(items[0].actor, 'aion');
  assert.strictEqual(items[0].kind, 'read');
  assert.strictEqual(items[0].text, '已读');
  assert.strictEqual(items[1].actor, 'connor');
  assert.strictEqual(items[1].kind, 'emoji');
  assert.strictEqual(items[1].emoji, '🐶');

  const html = mr.renderFooterHtml(msg, { aion: 'Aion', connor: 'Connor' });
  assert.ok(html.includes('actor-aion kind-read'));
  assert.ok(html.includes('>已读<'));
  assert.ok(html.includes('actor-connor kind-emoji'));
  assert.ok(html.includes('>🐶<'));
}

// 4. Both actors emoji -> both rendered in Aion(green) then Connor(blue) order
{
  const items = mr.buildBadgeItems(
    {
      id: 'cm2',
      reactions: [
        { actor: 'connor', emoji: '😏' },
        { actor: 'aion', emoji: '💗' },
      ],
      read_receipts: [],
    },
    { aion: 'Aion', connor: 'Connor' }
  );
  assert.deepStrictEqual(
    items.map(i => `${i.actor}:${i.emoji}`),
    ['aion:💗', 'connor:😏']
  );
}

// 5. AI message: user emoji (bottom-left) + user '已阅' watermark stamp (bottom-right) can coexist
{
  const aiMsg = {
    id: 'ai_1',
    role: 'assistant',
    reactions: [{ actor: 'user', emoji: '🙄' }],
    read_receipts: [{ actor: 'user', silent_skip: true }],
  };
  const state = mr.getUserState(aiMsg);
  assert.strictEqual(state.emoji, '🙄');
  assert.strictEqual(state.stamped, true);

  const emojiHtml = mr.renderAiEmojiFooterHtml(aiMsg, 'Ithil', {
    onClickAttr: "openAiEmojiPicker(event,'ai_1')",
  });
  assert.ok(emojiHtml.includes('ai-user-reaction-strip'));
  assert.ok(emojiHtml.includes('actor-user kind-emoji'));
  assert.ok(emojiHtml.includes('>🙄<'));

  const stampHtml = mr.renderAiReadStampHtml(aiMsg, 'Ithil', { isNew: true });
  assert.ok(stampHtml.includes('user-read-stamp is-new'));
  assert.ok(stampHtml.includes('>已阅<'));

  // User actor items do not leak into AI-to-user badge list
  assert.strictEqual(mr.buildBadgeItems(aiMsg, { aion: 'Aion', connor: 'Connor' }).length, 0);
}

console.log('test_message_reactions_ui.js PASSED');

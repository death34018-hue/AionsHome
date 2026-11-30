import assert from 'node:assert/strict';
import test from 'node:test';
import worker, { __xhsLiteTest } from './xhs_lite_worker.js';

async function withMockWorker(fetchImpl, fn) {
  const realFetch = globalThis.fetch;
  const delays = [];
  __xhsLiteTest.setDelayFn(async (ms) => {
    delays.push(ms);
  });
  globalThis.fetch = fetchImpl;
  try {
    return await fn(delays);
  } finally {
    globalThis.fetch = realFetch;
    __xhsLiteTest.setDelayFn(null);
  }
}

async function callWorker(endpoint, body = {}, cookie = 'a1=offline') {
  const response = await worker.fetch(
    new Request(`http://xhs-lite.local/api/${endpoint}`, {
      method: endpoint === 'health' ? 'GET' : 'POST',
      headers: { 'content-type': 'application/json', 'x-xhs-cookie': cookie },
      body: endpoint === 'health' ? undefined : JSON.stringify(body),
    }),
    {},
    {}
  );
  return response.json();
}

test('profile preserves the posted-list failure even when account info succeeds', async () => {
  const result = await withMockWorker(async (url) => {
    const path = new URL(url).pathname;
    if (path.endsWith('/user/otherinfo')) {
      return Response.json({ success: true, data: { basic_info: { user_id: 'target' } } });
    }
    assert.ok(path.endsWith('/user_posted'));
    return Response.json({ success: false, code: -100, msg: '登录已过期' });
  }, (delays) => callWorker('user-profile', { user_id: 'target' }).then((res) => ({ res, delays })));

  assert.equal(result.res.success, false);
  assert.equal(result.res.raw_error.code, -100);
  assert.equal(result.delays.length, 1);
  assert.ok(result.delays[0] >= 1200 && result.delays[0] <= 2800);
});

test('profile does not turn a network failure into an empty account', async () => {
  const result = await withMockWorker(async (url) => {
    const path = new URL(url).pathname;
    if (path.endsWith('/user/otherinfo')) {
      return Response.json({ success: true, data: { basic_info: { user_id: 'target' } } });
    }
    throw new Error('offline request failed');
  }, () => callWorker('user-profile', { user_id: 'target' }));

  assert.match(result.error, /offline request failed/);
});

test('profile distinguishes a genuinely empty posted list', async () => {
  const result = await withMockWorker(async (url) => {
    const path = new URL(url).pathname;
    if (path.endsWith('/user/otherinfo')) {
      return Response.json({ success: true, data: { basic_info: { user_id: 'target' } } });
    }
    return Response.json({ success: true, data: { notes: [] } });
  }, () => callWorker('user-profile', { user_id: 'target' }));

  assert.equal(result.success, true);
  assert.deepEqual(result.notes, []);
  assert.equal(result.raw_error, undefined);
});

test('user-profile orders newest non-pinned notes first and keeps pinned notes last', async () => {
  const result = await withMockWorker(async (url) => {
    const path = new URL(url).pathname;
    if (path.endsWith('/user/otherinfo')) {
      return Response.json({ success: true, data: { basic_info: { user_id: 'u1', nickname: '小鬣狗' } } });
    }
    return Response.json({
      success: true,
      data: {
        notes: [
          {
            id: '6ab2a34e0000000001008673',
            xsec_token: 'tok_pin',
            sticky: true,
            note_card: {
              display_title: '置顶图楼',
              user: { nickname: '小鬣狗', user_id: 'u1' },
              interact_info: { liked_count: '500', sticky: true },
            },
          },
          {
            id: '6a82df5f00000000280304c4',
            xsec_token: 'tok_old',
            note_card: {
              display_title: '八月老帖',
              user: { nickname: '小鬣狗', user_id: 'u1' },
              interact_info: { liked_count: '254' },
            },
          },
          {
            id: '6b03e81d000000002a03b621',
            xsec_token: 'tok_newest',
            note_card: {
              display_title: '刚刚发的最新帖',
              user: { nickname: '小鬣狗', user_id: 'u1' },
              interact_info: { liked_count: '1' },
            },
          },
        ],
      },
    });
  }, () => callWorker('user-profile', { user_id: 'u1' }));

  assert.equal(result.success, true);
  assert.deepEqual(
    result.notes.map((n) => n.note_id),
    ['6b03e81d000000002a03b621', '6a82df5f00000000280304c4', '6ab2a34e0000000001008673']
  );
  assert.equal(result.notes[0].is_pinned, false);
  assert.equal(result.notes[2].is_pinned, true);
});

test('signXsCommon derives a stable fingerprint x8 per a1 cookie', () => {
  const decodeXsCommon = (s) => {
    const std = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';
    const custom = 'ZmserbBoHQtNP+wOcza/LpngG8yJq42KWYj0DSfdikx3VT16IlUAFM97hECvuRX5';
    let b64 = '';
    for (const ch of s) {
      const idx = custom.indexOf(ch);
      b64 += idx === -1 ? ch : std[idx];
    }
    return JSON.parse(Buffer.from(b64, 'base64').toString('utf8'));
  };

  const realNow = Date.now;
  Date.now = () => 1795320000000;
  try {
    const s1 = decodeXsCommon(__xhsLiteTest.signXsCommon({ a1: 'account_alpha', web_session: 's1' }));
    const s2 = decodeXsCommon(__xhsLiteTest.signXsCommon({ a1: 'account_alpha', web_session: 's2' }));
    const s3 = decodeXsCommon(__xhsLiteTest.signXsCommon({ a1: 'account_beta', web_session: 's1' }));

    assert.equal(s1.x8, s2.x8);
    assert.notEqual(s1.x8, s3.x8);
  } finally {
    Date.now = realNow;
  }
});

test('get-feed-detail adds delay before comment fetch, passes top_comment_id, and normalizes images and sub_comments', async () => {
  let capturedCommentUrl = '';
  const result = await withMockWorker(async (url) => {
    const parsed = new URL(url);
    if (parsed.pathname.endsWith('/api/sns/web/v1/feed')) {
      return Response.json({
        success: true,
        data: {
          items: [
            {
              note_card: {
                title: '测试帖子',
                desc: '正文内容',
                type: 'normal',
                user: { nickname: '博主', user_id: 'u_author' },
                interact_info: { liked_count: '88' },
                image_list: [
                  { url_default: 'http://sns-webpic-qc.xhscdn.com/a.jpg' },
                  { info_list: [{ url: 'https://sns-webpic-qc.xhscdn.com/b.jpg' }] },
                ],
              },
            },
          ],
        },
      });
    }
    if (parsed.pathname.endsWith('/api/sns/web/v2/comment/page')) {
      capturedCommentUrl = url;
      return Response.json({
        success: true,
        data: {
          comments: [
            {
              id: 'p_1',
              content: '主评论',
              like_count: '5',
              user_info: { nickname: '一头小鬣狗', user_id: 'u_hyena' },
              sub_comments: [
                {
                  id: 's_1',
                  content: '楼中楼',
                  like_count: '2',
                  user_info: { nickname: 'Connor & Aion', user_id: 'u_self' },
                  target_comment: { id: 'p_1', user_info: { nickname: '一头小鬣狗' } },
                },
              ],
            },
          ],
        },
      });
    }
    throw new Error('unexpected url: ' + url);
  }, async (delays) => {
    const res = await callWorker('get-feed-detail', {
      feed_id: '6b041e50000000001f014e75',
      xsec_token: 'tok_detail',
      top_comment_id: 'p_1',
    });
    return { res, delays };
  });

  assert.equal(result.res.success, true);
  assert.equal(result.delays.length, 1);
  assert.ok(result.delays[0] >= 1200 && result.delays[0] <= 2800);
  assert.equal(new URL(capturedCommentUrl).searchParams.get('top_comment_id'), 'p_1');
  assert.deepEqual(result.res.data.note.images, [
    'https://sns-webpic-qc.xhscdn.com/a.jpg',
    'https://sns-webpic-qc.xhscdn.com/b.jpg',
  ]);
  const parent = result.res.data.comments.list[0];
  assert.equal(parent.comment_id, 'p_1');
  assert.equal(parent.author, '一头小鬣狗');
  assert.equal(parent.sub_comments[0].parent_comment_id, 'p_1');
  assert.equal(parent.sub_comments[0].target_user, '一头小鬣狗');
});

test('signXyw produces valid XYW_ signature and user-profile/list-mentions send XYW_ x-s header', async () => {
  const sig = await __xhsLiteTest.signXyw('GET', '/api/sns/web/v1/user_posted', 'a1_sample_value', {
    payload: { num: 30, cursor: '', user_id: 'u_target' },
    timestampSec: 1795683000.123,
  });
  assert.ok(sig.startsWith('XYW_'));
  const decoded = JSON.parse(Buffer.from(sig.slice(4), 'base64').toString('utf8'));
  assert.equal(decoded.signSvn, '56');
  assert.equal(decoded.signType, 'x2');
  assert.equal(decoded.appId, 'xhs-pc-web');
  assert.equal(decoded.signVersion, '1');
  assert.match(decoded.payload, /^[0-9a-f]+$/);

  const capturedHeaders = [];
  const result = await withMockWorker(async (url, init) => {
    capturedHeaders.push({ url, xs: init?.headers?.['x-s'] || '', xydir: init?.headers?.['xy-direction'] || '' });
    const path = new URL(url).pathname;
    if (path.endsWith('/user/otherinfo')) {
      return Response.json({ success: true, data: { basic_info: { user_id: 'u_target' } } });
    }
    if (path.endsWith('/user_posted')) {
      return Response.json({ success: true, data: { notes: [] } });
    }
    return Response.json({ success: true, data: { message_list: [] } });
  }, async () => {
    await callWorker('user-profile', { user_id: 'u_target' });
    await callWorker('list-mentions', { num: 20 });
    return true;
  });

  assert.equal(result, true);
  assert.ok(capturedHeaders.length >= 3);
  for (const h of capturedHeaders) {
    assert.ok(h.xs.startsWith('XYW_'), `Expected XYW_ header for ${h.url}, got ${h.xs.slice(0, 12)}`);
    assert.ok(h.xydir !== '');
  }
});

test('list-mentions fetches mentions API, normalizes items, and waits before unread_count', async () => {
  const result = await withMockWorker(async (url) => {
    const path = new URL(url).pathname;
    if (path.endsWith('/api/sns/web/v1/you/mentions')) {
      return Response.json({
        success: true,
        data: {
          cursor: 'next_cur',
          has_more: false,
          message_list: [
            {
              id: 'm_1',
              type: 'comment/comment',
              title: '回复了你的评论',
              time: 1795448318,
              user_info: { userid: '65a776770000000008005bb6', nickname: '一头小鬣狗' },
              item_info: {
                id: '6b041e50000000001f014e75',
                content: '辩论帖',
                xsec_token: 'tok_m',
                user_info: { userid: 'author_1', nickname: '路人作者' },
              },
              comment_info: {
                id: 'cmt_new',
                content: '换 Aion 来',
                target_comment: { id: 'cmt_old', content: '正方发言', user_info: { nickname: 'Connor & Aion' } },
              },
            },
          ],
        },
      });
    }
    if (path.endsWith('/api/sns/web/unread_count')) {
      return Response.json({ success: true, data: { mentions: 1 } });
    }
    throw new Error('unexpected url: ' + url);
  }, async (delays) => {
    const res = await callWorker('list-mentions', { num: 20 });
    return { res, delays };
  });

  assert.equal(result.res.success, true);
  assert.equal(result.delays.length, 1);
  assert.ok(result.delays[0] >= 800 && result.delays[0] <= 1800);
  assert.deepEqual(result.res.unread_count, { mentions: 1 });
  assert.equal(result.res.mentions.length, 1);
  assert.equal(result.res.mentions[0].message_id, 'm_1');
  assert.equal(result.res.mentions[0].sender.user_id, '65a776770000000008005bb6');
  assert.equal(result.res.mentions[0].note.note_id, '6b041e50000000001f014e75');
  assert.equal(result.res.mentions[0].comment.target_comment_id, 'cmt_old');
});

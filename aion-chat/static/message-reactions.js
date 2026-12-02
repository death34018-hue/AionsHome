(function (globalScope) {
  const QUICK_EMOJIS = ['💗', '😂', '🙄', '😡', '🥹', '😏', '👍', '🐶', '🫣', '🔥'];
  let activePickerEl = null;
  let activePickerCleanup = null;

  function escAttr(str) {
    return String(str == null ? '' : str)
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function normalizeActor(actor) {
    const value = String(actor || '').trim().toLowerCase();
    if (value === 'user') return 'user';
    return value === 'connor' ? 'connor' : 'aion';
  }

  function getUserState(msg) {
    const reactions = Array.isArray(msg?.reactions) ? msg.reactions : [];
    const reads = Array.isArray(msg?.read_receipts) ? msg.read_receipts : [];
    let emoji = '';
    for (const item of reactions) {
      if (item && normalizeActor(item.actor) === 'user' && item.emoji) {
        emoji = String(item.emoji).trim();
      }
    }
    let stamped = false;
    for (const item of reads) {
      if (item && normalizeActor(item.actor) === 'user' && item.silent_skip) {
        stamped = true;
      }
    }
    return { emoji, stamped };
  }

  /**
   * Build ordered bottom-right badges for a user message (from AI actors).
   * Per actor:
   * - Emoji reaction wins over "已读" (mutually exclusive).
   * - Plain "已读" only appears when silent_skip === true and no emoji was set by that actor.
   */
  function buildBadgeItems(msg, actorLabels) {
    const labels = actorLabels || {};
    const reactions = Array.isArray(msg?.reactions) ? msg.reactions : [];
    const reads = Array.isArray(msg?.read_receipts) ? msg.read_receipts : [];

    const emojiByActor = {};
    for (const item of reactions) {
      if (!item || !item.emoji) continue;
      const actor = normalizeActor(item.actor);
      if (actor === 'user') continue;
      emojiByActor[actor] = String(item.emoji).trim();
    }

    const silentByActor = {};
    for (const item of reads) {
      if (!item) continue;
      const actor = normalizeActor(item.actor);
      if (actor === 'user') continue;
      if (item.silent_skip) silentByActor[actor] = true;
    }

    const items = [];
    for (const actor of ['aion', 'connor']) {
      const displayName = String(labels[actor] || (actor === 'connor' ? 'Connor' : 'Aion'));
      if (emojiByActor[actor]) {
        items.push({
          actor,
          kind: 'emoji',
          emoji: emojiByActor[actor],
          key: `${actor}:emoji:${emojiByActor[actor]}`,
          label: `${displayName} 贴了 ${emojiByActor[actor]}`,
        });
      } else if (silentByActor[actor]) {
        items.push({
          actor,
          kind: 'read',
          text: '已读',
          key: `${actor}:read`,
          label: `${displayName} 已读未回`,
        });
      }
    }
    return items;
  }

  function renderBadgeHtml(item, isNew) {
    const animClass = isNew ? ' is-new' : '';
    const content = item.kind === 'emoji' ? escAttr(item.emoji) : escAttr(item.text || '已读');
    return (
      `<span class="msg-reaction-badge actor-${item.actor} kind-${item.kind}${animClass}" ` +
      `data-actor="${item.actor}" data-kind="${item.kind}" data-badge-key="${escAttr(item.key)}" ` +
      `title="${escAttr(item.label)}" aria-label="${escAttr(item.label)}">${content}</span>`
    );
  }

  function renderFooterHtml(msg, actorLabels, previousKeys) {
    const items = buildBadgeItems(msg, actorLabels);
    if (!items.length) return '';
    const prev = previousKeys instanceof Set ? previousKeys : null;
    const msgId = msg?.id ? String(msg.id) : '';
    const hasEmoji = items.some(it => it.kind === 'emoji');
    const stripClass = `msg-reaction-strip${hasEmoji ? ' has-emoji' : ' read-only'}`;
    const badgesHtml = items
      .map(item => renderBadgeHtml(item, prev ? !prev.has(item.key) : false))
      .join('');
    return `<div class="${stripClass}" data-reaction-msg-id="${escAttr(msgId)}">${badgesHtml}</div>`;
  }

  /**
   * Render bottom-left user emoji badge on an AI message (silent reaction).
   */
  function renderAiEmojiFooterHtml(msg, userLabel, opts) {
    const { emoji } = getUserState(msg);
    if (!emoji) return '';
    const msgId = msg?.id ? String(msg.id) : '';
    const name = String(userLabel || '你');
    const isNew = Boolean(opts?.isNew);
    const onClickExpr = opts?.onClickAttr ? ` onclick="${escAttr(opts.onClickAttr)}"` : '';
    const key = `user:emoji:${emoji}`;
    return (
      `<div class="msg-reaction-strip ai-user-reaction-strip has-emoji" data-reaction-msg-id="${escAttr(msgId)}">` +
      `<button type="button" class="msg-reaction-badge actor-user kind-emoji${isNew ? ' is-new' : ''}" ` +
      `data-actor="user" data-kind="emoji" data-badge-key="${escAttr(key)}" ` +
      `title="${escAttr(`${name} 贴了 ${emoji}（点击修改）`)}" aria-label="${escAttr(`${name} 贴了 ${emoji}`)}"${onClickExpr}>` +
      `${escAttr(emoji)}</button></div>`
    );
  }

  /**
   * Render the watermark-style '已阅' seal behind the bottom-right of an AI message.
   */
  function renderAiReadStampHtml(msg, userLabel, opts) {
    const { stamped } = getUserState(msg);
    if (!stamped) return '';
    const name = String(userLabel || '你');
    const isNew = Boolean(opts?.isNew);
    return (
      `<div class="user-read-stamp${isNew ? ' is-new' : ''}" data-user-read-stamp="1" ` +
      `aria-label="${escAttr(`${name}已阅`)}" title="${escAttr(`${name}已阅`)}">` +
      `<span class="user-read-stamp-text">已阅</span></div>`
    );
  }

  function isUserMessage(msg, rowEl) {
    if (msg?.role === 'user' || msg?.sender === 'user') return true;
    if (rowEl?.classList?.contains('user')) return true;
    return false;
  }

  function patchAiRow(rowEl, msg, opts) {
    if (!rowEl || !msg) return;
    const host =
      rowEl.querySelector('.msg-content') ||
      rowEl.querySelector('.msg-body') ||
      rowEl;
    const userLabel = opts?.userLabel || '你';
    const { emoji, stamped } = getUserState(msg);

    // 1. Bottom-left user emoji badge
    const existingStrip = host.querySelector('.ai-user-reaction-strip');
    const prevKey = existingStrip?.querySelector('.msg-reaction-badge')?.dataset?.badgeKey || '';
    const nextKey = emoji ? `user:emoji:${emoji}` : '';
    const nextEmojiHtml = renderAiEmojiFooterHtml(msg, userLabel, {
      isNew: Boolean(nextKey && nextKey !== prevKey),
      onClickAttr: opts?.emojiClickAttr || '',
    });
    if (!nextEmojiHtml) {
      if (existingStrip) existingStrip.remove();
    } else {
      const tpl = document.createElement('template');
      tpl.innerHTML = nextEmojiHtml;
      const nextEl = tpl.content.firstElementChild;
      if (existingStrip) {
        existingStrip.replaceWith(nextEl);
      } else {
        host.appendChild(nextEl);
      }
    }

    // 2. Bottom-right watermark '已阅' stamp behind AI text
    const existingStamp = host.querySelector('.user-read-stamp');
    if (!stamped) {
      if (existingStamp) existingStamp.remove();
    } else if (!existingStamp) {
      const tpl = document.createElement('template');
      tpl.innerHTML = renderAiReadStampHtml(msg, userLabel, { isNew: true });
      const nextStamp = tpl.content.firstElementChild;
      host.insertBefore(nextStamp, host.firstChild);
    }

    // 3. Sync action bar button active states
    const emojiBtn = rowEl.querySelector('.msg-user-emoji-btn');
    if (emojiBtn) {
      emojiBtn.classList.toggle('active', Boolean(emoji));
      emojiBtn.title = emoji ? `已贴 ${emoji}（点击修改或取消）` : '贴表情';
    }
    const stampBtn = rowEl.querySelector('.msg-user-stamp-btn');
    if (stampBtn) {
      stampBtn.classList.toggle('active', stamped);
      stampBtn.title = stamped ? '取消「已阅」章' : '盖上「已阅」章并通知对方';
    }
  }

  function patchRow(rowEl, msg, actorLabels, opts) {
    if (!rowEl || !msg) return;
    if (!isUserMessage(msg, rowEl)) {
      patchAiRow(rowEl, msg, {
        userLabel: actorLabels?.user || opts?.userLabel || '你',
        emojiClickAttr: opts?.emojiClickAttr || '',
      });
      return;
    }
    const host =
      rowEl.querySelector('.msg-content') ||
      rowEl.querySelector('.msg-body') ||
      rowEl;
    const existing = host.querySelector('.msg-reaction-strip:not(.ai-user-reaction-strip)');
    const prevKeys = new Set();
    if (existing) {
      existing.querySelectorAll('.msg-reaction-badge[data-badge-key]').forEach(el => {
        if (el.dataset.badgeKey) prevKeys.add(el.dataset.badgeKey);
      });
    }
    const nextHtml = renderFooterHtml(msg, actorLabels, prevKeys);
    if (!nextHtml) {
      if (existing) existing.remove();
      return;
    }
    const tpl = document.createElement('template');
    tpl.innerHTML = nextHtml;
    const nextEl = tpl.content.firstElementChild;
    if (existing) {
      existing.replaceWith(nextEl);
    } else {
      host.appendChild(nextEl);
    }
  }

  function closeEmojiPicker() {
    if (activePickerCleanup) {
      activePickerCleanup();
      activePickerCleanup = null;
    }
    if (activePickerEl) {
      activePickerEl.remove();
      activePickerEl = null;
    }
  }

  function openEmojiPicker(triggerEl, { currentEmoji = '', onSelect } = {}) {
    if (typeof document === 'undefined' || !triggerEl || typeof onSelect !== 'function') return;
    const prevTrigger = activePickerEl?._triggerEl;
    closeEmojiPicker();
    if (prevTrigger === triggerEl) return;

    const picker = document.createElement('div');
    picker.className = 'user-emoji-picker-popover';
    picker.setAttribute('role', 'dialog');
    picker.setAttribute('aria-label', '选择表情');
    picker._triggerEl = triggerEl;

    const grid = document.createElement('div');
    grid.className = 'user-emoji-picker-row';
    for (const emoji of QUICK_EMOJIS) {
      const btn = document.createElement('button');
      btn.type = 'button';
      btn.className = `user-emoji-pick-btn${currentEmoji === emoji ? ' active' : ''}`;
      btn.textContent = emoji;
      btn.title = currentEmoji === emoji ? '点击取消' : `贴 ${emoji}`;
      btn.addEventListener('click', ev => {
        ev.stopPropagation();
        const next = currentEmoji === emoji ? '' : emoji;
        closeEmojiPicker();
        onSelect(next);
      });
      grid.appendChild(btn);
    }
    picker.appendChild(grid);

    const customRow = document.createElement('div');
    customRow.className = 'user-emoji-picker-custom';
    const input = document.createElement('input');
    input.type = 'text';
    input.className = 'user-emoji-custom-input';
    input.placeholder = '输入任意 emoji…';
    input.maxLength = 16;
    const applyBtn = document.createElement('button');
    applyBtn.type = 'button';
    applyBtn.className = 'user-emoji-custom-apply';
    applyBtn.textContent = '贴上';
    const submitCustom = () => {
      const val = input.value.trim();
      if (!val) return;
      closeEmojiPicker();
      onSelect(val);
    };
    applyBtn.addEventListener('click', ev => {
      ev.stopPropagation();
      submitCustom();
    });
    input.addEventListener('keydown', ev => {
      if (ev.key === 'Enter') {
        ev.preventDefault();
        submitCustom();
      }
    });
    customRow.appendChild(input);
    customRow.appendChild(applyBtn);

    if (currentEmoji) {
      const clearBtn = document.createElement('button');
      clearBtn.type = 'button';
      clearBtn.className = 'user-emoji-custom-clear';
      clearBtn.textContent = '移除';
      clearBtn.addEventListener('click', ev => {
        ev.stopPropagation();
        closeEmojiPicker();
        onSelect('');
      });
      customRow.appendChild(clearBtn);
    }
    picker.appendChild(customRow);

    picker.addEventListener('click', ev => ev.stopPropagation());
    document.body.appendChild(picker);
    activePickerEl = picker;

    // Position safely inside viewport
    const rect = triggerEl.getBoundingClientRect();
    const popRect = picker.getBoundingClientRect();
    const margin = 10;
    let left = rect.left;
    if (left + popRect.width > window.innerWidth - margin) {
      left = Math.max(margin, window.innerWidth - popRect.width - margin);
    }
    let top = rect.bottom + 6;
    if (top + popRect.height > window.innerHeight - margin) {
      top = Math.max(margin, rect.top - popRect.height - 6);
    }
    picker.style.left = `${Math.round(left)}px`;
    picker.style.top = `${Math.round(top)}px`;

    const onOutsideClick = ev => {
      if (!picker.contains(ev.target) && ev.target !== triggerEl) closeEmojiPicker();
    };
    const onKeyDown = ev => {
      if (ev.key === 'Escape') closeEmojiPicker();
    };
    const onScroll = () => closeEmojiPicker();
    setTimeout(() => {
      document.addEventListener('click', onOutsideClick);
      document.addEventListener('keydown', onKeyDown);
      window.addEventListener('resize', onScroll);
    }, 0);
    activePickerCleanup = () => {
      document.removeEventListener('click', onOutsideClick);
      document.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('resize', onScroll);
    };
  }

  const api = {
    QUICK_EMOJIS,
    getUserState,
    buildBadgeItems,
    renderFooterHtml,
    renderAiEmojiFooterHtml,
    renderAiReadStampHtml,
    patchRow,
    patchAiRow,
    openEmojiPicker,
    closeEmojiPicker,
  };

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
  if (globalScope) {
    globalScope.MessageReactions = api;
  }
})(typeof window !== 'undefined' ? window : globalThis);

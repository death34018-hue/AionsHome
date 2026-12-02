(function (globalScope) {
  const PRESET_MOODS = [
    { emoji: '🌧️', label: '心情不好' },
    { emoji: '🫂', label: '求抱抱' },
    { emoji: '🪫', label: '没电了' },
    { emoji: '😤', label: '气鼓鼓' },
    { emoji: '😴', label: '犯困' },
    { emoji: '✨', label: '很开心' },
    { emoji: '🎧', label: '忙着呢' },
    { emoji: '🌙', label: '想静静' },
  ];

  const DURATION_PRESETS = [2, 6, 12, 24];
  const MAX_TEXT_CHARS = 80;
  const MIN_HOURS = 0.5;
  const MAX_HOURS = 168;

  function formatRemaining(expiresAt, nowSeconds) {
    const now = typeof nowSeconds === 'number' ? nowSeconds : Date.now() / 1000;
    const diff = Math.max(0, Math.floor(Number(expiresAt || 0) - now));
    if (diff <= 0) return '';
    if (diff < 3600) {
      const mins = Math.max(1, Math.ceil(diff / 60));
      return `${mins}m`;
    }
    const hours = Math.floor(diff / 3600);
    const mins = Math.floor((diff % 3600) / 60);
    if (hours >= 24) {
      const days = Math.floor(hours / 24);
      const remHours = hours % 24;
      return remHours ? `${days}d${remHours}h` : `${days}d`;
    }
    return mins >= 30 ? `${hours}.5h` : `${hours}h`;
  }

  function formatStatusLine(item) {
    if (!item) return '';
    const label = String(item.mood_label || '').trim();
    const text = String(item.text || '').trim();
    if (label && text) return `${label} · ${text}`;
    return text || label;
  }

  function formatHistoryTime(ts) {
    if (!ts) return '';
    const d = new Date(Number(ts) * 1000);
    const mm = String(d.getMonth() + 1).padStart(2, '0');
    const dd = String(d.getDate()).padStart(2, '0');
    const hh = String(d.getHours()).padStart(2, '0');
    const mi = String(d.getMinutes()).padStart(2, '0');
    return `${mm}-${dd} ${hh}:${mi}`;
  }

  function normalizeHoursInput(raw, fallback) {
    const num = Number(raw);
    if (!Number.isFinite(num) || num < MIN_HOURS || num > MAX_HOURS) {
      return fallback;
    }
    return Math.round(num * 100) / 100;
  }

  function createMoodStatusController(options) {
    const doc = options.document;
    const fetchFn = options.fetch;
    const onToast = options.onToast || (() => {});
    const mount = doc.getElementById('moodStatusMount');
    const overlay = doc.getElementById('moodModalOverlay');
    if (!mount || !overlay) return null;

    let state = {
      active: null,
      history: [],
      default_duration_hours: 12,
      history_limit: 20,
    };

    let draft = {
      emoji: '',
      mood_label: '',
      text: '',
      duration_hours: 12,
    };
    let saving = false;

    const pillBtn = doc.createElement('button');
    pillBtn.type = 'button';
    pillBtn.id = 'moodStatusPill';
    pillBtn.className = 'mood-status-pill is-empty';
    pillBtn.setAttribute('aria-label', '设置此刻心情状态');
    mount.replaceChildren(pillBtn);

    const card = doc.createElement('div');
    card.className = 'mood-modal-card';
    card.setAttribute('role', 'dialog');
    card.setAttribute('aria-modal', 'true');
    card.setAttribute('aria-label', '此刻心情');
    overlay.replaceChildren(card);

    const head = doc.createElement('div');
    head.className = 'mood-modal-head';
    const titleEl = doc.createElement('div');
    titleEl.className = 'mood-modal-title';
    titleEl.textContent = '此刻心情';
    const closeBtn = doc.createElement('button');
    closeBtn.type = 'button';
    closeBtn.className = 'mood-modal-close';
    closeBtn.title = '关闭';
    closeBtn.textContent = '×';
    head.append(titleEl, closeBtn);

    const presetGrid = doc.createElement('div');
    presetGrid.className = 'mood-preset-grid';
    const presetButtons = PRESET_MOODS.map((preset) => {
      const btn = doc.createElement('button');
      btn.type = 'button';
      btn.className = 'mood-preset-btn';
      btn.dataset.emoji = preset.emoji;
      btn.dataset.label = preset.label;
      const em = doc.createElement('span');
      em.className = 'mood-preset-emoji';
      em.textContent = preset.emoji;
      const lb = doc.createElement('span');
      lb.className = 'mood-preset-label';
      lb.textContent = preset.label;
      btn.append(em, lb);
      btn.addEventListener('click', () => {
        if (draft.emoji === preset.emoji && draft.mood_label === preset.label) {
          draft.emoji = '';
          draft.mood_label = '';
        } else {
          draft.emoji = preset.emoji;
          draft.mood_label = preset.label;
        }
        syncDraftInputs();
      });
      presetGrid.appendChild(btn);
      return btn;
    });

    const inputRow = doc.createElement('div');
    inputRow.className = 'mood-input-row';

    const emojiInput = doc.createElement('input');
    emojiInput.type = 'text';
    emojiInput.className = 'mood-emoji-input';
    emojiInput.maxLength = 16;
    emojiInput.placeholder = '✨';
    emojiInput.setAttribute('aria-label', '心情表情');
    emojiInput.addEventListener('input', () => {
      draft.emoji = emojiInput.value.trim();
      const matched = PRESET_MOODS.find((item) => item.emoji === draft.emoji);
      if (!matched) draft.mood_label = '';
      syncPresetSelection();
    });

    const textWrap = doc.createElement('div');
    textWrap.className = 'mood-text-wrap';
    const textInput = doc.createElement('textarea');
    textInput.className = 'mood-text-input';
    textInput.maxLength = MAX_TEXT_CHARS;
    textInput.placeholder = '写一句此刻想说的话，也可以只点表情不写字…';
    textInput.setAttribute('aria-label', '心情文案');
    const charCount = doc.createElement('span');
    charCount.className = 'mood-char-count';
    charCount.textContent = `0/${MAX_TEXT_CHARS}`;
    textInput.addEventListener('input', () => {
      draft.text = textInput.value;
      charCount.textContent = `${draft.text.length}/${MAX_TEXT_CHARS}`;
    });
    textWrap.append(textInput, charCount);
    inputRow.append(emojiInput, textWrap);

    const durationBox = doc.createElement('div');
    durationBox.className = 'mood-duration-box';
    const durationLabel = doc.createElement('div');
    durationLabel.className = 'mood-duration-label';
    durationLabel.textContent = '自动消散时长（会记住你的设置）';
    const durationRow = doc.createElement('div');
    durationRow.className = 'mood-duration-row';

    const durButtons = DURATION_PRESETS.map((h) => {
      const btn = doc.createElement('button');
      btn.type = 'button';
      btn.className = 'mood-dur-chip';
      btn.dataset.hours = String(h);
      btn.textContent = `${h}小时`;
      btn.addEventListener('click', () => {
        draft.duration_hours = h;
        syncDurationInputs();
      });
      durationRow.appendChild(btn);
      return btn;
    });

    const customWrap = doc.createElement('label');
    customWrap.className = 'mood-custom-hours';
    const hoursInput = doc.createElement('input');
    hoursInput.type = 'number';
    hoursInput.className = 'mood-hours-input';
    hoursInput.min = String(MIN_HOURS);
    hoursInput.max = String(MAX_HOURS);
    hoursInput.step = '0.5';
    hoursInput.value = '12';
    hoursInput.setAttribute('aria-label', '自定义持续小时数');
    hoursInput.addEventListener('input', () => {
      const parsed = Number(hoursInput.value);
      if (Number.isFinite(parsed) && parsed >= MIN_HOURS && parsed <= MAX_HOURS) {
        draft.duration_hours = Math.round(parsed * 100) / 100;
        syncDurationChips();
      }
    });
    const hoursUnit = doc.createElement('span');
    hoursUnit.textContent = '小时';
    customWrap.append(hoursInput, hoursUnit);
    durationRow.appendChild(customWrap);
    durationBox.append(durationLabel, durationRow);

    const errorEl = doc.createElement('div');
    errorEl.className = 'mood-error';

    const actions = doc.createElement('div');
    actions.className = 'mood-actions';
    const clearBtn = doc.createElement('button');
    clearBtn.type = 'button';
    clearBtn.className = 'mood-btn-clear';
    clearBtn.textContent = '清除状态';
    clearBtn.hidden = true;
    const saveBtn = doc.createElement('button');
    saveBtn.type = 'button';
    saveBtn.className = 'mood-btn-save';
    saveBtn.textContent = '挂上状态';
    actions.append(clearBtn, saveBtn);

    const historyDetails = doc.createElement('details');
    historyDetails.className = 'mood-history-details';
    const historySummary = doc.createElement('summary');
    historySummary.className = 'mood-history-summary';
    historySummary.textContent = '最近心情记录 (0/20)';
    const historyList = doc.createElement('div');
    historyList.className = 'mood-history-list';
    historyDetails.append(historySummary, historyList);

    card.append(head, presetGrid, inputRow, durationBox, errorEl, actions, historyDetails);

    function getLiveActive(nowSeconds) {
      const active = state.active;
      if (!active || active.cleared_at) return null;
      const now = typeof nowSeconds === 'number' ? nowSeconds : Date.now() / 1000;
      if (Number(active.expires_at || 0) <= now) return null;
      return active;
    }

    function renderPill(nowSeconds) {
      const active = getLiveActive(nowSeconds);
      pillBtn.replaceChildren();
      if (!active) {
        pillBtn.classList.add('is-empty');
        const plus = doc.createElement('span');
        plus.className = 'mood-status-emoji';
        plus.textContent = '＋';
        const hint = doc.createElement('span');
        hint.className = 'mood-status-text';
        hint.textContent = '写一句此刻心情…';
        pillBtn.append(plus, hint);
        return;
      }

      pillBtn.classList.remove('is-empty');
      if (active.emoji) {
        const em = doc.createElement('span');
        em.className = 'mood-status-emoji';
        em.textContent = active.emoji;
        pillBtn.appendChild(em);
      }
      const line = formatStatusLine(active);
      if (line) {
        const tx = doc.createElement('span');
        tx.className = 'mood-status-text';
        tx.textContent = line;
        pillBtn.appendChild(tx);
      }
      const rem = formatRemaining(active.expires_at, nowSeconds);
      if (rem) {
        const remEl = doc.createElement('span');
        remEl.className = 'mood-status-remaining';
        remEl.textContent = rem;
        pillBtn.appendChild(remEl);
      }
    }

    function syncPresetSelection() {
      presetButtons.forEach((btn) => {
        const matched =
          btn.dataset.emoji === draft.emoji &&
          (!draft.mood_label || btn.dataset.label === draft.mood_label);
        btn.classList.toggle('selected', matched);
      });
    }

    function syncDurationChips() {
      durButtons.forEach((btn) => {
        btn.classList.toggle('active', Number(btn.dataset.hours) === Number(draft.duration_hours));
      });
    }

    function syncDurationInputs() {
      hoursInput.value = String(draft.duration_hours);
      syncDurationChips();
    }

    function syncDraftInputs() {
      emojiInput.value = draft.emoji;
      textInput.value = draft.text;
      charCount.textContent = `${draft.text.length}/${MAX_TEXT_CHARS}`;
      syncPresetSelection();
      syncDurationInputs();
    }

    function renderHistory() {
      const items = Array.isArray(state.history) ? state.history.slice(0, 20) : [];
      const limit = Number(state.history_limit || 20);
      historySummary.textContent = `最近心情记录 (${items.length}/${limit})`;
      historyList.replaceChildren();
      if (!items.length) {
        const empty = doc.createElement('div');
        empty.className = 'mood-history-empty';
        empty.textContent = '还没有留过心情记录';
        historyList.appendChild(empty);
        return;
      }

      const liveActive = getLiveActive();
      items.forEach((item) => {
        const row = doc.createElement('button');
        row.type = 'button';
        row.className = 'mood-history-item';
        const em = doc.createElement('span');
        em.className = 'mood-status-emoji';
        em.textContent = item.emoji || '💭';
        const main = doc.createElement('span');
        main.className = 'mood-history-main';
        const lineEl = doc.createElement('span');
        lineEl.className = 'mood-history-line';
        lineEl.textContent = formatStatusLine(item) || item.emoji || '无文案';
        const metaEl = doc.createElement('span');
        metaEl.className = 'mood-history-meta';
        const isCurrent = liveActive && liveActive.id === item.id;
        metaEl.textContent = `${formatHistoryTime(item.created_at)} · ${item.duration_hours}h · ${isCurrent ? '生效中' : '已消散'}`;
        main.append(lineEl, metaEl);
        row.append(em, main);
        row.addEventListener('click', () => {
          draft.emoji = item.emoji || '';
          draft.mood_label = item.mood_label || '';
          draft.text = item.text || '';
          syncDraftInputs();
        });
        historyList.appendChild(row);
      });
    }

    function applySnapshot(snapshot) {
      if (!snapshot || typeof snapshot !== 'object') return;
      state = {
        active: snapshot.active || null,
        history: Array.isArray(snapshot.history) ? snapshot.history : [],
        default_duration_hours: normalizeHoursInput(snapshot.default_duration_hours, 12),
        history_limit: Number(snapshot.history_limit || 20),
      };
      renderPill();
      renderHistory();
      clearBtn.hidden = !getLiveActive();
    }

    async function refresh() {
      try {
        const res = await fetchFn('/api/mood-status', { cache: 'no-store' });
        if (!res.ok) return;
        const data = await res.json();
        applySnapshot(data);
      } catch (e) {}
    }

    function openModal() {
      const live = getLiveActive();
      draft = {
        emoji: live ? (live.emoji || '') : '',
        mood_label: live ? (live.mood_label || '') : '',
        text: live ? (live.text || '') : '',
        duration_hours: state.default_duration_hours || 12,
      };
      errorEl.textContent = '';
      clearBtn.hidden = !live;
      syncDraftInputs();
      renderHistory();
      overlay.classList.add('show');
    }

    function closeModal() {
      overlay.classList.remove('show');
    }

    async function save() {
      if (saving) return;
      errorEl.textContent = '';
      const emoji = String(draft.emoji || '').trim();
      const mood_label = String(draft.mood_label || '').trim();
      const text = String(draft.text || '').trim();
      if (!emoji && !mood_label && !text) {
        errorEl.textContent = '先选个表情或者写一句话吧';
        return;
      }
      const rawHours = Number(hoursInput.value);
      if (!Number.isFinite(rawHours) || rawHours < MIN_HOURS || rawHours > MAX_HOURS) {
        errorEl.textContent = `持续时长需在 ${MIN_HOURS}～${MAX_HOURS} 小时之间`;
        return;
      }
      saving = true;
      saveBtn.disabled = true;
      try {
        const res = await fetchFn('/api/mood-status', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            emoji,
            mood_label,
            text,
            duration_hours: Math.round(rawHours * 100) / 100,
          }),
        });
        const data = await res.json();
        if (!res.ok) {
          errorEl.textContent = data?.detail || '保存失败，请重试';
          return;
        }
        applySnapshot(data);
        closeModal();
        onToast('心情状态已挂上');
      } catch (e) {
        errorEl.textContent = '网络不太稳，稍后再试';
      } finally {
        saving = false;
        saveBtn.disabled = false;
      }
    }

    async function clearCurrent() {
      if (saving) return;
      saving = true;
      clearBtn.disabled = true;
      try {
        const res = await fetchFn('/api/mood-status', { method: 'DELETE' });
        if (!res.ok) return;
        const data = await res.json();
        applySnapshot(data);
        closeModal();
        onToast('已清除当前状态');
      } catch (e) {
        errorEl.textContent = '清除失败，请重试';
      } finally {
        saving = false;
        clearBtn.disabled = false;
      }
    }

    pillBtn.addEventListener('click', openModal);
    closeBtn.addEventListener('click', closeModal);
    saveBtn.addEventListener('click', save);
    clearBtn.addEventListener('click', clearCurrent);
    overlay.addEventListener('click', (e) => {
      if (e.target === overlay) closeModal();
    });
    doc.addEventListener('keydown', (e) => {
      if (e.key === 'Escape' && overlay.classList.contains('show')) closeModal();
    });

    renderPill();

    return {
      refresh,
      openModal,
      closeModal,
      save,
      clearCurrent,
      applySnapshot,
      renderPill,
      getState: () => state,
    };
  }

  const exported = {
    PRESET_MOODS,
    DURATION_PRESETS,
    formatRemaining,
    formatStatusLine,
    normalizeHoursInput,
    createMoodStatusController,
  };

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = exported;
  }

  if (globalScope && typeof globalScope.document !== 'undefined') {
    globalScope.AionMoodStatus = exported;
    const boot = () => {
      const ctrl = createMoodStatusController({
        document: globalScope.document,
        fetch: (...args) => globalScope.fetch(...args),
        onToast: (msg) => {
          if (typeof globalScope.showToast === 'function') globalScope.showToast(msg);
        },
      });
      if (!ctrl) return;
      globalScope.AionMoodStatusController = ctrl;
      ctrl.refresh();
      globalScope.setInterval(() => ctrl.renderPill(), 60000);
      globalScope.addEventListener('focus', () => ctrl.refresh());
      globalScope.document.addEventListener('visibilitychange', () => {
        if (!globalScope.document.hidden) ctrl.refresh();
      });
    };
    if (globalScope.document.readyState === 'loading') {
      globalScope.document.addEventListener('DOMContentLoaded', boot);
    } else {
      boot();
    }
  }
})(typeof window !== 'undefined' ? window : globalThis);

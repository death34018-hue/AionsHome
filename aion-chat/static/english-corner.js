(function englishCornerModule(globalScope) {
  'use strict';

  const AVATAR_FALLBACKS = {
    user: '/public/UserIcon.png',
    aion: '/public/gropicon1.png',
    connor: '/public/codexicon.png',
  };

  const DEFAULT_THEMES = [
    { id: 'daily_life', label: '今日生活改编' },
    { id: 'coffee_food', label: '点餐吃喝' },
    { id: 'travel', label: '出行旅行' },
    { id: 'social_vent', label: '吐槽八卦' },
    { id: 'emotions', label: '拌嘴哄人' },
    { id: 'movie_slang', label: '美剧口语' },
    { id: 'custom', label: '自定义脑洞' },
  ];

  const DEFAULT_STYLES = [
    { id: 'casual', label: '轻松日常' },
    { id: 'banter', label: '毒舌拌嘴' },
    { id: 'sweet', label: '亲密调情' },
    { id: 'drama', label: '美剧抓马' },
  ];

  function buildContextOptions(total) {
    const normalized = Math.max(0, Math.floor(Number(total) || 0));
    if (normalized === 0) {
      return { options: [0], defaultValue: 0 };
    }
    const options = [];
    for (let value = 10; value <= normalized; value += 10) {
      options.push(value);
    }
    if (options[options.length - 1] !== normalized) {
      options.push(normalized);
    }
    return {
      options,
      defaultValue: normalized < 50 ? normalized : 50,
    };
  }

  function nextLearningIndex(index, length, delta) {
    const size = Math.max(0, Math.floor(Number(length) || 0));
    if (size === 0) return 0;
    const current = Number.isFinite(Number(index)) ? Math.trunc(Number(index)) : 0;
    const step = Number.isFinite(Number(delta)) ? Math.trunc(Number(delta)) : 0;
    return ((current + step) % size + size) % size;
  }

  function formatPackDate(timestamp) {
    if (!timestamp) return '收在学习角';
    const date = new Date(Number(timestamp) * 1000);
    if (Number.isNaN(date.getTime())) return '收在学习角';
    return new Intl.DateTimeFormat('zh-CN', {
      month: 'short',
      day: 'numeric',
      hour: '2-digit',
      minute: '2-digit',
    }).format(date);
  }

  function learningHeaderPresentation(card, index, total) {
    const size = Math.max(0, Math.floor(Number(total) || 0));
    if (!size) return { progress: '等待新一幕', packInfo: '' };
    const current = Math.min(
      size - 1,
      Math.max(0, Math.floor(Number(index) || 0)),
    );
    const createdAt = card && card.pack ? card.pack.created_at : null;
    return {
      progress: `${current + 1} / ${size}`,
      packInfo: `学习包 · ${formatPackDate(createdAt)}`,
    };
  }

  function cardSpeakerGroups(card) {
    const result = [];
    const seen = new Set();
    const utterances = card && Array.isArray(card.utterances)
      ? card.utterances
      : [];
    utterances.forEach((utterance) => {
      const speaker = String(utterance && utterance.speaker || '').trim();
      if (!speaker || seen.has(speaker)) return;
      seen.add(speaker);
      result.push(speaker);
    });
    return result;
  }

  function safeSameOriginAvatarUrl(value, fallback, baseOrigin) {
    if (!value) return fallback;
    try {
      const base = new URL(baseOrigin || 'http://localhost');
      const candidate = new URL(String(value), base);
      if (
        candidate.origin === base.origin
        && /^https?:$/.test(candidate.protocol)
        && candidate.pathname.startsWith('/public/')
      ) {
        return `${candidate.pathname}${candidate.search}`;
      }
    } catch (_error) {
      // Fall through to the stable generic role asset.
    }
    return fallback;
  }

  function participantMeta(overview, speaker, baseOrigin) {
    const participants = overview && Array.isArray(overview.participants)
      ? overview.participants
      : [];
    const actors = overview && Array.isArray(overview.actors)
      ? overview.actors
      : [];
    const configured = (
      participants.find((item) => item.id === speaker)
      || actors.find((item) => item.id === speaker)
      || {}
    );
    const fallbackName = speaker === 'user'
      ? '用户'
      : speaker === 'connor'
      ? '第二位 AI'
      : 'AI';
    const fallbackAvatar = (
      AVATAR_FALLBACKS[speaker] || AVATAR_FALLBACKS.aion
    );
    return {
      id: speaker,
      name: String(configured.name || fallbackName).trim() || fallbackName,
      avatar: safeSameOriginAvatarUrl(
        configured.avatar_url || configured.avatar,
        fallbackAvatar,
        baseOrigin,
      ),
    };
  }

  function generationActorOptions(overview) {
    const actors = overview && Array.isArray(overview.actors)
      ? overview.actors
      : [];
    const participants = overview && Array.isArray(overview.participants)
      ? overview.participants
      : [];
    const source = actors.length ? actors : participants;
    const seen = new Set();
    const filtered = source.filter((actor) => {
      if (
        !actor
        || !['aion', 'connor'].includes(actor.id)
        || seen.has(actor.id)
      ) {
        return false;
      }
      seen.add(actor.id);
      return true;
    });
    return filtered.length
      ? filtered
      : [
        { id: 'aion', name: 'AI' },
        { id: 'connor', name: '第二位 AI' },
      ];
  }

  function normalizeVoiceOptions(payload, preferredVoice) {
    const source = payload && Array.isArray(payload.voices)
      ? payload.voices
      : [];
    const seen = new Set();
    const options = [];
    source.forEach((voice) => {
      const uri = String(voice && voice.uri || '').trim();
      if (!uri || seen.has(uri)) return;
      seen.add(uri);
      options.push({
        uri,
        label: String(voice.customName || uri).trim() || uri,
      });
    });
    const preferred = String(preferredVoice || '').trim();
    return {
      options,
      selected: options.some((voice) => voice.uri === preferred)
        ? preferred
        : options[0]?.uri || '',
    };
  }

  function publicAudioUrl(audio, baseOrigin) {
    if (!audio || audio.status !== 'ready' || !audio.url) return '';
    try {
      const fallbackOrigin = (
        typeof globalScope.location !== 'undefined'
        && globalScope.location.origin
      ) || 'http://localhost';
      const base = new URL(baseOrigin || fallbackOrigin);
      const candidate = new URL(String(audio.url), base);
      if (
        candidate.origin !== base.origin
        || !/^https?:$/.test(candidate.protocol)
        || !candidate.pathname.startsWith('/api/english-corner/audio/')
      ) {
        return '';
      }
      return candidate.href;
    } catch (_error) {
      return '';
    }
  }

  function buildArchiveReviewRows(card, baseOrigin) {
    const utterances = card && Array.isArray(card.utterances)
      ? card.utterances
      : [];
    return utterances.map((utterance) => {
      const audioAction = utteranceAudioAction(utterance, baseOrigin);
      return { utterance, audioAction };
    });
  }

  function utteranceAudioAction(utterance, baseOrigin) {
    if (!utterance) return null;
    const readyUrl = publicAudioUrl(utterance.audio, baseOrigin);
    if (readyUrl) {
      return {
        type: 'play',
        utteranceId: utterance.id,
        url: readyUrl,
      };
    }
    if (utterance.audio && utterance.audio.status === 'retrying') {
      return { type: 'busy', utteranceId: utterance.id };
    }
    if (utterance.audio || utterance.speaker !== 'user') {
      return { type: 'retry', utteranceId: utterance.id };
    }
    return null;
  }

  function speakerAudioActions(card, speaker, baseOrigin) {
    const playable = [];
    const recovery = [];
    const utterances = card && Array.isArray(card.utterances)
      ? card.utterances
      : [];
    utterances
      .filter((utterance) => utterance.speaker === speaker)
      .forEach((utterance) => {
        const readyUrl = publicAudioUrl(utterance.audio, baseOrigin);
        if (readyUrl) {
          playable.push({
            utteranceId: utterance.id,
            url: readyUrl,
          });
        } else if (
          utterance.audio
          && utterance.audio.status === 'retrying'
        ) {
          recovery.push({
            type: 'busy',
            utteranceId: utterance.id,
          });
        } else {
          recovery.push({
            type: 'retry',
            utteranceId: utterance.id,
          });
        }
      });
    return [
      ...(playable.length ? [{ type: 'play', items: playable }] : []),
      ...recovery,
    ];
  }

  function audioRetryPresentation(audio) {
    if (audio && audio.status === 'ready') {
      return {
        success: true,
        message: '这一句的音频已经重新准备好。',
      };
    }
    return {
      success: false,
      message: '这一句的音频仍未准备好，可以稍后再次重试。',
    };
  }

  function generationRefreshPresentation(refreshResult) {
    if (refreshResult && refreshResult.ok) {
      return { closeSheet: true, showSuccess: true, error: '' };
    }
    const detail = String(
      refreshResult && refreshResult.error
        ? refreshResult.error
        : '无法读取最新卡片',
    ).replace(/[。.!！]+$/, '');
    return {
      closeSheet: false,
      showSuccess: false,
      error: `学习包已生成，但${detail}。请重试同步。`,
    };
  }

  function createTransientNoticeController(
    update,
    schedule,
    cancelSchedule,
  ) {
    let timer = null;
    return {
      show(message, duration = 2500) {
        if (timer !== null) cancelSchedule(timer);
        update(String(message || ''), true);
        timer = schedule(() => {
          timer = null;
          update('', false);
        }, duration);
      },
      hide() {
        if (timer !== null) cancelSchedule(timer);
        timer = null;
        update('', false);
      },
    };
  }

  function createUuidV4(cryptoLike, randomSource) {
    if (cryptoLike && typeof cryptoLike.randomUUID === 'function') {
      return cryptoLike.randomUUID();
    }
    const bytes = new Uint8Array(16);
    let filledSecurely = false;
    if (cryptoLike && typeof cryptoLike.getRandomValues === 'function') {
      try {
        cryptoLike.getRandomValues(bytes);
        filledSecurely = true;
      } catch (_error) {
        filledSecurely = false;
      }
    }
    if (!filledSecurely) {
      const random = typeof randomSource === 'function'
        ? randomSource
        : Math.random;
      for (let index = 0; index < bytes.length; index += 1) {
        const value = Math.max(0, Math.min(0.999999999999, Number(random()) || 0));
        bytes[index] = Math.floor(value * 256);
      }
    }
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    const hex = Array.from(bytes, (value) => (
      value.toString(16).padStart(2, '0')
    )).join('');
    return [
      hex.slice(0, 8),
      hex.slice(8, 12),
      hex.slice(12, 16),
      hex.slice(16, 20),
      hex.slice(20),
    ].join('-');
  }

  const PENDING_GENERATION_STORAGE_KEY = (
    'aionshome.learningCorner.pendingGeneration.v2'
  );

  function normalizeRoleVoicesMap(raw) {
    if (!raw || typeof raw !== 'object') return undefined;
    const out = {};
    ['aion', 'connor', 'user'].forEach((role) => {
      const val = String(raw[role] || '').trim();
      if (val) out[role] = val;
    });
    return Object.keys(out).length ? out : undefined;
  }

  function normalizePendingGeneration(value) {
    if (!value || typeof value !== 'object') return null;
    const requestId = String(value.requestId || '').trim();
    const actor = String(value.actor || '').trim();
    const ttsVoice = String(value.ttsVoice || '').trim();
    const contextLimit = Number(value.contextLimit);
    const hasSnapshotEnd = (
      value.snapshotEnd !== undefined
      && value.snapshotEnd !== null
      && value.snapshotEnd !== ''
    );
    const snapshotEnd = Number(value.snapshotEnd);
    if (
      !requestId
      || requestId.length > 128
      || !['aion', 'connor'].includes(actor)
      || !ttsVoice
      || ttsVoice.length > 512
      || !Number.isInteger(contextLimit)
      || contextLimit < 0
      || contextLimit > 10000
      || (
        hasSnapshotEnd
        && (!Number.isFinite(snapshotEnd) || snapshotEnd <= 0)
      )
    ) {
      return null;
    }
    const theme = String(value.theme || '').trim();
    const style = String(value.style || '').trim();
    const customTopic = String(value.customTopic || '').trim();
    const roleVoices = normalizeRoleVoicesMap(value.roleVoices);
    return {
      requestId,
      actor,
      contextLimit,
      ttsVoice,
      ...(hasSnapshotEnd ? { snapshotEnd } : {}),
      ...(theme ? { theme } : {}),
      ...(style ? { style } : {}),
      ...(customTopic ? { customTopic } : {}),
      ...(roleVoices ? { roleVoices } : {}),
    };
  }

  function selectGenerationRequest(
    pending,
    actor,
    contextLimit,
    createRequestId,
    snapshotEnd,
    ttsVoice,
    extra = {},
  ) {
    const normalizedPending = normalizePendingGeneration(pending);
    const requestedActor = String(actor || '').trim();
    const requestedLimit = Number(contextLimit);
    const requestedVoice = String(ttsVoice || '').trim();
    if (normalizedPending) {
      if (
        normalizedPending.actor === requestedActor
        && normalizedPending.contextLimit === requestedLimit
        && normalizedPending.ttsVoice === requestedVoice
      ) {
        return { status: 'reused', request: normalizedPending };
      }
      return { status: 'conflict', request: normalizedPending };
    }
    const request = normalizePendingGeneration({
      requestId: createRequestId(),
      actor: requestedActor,
      contextLimit: requestedLimit,
      ttsVoice: requestedVoice,
      ...(Number.isFinite(Number(snapshotEnd)) && Number(snapshotEnd) > 0
        ? { snapshotEnd: Number(snapshotEnd) }
        : {}),
      ...(extra && extra.theme ? { theme: extra.theme } : {}),
      ...(extra && extra.style ? { style: extra.style } : {}),
      ...(extra && extra.customTopic ? { customTopic: extra.customTopic } : {}),
      ...(extra && extra.roleVoices ? { roleVoices: extra.roleVoices } : {}),
    });
    if (!request) {
      return { status: 'invalid', request: null };
    }
    return { status: 'created', request };
  }

  function generationPostPayload(request) {
    const normalized = normalizePendingGeneration(request);
    if (!normalized) return null;
    return {
      request_id: normalized.requestId,
      actor: normalized.actor,
      context_limit: normalized.contextLimit,
      tts_voice: normalized.ttsVoice,
      ...(normalized.snapshotEnd
        ? { learning_day_end: normalized.snapshotEnd }
        : {}),
      ...(normalized.theme ? { theme: normalized.theme } : {}),
      ...(normalized.style ? { style: normalized.style } : {}),
      ...(normalized.customTopic ? { custom_topic: normalized.customTopic } : {}),
      ...(normalized.roleVoices ? { role_voices: normalized.roleVoices } : {}),
    };
  }

  function cardsContainGenerationRequest(cards, requestId) {
    const target = String(requestId || '').trim();
    if (!target || !Array.isArray(cards)) return false;
    return cards.some((card) => (
      card
      && card.pack
      && String(card.pack.request_id || '').trim() === target
    ));
  }

  function settlePendingGeneration(pending, outcome) {
    const normalized = normalizePendingGeneration(pending);
    if (!normalized) return null;
    if (
      outcome
      && outcome.type === 'request-error'
      && [400, 422].includes(Number(outcome.status))
    ) {
      return null;
    }
    if (
      outcome
      && outcome.type === 'authoritative-reload'
      && cardsContainGenerationRequest(
        outcome.cards,
        normalized.requestId,
      )
    ) {
      return null;
    }
    return normalized;
  }

  function persistPendingGeneration(storage, pending) {
    const normalized = normalizePendingGeneration(pending);
    if (!storage || !normalized) return false;
    try {
      storage.setItem(
        PENDING_GENERATION_STORAGE_KEY,
        JSON.stringify(normalized),
      );
      return true;
    } catch (_error) {
      return false;
    }
  }

  function loadPendingGeneration(storage) {
    if (!storage) return null;
    try {
      const raw = storage.getItem(PENDING_GENERATION_STORAGE_KEY);
      const normalized = normalizePendingGeneration(
        raw ? JSON.parse(raw) : null,
      );
      if (!normalized && raw) {
        storage.removeItem(PENDING_GENERATION_STORAGE_KEY);
      }
      return normalized;
    } catch (_error) {
      return null;
    }
  }

  function clearPendingGeneration(storage) {
    if (!storage) return false;
    try {
      storage.removeItem(PENDING_GENERATION_STORAGE_KEY);
      return true;
    } catch (_error) {
      return false;
    }
  }

  function isCurrentContextRequest(request, latest) {
    return Boolean(
      request
      && latest
      && request.actor === latest.actor
      && Number(request.token) === Number(latest.token),
    );
  }

  function translationToggleId(utteranceId) {
    const safeId = String(utteranceId).replace(/[^a-zA-Z0-9_-]/g, '-');
    return `translation-toggle-${safeId}`;
  }

  function restoreTranslationFocus(documentLike, utteranceId) {
    if (!documentLike || typeof documentLike.getElementById !== 'function') {
      return false;
    }
    const target = documentLike.getElementById(
      translationToggleId(utteranceId),
    );
    if (!target || typeof target.focus !== 'function') return false;
    target.focus({ preventScroll: true });
    return true;
  }

  function applyTranslationDisclosure(
    documentLike,
    utteranceId,
    expanded,
  ) {
    if (!documentLike || typeof documentLike.getElementById !== 'function') {
      return false;
    }
    const toggle = documentLike.getElementById(
      translationToggleId(utteranceId),
    );
    const translation = documentLike.getElementById(
      `translation-${utteranceId}`,
    );
    if (
      !toggle
      || typeof toggle.setAttribute !== 'function'
      || !translation
    ) {
      return false;
    }
    toggle.setAttribute('aria-expanded', String(Boolean(expanded)));
    translation.hidden = !expanded;
    restoreTranslationFocus(documentLike, utteranceId);
    return true;
  }

  function cardMotionClass(delta) {
    const direction = Number(delta);
    if (direction > 0) return 'card-enter-next';
    if (direction < 0) return 'card-enter-previous';
    return '';
  }

  function applyAudioHitTarget(button) {
    if (!button || !button.style) return button;
    button.style.minWidth = '44px';
    button.style.minHeight = '44px';
    return button;
  }

  function tokenizeEnglishText(text) {
    const source = String(text || '');
    if (!source) return [];
    const tokens = [];
    const regex = /([A-Za-z]+(?:['’-][A-Za-z]+)*)/g;
    let lastIndex = 0;
    let match;
    while ((match = regex.exec(source)) !== null) {
      if (match.index > lastIndex) {
        tokens.push({
          text: source.slice(lastIndex, match.index),
          isWord: false,
          term: '',
        });
      }
      const rawWord = match[1];
      tokens.push({
        text: rawWord,
        isWord: true,
        term: rawWord.replace(/’/g, "'"),
      });
      lastIndex = regex.lastIndex;
    }
    if (lastIndex < source.length) {
      tokens.push({
        text: source.slice(lastIndex),
        isWord: false,
        term: '',
      });
    }
    return tokens;
  }

  function normalizeGenerationVoicePayload(defaultVoice, roleVoices) {
    const ttsVoice = String(defaultVoice || '').trim();
    const cleaned = normalizeRoleVoicesMap(roleVoices);
    return {
      tts_voice: ttsVoice,
      ...(cleaned ? { role_voices: cleaned } : {}),
    };
  }

  function filterVocabEntries(items, mastery = 'all', query = '', nowSec = null) {
    const list = Array.isArray(items) ? items : [];
    const q = String(query || '').trim().toLowerCase();
    const nowTs = Number.isFinite(Number(nowSec)) ? Number(nowSec) : Date.now() / 1000;
    return list.filter((item) => {
      if (!item) return false;
      if (mastery === 'due') {
        if (Number(item.next_review_at) > nowTs) return false;
      } else if (mastery && mastery !== 'all') {
        if (item.mastery !== mastery) return false;
      }
      if (q) {
        const hay = `${item.term || ''} ${item.meaning || ''} ${item.example_en || ''}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }

  function buildVocabClozePrompt(entry) {
    if (!entry || !entry.example_en || !entry.term) return '';
    const escaped = String(entry.term).trim().replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    if (!escaped) return '';
    const regex = new RegExp(`\\b${escaped}\\b`, 'i');
    if (!regex.test(entry.example_en)) return '';
    return entry.example_en.replace(regex, '____');
  }

  function roleplaySessionProgress(session) {
    if (!session) {
      return {
        currentRound: 0,
        maxRounds: 4,
        isCompleted: false,
        canReply: false,
        latestHints: [],
      };
    }
    const currentRound = Math.max(0, Number(session.current_round) || 0);
    const maxRounds = Math.max(1, Number(session.max_rounds) || 4);
    const isCompleted = session.status === 'completed' || currentRound >= maxRounds;
    const turns = Array.isArray(session.turns) ? session.turns : [];
    let latestHints = [];
    for (let i = turns.length - 1; i >= 0; i -= 1) {
      const turn = turns[i];
      if (turn && Array.isArray(turn.hints) && turn.hints.length) {
        latestHints = turn.hints;
        break;
      }
    }
    return {
      currentRound,
      maxRounds,
      isCompleted,
      canReply: !isCompleted,
      latestHints,
    };
  }

  function createPlaybackController(createAudio) {
    let current = null;
    let tokenCounter = 0;

    function supersedeCurrent() {
      if (!current) return;
      const previous = current;
      current = null;
      previous.audio.pause();
      previous.resolve({ status: 'superseded' });
    }

    function play(url, options) {
      supersedeCurrent();
      const token = tokenCounter + 1;
      tokenCounter = token;
      const audio = createAudio(url);
      if (options && Number.isFinite(Number(options.rate))) {
        audio.playbackRate = Number(options.rate);
      }
      return new Promise((resolve, reject) => {
        const entry = { audio, token, resolve, reject };
        current = entry;

        const finish = (status) => {
          if (!current || current.token !== token) return;
          current = null;
          resolve({ status });
        };
        const fail = (error) => {
          if (!current || current.token !== token) return;
          current = null;
          reject(error instanceof Error ? error : new Error('Audio playback failed'));
        };

        audio.addEventListener('ended', () => finish('ended'), { once: true });
        audio.addEventListener(
          'error',
          () => fail(new Error('Audio playback failed')),
          { once: true },
        );
        try {
          const playResult = audio.play();
          if (playResult && typeof playResult.catch === 'function') {
            playResult.catch(fail);
          }
        } catch (error) {
          fail(error);
        }
      });
    }

    function setRate(rate) {
      if (current && current.audio && Number.isFinite(Number(rate))) {
        current.audio.playbackRate = Number(rate);
      }
    }

    function stop() {
      supersedeCurrent();
    }

    function getSnapshot() {
      return current
        ? { audio: current.audio, token: current.token }
        : null;
    }

    return { play, setRate, stop, getSnapshot };
  }

  function replaceUtteranceAudio(card, utteranceId, audio) {
    return {
      ...card,
      utterances: (card.utterances || []).map((utterance) => (
        Number(utterance.id) === Number(utteranceId)
          ? { ...utterance, audio: { ...audio } }
          : utterance
      )),
    };
  }

  function reduceUIState(state, action) {
    const current = state || {};
    const learning = Array.isArray(current.learning) ? current.learning : [];
    const learned = Array.isArray(current.learned) ? current.learned : [];

    if (action.type === 'toggle-translation') {
      const key = String(action.utteranceId);
      return {
        ...current,
        expandedTranslations: {
          ...(current.expandedTranslations || {}),
          [key]: !Boolean((current.expandedTranslations || {})[key]),
        },
      };
    }

    if (action.type === 'learn-card') {
      const index = learning.findIndex(
        (card) => Number(card.id) === Number(action.cardId),
      );
      if (index < 0) return current;
      const card = { ...learning[index], status: 'learned' };
      return {
        ...current,
        learning: learning.filter((_item, itemIndex) => itemIndex !== index),
        learned: [card, ...learned.filter(
          (item) => Number(item.id) !== Number(card.id),
        )],
        undo: { card, index },
      };
    }

    if (action.type === 'undo-learn' && current.undo) {
      const restored = { ...current.undo.card, status: 'learning' };
      const withoutCard = learning.filter(
        (item) => Number(item.id) !== Number(restored.id),
      );
      const index = Math.max(
        0,
        Math.min(Number(current.undo.index) || 0, withoutCard.length),
      );
      return {
        ...current,
        learning: [
          ...withoutCard.slice(0, index),
          restored,
          ...withoutCard.slice(index),
        ],
        learned: learned.filter(
          (item) => Number(item.id) !== Number(restored.id),
        ),
        undo: null,
      };
    }

    if (action.type === 'relearn-card') {
      const card = learned.find(
        (item) => Number(item.id) === Number(action.cardId),
      );
      if (!card) return current;
      const restored = { ...card, status: 'learning' };
      return {
        ...current,
        learning: [
          restored,
          ...learning.filter(
            (item) => Number(item.id) !== Number(restored.id),
          ),
        ],
        learned: learned.filter(
          (item) => Number(item.id) !== Number(restored.id),
        ),
      };
    }

    if (action.type === 'audio-retrying' || action.type === 'audio-updated') {
      const nextAudio = action.type === 'audio-retrying'
        ? { status: 'retrying' }
        : action.audio;
      return {
        ...current,
        learning: learning.map((card) => replaceUtteranceAudio(
          card,
          action.utteranceId,
          nextAudio,
        )),
        learned: learned.map((card) => replaceUtteranceAudio(
          card,
          action.utteranceId,
          nextAudio,
        )),
      };
    }

    return current;
  }

  const exported = {
    buildContextOptions,
    nextLearningIndex,
    learningHeaderPresentation,
    cardSpeakerGroups,
    participantMeta,
    generationActorOptions,
    normalizeVoiceOptions,
    publicAudioUrl,
    buildArchiveReviewRows,
    utteranceAudioAction,
    speakerAudioActions,
    audioRetryPresentation,
    generationRefreshPresentation,
    createTransientNoticeController,
    createUuidV4,
    selectGenerationRequest,
    generationPostPayload,
    settlePendingGeneration,
    persistPendingGeneration,
    loadPendingGeneration,
    isCurrentContextRequest,
    restoreTranslationFocus,
    applyTranslationDisclosure,
    cardMotionClass,
    applyAudioHitTarget,
    tokenizeEnglishText,
    normalizeGenerationVoicePayload,
    filterVocabEntries,
    buildVocabClozePrompt,
    roleplaySessionProgress,
    createPlaybackController,
    reduceUIState,
  };

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = exported;
  }
  globalScope.EnglishCornerUI = exported;

  if (typeof document === 'undefined') return;

  const API_ROOT = '/api/english-corner';
  let pendingGenerationStorage = null;
  try {
    pendingGenerationStorage = window.localStorage;
  } catch (_error) {
    pendingGenerationStorage = null;
  }
  let pendingGeneration = loadPendingGeneration(pendingGenerationStorage);
  const VOICE_STORAGE_KEY = 'aionshome.learningCorner.ttsVoice.v1';
  const ROLE_VOICES_STORAGE_KEY = 'aionshome.learningCorner.roleVoices.v1';
  const elements = {};
  let state = {
    mode: 'theater',
    overview: {
      counts: { learning: 0, learned: 0 },
      vocab_counts: { total: 0, due: 0, new: 0, learning: 0, mastered: 0 },
      roleplay_count: 0,
      themes: DEFAULT_THEMES,
      styles: DEFAULT_STYLES,
      actors: [],
    },
    learning: [],
    learned: [],
    expandedTranslations: {},
    blindListening: false,
    revealedBlind: {},
    playbackRate: 1.0,
    playingUtteranceId: null,
    playingSequenceCardId: null,
    selectedQuizChoice: {},
    quizFeedback: {},
    quickTranslateBusy: {},
    undo: null,
    index: 0,
    loading: true,
    busyCardId: null,
    generating: false,
    generationNeedsRefresh: false,
    selectedTheme: 'daily_life',
    selectedStyle: 'casual',
    archiveTab: 'learning',
    voicesReady: false,
    voiceOptions: [],
    roleVoices: { aion: '', connor: '', user: '' },
    wordbook: [],
    wordbookCounts: { total: 0, due: 0, new: 0, learning: 0, mastered: 0 },
    wordbookFilter: 'all',
    wordbookSearch: '',
    wordbookLoaded: false,
    savedTermSet: new Set(),
    reviewQueue: [],
    reviewIndex: 0,
    reviewRevealed: false,
    reviewing: false,
    roleplaySessions: [],
    roleplayLoaded: false,
    activeRoleplaySession: null,
    roleplaySetupCardId: '',
    roleplaySetupOpen: true,
    roleplayHintsOpen: false,
    roleplayBusy: false,
    roleplayDraft: '',
  };
  let undoTimer = null;
  let generationNotice = null;
  const playbackController = createPlaybackController(
    (url) => new Audio(url),
  );
  let gesture = null;
  let contextRequestToken = 0;

  function updatePendingGeneration(nextPending) {
    const normalized = normalizePendingGeneration(nextPending);
    if (normalized) {
      if (!persistPendingGeneration(pendingGenerationStorage, normalized)) {
        return false;
      }
      pendingGeneration = normalized;
      return true;
    }
    if (!clearPendingGeneration(pendingGenerationStorage)) {
      return false;
    }
    pendingGeneration = null;
    return true;
  }

  function byId(id) {
    return document.getElementById(id);
  }

  function node(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
  }

  function actorMeta(speaker) {
    return participantMeta(
      state.overview,
      speaker,
      window.location.origin,
    );
  }

  async function requestJson(path, options) {
    let response;
    try {
      response = await fetch(path, {
        credentials: 'same-origin',
        headers: {
          Accept: 'application/json',
          ...(options && options.body
            ? { 'Content-Type': 'application/json' }
            : {}),
          ...((options && options.headers) || {}),
        },
        ...options,
      });
    } catch (_error) {
      const offline = !navigator.onLine;
      const requestError = new Error(
        offline
          ? '当前处于离线状态，内容会保留，联网后可以重试。'
          : '暂时无法连接服务器，请稍后重试。',
      );
      requestError.status = 0;
      throw requestError;
    }
    const contentType = response.headers.get('content-type') || '';
    const payload = contentType.includes('application/json')
      ? await response.json()
      : null;
    if (!response.ok) {
      const requestError = new Error(
        (payload && (payload.detail || payload.message))
        || `请求失败（${response.status}）`,
      );
      requestError.status = response.status;
      throw requestError;
    }
    return payload;
  }

  async function fetchAllCards(status) {
    const items = [];
    let offset = 0;
    let total = 0;
    do {
      const payload = await requestJson(
        `${API_ROOT}/cards?status=${encodeURIComponent(status)}&limit=100&offset=${offset}`,
      );
      const page = Array.isArray(payload.items) ? payload.items : [];
      items.push(...page);
      total = Math.max(0, Number(payload.total) || 0);
      offset += page.length;
      if (page.length === 0) break;
    } while (items.length < total);
    return items;
  }

  function setBanner(message, kind, retry) {
    elements.statusBanner.hidden = !message;
    elements.statusBanner.dataset.kind = kind || 'info';
    elements.statusMessage.textContent = message || '';
    elements.statusRetry.hidden = !retry;
  }

  function rememberedVoice() {
    try {
      return String(
        pendingGeneration?.ttsVoice
        || pendingGenerationStorage?.getItem(VOICE_STORAGE_KEY)
        || '',
      ).trim();
    } catch (_error) {
      return String(pendingGeneration?.ttsVoice || '').trim();
    }
  }

  function rememberVoice(voice) {
    try {
      pendingGenerationStorage?.setItem(
        VOICE_STORAGE_KEY,
        String(voice || '').trim(),
      );
    } catch (_error) {
      // ignore
    }
  }

  function loadRememberedRoleVoices() {
    try {
      const raw = pendingGenerationStorage?.getItem(ROLE_VOICES_STORAGE_KEY);
      if (!raw) return { aion: '', connor: '', user: '' };
      const parsed = JSON.parse(raw);
      return {
        aion: String(parsed?.aion || ''),
        connor: String(parsed?.connor || ''),
        user: String(parsed?.user || ''),
      };
    } catch (_error) {
      return { aion: '', connor: '', user: '' };
    }
  }

  function saveRememberedRoleVoices(roleVoices) {
    state.roleVoices = { ...roleVoices };
    try {
      pendingGenerationStorage?.setItem(
        ROLE_VOICES_STORAGE_KEY,
        JSON.stringify(state.roleVoices),
      );
    } catch (_error) {
      // ignore
    }
  }

  function populateRoleVoiceSelect(selectEl, options, currentVal) {
    if (!selectEl) return;
    selectEl.replaceChildren();
    const inheritOpt = document.createElement('option');
    inheritOpt.value = '';
    inheritOpt.textContent = '跟随默认音色';
    selectEl.append(inheritOpt);
    options.forEach((voice) => {
      const opt = document.createElement('option');
      opt.value = voice.uri;
      opt.textContent = voice.label;
      selectEl.append(opt);
    });
    selectEl.value = options.some((v) => v.uri === currentVal) ? currentVal : '';
  }

  function renderVoiceOptions(normalized, fallbackVoice = '') {
    const options = [...normalized.options];
    const pendingVoice = String(fallbackVoice || '').trim();
    if (
      pendingVoice
      && !options.some((voice) => voice.uri === pendingVoice)
    ) {
      options.unshift({
        uri: pendingVoice,
        label: '上次待确认请求的音色',
      });
    }
    state.voiceOptions = options;
    elements.voiceSelect.replaceChildren();
    options.forEach((voice) => {
      const option = document.createElement('option');
      option.value = voice.uri;
      option.textContent = voice.label;
      elements.voiceSelect.append(option);
    });
    const selected = options.some(
      (voice) => voice.uri === pendingVoice,
    ) ? pendingVoice : normalized.selected;
    elements.voiceSelect.value = selected || '';
    elements.voiceSelect.disabled = !selected;
    state.voicesReady = Boolean(selected);
    elements.voiceMeta.textContent = selected
      ? '未单独指定音色的角色都会使用此音色。'
      : '没有可用音色，请检查语音配置。';
    if (selected) rememberVoice(selected);
    if (!state.generating) {
      elements.generateSubmit.disabled = !state.voicesReady;
    }

    const rememberedRoles = loadRememberedRoleVoices();
    state.roleVoices = rememberedRoles;
    elements.aionVoiceLabel.textContent = actorMeta('aion').name;
    elements.connorVoiceLabel.textContent = actorMeta('connor').name;
    elements.userVoiceLabel.textContent = actorMeta('user').name;
    populateRoleVoiceSelect(elements.aionVoiceSelect, options, rememberedRoles.aion);
    populateRoleVoiceSelect(elements.connorVoiceSelect, options, rememberedRoles.connor);
    populateRoleVoiceSelect(elements.userVoiceSelect, options, rememberedRoles.user);
  }

  async function loadVoiceOptions() {
    elements.voiceSelect.disabled = true;
    elements.voiceMeta.textContent = '正在读取可用音色…';
    const preferred = rememberedVoice();
    try {
      const payload = await requestJson(`${API_ROOT}/voices`);
      renderVoiceOptions(
        normalizeVoiceOptions(payload, preferred),
        pendingGeneration?.ttsVoice || '',
      );
    } catch (error) {
      if (pendingGeneration?.ttsVoice) {
        renderVoiceOptions(
          { options: [], selected: '' },
          pendingGeneration.ttsVoice,
        );
        elements.voiceMeta.textContent = (
          '音色列表暂时不可用，将继续重试上次待确认请求。'
        );
      } else {
        renderVoiceOptions({ options: [], selected: '' });
        elements.voiceMeta.textContent = error.message;
      }
    }
  }

  async function loadWordbook(quiet = false) {
    try {
      const payload = await requestJson(`${API_ROOT}/wordbook?limit=200`);
      state.wordbook = Array.isArray(payload.items) ? payload.items : [];
      state.wordbookCounts = payload.counts || state.wordbookCounts;
      state.wordbookLoaded = true;
      state.savedTermSet = new Set(
        state.wordbook.map((item) => String(item.normalized_term || item.term || '').toLowerCase()),
      );
      updateModeBadges();
      if (state.mode === 'wordbook') renderWordbookView();
      if (state.mode === 'theater' && !quiet) renderStage();
    } catch (error) {
      if (!quiet) setBanner(error.message, 'error', true);
    }
  }

  async function loadRoleplaySessions(quiet = false) {
    try {
      const payload = await requestJson(`${API_ROOT}/roleplay/sessions?limit=50`);
      state.roleplaySessions = Array.isArray(payload.items) ? payload.items : [];
      state.roleplayLoaded = true;
      state.overview = {
        ...state.overview,
        roleplay_count: Number(payload.total) || state.roleplaySessions.length,
      };
      updateModeBadges();
      if (state.mode === 'roleplay') renderRoleplayView();
      if (elements.archiveDialog.open) renderArchive();
    } catch (error) {
      if (!quiet) setBanner(error.message, 'error', true);
    }
  }

  async function loadAll(options) {
    const preserveCardId = (
      options
      && options.preserveCardId
    ) || (state.learning[state.index] && state.learning[state.index].id);
    if (!state.learning.length && !state.learned.length) {
      state.loading = true;
      render();
    }
    try {
      const [overview, learning, learned] = await Promise.all([
        requestJson(`${API_ROOT}/overview`),
        fetchAllCards('learning'),
        fetchAllCards('learned'),
      ]);
      state = {
        ...state,
        overview,
        learning,
        learned,
        loading: false,
      };
      if (overview.vocab_counts) {
        state.wordbookCounts = overview.vocab_counts;
      }
      const pendingBeforeReload = pendingGeneration;
      const settledPending = settlePendingGeneration(
        pendingBeforeReload,
        {
          type: 'authoritative-reload',
          cards: [...learning, ...learned],
        },
      );
      const confirmedRequestId = (
        pendingBeforeReload && settledPending === null
      ) ? pendingBeforeReload.requestId : '';
      if (confirmedRequestId) {
        updatePendingGeneration(null);
        state.generationNeedsRefresh = false;
      }
      const preservedIndex = learning.findIndex(
        (card) => Number(card.id) === Number(preserveCardId),
      );
      state.index = preservedIndex >= 0
        ? preservedIndex
        : Math.min(state.index, Math.max(0, learning.length - 1));
      setBanner('', 'info', false);
      render();
      loadWordbook(true);
      loadRoleplaySessions(true);
      return { ok: true, confirmedRequestId };
    } catch (error) {
      state.loading = false;
      setBanner(error.message, navigator.onLine ? 'error' : 'offline', true);
      render();
      return { ok: false, error: error.message };
    }
  }

  function updateOverviewCounts() {
    state.overview = {
      ...state.overview,
      counts: {
        learning: state.learning.length,
        learned: state.learned.length,
      },
    };
  }

  function updateModeBadges() {
    const dueCount = Number(state.wordbookCounts?.due) || 0;
    elements.vocabDueBadge.hidden = dueCount <= 0;
    elements.vocabDueBadge.textContent = String(dueCount);

    const rpCount = Number(state.overview?.roleplay_count) || state.roleplaySessions.length || 0;
    elements.roleplayCountBadge.hidden = rpCount <= 0;
    elements.roleplayCountBadge.textContent = String(rpCount);
  }

  function switchMode(mode) {
    if (!['theater', 'roleplay', 'wordbook'].includes(mode)) return;
    stopSequencePlayback();
    state.mode = mode;
    render();
    if (mode === 'roleplay' && !state.roleplayLoaded) {
      loadRoleplaySessions();
    }
    if (mode === 'wordbook' && !state.wordbookLoaded) {
      loadWordbook();
    }
  }

  function render() {
    renderHeader();
    elements.theaterView.hidden = state.mode !== 'theater';
    elements.roleplayView.hidden = state.mode !== 'roleplay';
    elements.wordbookView.hidden = state.mode !== 'wordbook';
    elements.swipeHint.hidden = state.mode !== 'theater';

    if (state.mode === 'theater') {
      renderStage();
    } else if (state.mode === 'roleplay') {
      renderRoleplayView();
    } else {
      renderWordbookView();
    }
    renderArchive();
  }

  function renderHeader() {
    const learningCount = state.overview.counts
      ? Number(state.overview.counts.learning) || 0
      : state.learning.length;
    elements.learningCount.textContent = String(learningCount);

    elements.modeTheaterTab.classList.toggle('is-active', state.mode === 'theater');
    elements.modeRoleplayTab.classList.toggle('is-active', state.mode === 'roleplay');
    elements.modeWordbookTab.classList.toggle('is-active', state.mode === 'wordbook');
    elements.modeTheaterTab.setAttribute('aria-selected', String(state.mode === 'theater'));
    elements.modeRoleplayTab.setAttribute('aria-selected', String(state.mode === 'roleplay'));
    elements.modeWordbookTab.setAttribute('aria-selected', String(state.mode === 'wordbook'));
    updateModeBadges();

    if (state.mode === 'roleplay') {
      elements.pageTitleHeading.textContent = '下场对戏实战';
      elements.progressText.textContent = state.activeRoleplaySession
        ? `第 ${state.activeRoleplaySession.current_round} / ${state.activeRoleplaySession.max_rounds} 轮`
        : `共留存 ${state.roleplaySessions.length} 场对戏记录`;
      elements.progressDots.replaceChildren();
      return;
    }

    if (state.mode === 'wordbook') {
      elements.pageTitleHeading.textContent = '我的单词本';
      const total = Number(state.wordbookCounts?.total) || state.wordbook.length;
      const due = Number(state.wordbookCounts?.due) || 0;
      elements.progressText.textContent = `已收 ${total} 个词 · 待复习 ${due}`;
      elements.progressDots.replaceChildren();
      return;
    }

    elements.pageTitleHeading.textContent = '今晚的小剧场';
    const header = learningHeaderPresentation(
      state.learning[state.index],
      state.index,
      state.learning.length,
    );
    elements.progressText.textContent = header.packInfo
      ? `${header.progress} · ${header.packInfo}`
      : header.progress;
    elements.progressDots.replaceChildren();
    const dotCount = Math.min(7, state.learning.length);
    for (let index = 0; index < dotCount; index += 1) {
      const dot = node('span', 'progress-dot');
      const activeDot = state.learning.length <= 7
        ? state.index
        : Math.round((state.index / Math.max(1, state.learning.length - 1)) * 6);
      if (index === activeDot) dot.classList.add('is-active');
      elements.progressDots.append(dot);
    }
  }

  function renderClickableEnglish(container, text, contextEn, contextZh) {
    container.replaceChildren();
    tokenizeEnglishText(text).forEach((tok) => {
      if (!tok.isWord) {
        container.append(document.createTextNode(tok.text));
        return;
      }
      const btn = node('button', 'word-token', tok.text);
      btn.type = 'button';
      btn.title = `查词：${tok.term}`;
      btn.addEventListener('click', (event) => {
        event.stopPropagation();
        openWordLookup(tok.term, contextEn, contextZh);
      });
      container.append(btn);
    });
  }

  function renderStage({
    motionClass = '',
    resetScroll = false,
  } = {}) {
    elements.cardRegion.replaceChildren();
    if (resetScroll) elements.cardRegion.scrollTop = 0;
    elements.previousCard.disabled = state.learning.length < 2;
    elements.nextCard.disabled = state.learning.length < 2;
    if (state.loading) {
      const loading = node('div', 'state-card state-card--loading');
      loading.setAttribute('role', 'status');
      loading.append(
        node('span', 'loading-lantern', '✦'),
        node('h2', '', '正在点亮小木屋…'),
        node('p', '', '把今天留下的英语小片段收进来。'),
      );
      elements.cardRegion.append(loading);
      return;
    }
    if (!state.learning.length) {
      const empty = node('div', 'state-card');
      empty.append(
        node('span', 'empty-moon', '☾'),
        node('h2', '', '今晚的卡片架还是空的'),
        node('p', '', '想学的时候再亲手生成三幕，不催你，也不自动开始。'),
      );
      const generate = node('button', 'peach-button', '生成今晚的三幕');
      generate.type = 'button';
      generate.addEventListener('click', openGenerateSheet);
      empty.append(generate);
      elements.cardRegion.append(empty);
      return;
    }
    const card = state.learning[state.index];
    elements.cardRegion.append(renderLearningCard(card, motionClass));
  }

  function renderLearningCard(card, motionClass = '') {
    const article = node('article', 'learning-card');
    if (motionClass) article.classList.add(motionClass);
    article.dataset.cardId = String(card.id);
    article.setAttribute('aria-labelledby', `card-title-${card.id}`);

    const heading = node('header', 'scene-heading');
    const packMeta = card.pack || {};
    const themeObj = (state.overview.themes || DEFAULT_THEMES).find((t) => t.id === packMeta.theme);
    const styleObj = (state.overview.styles || DEFAULT_STYLES).find((s) => s.id === packMeta.style);
    const eyebrowText = [
      'TONIGHT’S LITTLE SCENE',
      themeObj ? themeObj.label : '',
      styleObj ? styleObj.label : '',
    ].filter(Boolean).join(' · ');
    const eyebrow = node('span', 'scene-eyebrow', eyebrowText);
    const title = node('h2', 'scene-title', card.title || 'A little scene');
    title.id = `card-title-${card.id}`;
    heading.append(eyebrow, title);
    if (card.scene_summary) {
      heading.append(node('p', 'scene-summary', card.scene_summary));
    }
    article.append(heading);

    article.append(renderAudioToolbar(card));

    const dialogue = node('div', 'dialogue');
    (card.utterances || []).forEach((utterance) => {
      dialogue.append(renderUtterance(card, utterance));
    });
    article.append(dialogue);

    if (Array.isArray(card.vocabulary) && card.vocabulary.length) {
      article.append(renderVocabulary(card.vocabulary, card));
    }

    const notes = card.notes || {};
    if ((Array.isArray(notes.chinglish_tips) && notes.chinglish_tips.length) || notes.pattern) {
      article.append(renderNotesSection(notes));
    }

    article.append(renderPracticeSection(card));

    const footerActions = node('div', 'card-footer-actions');
    const rpBtn = node('button', 'secondary-pill-button', '🎭 用这一幕下场对戏');
    rpBtn.type = 'button';
    rpBtn.addEventListener('click', () => {
      state.roleplaySetupCardId = String(card.id);
      state.activeRoleplaySession = null;
      state.roleplaySetupOpen = true;
      switchMode('roleplay');
    });

    const action = node('button', 'learn-action', '✓ 这一幕我学会啦');
    action.type = 'button';
    action.disabled = state.busyCardId === card.id;
    if (action.disabled) action.textContent = '正在收好这一幕…';
    action.addEventListener('click', () => learnCard(card, article));
    footerActions.append(rpBtn, action);
    article.append(footerActions);
    return article;
  }

  function renderAudioToolbar(card) {
    const bar = node('div', 'card-audio-bar');
    const controls = node('div', 'card-audio-controls');

    const isPlayingThis = Number(state.playingSequenceCardId) === Number(card.id);
    const playAllBtn = node(
      'button',
      `audio-chip ${isPlayingThis ? 'is-active' : ''}`,
      isPlayingThis ? '⏹ 停止连播' : '▶ 连播整幕',
    );
    playAllBtn.type = 'button';
    playAllBtn.addEventListener('click', () => {
      if (isPlayingThis) {
        stopSequencePlayback();
      } else {
        playCardSequence(card);
      }
    });

    const blindBtn = node(
      'button',
      `audio-chip ${state.blindListening ? 'is-active' : ''}`,
      state.blindListening ? '👁 关闭盲听' : '🎧 盲听模式',
    );
    blindBtn.type = 'button';
    blindBtn.addEventListener('click', () => {
      state.blindListening = !state.blindListening;
      if (!state.blindListening) state.revealedBlind = {};
      renderStage();
    });

    controls.append(playAllBtn, blindBtn);

    const speedSelect = document.createElement('select');
    speedSelect.className = 'speed-select';
    speedSelect.setAttribute('aria-label', '朗读语速');
    [
      { value: '0.8', label: '0.8x 慢速' },
      { value: '1', label: '1.0x 正常' },
      { value: '1.15', label: '1.15x 流畅' },
    ].forEach((optData) => {
      const opt = document.createElement('option');
      opt.value = optData.value;
      opt.textContent = optData.label;
      if (Number(optData.value) === Number(state.playbackRate)) opt.selected = true;
      speedSelect.append(opt);
    });
    speedSelect.addEventListener('change', () => {
      state.playbackRate = Number(speedSelect.value) || 1.0;
      playbackController.setRate(state.playbackRate);
    });

    bar.append(controls, speedSelect);
    return bar;
  }

  function renderUtterance(card, utterance) {
    const isUser = utterance.speaker === 'user';
    const isPlaying = Number(state.playingUtteranceId) === Number(utterance.id);
    const turn = node('section', `turn ${isUser ? 'turn--user' : 'turn--ai'} ${isPlaying ? 'is-playing' : ''}`);
    const meta = actorMeta(utterance.speaker);
    const identity = node('div', 'identity');
    const avatar = node('img', 'avatar');
    avatar.src = meta.avatar;
    avatar.alt = '';
    avatar.width = 30;
    avatar.height = 30;
    const name = node('span', 'speaker-name', meta.name);
    identity.append(avatar, name);

    const audioAction = utteranceAudioAction(
      utterance,
      window.location.origin,
    );
    if (audioAction) {
      identity.append(renderSingleAudioButton(audioAction, meta));
    }

    const row = node('div', 'sentence-row');
    const wordsBox = node('div', 'sentence-words');
    const isBlurred = state.blindListening && !state.revealedBlind[String(utterance.id)];
    if (isBlurred) {
      wordsBox.classList.add('is-blind');
      wordsBox.title = '盲听中：点击揭晓这一句英文';
      wordsBox.textContent = utterance.english || '';
      wordsBox.addEventListener('click', () => {
        state.revealedBlind[String(utterance.id)] = true;
        renderStage();
      });
    } else {
      renderClickableEnglish(
        wordsBox,
        utterance.english || '',
        utterance.english || '',
        utterance.translation || '',
      );
    }

    const toggleBtn = node('button', 'sentence-toggle-btn', '译');
    toggleBtn.type = 'button';
    toggleBtn.id = translationToggleId(utterance.id);
    const expanded = Boolean(
      state.expandedTranslations[String(utterance.id)],
    );
    toggleBtn.setAttribute('aria-expanded', String(expanded));
    toggleBtn.setAttribute(
      'aria-controls',
      `translation-${utterance.id}`,
    );
    toggleBtn.setAttribute('aria-label', '显示或隐藏中文翻译');
    toggleBtn.addEventListener('click', () => {
      state = reduceUIState(state, {
        type: 'toggle-translation',
        utteranceId: utterance.id,
      });
      applyTranslationDisclosure(
        document,
        utterance.id,
        Boolean(state.expandedTranslations[String(utterance.id)]),
      );
    });
    row.append(wordsBox, toggleBtn);

    const translation = node(
      'p',
      'translation',
      utterance.translation || '',
    );
    translation.id = `translation-${utterance.id}`;
    translation.hidden = !expanded;
    turn.append(identity, row, translation);
    return turn;
  }

  function renderSingleAudioButton(audioAction, meta, extraClass = '') {
    const className = ['audio-button', extraClass].filter(Boolean).join(' ');
    const button = node('button', className);
    applyAudioHitTarget(button);
    button.type = 'button';
    if (audioAction.type === 'play') {
      button.textContent = '◖';
      button.setAttribute('aria-label', `播放 ${meta.name} 的这一句英文`);
      button.title = '播放这一句英文';
      button.addEventListener('click', async () => {
        stopSequencePlayback(false);
        state.playingUtteranceId = audioAction.utteranceId;
        renderStage();
        try {
          await playAudioFile(audioAction.url);
          state.playingUtteranceId = null;
          setBanner('', 'info', false);
          renderStage();
        } catch (_error) {
          state.playingUtteranceId = null;
          markAudioPlaybackFailed(audioAction.utteranceId);
          render();
          setBanner(
            '这句音频暂时无法播放，已经为它显示单独重试入口。',
            'error',
            false,
          );
        }
      });
    } else if (audioAction.type === 'retry') {
      button.textContent = '↻';
      button.setAttribute('aria-label', `重试 ${meta.name} 的这一句音频`);
      button.title = '只重试这一句';
      button.addEventListener(
        'click',
        () => retryAudio(audioAction.utteranceId),
      );
    } else {
      button.textContent = '…';
      button.disabled = true;
      button.setAttribute(
        'aria-label',
        `${meta.name} 的这一句音频正在重试`,
      );
    }
    return button;
  }

  function renderVocabulary(vocabulary, card) {
    const section = node('section', 'vocabulary');
    const heading = node('h3', 'vocabulary-title', '核心词块（点词查详情，或直接收进单词本）');
    section.append(heading);
    const list = node('dl', 'vocabulary-list');
    vocabulary.forEach((item) => {
      const row = node('div', 'vocabulary-row');
      const termWrap = node('div', 'vocabulary-term');
      const term = node('dt', '', item.term || '');
      const details = node(
        'span',
        'vocabulary-details',
        [item.ipa, item.part_of_speech].filter(Boolean).join(' · '),
      );
      const meaning = node('dd', '', item.meaning || '');
      termWrap.append(term, details, meaning);

      const actions = node('div', 'vocab-actions');
      const speakBtn = node('button', 'vocab-mini-btn', '🔊');
      speakBtn.type = 'button';
      speakBtn.title = `朗读 ${item.term}`;
      speakBtn.addEventListener('click', () => playWordAudio(item.term));

      const normKey = String(item.term || '').trim().toLowerCase();
      const isSaved = state.savedTermSet.has(normKey);
      const saveBtn = node(
        'button',
        `vocab-mini-btn ${isSaved ? 'is-saved' : ''}`,
        isSaved ? '★ 已收' : '☆ 收藏',
      );
      saveBtn.type = 'button';
      saveBtn.addEventListener('click', async () => {
        const matchedUtt = (card?.utterances || []).find((u) =>
          String(u.english || '').toLowerCase().includes(normKey),
        );
        await quickSaveToWordbook({
          term: item.term,
          ipa: item.ipa || '',
          part_of_speech: item.part_of_speech || '',
          meaning: item.meaning || '',
          example_en: matchedUtt ? matchedUtt.english : '',
          example_zh: matchedUtt ? matchedUtt.translation : '',
          source_type: 'card',
          source_id: card ? card.id : null,
        });
      });

      actions.append(speakBtn, saveBtn);
      row.append(termWrap, actions);
      list.append(row);
    });
    section.append(list);
    return section;
  }

  function renderNotesSection(notes) {
    const section = node('section', 'notes-panel');
    section.append(node('h3', 'section-subhead', '四级升级 · 地道表达拆解'));

    if (Array.isArray(notes.chinglish_tips) && notes.chinglish_tips.length) {
      const list = node('div', 'chinglish-list');
      notes.chinglish_tips.forEach((tip) => {
        const item = node('div', 'chinglish-item');
        const pair = node('div', 'chinglish-pair');
        pair.append(
          node('span', 'chinglish-bad', `少说：${tip.chinglish}`),
          node('span', 'chinglish-good', `地道：${tip.native}`),
        );
        item.append(pair);
        if (tip.why) item.append(node('p', 'chinglish-why', tip.why));
        list.append(item);
      });
      section.append(list);
    }

    if (notes.pattern && notes.pattern.template) {
      const box = node('div', 'pattern-box');
      box.append(
        node('p', 'pattern-template', `万能骨架：${notes.pattern.template}`),
        node('p', 'pattern-meaning', notes.pattern.meaning || ''),
      );
      if (Array.isArray(notes.pattern.examples) && notes.pattern.examples.length) {
        const ul = node('ul', 'pattern-examples');
        notes.pattern.examples.forEach((ex) => {
          const li = node('li', '');
          li.append(document.createTextNode(ex.english || ''));
          if (ex.translation) li.append(node('small', '', ex.translation));
          ul.append(li);
        });
        box.append(ul);
      }
      section.append(box);
    }
    return section;
  }

  function renderPracticeSection(card) {
    const section = node('section', 'quiz-box');
    section.append(node('h3', 'section-subhead', '30 秒过关小练（都会记入卡片档案）'));

    const quiz = (card.notes || {}).quiz;
    if (quiz && quiz.sentence_with_blank) {
      if (quiz.prompt_zh) {
        section.append(node('p', 'workspace-muted', quiz.prompt_zh));
      }
      section.append(node('p', 'quiz-sentence', quiz.sentence_with_blank));

      const opts = node('div', 'quiz-options');
      const cardKey = String(card.id);
      const chosen = state.selectedQuizChoice[cardKey] || '';
      const fb = state.quizFeedback[cardKey] || null;
      (quiz.options || []).forEach((optText) => {
        const btn = node('button', 'quiz-option', optText);
        btn.type = 'button';
        if (fb && chosen === optText) {
          btn.classList.add(fb.is_correct ? 'is-correct' : 'is-wrong');
        } else if (fb && optText.toLowerCase() === String(quiz.answer || '').toLowerCase()) {
          btn.classList.add('is-correct');
        }
        btn.addEventListener('click', () => submitFillBlankQuiz(card, quiz, optText));
        opts.append(btn);
      });
      section.append(opts);

      if (fb) {
        const msg = fb.is_correct
          ? `✓ 答对啦！${quiz.explanation || ''}`
          : `✗ 正确答案是 “${quiz.answer}”。${quiz.explanation || ''}`;
        section.append(node('p', 'quiz-feedback', msg));
      }
    }

    const details = node('details', 'quick-translate-details');
    details.append(node('summary', '', '✍️ 试着用自己的英文说一遍（可选 · 适配语音转文字）'));
    const form = node('form', 'quick-translate-form');
    const promptHint = card.scene_summary || (card.utterances?.[0]?.translation || card.title);
    form.append(node('p', 'workspace-muted', `试着用英文表达：${promptHint}`));
    const textarea = document.createElement('textarea');
    textarea.placeholder = '输入英文（或用微信/系统语音输入法转文字）…';
    textarea.maxLength = 600;
    const submitBtn = node('button', 'secondary-pill-button', '提交给 AI 点评（耗 1 次调用）');
    submitBtn.type = 'submit';
    submitBtn.disabled = Boolean(state.quickTranslateBusy[String(card.id)]);
    if (submitBtn.disabled) submitBtn.textContent = '正在看你的表达…';
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      const text = textarea.value.trim();
      if (!text) return;
      await submitQuickTranslate(card, promptHint, text);
      textarea.value = '';
    });
    form.append(textarea, submitBtn);
    details.append(form);
    section.append(details);

    const records = Array.isArray(card.practice_records) ? card.practice_records : [];
    if (records.length) {
      const history = node('div', 'practice-history');
      history.append(node('p', 'workspace-muted', `已留存 ${records.length} 条练习记录：`));
      records.slice(0, 5).forEach((rec) => {
        const row = node('div', 'practice-record');
        const label = rec.kind === 'fill_blank' ? '填空' : '表达';
        const status = rec.is_correct ? '✓' : '·';
        row.append(
          node('strong', '', `${status} [${label}] `),
          document.createTextNode(rec.user_answer || ''),
        );
        if (rec.feedback && rec.feedback.natural_rewrite) {
          row.append(node('div', 'workspace-muted', `地道说法：${rec.feedback.natural_rewrite}（${rec.feedback.tip || ''}）`));
        }
        history.append(row);
      });
      section.append(history);
    }

    return section;
  }

  async function submitFillBlankQuiz(card, quiz, optionText) {
    const cardKey = String(card.id);
    state.selectedQuizChoice[cardKey] = optionText;
    try {
      const record = await requestJson(`${API_ROOT}/cards/${card.id}/practice`, {
        method: 'POST',
        body: JSON.stringify({
          kind: 'fill_blank',
          user_answer: optionText,
          prompt: quiz.sentence_with_blank || '',
          expected_answer: quiz.answer || '',
        }),
      });
      state.quizFeedback[cardKey] = record;
      card.practice_records = [record, ...(card.practice_records || [])];
      renderStage();
    } catch (error) {
      setBanner(error.message, 'error', false);
    }
  }

  async function submitQuickTranslate(card, promptText, answerText) {
    const cardKey = String(card.id);
    if (state.quickTranslateBusy[cardKey]) return;
    state.quickTranslateBusy[cardKey] = true;
    renderStage();
    try {
      const record = await requestJson(`${API_ROOT}/cards/${card.id}/practice`, {
        method: 'POST',
        body: JSON.stringify({
          kind: 'quick_translate',
          user_answer: answerText,
          prompt: promptText,
          expected_answer: card.utterances?.[0]?.english || '',
          actor: card.pack?.generator || 'aion',
        }),
      });
      card.practice_records = [record, ...(card.practice_records || [])];
      generationNotice.show('已点评并收进练习记录');
    } catch (error) {
      setBanner(error.message, 'error', false);
    } finally {
      state.quickTranslateBusy[cardKey] = false;
      renderStage();
    }
  }

  function stopSequencePlayback(shouldRender = true) {
    const wasPlaying = Boolean(state.playingSequenceCardId || state.playingUtteranceId);
    state.playingSequenceCardId = null;
    state.playingUtteranceId = null;
    playbackController.stop();
    if (shouldRender && wasPlaying && state.mode === 'theater') renderStage();
  }

  async function playCardSequence(card) {
    if (!card) return;
    const utterances = (card.utterances || []).filter((u) =>
      Boolean(publicAudioUrl(u.audio, window.location.origin)),
    );
    if (!utterances.length) {
      setBanner('这一幕还没有准备好的音频，可点击单句重试图标生成。', 'error', false);
      return;
    }
    state.playingSequenceCardId = card.id;
    for (const utt of utterances) {
      if (Number(state.playingSequenceCardId) !== Number(card.id)) return;
      state.playingUtteranceId = utt.id;
      renderStage();
      const url = publicAudioUrl(utt.audio, window.location.origin);
      try {
        const res = await playbackController.play(url, { rate: state.playbackRate });
        if (res && res.status === 'superseded') return;
      } catch (_error) {
        markAudioPlaybackFailed(utt.id);
        state.playingSequenceCardId = null;
        state.playingUtteranceId = null;
        render();
        setBanner('其中一句音频播放失败，已为你保留单独重试入口。', 'error', false);
        return;
      }
    }
    state.playingSequenceCardId = null;
    state.playingUtteranceId = null;
    renderStage();
  }

  function speakWithBrowserFallback(text, rate, accent = 'us') {
    if (
      typeof window === 'undefined'
      || !window.speechSynthesis
      || typeof window.SpeechSynthesisUtterance !== 'function'
    ) {
      return false;
    }
    try {
      window.speechSynthesis.cancel();
      const utter = new window.SpeechSynthesisUtterance(text);
      utter.lang = accent === 'uk' ? 'en-GB' : 'en-US';
      utter.rate = Number.isFinite(Number(rate)) ? Number(rate) : 1.0;
      window.speechSynthesis.speak(utter);
      return true;
    } catch (_error) {
      return false;
    }
  }

  async function playWordAudio(term, accent = 'us') {
    const clean = String(term || '').trim();
    if (!clean) return;
    const accentNorm = accent === 'uk' ? 'uk' : 'us';
    try {
      await playbackController.play(
        `${API_ROOT}/word-audio?term=${encodeURIComponent(clean)}&accent=${accentNorm}`,
        { rate: state.playbackRate },
      );
    } catch (_error) {
      if (!speakWithBrowserFallback(clean, state.playbackRate, accentNorm)) {
        setBanner('单词发音暂时不可用，请稍后再试。', 'info', false);
      }
    }
  }

  function findLocalWordMatch(term) {
    const norm = String(term || '')
      .trim()
      .replace(/^[^A-Za-z0-9]+|[^A-Za-z0-9]+$/g, '')
      .toLowerCase();
    if (!norm) return null;
    const wbHit = state.wordbook.find(
      (entry) => String(entry.normalized_term || entry.term || '').toLowerCase() === norm,
    );
    if (wbHit) {
      return {
        term: wbHit.term,
        normalized_term: norm,
        found: true,
        ipa: wbHit.ipa || '',
        part_of_speech: wbHit.part_of_speech || '',
        meaning: wbHit.meaning || '',
        context_meaning: wbHit.meaning || '',
        note: wbHit.note || '',
        example_en: wbHit.example_en || '',
        example_zh: wbHit.example_zh || '',
        in_wordbook: true,
      };
    }
    const allCards = [...state.learning, ...state.learned];
    for (const card of allCards) {
      const vocabHit = (card.vocabulary || []).find(
        (v) => String(v.term || '').trim().toLowerCase() === norm,
      );
      if (vocabHit) {
        return {
          term: vocabHit.term,
          normalized_term: norm,
          found: true,
          ipa: vocabHit.ipa || '',
          part_of_speech: vocabHit.part_of_speech || '',
          meaning: vocabHit.meaning || '',
          context_meaning: vocabHit.meaning || '',
          note: '',
          example_en: '',
          example_zh: '',
          in_wordbook: state.savedTermSet.has(norm),
        };
      }
    }
    return null;
  }

  async function openWordLookup(term, sentenceEn = '', sentenceZh = '') {
    elements.wordLookupTitle.textContent = term;
    const localHit = findLocalWordMatch(term);
    if (localHit) {
      renderWordLookupBody({
        ...localHit,
        example_en: sentenceEn || localHit.example_en || '',
        example_zh: sentenceZh || localHit.example_zh || '',
      });
    } else {
      elements.wordLookupBody.replaceChildren(
        node('p', 'workspace-muted', '正在查询免费有道词典…'),
      );
    }
    elements.wordLookupDialog.showModal();
    try {
      const data = await requestJson(`${API_ROOT}/lookup`, {
        method: 'POST',
        body: JSON.stringify({
          term,
          sentence_en: sentenceEn,
          sentence_zh: sentenceZh,
          actor: state.learning[state.index]?.pack?.generator || 'aion',
        }),
      });
      if (elements.wordLookupDialog.open) {
        renderWordLookupBody(data);
      }
    } catch (_error) {
      if (!localHit && elements.wordLookupDialog.open) {
        renderWordLookupBody({
          term,
          normalized_term: String(term || '').toLowerCase(),
          found: false,
          ipa: '',
          part_of_speech: '',
          meaning: '',
          context_meaning: '',
          note: '',
          example_en: sentenceEn,
          example_zh: sentenceZh,
          in_wordbook: state.savedTermSet.has(String(term || '').toLowerCase()),
        });
      }
    }
  }

  function renderWordLookupBody(data) {
    elements.wordLookupBody.replaceChildren();
    const head = node('div', 'session-item-top');
    const titleWrap = node('div');
    titleWrap.append(node('strong', '', data.term || ''));
    if (data.prototype && data.prototype.toLowerCase() !== String(data.term || '').toLowerCase()) {
      titleWrap.append(node('span', 'vocabulary-details', `原形：${data.prototype}`));
    }
    head.append(titleWrap);
    elements.wordLookupBody.append(head);

    const phonetics = node('div', 'dict-phonetics');
    const usLabel = data.usphone ? `美 /${data.usphone}/ 🔊` : '美音 🔊';
    const usBtn = node('button', 'vocab-mini-btn', usLabel);
    usBtn.type = 'button';
    usBtn.addEventListener('click', () => playWordAudio(data.term, 'us'));
    phonetics.append(usBtn);

    const ukLabel = data.ukphone ? `英 /${data.ukphone}/ 🔊` : '英音 🔊';
    const ukBtn = node('button', 'vocab-mini-btn', ukLabel);
    ukBtn.type = 'button';
    ukBtn.addEventListener('click', () => playWordAudio(data.term, 'uk'));
    phonetics.append(ukBtn);
    elements.wordLookupBody.append(phonetics);

    if (Array.isArray(data.exam_tags) && data.exam_tags.length) {
      const tagsWrap = node('div', 'dict-tags');
      data.exam_tags.forEach((tag) => tagsWrap.append(node('span', 'phrase-badge', tag)));
      elements.wordLookupBody.append(tagsWrap);
    }

    if (data.card_meaning) {
      const ctxBox = node('div', 'pattern-box');
      ctxBox.append(
        node('p', 'pattern-template', `本幕释义：${data.card_meaning}`),
      );
      elements.wordLookupBody.append(ctxBox);
    }

    if (Array.isArray(data.definitions) && data.definitions.length) {
      const defsList = node('div', 'dict-defs');
      data.definitions.forEach((defItem) => {
        const row = node('p', 'dict-def-row');
        if (defItem.pos) {
          row.append(node('strong', 'dict-pos', `${defItem.pos} `));
        }
        row.append(document.createTextNode(defItem.tran || ''));
        defsList.append(row);
      });
      elements.wordLookupBody.append(defsList);
    } else if (data.meaning) {
      elements.wordLookupBody.append(node('p', '', `释义：${data.meaning}`));
    } else {
      elements.wordLookupBody.append(
        node('p', 'workspace-muted', '有道暂未返回词条释义，可手动补一句中文或直接带原句存进单词本。'),
      );
    }

    if (data.note) {
      elements.wordLookupBody.append(node('p', 'workspace-muted', `记忆点：${data.note}`));
    }
    if (data.example_en) {
      const exBox = node('div', 'chinglish-item');
      exBox.append(
        node('p', '', data.example_en),
        node('p', 'workspace-muted', data.example_zh || ''),
      );
      elements.wordLookupBody.append(exBox);
    }

    const knownMeaning = data.card_meaning || data.context_meaning || data.meaning || '';
    const meaningWrap = node('div', 'form-section');
    const meaningInput = document.createElement('input');
    meaningInput.type = 'text';
    meaningInput.maxLength = 300;
    meaningInput.value = knownMeaning;
    meaningInput.placeholder = '收录到单词本的中文释义（可按本句语境微调）';
    meaningWrap.append(meaningInput);
    elements.wordLookupBody.append(meaningWrap);

    const norm = String(data.normalized_term || data.term || '').toLowerCase();
    const already = Boolean(data.in_wordbook || state.savedTermSet.has(norm));
    const saveBtn = node(
      'button',
      'peach-button generate-submit',
      already ? '★ 更新到单词本' : '☆ 收进单词本（带当前原句）',
    );
    saveBtn.type = 'button';
    saveBtn.addEventListener('click', async () => {
      saveBtn.disabled = true;
      await quickSaveToWordbook({
        term: data.term,
        ipa: data.ipa || '',
        part_of_speech: data.part_of_speech || '',
        meaning: meaningInput.value.trim(),
        example_en: data.example_en || '',
        example_zh: data.example_zh || '',
        note: data.note || '',
        source_type: 'lookup',
        auto_enrich: false,
      });
      elements.wordLookupDialog.close();
    });
    elements.wordLookupBody.append(saveBtn);
  }

  async function quickSaveToWordbook(entryPayload) {
    try {
      const saved = await requestJson(`${API_ROOT}/wordbook`, {
        method: 'POST',
        body: JSON.stringify(entryPayload),
      });
      state.savedTermSet.add(String(saved.normalized_term || saved.term || '').toLowerCase());
      generationNotice.show(`已收进单词本：${saved.term}`);
      loadWordbook(true);
      if (state.mode === 'theater') renderStage();
    } catch (error) {
      setBanner(error.message, 'error', false);
    }
  }

  // -------------------------------------------------------------------------
  // Roleplay View (Optional, Token-Controlled, Full History)
  // -------------------------------------------------------------------------

  function renderRoleplayView() {
    elements.roleplayView.replaceChildren();
    if (state.activeRoleplaySession) {
      elements.roleplayView.append(renderRoleplaySessionWorkspace(state.activeRoleplaySession));
    } else {
      elements.roleplayView.append(renderRoleplaySetupCard());
    }
    elements.roleplayView.append(renderRoleplayHistoryCard());
  }

  function renderRoleplaySetupCard() {
    const card = node('section', 'workspace-card');
    card.append(
      node('h2', '', '下场对戏（手动开启 · 省 Token 控轮数）'),
      node('p', 'workspace-muted', '不会自动开局。每轮只调用 1 次 AI，同时返还润色小纸条与接话灵感，可随时提前结束。'),
    );

    const form = node('form', 'roleplay-grid');
    const actorField = node('div', 'roleplay-field');
    actorField.append(node('label', '', '和谁对戏'));
    const actorSelect = document.createElement('select');
    generationActorOptions(state.overview).forEach((actor) => {
      const opt = document.createElement('option');
      opt.value = actor.id;
      opt.textContent = actor.name || actorMeta(actor.id).name;
      actorSelect.append(opt);
    });
    actorField.append(actorSelect);

    const roundsField = node('div', 'roleplay-field');
    roundsField.append(node('label', '', '轮数上限（控制 Token 开销）'));
    const roundsSelect = document.createElement('select');
    [
      { val: '3', text: '3 轮（轻量速战 · 最多 3 次对话调用）' },
      { val: '4', text: '4 轮（默认推荐 · 有起伏好收尾）' },
      { val: '5', text: '5 轮（沉浸演完 · 适合多回合拉扯）' },
    ].forEach((r) => {
      const opt = document.createElement('option');
      opt.value = r.val;
      opt.textContent = r.text;
      if (r.val === '4') opt.selected = true;
      roundsSelect.append(opt);
    });
    roundsField.append(roundsSelect);

    const cardField = node('div', 'roleplay-field');
    cardField.append(node('label', '', '关联卡片剧本（选带剧本卡片开场 0 消耗）'));
    const cardSelect = document.createElement('select');
    const freeOpt = document.createElement('option');
    freeOpt.value = '';
    freeOpt.textContent = '不关联卡片 · 自由开场';
    cardSelect.append(freeOpt);
    [...state.learning, ...state.learned].forEach((c) => {
      const opt = document.createElement('option');
      opt.value = String(c.id);
      const hasStarter = Boolean(c.notes && c.notes.roleplay_starter);
      opt.textContent = `${c.title}${hasStarter ? '（带开场白 · 0 Token 开局）' : ''}`;
      if (String(c.id) === String(state.roleplaySetupCardId)) opt.selected = true;
      cardSelect.append(opt);
    });
    cardField.append(cardSelect);

    const customField = node('div', 'roleplay-field');
    customField.append(node('label', '', '自定义场景脑洞（可选，留空则用卡片剧本或随机生活趣事）'));
    const customInput = document.createElement('textarea');
    customInput.maxLength = 300;
    customInput.placeholder = '例如：你在便利店买错冰美式，被我当场抓包还嘴硬';
    customField.append(customInput);

    const submit = node('button', 'peach-button', '开始这场对戏');
    submit.type = 'submit';
    submit.disabled = state.roleplayBusy;
    if (state.roleplayBusy) submit.textContent = '正在搭好戏台…';

    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      if (state.roleplayBusy) return;
      state.roleplayBusy = true;
      renderRoleplayView();
      try {
        const session = await requestJson(`${API_ROOT}/roleplay/sessions`, {
          method: 'POST',
          body: JSON.stringify({
            actor: actorSelect.value,
            max_rounds: Number(roundsSelect.value) || 4,
            card_id: cardSelect.value ? Number(cardSelect.value) : null,
            custom_scenario: customInput.value.trim(),
          }),
        });
        state.activeRoleplaySession = session;
        state.roleplayHintsOpen = false;
        state.roleplayDraft = '';
        await loadRoleplaySessions(true);
      } catch (error) {
        setBanner(error.message, 'error', false);
      } finally {
        state.roleplayBusy = false;
        render();
      }
    });

    form.append(actorField, roundsField, cardField, customField, submit);
    card.append(form);
    return card;
  }

  function renderRoleplaySessionWorkspace(session) {
    const progress = roleplaySessionProgress(session);
    const card = node('section', 'workspace-card');

    const headerBar = node('div', 'roleplay-header-bar');
    const titleBox = node('div');
    titleBox.append(
      node('h2', '', session.title || '英语小对戏'),
      node(
        'p',
        'workspace-muted',
        `${session.scenario_zh || ''}${session.mission_zh ? ` · 小目标：${session.mission_zh}` : ''}`,
      ),
    );
    const topBtns = node('div', 'card-audio-controls');
    const backBtn = node('button', 'audio-chip', '← 新建 / 列表');
    backBtn.type = 'button';
    backBtn.addEventListener('click', () => {
      state.activeRoleplaySession = null;
      render();
    });
    topBtns.append(backBtn);
    if (!progress.isCompleted) {
      const finishBtn = node('button', 'audio-chip', '提前结束');
      finishBtn.type = 'button';
      finishBtn.disabled = state.roleplayBusy;
      finishBtn.addEventListener('click', () => finishActiveRoleplay(session.id));
      topBtns.append(finishBtn);
    }
    headerBar.append(titleBox, topBtns);
    card.append(headerBar);

    if (Array.isArray(session.target_phrases) && session.target_phrases.length) {
      const badges = node('div', 'roleplay-badges');
      session.target_phrases.forEach((phrase) => {
        const b = node('button', 'phrase-badge', `☆ ${phrase}`);
        b.type = 'button';
        b.style.border = '0';
        b.style.cursor = 'pointer';
        b.addEventListener('click', () => openWordLookup(phrase, '', ''));
        badges.append(b);
      });
      card.append(badges);
    }

    const turnsList = node('div', 'roleplay-turns');
    (session.turns || []).forEach((turn) => {
      const isUser = turn.speaker === 'user';
      const meta = actorMeta(turn.speaker);
      const wrap = node('div', `turn ${isUser ? 'turn--user' : 'turn--ai'}`);
      const idRow = node('div', 'identity');
      const avatar = node('img', 'avatar');
      avatar.src = meta.avatar;
      avatar.alt = '';
      idRow.append(avatar, node('span', 'speaker-name', meta.name));
      wrap.append(idRow);

      const sentenceRow = node('div', 'sentence-row');
      const wordsBox = node('div', 'sentence-words');
      renderClickableEnglish(wordsBox, turn.english || '', turn.english || '', turn.translation || '');
      sentenceRow.append(wordsBox);

      if (turn.translation) {
        const tBtn = node('button', 'sentence-toggle-btn', '译');
        tBtn.type = 'button';
        const transP = node('p', 'translation', turn.translation);
        transP.hidden = true;
        tBtn.setAttribute('aria-expanded', 'false');
        tBtn.addEventListener('click', () => {
          transP.hidden = !transP.hidden;
          tBtn.setAttribute('aria-expanded', String(!transP.hidden));
        });
        sentenceRow.append(tBtn);
        wrap.append(sentenceRow, transP);
      } else {
        wrap.append(sentenceRow);
      }

      if (isUser && turn.feedback && (turn.feedback.natural_rewrite || turn.feedback.tip)) {
        const fbDetails = node('details', 'feedback-note');
        fbDetails.append(node('summary', '', '✨ 润色小纸条（点开看地道改写）'));
        if (turn.feedback.natural_rewrite) {
          fbDetails.append(node('p', '', `地道说法：${turn.feedback.natural_rewrite}`));
        }
        if (turn.feedback.tip) {
          fbDetails.append(node('p', 'workspace-muted', turn.feedback.tip));
        }
        wrap.append(fbDetails);
      }
      turnsList.append(wrap);
    });
    card.append(turnsList);

    if (progress.canReply) {
      if (progress.latestHints.length && state.roleplayHintsOpen) {
        const hintsBox = node('div', 'hints-box');
        hintsBox.append(node('strong', '', '接话灵感（直接点选可填入输入框，不耗额外 Token）：'));
        progress.latestHints.forEach((hint) => {
          const btn = node('button', 'hint-pick-btn', hint);
          btn.type = 'button';
          btn.addEventListener('click', () => {
            state.roleplayDraft = hint;
            renderRoleplayView();
          });
          hintsBox.append(btn);
        });
        card.append(hintsBox);
      }

      const composer = node('form', 'roleplay-composer');
      const textarea = document.createElement('textarea');
      textarea.placeholder = `第 ${progress.currentRound + 1}/${progress.maxRounds} 轮：输入英文接话（可用微信/系统语音输入法转文字）…`;
      textarea.maxLength = 600;
      textarea.value = state.roleplayDraft;
      textarea.addEventListener('input', () => {
        state.roleplayDraft = textarea.value;
      });
      const actions = node('div', 'composer-actions');
      const hintBtn = node('button', 'secondary-pill-button', '💡 给我灵感');
      hintBtn.type = 'button';
      hintBtn.disabled = !progress.latestHints.length;
      hintBtn.addEventListener('click', () => {
        state.roleplayHintsOpen = !state.roleplayHintsOpen;
        renderRoleplayView();
      });

      const sendBtn = node(
        'button',
        'peach-button',
        state.roleplayBusy ? '对方正在接话…' : `发送（${progress.currentRound + 1}/${progress.maxRounds}）`,
      );
      sendBtn.type = 'submit';
      sendBtn.disabled = state.roleplayBusy;
      composer.addEventListener('submit', async (event) => {
        event.preventDefault();
        const text = textarea.value.trim();
        if (!text || state.roleplayBusy) return;
        await sendRoleplayReply(session.id, text);
      });
      actions.append(hintBtn, sendBtn);
      composer.append(textarea, actions);
      card.append(composer);
    } else if (session.summary && (session.summary.comment || (session.summary.highlights || []).length)) {
      const sumBox = node('div', 'pattern-box');
      sumBox.append(
        node('p', 'pattern-template', '本场对戏已收官 🎉'),
        node('p', 'pattern-meaning', session.summary.comment || ''),
      );
      if (Array.isArray(session.summary.highlights) && session.summary.highlights.length) {
        const hlWrap = node('div', 'roleplay-badges');
        session.summary.highlights.forEach((hl) => {
          const btn = node('button', 'phrase-badge', `☆ 收藏：${hl}`);
          btn.type = 'button';
          btn.style.border = '0';
          btn.style.cursor = 'pointer';
          btn.addEventListener('click', () => openWordLookup(hl, '', ''));
          hlWrap.append(btn);
        });
        sumBox.append(hlWrap);
      }
      if (session.summary.next_tip) {
        sumBox.append(node('p', 'workspace-muted', session.summary.next_tip));
      }
      card.append(sumBox);
    }

    return card;
  }

  function renderRoleplayHistoryCard() {
    const card = node('section', 'workspace-card');
    card.append(
      node('h3', '', `历史对戏档案（${state.roleplaySessions.length}）`),
      node('p', 'workspace-muted', '每一场对话和润色小纸条都保留在这里，随时点开复盘。'),
    );
    const list = node('div', 'session-list');
    if (!state.roleplaySessions.length) {
      list.append(node('p', 'workspace-muted', '还没有对戏记录，想练口语时随时开一局。'));
    } else {
      state.roleplaySessions.forEach((sess) => {
        const item = node('div', 'session-item');
        const top = node('div', 'session-item-top');
        const info = node('div');
        info.append(
          node('strong', '', sess.title || '英语小对戏'),
          node(
            'div',
            'vocabulary-details',
            `${actorMeta(sess.actor).name} · ${sess.current_round}/${sess.max_rounds} 轮 · ${formatPackDate(sess.updated_at)}`,
          ),
        );
        const pill = node(
          'span',
          'mastery-pill',
          sess.status === 'completed' ? '已收官' : '进行中',
        );
        pill.dataset.mastery = sess.status === 'completed' ? 'mastered' : 'learning';
        top.append(info, pill);

        const rowActions = node('div', 'card-audio-controls');
        const openBtn = node('button', 'audio-chip', sess.status === 'completed' ? '回看记录' : '继续对戏');
        openBtn.type = 'button';
        openBtn.addEventListener('click', () => openRoleplaySession(sess.id));
        const delBtn = node('button', 'audio-chip', '删除');
        delBtn.type = 'button';
        delBtn.addEventListener('click', () => removeRoleplaySession(sess.id));
        rowActions.append(openBtn, delBtn);

        item.append(top, node('p', 'workspace-muted', sess.scenario_zh || ''), rowActions);
        list.append(item);
      });
    }
    card.append(list);
    return card;
  }

  async function openRoleplaySession(sessionId) {
    try {
      const session = await requestJson(`${API_ROOT}/roleplay/sessions/${sessionId}`);
      state.activeRoleplaySession = session;
      state.roleplayHintsOpen = false;
      state.roleplayDraft = '';
      switchMode('roleplay');
    } catch (error) {
      setBanner(error.message, 'error', false);
    }
  }

  async function sendRoleplayReply(sessionId, englishText) {
    state.roleplayBusy = true;
    renderRoleplayView();
    try {
      const updated = await requestJson(`${API_ROOT}/roleplay/sessions/${sessionId}/turns`, {
        method: 'POST',
        body: JSON.stringify({ english: englishText }),
      });
      state.activeRoleplaySession = updated;
      state.roleplayDraft = '';
      state.roleplayHintsOpen = false;
      await loadRoleplaySessions(true);
    } catch (error) {
      setBanner(error.message, 'error', false);
    } finally {
      state.roleplayBusy = false;
      render();
    }
  }

  async function finishActiveRoleplay(sessionId) {
    state.roleplayBusy = true;
    renderRoleplayView();
    try {
      const updated = await requestJson(`${API_ROOT}/roleplay/sessions/${sessionId}/finish`, {
        method: 'POST',
      });
      state.activeRoleplaySession = updated;
      await loadRoleplaySessions(true);
    } catch (error) {
      setBanner(error.message, 'error', false);
    } finally {
      state.roleplayBusy = false;
      render();
    }
  }

  async function removeRoleplaySession(sessionId) {
    try {
      await requestJson(`${API_ROOT}/roleplay/sessions/${sessionId}`, {
        method: 'DELETE',
      });
      if (state.activeRoleplaySession && Number(state.activeRoleplaySession.id) === Number(sessionId)) {
        state.activeRoleplaySession = null;
      }
      await loadRoleplaySessions(true);
      render();
    } catch (error) {
      setBanner(error.message, 'error', false);
    }
  }

  // -------------------------------------------------------------------------
  // Wordbook & SRS Review View
  // -------------------------------------------------------------------------

  function renderWordbookView() {
    elements.wordbookView.replaceChildren();
    if (state.reviewing) {
      elements.wordbookView.append(renderVocabReviewCard());
      return;
    }

    const card = node('section', 'workspace-card');
    const toolbar = node('div', 'wordbook-toolbar');

    const topRow = node('div', 'wordbook-top-row');
    const searchInput = document.createElement('input');
    searchInput.type = 'search';
    searchInput.placeholder = '搜索生词、中文释义或原句…';
    searchInput.value = state.wordbookSearch;
    searchInput.addEventListener('input', () => {
      state.wordbookSearch = searchInput.value;
      renderWordbookListOnly(listWrap);
    });

    const addBtn = node('button', 'secondary-pill-button', '+ 记一个词');
    addBtn.type = 'button';
    addBtn.addEventListener('click', () => {
      elements.addWordError.hidden = true;
      elements.addWordForm.reset();
      elements.addWordDialog.showModal();
    });

    const reviewBtn = node('button', 'peach-button', '开始刷词复习');
    reviewBtn.type = 'button';
    reviewBtn.addEventListener('click', startVocabReview);

    topRow.append(searchInput, addBtn, reviewBtn);
    toolbar.append(topRow);

    const filterRow = node('div', 'chip-grid');
    [
      { id: 'all', label: `全部 ${state.wordbookCounts.total || state.wordbook.length}` },
      { id: 'due', label: `待复习 ${state.wordbookCounts.due || 0}` },
      { id: 'new', label: `新词 ${state.wordbookCounts.new || 0}` },
      { id: 'learning', label: `学习中 ${state.wordbookCounts.learning || 0}` },
      { id: 'mastered', label: `已拿下 ${state.wordbookCounts.mastered || 0}` },
    ].forEach((tab) => {
      const chip = node(
        'button',
        `choice-chip ${state.wordbookFilter === tab.id ? 'is-selected' : ''}`,
        tab.label,
      );
      chip.type = 'button';
      chip.addEventListener('click', () => {
        state.wordbookFilter = tab.id;
        renderWordbookView();
      });
      filterRow.append(chip);
    });
    toolbar.append(filterRow);
    card.append(toolbar);

    const listWrap = node('div', 'wordbook-list');
    renderWordbookListOnly(listWrap);
    card.append(listWrap);
    elements.wordbookView.append(card);
  }

  function renderWordbookListOnly(listWrap) {
    listWrap.replaceChildren();
    const filtered = filterVocabEntries(
      state.wordbook,
      state.wordbookFilter,
      state.wordbookSearch,
    );
    if (!filtered.length) {
      listWrap.append(node('p', 'archive-empty', '这里还没有符合条件的生词。点剧场里的任意英文单词即可收进来。'));
      return;
    }
    const masteryLabel = { new: '新词', learning: '学习中', mastered: '已拿下' };
    filtered.forEach((entry) => {
      const item = node('div', 'wordbook-item');
      const top = node('div', 'wordbook-item-top');
      const left = node('div');
      left.append(
        node('strong', '', entry.term),
        node('span', 'vocabulary-details', [entry.ipa, entry.part_of_speech].filter(Boolean).join(' · ')),
      );
      const right = node('div', 'vocab-actions');
      const pill = node('span', 'mastery-pill', masteryLabel[entry.mastery] || entry.mastery);
      pill.dataset.mastery = entry.mastery;
      const speakBtn = node('button', 'vocab-mini-btn', '🔊');
      speakBtn.type = 'button';
      speakBtn.addEventListener('click', () => playWordAudio(entry.term));
      const delBtn = node('button', 'vocab-mini-btn', '删');
      delBtn.type = 'button';
      delBtn.addEventListener('click', () => removeWordbookEntry(entry.id));
      right.append(pill, speakBtn, delBtn);
      top.append(left, right);

      item.append(top, node('p', '', entry.meaning || ''));
      if (entry.example_en) {
        const ex = node('div', 'chinglish-item');
        ex.append(
          node('p', '', entry.example_en),
          node('p', 'workspace-muted', entry.example_zh || ''),
        );
        item.append(ex);
      }
      if (entry.note) {
        item.append(node('p', 'workspace-muted', `备注：${entry.note}`));
      }
      listWrap.append(item);
    });
  }

  function startVocabReview() {
    const due = filterVocabEntries(state.wordbook, 'due', '');
    const pool = due.length ? due : [...state.wordbook];
    if (!pool.length) {
      setBanner('单词本还是空的，先去小剧场收几个顺眼的词吧。', 'info', false);
      return;
    }
    state.reviewQueue = pool.slice(0, 15);
    state.reviewIndex = 0;
    state.reviewRevealed = false;
    state.reviewing = true;
    renderWordbookView();
  }

  function renderVocabReviewCard() {
    const card = node('section', 'workspace-card');
    const entry = state.reviewQueue[state.reviewIndex];
    if (!entry) {
      card.append(
        node('h2', '', '这一轮刷完啦 🎉'),
        node('p', 'workspace-muted', '刚才复习的词都已经按记忆曲线排好了下次出现时间。'),
      );
      const backBtn = node('button', 'peach-button generate-submit', '回到单词本');
      backBtn.type = 'button';
      backBtn.addEventListener('click', () => {
        state.reviewing = false;
        renderWordbookView();
      });
      card.append(backBtn);
      return card;
    }

    const header = node('div', 'roleplay-header-bar');
    header.append(
      node('strong', '', `刷词复习 · ${state.reviewIndex + 1} / ${state.reviewQueue.length}`),
    );
    const exitBtn = node('button', 'audio-chip', '退出复习');
    exitBtn.type = 'button';
    exitBtn.addEventListener('click', () => {
      state.reviewing = false;
      renderWordbookView();
    });
    header.append(exitBtn);
    card.append(header);

    const reviewBox = node('div', 'review-card');
    const cloze = buildVocabClozePrompt(entry);
    reviewBox.append(node('div', 'review-term', entry.term));
    if (entry.ipa) reviewBox.append(node('div', 'vocabulary-details', entry.ipa));
    if (cloze) {
      reviewBox.append(node('p', 'quiz-sentence', cloze));
    }
    const speakBtn = node('button', 'secondary-pill-button', '🔊 听发音');
    speakBtn.type = 'button';
    speakBtn.addEventListener('click', () => playWordAudio(entry.term));
    reviewBox.append(speakBtn);

    if (!state.reviewRevealed) {
      const revealBtn = node('button', 'peach-button', '显示释义与原句');
      revealBtn.type = 'button';
      revealBtn.addEventListener('click', () => {
        state.reviewRevealed = true;
        renderWordbookView();
      });
      reviewBox.append(revealBtn);
    } else {
      reviewBox.append(node('p', '', entry.meaning || ''));
      if (entry.example_en) {
        const ex = node('div', 'chinglish-item');
        ex.append(
          node('p', '', entry.example_en),
          node('p', 'workspace-muted', entry.example_zh || ''),
        );
        reviewBox.append(ex);
      }
      if (entry.note) reviewBox.append(node('p', 'workspace-muted', entry.note));

      const ratings = node('div', 'review-ratings');
      [
        { id: 'again', label: '忘了 (12h)' },
        { id: 'hard', label: '模糊 (1天)' },
        { id: 'good', label: '记牢了' },
        { id: 'easy', label: '太简单' },
      ].forEach((r) => {
        const btn = node('button', 'quiz-option', r.label);
        btn.type = 'button';
        btn.addEventListener('click', () => submitVocabReview(entry.id, r.id));
        ratings.append(btn);
      });
      reviewBox.append(ratings);
    }

    card.append(reviewBox);
    return card;
  }

  async function submitVocabReview(entryId, rating) {
    try {
      await requestJson(`${API_ROOT}/wordbook/${entryId}/review`, {
        method: 'POST',
        body: JSON.stringify({ rating }),
      });
      state.reviewIndex += 1;
      state.reviewRevealed = false;
      await loadWordbook(true);
      renderWordbookView();
    } catch (error) {
      setBanner(error.message, 'error', false);
    }
  }

  async function removeWordbookEntry(entryId) {
    try {
      await requestJson(`${API_ROOT}/wordbook/${entryId}`, { method: 'DELETE' });
      await loadWordbook(true);
      renderWordbookView();
    } catch (error) {
      setBanner(error.message, 'error', false);
    }
  }

  async function submitAddWordForm(event) {
    event.preventDefault();
    const term = elements.addWordTerm.value.trim();
    if (!term) return;
    elements.addWordSubmit.disabled = true;
    elements.addWordError.hidden = true;
    elements.addWordSubmit.textContent = elements.addWordMeaning.value.trim()
      ? '正在保存…'
      : '正在从有道补全释义…';
    try {
      await requestJson(`${API_ROOT}/wordbook`, {
        method: 'POST',
        body: JSON.stringify({
          term,
          meaning: elements.addWordMeaning.value.trim(),
          example_en: elements.addWordExample.value.trim(),
          note: elements.addWordNote.value.trim(),
          source_type: 'manual',
          auto_enrich: false,
        }),
      });
      elements.addWordDialog.close();
      await loadWordbook(true);
      renderWordbookView();
      generationNotice.show(`已收录：${term}`);
    } catch (error) {
      elements.addWordError.textContent = error.message;
      elements.addWordError.hidden = false;
    } finally {
      elements.addWordSubmit.disabled = false;
      elements.addWordSubmit.textContent = '收进单词本';
    }
  }

  // -------------------------------------------------------------------------
  // Audio Helpers & Card Status
  // -------------------------------------------------------------------------

  function markAudioPlaybackFailed(utteranceId) {
    state = reduceUIState(state, {
      type: 'audio-updated',
      utteranceId,
      audio: {
        utterance_id: utteranceId,
        status: 'failed',
        message: 'Audio is unavailable; retry is available.',
      },
    });
  }

  function playAudioFile(url) {
    return playbackController.play(url, { rate: state.playbackRate });
  }

  async function retryAudio(utteranceId) {
    state = reduceUIState(state, {
      type: 'audio-retrying',
      utteranceId,
    });
    render();
    try {
      const audio = await requestJson(
        `${API_ROOT}/audio/${encodeURIComponent(utteranceId)}/retry`,
        { method: 'POST' },
      );
      state = reduceUIState(state, {
        type: 'audio-updated',
        utteranceId,
        audio,
      });
      const presentation = audioRetryPresentation(audio);
      setBanner(
        presentation.message,
        presentation.success ? 'success' : 'error',
        false,
      );
    } catch (error) {
      state = reduceUIState(state, {
        type: 'audio-updated',
        utteranceId,
        audio: { status: 'failed', message: error.message },
      });
      setBanner(error.message, 'error', false);
    }
    render();
  }

  async function learnCard(card) {
    if (state.busyCardId) return;
    stopSequencePlayback(false);
    state.busyCardId = card.id;
    renderStage();
    try {
      await requestJson(`${API_ROOT}/cards/${card.id}/status`, {
        method: 'PATCH',
        body: JSON.stringify({ status: 'learned' }),
      });
      const liveArticle = elements.cardRegion.querySelector('.learning-card');
      if (liveArticle) liveArticle.classList.add('is-exiting');
      await animationPause(230);
      state = reduceUIState(state, {
        type: 'learn-card',
        cardId: card.id,
      });
      state.busyCardId = null;
      state.index = Math.min(
        state.index,
        Math.max(0, state.learning.length - 1),
      );
      updateOverviewCounts();
      showUndo();
      render();
    } catch (error) {
      state.busyCardId = null;
      setBanner(error.message, 'error', true);
      render();
    }
  }

  function animationPause(milliseconds) {
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      return Promise.resolve();
    }
    return new Promise((resolve) => {
      window.setTimeout(resolve, milliseconds);
    });
  }

  function showUndo() {
    window.clearTimeout(undoTimer);
    elements.undoToast.hidden = false;
    elements.undoToast.classList.add('is-visible');
    undoTimer = window.setTimeout(() => {
      state.undo = null;
      elements.undoToast.classList.remove('is-visible');
      elements.undoToast.hidden = true;
    }, 5000);
  }

  async function undoLearn() {
    if (!state.undo) return;
    const undoCardId = state.undo.card.id;
    const undoIndex = state.undo.index;
    elements.undoButton.disabled = true;
    try {
      await requestJson(
        `${API_ROOT}/cards/${undoCardId}/status`,
        {
          method: 'PATCH',
          body: JSON.stringify({ status: 'learning' }),
        },
      );
      state = reduceUIState(state, { type: 'undo-learn' });
      state.index = Math.max(0, Math.min(undoIndex, state.learning.length - 1));
      updateOverviewCounts();
      window.clearTimeout(undoTimer);
      elements.undoToast.hidden = true;
      elements.undoToast.classList.remove('is-visible');
      render();
    } catch (error) {
      setBanner(error.message, 'error', true);
    } finally {
      elements.undoButton.disabled = false;
    }
  }

  function changeCard(delta) {
    if (state.learning.length < 2 || state.busyCardId) return;
    stopSequencePlayback(false);
    state.index = nextLearningIndex(
      state.index,
      state.learning.length,
      delta,
    );
    renderHeader();
    renderStage({
      motionClass: cardMotionClass(delta),
      resetScroll: true,
    });
    elements.cardRegion.focus({ preventScroll: true });
  }

  // -------------------------------------------------------------------------
  // Archive Drawer
  // -------------------------------------------------------------------------

  function renderArchive() {
    if (!elements.archiveDialog.open) return;
    elements.archiveLearningTab.classList.toggle('is-active', state.archiveTab === 'learning');
    elements.archiveLearnedTab.classList.toggle('is-active', state.archiveTab === 'learned');
    elements.archiveRoleplayTab.classList.toggle('is-active', state.archiveTab === 'roleplay');
    elements.archiveLearningTab.setAttribute('aria-selected', String(state.archiveTab === 'learning'));
    elements.archiveLearnedTab.setAttribute('aria-selected', String(state.archiveTab === 'learned'));
    elements.archiveRoleplayTab.setAttribute('aria-selected', String(state.archiveTab === 'roleplay'));
    elements.archiveLearningTab.textContent = `正在学 ${state.learning.length}`;
    elements.archiveLearnedTab.textContent = `已学会 ${state.learned.length}`;
    elements.archiveRoleplayTab.textContent = `对戏记录 ${state.roleplaySessions.length}`;
    elements.archiveList.replaceChildren();

    if (state.archiveTab === 'roleplay') {
      if (!state.roleplaySessions.length) {
        elements.archiveList.append(node('p', 'archive-empty', '还没有保存的对戏记录。'));
        return;
      }
      state.roleplaySessions.forEach((sess) => {
        const box = node('div', 'archive-card');
        const body = node('div', 'archive-summary');
        const copy = node('span');
        copy.append(
          node('strong', '', sess.title || '英语小对戏'),
          node('small', '', `${actorMeta(sess.actor).name} · ${sess.current_round}/${sess.max_rounds} 轮 · ${sess.status === 'completed' ? '已收官' : '进行中'}`),
        );
        const btn = node('button', 'audio-chip', '打开');
        btn.type = 'button';
        btn.addEventListener('click', () => {
          elements.archiveDialog.close();
          openRoleplaySession(sess.id);
        });
        body.append(copy, btn);
        box.append(body);
        elements.archiveList.append(box);
      });
      return;
    }

    const activeItems = state.archiveTab === 'learning'
      ? state.learning
      : state.learned;
    if (!activeItems.length) {
      elements.archiveList.append(node(
        'p',
        'archive-empty',
        state.archiveTab === 'learning'
          ? '卡片架上暂时没有正在学的内容。'
          : '学会的卡片会安静地收在这里。',
      ));
      return;
    }
    activeItems.forEach((card) => {
      elements.archiveList.append(renderArchiveCard(card));
    });
  }

  function renderArchiveCard(card) {
    const details = node('details', 'archive-card');
    const summary = node('summary', 'archive-summary');
    const copy = node('span');
    copy.append(
      node('strong', '', card.title || 'A little scene'),
      node('small', '', formatPackDate(card.pack && card.pack.created_at)),
    );
    summary.append(copy, node('span', 'archive-chevron', '⌄'));
    details.append(summary);
    const body = node('div', 'archive-card-body');
    buildArchiveReviewRows(card, window.location.origin).forEach((row) => {
      const utterance = row.utterance;
      const meta = actorMeta(utterance.speaker);
      const line = node(
        'div',
        `archive-line ${utterance.speaker === 'user' ? 'is-user' : ''}`,
      );
      const lineHeading = node('div', 'archive-line-heading');
      lineHeading.append(node('b', '', meta.name));
      if (row.audioAction) {
        lineHeading.append(renderArchiveAudioButton(row.audioAction, meta));
      }
      const pEn = node('p', '');
      renderClickableEnglish(pEn, utterance.english || '', utterance.english || '', utterance.translation || '');
      line.append(
        lineHeading,
        pEn,
        node('small', '', utterance.translation || ''),
      );
      body.append(line);
    });
    if (card.vocabulary && card.vocabulary.length) {
      body.append(renderVocabulary(card.vocabulary, card));
    }
    const action = node(
      'button',
      'archive-action',
      state.archiveTab === 'learning' ? '回到这一幕' : '重新学习',
    );
    action.type = 'button';
    if (state.archiveTab === 'learning') {
      action.addEventListener('click', () => {
        const index = state.learning.findIndex(
          (item) => Number(item.id) === Number(card.id),
        );
        if (index >= 0) state.index = index;
        elements.archiveDialog.close();
        switchMode('theater');
        elements.cardRegion.focus();
      });
    } else {
      action.addEventListener('click', () => relearnCard(card.id));
    }
    body.append(action);
    details.append(body);
    return details;
  }

  function renderArchiveAudioButton(audioAction, meta) {
    return renderSingleAudioButton(
      audioAction,
      meta,
      'archive-audio-button',
    );
  }

  async function relearnCard(cardId) {
    try {
      await requestJson(`${API_ROOT}/cards/${cardId}/status`, {
        method: 'PATCH',
        body: JSON.stringify({ status: 'learning' }),
      });
      state = reduceUIState(state, { type: 'relearn-card', cardId });
      state.index = 0;
      updateOverviewCounts();
      render();
      setBanner('这张卡片已经回到“正在学”。', 'success', false);
    } catch (error) {
      setBanner(error.message, 'error', true);
    }
  }

  function openArchive() {
    state.archiveTab = 'learning';
    elements.archiveDialog.showModal();
    if (!state.roleplayLoaded) loadRoleplaySessions(true);
    renderArchive();
  }

  // -------------------------------------------------------------------------
  // Generation Sheet
  // -------------------------------------------------------------------------

  function renderThemeAndStyleChoices() {
    const themes = state.overview.themes || DEFAULT_THEMES;
    elements.themeChoices.replaceChildren();
    themes.forEach((t) => {
      const btn = node(
        'button',
        `choice-chip ${state.selectedTheme === t.id ? 'is-selected' : ''}`,
        t.label,
      );
      btn.type = 'button';
      btn.addEventListener('click', () => {
        state.selectedTheme = t.id;
        renderThemeAndStyleChoices();
      });
      elements.themeChoices.append(btn);
    });
    elements.customTopicWrap.hidden = state.selectedTheme !== 'custom';

    const styles = state.overview.styles || DEFAULT_STYLES;
    elements.styleChoices.replaceChildren();
    styles.forEach((s) => {
      const btn = node(
        'button',
        `choice-chip ${state.selectedStyle === s.id ? 'is-selected' : ''}`,
        s.label,
      );
      btn.type = 'button';
      btn.addEventListener('click', () => {
        state.selectedStyle = s.id;
        renderThemeAndStyleChoices();
      });
      elements.styleChoices.append(btn);
    });
  }

  function openGenerateSheet() {
    renderActorChoices();
    renderThemeAndStyleChoices();
    elements.generateError.hidden = true;
    elements.generateError.textContent = '';
    elements.generateDialog.showModal();
    if (!state.voicesReady) loadVoiceOptions();
    const selected = elements.actorChoices.querySelector(
      'input[name="generator"]:checked',
    );
    if (selected) loadContextOptions(selected.value);
  }

  function renderActorChoices() {
    elements.actorChoices.replaceChildren();
    const actors = generationActorOptions(state.overview);
    actors.forEach((actor, index) => {
      const label = node('label', 'actor-choice');
      const input = document.createElement('input');
      input.type = 'radio';
      input.name = 'generator';
      input.value = actor.id;
      input.checked = pendingGeneration
        ? actor.id === pendingGeneration.actor
        : index === 0;
      const avatar = node('img');
      avatar.src = actorMeta(actor.id).avatar;
      avatar.alt = '';
      const copy = node('span');
      copy.append(
        node('strong', '', actor.name || actorMeta(actor.id).name),
        node('small', '', '用这一位的视角与表达生成'),
      );
      label.append(input, avatar, copy);
      input.addEventListener('change', () => loadContextOptions(actor.id));
      elements.actorChoices.append(label);
    });
  }

  async function loadContextOptions(actor) {
    const requestMeta = {
      actor,
      token: contextRequestToken + 1,
    };
    contextRequestToken = requestMeta.token;
    elements.contextSelect.disabled = true;
    elements.contextSelect.dataset.learningDayEnd = '';
    elements.contextMeta.textContent = '正在数今天留下的消息…';
    try {
      const payload = await requestJson(
        `${API_ROOT}/context-options?actor=${encodeURIComponent(actor)}`,
      );
      const selected = elements.actorChoices.querySelector(
        'input[name="generator"]:checked',
      );
      const latest = {
        actor: selected ? selected.value : '',
        token: contextRequestToken,
      };
      if (!isCurrentContextRequest(requestMeta, latest)) {
        return { stale: true };
      }
      const fallback = buildContextOptions(payload.context_total);
      const options = Array.isArray(payload.options)
        ? payload.options
        : fallback.options;
      const defaultValue = payload.default !== undefined
        ? payload.default
        : fallback.defaultValue;
      const pendingLimit = (
        pendingGeneration
        && pendingGeneration.actor === actor
      ) ? pendingGeneration.contextLimit : null;
      const displayedOptions = [...options];
      if (
        pendingLimit !== null
        && !displayedOptions.some(
          (value) => Number(value) === Number(pendingLimit),
        )
      ) {
        displayedOptions.push(pendingLimit);
      }
      elements.contextSelect.replaceChildren();
      displayedOptions.forEach((value) => {
        const option = document.createElement('option');
        option.value = String(value);
        option.textContent = pendingLimit !== null
          && Number(value) === Number(pendingLimit)
          && !options.some(
            (offered) => Number(offered) === Number(pendingLimit),
          )
          ? `重试上次待确认请求（${value} 条）`
          : Number(payload.context_total) === 0
          ? '自由创作（0 条）'
          : Number(value) === Number(payload.context_total)
          ? `全部 ${value} 条`
          : `最近 ${value} 条`;
        option.selected = Number(value) === Number(
          pendingLimit === null ? defaultValue : pendingLimit,
        );
        elements.contextSelect.append(option);
      });
      if (!displayedOptions.length) {
        const option = document.createElement('option');
        option.value = '0';
        option.textContent = '自由创作（0 条）';
        elements.contextSelect.append(option);
      }
      elements.contextSelect.disabled = false;
      const snapshotEnd = Number(payload.learning_day_end);
      elements.contextSelect.dataset.learningDayEnd = (
        Number.isFinite(snapshotEnd) && snapshotEnd > 0
      ) ? String(snapshotEnd) : '';
      const total = Math.max(0, Number(payload.context_total) || 0);
      elements.contextMeta.textContent = total === 0
        ? '今天还没有可用消息，也可以按选定主题自由创作。'
        : `从学习日 05:00 起，共有 ${total} 条可用消息。`;
      elements.learningDay.textContent = formatLearningDay(
        payload.learning_day_start,
      );
      return { stale: false };
    } catch (error) {
      const selected = elements.actorChoices.querySelector(
        'input[name="generator"]:checked',
      );
      const latest = {
        actor: selected ? selected.value : '',
        token: contextRequestToken,
      };
      if (!isCurrentContextRequest(requestMeta, latest)) {
        return { stale: true };
      }
      elements.contextMeta.textContent = error.message;
      elements.generateError.textContent = error.message;
      elements.generateError.hidden = false;
      return { stale: false, error: error.message };
    }
  }

  function formatLearningDay(timestamp) {
    if (!timestamp) return '学习日每天从 05:00 开始';
    const date = new Date(Number(timestamp) * 1000);
    if (Number.isNaN(date.getTime())) {
      return '学习日每天从 05:00 开始';
    }
    const day = new Intl.DateTimeFormat('zh-CN', {
      month: 'long',
      day: 'numeric',
    }).format(date);
    return `${day} 05:00 起算`;
  }

  function createRequestId() {
    return createUuidV4(window.crypto, Math.random);
  }

  async function submitGeneration(event) {
    event.preventDefault();
    if (state.generating) return;
    let actor = '';
    let contextLimit = 0;
    let ttsVoice = '';
    let generationRequest = pendingGeneration;
    if (!state.generationNeedsRefresh) {
      const data = new FormData(elements.generateForm);
      actor = String(data.get('generator') || '');
      contextLimit = Number(elements.contextSelect.value);
      ttsVoice = String(elements.voiceSelect.value || '').trim();
      if (!actor || !Number.isFinite(contextLimit)) return;
      if (!ttsVoice) {
        elements.generateError.textContent = (
          '请先选择一个用于朗读的默认音色。'
        );
        elements.generateError.hidden = false;
        return;
      }
      const snapshotEnd = Number(
        elements.contextSelect.dataset.learningDayEnd,
      );
      if (
        !pendingGeneration
        && (!Number.isFinite(snapshotEnd) || snapshotEnd <= 0)
      ) {
        elements.generateError.textContent = (
          '消息范围还没有准备好，请等待计数完成后再生成。'
        );
        elements.generateError.hidden = false;
        return;
      }
      const roleVoices = {
        aion: elements.aionVoiceSelect.value || '',
        connor: elements.connorVoiceSelect.value || '',
        user: elements.userVoiceSelect.value || '',
      };
      saveRememberedRoleVoices(roleVoices);

      let decision = selectGenerationRequest(
        pendingGeneration,
        actor,
        contextLimit,
        createRequestId,
        snapshotEnd,
        ttsVoice,
        {
          theme: state.selectedTheme,
          style: state.selectedStyle,
          customTopic: elements.customTopicInput.value.trim(),
          roleVoices,
        },
      );
      if (decision.status === 'conflict') {
        const startNew = window.confirm(
          '上次生成请求还没有得到服务器确认。要放弃它，并按当前设置开始一条新请求吗？',
        );
        if (!startNew) {
          elements.generateError.textContent = (
            '已保留上次待确认请求；恢复原角色、消息数量与音色即可安全重试。'
          );
          elements.generateError.hidden = false;
          return;
        }
        if (!updatePendingGeneration(null)) {
          elements.generateError.textContent = (
            '无法重置本地待确认请求，请检查浏览器存储后再试。'
          );
          elements.generateError.hidden = false;
          return;
        }
        decision = selectGenerationRequest(
          null,
          actor,
          contextLimit,
          createRequestId,
          snapshotEnd,
          ttsVoice,
          {
            theme: state.selectedTheme,
            style: state.selectedStyle,
            customTopic: elements.customTopicInput.value.trim(),
            roleVoices,
          },
        );
      }
      if (
        !decision.request
        || !updatePendingGeneration(decision.request)
      ) {
        elements.generateError.textContent = (
          '无法保存本次请求标识，因此尚未向服务器发送。请允许本地存储后重试。'
        );
        elements.generateError.hidden = false;
        return;
      }
      generationRequest = decision.request;
    }
    const confirmationRequestId = generationRequest
      ? generationRequest.requestId
      : '';
    state.generating = true;
    elements.generateSubmit.disabled = true;
    elements.generateSubmit.textContent = state.generationNeedsRefresh
      ? '正在同步最新卡片…'
      : '正在编织三幕…';
    elements.generateError.hidden = true;
    try {
      if (!state.generationNeedsRefresh) {
        await requestJson(`${API_ROOT}/packs`, {
          method: 'POST',
          body: JSON.stringify(generationPostPayload(generationRequest)),
        });
        state.generationNeedsRefresh = true;
      }
      const refreshResult = await loadAll();
      const confirmed = (
        confirmationRequestId
        && refreshResult.confirmedRequestId === confirmationRequestId
      );
      const presentation = generationRefreshPresentation({
        ok: refreshResult.ok && confirmed,
        error: refreshResult.error || (
          confirmed ? '' : '服务器尚未确认新卡片'
        ),
      });
      if (presentation.closeSheet) {
        state.generationNeedsRefresh = false;
        elements.generateDialog.close();
        state.mode = 'theater';
        state.index = 0;
        render();
      }
      if (presentation.showSuccess) {
        generationNotice.show('新三幕小剧场已生成');
      } else {
        elements.generateError.textContent = presentation.error;
        elements.generateError.hidden = false;
      }
    } catch (error) {
      const settledPending = settlePendingGeneration(
        pendingGeneration,
        { type: 'request-error', status: error.status },
      );
      if (settledPending === null) {
        updatePendingGeneration(null);
        state.generationNeedsRefresh = false;
      }
      elements.generateError.textContent = error.message;
      elements.generateError.hidden = false;
    } finally {
      state.generating = false;
      elements.generateSubmit.disabled = !state.voicesReady;
      elements.generateSubmit.textContent = state.generationNeedsRefresh
        ? '重试同步最新卡片'
        : '生成三幕英语小剧场';
    }
  }

  function setupGestures() {
    elements.cardRegion.addEventListener('pointerdown', (event) => {
      if (
        event.button !== 0
        || event.target.closest('button, input, textarea, select, a, summary, details')
      ) {
        return;
      }
      gesture = {
        id: event.pointerId,
        x: event.clientX,
        y: event.clientY,
      };
      elements.cardRegion.setPointerCapture(event.pointerId);
    });
    elements.cardRegion.addEventListener('pointerup', (event) => {
      if (!gesture || gesture.id !== event.pointerId) return;
      const deltaX = event.clientX - gesture.x;
      const deltaY = event.clientY - gesture.y;
      gesture = null;
      if (
        Math.abs(deltaX) >= 56
        && Math.abs(deltaX) > Math.abs(deltaY) * 1.25
      ) {
        changeCard(deltaX < 0 ? 1 : -1);
      }
    });
    elements.cardRegion.addEventListener('pointercancel', () => {
      gesture = null;
    });
  }

  function bindElements() {
    [
      'archiveButton', 'learningCount', 'pageTitleHeading', 'progressText',
      'progressDots', 'generateButton', 'statusBanner', 'statusMessage',
      'statusRetry', 'previousCard', 'nextCard', 'cardRegion', 'swipeHint',
      'theaterView', 'roleplayView', 'wordbookView',
      'modeTheaterTab', 'modeRoleplayTab', 'modeWordbookTab',
      'roleplayCountBadge', 'vocabDueBadge',
      'archiveDialog', 'archiveClose', 'archiveLearningTab', 'archiveLearnedTab',
      'archiveRoleplayTab', 'archiveList', 'generateDialog', 'generateClose',
      'generateForm', 'actorChoices', 'themeChoices', 'customTopicWrap',
      'customTopicInput', 'styleChoices', 'contextSelect', 'contextMeta',
      'voiceSelect', 'voiceMeta', 'aionVoiceLabel', 'connorVoiceLabel',
      'userVoiceLabel', 'aionVoiceSelect', 'connorVoiceSelect',
      'userVoiceSelect', 'learningDay', 'generationToast', 'generateError',
      'generateSubmit', 'undoToast', 'undoButton',
      'wordLookupDialog', 'wordLookupTitle', 'wordLookupClose', 'wordLookupBody',
      'addWordDialog', 'addWordClose', 'addWordForm', 'addWordTerm',
      'addWordMeaning', 'addWordExample', 'addWordNote', 'addWordError',
      'addWordSubmit',
    ].forEach((id) => {
      elements[id] = byId(id);
    });
  }

  function bindEvents() {
    elements.modeTheaterTab.addEventListener('click', () => switchMode('theater'));
    elements.modeRoleplayTab.addEventListener('click', () => switchMode('roleplay'));
    elements.modeWordbookTab.addEventListener('click', () => switchMode('wordbook'));
    elements.archiveButton.addEventListener('click', openArchive);
    elements.generateButton.addEventListener('click', openGenerateSheet);
    elements.archiveClose.addEventListener('click', () => elements.archiveDialog.close());
    elements.generateClose.addEventListener('click', () => {
      if (!state.generating) elements.generateDialog.close();
    });
    elements.wordLookupClose.addEventListener('click', () => elements.wordLookupDialog.close());
    elements.addWordClose.addEventListener('click', () => elements.addWordDialog.close());
    elements.addWordForm.addEventListener('submit', submitAddWordForm);
    elements.previousCard.addEventListener('click', () => changeCard(-1));
    elements.nextCard.addEventListener('click', () => changeCard(1));
    elements.statusRetry.addEventListener('click', () => loadAll());
    elements.undoButton.addEventListener('click', undoLearn);
    elements.archiveLearningTab.addEventListener('click', () => {
      state.archiveTab = 'learning';
      renderArchive();
    });
    elements.archiveLearnedTab.addEventListener('click', () => {
      state.archiveTab = 'learned';
      renderArchive();
    });
    elements.archiveRoleplayTab.addEventListener('click', () => {
      state.archiveTab = 'roleplay';
      renderArchive();
    });
    elements.generateForm.addEventListener('submit', submitGeneration);
    elements.voiceSelect.addEventListener('change', () => {
      const voice = String(elements.voiceSelect.value || '').trim();
      state.voicesReady = Boolean(voice);
      rememberVoice(voice);
      elements.generateSubmit.disabled = !voice;
    });
    [elements.aionVoiceSelect, elements.connorVoiceSelect, elements.userVoiceSelect].forEach((sel) => {
      sel.addEventListener('change', () => {
        saveRememberedRoleVoices({
          aion: elements.aionVoiceSelect.value || '',
          connor: elements.connorVoiceSelect.value || '',
          user: elements.userVoiceSelect.value || '',
        });
      });
    });
    document.addEventListener('keydown', (event) => {
      if (
        state.mode !== 'theater'
        || elements.archiveDialog.open
        || elements.generateDialog.open
        || elements.wordLookupDialog.open
        || elements.addWordDialog.open
        || event.target.closest('input, textarea, select, button')
      ) {
        return;
      }
      if (event.key === 'ArrowLeft') changeCard(-1);
      if (event.key === 'ArrowRight') changeCard(1);
    });
    window.addEventListener('offline', () => {
      setBanner(
        '你现在离线了，眼前的内容会好好保留。',
        'offline',
        true,
      );
    });
    window.addEventListener('online', () => {
      setBanner('网络已恢复，正在同步卡片…', 'success', false);
      loadAll({ preserveCardId: state.learning[state.index] && state.learning[state.index].id });
    });
    setupGestures();
  }

  function initialize() {
    bindElements();
    generationNotice = createTransientNoticeController(
      (message, visible) => {
        elements.generationToast.textContent = message;
        elements.generationToast.hidden = !visible;
        elements.generationToast.classList.toggle('is-visible', visible);
      },
      (callback, delay) => window.setTimeout(callback, delay),
      (timer) => window.clearTimeout(timer),
    );
    bindEvents();
    render();
    loadAll();
    loadVoiceOptions();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', initialize, { once: true });
  } else {
    initialize();
  }
}(typeof window !== 'undefined' ? window : globalThis));

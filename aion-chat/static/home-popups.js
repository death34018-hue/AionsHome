/* Global translucent alarm popup + Home gift popup.
 * Inside AionChatApp WebView, native AlarmOverlayController owns alarm UI & looping audio.
 */
(function () {
  if (window.AionHomePopups) return;
  const ALARMS_KEY = 'aion_home_alarms_v1';
  const DEFAULT_ALARM_AUDIO = '/public/alarm_default.mp3';
  const FALLBACK_ALARM_AUDIO = '/public/ringbell.mp3';
  const ALARM_LOOP_GAP_MS = 1500;
  const ALARM_MAX_RING_MS = 120000;
  const ALARM_MAX_RECEIVED_AGE_MS = 90000;
  const ALARM_MAX_TRIGGER_AGE_MS = 120000;
  const isHome = document.body?.dataset?.homePopups === 'enabled';
  const isNativeApp = navigator.userAgent.includes('AionChatApp');
  const $ = id => document.getElementById(id);

  let subPageVisible = window.parent === window || window.frameElement?.dataset?.aionSubPageVisible === '1';
  let currentAlarmKey = null;
  let currentAlarmId = null;
  let alarmAudio = null;
  let alarmReplayTimer = null;
  let alarmStopTimer = null;
  let alarmAudioKey = null;
  let alarmAudioCandidates = [];
  let alarmAudioCandidateIdx = 0;
  let socketProvider = null;

  let names = {};
  let namesReady = false;
  let pendingRequest = null;

  function homeVisible() { return isHome && subPageVisible && !document.hidden; }
  function escHtml(value) {
    return String(value ?? '').replace(/[&<>"']/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));
  }
  function ensureAlarmStyles() {
    if (document.querySelector('link[href*="/static/home-popups.css"]')) return;
    const link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = '/static/home-popups.css?v=20261223-alarm2';
    document.head.appendChild(link);
  }
  function readAlarms() {
    try { return JSON.parse(localStorage.getItem(ALARMS_KEY)) || { pending: [], seen: [] }; }
    catch (_) { return { pending: [], seen: [] }; }
  }
  function parseAlarmTimeMs(triggerAt) {
    const raw = String(triggerAt || '').trim();
    const match = raw.match(/^(\d{4})[-/](\d{1,2})[-/](\d{1,2})[ T](\d{1,2}):(\d{2})(?::(\d{2}))?/);
    if (!match) return NaN;
    return new Date(
      Number(match[1]),
      Number(match[2]) - 1,
      Number(match[3]),
      Number(match[4]),
      Number(match[5]),
      Number(match[6] || 0),
    ).getTime();
  }
  function isAlarmStale(item, nowMs = Date.now()) {
    if (!item || typeof item !== 'object') return true;
    const receivedAt = Number(item._received_at || 0);
    if (receivedAt > 0 && nowMs - receivedAt > ALARM_MAX_RECEIVED_AGE_MS) return true;
    const triggerMs = parseAlarmTimeMs(item.trigger_at);
    if (Number.isFinite(triggerMs) && nowMs - triggerMs > ALARM_MAX_TRIGGER_AGE_MS) return true;
    if (!receivedAt && !Number.isFinite(triggerMs)) return true;
    return false;
  }
  function readFreshAlarms() {
    const state = readAlarms();
    const pending = Array.isArray(state.pending) ? state.pending : [];
    const seen = Array.isArray(state.seen) ? state.seen : [];
    const nowMs = Date.now();
    const kept = [];
    const expiredKeys = [];
    for (const item of pending) {
      if (isAlarmStale(item, nowMs)) expiredKeys.push(alarmKey(item));
      else kept.push(item);
    }
    if (expiredKeys.length) {
      const next = { pending: kept, seen: [...new Set([...seen, ...expiredKeys])].slice(-200) };
      localStorage.setItem(ALARMS_KEY, JSON.stringify(next));
      return next;
    }
    return { pending, seen };
  }
  function alarmKey(data) { return JSON.stringify([data.id, data.trigger_at, data.origin]); }

  function stopAlarmAudio() {
    if (alarmReplayTimer) { clearTimeout(alarmReplayTimer); alarmReplayTimer = null; }
    if (alarmStopTimer) { clearTimeout(alarmStopTimer); alarmStopTimer = null; }
    if (alarmAudio) {
      try { alarmAudio.onended = null; alarmAudio.onerror = null; alarmAudio.pause(); } catch (_) {}
      alarmAudio = null;
    }
    alarmAudioKey = null;
  }

  function playCurrentCandidate(loopKey) {
    if (alarmAudioKey !== loopKey) return;
    const src = alarmAudioCandidates[alarmAudioCandidateIdx];
    if (!src) return;
    const audio = new Audio(src);
    alarmAudio = audio;
    audio.onended = () => {
      if (alarmAudio !== audio || alarmAudioKey !== loopKey) return;
      alarmReplayTimer = setTimeout(() => playCurrentCandidate(loopKey), ALARM_LOOP_GAP_MS);
    };
    audio.onerror = () => {
      if (alarmAudio !== audio || alarmAudioKey !== loopKey) return;
      if (alarmAudioCandidateIdx + 1 < alarmAudioCandidates.length) {
        alarmAudioCandidateIdx++;
        playCurrentCandidate(loopKey);
      }
    };
    audio.play().catch(() => {
      if (alarmAudio !== audio || alarmAudioKey !== loopKey) return;
      if (alarmAudioCandidateIdx + 1 < alarmAudioCandidates.length) {
        alarmAudioCandidateIdx++;
        playCurrentCandidate(loopKey);
      }
    });
  }

  function startAlarmAudio(data, loopKey) {
    if (isNativeApp) return;
    if (alarmAudioKey === loopKey && alarmAudio) return;
    stopAlarmAudio();
    const candidates = [];
    const primary = String(data?.audio_url || '').trim();
    if (primary) candidates.push(primary);
    if (!candidates.includes(DEFAULT_ALARM_AUDIO)) candidates.push(DEFAULT_ALARM_AUDIO);
    if (!candidates.includes(FALLBACK_ALARM_AUDIO)) candidates.push(FALLBACK_ALARM_AUDIO);
    alarmAudioKey = loopKey;
    alarmAudioCandidates = candidates;
    alarmAudioCandidateIdx = 0;
    playCurrentCandidate(loopKey);
    alarmStopTimer = setTimeout(() => {
      if (alarmAudioKey === loopKey) stopAlarmAudio();
    }, ALARM_MAX_RING_MS);
  }

  function sendDismissOverSocket(id) {
    if (!id) return;
    const payload = JSON.stringify({ type: 'alarm_dismissed', id: String(id) });
    const sock = (typeof socketProvider === 'function' ? socketProvider() : null)
      || window._aionAlarmSocket
      || window.crWs
      || null;
    if (sock && sock.readyState === WebSocket.OPEN) {
      try { sock.send(payload); return; } catch (_) {}
    }
    try {
      const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
      const temp = new WebSocket(proto + '//' + location.host + '/ws');
      temp.onopen = () => { try { temp.send(payload); } catch (_) {} temp.close(); };
      temp.onerror = () => { try { temp.close(); } catch (_) {} };
    } catch (_) {}
  }

  function showNextAlarm() {
    if (isNativeApp) {
      stopAlarmAudio();
      $('alarmOverlay')?.classList.remove('show');
      currentAlarmKey = null;
      currentAlarmId = null;
      return;
    }
    const data = readFreshAlarms().pending[0];
    if (!data) {
      stopAlarmAudio();
      $('alarmOverlay')?.classList.remove('show');
      currentAlarmKey = null;
      currentAlarmId = null;
      return;
    }
    ensureAlarmStyles();
    if (!$('alarmOverlay')) {
      const overlay = document.createElement('div');
      overlay.id = 'alarmOverlay';
      overlay.className = 'alarm-overlay';
      overlay.innerHTML = [
        '<div class="alarm-box" role="alertdialog" aria-live="assertive">',
        '  <div class="alarm-head">',
        '    <span class="alarm-icon">⏰</span>',
        '    <span class="alarm-badge" id="alarmSpeaker">日程提醒</span>',
        '    <span class="alarm-time" id="alarmTime"></span>',
        '  </div>',
        '  <h3 id="alarmContent"></h3>',
        '  <div class="alarm-voice-quote" id="alarmVoiceText"></div>',
        '  <button type="button" onclick="dismissAlarm()">确认</button>',
        '</div>',
      ].join('');
      document.body.appendChild(overlay);
    }
    const key = alarmKey(data);
    currentAlarmKey = key;
    currentAlarmId = data.id || null;
    const speaker = data.speaker_name || data.origin_name || '日程提醒';
    $('alarmSpeaker').textContent = speaker;
    $('alarmTime').textContent = String(data.trigger_at || '').replace('T', ' ');
    $('alarmContent').textContent = data.content || '日程提醒';
    const voiceEl = $('alarmVoiceText');
    const quote = String(data.voice_text || '').trim();
    if (quote) {
      voiceEl.textContent = quote;
      voiceEl.style.display = '';
    } else {
      voiceEl.style.display = 'none';
    }
    $('alarmOverlay').classList.add('show');
    startAlarmAudio(data, key);
  }

  function dismissAlarmById(id, { remote = false } = {}) {
    const state = readAlarms();
    const matchId = id ? String(id) : '';
    const before = state.pending.length;
    if (matchId) {
      const removedKeys = state.pending.filter(item => String(item.id || '') === matchId).map(alarmKey);
      state.pending = state.pending.filter(item => String(item.id || '') !== matchId);
      state.seen = [...new Set([...state.seen, ...removedKeys])].slice(-200);
    } else if (currentAlarmKey) {
      state.pending = state.pending.filter(item => alarmKey(item) !== currentAlarmKey);
      state.seen = [...new Set([...state.seen, currentAlarmKey])].slice(-200);
    }
    if (state.pending.length !== before || !matchId) {
      localStorage.setItem(ALARMS_KEY, JSON.stringify(state));
    }
    stopAlarmAudio();
    if (!remote && matchId) sendDismissOverSocket(matchId);
    showNextAlarm();
  }

  function dismissAlarm() {
    dismissAlarmById(currentAlarmId, { remote: false });
  }

  function handleEvent(event) {
    const data = event?.data;
    if (event?.type === 'gift_pending') {
      if (isHome) _showGiftPopup(data);
      return;
    }
    if (event?.type === 'schedule_alarm_dismissed') {
      if (window.parent !== window && window.parent !== window.self) {
        try {
          if (window.parent.AionHomePopups && window.parent.AionHomePopups !== window.AionHomePopups) {
            window.parent.AionHomePopups.handleEvent(event);
            return;
          }
        } catch (_) {}
      }
      if (!isNativeApp) dismissAlarmById(data?.id, { remote: true });
      return;
    }
    if (event?.type !== 'schedule_alarm' || !data) return;
    if (isNativeApp) return;
    if (isAlarmStale(data)) return;
    if (window.parent !== window && window.parent !== window.self) {
      try {
        if (window.parent.AionHomePopups && window.parent.AionHomePopups !== window.AionHomePopups) {
          window.parent.AionHomePopups.handleEvent(event);
          return;
        }
      } catch (_) {}
    }
    const state = readFreshAlarms();
    const key = alarmKey(data);
    if (!state.seen.includes(key) && !state.pending.some(item => alarmKey(item) === key)) {
      state.pending.push({ ...data, _received_at: Date.now() });
      localStorage.setItem(ALARMS_KEY, JSON.stringify(state));
      const body = data.speaker_name || data.origin_name
        ? '【' + (data.speaker_name || data.origin_name) + '】' + (data.content || '日程提醒')
        : (data.content || '日程提醒');
      if ('Notification' in window && Notification.permission === 'granted') {
        try { new Notification('⏰ 闹铃', { body, icon: '/public/icon-192.png' }); } catch (_) {}
      }
    }
    showNextAlarm();
  }

  window.AionHomePopups = {
    handleEvent,
    dismissAlarm,
    setSocketProvider(fn) { socketProvider = typeof fn === 'function' ? fn : null; },
  };
  Object.assign(window, { dismissAlarm });
  window.addEventListener('storage', event => {
    if (event.key === ALARMS_KEY || event.key === null) showNextAlarm();
  });
  if (!isNativeApp && window.parent === window) showNextAlarm();

  if (!isHome) return;

  // ── 礼物弹窗系统 ──
  let _giftQueue = [];
  let _giftShowing = false;
  const _GIFT_KNOWN_KEY = 'aion_gift_known_ids';
  let _giftKnownIds = _readGiftKnownIds();

  function _readGiftKnownIds() {
    try {
      return new Set(JSON.parse(localStorage.getItem(_GIFT_KNOWN_KEY) || '[]'));
    } catch (e) {
      return new Set();
    }
  }

  function _isGiftKnown(giftId) {
    if (!giftId) return true;
    if (_giftKnownIds.has(giftId)) return true;
    _giftKnownIds = _readGiftKnownIds();
    return _giftKnownIds.has(giftId);
  }

  function _rememberGiftSeen(giftId) {
    if (!giftId) return;
    _giftKnownIds = _readGiftKnownIds();
    _giftKnownIds.add(giftId);
    localStorage.setItem(_GIFT_KNOWN_KEY, JSON.stringify([..._giftKnownIds].slice(-200)));
  }

  function _dropKnownGiftPopups() {
    _giftKnownIds = _readGiftKnownIds();
    const current = _giftQueue[0];
    _giftQueue = _giftQueue.filter(g => g && !_giftKnownIds.has(g.id));
    if (current && _giftKnownIds.has(current.id)) {
      const overlay = document.getElementById('giftOverlay');
      if (overlay) overlay.remove();
      _giftShowing = false;
      _presentNextGift();
    }
  }

  window.addEventListener('storage', (e) => {
    if (e.key === _GIFT_KNOWN_KEY) _dropKnownGiftPopups();
  });

  function _showGiftPopup(gift) {
    if (!gift || !gift.id || _isGiftKnown(gift.id) || _giftQueue.some(g => g.id === gift.id)) return;
    _giftQueue.push(gift);
    if (!_giftShowing) _presentNextGift();
  }
  function _presentNextGift() {
    if (!_giftQueue.length) { _giftShowing = false; return; }
    if (!homeVisible() || !namesReady) return;
    _giftShowing = true;
    const gift = _giftQueue[0];
    const old = document.getElementById('giftOverlay');
    if (old) old.remove();
    const overlay = document.createElement('div');
    overlay.id = 'giftOverlay';
    overlay.className = 'gift-overlay';
    overlay.innerHTML = `
      <div class="gift-scene" id="giftScene">
        <div class="gift-box-wrap" id="giftBoxWrap" onclick="_openGiftBox()">
          <svg class="gift-box-svg" viewBox="0 0 200 200" width="180" height="180">
            <rect class="gift-body" x="30" y="100" width="140" height="90" rx="8" fill="#ff8359" stroke="#e0693f" stroke-width="2"/>
            <rect x="90" y="100" width="20" height="90" rx="2" fill="#ffcba4"/>
            <g class="gift-lid" id="giftLid">
              <rect x="22" y="80" width="156" height="28" rx="6" fill="#ff6b3d" stroke="#e0693f" stroke-width="2"/>
              <rect x="90" y="80" width="20" height="28" rx="2" fill="#ffcba4"/>
              <ellipse cx="100" cy="76" rx="24" ry="14" fill="#ffcba4" stroke="#e0693f" stroke-width="1.5"/>
              <ellipse cx="100" cy="76" rx="6" ry="6" fill="#ff6b3d"/>
            </g>
            <text x="50" y="140" font-size="16" fill="#ffcba4" opacity="0.7">✦</text>
            <text x="135" y="155" font-size="12" fill="#ffcba4" opacity="0.7">✦</text>
            <text x="65" y="170" font-size="10" fill="#ffcba4" opacity="0.5">✦</text>
          </svg>
          <div class="gift-tap-hint">点击打开</div>
        </div>
        <div class="gift-reveal" id="giftReveal" style="display:none">
          <div class="confetti-container" id="confettiContainer"></div>
          <div class="gift-image-wrap" id="giftImageWrap" onclick="_showGiftMessage()">
            <img class="gift-image" src="/uploads/${gift.image_path}" alt="礼物" />
          </div>
          <div class="gift-message-wrap" id="giftMessageWrap" style="display:none">
            <p class="gift-message-from" style="text-align:center;opacity:0.7;font-size:0.85em;margin-bottom:4px">—— from ${escHtml(gift.sender === 'connor' ? (names.connor_name || '第二AI') : (names.ai_name || 'AI'))} ——</p>
            <p class="gift-message-text">${escHtml(gift.message)}</p>
          </div>
          <button class="gift-receive-btn" id="giftReceiveBtn" style="display:none" onclick="_receiveGift('${gift.id}')">💝 收下礼物</button>
        </div>
      </div>`;
    document.body.appendChild(overlay);
    requestAnimationFrame(() => overlay.classList.add('show'));
  }
  function _openGiftBox() {
    const lid = document.getElementById('giftLid');
    const wrap = document.getElementById('giftBoxWrap');
    const reveal = document.getElementById('giftReveal');
    if (!lid || !wrap || !reveal) return;
    const gift = _giftQueue[0];
    if (gift?.id) {
      _rememberGiftSeen(gift.id);
      fetch(`/api/gift/${gift.id}/receive`, { method: 'POST' }).catch(() => {});
    }
    new Audio('/public/打开礼物.mp3').play().catch(() => {});
    lid.classList.add('lid-open');
    wrap.classList.add('box-opening');
    setTimeout(() => {
      wrap.style.display = 'none';
      reveal.style.display = 'flex';
      _spawnConfetti();
      const imgWrap = document.getElementById('giftImageWrap');
      setTimeout(() => imgWrap.classList.add('show'), 100);
    }, 600);
  }
  function _spawnConfetti() {
    const container = document.getElementById('confettiContainer');
    if (!container) return;
    const colors = ['#ff8359','#ffcba4','#ff6b9d','#ffd700','#7ecbff','#a8e6cf','#ff9a9e','#fad0c4','#fbc2eb','#a18cd1'];
    const shapes = ['confetti-rect','confetti-circle','confetti-ribbon'];
    for (let i = 0; i < 60; i++) {
      const el = document.createElement('div');
      el.className = `confetti-piece ${shapes[Math.floor(Math.random()*shapes.length)]}`;
      el.style.setProperty('--x', (Math.random()*200-100)+'px');
      el.style.setProperty('--y', -(Math.random()*300+200)+'px');
      el.style.setProperty('--r', (Math.random()*720-360)+'deg');
      el.style.setProperty('--delay', (Math.random()*0.3)+'s');
      el.style.setProperty('--duration', (Math.random()*1+1.2)+'s');
      el.style.backgroundColor = colors[Math.floor(Math.random()*colors.length)];
      el.style.left = '50%'; el.style.top = '40%';
      container.appendChild(el);
    }
    setTimeout(() => container.innerHTML = '', 3000);
  }
  function _showGiftMessage() {
    const msgWrap = document.getElementById('giftMessageWrap');
    const btn = document.getElementById('giftReceiveBtn');
    if (msgWrap && msgWrap.style.display === 'none') {
      msgWrap.style.display = 'block';
      setTimeout(() => msgWrap.classList.add('show'), 50);
      if (btn) { btn.style.display = 'inline-block'; setTimeout(() => btn.classList.add('show'), 200); }
    }
  }
  async function _receiveGift(giftId) {
    _rememberGiftSeen(giftId);
    try { await fetch(`/api/gift/${giftId}/receive`, { method: 'POST' }); } catch (e) {}
    const scene = document.getElementById('giftScene');
    if (scene) scene.classList.add('fly-away');
    setTimeout(() => {
      const overlay = document.getElementById('giftOverlay');
      if (overlay) overlay.remove();
      _giftQueue.shift();
      _giftShowing = false;
      _presentNextGift();
    }, 800);
  }

  async function checkPendingGifts() {
    if (pendingRequest) return pendingRequest;
    pendingRequest = (async () => {
      try {
        const res = await fetch('/api/gift/pending');
        const data = await res.json();
        if (data.ok && Array.isArray(data.gifts)) data.gifts.forEach(_showGiftPopup);
      } catch (_) {}
    })().finally(() => { pendingRequest = null; });
    return pendingRequest;
  }
  function resume() {
    if (!homeVisible()) return;
    showNextAlarm();
    if (!_giftShowing) _presentNextGift();
    checkPendingGifts();
  }
  window.onAionSubPageVisibilityChanged = visible => { subPageVisible = !!visible; resume(); };
  document.addEventListener('visibilitychange', resume);
  window.addEventListener('pageshow', resume);
  Object.assign(window, { _openGiftBox, _showGiftMessage, _receiveGift });

  function connect() {
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const socket = new WebSocket(proto + '//' + location.host + '/ws');
    window._aionAlarmSocket = socket;
    socket.onopen = () => {
      window.AionAmbienceSync.restore();
      checkPendingGifts();
    };
    socket.onmessage = event => {
      const message = JSON.parse(event.data);
      if (message.type === 'chat_ambience') window.AionAmbienceSync.receive(message.data);
      else handleEvent(message);
    };
    socket.onclose = () => setTimeout(connect, 2000);
    socket.onerror = () => socket.close();
  }
  fetch('/api/chatroom/config').then(res => res.json()).then(data => { names = data || {}; }).catch(() => {}).finally(() => {
    namesReady = true;
    if (!_giftShowing) _presentNextGift();
  });
  connect();
  resume();
})();

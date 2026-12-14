(function (root) {
  'use strict';

  const KNOWN_AUDIO_IDS = ['globalMusicAudio', 'crMusicAudio', 'stationAudio'];
  const BUTTON_MAP = {
    globalMusicAudio: 'globalMusicPlayBtn',
    crMusicAudio: 'crMusicPlayBtn',
    stationAudio: 'playButton',
  };

  const tabId = 'tab_' + Math.random().toString(36).slice(2, 10);
  const registered = new Map();
  let suppressAutoplayUntil = 0;
  let standaloneWs = null;
  let standaloneReconnectTimer = null;
  let channel = null;

  function ensureChannel() {
    if (channel) return channel;
    if (typeof root.BroadcastChannel === 'function') {
      try {
        channel = new root.BroadcastChannel('aion_music_mutex');
        if (typeof channel.unref === 'function') channel.unref();
        channel.onmessage = (event) => {
          const msg = event && event.data;
          if (!msg || typeof msg !== 'object') return;
          if (msg.type === 'desktop_takeover') {
            suppressAutoplayUntil = Math.max(suppressAutoplayUntil, Number(msg.until) || (Date.now() + 5000));
            pauseAllWebMusic('desktop_takeover_broadcast');
          } else if (msg.type === 'web_play' && msg.tabId && msg.tabId !== tabId) {
            pauseAllWebMusic('other_tab_play');
          }
        };
      } catch (_) {
        channel = null;
      }
    }
    return channel;
  }

  function _collectAudioElements() {
    const elements = new Set(registered.keys());
    if (typeof document !== 'undefined') {
      KNOWN_AUDIO_IDS.forEach((id) => {
        const el = document.getElementById(id);
        if (el) elements.add(el);
      });
    }
    return Array.from(elements);
  }

  function _syncPlayButton(audioEl) {
    if (typeof document === 'undefined' || !audioEl || !audioEl.id) return;
    const btnId = BUTTON_MAP[audioEl.id];
    if (!btnId) return;
    const btn = document.getElementById(btnId);
    if (btn) btn.textContent = '▶';
  }

  function pauseAllWebMusic(_reason) {
    let pausedCount = 0;
    _collectAudioElements().forEach((audioEl) => {
      if (audioEl && typeof audioEl.pause === 'function' && !audioEl.paused) {
        try {
          audioEl.pause();
          pausedCount += 1;
        } catch (_) {}
      }
      _syncPlayButton(audioEl);
    });
    return pausedCount;
  }

  function isLocalDesktopClient() {
    const ua = typeof root.navigator === 'object' && root.navigator
      ? String(root.navigator.userAgent || '')
      : '';
    if (/android|iphone|ipad|ipod|mobile/i.test(ua)) {
      return false;
    }
    if (!root.location || typeof root.location.hostname !== 'string' || !root.location.hostname) {
      return true;
    }
    const host = root.location.hostname.toLowerCase();
    return host === 'localhost' || host === '127.0.0.1' || host === '::1' || host === '[::1]';
  }

  function handleDesktopTakeover(_data) {
    if (!isLocalDesktopClient()) return 0;
    const until = Date.now() + 5000;
    suppressAutoplayUntil = until;
    const paused = pauseAllWebMusic('desktop_takeover');
    const ch = ensureChannel();
    if (ch) {
      try { ch.postMessage({ type: 'desktop_takeover', until, tabId }); } catch (_) {}
    }
    return paused;
  }

  function shouldSuppressAutoplay() {
    return Date.now() < suppressAutoplayUntil;
  }

  function notifyWebPlay(source, wsSendFn) {
    const ch = ensureChannel();
    if (ch) {
      try { ch.postMessage({ type: 'web_play', source: source || 'web', tabId }); } catch (_) {}
    }
    if (!isLocalDesktopClient()) {
      return false;
    }
    if (typeof wsSendFn === 'function') {
      try {
        if (wsSendFn({ type: 'web_music_playing', source: source || 'web' })) {
          return true;
        }
      } catch (_) {}
    }
    if (typeof root.fetch === 'function') {
      try {
        root.fetch('/api/desktop-presence/music/yield', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ source: source || 'web' }),
          keepalive: true,
        }).catch(() => {});
      } catch (_) {}
    }
    return true;
  }

  function attachAudio(audioEl, source, wsSendFn) {
    if (!audioEl || typeof audioEl.addEventListener !== 'function') return;
    if (registered.has(audioEl)) return;
    registered.set(audioEl, { source: source || 'web', wsSendFn });
    ensureChannel();
    audioEl.addEventListener('play', () => {
      notifyWebPlay(source || 'web', wsSendFn);
    });
  }

  function connectStandaloneWs() {
    if (typeof root.WebSocket !== 'function' || typeof root.location !== 'object') return;
    if (standaloneWs && (standaloneWs.readyState === 0 || standaloneWs.readyState === 1)) return;
    const proto = root.location.protocol === 'https:' ? 'wss:' : 'ws:';
    try {
      const ws = new root.WebSocket(`${proto}//${root.location.host}/ws`);
      standaloneWs = ws;
      ws.onmessage = (event) => {
        try {
          const msg = JSON.parse(event.data);
          if (msg && msg.type === 'desktop_music_takeover') {
            handleDesktopTakeover(msg.data);
          }
        } catch (_) {}
      };
      ws.onclose = () => {
        if (standaloneWs === ws) standaloneWs = null;
        if (!standaloneReconnectTimer) {
          standaloneReconnectTimer = setTimeout(() => {
            standaloneReconnectTimer = null;
            connectStandaloneWs();
          }, 5000);
        }
      };
    } catch (_) {}
  }

  function dispose() {
    if (channel && typeof channel.close === 'function') {
      try { channel.close(); } catch (_) {}
    }
    channel = null;
    if (standaloneReconnectTimer) {
      clearTimeout(standaloneReconnectTimer);
      standaloneReconnectTimer = null;
    }
    if (standaloneWs && typeof standaloneWs.close === 'function') {
      try { standaloneWs.close(); } catch (_) {}
    }
    standaloneWs = null;
  }

  const api = {
    isLocalDesktopClient,
    attachAudio,
    pauseAllWebMusic,
    handleDesktopTakeover,
    shouldSuppressAutoplay,
    notifyWebPlay,
    connectStandaloneWs,
    dispose,
    _resetForTest() {
      registered.clear();
      suppressAutoplayUntil = 0;
      dispose();
    },
  };

  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  }
  root.AionMusicMutex = api;
})(typeof globalThis !== 'undefined' ? globalThis : this);

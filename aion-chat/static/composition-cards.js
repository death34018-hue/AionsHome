(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.CompositionCards = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function (root) {
  'use strict';

  function escape(value) {
    return String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
  }

  function stripCommands(value) {
    return String(value || '').replace(/\[COMPOSE\][\s\S]*?(?:\[\/COMPOSE\]|$)/gi, '').trim();
  }

  function isNocturne(piece) {
    if (!piece) return false;
    if (piece.format === 'nocturne-v1' || piece.format === 'score-v1') return true;
    const compiler = root?.MusicScoreCompiler;
    if (compiler && typeof compiler.isNocturneScore === 'function') {
      return compiler.isNocturneScore(piece.code);
    }
    const code = typeof piece.code === 'string' ? piece.code.trim() : '';
    return code.startsWith('{') && (code.includes('"nocturne-v1"') || code.includes('"sections"'));
  }

  function buildMetaLine(piece) {
    const parts = [];
    if (piece.actor_name) parts.push(piece.actor_name);
    if (piece.subtitle) parts.push(piece.subtitle);
    if (piece.key) parts.push(`${piece.key} 调`);
    if (piece.bpm) parts.push(`${Math.round(Number(piece.bpm))} BPM`);
    return parts.join(' · ') || 'AI';
  }

  function render(attachments) {
    const piece = (attachments || []).find(item => item?.type === 'composition');
    if (!piece) return '';
    const id = escape(piece.id);
    const nocturne = isNocturne(piece);
    const byline = nocturne ? buildMetaLine(piece) : (piece.actor_name || 'AI');
    const sourceLabel = nocturne ? '乐谱 JSON' : '文字谱';
    const nocturneControls = nocturne ? `
      <div class="composition-timbre-row">
        <div class="composition-timbre-group" role="group" aria-label="音色切换">
          <button type="button" class="composition-timbre-btn" data-compose-action="timbre" data-timbre="ensemble" aria-pressed="true">夜色合奏</button>
          <button type="button" class="composition-timbre-btn" data-compose-action="timbre" data-timbre="piano" aria-pressed="false">独奏钢琴</button>
          <button type="button" class="composition-timbre-btn" data-compose-action="timbre" data-timbre="musicbox" aria-pressed="false">八音盒</button>
        </div>
        <button type="button" class="composition-export-btn" data-compose-action="export-wav">导出 WAV</button>
      </div>` : '';
    const progressMarkup = nocturne
      ? `<div class="composition-progress is-seekable" role="slider" tabindex="0" aria-label="播放进度" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0" data-compose-action="seek"><div class="composition-progress-track"><i></i><div class="composition-section-ticks"></div></div><span class="composition-progress-thumb" aria-hidden="true"></span></div>`
      : `<div class="composition-progress"><i></i></div>`;
    const copyAction = nocturne
      ? `<div class="composition-source-actions"><button type="button" data-compose-action="copy-code">复制 JSON</button></div>`
      : '';
    const sectionPill = nocturne
      ? `<span class="composition-section-pill" hidden>序曲</span>`
      : '';

    return `<section class="composition-card${nocturne ? ' is-nocturne' : ''}" data-composition-id="${id}" data-composition-format="${nocturne ? 'nocturne-v1' : 'strudel'}" aria-label="${escape(piece.title)} 小曲播放器">
      <header class="composition-heading"><div><strong>${escape(piece.title || '小曲')}</strong><span class="composition-byline">${escape(byline)}</span></div><div class="composition-heading-right">${sectionPill}<button type="button" data-compose-action="favorite" aria-label="${piece.favorite ? '取消收藏小曲' : '收藏小曲'}" aria-pressed="${Boolean(piece.favorite)}">${piece.favorite ? '♥' : '♡'}</button></div></header>
      <div class="composition-inline-controls"><button type="button" class="composition-play" data-compose-action="play" aria-label="播放小曲">▶</button><button type="button" data-compose-action="restart" aria-label="从头播放">↤</button><button type="button" data-compose-action="loop" aria-label="循环播放" aria-pressed="false">↻</button><span class="composition-time">00:00</span><label class="composition-volume">音量<input data-compose-action="volume" type="range" min="0" max="100" value="55" aria-label="小曲音量"></label></div>
      ${nocturneControls}
      ${progressMarkup}
      <p class="composition-status" role="status"></p>
      <details class="composition-visual"><summary>动态谱面</summary><canvas aria-label="随实际演奏滚动的音符"></canvas><div class="composition-legend"><span>${nocturne ? '金色主旋律 · 青色伴奏 · 紫光点缀' : '音符条越长，持续越久'}</span><span class="composition-bar">第 1 小节</span></div></details>
      <footer><details class="composition-source"><summary>${sourceLabel}</summary>${copyAction}<pre>展开后读取乐谱</pre></details><div class="composition-footer-actions"><button type="button" class="composition-delete-btn" data-compose-action="delete" aria-label="删除小曲">删除</button><a href="/music-box?piece=${encodeURIComponent(piece.id)}" data-compose-action="library">音乐盒 ↗</a></div></footer>
    </section>`;
  }

  if (typeof document === 'undefined') return {render, stripCommands};

  const pieces = new Map();
  const requests = new Map();
  const sampleRequests = new Map();
  const compiledCache = new Map();
  const canvasRenderers = new WeakMap();
  let frame;
  let frameReady;
  let readyResolve;
  let samples;
  let activeId = '';
  let activeEngine = ''; // 'nocturne' | 'strudel' | ''
  let nocturnePlayer = null;
  let nocturneTimbre = 'ensemble';
  let nocturneRafId = null;
  let playing = false;
  let loading = false;
  let cycle = 0;
  let endPhase = '';
  let endAt = null;
  let cps = 1 / 3;
  let notes = [];
  let looping = false;
  let volume = Number(localStorage.getItem('compositionVolume') || 55) / 100;
  let playRequest = 0;
  let errorText = '';
  let lastReportedEndKey = '';
  const channel = typeof BroadcastChannel === 'function' ? new BroadcastChannel('aionshome-composition-player') : null;

  function cards(id) {
    return [...document.querySelectorAll('.composition-card')].filter(card => !id || card.dataset.compositionId === id);
  }

  function post(type, data = {}) {
    frame?.contentWindow?.postMessage({channel: 'aionshome-composition', type, ...data}, '*');
  }

  async function getPiece(id) {
    if (requests.has(id)) return requests.get(id);
    const request = CompositionCache.getPiece(id).then(piece => {
      pieces.set(id, piece);
      return piece;
    }).finally(() => requests.delete(id));
    requests.set(id, request);
    return request;
  }

  function getCompiled(piece) {
    if (!piece || !root.MusicScoreCompiler) return null;
    if (compiledCache.has(piece.id)) {
      const cached = compiledCache.get(piece.id);
      if (cached.code === piece.code) return cached.compiled;
    }
    const compiled = root.MusicScoreCompiler.compileScore(piece.code);
    compiledCache.set(piece.id, {code: piece.code, compiled});
    return compiled;
  }

  function upgradeCardToNocturne(card, piece) {
    if (!card || card.classList.contains('is-nocturne')) return;
    const temp = document.createElement('div');
    const wasOpen = card.querySelector('.composition-visual')?.open;
    temp.innerHTML = render([{...piece, type: 'composition'}]);
    const next = temp.firstElementChild;
    if (!next) return;
    if (wasOpen) next.querySelector('.composition-visual').open = true;
    card.replaceWith(next);
  }

  async function ensureFrame() {
    if (!frame) {
      frameReady = new Promise((resolve, reject) => {
        const timeout = setTimeout(() => reject(new Error('播放器加载超时，请重试')), 15000);
        readyResolve = () => { clearTimeout(timeout); resolve(); };
      }).catch(error => {
        frame?.remove();
        frame = null;
        throw error;
      });
      frame = document.createElement('iframe');
      frame.src = '/static/composition-player.html';
      frame.title = '小曲发声引擎';
      frame.setAttribute('sandbox', 'allow-scripts');
      frame.setAttribute('allow', 'autoplay');
      frame.className = 'composition-engine';
      frame.setAttribute('aria-hidden', 'true');
      document.body.appendChild(frame);
    }
    await frameReady;
    if (!samples) {
      const response = await fetch('/static/vendor/strudel-1.3.0/samples.json', {cache: 'force-cache'});
      if (!response.ok) throw new Error('音色目录加载失败，请重试');
      samples = await response.json();
      samples._base = new URL(samples._base, location.origin).href;
    }
  }

  function stopNocturneLoop() {
    if (nocturneRafId !== null) {
      cancelAnimationFrame(nocturneRafId);
      nocturneRafId = null;
    }
  }

  function destroyNocturnePlayer() {
    stopNocturneLoop();
    if (nocturnePlayer) {
      nocturnePlayer.destroy();
      nocturnePlayer = null;
    }
  }

  function startNocturneLoop() {
    stopNocturneLoop();
    const tick = () => {
      if (activeEngine !== 'nocturne' || !nocturnePlayer) return;
      const state = nocturnePlayer.getState();
      playing = state.playing;
      refresh();
      if (state.playing) {
        nocturneRafId = requestAnimationFrame(tick);
      } else {
        nocturneRafId = null;
      }
    };
    nocturneRafId = requestAnimationFrame(tick);
  }

  function stopStrudelEngine() {
    post('stop');
    endPhase = '';
    endAt = null;
    notes = [];
    cycle = 0;
  }

  async function play(id, restart = false) {
    if (id === activeId && activeEngine === 'nocturne' && nocturnePlayer && !restart && !loading && !errorText) {
      const st = nocturnePlayer.getState();
      if (st.playing) {
        nocturnePlayer.pause(false);
        playing = false;
        stopNocturneLoop();
      } else {
        nocturnePlayer.play();
        playing = true;
        startNocturneLoop();
      }
      refresh();
      return;
    }

    if (id === activeId && activeEngine === 'strudel' && !restart && !loading && !errorText && endPhase !== 'ended' && (playing || cycle > 0)) {
      post(playing ? 'pause' : 'resume');
      return;
    }

    if (errorText && frame) {
      frame.remove();
      frame = null;
      frameReady = null;
    }
    const request = ++playRequest;
    if (activeId) {
      stopStrudelEngine();
      destroyNocturnePlayer();
    }
    activeId = id;
    activeEngine = '';
    loading = true;
    playing = false;
    errorText = '';
    endPhase = '';
    endAt = null;
    cycle = 0;
    notes = [];
    lastReportedEndKey = '';
    channel?.postMessage('stop');
    refresh();

    try {
      const piece = await getPiece(id);
      if (request !== playRequest) return;

      if (isNocturne(piece) && root.MusicScoreCompiler && root.MusicSynthEngine) {
        for (const card of cards(id)) upgradeCardToNocturne(card, piece);
        const compiled = getCompiled(piece);
        nocturneTimbre = compiled.meta.timbre || 'ensemble';
        activeEngine = 'nocturne';
        loading = false;
        nocturnePlayer = root.MusicSynthEngine.createScorePlayer(compiled, {
          loop: looping,
          timbre: nocturneTimbre,
          volume: Math.min(1.3, volume * 1.4),
          onStateChange: st => {
            if (activeId !== id || activeEngine !== 'nocturne') return;
            playing = st.playing;
            if (!st.playing) stopNocturneLoop();
            refresh();
          },
          onEnded: () => {
            if (activeId !== id || activeEngine !== 'nocturne') return;
            playing = false;
            stopNocturneLoop();
            refresh();
            document.dispatchEvent(new CustomEvent('composition-ended', {detail: {id, piece}}));
          },
        });
        for (const card of cards(id)) card.querySelector('.composition-visual').open = true;
        nocturnePlayer.play();
        playing = true;
        startNocturneLoop();
        refresh();
        return;
      }

      await ensureFrame();
      if (request !== playRequest) return;
      activeEngine = 'strudel';
      cps = piece.bpm / 240;
      post('play', {piece, samples, volume, loop: looping});
      for (const card of cards(id)) card.querySelector('.composition-visual').open = true;
    } catch (error) {
      if (request !== playRequest) return;
      loading = false;
      playing = false;
      errorText = error.message;
      refresh();
    }
  }

  function stop() {
    playRequest++;
    stopStrudelEngine();
    destroyNocturnePlayer();
    activeEngine = '';
    loading = false;
    playing = false;
    refresh();
  }

  function clock(seconds) {
    return `${String(Math.floor(Math.max(0, seconds) / 60)).padStart(2,'0')}:${String(Math.floor(Math.max(0, seconds) % 60)).padStart(2,'0')}`;
  }

  function clockShort(seconds) {
    const s = Math.max(0, Math.floor(seconds));
    return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
  }

  function ensureSectionTicks(card, compiled) {
    const ticksEl = card.querySelector('.composition-section-ticks');
    if (!ticksEl || !compiled || ticksEl.dataset.builtFor === card.dataset.compositionId) return;
    ticksEl.innerHTML = '';
    compiled.sections.forEach((sec, idx) => {
      if (idx === 0) return;
      const pct = (sec.startTime / compiled.totalDuration) * 100;
      const tick = document.createElement('i');
      tick.style.left = `${pct.toFixed(2)}%`;
      ticksEl.appendChild(tick);
    });
    ticksEl.dataset.builtFor = card.dataset.compositionId;
  }

  function drawStrudel(card) {
    const canvas = card.querySelector('canvas');
    if (!canvas || !card.querySelector('.composition-visual').open || !canvas.clientWidth) return;
    const width = canvas.clientWidth;
    const height = canvas.clientHeight;
    const scale = window.devicePixelRatio || 1;
    if (canvas.width !== Math.round(width * scale) || canvas.height !== Math.round(height * scale)) {
      canvas.width = Math.round(width * scale);
      canvas.height = Math.round(height * scale);
    }
    const ctx = canvas.getContext('2d');
    ctx.setTransform(scale, 0, 0, scale, 0, 0);
    ctx.clearRect(0, 0, width, height);
    ctx.strokeStyle = '#ffffff09';
    for (let y = 16; y < height; y += 20) { ctx.beginPath(); ctx.moveTo(0,y); ctx.lineTo(width,y); ctx.stroke(); }
    const currentNotes = card.dataset.compositionId === activeId ? notes : [];
    const position = card.dataset.compositionId === activeId ? cycle : 0;
    const span = Math.min(3, (card.dataset.compositionId === activeId && endAt) || 3);
    let viewStart = position - span * .3;
    if (card.dataset.compositionId === activeId && endAt !== null) {
      viewStart = Math.min(viewStart, endAt - span * .96);
    }
    const cursorX = (position - viewStart) / span * width;
    const pitches = currentNotes.map(note => note.midi);
    const low = Math.min(48, ...pitches) - 3;
    const high = Math.max(76, ...pitches) + 3;
    for (const note of currentNotes) {
      const x = (note.start - viewStart) / span * width;
      const length = Math.max(5, (note.end - note.start) / span * width - 2);
      const y = 14 + (high - note.midi) / (high - low) * (height - 30);
      const active = playing && position >= note.start && position < note.end;
      ctx.fillStyle = active ? '#ffe5a4' : note.midi < 65 ? '#79b7ac' : '#dfb77f';
      ctx.globalAlpha = active ? 1 : .72;
      ctx.beginPath(); ctx.roundRect(x,y,length,6,3); ctx.fill();
    }
    ctx.globalAlpha = 1;
    ctx.strokeStyle = '#e2e7df77';
    ctx.beginPath(); ctx.moveTo(cursorX,6); ctx.lineTo(cursorX,height - 6); ctx.stroke();
  }

  function drawNocturne(card, piece, active) {
    const canvas = card.querySelector('canvas');
    if (!canvas || !card.querySelector('.composition-visual').open || !canvas.clientWidth) return;
    if (!root.MusicSynthEngine || !root.MusicScoreCompiler) return;
    let compiled = null;
    try { compiled = getCompiled(piece); } catch (_) { return; }
    if (!compiled) return;
    let renderer = canvasRenderers.get(canvas);
    if (!renderer) {
      renderer = root.MusicSynthEngine.createPianoRollRenderer(canvas);
      canvasRenderers.set(canvas, renderer);
    }
    const state = active && nocturnePlayer ? nocturnePlayer.getState() : null;
    renderer.renderFrame({
      compiledScore: compiled,
      currentTime: state ? state.currentTime : 0,
      isPlaying: Boolean(active && state?.playing),
      timbreMode: active ? nocturneTimbre : (compiled.meta.timbre || 'ensemble'),
      analyser: active && nocturnePlayer ? nocturnePlayer.getAnalyser() : null,
    });
  }

  function refresh() {
    for (const card of cards()) {
      const id = card.dataset.compositionId;
      const active = id === activeId;
      const piece = pieces.get(id);
      const nocturneCard = card.classList.contains('is-nocturne') || isNocturne(piece);
      const button = card.querySelector('[data-compose-action="play"]');
      button.textContent = active && loading ? '…' : active && playing ? 'Ⅱ' : '▶';
      button.setAttribute('aria-label', active && playing ? '暂停小曲' : '播放小曲');
      button.disabled = active && loading;
      card.querySelector('.composition-status').textContent = active && errorText ? errorText : active && loading ? '正在准备音色…' : active && playing && endPhase === 'tail' ? '余音…' : '';

      if (nocturneCard) {
        let compiled = null;
        if (piece) {
          try { compiled = getCompiled(piece); } catch (_) {}
        }
        if (compiled) ensureSectionTicks(card, compiled);
        const st = active && activeEngine === 'nocturne' && nocturnePlayer ? nocturnePlayer.getState() : null;
        const curSec = st ? st.currentTime : 0;
        const totSec = compiled ? compiled.totalDuration : (st ? st.totalDuration : 0);
        card.querySelector('.composition-time').textContent = totSec ? `${clockShort(curSec)} / ${clockShort(totSec)}` : '0:00';
        const pct = totSec > 0 ? Math.max(0, Math.min(100, (curSec / totSec) * 100)) : 0;
        const fill = card.querySelector('.composition-progress i');
        if (fill) fill.style.width = `${pct}%`;
        const thumb = card.querySelector('.composition-progress-thumb');
        if (thumb) thumb.style.left = `${pct}%`;
        const slider = card.querySelector('[data-compose-action="seek"]');
        if (slider) slider.setAttribute('aria-valuenow', String(Math.round(pct)));

        const pill = card.querySelector('.composition-section-pill');
        if (pill) {
          const secName = st?.section || compiled?.sections?.[0]?.name || '';
          pill.textContent = secName;
          pill.hidden = !secName;
        }
        const totalBars = compiled?.meta?.totalBars || piece?.cycles || 1;
        const barNum = st ? st.bar : 1;
        card.querySelector('.composition-bar').textContent = `第 ${Math.min(barNum, totalBars)} / ${totalBars} 小节`;

        const activeTimbre = active && activeEngine === 'nocturne' ? nocturneTimbre : (compiled?.meta?.timbre || piece?.timbre || 'ensemble');
        for (const tBtn of card.querySelectorAll('.composition-timbre-btn')) {
          tBtn.setAttribute('aria-pressed', String(tBtn.dataset.timbre === activeTimbre));
        }
      } else {
        card.querySelector('.composition-time').textContent = clock(active ? cycle / cps : 0);
        const barPosition = active && piece ? (endPhase ? piece.cycles : cycle % piece.cycles) : 0;
        card.querySelector('.composition-progress i').style.width = active && piece ? `${barPosition / piece.cycles * 100}%` : '0%';
        card.querySelector('.composition-bar').textContent = `第 ${Math.min(Math.floor(barPosition) + 1, piece?.cycles || 1)} 小节`;
      }

      const repeat = card.querySelector('[data-compose-action="loop"]');
      repeat.setAttribute('aria-pressed', String(looping));
      card.querySelector('[data-compose-action="volume"]').value = String(Math.round(volume * 100));
      if (piece) {
        const favorite = card.querySelector('[data-compose-action="favorite"]');
        favorite.textContent = piece.favorite ? '♥' : '♡';
        favorite.setAttribute('aria-pressed', String(piece.favorite));
        favorite.setAttribute('aria-label', piece.favorite ? '取消收藏小曲' : '收藏小曲');
      }
      if (nocturneCard && piece) {
        drawNocturne(card, piece, active && activeEngine === 'nocturne');
      } else {
        drawStrudel(card);
      }
    }
  }

  async function sendSample(message) {
    const target = frame?.contentWindow;
    try {
      const base = new URL('/static/vendor/strudel-1.3.0/samples/', location.origin);
      const url = new URL(message.url, location.origin);
      if (url.origin !== base.origin || !url.pathname.startsWith(base.pathname)) throw new Error('音色地址无效');
      if (!sampleRequests.has(url.href)) {
        const request = fetch(url, {credentials: 'same-origin', cache: 'force-cache', signal: AbortSignal.timeout(25000)}).then(async response => {
          if (!response.ok) throw new Error('音色文件加载失败，请重试');
          return response.arrayBuffer();
        }).catch(error => { sampleRequests.delete(url.href); throw error; });
        sampleRequests.set(url.href, request);
      }
      const buffer = (await sampleRequests.get(url.href)).slice(0);
      target?.postMessage({channel: 'aionshome-composition', type: 'sample-response', requestId: message.requestId, buffer}, '*', [buffer]);
    } catch (error) {
      target?.postMessage({channel: 'aionshome-composition', type: 'sample-response', requestId: message.requestId, error: error.message}, '*');
    }
  }

  window.addEventListener('message', event => {
    if (event.source !== frame?.contentWindow || event.data?.channel !== 'aionshome-composition') return;
    const data = event.data;
    if (data.type === 'ready') { readyResolve(); return; }
    if (data.type === 'sample-request') { sendSample(data); return; }
    if (data.id !== activeId || activeEngine !== 'strudel') return;
    if (data.type === 'loading') { loading = true; playing = false; }
    if (data.type === 'error') { loading = false; playing = false; errorText = data.message; }
    if (data.type === 'state' || data.type === 'tick') {
      loading = false;
      playing = data.playing;
      cycle = data.cycle || 0;
      endPhase = data.phase || '';
      if ('endAt' in data) endAt = data.endAt;
      cps = data.cps || cps;
      notes = data.notes || (cycle ? notes : []);
      if (endPhase === 'ended' && !playing && !looping) {
        const endKey = `${data.id}:${cycle}`;
        if (lastReportedEndKey !== endKey) {
          lastReportedEndKey = endKey;
          const piece = pieces.get(data.id);
          document.dispatchEvent(new CustomEvent('composition-ended', {detail: {id: data.id, piece}}));
        }
      }
    }
    refresh();
  });

  async function handleExportWav(card, id, button) {
    if (!root.MusicScoreCompiler || !root.MusicSynthEngine) return;
    const originalText = button.textContent;
    button.disabled = true;
    button.textContent = '渲染中…';
    try {
      const piece = pieces.get(id) || await getPiece(id);
      const compiled = getCompiled(piece);
      const mode = (activeId === id && activeEngine === 'nocturne')
        ? nocturneTimbre
        : (compiled.meta.timbre || 'ensemble');
      const blob = await root.MusicSynthEngine.exportScoreToWav(compiled, {timbreMode: mode});
      const safeTitle = String(piece.title || 'nocturne').replace(/[\\/:*?"<>|]+/g, '_').trim() || 'nocturne';
      root.MusicSynthEngine.downloadWavBlob(blob, `${safeTitle}_${mode}.wav`);
      button.textContent = '已导出';
      setTimeout(() => { button.textContent = originalText; }, 2200);
    } catch (error) {
      card.querySelector('.composition-status').textContent = error.message || '导出 WAV 失败';
      button.textContent = originalText;
    } finally {
      button.disabled = false;
    }
  }

  document.addEventListener('click', async event => {
    const button = event.target.closest('[data-compose-action]');
    const card = button?.closest('.composition-card');
    if (!card) return;
    const id = card.dataset.compositionId;
    const action = button.dataset.composeAction;
    if (action === 'library' || action === 'seek') return;
    event.stopPropagation();
    if (action === 'play') { await play(id); return; }
    if (action === 'restart') { await play(id, true); return; }
    if (action === 'loop') {
      looping = !looping;
      if (activeEngine === 'nocturne' && nocturnePlayer) {
        nocturnePlayer.setLoop(looping);
      } else {
        if (looping && endPhase === 'tail' && playing) { await play(activeId, true); return; }
        post('loop', {loop: looping});
      }
      refresh();
      return;
    }
    if (action === 'timbre') {
      const nextTimbre = button.dataset.timbre;
      if (!nextTimbre) return;
      nocturneTimbre = nextTimbre;
      if (activeId === id && activeEngine === 'nocturne' && nocturnePlayer) {
        nocturnePlayer.setTimbre(nextTimbre);
      } else {
        for (const tBtn of card.querySelectorAll('.composition-timbre-btn')) {
          tBtn.setAttribute('aria-pressed', String(tBtn.dataset.timbre === nextTimbre));
        }
      }
      refresh();
      return;
    }
    if (action === 'export-wav') {
      await handleExportWav(card, id, button);
      return;
    }
    if (action === 'copy-code') {
      try {
        const piece = pieces.get(id) || await getPiece(id);
        let formatted = piece.code;
        try { formatted = JSON.stringify(JSON.parse(piece.code), null, 2); } catch (_) {}
        await navigator.clipboard.writeText(formatted);
        button.textContent = '已复制';
        setTimeout(() => { button.textContent = '复制 JSON'; }, 1800);
      } catch (_) {
        card.querySelector('.composition-status').textContent = '复制失败，请手动展开乐谱复制';
      }
      return;
    }
    if (action === 'delete') {
      if (typeof window.confirm === 'function' && !window.confirm('确定从音乐盒移除这首小曲吗？')) return;
      try {
        const response = await fetch('/api/compositions/' + encodeURIComponent(id), {method: 'DELETE'});
        if (!response.ok) throw new Error('删除失败，请稍后重试');
        if (activeId === id) {
          stop();
          activeId = '';
        }
        pieces.delete(id);
        compiledCache.delete(id);
        CompositionCache.forgetPiece?.(id);
        document.dispatchEvent(new CustomEvent('composition-deleted', {detail: {id}}));
      } catch (error) {
        card.querySelector('.composition-status').textContent = error.message;
      }
      return;
    }
    if (action !== 'favorite') return;
    try {
      const piece = pieces.get(id) || await getPiece(id);
      const response = await fetch('/api/compositions/' + encodeURIComponent(id), {
        method: 'PATCH', headers: {'Content-Type':'application/json'}, body: JSON.stringify({favorite: !piece.favorite}),
      });
      if (!response.ok) throw new Error('收藏暂时没有保存，请重试');
      const saved = await response.json();
      pieces.set(id, saved);
      CompositionCache.rememberPiece(saved);
      refresh();
      document.dispatchEvent(new CustomEvent('composition-favorite-changed', {detail: {piece: saved}}));
    } catch (error) { card.querySelector('.composition-status').textContent = error.message; }
  });

  // Pointer & keyboard seek for Nocturne cards
  let seekingCardId = '';
  async function scrubCardToRatio(card, ratio) {
    const id = card.dataset.compositionId;
    if (id !== activeId || activeEngine !== 'nocturne' || !nocturnePlayer) {
      await play(id, true);
      if (activeId !== id || activeEngine !== 'nocturne' || !nocturnePlayer) return;
    }
    const st = nocturnePlayer.getState();
    nocturnePlayer.seekTo(Math.max(0, Math.min(1, ratio)) * st.totalDuration);
    refresh();
  }

  function pointerRatio(slider, clientX) {
    const rect = slider.getBoundingClientRect();
    return Math.max(0, Math.min(1, (clientX - rect.left) / Math.max(1, rect.width)));
  }

  document.addEventListener('pointerdown', event => {
    const slider = event.target.closest('.composition-progress[data-compose-action="seek"]');
    const card = slider?.closest('.composition-card');
    if (!slider || !card) return;
    event.stopPropagation();
    seekingCardId = card.dataset.compositionId;
    slider.setPointerCapture?.(event.pointerId);
    scrubCardToRatio(card, pointerRatio(slider, event.clientX));
  });

  document.addEventListener('pointermove', event => {
    if (!seekingCardId) return;
    const slider = event.target.closest('.composition-progress[data-compose-action="seek"]') ||
      cards(seekingCardId)[0]?.querySelector('.composition-progress[data-compose-action="seek"]');
    const card = slider?.closest('.composition-card');
    if (!slider || !card || card.dataset.compositionId !== seekingCardId) return;
    if (activeId === seekingCardId && activeEngine === 'nocturne' && nocturnePlayer) {
      const st = nocturnePlayer.getState();
      nocturnePlayer.seekTo(pointerRatio(slider, event.clientX) * st.totalDuration);
      refresh();
    }
  });

  document.addEventListener('pointerup', () => { seekingCardId = ''; });

  document.addEventListener('keydown', event => {
    const slider = event.target.closest('.composition-progress[data-compose-action="seek"]');
    const card = slider?.closest('.composition-card');
    if (!slider || !card) return;
    const id = card.dataset.compositionId;
    if (id !== activeId || activeEngine !== 'nocturne' || !nocturnePlayer) return;
    if (event.key === 'ArrowRight') {
      event.preventDefault();
      nocturnePlayer.seekTo(nocturnePlayer.getCurrentTime() + 4);
      refresh();
    } else if (event.key === 'ArrowLeft') {
      event.preventDefault();
      nocturnePlayer.seekTo(nocturnePlayer.getCurrentTime() - 4);
      refresh();
    }
  });

  document.addEventListener('input', event => {
    if (event.target.dataset.composeAction !== 'volume') return;
    volume = Number(event.target.value) / 100;
    localStorage.setItem('compositionVolume', String(event.target.value));
    if (activeEngine === 'nocturne' && nocturnePlayer) {
      nocturnePlayer.setVolume(Math.min(1.3, volume * 1.4));
    }
    post('volume', {volume});
    refresh();
  });

  document.addEventListener('toggle', async event => {
    const details = event.target;
    if (!details.open || !details.closest('.composition-card')) return;
    const card = details.closest('.composition-card');
    const id = card.dataset.compositionId;
    if (details.classList.contains('composition-visual')) {
      try {
        const piece = pieces.get(id) || await getPiece(id);
        if (isNocturne(piece)) {
          upgradeCardToNocturne(card, piece);
          drawNocturne(cards(id)[0] || card, piece, id === activeId && activeEngine === 'nocturne');
          return;
        }
      } catch (_) {}
      drawStrudel(card);
      return;
    }
    if (!details.classList.contains('composition-source')) return;
    try {
      const piece = await getPiece(id);
      let text = piece.code;
      if (isNocturne(piece)) {
        try { text = JSON.stringify(JSON.parse(piece.code), null, 2); } catch (_) {}
      }
      details.querySelector('pre').textContent = text;
    } catch (error) { details.querySelector('pre').textContent = error.message; }
  }, true);

  new MutationObserver(records => {
    if (records.some(record => [...record.addedNodes].some(node => node.nodeType === 1 &&
        (node.matches('.composition-card') || node.querySelector('.composition-card'))))) refresh();
  }).observe(document.documentElement, {childList: true, subtree: true});
  window.addEventListener('resize', refresh);
  window.addEventListener('themechange', refresh);
  if (channel) channel.onmessage = () => stop();
  window.addEventListener('pagehide', () => { post('stop'); destroyNocturnePlayer(); });

  return {render, stripCommands, play, stop, refresh, getPiece};
});

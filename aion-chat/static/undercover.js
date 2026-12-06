(() => {
  'use strict';
  if (navigator.userAgent.includes('AionChatApp')) document.documentElement.classList.add('aion-app');

  const $ = id => document.getElementById(id);
  const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[c]));
  const AVATARS = {
    user: '/public/UserIcon.png',
    aion: '/public/gropicon1.png',
    connor: '/public/codexicon.png',
    seeky: '/public/funIcon_0022_Seeky.png',
  };
  const ROLE_LABELS = {civilian: '平民', undercover: '卧底', blank: '白板'};

  let state = null;
  let names = {user: '你', aion: '第一位伴侣', connor: '第二位伴侣', seeky: 'Seeky'};
  let categories = {};
  let busy = false;
  let failed = false;
  let timer = null;
  let selectedTarget = '';
  let wordMasked = false;
  let voiceEnabled = localStorage.getItem('undercover_voice') !== 'false';
  let chatConfig = {};
  let seenSpeechIds = new Set();
  let lastGameId = null;
  let audioQueue = Promise.resolve();
  let activeAudioStop = null;
  let speechEpoch = 0;

  async function api(path, body) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 255000);
    try {
      const response = await fetch('/api/undercover' + path, {
        cache: 'no-store',
        signal: controller.signal,
        ...(body ? {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)} : {}),
      });
      const data = await response.json();
      if (!response.ok) {
        const error = new Error(typeof data.detail === 'string' ? data.detail : '操作没有成功，请重试');
        error.status = response.status;
        throw error;
      }
      return data;
    } finally {
      clearTimeout(timeout);
    }
  }

  function stopAudio() {
    speechEpoch++;
    if (activeAudioStop) {
      const fn = activeAudioStop;
      activeAudioStop = null;
      fn();
    }
  }

  function speakItem(speech, manual = false) {
    if (!speech || speech.player === 'user') return;
    if (manual) stopAudio();
    const epoch = speechEpoch;
    const gameId = state?.id;
    const valid = () => epoch === speechEpoch && gameId === state?.id && !document.hidden;

    audioQueue = audioQueue.then(async () => {
      if (!valid()) return;
      if (speech.player === 'seeky') {
        if (!manual && !voiceEnabled) return;
        if (!window.SeekySound) return;
        activeAudioStop = () => window.SeekySound.stop();
        try {
          await window.SeekySound.playRandom({volume: 0.55});
        } finally {
          activeAudioStop = null;
        }
        return;
      }
      if (!manual && !voiceEnabled) return;
      const voice = chatConfig[speech.player === 'connor' ? 'tts_connor_voice' : 'tts_aion_voice'];
      if (!voice) return;
      const controller = new AbortController();
      let url = '';
      try {
        activeAudioStop = () => controller.abort();
        const response = await fetch('/api/tts', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          signal: controller.signal,
          body: JSON.stringify({text: speech.text, voice, msg_id: speech.id}),
        });
        if (!response.ok) return;
        const blob = await response.blob();
        if (!valid()) return;
        url = URL.createObjectURL(blob);
        const audio = new Audio(url);
        await new Promise(resolve => {
          activeAudioStop = () => { try { audio.pause(); } catch {} resolve(); };
          audio.onended = resolve;
          audio.onerror = resolve;
          audio.play().catch(resolve);
        });
      } catch {
        // Ignore aborted or failed audio playback
      } finally {
        activeAudioStop = null;
        if (url) URL.revokeObjectURL(url);
      }
    });
  }

  function updateVoiceToggle() {
    $('voiceToggle').textContent = voiceEnabled ? '朗读' : '静音';
    $('voiceToggle').setAttribute('aria-pressed', String(voiceEnabled));
  }

  function syncSetupForm() {
    const withSeeky = $('includeSeeky').checked;
    $('withBlank').disabled = !withSeeky;
    if (!withSeeky) $('withBlank').checked = false;
    $('blankRow').classList.toggle('disabled', !withSeeky);
    $('seekyNameLabel').textContent = names.seeky || 'Seeky';
    $('endEarlyBtn').hidden = !state || state.phase === 'game_over';
  }

  function accept(data) {
    state = data.state;
    names = {...names, ...(data.names || {})};
    categories = data.categories || categories;
    const isNewGame = state && lastGameId !== state.id;
    if (isNewGame) {
      stopAudio();
      lastGameId = state.id;
      seenSpeechIds = new Set((state.speeches || []).map(s => s.id));
      selectedTarget = '';
      wordMasked = false;
    } else if (state) {
      for (const sp of state.speeches || []) {
        if (!seenSpeechIds.has(sp.id)) {
          seenSpeechIds.add(sp.id);
          if (voiceEnabled && sp.player !== 'user') speakItem(sp, false);
        }
      }
    }
    syncSetupForm();
    render();
  }

  function showError(err) {
    failed = true;
    $('errorText').textContent = err?.name === 'AbortError' ? '连接等待超时，可点击右侧重试。' : (err?.message || '操作失败，请稍后重试');
    $('errorBox').hidden = false;
  }

  function clearError() {
    failed = false;
    $('errorBox').hidden = true;
  }

  function scheduleAI() {
    clearTimeout(timer);
    if (busy || failed || document.hidden || !state || state.phase === 'game_over' || !state.pending_ai) return;
    timer = setTimeout(() => runAiStep(), state.busy ? 1500 : 550);
  }

  async function refresh() {
    if (busy) return;
    busy = true;
    try {
      clearError();
      accept(await api('/state'));
    } catch (err) {
      showError(err);
    } finally {
      busy = false;
      render();
      scheduleAI();
    }
  }

  async function runAction(path, body) {
    if (busy) return;
    clearTimeout(timer);
    clearError();
    busy = true;
    render();
    try {
      const data = await api(path, body);
      accept(data);
      if (path === '/speak') $('speakInput').value = '';
      if (path === '/vote') {
        selectedTarget = '';
        $('voteReasonInput').value = '';
      }
      if (path === '/new' || path === '/end') $('setupDialog').close();
    } catch (err) {
      if (err.status === 409) {
        try { accept(await api('/state')); } catch (e2) { showError(e2); }
      } else {
        showError(err);
      }
    } finally {
      busy = false;
      render();
      scheduleAI();
    }
  }

  function runAiStep() {
    if (!state || !state.pending_ai) return;
    runAction('/ai-step', {game_id: state.id, revision: state.revision});
  }

  function seatStateText(p) {
    if (!state.alive.includes(p)) return '已出局';
    if (state.phase === 'game_over') return '存活到最后';
    if (state.phase === 'speaking' || state.phase === 'pk_speaking') {
      if (state.turn === p) return p === 'user' ? '轮到你描述' : '正在思考…';
      const spoke = state.speeches.some(s => s.round === state.round && s.phase === state.phase && s.player === p);
      if (spoke) return state.phase === 'pk_speaking' ? 'PK 已辩解' : '已描述';
      return state.phase === 'pk_speaking' && !state.pk_candidates.includes(p) ? '旁听 PK' : '等待发言';
    }
    if (state.phase === 'voting' || state.phase === 'pk_voting') {
      if (!state.eligible_voters.includes(p)) return '本轮待定';
      return state.voted_players.includes(p) ? '已投票' : '投票中…';
    }
    return '';
  }

  function renderSeats() {
    const strip = $('seatStrip');
    if (!state) {
      strip.innerHTML = '';
      return;
    }
    strip.dataset.count = String(state.players.length);
    const reveal = state.reveal;
    strip.innerHTML = state.players.map(p => {
      const alive = state.alive.includes(p);
      const isTurn = (state.turn === p) || ((state.phase === 'voting' || state.phase === 'pk_voting') && state.pending_ai === p);
      const role = reveal?.roles?.[p];
      const roleTag = role ? `<span class="uc-seat-role is-${role}">${ROLE_LABELS[role] || role}</span>` : '';
      return `<article class="uc-seat ${alive ? '' : 'eliminated'} ${isTurn ? 'active' : ''}" data-player="${p}">
        <img class="uc-avatar" src="${AVATARS[p] || AVATARS.seeky}" alt="">
        <div class="uc-seat-name">${esc(names[p] || p)}</div>
        <div class="uc-seat-state">${esc(seatStateText(p))}</div>
        ${roleTag}
      </article>`;
    }).join('');
  }

  function renderTimeline() {
    const box = $('timeline');
    if (!state) {
      box.innerHTML = `<div class="uc-empty">
        <p>一人一个词，全靠嘴巴演。</p>
        <small>默认拉上 ${esc(names.seeky)} 凑满 4 人桌；点下方按钮就可以开始。</small>
        <button id="emptyStartBtn" type="button" class="primary">开始一局谁是卧底</button>
      </div>`;
      $('emptyStartBtn').onclick = () => $('setupDialog').showModal();
      return;
    }

    const rounds = new Map();
    for (const sp of state.speeches || []) {
      if (!rounds.has(sp.round)) rounds.set(sp.round, {speeches: [], votes: []});
      rounds.get(sp.round).speeches.push(sp);
    }
    for (const vh of state.vote_history || []) {
      if (!rounds.has(vh.round)) rounds.set(vh.round, {speeches: [], votes: []});
      rounds.get(vh.round).votes.push(vh);
    }

    let html = '';
    for (const [roundNo, group] of [...rounds.entries()].sort((a, b) => a[0] - b[0])) {
      const speechesHtml = group.speeches.map(sp => {
        const isSeeky = sp.player === 'seeky';
        const tag = sp.phase === 'pk_speaking' ? '<span class="speech-tag">PK 辩解</span>' : '';
        const playBtn = sp.player !== 'user'
          ? `<button type="button" class="speech-play" data-speech-id="${esc(sp.id)}">${isSeeky ? '🫧 冒泡' : '▷ 播放'}</button>`
          : '';
        return `<div class="speech-item" data-player="${sp.player}">
          <div class="speech-head"><strong>${esc(names[sp.player] || sp.player)}</strong>${tag}${playBtn}</div>
          <p class="speech-body">${esc(sp.text)}</p>
        </div>`;
      }).join('');

      const votesHtml = group.votes.map(vh => {
        const title = vh.outcome === 'eliminated'
          ? `${esc(names[vh.eliminated] || vh.eliminated)} 得票最高，被淘汰出局`
          : vh.outcome === 'pk'
            ? `平票进入 PK：${vh.tied.map(p => esc(names[p] || p)).join('、')}`
            : 'PK 仍然平票，本轮无人出局';
        const lines = Object.entries(vh.votes || {}).map(([voter, info]) => {
          const reason = info.reason ? `（${esc(info.reason)}）` : '';
          return `<div class="vote-line"><strong>${esc(names[voter] || voter)}</strong> → ${esc(names[info.target] || info.target)}${reason}</div>`;
        }).join('');
        return `<div class="vote-summary"><div class="vote-summary-title">${vh.pk ? 'PK 投票结果：' : '投票结果：'}${title}</div>${lines}</div>`;
      }).join('');

      html += `<section class="round-group"><div class="round-title">第 ${roundNo} 轮</div>${speechesHtml}${votesHtml}</section>`;
    }

    if (state.phase === 'game_over' && state.reveal) {
      const rev = state.reveal;
      const rows = state.players.map(p => {
        const role = ROLE_LABELS[rev.roles[p]] || rev.roles[p];
        const word = rev.words[p] || '（白板）';
        return `<div class="reveal-player-row"><span>${esc(names[p] || p)} · ${role}</span><strong>${esc(word)}</strong></div>`;
      }).join('');
      html += `<section class="reveal-banner">
        <h2>${esc(rev.end_reason || '本局结束')}</h2>
        <div class="reveal-words">
          <div class="reveal-word-box"><small>平民词</small><strong>${esc(rev.civilian_word)}</strong></div>
          <div class="reveal-word-box"><small>卧底词</small><strong>${esc(rev.undercover_word)}</strong></div>
        </div>
        <div class="reveal-players">${rows}</div>
      </section>`;
    } else if (!html) {
      html = '<section class="round-group"><div class="round-title">第 1 轮</div><div class="vote-line">词牌已发好，等待首位玩家给出描述……</div></section>';
    }

    box.innerHTML = html;
    box.scrollTop = box.scrollHeight;
  }

  function renderConsole() {
    $('speakPanel').hidden = true;
    $('votePanel').hidden = true;
    $('overPanel').hidden = true;

    if (!state) {
      $('wordCard').hidden = true;
      $('statusText').textContent = busy ? '正在发词牌……' : '选好模式，就可以开始了。';
      return;
    }

    $('wordCard').hidden = false;
    $('roundBadge').textContent = `第 ${state.round} 轮`;
    const phaseMap = {
      speaking: '轮流描述',
      voting: '投票揪卧底',
      pk_speaking: '平票 PK 辩解',
      pk_voting: 'PK 投票',
      game_over: '真相揭晓',
    };
    $('phaseBadge').textContent = phaseMap[state.phase] || state.phase;
    $('categoryBadge').textContent = categories[state.category] || '';
    $('wordText').textContent = state.your_is_blank ? '白板（无词语）' : (state.your_word || '——');
    $('wordRevealBtn').classList.toggle('masked', wordMasked);
    $('wordRevealBtn').setAttribute('aria-pressed', String(!wordMasked));

    if (state.phase === 'game_over') {
      $('statusText').textContent = state.reveal?.end_reason || '本局已结束。';
      $('overPanel').hidden = false;
      return;
    }

    if ((state.phase === 'speaking' || state.phase === 'pk_speaking') && state.turn === 'user') {
      $('statusText').textContent = state.phase === 'pk_speaking' ? '你进入平票 PK 了，请再辩解一句！' : '轮到你描述了（注意别直接说出词）。';
      $('speakPanel').hidden = false;
      $('speakSendBtn').disabled = busy;
      return;
    }

    if ((state.phase === 'voting' || state.phase === 'pk_voting') && state.legal_targets?.length) {
      $('statusText').textContent = state.phase === 'pk_voting' ? '请从 PK 候选人里投出一人：' : '描述结束，选出你怀疑的卧底：';
      $('votePanel').hidden = false;
      if (!state.legal_targets.includes(selectedTarget)) selectedTarget = '';
      $('voteTargets').innerHTML = state.legal_targets.map(p => `
        <button type="button" class="vote-chip" role="radio" aria-checked="${selectedTarget === p}" data-target="${p}">
          <img src="${AVATARS[p] || AVATARS.seeky}" alt="">
          <span>${esc(names[p] || p)}</span>
        </button>
      `).join('');
      $('voteSubmitBtn').disabled = busy || !selectedTarget;
      return;
    }

    if (state.pending_ai) {
      const actorName = names[state.pending_ai] || state.pending_ai;
      const actionWord = (state.phase === 'voting' || state.phase === 'pk_voting') ? '思考投票' : '组织描述';
      $('statusText').textContent = failed ? `${actorName} 的回合暂停了` : `${actorName} 正在${actionWord}……`;
      return;
    }

    $('statusText').textContent = '请稍候……';
  }

  function render() {
    renderSeats();
    renderTimeline();
    renderConsole();
  }

  $('wordRevealBtn').onclick = () => {
    wordMasked = !wordMasked;
    renderConsole();
  };

  $('voiceToggle').onclick = () => {
    voiceEnabled = !voiceEnabled;
    localStorage.setItem('undercover_voice', String(voiceEnabled));
    if (!voiceEnabled) stopAudio();
    updateVoiceToggle();
  };

  $('setupToggle').onclick = () => {
    syncSetupForm();
    $('setupDialog').showModal();
  };
  $('setupClose').onclick = () => $('setupDialog').close();
  $('rulesToggle').onclick = () => $('rulesDialog').showModal();
  $('rulesClose').onclick = () => $('rulesDialog').close();
  $('includeSeeky').onchange = syncSetupForm;

  $('newGameBtn').onclick = () => {
    if (state && state.phase !== 'game_over' && !confirm('当前这一局还没结束，确定直接重开吗？')) return;
    runAction('/new', {
      include_seeky: $('includeSeeky').checked,
      with_blank: $('includeSeeky').checked && $('withBlank').checked,
      category: $('categorySelect').value,
    });
  };

  $('endEarlyBtn').onclick = () => {
    if (!state || state.phase === 'game_over') return;
    if (confirm('提前结束并直接揭晓大家的词牌吗？（不会发送群战报）')) {
      runAction('/end', {game_id: state.id, revision: state.revision});
    }
  };

  $('playAgainBtn').onclick = () => {
    syncSetupForm();
    $('setupDialog').showModal();
  };

  $('speakForm').onsubmit = event => {
    event.preventDefault();
    if (!state || busy) return;
    const text = $('speakInput').value.trim();
    if (!text) return;
    runAction('/speak', {game_id: state.id, revision: state.revision, text});
  };

  $('voteTargets').addEventListener('click', event => {
    const chip = event.target.closest('button[data-target]');
    if (!chip || busy) return;
    selectedTarget = chip.dataset.target;
    renderConsole();
  });

  $('voteSubmitBtn').onclick = () => {
    if (!state || !selectedTarget || busy) return;
    runAction('/vote', {
      game_id: state.id,
      revision: state.revision,
      target: selectedTarget,
      reason: $('voteReasonInput').value.trim(),
    });
  };

  $('timeline').addEventListener('click', event => {
    const btn = event.target.closest('button[data-speech-id]');
    if (!btn || !state) return;
    const sp = (state.speeches || []).find(item => item.id === btn.dataset.speechId);
    if (sp) speakItem(sp, true);
  });

  $('retryBtn').onclick = () => {
    clearError();
    if (state?.pending_ai) runAiStep();
    else refresh();
  };

  if (window.TableGamesVoice) {
    window.TableGamesVoice.bind({
      button: $('ucVoiceHold'),
      hint: $('ucVoiceHint'),
      destination: () => (
        state && !busy && ['speaking', 'pk_speaking'].includes(state.phase) && state.turn === 'user' && !document.hidden
          ? {id: state.id, revision: state.revision}
          : null
      ),
      send: async (text, dest) => {
        await runAction('/speak', {game_id: dest.id, revision: dest.revision, text});
      },
      onRecording: active => { if (active) stopAudio(); },
      onError: msg => showError(new Error(msg)),
    });
  }

  document.addEventListener('visibilitychange', () => {
    if (document.hidden) {
      clearTimeout(timer);
      stopAudio();
    } else if (!busy) {
      refresh();
    }
  });
  window.addEventListener('pagehide', stopAudio);

  fetch('/api/chatroom/config')
    .then(r => r.json())
    .then(cfg => { chatConfig = cfg || {}; })
    .catch(() => {});

  updateVoiceToggle();
  refresh();
})();

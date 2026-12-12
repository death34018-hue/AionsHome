/* Standalone editorial transcript view & high-DPI long-image PNG exporter. */
(function (root, factory) {
  const api = factory(root);
  if (typeof module === 'object' && module.exports) module.exports = api;
  else (root.Billiards ??= {}).Transcript = api;
})(globalThis, function (root) {
  'use strict';

  const BALL_COLORS = [
    '#f0eddf', '#ddb22c', '#235ca9', '#bd3f3e', '#815393',
    '#e78638', '#2b8669', '#903d4b', '#171c1c',
  ];
  const DEFAULT_NAMES = { user: '你', aion: 'AI', connor: '另一位伴侣' };
  const THEME_STORAGE_KEY = 'billiards_transcript_theme';
  const THEMES = {
    emerald: {
      pageBg: '#0f1a15',
      posterTop: '#1b3126',
      posterBottom: '#0f1c16',
      posterBorder: 'rgba(212, 184, 118, 0.42)',
      posterInner: 'rgba(212, 184, 118, 0.16)',
      headerTop: '#1f3d2e',
      headerBottom: '#10241a',
      headerBorder: 'rgba(212, 184, 118, 0.28)',
      divider: 'rgba(212, 184, 118, 0.24)',
      muted: '#9eb3a0',
      gold: '#dec694',
      bubbles: {
        aion: { bg: 'rgba(218, 193, 134, 0.09)', border: 'rgba(218, 193, 134, 0.3)', name: '#ebd298', ring: '#d7ba76', text: '#eef1e7' },
        connor: { bg: 'rgba(136, 192, 208, 0.1)', border: 'rgba(136, 192, 208, 0.3)', name: '#9bd4e5', ring: '#7cb5c7', text: '#ebf3f4' },
        user: { bg: 'rgba(147, 196, 165, 0.15)', border: 'rgba(167, 214, 183, 0.38)', name: '#c7e8d2', ring: '#9cd1af', text: '#eff7f1' },
      },
    },
    cream: {
      pageBg: '#ebe4d7',
      posterTop: '#fbf7ef',
      posterBottom: '#fbf7ef',
      posterBorder: '#d9c8a8',
      posterInner: 'rgba(182, 152, 98, 0.22)',
      headerTop: '#1b3b2d',
      headerBottom: '#132b20',
      headerBorder: 'rgba(216, 188, 124, 0.36)',
      divider: 'rgba(164, 138, 86, 0.28)',
      muted: '#767d70',
      gold: '#8c6a24',
      bubbles: {
        aion: { bg: '#f3ede0', border: '#dfd0b1', name: '#8a6620', ring: '#c4a35d', text: '#272b25' },
        connor: { bg: '#ecf2f5', border: '#c5dae3', name: '#2b6478', ring: '#6ba0b3', text: '#232d31' },
        user: { bg: '#e4f0e8', border: '#b4d2be', name: '#255d41', ring: '#6da586', text: '#1c2d23' },
      },
    },
  };

  function avatarFor(actor) {
    if (actor === 'user') return '/public/UserIcon.png';
    if (actor === 'connor') return '/public/codexicon.png';
    return '/public/gropicon1.png';
  }

  function ballColor(id) {
    const rendererColor = root.Billiards?.Renderer?.color?.(id);
    if (rendererColor) return rendererColor;
    const idx = id > 8 ? id - 8 : id;
    return BALL_COLORS[idx] || BALL_COLORS[0];
  }

  function formatDate(ts) {
    if (ts == null || !Number.isFinite(Number(ts))) return '';
    try {
      const parts = new Intl.DateTimeFormat('zh-CN', {
        timeZone: 'Asia/Shanghai',
        year: 'numeric',
        month: '2-digit',
        day: '2-digit',
        hour: '2-digit',
        minute: '2-digit',
        hour12: false,
      }).formatToParts(new Date(Number(ts) * 1000));
      const map = Object.fromEntries(parts.map(p => [p.type, p.value]));
      return `${map.year}.${map.month}.${map.day} ${map.hour}:${map.minute}`;
    } catch (_) {
      return '';
    }
  }

  function formatClock(ts) {
    if (ts == null || !Number.isFinite(Number(ts))) return '';
    try {
      const parts = new Intl.DateTimeFormat('zh-CN', {
        timeZone: 'Asia/Shanghai',
        hour: '2-digit',
        minute: '2-digit',
        hour12: false,
      }).formatToParts(new Date(Number(ts) * 1000));
      const map = Object.fromEntries(parts.map(p => [p.type, p.value]));
      return `${map.hour}:${map.minute}`;
    } catch (_) {
      return '';
    }
  }

  function speakerLayout(sender, game) {
    const players = Array.isArray(game?.players) ? game.players : [];
    const isRight = sender === 'user';
    const role = isRight && !players.includes('user') ? '桌边观战' : '';
    const tone = sender === 'user' ? 'user' : sender === 'connor' ? 'connor' : 'aion';
    return { isRight, role, tone };
  }

  function formatMessageStamp(msg, multiRack = false) {
    const parts = [];
    if (multiRack && Number.isFinite(Number(msg?.rack))) parts.push(`第 ${msg.rack} 局`);
    if (msg?.shot !== undefined && msg?.shot !== null && Number.isFinite(Number(msg.shot))) {
      parts.push(Number(msg.shot) === 0 ? '开球前' : `第 ${msg.shot} 杆`);
    }
    const clock = formatClock(msg?.created_at);
    if (clock) parts.push(clock);
    return parts.join(' · ');
  }

  function filterMessages(messages, selectedRack = 'all') {
    const list = Array.isArray(messages) ? messages : [];
    if (selectedRack === 'all' || selectedRack == null) return list.slice();
    return list.filter(m => Number(m?.rack) === Number(selectedRack));
  }

  function summarizeMatch(game) {
    const players = Array.isArray(game?.players) && game.players.length === 2 ? game.players : ['aion', 'connor'];
    const names = { ...DEFAULT_NAMES, ...(game?.names || {}) };
    const score = Array.isArray(game?.score) && game.score.length === 2 ? game.score : [0, 0];
    const match = game?.match || {};
    const reports = Array.isArray(game?.result_reports) ? game.result_reports : [];
    const messages = Array.isArray(game?.messages) ? game.messages : [];
    const lastReport = reports.length ? reports[reports.length - 1] : null;
    const stateResult = game?.state?.result || null;

    let winnerSeat = null;
    if (match.winner === 0 || match.winner === 1) winnerSeat = match.winner;
    else if (lastReport && (lastReport.winner === 0 || lastReport.winner === 1)) winnerSeat = lastReport.winner;
    else if (stateResult && (stateResult.winner === 0 || stateResult.winner === 1)) winnerSeat = stateResult.winner;

    const totalShots = reports.length
      ? reports.reduce((acc, r) => acc + (Number(r?.shots) || 0), 0)
      : (Number(game?.state?.shotCount) || 0);

    const formatBase = match.format === 'single'
      ? '单局制'
      : match.format === 'best_of_3'
        ? `三局赛 · 第 ${game?.rack || 1} 局`
        : `第 ${game?.rack || 1} 局`;
    const formatLabel = totalShots > 0 ? `${formatBase} · ${totalShots} 杆` : formatBase;

    let outcomeText = '';
    const reason = stateResult?.reason || lastReport?.reason || '';
    if (winnerSeat === 0 || winnerSeat === 1) {
      const winnerName = names[players[winnerSeat]] || players[winnerSeat];
      outcomeText = reason ? `${winnerName} 获胜 · ${reason}` : `${winnerName} 获胜`;
    } else if (match.status === 'abandoned') {
      outcomeText = '本场已中止';
    } else if (game?.status === 'paused') {
      outcomeText = '对局暂停中';
    } else if (game?.status === 'running') {
      outcomeText = '对局进行中';
    } else {
      outcomeText = '对局记录';
    }

    const rackSet = new Set();
    for (const r of reports) if (Number.isFinite(Number(r?.rack))) rackSet.add(Number(r.rack));
    for (const m of messages) if (Number.isFinite(Number(m?.rack))) rackSet.add(Number(m.rack));
    if (Number.isFinite(Number(game?.rack)) && rackSet.size === 0) rackSet.add(Number(game.rack));
    const racks = Array.from(rackSet).sort((a, b) => a - b);

    const groupsRaw = Array.isArray(game?.state?.groups) ? game.state.groups : [null, null];
    const groups = groupsRaw.map(g => (g === 'solids' ? '全色' : g === 'stripes' ? '花色' : ''));
    const pottedBalls = Array.isArray(game?.potted_balls) && game.potted_balls.length === 2
      ? game.potted_balls
      : [[], []];
    const dateText = formatDate(game?.updated_at || game?.created_at || messages[messages.length - 1]?.created_at);

    return {
      players,
      names,
      score,
      winnerSeat,
      formatLabel,
      totalShots,
      outcomeText,
      pottedBalls,
      racks,
      groups,
      dateText,
    };
  }

  function splitGraphemes(text) {
    if (typeof Intl !== 'undefined' && typeof Intl.Segmenter === 'function') {
      const segmenter = new Intl.Segmenter(undefined, { granularity: 'grapheme' });
      return Array.from(segmenter.segment(text), s => s.segment);
    }
    return Array.from(text);
  }

  function wrapTextLines(text, maxWidth, measureFn) {
    const paragraphs = String(text ?? '').replace(/\r\n/g, '\n').split('\n');
    const lines = [];
    for (const para of paragraphs) {
      if (para === '') {
        lines.push('');
        continue;
      }
      const graphemes = splitGraphemes(para);
      let current = '';
      for (const ch of graphemes) {
        const candidate = current + ch;
        if (current && measureFn(candidate) > maxWidth) {
          // Keep short trailing ASCII words intact when wrapping at spaces is clean.
          const wordBreak = current.match(/^(.+\s+)([A-Za-z0-9_'"-]+)$/);
          if (wordBreak && /^[A-Za-z0-9_'"-]$/.test(ch) && measureFn(wordBreak[2] + ch) <= maxWidth) {
            lines.push(wordBreak[1].replace(/\s+$/, ''));
            current = wordBreak[2] + ch;
          } else {
            lines.push(current);
            current = ch === ' ' ? '' : ch;
          }
        } else {
          current = candidate;
        }
      }
      if (current !== '' || para === '') lines.push(current);
    }
    return lines;
  }

  function computeExportScale(logicalHeight, preferredDpr = 2, maxCanvasHeight = 14000) {
    const safeHeight = Math.max(1, Number(logicalHeight) || 1);
    const maxScale = Math.floor((maxCanvasHeight / safeHeight) * 10) / 10;
    return Math.max(1, Math.min(preferredDpr, maxScale));
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function crownSvg(className) {
    const ns = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('class', className);
    svg.setAttribute('viewBox', '0 0 32 22');
    svg.setAttribute('fill', 'none');
    svg.setAttribute('aria-hidden', 'true');
    const path = document.createElementNS(ns, 'path');
    path.setAttribute('d', 'M4 17 2 5l8 5 6-8 6 8 8-5-2 12H4Zm1 3h22');
    path.setAttribute('fill', 'currentColor');
    path.setAttribute('stroke', 'currentColor');
    path.setAttribute('stroke-width', '1.8');
    path.setAttribute('stroke-linejoin', 'round');
    path.setAttribute('stroke-linecap', 'round');
    svg.append(path);
    return svg;
  }

  function buildBallNode(id, titleText) {
    const li = el('li', 'poster-ball' + (id > 8 ? ' striped' : ''));
    li.style.setProperty('--ball-color', ballColor(id));
    if (titleText) li.title = titleText;
    li.append(el('b', '', String(id)));
    return li;
  }

  function applyTheme(theme) {
    const active = theme === 'cream' ? 'cream' : 'emerald';
    document.body.dataset.theme = active;
    document.body.style.setProperty('--bg', THEMES[active].pageBg);
    const btn = document.getElementById('transcriptThemeBtn');
    if (btn) btn.textContent = active === 'emerald' ? '奶油纸笺' : '墨绿球房';
    try { localStorage.setItem(THEME_STORAGE_KEY, active); } catch (_) {}
    try { window.parent?.syncSubPageChromeFromFrame?.(); } catch (_) {}
    return active;
  }

  function renderPoster(game, options = {}) {
    const theme = applyTheme(options.theme);
    const selectedRack = options.selectedRack ?? 'all';
    const poster = document.getElementById('transcriptPoster');
    const racksBar = document.getElementById('transcriptRacks');
    if (!poster) return;

    const info = summarizeMatch(game);
    const allMessages = Array.isArray(game?.messages) ? game.messages : [];
    const shownMessages = filterMessages(allMessages, selectedRack);
    const multiRack = info.racks.length > 1;

    if (racksBar) {
      racksBar.replaceChildren();
      if (multiRack) {
        racksBar.hidden = false;
        const tabs = [{ key: 'all', label: `全部（${allMessages.length}）` }]
          .concat(info.racks.map(r => ({ key: String(r), label: `第 ${r} 局` })));
        for (const tab of tabs) {
          const btn = el('button', 't-rack-tab', tab.label);
          btn.type = 'button';
          btn.role = 'tab';
          const isSelected = String(selectedRack) === tab.key;
          btn.setAttribute('aria-selected', String(isSelected));
          btn.onclick = () => options.onSelectRack?.(tab.key === 'all' ? 'all' : Number(tab.key));
          racksBar.append(btn);
        }
      } else {
        racksBar.hidden = true;
      }
    }

    poster.replaceChildren();
    poster.hidden = false;

    const header = el('header', 'poster-header');
    const kicker = el('div', 'poster-kicker');
    kicker.append(el('span', '', 'THE GREEN ROOM · 桌边实录'), el('span', '', info.dateText || ''));
    header.append(kicker);

    const matchup = el('div', 'poster-matchup');
    const buildPlayer = seat => {
      const actor = info.players[seat];
      const won = info.winnerSeat === seat;
      const box = el('div', 'poster-player' + (won ? ' is-winner' : ''));
      const avatarWrap = el('div', 'poster-avatar-wrap');
      if (won) avatarWrap.append(crownSvg('poster-crown'));
      const img = el('img', 'poster-avatar');
      img.src = avatarFor(actor);
      img.alt = info.names[actor] || actor;
      avatarWrap.append(img);
      box.append(avatarWrap, el('strong', 'poster-player-name', info.names[actor] || actor));
      if (info.groups[seat]) box.append(el('span', 'poster-group-pill', info.groups[seat]));
      return box;
    };

    const scoreBlock = el('div', 'poster-score-block');
    scoreBlock.append(
      el('div', 'poster-score', `${info.score[0]} : ${info.score[1]}`),
      el('span', 'poster-format-pill', info.formatLabel),
    );
    matchup.append(buildPlayer(0), scoreBlock, buildPlayer(1));
    header.append(matchup);

    const outcome = el('div', 'poster-outcome');
    if (info.winnerSeat === 0 || info.winnerSeat === 1) outcome.append('♛ ');
    outcome.append(info.outcomeText);
    header.append(outcome);

    const hasPots = info.pottedBalls[0].length > 0 || info.pottedBalls[1].length > 0;
    if (hasPots) {
      const potsRow = el('div', 'poster-pots');
      for (let seat = 0; seat < 2; seat++) {
        const ul = el('ol', 'poster-pot-side' + (seat === 1 ? ' is-right' : ''));
        ul.setAttribute('aria-label', `${info.names[info.players[seat]] || ''}进球`);
        for (const id of info.pottedBalls[seat]) {
          ul.append(buildBallNode(id, `${id}号球`));
        }
        potsRow.append(ul);
      }
      header.append(potsRow);
    }
    poster.append(header);

    const dialogue = el('section', 'poster-dialogue');
    dialogue.setAttribute('aria-label', '完整桌边对话');
    dialogue.append(el('div', 'poster-divider', `桌边对话 · 共 ${shownMessages.length} 条`));

    if (!shownMessages.length) {
      dialogue.append(el('p', 'poster-empty', '这一局还没有桌边聊天记录。'));
    } else {
      let lastRack = null;
      for (const msg of shownMessages) {
        if (multiRack && selectedRack === 'all' && Number.isFinite(Number(msg.rack)) && msg.rack !== lastRack) {
          lastRack = msg.rack;
          dialogue.append(el('div', 'poster-rack-sep', `第 ${msg.rack} 局`));
        }
        const layout = speakerLayout(msg.sender, game);
        const row = el('div', `t-msg tone-${layout.tone}${layout.isRight ? ' is-right' : ''}`);
        const avatar = el('img', 't-avatar');
        avatar.src = avatarFor(msg.sender);
        avatar.alt = info.names[msg.sender] || msg.sender;

        const body = el('div', 't-body');
        const meta = el('div', 't-meta');
        meta.append(el('span', 't-name', info.names[msg.sender] || msg.sender));
        if (layout.role) meta.append(el('span', 't-role', layout.role));
        const stamp = formatMessageStamp(msg, multiRack && selectedRack !== 'all');
        if (stamp) meta.append(el('span', 't-stamp', stamp));

        const bubble = el('div', 't-bubble', msg.text || '');
        body.append(meta, bubble);
        row.append(avatar, body);
        dialogue.append(row);
      }
    }
    poster.append(dialogue);

    const footer = el('footer', 'poster-footer');
    footer.append(
      el('span', '', '小家台球室 · THE GREEN ROOM'),
      el('span', 'poster-footer-emblem', '8'),
      el('span', '', info.dateText || '桌边长图实录'),
    );
    poster.append(footer);
    return { theme, count: shownMessages.length };
  }

  function loadImage(src) {
    return new Promise(resolve => {
      const img = new Image();
      img.crossOrigin = 'anonymous';
      img.onload = () => resolve(img);
      img.onerror = () => resolve(null);
      img.src = src;
    });
  }

  function drawRoundedRect(ctx, x, y, w, h, radii) {
    const [tl, tr, br, bl] = Array.isArray(radii) ? radii : [radii, radii, radii, radii];
    ctx.beginPath();
    ctx.moveTo(x + tl, y);
    ctx.lineTo(x + w - tr, y);
    ctx.quadraticCurveTo(x + w, y, x + w, y + tr);
    ctx.lineTo(x + w, y + h - br);
    ctx.quadraticCurveTo(x + w, y + h, x + w - br, y + h);
    ctx.lineTo(x + bl, y + h);
    ctx.quadraticCurveTo(x, y + h, x, y + h - bl);
    ctx.lineTo(x, y + tl);
    ctx.quadraticCurveTo(x, y, x + tl, y);
    ctx.closePath();
  }

  function drawCircleImage(ctx, img, cx, cy, r, ringColor, fallbackText) {
    ctx.save();
    ctx.beginPath();
    ctx.arc(cx, cy, r, 0, Math.PI * 2);
    ctx.closePath();
    ctx.save();
    ctx.clip();
    if (img && img.naturalWidth > 0) {
      ctx.drawImage(img, cx - r, cy - r, r * 2, r * 2);
    } else {
      ctx.fillStyle = '#264234';
      ctx.fillRect(cx - r, cy - r, r * 2, r * 2);
      ctx.fillStyle = '#f3e2b7';
      ctx.font = `600 ${Math.round(r * 0.9)}px "Microsoft YaHei UI", sans-serif`;
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText((fallbackText || '?').slice(0, 1), cx, cy + 1);
    }
    ctx.restore();
    ctx.strokeStyle = ringColor;
    ctx.lineWidth = 2.5;
    ctx.beginPath();
    ctx.arc(cx, cy, r, 0, Math.PI * 2);
    ctx.stroke();
    ctx.restore();
  }

  function drawCrown(ctx, cx, y) {
    ctx.save();
    ctx.translate(cx - 14, y);
    ctx.fillStyle = '#f3d27d';
    ctx.strokeStyle = '#f3d27d';
    ctx.lineWidth = 1.6;
    ctx.lineJoin = 'round';
    ctx.beginPath();
    ctx.moveTo(3, 15);
    ctx.lineTo(1, 4);
    ctx.lineTo(8.5, 9);
    ctx.lineTo(14, 1);
    ctx.lineTo(19.5, 9);
    ctx.lineTo(27, 4);
    ctx.lineTo(25, 15);
    ctx.closePath();
    ctx.fill();
    ctx.stroke();
    ctx.beginPath();
    ctx.moveTo(4, 18.5);
    ctx.lineTo(24, 18.5);
    ctx.stroke();
    ctx.restore();
  }

  function drawMiniBall(ctx, id, cx, cy, r = 10) {
    const color = ballColor(id);
    ctx.save();
    ctx.beginPath();
    ctx.arc(cx, cy, r, 0, Math.PI * 2);
    ctx.clip();
    if (id > 8) {
      ctx.fillStyle = '#f2ebd7';
      ctx.fillRect(cx - r, cy - r, r * 2, r * 2);
      ctx.fillStyle = color;
      ctx.fillRect(cx - r, cy - r * 0.54, r * 2, r * 1.08);
    } else {
      ctx.fillStyle = color;
      ctx.fillRect(cx - r, cy - r, r * 2, r * 2);
    }
    ctx.restore();
    ctx.strokeStyle = 'rgba(240, 232, 206, 0.35)';
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.arc(cx, cy, r, 0, Math.PI * 2);
    ctx.stroke();
    ctx.fillStyle = '#f4f0e3';
    ctx.beginPath();
    ctx.arc(cx, cy, r * 0.58, 0, Math.PI * 2);
    ctx.fill();
    ctx.fillStyle = '#17251b';
    ctx.font = `700 ${Math.round(r * 0.9)}px "Segoe UI", sans-serif`;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText(String(id), cx, cy + 0.5);
  }

  function findImageSaver() {
    for (const frame of [window, window.parent, window.top]) {
      try {
        if (typeof frame?.AionImageSaver?.save === 'function') return frame.AionImageSaver;
      } catch (_) {}
    }
    return null;
  }

  async function exportLongImage(game, options = {}) {
    const themeKey = options.theme === 'cream' ? 'cream' : 'emerald';
    const palette = THEMES[themeKey];
    const selectedRack = options.selectedRack ?? 'all';
    const info = summarizeMatch(game);
    const allMessages = Array.isArray(game?.messages) ? game.messages : [];
    const shownMessages = filterMessages(allMessages, selectedRack);
    const multiRack = info.racks.length > 1;

    const actors = new Set([...info.players, ...shownMessages.map(m => m.sender)]);
    const avatarEntries = await Promise.all(
      Array.from(actors).map(async actor => [actor, await loadImage(avatarFor(actor))]),
    );
    const avatars = Object.fromEntries(avatarEntries);

    const W = 750;
    const outerPad = 24;
    const cardX = outerPad;
    const cardW = W - outerPad * 2;
    const contentPad = 26;
    const msgFont = '400 22px "Microsoft YaHei UI", "PingFang SC", "Segoe UI", sans-serif';
    const metaFont = '600 17px "Microsoft YaHei UI", "PingFang SC", "Segoe UI", sans-serif';
    const lineHeight = 36;
    const avatarR = 24;
    const bubblePadX = 20;
    const bubblePadY = 15;
    const maxBubbleW = cardW - contentPad * 2 - avatarR * 2 - 16;

    const measureCanvas = document.createElement('canvas');
    const mctx = measureCanvas.getContext('2d');
    mctx.font = msgFont;

    const hasPots = info.pottedBalls[0].length > 0 || info.pottedBalls[1].length > 0;
    const potRows = hasPots
      ? Math.max(Math.ceil(info.pottedBalls[0].length / 10), Math.ceil(info.pottedBalls[1].length / 10), 1)
      : 0;
    const potsHeight = hasPots ? 18 + potRows * 26 : 0;

    mctx.font = '500 17px "Microsoft YaHei UI", sans-serif';
    const outcomeLines = wrapTextLines(
      (info.winnerSeat === 0 || info.winnerSeat === 1 ? '♛ ' : '') + info.outcomeText,
      cardW - 84,
      s => mctx.measureText(s).width,
    );
    const outcomeH = 18 + outcomeLines.length * 24;
    const headerH = 236 + outcomeH + potsHeight;

    mctx.font = msgFont;
    const items = [];
    let dialogueH = 74; // top padding + divider
    if (!shownMessages.length) {
      items.push({ kind: 'empty', h: 64 });
      dialogueH += 64;
    } else {
      let lastRack = null;
      for (const msg of shownMessages) {
        if (multiRack && selectedRack === 'all' && Number.isFinite(Number(msg.rack)) && msg.rack !== lastRack) {
          lastRack = msg.rack;
          items.push({ kind: 'rack', label: `第 ${msg.rack} 局`, h: 46 });
          dialogueH += 46;
        }
        const layout = speakerLayout(msg.sender, game);
        const lines = wrapTextLines(msg.text || '', maxBubbleW - bubblePadX * 2, s => mctx.measureText(s).width);
        let maxLineW = 120;
        for (const l of lines) maxLineW = Math.max(maxLineW, mctx.measureText(l).width);
        mctx.font = metaFont;
        const nameText = info.names[msg.sender] || msg.sender;
        const stampText = formatMessageStamp(msg, multiRack && selectedRack !== 'all');
        const metaW = mctx.measureText(nameText + (layout.role ? `  ${layout.role}` : '') + (stampText ? `  ${stampText}` : '')).width;
        mctx.font = msgFont;

        const bubbleW = Math.min(maxBubbleW, Math.max(Math.ceil(maxLineW) + bubblePadX * 2, Math.min(maxBubbleW, Math.ceil(metaW) + 8)));
        const bubbleH = Math.max(52, lines.length * lineHeight + bubblePadY * 2);
        const blockH = 26 + bubbleH;
        items.push({ kind: 'msg', msg, layout, lines, bubbleW, bubbleH, nameText, stampText, h: blockH });
        dialogueH += blockH + 20;
      }
      dialogueH += 12;
    }

    const footerH = 74;
    const cardH = headerH + dialogueH + footerH;
    const totalH = outerPad * 2 + cardH;
    const dpr = computeExportScale(totalH, 2, 14000);

    const canvas = document.createElement('canvas');
    canvas.width = Math.round(W * dpr);
    canvas.height = Math.round(totalH * dpr);
    const ctx = canvas.getContext('2d');
    ctx.scale(dpr, dpr);

    // Page backdrop
    ctx.fillStyle = palette.pageBg;
    ctx.fillRect(0, 0, W, totalH);

    // Poster card shell
    const cardGrad = ctx.createLinearGradient(0, outerPad, 0, outerPad + cardH);
    cardGrad.addColorStop(0, palette.posterTop);
    cardGrad.addColorStop(1, palette.posterBottom);
    drawRoundedRect(ctx, cardX, outerPad, cardW, cardH, 24);
    ctx.fillStyle = cardGrad;
    ctx.fill();
    ctx.strokeStyle = palette.posterBorder;
    ctx.lineWidth = 1.5;
    ctx.stroke();

    // Header banner
    ctx.save();
    drawRoundedRect(ctx, cardX, outerPad, cardW, headerH, [24, 24, 0, 0]);
    ctx.clip();
    const hGrad = ctx.createLinearGradient(cardX, outerPad, cardX + cardW, outerPad + headerH);
    hGrad.addColorStop(0, palette.headerTop);
    hGrad.addColorStop(1, palette.headerBottom);
    ctx.fillStyle = hGrad;
    ctx.fillRect(cardX, outerPad, cardW, headerH);
    ctx.restore();

    ctx.strokeStyle = palette.headerBorder;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(cardX, outerPad + headerH);
    ctx.lineTo(cardX + cardW, outerPad + headerH);
    ctx.stroke();

    // Inner double-hairline frame
    drawRoundedRect(ctx, cardX + 10, outerPad + 10, cardW - 20, cardH - 20, 17);
    ctx.strokeStyle = palette.posterInner;
    ctx.lineWidth = 1;
    ctx.stroke();

    // Header kicker & date
    ctx.fillStyle = '#d8bf84';
    ctx.font = '600 13px Georgia, "Microsoft YaHei UI", serif';
    ctx.textAlign = 'left';
    ctx.textBaseline = 'middle';
    ctx.fillText('THE GREEN ROOM · 桌边实录', cardX + 28, outerPad + 34);
    if (info.dateText) {
      ctx.fillStyle = '#b4c8b4';
      ctx.font = '400 13px "Microsoft YaHei UI", sans-serif';
      ctx.textAlign = 'right';
      ctx.fillText(info.dateText, cardX + cardW - 28, outerPad + 34);
    }

    // Matchup players + score
    const centerX = W / 2;
    const leftX = cardX + cardW * 0.23;
    const rightX = cardX + cardW * 0.77;
    const avatarY = outerPad + 108;
    const pRadius = 36;

    for (const [seat, px] of [[0, leftX], [1, rightX]]) {
      const actor = info.players[seat];
      const won = info.winnerSeat === seat;
      if (won) drawCrown(ctx, px, avatarY - pRadius - 24);
      drawCircleImage(ctx, avatars[actor], px, avatarY, pRadius, won ? '#f0d386' : 'rgba(226, 200, 138, 0.65)', info.names[actor]);
      ctx.fillStyle = '#f7ebd0';
      ctx.font = '600 20px "Microsoft YaHei UI", sans-serif';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'top';
      ctx.fillText(info.names[actor] || actor, px, avatarY + pRadius + 10);
      if (info.groups[seat]) {
        ctx.fillStyle = '#cfe0ce';
        ctx.font = '400 13px "Microsoft YaHei UI", sans-serif';
        ctx.fillText(info.groups[seat], px, avatarY + pRadius + 38);
      }
    }

    ctx.fillStyle = '#f7e4b8';
    ctx.font = '700 46px Georgia, serif';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText(`${info.score[0]} : ${info.score[1]}`, centerX, avatarY - 2);

    ctx.font = '500 14px "Microsoft YaHei UI", sans-serif';
    const formatW = Math.min(220, ctx.measureText(info.formatLabel).width + 26);
    drawRoundedRect(ctx, centerX - formatW / 2, avatarY + 30, formatW, 28, 14);
    ctx.fillStyle = 'rgba(243, 224, 182, 0.14)';
    ctx.fill();
    ctx.strokeStyle = 'rgba(243, 224, 182, 0.32)';
    ctx.lineWidth = 1;
    ctx.stroke();
    ctx.fillStyle = '#e6d19d';
    ctx.fillText(info.formatLabel, centerX, avatarY + 44);

    // Outcome pill
    const outcomeTop = outerPad + 206;
    const outcomeBoxW = Math.min(cardW - 56, Math.max(260, Math.max(...outcomeLines.map(l => {
      ctx.font = '500 17px "Microsoft YaHei UI", sans-serif';
      return ctx.measureText(l).width;
    })) + 40));
    drawRoundedRect(ctx, centerX - outcomeBoxW / 2, outcomeTop, outcomeBoxW, outcomeH, 16);
    ctx.fillStyle = 'rgba(11, 25, 18, 0.44)';
    ctx.fill();
    ctx.strokeStyle = 'rgba(226, 202, 142, 0.3)';
    ctx.lineWidth = 1;
    ctx.stroke();
    ctx.fillStyle = '#eedbb0';
    ctx.font = '500 17px "Microsoft YaHei UI", sans-serif';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    outcomeLines.forEach((line, idx) => {
      ctx.fillText(line, centerX, outcomeTop + 21 + idx * 24);
    });

    // Potted balls strip
    if (hasPots) {
      const potsY = outcomeTop + outcomeH + 14;
      ctx.strokeStyle = 'rgba(222, 198, 148, 0.16)';
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(cardX + 26, potsY);
      ctx.lineTo(cardX + cardW - 26, potsY);
      ctx.stroke();
      for (let seat = 0; seat < 2; seat++) {
        const list = info.pottedBalls[seat];
        list.forEach((ballId, idx) => {
          const col = idx % 10;
          const rowIdx = Math.floor(idx / 10);
          const bx = seat === 0
            ? cardX + 36 + col * 26
            : cardX + cardW - 36 - col * 26;
          const by = potsY + 20 + rowIdx * 26;
          drawMiniBall(ctx, ballId, bx, by, 10);
        });
      }
    }

    // Dialogue section
    let y = outerPad + headerH + 34;
    const divText = `桌边对话 · 共 ${shownMessages.length} 条`;
    ctx.font = '500 15px "Microsoft YaHei UI", sans-serif';
    const divW = ctx.measureText(divText).width;
    ctx.strokeStyle = palette.divider;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(cardX + contentPad, y);
    ctx.lineTo(centerX - divW / 2 - 14, y);
    ctx.moveTo(centerX + divW / 2 + 14, y);
    ctx.lineTo(cardX + cardW - contentPad, y);
    ctx.stroke();
    ctx.fillStyle = palette.muted;
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText(divText, centerX, y);
    y += 38;

    for (const item of items) {
      if (item.kind === 'empty') {
        ctx.fillStyle = palette.muted;
        ctx.font = '400 18px "Microsoft YaHei UI", sans-serif';
        ctx.textAlign = 'center';
        ctx.fillText('这一局还没有桌边聊天记录。', centerX, y + 24);
        y += item.h;
        continue;
      }
      if (item.kind === 'rack') {
        ctx.font = '500 14px "Microsoft YaHei UI", sans-serif';
        const rw = ctx.measureText(item.label).width + 26;
        drawRoundedRect(ctx, centerX - rw / 2, y, rw, 28, 14);
        ctx.strokeStyle = palette.divider;
        ctx.lineWidth = 1;
        ctx.stroke();
        ctx.fillStyle = palette.muted;
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.fillText(item.label, centerX, y + 14);
        y += item.h;
        continue;
      }

      const { msg, layout, lines, bubbleW, bubbleH, nameText, stampText } = item;
      const bTheme = palette.bubbles[layout.tone] || palette.bubbles.aion;
      const avCx = layout.isRight
        ? cardX + cardW - contentPad - avatarR
        : cardX + contentPad + avatarR;
      const avCy = y + avatarR + 4;
      drawCircleImage(ctx, avatars[msg.sender], avCx, avCy, avatarR, bTheme.ring, nameText);

      const contentEdge = layout.isRight
        ? avCx - avatarR - 14
        : avCx + avatarR + 14;

      // Meta row
      ctx.font = metaFont;
      ctx.textBaseline = 'top';
      let cursorX = contentEdge;
      if (layout.isRight) {
        ctx.textAlign = 'right';
        ctx.fillStyle = bTheme.name;
        ctx.fillText(nameText, cursorX, y + 2);
        cursorX -= ctx.measureText(nameText).width + 10;
        if (layout.role) {
          ctx.font = '500 13px "Microsoft YaHei UI", sans-serif';
          ctx.fillStyle = bTheme.name;
          ctx.fillText(layout.role, cursorX, y + 4);
          cursorX -= ctx.measureText(layout.role).width + 10;
        }
        if (stampText) {
          ctx.font = '400 14px "Microsoft YaHei UI", sans-serif';
          ctx.fillStyle = palette.muted;
          ctx.fillText(stampText, cursorX, y + 4);
        }
      } else {
        ctx.textAlign = 'left';
        ctx.fillStyle = bTheme.name;
        ctx.fillText(nameText, cursorX, y + 2);
        cursorX += ctx.measureText(nameText).width + 10;
        if (layout.role) {
          ctx.font = '500 13px "Microsoft YaHei UI", sans-serif';
          ctx.fillStyle = bTheme.name;
          ctx.fillText(layout.role, cursorX, y + 4);
          cursorX += ctx.measureText(layout.role).width + 10;
        }
        if (stampText) {
          ctx.font = '400 14px "Microsoft YaHei UI", sans-serif';
          ctx.fillStyle = palette.muted;
          ctx.fillText(stampText, cursorX, y + 4);
        }
      }

      // Bubble
      const bx = layout.isRight ? contentEdge - bubbleW : contentEdge;
      const by = y + 28;
      const radii = layout.isRight ? [20, 5, 20, 20] : [5, 20, 20, 20];
      drawRoundedRect(ctx, bx, by, bubbleW, bubbleH, radii);
      ctx.fillStyle = bTheme.bg;
      ctx.fill();
      ctx.strokeStyle = bTheme.border;
      ctx.lineWidth = 1.2;
      ctx.stroke();

      ctx.fillStyle = bTheme.text;
      ctx.font = msgFont;
      ctx.textAlign = 'left';
      ctx.textBaseline = 'top';
      lines.forEach((line, idx) => {
        ctx.fillText(line, bx + bubblePadX, by + bubblePadY + idx * lineHeight);
      });

      y += item.h + 20;
    }

    // Footer
    const footerTop = outerPad + cardH - footerH;
    ctx.strokeStyle = palette.divider;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(cardX, footerTop);
    ctx.lineTo(cardX + cardW, footerTop);
    ctx.stroke();

    const footerMidY = footerTop + footerH / 2;
    ctx.fillStyle = palette.muted;
    ctx.font = '400 14px "Microsoft YaHei UI", sans-serif';
    ctx.textAlign = 'left';
    ctx.textBaseline = 'middle';
    ctx.fillText('小家台球室 · THE GREEN ROOM', cardX + 28, footerMidY);
    if (info.dateText) {
      ctx.textAlign = 'right';
      ctx.fillText(info.dateText, cardX + cardW - 28, footerMidY);
    }
    ctx.strokeStyle = palette.divider;
    ctx.beginPath();
    ctx.arc(centerX, footerMidY, 14, 0, Math.PI * 2);
    ctx.stroke();
    ctx.fillStyle = palette.gold;
    ctx.font = '700 15px Georgia, serif';
    ctx.textAlign = 'center';
    ctx.fillText('8', centerX, footerMidY + 0.5);

    const slug = (info.dateText || '').replace(/[^0-9]/g, '').slice(0, 8) || 'match';
    const filename = `billiards-${slug}-${String(game?.id || 'room').slice(0, 6)}.png`;
    const saver = findImageSaver();
    if (saver) {
      const dataUrl = canvas.toDataURL('image/png');
      saver.save(dataUrl.split(',')[1], filename);
      return { mode: 'native', filename };
    }

    const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'));
    const link = document.createElement('a');
    if (blob) {
      const url = URL.createObjectURL(blob);
      link.href = url;
      link.download = filename;
      document.body.append(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 60000);
    } else {
      link.href = canvas.toDataURL('image/png');
      link.download = filename;
      document.body.append(link);
      link.click();
      link.remove();
    }
    return { mode: 'download', filename };
  }

  async function mount(sid, { from = '' } = {}) {
    const lobby = document.getElementById('lobby');
    const gameApp = document.getElementById('gameApp');
    const view = document.getElementById('transcriptView');
    const status = document.getElementById('transcriptStatus');
    const backBtn = document.getElementById('transcriptBack');
    const themeBtn = document.getElementById('transcriptThemeBtn');
    const exportBtn = document.getElementById('transcriptExportBtn');

    document.body.classList.remove('in-match');
    document.body.classList.add('in-transcript');
    if (lobby) lobby.hidden = true;
    if (gameApp) gameApp.hidden = true;
    if (view) view.hidden = false;

    let currentTheme = 'emerald';
    try {
      const saved = localStorage.getItem(THEME_STORAGE_KEY);
      if (saved === 'cream' || saved === 'emerald') currentTheme = saved;
    } catch (_) {}
    applyTheme(currentTheme);

    if (backBtn) {
      backBtn.textContent = from === 'game' ? '‹ 回到球桌' : from === 'history' ? '‹ 返回战绩' : '‹ 返回大厅';
      backBtn.onclick = () => {
        if (from === 'game') location.href = `/billiards?game=${encodeURIComponent(sid)}`;
        else if (from === 'history') location.href = '/billiards?history=1';
        else location.href = '/billiards';
      };
    }

    if (status) status.textContent = '正在读取完整桌边对话…';
    try {
      const response = await fetch(`/api/billiards/${encodeURIComponent(sid)}`, { cache: 'no-store' });
      const game = await response.json();
      if (!response.ok) throw Error(game.detail || game.error || '暂时找不到这场球局记录');
      if (status) status.textContent = '';

      let selectedRack = 'all';
      const redraw = () => renderPoster(game, {
        theme: currentTheme,
        selectedRack,
        onSelectRack: rack => { selectedRack = rack; redraw(); },
      });
      redraw();

      if (themeBtn) {
        themeBtn.onclick = () => {
          currentTheme = currentTheme === 'emerald' ? 'cream' : 'emerald';
          redraw();
        };
      }
      if (exportBtn) {
        exportBtn.onclick = async () => {
          exportBtn.disabled = true;
          const prevLabel = exportBtn.textContent;
          exportBtn.textContent = '生成中…';
          if (status) status.textContent = '正在绘制高清长图…';
          try {
            const res = await exportLongImage(game, { theme: currentTheme, selectedRack });
            if (status) {
              status.textContent = res.mode === 'native'
                ? '长图已保存到手机相册（Pictures/Aion）'
                : '高清长图已生成并开始下载';
            }
          } catch (err) {
            if (status) status.textContent = `长图生成失败：${err?.message || '请重试，或直接使用手机长截屏'}`;
          } finally {
            exportBtn.disabled = false;
            exportBtn.textContent = prevLabel;
          }
        };
      }
    } catch (err) {
      if (status) status.textContent = err?.message || '读取对局失败，请返回重试';
    }
  }

  return {
    avatarFor,
    ballColor,
    formatDate,
    formatClock,
    speakerLayout,
    formatMessageStamp,
    filterMessages,
    summarizeMatch,
    wrapTextLines,
    computeExportScale,
    renderPoster,
    exportLongImage,
    mount,
  };
});

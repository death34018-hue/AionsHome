(() => {
  'use strict';

  const AUTO_NEXT_KEY = 'aionshome.music-box.autoNext';
  let pieces = [];
  let actor = 'all';
  let actorChosen = false;
  let favoritesOnly = false;
  let autoNext = localStorage.getItem(AUTO_NEXT_KEY) === '1';
  let openedLinkedScore = false;

  const tabs = [...document.querySelectorAll('[data-actor]')];
  const favorites = document.getElementById('musicBoxFavorites');
  const autoNextBtn = document.getElementById('musicBoxAutoNext');
  const list = document.getElementById('musicBoxList');
  const notice = document.getElementById('musicBoxNotice');
  const empty = document.getElementById('musicBoxEmpty');
  const presetBanner = document.getElementById('musicBoxPresetBanner');
  const importPresetBtn = document.getElementById('musicBoxImportPreset');
  const selected = new URLSearchParams(location.search).get('piece');

  const importDialog = document.getElementById('importScoreDialog');
  const importBtn = document.getElementById('musicBoxImportBtn');
  const importClose = document.getElementById('importScoreClose');
  const importCancel = document.getElementById('importScoreCancel');
  const importForm = document.getElementById('importScoreForm');
  const importActor = document.getElementById('importScoreActor');
  const importInput = document.getElementById('importScoreInput');
  const importPreview = document.getElementById('importScorePreview');
  const importFillPreset = document.getElementById('importFillPreset');
  const importSubmit = document.getElementById('importScoreSubmit');

  function visiblePieces() {
    return pieces.filter(piece => (actor === 'all' || piece.actor === actor) && (!favoritesOnly || piece.favorite));
  }

  function updateAuthorLabels() {
    const names = CompositionCache.getAuthors?.() || {};
    const aionName = names.aion || pieces.find(p => p.actor === 'aion')?.actor_name || 'Aion';
    const connorName = names.connor || pieces.find(p => p.actor === 'connor')?.actor_name || '另一位 AI';
    const userName = names.user || pieces.find(p => p.actor === 'user')?.actor_name || '我';
    const optAion = importActor.querySelector('option[value="aion"]');
    const optConnor = importActor.querySelector('option[value="connor"]');
    const optUser = importActor.querySelector('option[value="user"]');
    if (optAion) optAion.textContent = aionName;
    if (optConnor) optConnor.textContent = connorName;
    if (optUser) optUser.textContent = userName;
    return {all: '全部', aion: aionName, connor: connorName};
  }

  function render() {
    if (!actorChosen && selected) {
      actor = pieces.find(piece => piece.id === selected)?.actor || 'all';
    }
    const labelMap = updateAuthorLabels();
    tabs.forEach(tab => {
      const role = tab.dataset.actor;
      const name = labelMap[role] || role;
      tab.textContent = name;
      tab.title = name;
      tab.tabIndex = role === actor ? 0 : -1;
      tab.setAttribute('aria-selected', String(role === actor));
    });
    document.getElementById('musicBoxPanel').setAttribute('aria-labelledby', 'tab-' + actor);

    const hasNocturnePreset = pieces.some(p => p.title === '月色私藏' && p.format === 'nocturne-v1');
    presetBanner.hidden = hasNocturnePreset || !window.MusicScorePresets?.NOCTURNE_PRESET;

    const visible = visiblePieces();
    const expanded = new Set([...list.querySelectorAll('.composition-visual[open]')].map(details => details.closest('.composition-card').dataset.compositionId));
    list.innerHTML = visible.map(piece => CompositionCards.render([{...piece, type: 'composition'}])).join('');
    document.getElementById('musicBoxCount').textContent = `${visible.length} 首`;
    empty.hidden = visible.length > 0;
    empty.querySelector('a').hidden = favoritesOnly || pieces.length > 0;
    if (favoritesOnly && !visible.length) {
      empty.querySelector('h2').textContent = '把喜欢的小曲留下来';
      empty.querySelector('p').textContent = '点作品右上角的爱心，就会出现在这里。';
    } else if (!visible.length) {
      empty.querySelector('h2').textContent = '等一首写给你的小曲';
      empty.querySelector('p').textContent = '在聊天里点一首曲子，或点击上方直接收录《月色私藏》/ 导入 JSON 乐谱。';
    }
    for (const card of list.querySelectorAll('.composition-card')) {
      const linked = !openedLinkedScore && card.dataset.compositionId === selected;
      if (linked || expanded.has(card.dataset.compositionId)) card.querySelector('.composition-visual').open = true;
      if (linked) openedLinkedScore = true;
    }
    autoNextBtn.setAttribute('aria-pressed', String(autoNext));
    CompositionCards.refresh();
  }

  async function saveScoreToLibrary(scoreObj, role) {
    const response = await fetch('/api/compositions', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({actor: role, score: scoreObj}),
    });
    if (!response.ok) {
      let msg = '保存失败，请检查乐谱格式';
      try {
        const err = await response.json();
        if (err.detail) msg = err.detail;
      } catch (_) {}
      throw new Error(msg);
    }
    const saved = await response.json();
    CompositionCache.rememberPiece(saved);
    pieces = [saved, ...pieces.filter(p => p.id !== saved.id)];
    return saved;
  }

  async function load() {
    const cached = CompositionCache.getCachedList();
    if (cached) {
      pieces = cached;
      notice.textContent = '';
      render();
    }
    try {
      pieces = await CompositionCache.loadList();
      notice.textContent = '';
      render();
    } catch (error) {
      notice.textContent = cached?.length ? '网络不太稳定，先听已缓存的小曲。' : error.message;
    }
  }

  tabs.forEach((tab, index) => {
    tab.onclick = () => {
      actor = tab.dataset.actor;
      actorChosen = true;
      render();
    };
    tab.onkeydown = event => {
      if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
      event.preventDefault();
      const target = event.key === 'Home' ? tabs[0] : event.key === 'End' ? tabs.at(-1) : tabs[(index + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length];
      target.focus();
      target.click();
    };
  });

  favorites.onclick = () => {
    favoritesOnly = !favoritesOnly;
    favorites.setAttribute('aria-pressed', String(favoritesOnly));
    favorites.querySelector('span').textContent = favoritesOnly ? '♥' : '♡';
    render();
  };

  autoNextBtn.onclick = () => {
    autoNext = !autoNext;
    localStorage.setItem(AUTO_NEXT_KEY, autoNext ? '1' : '0');
    autoNextBtn.setAttribute('aria-pressed', String(autoNext));
  };

  importPresetBtn.onclick = async () => {
    const preset = window.MusicScorePresets?.NOCTURNE_PRESET;
    if (!preset) return;
    importPresetBtn.disabled = true;
    importPresetBtn.textContent = '收录中…';
    try {
      const saved = await saveScoreToLibrary(preset, 'aion');
      actor = 'all';
      actorChosen = true;
      render();
      await CompositionCards.play(saved.id, true);
    } catch (error) {
      notice.textContent = error.message;
    } finally {
      importPresetBtn.disabled = false;
      importPresetBtn.textContent = '收录并试听';
    }
  };

  function refreshImportPreview() {
    const raw = importInput.value.trim();
    if (!raw) {
      importPreview.textContent = '支持自动展开伴奏织体与免费导出 WAV';
      importPreview.dataset.valid = '';
      return null;
    }
    const check = window.MusicScoreCompiler?.validateScore(raw);
    if (!check || !check.ok) {
      importPreview.textContent = check?.error || '乐谱 JSON 无法识别';
      importPreview.dataset.valid = 'false';
      return null;
    }
    const s = check.summary;
    const min = Math.floor(s.durationSec / 60);
    const sec = String(s.durationSec % 60).padStart(2, '0');
    importPreview.textContent = `✓ 《${s.title}》 · ${s.bpm} BPM · ${s.meter} · ${s.sectionCount} 段 / ${s.barCount} 小节 · 约 ${min}:${sec}`;
    importPreview.dataset.valid = 'true';
    return check.score;
  }

  importBtn.onclick = () => {
    refreshImportPreview();
    importDialog.showModal();
  };
  importClose.onclick = () => importDialog.close();
  importCancel.onclick = () => importDialog.close();
  importDialog.onclick = event => {
    if (event.target !== importDialog) return;
    const rect = importDialog.getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) importDialog.close();
  };
  importInput.addEventListener('input', refreshImportPreview);
  importFillPreset.onclick = () => {
    if (!window.MusicScorePresets?.NOCTURNE_PRESET) return;
    importInput.value = JSON.stringify(window.MusicScorePresets.NOCTURNE_PRESET, null, 2);
    refreshImportPreview();
  };
  importForm.onsubmit = async event => {
    event.preventDefault();
    const score = refreshImportPreview();
    if (!score) return;
    importSubmit.disabled = true;
    importSubmit.textContent = '保存中…';
    try {
      const saved = await saveScoreToLibrary(score, importActor.value);
      importDialog.close();
      importInput.value = '';
      actor = 'all';
      actorChosen = true;
      render();
      const card = list.querySelector(`.composition-card[data-composition-id="${CSS.escape(saved.id)}"]`);
      if (card) card.querySelector('.composition-visual').open = true;
      CompositionCards.refresh();
    } catch (error) {
      importPreview.textContent = error.message;
      importPreview.dataset.valid = 'false';
    } finally {
      importSubmit.disabled = false;
      importSubmit.textContent = '保存到音乐盒';
    }
  };

  const guide = document.getElementById('soundGuide');
  document.getElementById('musicBoxGuide').onclick = () => guide.showModal();
  guide.onclick = event => {
    if (event.target !== guide) return;
    const rect = guide.getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) guide.close();
  };
  document.getElementById('musicBoxBack').onclick = () => {
    if (typeof window.closeSubPage === 'function') window.closeSubPage();
    else if (window.parent !== window && typeof window.parent.closeSubPage === 'function') window.parent.closeSubPage();
    else location.href = '/';
  };

  document.addEventListener('composition-favorite-changed', event => {
    pieces = pieces.map(piece => piece.id === event.detail.piece.id ? event.detail.piece : piece);
    render();
  });
  document.addEventListener('composition-deleted', event => {
    pieces = pieces.filter(piece => piece.id !== event.detail.id);
    render();
  });
  document.addEventListener('composition-ended', event => {
    if (!autoNext) return;
    const visible = visiblePieces();
    if (!visible.length) return;
    const idx = visible.findIndex(p => p.id === event.detail?.id);
    const next = visible[(idx + 1) % visible.length];
    if (next) CompositionCards.play(next.id, true);
  });

  window.addEventListener('pageshow', load);
})();

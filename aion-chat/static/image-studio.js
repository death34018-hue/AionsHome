(() => {
  'use strict';

  const PREFS_KEY = 'aion_image_studio_prefs_v1';
  const MAX_REF_FILES = 16;
  const ASPECT_OPTIONS = [
    { value: '', label: '自动' },
    { value: '1:1', label: '1:1' },
    { value: '3:4', label: '3:4' },
    { value: '4:3', label: '4:3' },
    { value: '9:16', label: '9:16' },
    { value: '16:9', label: '16:9' },
  ];
  const PROVIDER_NAMES = {
    codex: 'Codex',
    grok: 'Grok',
    flowai: 'Flow AI',
    openai_api: '自定义 API',
    gemini: 'Gemini',
  };

  const state = {
    routes: [],
    flowaiPresets: [],
    openaiPresets: [],
    anchors: [],
    provider: '',
    flowModel: 'gpt_image2_5_flare',
    flowCustomMode: false,
    openaiPresetId: '',
    outputFormat: '',
    aspect: '',
    selectedAnchors: new Set(),
    uploadedRefs: [], // { uid, kind: 'upload'|'studio', file?, studioId?, thumbUrl, previewUrl?, name }
    jobs: [],
    dismissedJobIds: new Set(),
    items: [],
    totalItems: 0,
    submitting: false,
    pollTimer: null,
    tickTimer: null,
    sheetItemId: null,
    refSeq: 0,
  };

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function loadPrefs() {
    try {
      const saved = JSON.parse(localStorage.getItem(PREFS_KEY) || 'null');
      return saved && typeof saved === 'object' ? saved : {};
    } catch (_) {
      return {};
    }
  }

  function savePrefs() {
    try {
      localStorage.setItem(PREFS_KEY, JSON.stringify({
        provider: state.provider,
        flowModel: state.flowModel,
        openaiPresetId: state.openaiPresetId,
        aspect: state.aspect,
      }));
    } catch (_) {}
  }

  function activeRoute() {
    return state.routes.find(route => route.id === state.provider) || state.routes[0] || null;
  }

  function activeOpenaiPreset() {
    return state.openaiPresets.find(preset => preset.id === state.openaiPresetId) || state.openaiPresets[0] || null;
  }

  function activeRefLimit() {
    if (state.provider === 'flowai') {
      const preset = state.flowaiPresets.find(p => p.id === state.flowModel);
      return preset?.max_refs || MAX_REF_FILES;
    }
    return MAX_REF_FILES;
  }

  function selectedRefCount() {
    return state.selectedAnchors.size + state.uploadedRefs.length;
  }

  function renderRoutes() {
    const pills = $('routePills');
    pills.replaceChildren();
    state.routes.forEach(route => {
      const btn = el('button', 'studio-route-pill' + (route.id === state.provider ? ' active' : ''));
      btn.type = 'button';
      btn.setAttribute('role', 'radio');
      btn.setAttribute('aria-checked', String(route.id === state.provider));
      const dot = el('span', 'studio-route-dot' + (route.ready ? ' ready' : ''));
      btn.append(dot, el('span', '', route.name));
      btn.onclick = () => {
        state.provider = route.id;
        const activePresetGif = Boolean(activeOpenaiPreset()?.supports_gif ?? route.supports_gif);
        if (state.provider !== 'openai_api' || !activePresetGif) state.outputFormat = '';
        savePrefs();
        renderRoutes();
        renderRefCount();
      };
      pills.append(btn);
    });

    const route = activeRoute();
    const currentOpenaiPreset = state.provider === 'openai_api' ? activeOpenaiPreset() : null;
    const meta = $('routeMeta');
    meta.replaceChildren();
    if (route) {
      let text = `${route.name} · ${route.subtitle}`;
      if (!route.ready) {
        const warn = el('span', 'studio-warn', `${route.name} 暂未就绪`);
        const link = el('button', 'studio-link-btn', '去设置');
        link.type = 'button';
        link.onclick = openSettingsPage;
        meta.append(warn, link);
      } else {
        if (state.provider === 'flowai') {
          text = `Flow AI · ${state.flowModel || '未填模型'}`;
        } else if (state.provider === 'openai_api' && currentOpenaiPreset) {
          text = currentOpenaiPreset.name !== currentOpenaiPreset.model
            ? `自定义 API · ${currentOpenaiPreset.name} (${currentOpenaiPreset.model})`
            : `自定义 API · ${currentOpenaiPreset.name}`;
        }
        meta.append(el('span', '', text));
      }
    }

    const flowRow = $('flowModelRow');
    flowRow.hidden = state.provider !== 'flowai';
    if (!flowRow.hidden) {
      const flowPills = $('flowModelPills');
      flowPills.replaceChildren();
      state.flowaiPresets.forEach(preset => {
        const active = !state.flowCustomMode && state.flowModel === preset.id;
        const chip = el('button', 'studio-chip' + (active ? ' active' : ''), preset.name);
        chip.type = 'button';
        chip.onclick = () => {
          state.flowCustomMode = false;
          state.flowModel = preset.id;
          savePrefs();
          renderRoutes();
          renderRefCount();
        };
        flowPills.append(chip);
      });
      const customBtn = el('button', 'studio-chip' + (state.flowCustomMode ? ' active' : ''), '自定义 ID');
      customBtn.type = 'button';
      customBtn.onclick = () => {
        state.flowCustomMode = true;
        renderRoutes();
        $('flowCustomInput').focus();
      };
      flowPills.append(customBtn);

      const customInput = $('flowCustomInput');
      customInput.hidden = !state.flowCustomMode;
      if (state.flowCustomMode && customInput.value !== state.flowModel) {
        customInput.value = state.flowModel;
      }
    }

    const openaiRow = $('openaiPresetRow');
    openaiRow.hidden = state.provider !== 'openai_api' || state.openaiPresets.length === 0;
    if (!openaiRow.hidden) {
      const openaiPills = $('openaiPresetPills');
      openaiPills.replaceChildren();
      state.openaiPresets.forEach(preset => {
        const active = currentOpenaiPreset?.id === preset.id;
        const chip = el('button', 'studio-chip' + (active ? ' active' : ''), preset.name);
        chip.type = 'button';
        chip.title = preset.model || preset.name;
        chip.onclick = () => {
          state.openaiPresetId = preset.id;
          if (!preset.supports_gif) state.outputFormat = '';
          savePrefs();
          renderRoutes();
        };
        openaiPills.append(chip);
      });
    }

    const gifRow = $('gifFormatRow');
    const showGif = state.provider === 'openai_api' && Boolean(currentOpenaiPreset?.supports_gif ?? route?.supports_gif);
    gifRow.hidden = !showGif;
    if (!showGif) state.outputFormat = '';
    $('formatPills').querySelectorAll('[data-format]').forEach(btn => {
      btn.classList.toggle('active', btn.dataset.format === state.outputFormat);
    });
  }

  function renderAnchors() {
    const strip = $('anchorStrip');
    strip.replaceChildren();
    if (!state.anchors.length) {
      strip.append(el('div', 'studio-anchor-empty', '暂无人物锚点，点右上角「管理锚点」添加'));
      return;
    }
    state.anchors.forEach(anchor => {
      const selected = state.selectedAnchors.has(anchor.id);
      const chip = el(
        'button',
        'studio-anchor-chip' + (selected ? ' selected' : '') + (!anchor.has_image ? ' missing' : '')
      );
      chip.type = 'button';
      chip.setAttribute('aria-pressed', String(selected));
      const avatar = el('div', 'studio-anchor-avatar');
      if (anchor.has_image) {
        const img = document.createElement('img');
        img.src = anchor.image;
        img.alt = anchor.name;
        img.loading = 'lazy';
        avatar.append(img);
      } else {
        avatar.append(el('span', '', '无照'));
      }
      const check = el('span', 'studio-anchor-check', '✓');
      const name = el('span', 'studio-anchor-name', anchor.name);
      chip.append(avatar, check, name);
      chip.onclick = () => {
        if (!anchor.has_image) {
          showToast(`「${anchor.name}」还没有照片，先去上传锚点照片`);
          window.ImageAnchors?.open();
          return;
        }
        if (state.selectedAnchors.has(anchor.id)) {
          state.selectedAnchors.delete(anchor.id);
        } else {
          state.selectedAnchors.add(anchor.id);
        }
        renderAnchors();
        renderRefCount();
      };
      strip.append(chip);
    });
  }

  function renderUploadedRefs() {
    const container = $('refThumbs');
    container.replaceChildren();
    state.uploadedRefs.forEach(ref => {
      const box = el('div', 'studio-ref-thumb');
      const img = document.createElement('img');
      img.src = ref.previewUrl || ref.thumbUrl;
      img.alt = ref.name || '参考图';
      const remove = el('button', 'studio-ref-remove', '×');
      remove.type = 'button';
      remove.setAttribute('aria-label', '移除参考图');
      remove.onclick = () => removeRef(ref.uid);
      box.append(img, remove);
      container.append(box);
    });
    $('refPurposeWrap').hidden = state.uploadedRefs.length === 0;
  }

  function renderRefCount() {
    const count = selectedRefCount();
    const limit = activeRefLimit();
    const pill = $('refCountPill');
    if (count === 0) {
      pill.textContent = limit < MAX_REF_FILES ? `未选（最多 ${limit} 张）` : '未选';
      pill.classList.remove('over');
    } else {
      pill.textContent = limit < MAX_REF_FILES ? `已选 ${count} / ${limit}` : `已选 ${count} 张`;
      pill.classList.toggle('over', count > limit);
    }
  }

  function removeRef(uid) {
    const index = state.uploadedRefs.findIndex(r => r.uid === uid);
    if (index === -1) return;
    const [removed] = state.uploadedRefs.splice(index, 1);
    if (removed.previewUrl) URL.revokeObjectURL(removed.previewUrl);
    renderUploadedRefs();
    renderRefCount();
  }

  function addUploadFiles(fileList) {
    const files = Array.from(fileList || []).filter(Boolean);
    if (!files.length) return;
    for (const file of files) {
      if (selectedRefCount() >= MAX_REF_FILES) {
        showToast(`最多只能附带 ${MAX_REF_FILES} 张参考图`);
        break;
      }
      if (!/^image\/(jpeg|jpg|png|webp)$/i.test(file.type || '')) {
        showToast('参考图仅支持 JPG、PNG 或 WebP');
        continue;
      }
      state.refSeq += 1;
      state.uploadedRefs.push({
        uid: 'u_' + state.refSeq,
        kind: 'upload',
        file,
        previewUrl: URL.createObjectURL(file),
        name: file.name || '上传参考图',
      });
    }
    renderUploadedRefs();
    renderRefCount();
  }

  function addStudioReference(item) {
    if (!item) return;
    if (state.uploadedRefs.some(r => r.kind === 'studio' && r.studioId === item.id)) {
      showToast('这张图已经在参考图里了');
      return;
    }
    if (selectedRefCount() >= MAX_REF_FILES) {
      showToast(`最多只能附带 ${MAX_REF_FILES} 张参考图`);
      return;
    }
    state.refSeq += 1;
    state.uploadedRefs.push({
      uid: 's_' + state.refSeq,
      kind: 'studio',
      studioId: item.id,
      thumbUrl: item.thumbnail_url || item.url,
      name: '画图室作品',
    });
    renderUploadedRefs();
    renderRefCount();
    showToast('已加入参考图');
  }

  function renderAspects() {
    const strip = $('aspectPills');
    strip.replaceChildren();
    ASPECT_OPTIONS.forEach(opt => {
      const btn = el('button', 'studio-aspect-pill' + (state.aspect === opt.value ? ' active' : ''), opt.label);
      btn.type = 'button';
      btn.setAttribute('role', 'radio');
      btn.setAttribute('aria-checked', String(state.aspect === opt.value));
      btn.onclick = () => {
        state.aspect = opt.value;
        savePrefs();
        renderAspects();
      };
      strip.append(btn);
    });
  }

  function updateClearPromptBtn() {
    $('clearPromptBtn').hidden = !$('promptInput').value.trim();
  }

  function formatElapsed(createdAt) {
    const sec = Math.max(0, Math.floor(Date.now() / 1000 - Number(createdAt || 0)));
    return sec < 60 ? `${sec}s` : `${Math.floor(sec / 60)}m${sec % 60}s`;
  }

  function renderJobs() {
    const visible = state.jobs.filter(job =>
      job.status === 'running' || (job.status === 'error' && !state.dismissedJobIds.has(job.id))
    );
    const section = $('jobsSection');
    const list = $('jobsList');
    section.hidden = visible.length === 0;
    list.replaceChildren();
    visible.forEach(job => {
      const card = el('div', 'studio-job-card' + (job.status === 'error' ? ' error' : ''));
      const main = el('div', 'studio-job-main');
      const top = el('div', 'studio-job-top');
      const badgeLabel = job.preset_name || (job.provider === 'openai_api' ? job.model : '') || PROVIDER_NAMES[job.provider] || job.provider;
      top.append(el('span', 'studio-job-badge', badgeLabel));
      if (job.status === 'running') {
        top.append(el('span', 'studio-job-timer', `生图中 · 已等待 ${formatElapsed(job.created_at)}`));
      } else {
        top.append(el('span', 'studio-job-timer', '生成失败'));
      }
      main.append(top, el('div', 'studio-job-prompt', job.prompt));
      if (job.status === 'error' && job.error) {
        main.append(el('div', 'studio-job-error', job.error));
      }

      const actions = el('div', 'studio-job-actions');
      if (job.status === 'running') {
        const cancelBtn = el('button', 'studio-mini-btn', '取消');
        cancelBtn.type = 'button';
        cancelBtn.onclick = () => cancelJob(job.id);
        actions.append(cancelBtn);
      } else {
        const retryBtn = el('button', 'studio-mini-btn', '复用');
        retryBtn.type = 'button';
        retryBtn.onclick = () => applyPromptAndRoute(job);
        const dismissBtn = el('button', 'studio-mini-btn', '×');
        dismissBtn.type = 'button';
        dismissBtn.setAttribute('aria-label', '关闭失败提示');
        dismissBtn.onclick = () => {
          state.dismissedJobIds.add(job.id);
          renderJobs();
        };
        actions.append(retryBtn, dismissBtn);
      }

      card.append(main, actions);
      list.append(card);
    });
  }

  function renderHistory() {
    $('historyCount').textContent = state.totalItems > 0 ? `${state.totalItems} 张` : '';
    $('historyEmpty').hidden = state.items.length > 0;
    $('loadMoreBtn').hidden = state.items.length >= state.totalItems;

    const grid = $('historyGrid');
    grid.replaceChildren();
    const allUrls = state.items.map(item => item.url);

    state.items.forEach((item, index) => {
      const card = el('article', 'studio-item-card');
      const media = el('div', 'studio-item-media');
      const img = document.createElement('img');
      img.src = item.thumbnail_url || item.url;
      img.alt = item.prompt || '生成作品';
      img.loading = 'lazy';
      media.append(img);
      const badgeLabel = item.model || PROVIDER_NAMES[item.provider] || item.provider;
      if (badgeLabel) {
        media.append(el('span', 'studio-item-badge', badgeLabel));
      }
      media.onclick = () => {
        if (window.AionImageViewer) {
          window.AionImageViewer.open(allUrls, index);
        }
      };

      const foot = el('div', 'studio-item-foot');
      foot.append(el('div', 'studio-item-prompt', item.prompt));
      const btns = el('div', 'studio-item-btns');
      const reuseBtn = el('button', 'studio-item-btn', '复用');
      reuseBtn.type = 'button';
      reuseBtn.onclick = () => applyPromptAndRoute(item);
      const moreBtn = el('button', 'studio-item-btn', '···');
      moreBtn.type = 'button';
      moreBtn.setAttribute('aria-label', '更多操作');
      moreBtn.onclick = () => openItemSheet(item.id);
      btns.append(reuseBtn, moreBtn);
      foot.append(btns);

      card.append(media, foot);
      grid.append(card);
    });
  }

  function applyPromptAndRoute(source) {
    if (!source) return;
    $('promptInput').value = source.prompt || '';
    updateClearPromptBtn();
    if (source.provider && state.routes.some(r => r.id === source.provider)) {
      state.provider = source.provider;
      if (source.provider === 'flowai') {
        const modelId = source.flow_model || String(source.model || '').replace(/^flowai\//, '');
        if (modelId) {
          state.flowModel = modelId;
          state.flowCustomMode = !state.flowaiPresets.some(p => p.id === modelId);
        }
      } else if (source.provider === 'openai_api' && state.openaiPresets.length) {
        const matched = (source.openai_preset_id && state.openaiPresets.find(p => p.id === source.openai_preset_id))
          || (source.model && state.openaiPresets.find(p => p.model === source.model));
        if (matched) state.openaiPresetId = matched.id;
      }
      renderRoutes();
    }
    if (ASPECT_OPTIONS.some(o => o.value === (source.aspect || ''))) {
      state.aspect = source.aspect || '';
      renderAspects();
    }
    savePrefs();
    renderRefCount();
    $('studioMain').scrollTo({ top: 0, behavior: 'smooth' });
    showToast('已填入提示词与线路');
  }

  function openItemSheet(itemId) {
    const item = state.items.find(i => i.id === itemId);
    if (!item) return;
    state.sheetItemId = itemId;
    const when = item.created_at ? new Date(item.created_at * 1000).toLocaleString('zh-CN', {
      month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit'
    }) : '';
    const parts = [
      PROVIDER_NAMES[item.provider] || item.provider,
      item.model || '',
      item.width && item.height ? `${item.width}×${item.height}` : '',
      item.anchor_names?.length ? `锚点: ${item.anchor_names.join('、')}` : '',
      when,
    ].filter(Boolean);
    $('sheetMeta').textContent = parts.join(' · ');
    $('sheetPrompt').textContent = item.prompt || '';
    $('itemSheet').showModal();
  }

  function closeItemSheet() {
    const sheet = $('itemSheet');
    if (sheet.open) sheet.close();
  }

  function openSettingsPage() {
    const target = '/settings?return=' + encodeURIComponent('/image-studio');
    if (window.parent !== window && typeof window.parent.openSubPage === 'function') {
      window.parent.openSubPage(target);
    } else {
      window.location.href = target;
    }
  }

  function syncJobPolling() {
    const hasRunning = state.jobs.some(j => j.status === 'running');
    if (hasRunning && !state.pollTimer) {
      state.pollTimer = setInterval(refreshJobs, 2000);
    } else if (!hasRunning && state.pollTimer) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
    if (hasRunning && !state.tickTimer) {
      state.tickTimer = setInterval(renderJobs, 1000);
    } else if (!hasRunning && state.tickTimer) {
      clearInterval(state.tickTimer);
      state.tickTimer = null;
    }
  }

  async function refreshJobs() {
    try {
      const prevRunning = new Set(state.jobs.filter(j => j.status === 'running').map(j => j.id));
      const data = await api('GET', '/api/image-studio/jobs', null, { timeoutMs: 10000 });
      state.jobs = Array.isArray(data?.jobs) ? data.jobs : [];
      const justFinished = state.jobs.some(j => prevRunning.has(j.id) && j.status === 'done');
      renderJobs();
      syncJobPolling();
      if (justFinished) {
        await loadItems(false);
        showToast('图片生成完成');
      }
    } catch (_) {}
  }

  async function cancelJob(jobId) {
    try {
      await api('POST', `/api/image-studio/jobs/${encodeURIComponent(jobId)}/cancel`);
      await refreshJobs();
      showToast('已取消生图');
    } catch (err) {
      showToast(err.message || '取消失败');
    }
  }

  async function loadConfig() {
    const data = await api('GET', '/api/image-studio/config');
    state.routes = data.routes || [];
    state.flowaiPresets = data.flowai_presets || [];
    state.openaiPresets = data.openai_presets || [];
    state.anchors = data.anchors || [];
    state.jobs = data.jobs || [];

    const validIds = new Set(state.anchors.filter(a => a.has_image).map(a => a.id));
    state.selectedAnchors.forEach(id => {
      if (!validIds.has(id)) state.selectedAnchors.delete(id);
    });

    const prefs = loadPrefs();
    if (!state.provider) {
      if (prefs.provider && state.routes.some(r => r.id === prefs.provider)) {
        state.provider = prefs.provider;
      } else {
        state.provider = data.default_provider || state.routes[0]?.id || 'gemini';
      }
    }
    const savedFlow = prefs.flowModel || data.default_flow_model || 'gpt_image2_5_flare';
    if (!state.flowCustomMode) {
      state.flowModel = savedFlow;
      state.flowCustomMode = !state.flowaiPresets.some(p => p.id === savedFlow);
    }
    if (state.openaiPresets.length) {
      if (prefs.openaiPresetId && state.openaiPresets.some(p => p.id === prefs.openaiPresetId)) {
        state.openaiPresetId = prefs.openaiPresetId;
      } else if (data.default_openai_preset_id && state.openaiPresets.some(p => p.id === data.default_openai_preset_id)) {
        state.openaiPresetId = data.default_openai_preset_id;
      } else {
        state.openaiPresetId = state.openaiPresets[0].id;
      }
    } else {
      state.openaiPresetId = '';
    }
    if (prefs.aspect && ASPECT_OPTIONS.some(o => o.value === prefs.aspect)) {
      state.aspect = prefs.aspect;
    }

    renderRoutes();
    renderAnchors();
    renderUploadedRefs();
    renderRefCount();
    renderAspects();
    renderJobs();
    syncJobPolling();
  }

  async function loadItems(append = false) {
    const offset = append ? state.items.length : 0;
    const data = await api('GET', `/api/image-studio/items?offset=${offset}&limit=24`);
    const incoming = Array.isArray(data?.items) ? data.items : [];
    state.totalItems = Number(data?.total || 0);
    if (append) {
      const seen = new Set(state.items.map(i => i.id));
      incoming.forEach(item => {
        if (!seen.has(item.id)) state.items.push(item);
      });
    } else {
      state.items = incoming;
    }
    renderHistory();
  }

  async function submitGenerate() {
    if (state.submitting) return;
    const prompt = $('promptInput').value.trim();
    if (!prompt) {
      showToast('先输入画图提示词');
      $('promptInput').focus();
      return;
    }
    if (state.provider === 'flowai' && !state.flowModel.trim()) {
      showToast('请填写 Flow AI 模型 ID');
      $('flowCustomInput').focus();
      return;
    }
    const limit = activeRefLimit();
    if (selectedRefCount() > limit) {
      showToast(`当前线路最多支持 ${limit} 张参考图`);
      return;
    }

    const body = new FormData();
    body.append('prompt', prompt);
    body.append('provider', state.provider);
    body.append('flow_model', state.provider === 'flowai' ? state.flowModel.trim() : '');
    body.append('openai_preset_id', state.provider === 'openai_api' ? (activeOpenaiPreset()?.id || '') : '');
    body.append('aspect', state.aspect);
    body.append('output_format', state.outputFormat);
    body.append('anchor_ids', JSON.stringify([...state.selectedAnchors]));
    body.append(
      'studio_ref_ids',
      JSON.stringify(state.uploadedRefs.filter(r => r.kind === 'studio').map(r => r.studioId))
    );
    body.append('ref_purpose', $('refPurposeInput').value.trim());
    state.uploadedRefs
      .filter(r => r.kind === 'upload' && r.file)
      .forEach(ref => body.append('files', ref.file));

    state.submitting = true;
    const btn = $('generateBtn');
    btn.disabled = true;
    btn.textContent = '提交中…';
    try {
      const response = await fetch('/api/image-studio/generate', { method: 'POST', body });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok) {
        throw new Error(typeof payload.detail === 'string' ? payload.detail : `提交失败 (${response.status})`);
      }
      if (payload.job) {
        state.jobs = [payload.job, ...state.jobs.filter(j => j.id !== payload.job.id)];
        renderJobs();
        syncJobPolling();
      }
      showToast('已开始生图');
    } catch (err) {
      showToast(err.message || '提交生图失败');
    } finally {
      state.submitting = false;
      btn.disabled = false;
      btn.textContent = '开始生图';
    }
  }

  function bindEvents() {
    $('settingsBtn').onclick = openSettingsPage;
    $('manageAnchorsBtn').onclick = () => window.ImageAnchors?.open();
    $('clearPromptBtn').onclick = () => {
      $('promptInput').value = '';
      updateClearPromptBtn();
      $('promptInput').focus();
    };
    $('promptInput').addEventListener('input', updateClearPromptBtn);
    $('promptInput').addEventListener('keydown', event => {
      if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') {
        event.preventDefault();
        submitGenerate();
      }
    });
    $('flowCustomInput').addEventListener('input', event => {
      state.flowModel = event.target.value.trim();
      savePrefs();
      renderRefCount();
    });
    $('formatPills').addEventListener('click', event => {
      const btn = event.target.closest('[data-format]');
      if (!btn) return;
      state.outputFormat = btn.dataset.format || '';
      renderRoutes();
    });
    $('refFileInput').addEventListener('change', event => {
      addUploadFiles(event.target.files);
      event.target.value = '';
    });
    document.addEventListener('paste', event => {
      const items = event.clipboardData?.items;
      if (!items) return;
      const files = [];
      for (const item of items) {
        if (item.kind === 'file' && item.type.startsWith('image/')) {
          const file = item.getAsFile();
          if (file) files.push(file);
        }
      }
      if (files.length) addUploadFiles(files);
    });
    $('generateBtn').onclick = submitGenerate;
    $('loadMoreBtn').onclick = () => loadItems(true);

    $('sheetCloseBtn').onclick = closeItemSheet;
    $('itemSheet').addEventListener('click', event => {
      if (event.target === $('itemSheet')) closeItemSheet();
    });
    $('sheetReuseBtn').onclick = () => {
      const item = state.items.find(i => i.id === state.sheetItemId);
      closeItemSheet();
      applyPromptAndRoute(item);
    };
    $('sheetRefBtn').onclick = () => {
      const item = state.items.find(i => i.id === state.sheetItemId);
      closeItemSheet();
      addStudioReference(item);
    };
    $('sheetAlbumBtn').onclick = async () => {
      const itemId = state.sheetItemId;
      if (!itemId) return;
      try {
        await api('POST', `/api/image-studio/items/${encodeURIComponent(itemId)}/save-to-album`, { album_id: 'family' });
        closeItemSheet();
        showToast('已存入家庭相册');
      } catch (err) {
        showToast(err.message || '存入相册失败');
      }
    };
    $('sheetSaveBtn').onclick = async () => {
      const item = state.items.find(i => i.id === state.sheetItemId);
      if (!item) return;
      try {
        await window.AionImageViewer?.saveOriginal(item.url);
      } catch (err) {
        showToast(err.message || '保存图片失败');
      }
    };
    $('sheetDeleteBtn').onclick = async () => {
      const itemId = state.sheetItemId;
      if (!itemId) return;
      try {
        await api('DELETE', `/api/image-studio/items/${encodeURIComponent(itemId)}`);
        state.items = state.items.filter(i => i.id !== itemId);
        state.totalItems = Math.max(0, state.totalItems - 1);
        closeItemSheet();
        renderHistory();
        showToast('已删除');
      } catch (err) {
        showToast(err.message || '删除失败');
      }
    };

    window.addEventListener('aion-image-anchors-updated', () => {
      loadConfig().catch(() => {});
    });
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden) {
        refreshJobs();
      }
    });
  }

  document.addEventListener('DOMContentLoaded', async () => {
    bindEvents();
    updateClearPromptBtn();
    try {
      await Promise.all([loadConfig(), loadItems(false)]);
    } catch (err) {
      showToast(err.message || '加载画图室失败');
    }
  });
})();

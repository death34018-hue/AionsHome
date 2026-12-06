(() => {
  'use strict';
  const {request, esc} = window.KitchenCards;
  const $ = id => document.getElementById(id);
  const categories = {vegetable:['蔬菜菌菇','🥬'], protein:['肉蛋豆与海鲜','🥚'], staple:['主食杂粮','🌽'], dairy:['奶与奶制品','🥛'], fruit:['水果','🍎'], other:['其他食材','🫙']};
  const storages = {fridge:'冷藏', freezer:'冷冻', pantry:'常温'};
  const localDate = d => `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`;
  const today = () => localDate(new Date());
  let data = null, selectedDate = today(), storage = '', currentTab = 'today', menuView = '';
  let editing = null, generating = false, preferencesDirty = false, loadVersion = 0, toastTimer;
  let favorites = {categories: [], dishes: []}, selectedFavCategory = '', editingFavDish = null, favLoadVersion = 0, favLoaded = false;
  let submittingIntake = false, intakeAttempt = null, lastSelfWriteAt = 0;
  const SNAP_KITCHEN_KEY = 'aion_snapshot_kitchen_v1';
  const SNAP_FAVS_KEY = 'aion_snapshot_kitchen_favs_v1';
  const sharedKitchenStorage = {
    get(key) {
      try {
        const bridge = window.top?.AppSharedData || window.AppSharedData;
        const val = bridge?.get?.(key);
        if (val) return val;
      } catch (_) {}
      try { return localStorage.getItem(key) || ''; } catch (_) { return ''; }
    },
    put(key, value) {
      try { localStorage.setItem(key, value); } catch (_) {}
      try { (window.top?.AppSharedData || window.AppSharedData)?.put?.(key, value); } catch (_) {}
    },
  };
  function markSelfWrite() { lastSelfWriteAt = Date.now(); }
  function persistKitchenSnapshot() {
    if (!data) return;
    try { sharedKitchenStorage.put(SNAP_KITCHEN_KEY, JSON.stringify(data)); } catch (_) {}
  }
  function persistFavsSnapshot() {
    try { sharedKitchenStorage.put(SNAP_FAVS_KEY, JSON.stringify(favorites)); } catch (_) {}
  }
  function applyKitchenData(result) {
    data = result;
    $('pageError').hidden = true;
    $('aiEnabled').checked = data.enabled;
    if (data.names) {
      for (const option of $('planActor').options) option.textContent = data.names[option.value] || 'AI';
      window.KitchenCards.names = data.names;
    }
    renderWeek(); renderMenu(); renderStock(); renderPending(); renderPreferences();
  }
  try { intakeAttempt = JSON.parse(sessionStorage.getItem('kitchen_intake_attempt')); } catch {}
  if (intakeAttempt?.text) $('intakeText').value = intakeAttempt.text;

  function toast(text) {
    $('khToast').textContent = text;
    $('khToast').classList.add('is-visible');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => $('khToast').classList.remove('is-visible'), 2300);
  }
  function setTab(tab) {
    if (!['today','stock','favorites','preferences','pending'].includes(tab)) tab = 'today';
    currentTab = tab;
    const ids = {today:'panelToday', stock:'panelStock', favorites:'panelFavorites', preferences:'panelPreferences', pending:'panelPending'};
    document.querySelectorAll('[data-tab]').forEach(b => b.setAttribute('aria-selected', String(b.dataset.tab === tab)));
    for (const [key, id] of Object.entries(ids)) $(id).hidden = key !== tab;
    history.replaceState(null, '', location.pathname + '#' + tab);
    if (tab === 'favorites' && !favLoaded) loadFavorites();
  }
  function itemAmount(item) {
    const amount = String(item.amount ?? '少量');
    if (amount === '待估') return '余量待估';
    return amount + (item.unit && !amount.endsWith(item.unit) ? item.unit : '');
  }
  function icon(item) {
    if (item.icon) return item.icon;
    const special = [['黄瓜','🥒'],['西兰花','🥦'],['青椒','🫑'],['虾','🦐'],['鱼','🐟'],['鸡蛋','🥚'],['玉米','🌽'],['蘑菇','🍄'],['胡萝卜','🥕']];
    return special.find(([word]) => item.name.includes(word))?.[1] || (categories[item.category] || categories.other)[1];
  }
  function renderWeek() {
    const now = new Date();
    const days = Array.from({length:7}, (_, i) => { const d = new Date(now); d.setDate(now.getDate() - (6-i)); return d; });
    if (!days.some(d => localDate(d) === selectedDate)) selectedDate = today();
    $('weekStrip').innerHTML = days.map(d => {
      const key = localDate(d), active = key === selectedDate;
      const label = key === today() ? '今天' : ['周日','周一','周二','周三','周四','周五','周六'][d.getDay()];
      return `<button type="button" class="kh-day ${active ? 'is-selected' : ''} ${data.menus.some(m => m.date === key) ? 'has-menu' : ''}" data-date="${key}" aria-pressed="${active}" aria-label="${d.getMonth()+1}月${d.getDate()}日${label}"><span>${label}</span><strong>${d.getDate()}</strong></button>`;
    }).join('');
  }
  function renderMenu() {
    const isToday = selectedDate === today();
    $('selectedDateTitle').textContent = isToday ? '今天的餐桌' : `${Number(selectedDate.slice(5,7))}月${Number(selectedDate.slice(8))}日的餐桌`;
    const menu = data.menus.find(m => m.date === selectedDate);
    const latest = new Map();
    for (const candidate of data.proposals || []) {
      if (candidate.date === selectedDate && !latest.has(candidate.actor)) latest.set(candidate.actor,candidate);
    }
    const views = [
      ...(menu ? [{key:'selected', label:'已选', item:menu}] : []),
      ...[...latest.values()]
        .map(p => ({key:p.actor, label:data.names?.[p.actor] || 'AI', item:p})),
    ];
    const active = views.find(v => v.key === menuView) || views[0];
    menuView = active?.key || '';
    $('menuViews').innerHTML = views.map(v => `<button type="button" data-view="${esc(v.key)}" aria-pressed="${v === active}">${esc(v.label)}${v.key === 'selected' ? '' : '的提案'}</button>`).join('');
    const area = $('menuArea');
    const previous = area.querySelector('.kitchen-card');
    const open = new Set(previous && previous.dataset.kitchenMenu === active?.item.id
      ? [...previous.querySelectorAll('details[open]')].map(d => d.dataset.meal) : []);
    if (active) {
      area.innerHTML = `<div class="kitchen-card" data-kitchen-menu="${esc(active.item.id)}" data-kitchen-ready="true">${window.KitchenCards.menuHTML({...active.item,ai_enabled:data.enabled})}</div>`;
      area.querySelectorAll('details').forEach(d => { d.open = open.has(d.dataset.meal); });
    } else {
      area.innerHTML = `<p class="kh-table-empty">${isToday ? '今天还没有菜单' : '这天没有菜单'}</p>`;
    }
    $('planControls').hidden = !isToday;
    const hasStock = data.items.some(i => i.quantity === null || i.quantity > 0);
    $('planButton').disabled = !data.enabled || generating || !hasStock;
    $('planActor').disabled = generating || !data.enabled;
    $('planButton').textContent = generating ? '正在想菜单…' : '安排菜单';
    if (!generating) $('planStatus').textContent = !isToday ? '' : !data.enabled ? '打开厨房 AI 可安排菜单。' : !hasStock ? '先在冰箱清单记几样食材。' : '';
  }
  function renderStock() {
    const query = $('stockSearch').value.trim().toLowerCase();
    const list = data.items.filter(i => (!storage || i.storage === storage) && (!query || (i.name + i.note).toLowerCase().includes(query)));
    if (!list.length) {
      $('stockArea').innerHTML = `<p class="kh-table-empty">${data.items.length ? '没有匹配的食材' : '冰箱清单是空的'}</p>`;
      return;
    }
    $('stockArea').innerHTML = Object.entries(categories).map(([key, [label]]) => {
      const items = list.filter(i => i.category === key);
      if (!items.length) return '';
      return `<section class="kh-stock-group"><h3 class="kh-group-title">${label}<span>${items.length} 样</span></h3><div class="kh-item-grid">${items.map(i => `<button type="button" class="kh-item ${i.quantity === 0 ? 'is-empty' : ''}" data-edit-item="${esc(i.id)}" aria-label="修改${esc(i.name)}，剩余${esc(itemAmount(i))}"><span class="kh-item-emoji" aria-hidden="true">${esc(icon(i))}</span><span class="kh-item-body"><span class="kh-item-name">${esc(i.name)}</span><span class="kh-item-meta">${storages[i.storage] || '冷藏'}${i.uncertain ? ' · 待确认' : i.soon ? ' · 想尽快吃' : ''}</span></span><span class="kh-item-amount">${i.quantity === 0 ? '用完啦' : esc(itemAmount(i))}</span></button>`).join('')}</div></section>`;
    }).join('');
  }
  function renderPending() {
    renderIntakeControls();
    $('pendingDot').hidden = !data.pending.length;
    $('pendingCount').textContent = data.pending.length || '';
    if (!data.pending.length) {
      $('pendingArea').innerHTML = '<p class="kh-table-empty">没有待确认的记录</p>';
    } else $('pendingArea').innerHTML = data.pending.map(p => {
      const change = JSON.parse(p.payload || '{}');
      const action = ['add','set','empty'].includes(change.op) ? (change.op === 'add' ? 'add' : 'set') : 'consume';
      const candidates = data.items.filter(i => i.name === p.name);
      const matches = candidates.filter(i => (!change.storage || i.storage === change.storage) && (!change.unit || i.unit === change.unit));
      const item = matches.length === 1 ? matches[0] : candidates.length === 1 ? candidates[0] : null;
      const unit = change.unit || item?.unit || '';
      const options = data.items.map(i => `<option value="${esc(i.id)}" ${i.id === item?.id ? 'selected' : ''}>${esc(i.name)} · ${esc(storages[i.storage] || '')} · ${esc(itemAmount(i))}</option>`).join('');
      const description = p.description === '食材或用量不够明确，请确认当前余量' ? '请确认这次的数量' : p.description;
      return `<article class="kh-pending-card"><h3>${esc(p.name)}</h3><p>${esc(description)}</p>
        <form class="kh-pending-form" data-pending-id="${esc(p.id)}">
          <label>对应食材<select name="item_id"><option value="">手填食材</option>${options}</select></label>
          <label>这次变动<select name="action">${[['consume','用掉'],['add','新增'],['set','校正余量']].map(([k,l]) => `<option value="${k}" ${k === action ? 'selected' : ''}>${l}</option>`).join('')}</select></label>
          <label class="kh-span-two" ${item ? 'hidden' : ''}>食材名称<input name="name" ${item ? 'disabled' : 'required'} value="${esc(p.name === '这次用餐' ? '' : p.name)}"></label>
          <label>数量<input required name="amount" placeholder="如 2、半" value="${esc(change.op === 'empty' ? 0 : change.amount ?? '')}"></label>
          <label>单位<input name="unit" placeholder="节、袋…" value="${esc(unit)}"></label>
          <div class="kh-pending-actions"><button class="kh-primary" type="submit">记下这笔</button><button type="button" class="kh-pending-ignore" data-ignore-pending="${esc(p.id)}">忽略</button></div>
        </form></article>`;
    }).join('');
    if (data.errors.length) $('pendingArea').insertAdjacentHTML('beforeend', '<p class="kh-section-note">最近有食材记录没能完成，请顺手核对一下冰箱清单。</p>');
  }
  function renderPreferences() {
    if (preferencesDirty) return;
    const form = $('preferencesForm');
    for (const [key,value] of Object.entries(data.preferences)) {
      const field = form.elements.namedItem(key);
      if (!field) continue;
      if (field.type === 'checkbox') field.checked = Boolean(value); else field.value = value;
    }
  }
  function renderFavorites() {
    const cats = favorites.categories || [];
    if (selectedFavCategory && !cats.some(c => c.id === selectedFavCategory)) selectedFavCategory = '';
    const catMap = new Map(cats.map(c => [c.id, c.name]));
    $('favCategoryTabs').innerHTML = [
      `<button type="button" role="tab" data-fav-cat="" aria-selected="${selectedFavCategory === ''}">全部</button>`,
      ...cats.map(c => `<button type="button" role="tab" data-fav-cat="${esc(c.id)}" aria-selected="${selectedFavCategory === c.id}">${esc(c.name)}</button>`),
      '<button type="button" class="kh-fav-cat-add" data-add-fav-cat>＋ 分类</button>',
    ].join('');

    const area = $('favDishArea');
    const openIds = new Set([...area.querySelectorAll('.kh-fav-card[open]')].map(el => el.dataset.favDishId));
    const query = $('favSearch').value.trim().toLowerCase();
    const allDishes = favorites.dishes || [];
    const list = allDishes.filter(d => {
      if (selectedFavCategory && d.category_id !== selectedFavCategory) return false;
      if (!query) return true;
      return (d.name + '\n' + (d.description || '')).toLowerCase().includes(query);
    });
    if (!list.length) {
      const emptyText = !allDishes.length ? '还没记下爱吃的菜，点右上角记一道吧'
        : query ? '没有找到匹配的菜' : '这个分类里还没有菜';
      area.innerHTML = `<p class="kh-table-empty">${emptyText}</p>`;
      return;
    }
    area.innerHTML = `<div class="kh-fav-list">${list.map(d => {
      const catName = d.category_id ? catMap.get(d.category_id) : '';
      const desc = (d.description || '').trim();
      return `<details class="kh-fav-card" data-fav-dish-id="${esc(d.id)}"${openIds.has(d.id) ? ' open' : ''}>`
        + `<summary><span class="kh-fav-name">${esc(d.name)}</span><span class="kh-fav-chevron" aria-hidden="true">⌄</span></summary>`
        + `<div class="kh-fav-body"><p class="kh-fav-desc${desc ? '' : ' is-empty'}">${desc ? esc(desc) : '还没写说明'}</p>`
        + `<div class="kh-fav-foot">${catName ? `<span class="kh-fav-badge">${esc(catName)}</span>` : ''}`
        + `<button type="button" class="kh-outline kh-fav-edit" data-edit-fav-dish="${esc(d.id)}">编辑</button></div></div>`
        + '</details>';
    }).join('')}</div>`;
  }
  function renderFavCategoryManager() {
    const cats = favorites.categories || [];
    $('favCategoryList').innerHTML = cats.length
      ? cats.map(c => `<form class="kh-fav-cat-row" data-rename-fav-cat="${esc(c.id)}"><input name="name" required maxlength="24" value="${esc(c.name)}" aria-label="分类名称"><button type="submit" class="kh-outline">改名</button><button type="button" class="kh-fav-cat-del" data-delete-fav-cat="${esc(c.id)}">删除</button></form>`).join('')
      : '<p class="kh-table-empty">还没有自定义分类</p>';
  }
  async function loadFavorites() {
    const version = ++favLoadVersion;
    try {
      const result = await request('/favorites');
      if (version !== favLoadVersion) return;
      favLoaded = true;
      favorites = {categories: result.categories || [], dishes: result.dishes || []};
      persistFavsSnapshot();
      renderFavorites();
      if ($('favCategoryDialog').open) renderFavCategoryManager();
    } catch (error) {
      if (currentTab === 'favorites') toast(error.message);
    }
  }
  async function refresh({ silent = false } = {}) {
    const version = ++loadVersion;
    try {
      const result = await request('');
      if (version !== loadVersion) return;
      applyKitchenData(result);
      persistKitchenSnapshot();
    } catch (error) {
      if (!data && !silent) {
        $('pageError').textContent = error.message + '，稍后可以刷新再试。'; $('pageError').hidden = false;
      } else if (!silent) {
        toast(error.message);
      }
    } finally { $('loadingState').hidden = true; }
  }
  function openItem(item = null) {
    editing = item;
    const form = $('itemForm'); form.reset();
    for (const key of ['id','name','amount','unit','category','storage','note','icon']) {
      const field = form.elements.namedItem(key);
      field.value = item?.[key] ?? ({category:'vegetable',storage:'fridge'}[key] || '');
    }
    form.elements.namedItem('soon').checked = Boolean(item?.soon);
    $('iconPicker').open = false;
    renderIconChoices();
    $('itemDialogTitle').textContent = item ? '更新这份食材' : '记一样食材';
    $('itemError').textContent = '';
    $('deleteItemButton').hidden = !item;
    form.querySelector('[type="submit"]').textContent = item ? '保存现在的余量' : '放进冰箱清单';
    $('itemDialog').showModal();
  }
  function openFavDishDialog(dish = null) {
    editingFavDish = dish;
    const form = $('favDishForm');
    form.reset();
    const select = form.elements.namedItem('category_id');
    select.innerHTML = '<option value="">不分类</option>'
      + (favorites.categories || []).map(c => `<option value="${esc(c.id)}">${esc(c.name)}</option>`).join('');
    form.elements.namedItem('id').value = dish?.id || '';
    form.elements.namedItem('name').value = dish?.name || '';
    form.elements.namedItem('description').value = dish?.description || '';
    const initialCat = dish ? (dish.category_id || '') : selectedFavCategory;
    select.value = (favorites.categories || []).some(c => c.id === initialCat) ? initialCat : '';
    $('favDishDialogTitle').textContent = dish ? '编辑这道菜' : '记一道菜';
    $('favDishError').textContent = '';
    $('deleteFavDishButton').hidden = !dish;
    $('favDishDialog').showModal();
  }
  function openFavCategoryDialog({focusInput = false} = {}) {
    $('favCategoryAddForm').reset();
    $('favCategoryError').textContent = '';
    renderFavCategoryManager();
    $('favCategoryDialog').showModal();
    if (focusInput) $('favCategoryNewName').focus();
  }
  document.querySelectorAll('[data-tab]').forEach(b => b.addEventListener('click', () => setTab(b.dataset.tab)));
  document.querySelectorAll('[data-close-dialog]').forEach(b => b.addEventListener('click', () => b.closest('dialog').close()));
  document.querySelectorAll('dialog').forEach(d => d.addEventListener('click', event => { if (event.target === d) { const r=d.getBoundingClientRect(); if (event.clientX<r.left||event.clientX>r.right||event.clientY<r.top||event.clientY>r.bottom) d.close(); } }));
  function renderIconChoices() {
    const form = $('itemForm'), field = form.elements.namedItem('icon');
    field.placeholder = icon({name:form.elements.namedItem('name').value, category:form.elements.namedItem('category').value});
    const icons = '🍅 🥒 🥬 🥦 🫑 🌶️ 🥕 🥔 🧅 🧄 🍆 🍄 🫘 🌽 🍠 🥚 🥩 🍗 🐟 🦐 🦑 🦀 🧊 🍚 🍜 🥟 🍞 🥛 🧀 🧈 🍎 🍐 🍊 🍋 🍌 🍇 🍓 🫐 🍑 🍈 🍉 🥝 🥥 🥜 🫙 🧂 💧'.split(' ');
    $('iconChoices').innerHTML = icons.map(value => `<button type="button" data-food-icon="${value}" aria-label="使用${value}图标" aria-pressed="${field.value === value}">${value}</button>`).join('');
  }
  $('iconChoices').addEventListener('click', event => {
    const button = event.target.closest('[data-food-icon]');
    if (!button) return;
    $('itemForm').elements.namedItem('icon').value = button.dataset.foodIcon;
    renderIconChoices();
  });
  $('resetIconButton').addEventListener('click', () => {
    $('itemForm').elements.namedItem('icon').value = '';
    renderIconChoices();
  });
  $('itemForm').addEventListener('input', event => {
    if (['name','category','icon'].includes(event.target.name)) renderIconChoices();
  });
  $('backButton').addEventListener('click', () => { if (typeof goBack === 'function') goBack(); else location.href='/'; });
  $('addButton').addEventListener('click', () => openItem());
  $('batchButton').addEventListener('click', () => { $('batchForm').reset(); $('batchError').textContent=''; $('batchDialog').showModal(); });
  $('stockSearch').addEventListener('input', () => { if (data) renderStock(); });
  $('addFavDishButton').addEventListener('click', () => openFavDishDialog());
  $('manageFavCategoriesButton').addEventListener('click', () => openFavCategoryDialog());
  $('favSearch').addEventListener('input', renderFavorites);
  $('favCategoryTabs').addEventListener('click', event => {
    if (event.target.closest('[data-add-fav-cat]')) { openFavCategoryDialog({focusInput: true}); return; }
    const button = event.target.closest('[data-fav-cat]');
    if (!button) return;
    selectedFavCategory = button.dataset.favCat || '';
    renderFavorites();
  });
  $('favDishArea').addEventListener('click', event => {
    const editBtn = event.target.closest('[data-edit-fav-dish]');
    if (!editBtn) return;
    const dish = (favorites.dishes || []).find(d => d.id === editBtn.dataset.editFavDish);
    if (dish) openFavDishDialog(dish);
  });
  $('favDishForm').addEventListener('submit', async event => {
    event.preventDefault();
    const form = event.target, button = form.querySelector('[type="submit"]');
    button.disabled = true;
    $('favDishError').textContent = '';
    const payload = Object.fromEntries(new FormData(form));
    try {
      const saved = await request('/favorites/dishes', {method:'POST', body:JSON.stringify(payload)});
      const idx = favorites.dishes.findIndex(d => d.id === saved.id);
      if (idx >= 0) favorites.dishes[idx] = saved;
      else favorites.dishes.unshift(saved);
      favLoaded = true;
      persistFavsSnapshot();
      renderFavorites();
      $('favDishDialog').close();
      toast(payload.id ? '这道菜更新好啦' : '这道菜记好啦');
    } catch (error) {
      $('favDishError').textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });
  $('deleteFavDishButton').addEventListener('click', async () => {
    if (!editingFavDish) return;
    const button = $('deleteFavDishButton');
    const deletedId = editingFavDish.id;
    const prevDishes = favorites.dishes.slice();
    favorites.dishes = favorites.dishes.filter(d => d.id !== deletedId);
    renderFavorites();
    persistFavsSnapshot();
    $('favDishDialog').close();
    toast('已删掉这道菜');
    button.disabled = true;
    try {
      await request('/favorites/dishes/' + encodeURIComponent(deletedId), {method:'DELETE'});
    } catch (error) {
      favorites.dishes = prevDishes;
      renderFavorites();
      persistFavsSnapshot();
      toast(error.message);
    } finally {
      button.disabled = false;
    }
  });
  $('favCategoryAddForm').addEventListener('submit', async event => {
    event.preventDefault();
    const form = event.target, button = form.querySelector('[type="submit"]');
    button.disabled = true;
    $('favCategoryError').textContent = '';
    try {
      const created = await request('/favorites/categories', {method:'POST', body:JSON.stringify({name:new FormData(form).get('name')})});
      form.reset();
      if (created?.id) {
        favorites.categories = [...favorites.categories, created];
        selectedFavCategory = created.id;
        persistFavsSnapshot();
        renderFavorites();
        if ($('favCategoryDialog').open) renderFavCategoryManager();
      } else {
        await loadFavorites();
      }
      toast('分类添好啦');
    } catch (error) {
      $('favCategoryError').textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });
  $('favCategoryList').addEventListener('submit', async event => {
    const form = event.target.closest('[data-rename-fav-cat]');
    if (!form) return;
    event.preventDefault();
    const button = form.querySelector('[type="submit"]');
    button.disabled = true;
    $('favCategoryError').textContent = '';
    try {
      const updated = await request('/favorites/categories/' + encodeURIComponent(form.dataset.renameFavCat), {
        method:'PUT', body:JSON.stringify({name:new FormData(form).get('name')}),
      });
      const idx = favorites.categories.findIndex(c => c.id === updated?.id);
      if (idx >= 0) favorites.categories[idx] = updated;
      persistFavsSnapshot();
      renderFavorites();
      if ($('favCategoryDialog').open) renderFavCategoryManager();
      toast('分类已改名');
    } catch (error) {
      $('favCategoryError').textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });
  $('favCategoryList').addEventListener('click', async event => {
    const btn = event.target.closest('[data-delete-fav-cat]');
    if (!btn) return;
    btn.disabled = true;
    $('favCategoryError').textContent = '';
    const cid = btn.dataset.deleteFavCat;
    const prevCats = favorites.categories.slice();
    const prevDishes = favorites.dishes.map(d => ({...d}));
    favorites.categories = favorites.categories.filter(c => c.id !== cid);
    favorites.dishes = favorites.dishes.map(d => d.category_id === cid ? {...d, category_id: ''} : d);
    if (selectedFavCategory === cid) selectedFavCategory = '';
    persistFavsSnapshot();
    renderFavorites();
    if ($('favCategoryDialog').open) renderFavCategoryManager();
    toast('分类已删除');
    try {
      await request('/favorites/categories/' + encodeURIComponent(cid), {method:'DELETE'});
    } catch (error) {
      favorites.categories = prevCats;
      favorites.dishes = prevDishes;
      persistFavsSnapshot();
      renderFavorites();
      if ($('favCategoryDialog').open) renderFavCategoryManager();
      $('favCategoryError').textContent = error.message;
    } finally {
      btn.disabled = false;
    }
  });
  document.querySelectorAll('[data-storage]').forEach(button => button.addEventListener('click', () => {
    storage = button.dataset.storage; document.querySelectorAll('[data-storage]').forEach(b => b.classList.toggle('is-active', b === button)); if (data) renderStock();
  }));
  $('menuViews').addEventListener('click', event => {
    const button = event.target.closest('[data-view]');
    if (button) { menuView=button.dataset.view; renderMenu(); $('menuViews').querySelector('[aria-pressed="true"]')?.focus(); }
  });
  $('weekStrip').addEventListener('click', event => { const b=event.target.closest('[data-date]'); if (b) { selectedDate=b.dataset.date; menuView=''; renderWeek(); renderMenu(); } });
  document.addEventListener('click', async event => {
    const editButton = event.target.closest('[data-edit-item]');
    if (editButton) openItem(data.items.find(i => i.id === editButton.dataset.editItem));
    const ignore = event.target.closest('[data-ignore-pending]');
    if (ignore) {
      const pid = ignore.dataset.ignorePending;
      const prevPending = data?.pending ? data.pending.slice() : [];
      if (data) {
        data.pending = data.pending.filter(p => p.id !== pid);
        renderPending();
        persistKitchenSnapshot();
      }
      toast('这条已忽略');
      try {
        await request('/pending/' + encodeURIComponent(pid), {method:'POST', body:JSON.stringify({action:'ignore'})});
        markSelfWrite();
      } catch (error) {
        if (data) { data.pending = prevPending; renderPending(); persistKitchenSnapshot(); }
        toast(error.message);
      }
    }
  });
  $('aiEnabled').addEventListener('change', async event => {
    const field = event.target; field.disabled=true;
    const previous = Boolean(data?.enabled);
    if (data) { data.enabled=field.checked; renderMenu(); renderIntakeControls(); persistKitchenSnapshot(); }
    try {
      await request('/enabled', {method:'PUT',body:JSON.stringify({enabled:field.checked})});
      markSelfWrite();
      toast(field.checked ? '厨房 AI 已开启' : '厨房 AI 已休息');
    }
    catch (error) { if (data) { data.enabled=previous; renderMenu(); renderIntakeControls(); persistKitchenSnapshot(); } field.checked=previous; toast(error.message); }
    finally { field.disabled=false; }
  });
  $('planButton').addEventListener('click', async () => {
    if (!data?.enabled || generating) return;
    generating=true; renderMenu();
    const actor = $('planActor').value;
    $('planStatus').textContent = `${data.names?.[actor] || 'AI'}正在查看冰箱…`;
    let errorText = '';
    try { await request('/plan', {method:'POST',body:JSON.stringify({actor})}); markSelfWrite(); menuView=actor; await refresh({ silent: true }); $('planStatus').textContent=''; toast('菜单提案好啦，喜欢再确认'); }
    catch (error) { errorText=error.message; }
    finally { generating=false; if (data) renderMenu(); if (errorText) $('planStatus').textContent=errorText; }
  });
  $('itemForm').addEventListener('submit', async event => {
    event.preventDefault(); const form=event.target, button=form.querySelector('[type="submit"]'); button.disabled=true;
    const payload=Object.fromEntries(new FormData(form)); payload.soon=form.elements.namedItem('soon').checked;
    try {
      const saved = await request('/items', {method:'POST',body:JSON.stringify(payload)});
      markSelfWrite();
      if (data && saved?.id) {
        const idx = data.items.findIndex(i => i.id === saved.id);
        if (idx >= 0) data.items[idx] = saved;
        else data.items.unshift(saved);
        data.pending = data.pending.filter(p => p.name !== saved.name);
        renderStock(); renderMenu(); renderPending(); persistKitchenSnapshot();
      } else {
        refresh({ silent: true });
      }
      $('itemDialog').close();
      toast('冰箱清单记好啦');
    }
    catch (error) { $('itemError').textContent=error.message; } finally { button.disabled=false; }
  });
  $('deleteItemButton').addEventListener('click', async () => {
    if (!editing) return;
    const deleted = editing;
    const prevItems = data?.items ? data.items.slice() : [];
    const prevPending = data?.pending ? data.pending.slice() : [];
    if (data) {
      data.items = data.items.filter(i => i.id !== deleted.id);
      data.pending = data.pending.filter(p => p.name !== deleted.name);
      renderStock(); renderMenu(); renderPending(); persistKitchenSnapshot();
    }
    $('itemDialog').close();
    toast('已从清单移除');
    try {
      await request('/items/' + encodeURIComponent(deleted.id), {method:'DELETE'});
      markSelfWrite();
    } catch (error) {
      if (data) { data.items = prevItems; data.pending = prevPending; renderStock(); renderMenu(); renderPending(); persistKitchenSnapshot(); }
      toast(error.message);
    }
  });
  $('batchForm').addEventListener('submit', async event => {
    event.preventDefault(); const form=event.target, button=form.querySelector('[type="submit"]'); button.disabled=true;
    try { await request('/batch', {method:'POST',body:JSON.stringify({text:new FormData(form).get('text')})}); markSelfWrite(); $('batchDialog').close(); await refresh({ silent: true }); toast('这批食材记好啦'); }
    catch (error) { $('batchError').textContent=error.message; } finally { button.disabled=false; }
  });
  function renderIntakeControls() {
    $('intakeButton').disabled = submittingIntake || !data?.enabled || !$('intakeText').value.trim();
    $('intakeButton').textContent = submittingIntake ? '正在记账…' : '发送给哨兵';
    $('intakeText').readOnly = submittingIntake;
    $('intakeHint').textContent = data && !data.enabled ? '开启厨房 AI 后可发送' : '';
  }
  $('intakeText').addEventListener('input', renderIntakeControls);
  $('intakeForm').addEventListener('submit', async event => {
    event.preventDefault();
    const text = $('intakeText').value.trim(), status = $('intakeStatus');
    if (!text || submittingIntake || !data?.enabled) return;
    submittingIntake = true;
    renderIntakeControls();
    status.textContent = '';
    try {
      if (intakeAttempt?.text !== text) {
        const bytes = crypto.getRandomValues(new Uint8Array(16));
        const id = Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('');
        intakeAttempt = {request_id:id, text};
      }
      sessionStorage.setItem('kitchen_intake_attempt', JSON.stringify(intakeAttempt));
      const result = await request('/intake', {method:'POST', body:JSON.stringify(intakeAttempt)});
      const lines = [];
      if (result.added.length) lines.push('已入库：' + result.added.join('、'));
      if (result.pending.length) lines.push('待确认：' + result.pending.join('、'));
      if (result.skipped.length) lines.push('已手动更新，跳过：' + result.skipped.join('、'));
      status.textContent = lines.join('\n') || '没有识别到这次要入库的食材。';
      if (lines.length) $('intakeText').value = '';
      intakeAttempt = null;
      sessionStorage.removeItem('kitchen_intake_attempt');
      await refresh();
    } catch (error) {
      status.textContent = error.message || '暂时无法连接哨兵，请重试。';
    } finally {
      submittingIntake = false;
      renderIntakeControls();
    }
  });
  $('preferencesForm').addEventListener('input', () => { preferencesDirty=true; });
  $('preferencesForm').addEventListener('submit', async event => {
    event.preventDefault(); const form=event.target, button=form.querySelector('[type="submit"]'); button.disabled=true;
    const payload=Object.fromEntries(new FormData(form)); payload.use_only_stock=form.elements.namedItem('use_only_stock').checked;
    try {
      const savedPrefs = await request('/preferences', {method:'PUT',body:JSON.stringify(payload)});
      markSelfWrite();
      preferencesDirty=false;
      if (data && savedPrefs) { data.preferences = savedPrefs; persistKitchenSnapshot(); }
      toast('你的口味，我们记住啦');
    }
    catch (error) { toast(error.message); } finally { button.disabled=false; }
  });
  $('pendingArea').addEventListener('change', event => {
    const field = event.target;
    if (field.name !== 'item_id') return;
    const name = field.form.elements.namedItem('name');
    name.disabled = name.closest('label').hidden = Boolean(field.value);
    name.required = !field.value;
    const unit = field.form.elements.namedItem('unit');
    if (!unit.value) unit.value = data.items.find(i => i.id === field.value)?.unit || '';
  });
  $('pendingArea').addEventListener('submit', async event => {
    const form=event.target.closest('[data-pending-id]'); if (!form) return;
    event.preventDefault(); const button=form.querySelector('[type="submit"]'); button.disabled=true;
    try { await request('/pending/' + encodeURIComponent(form.dataset.pendingId), {method:'POST',body:JSON.stringify(Object.fromEntries(new FormData(form)))}); markSelfWrite(); await refresh({ silent: true }); toast('这笔已记好'); }
    catch (error) { toast(error.message); } finally { button.disabled=false; }
  });
  let eventTimer;
  function refreshSoon({ silent = true, force = false } = {}) {
    if (!force && Date.now() - lastSelfWriteAt < 1500) return;
    clearTimeout(eventTimer);
    eventTimer = setTimeout(() => {
      refresh({ silent });
      if (currentTab === 'favorites') loadFavorites();
      else favLoaded = false;
    }, 100);
  }
  if (typeof connectRetainedPageWS === 'function') {
    connectRetainedPageWS(event => {
      if (['kitchen_changed','sync_reset_required','capability_config_changed'].includes(event.type)) {
        refreshSoon({ silent: true });
      }
    }, {
      skipInitialReconcile: true,
      reconcile: () => refreshSoon({ silent: true, force: true }),
    });
  }
  window.addEventListener('kitchen:changed', () => refreshSoon({ silent: true, force: true }));
  window.addEventListener('pageshow', event => { if (event.persisted) refreshSoon({ silent: true, force: true }); });
  window.addEventListener('storage', event => { if (event.key === 'aion_chat_theme') document.documentElement.dataset.theme=event.newValue||'light'; });
  try {
    const favRaw = sharedKitchenStorage.get(SNAP_FAVS_KEY);
    if (favRaw) {
      const parsedFavs = JSON.parse(favRaw);
      if (parsedFavs && Array.isArray(parsedFavs.dishes)) {
        favorites = { categories: parsedFavs.categories || [], dishes: parsedFavs.dishes };
      }
    }
  } catch (_) {}
  try {
    const kitchenRaw = sharedKitchenStorage.get(SNAP_KITCHEN_KEY);
    if (kitchenRaw) {
      const parsedKitchen = JSON.parse(kitchenRaw);
      if (parsedKitchen && Array.isArray(parsedKitchen.items)) {
        applyKitchenData(parsedKitchen);
        $('loadingState').hidden = true;
      }
    }
  } catch (_) {}
  setTab(location.hash.slice(1) || 'today');
  renderFavorites();
  refresh({ silent: Boolean(data) });
})();

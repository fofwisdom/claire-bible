// Shared command palette module for Claire Bible workspace and syndication (HW-7, FP4-5).
// The Fediverse lookup of the palette (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md unit FNU1a) is in this module, thus each page with the palette has it. It is a lookup of one handle or address, not a search by words. No HTML of another server goes into the page: the server gives plain text only.
(function(global){
  'use strict';

  const tr = (key, params) => (global.ClaireI18n ? global.ClaireI18n.t(key, params) : key);
  const esc = s => String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

  let config = null;
  let dialogEl = null;
  let inputEl = null;
  let listEl = null;
  let items = [];
  let activeIndex = -1;
  let fetchSeq = 0;
  let fetchTimer = null;
  let globalBound = false;
  // The signed-in account for the Fediverse lookup: null before the first check, false for a visitor without an account, true for an account.
  let viewerAccount = null;
  let viewerCheck = null;
  // The lookup of one target. status: 'idle' (the row that starts the lookup), 'loading', 'done' (data has the answer), or 'error' (error has the code).
  let lookup = {target: '', status: 'idle', data: null, error: ''};
  let lookupSeq = 0;

  function getElements(){
    const id = (config && config.dialogId) || 'cmdpalette';
    dialogEl = document.getElementById(id);
    if(!dialogEl) return false;
    inputEl = dialogEl.querySelector('#cmdpalette-input') || dialogEl.querySelector('input[type="search"]');
    listEl = dialogEl.querySelector('#cmdpalette-list') || dialogEl.querySelector('[role="listbox"]');
    return Boolean(inputEl && listEl);
  }

  function isOpen(){
    if(!dialogEl) getElements();
    return Boolean(dialogEl && dialogEl.open);
  }

  function close(){
    if(fetchTimer){ clearTimeout(fetchTimer); fetchTimer = null; }
    fetchSeq++;
    if(dialogEl && dialogEl.open) dialogEl.close();
  }

  function setActive(index, step){
    const rows = listEl ? Array.from(listEl.querySelectorAll('.cmd-palette-row')) : [];
    if(!rows.length){
      activeIndex = -1;
      if(inputEl) inputEl.removeAttribute('aria-activedescendant');
      return;
    }
    const len = rows.length;
    let clamped = ((index % len) + len) % len;
    if(rows[clamped] && (rows[clamped].disabled || rows[clamped].getAttribute('aria-disabled') === 'true')){
      const dir = step < 0 ? -1 : 1;
      let found = -1;
      for(let k = 1; k < len; k++){
        const candidate = ((clamped + dir * k) % len + len) % len;
        if(!rows[candidate].disabled && rows[candidate].getAttribute('aria-disabled') !== 'true'){
          found = candidate;
          break;
        }
      }
      if(found < 0){
        activeIndex = -1;
        if(inputEl) inputEl.removeAttribute('aria-activedescendant');
        rows.forEach(row => { row.classList.remove('is-active'); row.setAttribute('aria-selected', 'false'); });
        return;
      }
      clamped = found;
    }
    activeIndex = clamped;
    rows.forEach((row, i) => {
      const sel = i === clamped;
      row.classList.toggle('is-active', sel);
      row.setAttribute('aria-selected', sel ? 'true' : 'false');
      if(sel){
        if(inputEl && row.id) inputEl.setAttribute('aria-activedescendant', row.id);
        if(listEl){
          const top = row.offsetTop;
          const bottom = top + row.offsetHeight;
          if(top < listEl.scrollTop) listEl.scrollTop = top;
          else if(bottom > listEl.scrollTop + listEl.clientHeight) listEl.scrollTop = bottom - listEl.clientHeight;
        }
      }
    });
  }

  function runItem(index){
    const item = items[index];
    if(!item || item.disabled || typeof item.run !== 'function') return;
    // A row with keepOpen changes the list (the Fediverse lookup): the palette stays open.
    if(!item.keepOpen) close();
    item.run();
  }

  function renderGroups(groups){
    if(!listEl) return;
    items = [];
    let html = '';
    let rowIdx = 0;
    groups.forEach(group => {
      if(!group.rows || !group.rows.length) return;
      html += '<div class="cmd-palette-group" role="presentation">';
      html += '<div class="cmd-palette-group-title">' + esc(group.title) + '</div>';
      group.rows.forEach(row => {
        const id = 'cmdpalette-opt-' + rowIdx;
        items.push(row);
        const disAttr = row.disabled ? ' disabled aria-disabled="true"' : '';
        const disCls = row.disabled ? ' is-disabled' : '';
        const titleAttr = row.title ? (' title="' + esc(row.title) + '"') : '';
        html += '<button type="button" id="' + id + '" class="cmd-palette-row' + disCls + '" role="option" aria-selected="false"' + disAttr + titleAttr + ' data-cmd-idx="' + rowIdx + '">';
        // `iconName` is a line icon of static/js/icons.js. `icon` is a short text mark.
        const lineIcon = (row.iconName && window.ClaireIcons) ? window.ClaireIcons.svg(row.iconName) : '';
        if(lineIcon) html += '<span class="cmd-palette-icon" aria-hidden="true">' + lineIcon + '</span>';
        else if(row.icon) html += '<span class="cmd-palette-icon" aria-hidden="true">' + esc(row.icon) + '</span>';
        html += '<span class="cmd-palette-label">' + esc(row.label) + '</span>';
        // `badgeHtml` is markup of a shared helper (ClaireUi.worldviewBadge), not text of the row.
        if(row.badgeHtml) html += row.badgeHtml;
        if(row.meta) html += '<span class="cmd-palette-meta">' + esc(row.meta) + '</span>';
        html += '</button>';
        rowIdx++;
      });
      html += '</div>';
    });
    if(!items.length){
      html = '<div class="cmd-palette-empty">' + esc(tr('nav.palette.empty')) + '</div>';
    }
    listEl.innerHTML = html;
    setActive(items.length ? 0 : -1, 1);
  }

  function filterCommands(query){
    const raw = (config && typeof config.getCommands === 'function') ? config.getCommands() : [];
    const q = query.trim().toLowerCase();
    return raw.filter(cmd => {
      if(!q) return true;
      const hay = [cmd.label, cmd.meta, cmd.keywords].filter(Boolean).join(' ').toLowerCase();
      return hay.includes(q);
    }).map(cmd => ({
      icon: cmd.icon || '›',
      iconName: cmd.iconName || '',
      label: cmd.label,
      meta: cmd.meta || '',
      title: cmd.title || '',
      disabled: Boolean(cmd.disabled),
      run: cmd.run
    }));
  }

  // Commands that use the text of the input field, for example a search in the document bodies. They show for each text that is not empty.
  function queryActions(query){
    const q = query.trim();
    if(!q || !config || typeof config.getQueryActions !== 'function') return [];
    return (config.getQueryActions(q) || []).map(cmd => ({icon: cmd.icon || '›', iconName: cmd.iconName || '', label: cmd.label, meta: cmd.meta || '', run: cmd.run}));
  }

  function filterEntities(query){
    const raw = (config && typeof config.getEntities === 'function') ? config.getEntities() : [];
    const q = query.trim().toLowerCase();
    const matched = [];
    for(let i = 0; i < raw.length; i++){
      const n = raw[i];
      if(!n || n.isHub) continue;
      if(q){
        const aliases = Array.isArray(n.aliases) ? n.aliases.join(' ') : '';
        const hay = [n.label, n.id, n.group, aliases].filter(Boolean).join(' ').toLowerCase();
        if(!hay.includes(q)) continue;
      }
      matched.push(n);
      if(matched.length >= 10) break;
    }
    return matched.map(n => ({
      icon: '●',
      label: n.label || n.id,
      // The worldview mark of the entity (normalizeGraphPayload in app.js: unitWorldview, mixed). A unit that is not judged has no mark.
      badgeHtml: (window.ClaireUi && typeof window.ClaireUi.worldviewBadge === 'function') ? window.ClaireUi.worldviewBadge({worldview: n.unitWorldview || null, mixed: !!n.mixed}) : '',
      meta: n.group || '',
      run: () => { if(config && typeof config.onSelectEntity === 'function') config.onSelectEntity(n); }
    }));
  }

  function mapDocRows(docs){
    return (docs || []).slice(0, 10).map(d => ({
      icon: '›',
      iconName: 'doc',
      label: d.title || tr('home.recent.untitled'),
      meta: d.source_type || '',
      run: () => { if(config && typeof config.onSelectDocument === 'function') config.onSelectDocument(d); }
    }));
  }

  // --- Fediverse lookup ----------------------------------------------------

  // The text when it is a handle (@name@host, name@host, acct:name@host) or an http(s) address, else ''. The server makes the decision; this rule only selects when the row shows.
  function lookupTarget(query){
    const q = String(query || '').trim();
    if(!q || q.length > 2048 || /\s/.test(q)) return '';
    if(/^https?:\/\/[^\/]+/i.test(q)) return q;
    return /^(?:acct:)?@?[^@\/]+@[^@\/]+$/i.test(q) ? q : '';
  }

  // Asks one time if the visitor has an account: only an account can look up. A page can give the answer with the option viewerAccount.
  function checkViewer(){
    if(viewerAccount !== null || viewerCheck) return;
    viewerCheck = fetch('/api/federation/status', {headers: {Accept: 'application/json'}, credentials: 'same-origin'})
      .then(resp => { viewerAccount = resp.ok; })
      .catch(() => { viewerAccount = false; })
      .then(() => { if(isOpen()) renderCurrent(); });
  }

  function startLookup(target){
    const seq = ++lookupSeq;
    lookup = {target, status: 'loading', data: null, error: ''};
    renderCurrent();
    fetch('/api/federation/lookup', {method: 'POST', headers: {Accept: 'application/json', 'Content-Type': 'application/json'}, credentials: 'same-origin', body: JSON.stringify({target})})
      .then(resp => resp.json().catch(() => ({})).then(data => ({ok: resp.ok, data})))
      .catch(() => ({ok: false, data: {}}))
      .then(result => {
        if(seq !== lookupSeq) return;
        lookup = result.ok && (result.data.kind === 'actor' || result.data.kind === 'post')
          ? {target, status: 'done', data: result.data, error: ''}
          : {target, status: 'error', data: null, error: String((result.data && result.data.error) || 'lookup_unavailable')};
        if(isOpen()) renderCurrent();
      });
  }

  // The result opens in the client view of /syndication. That page gives onLookupResult and opens the view without a page load.
  function openLookupResult(target, data){
    if(config && typeof config.onLookupResult === 'function'){ config.onLookupResult(target, data); return; }
    global.location.assign('/syndication?stage=collect&lookup=' + encodeURIComponent(target));
  }

  const LOOKUP_ERRORS = ['invalid_target', 'blocked_domain', 'blocked_actor', 'not_found', 'not_public', 'unsupported_type', 'too_large', 'limited_domain', 'not_actor', 'server_unavailable', 'rate_limited', 'lookup_unavailable'];

  function lookupRows(query){
    const target = lookupTarget(query);
    if(!target) return [];
    if(viewerAccount === null) checkViewer();
    if(viewerAccount !== true) return [];
    if(lookup.target !== target){ lookupSeq++; lookup = {target, status: 'idle', data: null, error: ''}; }
    const again = () => startLookup(target);
    if(lookup.status === 'loading') return [{iconName: 'search', label: tr('nav.palette.lookup_loading', {target}), meta: '', keepOpen: true, run: () => {}}];
    if(lookup.status === 'error'){
      const code = LOOKUP_ERRORS.includes(lookup.error) ? lookup.error : 'lookup_unavailable';
      return [{icon: '!', iconName: 'warning', label: tr('nav.palette.lookup_error.' + code), meta: tr('nav.palette.lookup_retry'), keepOpen: true, run: again}];
    }
    if(lookup.status === 'done'){
      const data = lookup.data;
      if(data.kind === 'actor'){
        const actor = data.actor || {};
        return [{iconName: actor.type === 'Group' ? 'users' : 'user', icon: '@', label: actor.name || actor.handle || actor.iri, meta: [actor.handle, tr('nav.palette.lookup_profile')].filter(Boolean).join(' · '), run: () => openLookupResult(target, data)}];
      }
      const author = data.author || {};
      // A post with a content warning shows the warning, not its text.
      const text = data.name || (data.sensitive || (data.summary && data.type !== 'Article') ? (data.summary || tr('nav.palette.lookup_sensitive')) : data.text) || data.object_iri;
      return [{iconName: 'comment', icon: '›', label: [author.name || author.handle, text].filter(Boolean).join(': '), meta: [author.handle, tr('nav.palette.lookup_post')].filter(Boolean).join(' · '), run: () => openLookupResult(target, data)}];
    }
    return [{iconName: 'search', icon: '@', label: tr('nav.palette.lookup', {target}), meta: tr('nav.palette.lookup_meta'), keepOpen: true, run: again}];
  }

  // The documents that the last request gave, for a render that no input made (the lookup, the check of the visitor).
  let shownDocs = [];

  // The groups for the text of the input field. A handle or an address is first a target of the Fediverse lookup, thus that group is the first one.
  function buildGroups(query, docs){
    return [
      {title: tr('nav.palette.group_fediverse'), rows: lookupRows(query).map(row => Object.assign({icon: '›', iconName: '', meta: ''}, row))},
      {title: tr('nav.palette.group_commands'), rows: filterCommands(query)},
      {title: tr('nav.palette.group_documents'), rows: mapDocRows(docs)},
      {title: tr('nav.palette.group_entities'), rows: filterEntities(query)},
      {title: tr('nav.palette.group_search'), rows: queryActions(query)}
    ];
  }

  function renderCurrent(){
    if(!inputEl) return;
    renderGroups(buildGroups(inputEl.value || '', shownDocs));
  }

  function refreshResults(){
    if(!inputEl) return;
    const query = inputEl.value || '';
    shownDocs = (config && typeof config.getCachedDocuments === 'function') ? config.getCachedDocuments(query) : [];
    renderGroups(buildGroups(query, shownDocs));

    if(config && typeof config.fetchDocuments === 'function'){
      if(fetchTimer) clearTimeout(fetchTimer);
      const seq = ++fetchSeq;
      const runFetch = () => {
        const listFilter = (!query.trim() && typeof config.getListFilter === 'function') ? (config.getListFilter() || '') : '';
        const effectiveQuery = query.trim() || listFilter;
        Promise.resolve(config.fetchDocuments(effectiveQuery)).then(docs => {
          if(seq !== fetchSeq || !isOpen()) return;
          shownDocs = docs || [];
          renderCurrent();
        }).catch(() => {});
      };
      if(query.trim()){
        fetchTimer = setTimeout(runFetch, 120);
      } else {
        runFetch();
      }
    }
  }

  function open(){
    if(!getElements()) return;
    if(dialogEl.open) return;
    // A page without a configuration (init) has the palette too: the events of the dialog are bound at the first open.
    bindDialogEvents();
    inputEl.value = '';
    lookupSeq++;
    lookup = {target: '', status: 'idle', data: null, error: ''};
    dialogEl.showModal();
    inputEl.focus();
    refreshResults();
  }

  function bindDialogEvents(){
    if(!getElements() || dialogEl.dataset.paletteBound === '1') return;
    dialogEl.dataset.paletteBound = '1';

    inputEl.addEventListener('input', () => refreshResults());
    inputEl.addEventListener('keydown', e => {
      if(e.key === 'ArrowDown'){
        e.preventDefault();
        setActive(activeIndex + 1, 1);
      } else if(e.key === 'ArrowUp'){
        e.preventDefault();
        setActive(activeIndex - 1, -1);
      } else if(e.key === 'Enter' && activeIndex >= 0){
        e.preventDefault();
        runItem(activeIndex);
      }
    });

    listEl.addEventListener('click', e => {
      const btn = e.target.closest('.cmd-palette-row');
      if(!btn) return;
      const idx = Number(btn.dataset.cmdIdx);
      if(Number.isFinite(idx)) runItem(idx);
    });

    // Fallback for browsers without native closedby="any" support.
    dialogEl.addEventListener('click', e => {
      if(e.target !== dialogEl) return;
      const r = dialogEl.getBoundingClientRect();
      const inside = e.clientX >= r.left && e.clientX <= r.right && e.clientY >= r.top && e.clientY <= r.bottom;
      if(!inside) close();
    });
  }

  function init(options){
    config = options || {};
    if(typeof config.viewerAccount === 'boolean') viewerAccount = config.viewerAccount;
    bindDialogEvents();
  }

  // The shortcut is Ctrl+K (Cmd+K). It opens the palette from each place of the page, also from a text field, and closes an open palette. The "/" key is not a shortcut. The key is bound when this module loads, thus a page without a configuration has it too.
  if(!globalBound){
    globalBound = true;
    document.addEventListener('keydown', e => {
      if(!(e.ctrlKey || e.metaKey) || e.shiftKey || e.altKey || String(e.key || '').toLowerCase() !== 'k') return;
      if(!getElements()) return;
      e.preventDefault();
      if(isOpen()) close(); else open();
    });
  }

  global.ClaireCommandPalette = {
    init,
    open,
    close,
    isOpen
  };
})(window);

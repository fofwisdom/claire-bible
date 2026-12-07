/* Claire Bible — Stage 3 Unified Inline Moderation Hub (/syndication?stage=mediate) */
(function () {
  "use strict";

  const I18n = window.ClaireI18n;
  const cfg = window.__CLAIRE_CONFIG || {};
  if (!I18n) return;
  const tr = (key, params) => I18n.t(key, params);
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const $ = (id) => document.getElementById(id);
  const IS_OWNER = cfg.authScope === "owner";
  const REASON_CODES = (window.ClaireKbDialogs && window.ClaireKbDialogs.REASON_CODES) || ["off_subject", "wrong_knowledge_type", "duplicate", "low_quality", "spam", "other"];

  const M = {
    host: null,
    filter: "all",
    selectedKey: "",
    loading: false,
    loaded: false,
    error: "",
    data: { contributions: [], bridges: [], worldview_unverified: [], counts: { total: 0, contributions: 0, bridges: 0, worldview_unverified: 0 }, routable_kbs: [] },
    seq: 0
  };

  async function api(method, path, body) {
    const init = { method, headers: { Accept: "application/json" }, credentials: "same-origin" };
    if (body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body);
    }
    const resp = await fetch(path, init);
    const data = await resp.json().catch(() => ({}));
    return { ok: resp.ok, status: resp.status, data };
  }

  function errText(res) {
    if (window.ClaireUi && typeof window.ClaireUi.errorText === "function") return window.ClaireUi.errorText({ error: (res && res.data && (res.data.error && typeof res.data.error === "object" ? res.data.error.code : res.data.error)) || `HTTP ${res && res.status}` });
    return String((res && res.data && (res.data.detail || (res.data.error && res.data.error.message) || res.data.error)) || `HTTP ${res && res.status}`);
  }

  function notify(msg, tone) {
    if (window.ClaireUi && typeof window.ClaireUi.toast === "function") window.ClaireUi.toast(msg, tone || "ok");
    if (window.ClaireSyndication && typeof window.ClaireSyndication.ticker === "function") window.ClaireSyndication.ticker(msg);
  }

  function wvTag(wv) {
    if (wv === "fictional") return `<span class="claire-tag fic">${esc(tr("kb.knowledge_type.fictional"))}</span>`;
    if (wv === "real") return `<span class="claire-tag acc">${esc(tr("kb.knowledge_type.real"))}</span>`;
    return `<span class="claire-tag warn">${esc(tr("kb.dlg.worldview_unverified"))}</span>`;
  }

  function contributorLabel(v) {
    if (!v) return "";
    if (typeof v === "string") return v;
    return String(v.display_name || (v.username ? `@${v.username}` : "") || v.account || "");
  }

  function buildQueueItems() {
    const list = [];
    (M.data.contributions || []).forEach((c) => {
      list.push({ kind: "contributions", key: `contrib:${c.kb_number}:${c.contribution_number}`, data: c });
    });
    (M.data.bridges || []).forEach((b) => {
      list.push({ kind: "bridges", key: `bridge:${b.source_kb_number}:${b.suggestion_id}`, data: b });
    });
    (M.data.worldview_unverified || []).forEach((w) => {
      list.push({ kind: "worldview", key: `wv:${w.document_id}`, data: w });
    });
    return M.filter === "all" ? list : list.filter((it) => it.kind === M.filter);
  }

  function updateStageBadge() {
    const el = $("stage-mediate-counts");
    if (!el || !IS_OWNER) return;
    const total = Number((M.data.counts && M.data.counts.total) || 0);
    el.textContent = M.loaded ? (total > 0 ? tr("synd.stage.mediate_pending", { count: total }) : tr("synd.stage.mediate_clear")) : "";
  }

  function renderFilters() {
    const el = $("mediate-filters");
    if (!el) return;
    const c = M.data.counts || {};
    const tabs = [
      { id: "all", label: tr("synd.mediate.filter_all"), count: Number(c.total || 0) },
      { id: "contributions", label: tr("synd.mediate.filter_contributions"), count: Number(c.contributions || 0) },
      { id: "bridges", label: tr("synd.mediate.filter_bridges"), count: Number(c.bridges || 0) },
      { id: "worldview", label: tr("synd.mediate.filter_worldview"), count: Number(c.worldview_unverified || 0) }
    ];
    el.innerHTML = tabs.map((tab) => `<button type="button" role="tab" class="tt-btn ${M.filter === tab.id ? "tt-btn-pri" : ""}" data-mediate-filter="${tab.id}" aria-selected="${M.filter === tab.id ? "true" : "false"}">${esc(tab.label)} <span class="tt-count-pill ${tab.count > 0 ? "fresh" : ""}">${esc(tab.count)}</span></button>`).join("");
  }

  function renderQueue(items) {
    const el = $("mediate-queue");
    if (!el) return;
    if (M.loading && !M.loaded) {
      el.innerHTML = `<div class="synd-empty">${esc(tr("synd.mediate.loading"))}</div>`;
      return;
    }
    if (M.error) {
      el.innerHTML = `<div class="synd-empty">${esc(M.error)}</div>`;
      return;
    }
    if (!items.length) {
      el.innerHTML = `<div class="synd-empty">${esc(tr("synd.mediate.empty"))}</div>`;
      return;
    }
    el.innerHTML = items.map((it) => {
      const sel = it.key === M.selectedKey ? "is-selected" : "";
      if (it.kind === "contributions") {
        const c = it.data;
        const who = contributorLabel(c.contributor);
        return `<button type="button" class="synd-mediate-item ${sel}" data-mediate-key="${esc(it.key)}"><div class="synd-mediate-item-head"><span class="claire-tag acc">${esc(tr("synd.mediate.filter_contributions"))}</span><span>${esc(c.kb_label || c.kb_number)}</span></div><div class="synd-mediate-item-title">${esc(c.title || c.document_id)}</div><div class="synd-mediate-item-sub">${esc(who)}${who && c.summary ? " · " : ""}${c.summary ? esc(c.summary) : ""}</div></button>`;
      }
      if (it.kind === "bridges") {
        const b = it.data;
        return `<button type="button" class="synd-mediate-item ${sel}" data-mediate-key="${esc(it.key)}"><div class="synd-mediate-item-head"><span class="claire-tag fic">${esc(tr("synd.mediate.filter_bridges"))}</span><span>${esc(b.source_kb_label || b.source_kb_number)} → ${esc(b.target_label || b.target_kb_number || b.target_theme_number || "")}</span></div><div class="synd-mediate-item-title">${esc(b.source_entity_name)} ⇢ ${esc(b.target_entity_name)}</div><div class="synd-mediate-item-sub">${esc(tr("console.js.layers.bridge_kind." + b.proposed_bridge_kind))} · ${esc(Number(b.score || 0).toFixed(2))}</div></button>`;
      }
      const w = it.data;
      return `<button type="button" class="synd-mediate-item ${sel}" data-mediate-key="${esc(it.key)}"><div class="synd-mediate-item-head"><span class="claire-tag warn">${esc(tr("synd.mediate.filter_worldview"))}</span><span>${esc(tr("kb.dlg.worldview_unverified"))}</span></div><div class="synd-mediate-item-title">${esc(w.title || w.document_id)}</div><div class="synd-mediate-item-sub">${esc(w.summary || w.document_id)}</div></button>`;
    }).join("");
  }

  function renderDetail(item) {
    const el = $("mediate-detail");
    if (!el) return;
    if (!item) {
      el.innerHTML = `<div class="synd-empty">${esc(tr(M.loaded && !buildQueueItems().length ? "synd.mediate.empty" : "synd.mediate.select_prompt"))}</div>`;
      return;
    }
    if (item.kind === "contributions") {
      const c = item.data;
      const entChips = (c.entities || []).slice(0, 12).map((name) => `<span class="tt-entity-chip resolved">[[${esc(typeof name === "string" ? name : (name.name || name.label || ""))}]]</span>`).join("");
      const reasonOpts = REASON_CODES.map((code) => `<option value="${esc(code)}">${esc(tr("kb.reason." + code))}</option>`).join("");
      const who = contributorLabel(c.contributor) || "—";
      el.innerHTML = `<article class="synd-mediate-card" data-mediate-detail="contribution">
        <div class="claire-tags"><span class="claire-tag acc">${esc(tr("synd.mediate.filter_contributions"))}</span><span><strong>${esc(c.kb_label || c.kb_number)}</strong></span>${wvTag(c.kb_knowledge_type)}</div>
        <h2>${esc(c.title || c.document_id)}</h2>
        <div class="synd-note">${esc(tr("synd.mediate.contributor"))}: <strong>${esc(who)}</strong> · <code>${esc(c.document_id)}</code></div>
        ${c.summary ? `<div class="tt-card-claire-summary">${esc(c.summary)}</div>` : ""}
        ${entChips ? `<div class="claire-tags">${entChips}</div>` : ""}
        <div class="synd-mediate-actions">
          <button type="button" class="tt-btn tt-btn-pri" data-mediate-approve-kb="${esc(c.kb_number)}" data-mediate-approve-num="${esc(c.contribution_number)}">${esc(tr("synd.mediate.approve"))}</button>
          <div class="synd-mediate-reject-row">
            <label for="mediate-reject-reason" class="sr-only">${esc(tr("synd.mediate.reject_reason"))}</label>
            <select id="mediate-reject-reason" class="tt-search">${reasonOpts}</select>
            <button type="button" class="tt-btn synd-btn-danger" data-mediate-reject-kb="${esc(c.kb_number)}" data-mediate-reject-num="${esc(c.contribution_number)}">${esc(tr("synd.mediate.reject"))}</button>
          </div>
        </div>
      </article>`;
      return;
    }
    if (item.kind === "bridges") {
      const b = item.data;
      const targetKindLbl = b.target_kind === "kb" ? tr("synd.layers.kind_kb") : tr("synd.layers.kind_theme");
      el.innerHTML = `<article class="synd-mediate-card" data-mediate-detail="bridge">
        <div class="claire-tags"><span class="claire-tag fic">${esc(tr("synd.mediate.filter_bridges"))}</span><span class="claire-tag">${esc(tr("console.js.layers.bridge_kind." + b.proposed_bridge_kind))}</span><span class="synd-note">${esc(tr("synd.mediate.score"))}: ${esc(Number(b.score || 0).toFixed(2))}</span></div>
        <h2>${esc(b.source_entity_name)} ⇢ ${esc(b.target_entity_name)}</h2>
        <div class="synd-mediate-compare">
          <section class="synd-mediate-side">
            <h3>${esc(tr("synd.mediate.source_side"))}</h3>
            <div class="claire-tags"><strong>${esc(b.source_kb_label || b.source_kb_number)}</strong>${wvTag(b.source_kb_worldview)}</div>
            <div><strong>[[${esc(b.source_entity_name)}]]</strong> <span class="synd-note">${esc(b.source_entity_type || "")}</span></div>
            ${b.source_document_title ? `<div class="synd-note">${esc(b.source_document_title)}</div>` : ""}
            ${b.source_excerpt ? `<p class="synd-note">${esc(b.source_excerpt)}</p>` : ""}
          </section>
          <section class="synd-mediate-side">
            <h3>${esc(tr("synd.mediate.target_side"))}</h3>
            <div class="claire-tags"><span class="claire-tag acc">${esc(targetKindLbl)}</span><strong>${esc(b.target_label || b.target_kb_number || b.target_theme_number || "")}</strong>${wvTag(b.target_worldview)}</div>
            <div><strong>[[${esc(b.target_entity_name)}]]</strong> <span class="synd-note">${esc(b.target_entity_type || "")}</span></div>
            ${b.target_excerpt ? `<p class="synd-note">${esc(b.target_excerpt)}</p>` : ""}
          </section>
        </div>
        <div class="synd-mediate-actions">
          <button type="button" class="tt-btn tt-btn-pri" data-mediate-accept-kb="${esc(b.source_kb_number)}" data-mediate-accept-id="${esc(b.suggestion_id)}">${esc(tr("synd.mediate.accept_bridge"))}</button>
          <button type="button" class="tt-btn synd-btn-danger" data-mediate-dismiss-kb="${esc(b.source_kb_number)}" data-mediate-dismiss-id="${esc(b.suggestion_id)}">${esc(tr("synd.mediate.dismiss_bridge"))}</button>
        </div>
      </article>`;
      return;
    }
    const w = item.data;
    const entChips = (w.entities || []).slice(0, 12).map((name) => `<span class="tt-entity-chip resolved">[[${esc(typeof name === "string" ? name : (name.name || name.label || ""))}]]</span>`).join("");
    const realKbs = (M.data.routable_kbs || []).filter((k) => k.knowledge_type === "real");
    const kbOpts = `<option value="">${esc(tr("synd.mediate.no_contrib_after"))}</option>` + realKbs.map((k) => `<option value="${esc(k.number)}">${esc(k.label)}</option>`).join("");
    el.innerHTML = `<article class="synd-mediate-card" data-mediate-detail="worldview">
      <div class="claire-tags"><span class="claire-tag warn">${esc(tr("synd.mediate.filter_worldview"))}</span><span class="claire-tag warn">${esc(tr("kb.dlg.worldview_unverified"))}</span></div>
      <h2>${esc(w.title || w.document_id)}</h2>
      <div class="synd-note"><code>${esc(w.document_id)}</code></div>
      ${w.summary ? `<div class="tt-card-claire-summary">${esc(w.summary)}</div>` : ""}
      ${entChips ? `<div class="claire-tags">${entChips}</div>` : ""}
      ${realKbs.length ? `<div><label for="mediate-wv-target-kb" class="synd-note">${esc(tr("synd.mediate.target_kb_optional"))}</label><select id="mediate-wv-target-kb" class="tt-search">${kbOpts}</select></div>` : ""}
      <div class="synd-mediate-actions">
        <button type="button" class="tt-btn tt-btn-pri" data-mediate-verify-real="${esc(w.document_id)}">${esc(tr(realKbs.length ? "synd.mediate.verify_and_contrib" : "synd.mediate.verify_real"))}</button>
        <button type="button" class="tt-btn" data-mediate-mark-fictional="${esc(w.document_id)}">${esc(tr("synd.mediate.mark_fictional"))}</button>
      </div>
    </article>`;
  }

  function render() {
    updateStageBadge();
    renderFilters();
    const items = buildQueueItems();
    if (!items.some((it) => it.key === M.selectedKey)) {
      M.selectedKey = items.length ? items[0].key : "";
    }
    renderQueue(items);
    renderDetail(items.find((it) => it.key === M.selectedKey) || null);
  }

  async function load() {
    if (!IS_OWNER) return;
    const seq = ++M.seq;
    M.loading = true;
    render();
    const res = await api("GET", "/api/syndication/mediation");
    if (seq !== M.seq) return;
    M.loading = false;
    M.loaded = true;
    if (!res.ok) {
      M.error = errText(res);
    } else {
      M.error = "";
      M.data = Object.assign({ contributions: [], bridges: [], worldview_unverified: [], counts: { total: 0, contributions: 0, bridges: 0, worldview_unverified: 0 }, routable_kbs: [] }, res.data || {});
    }
    render();
    if (M.host && typeof M.host.onLoaded === "function") M.host.onLoaded(M.data);
  }

  async function handleAction(e) {
    const filterBtn = e.target.closest("[data-mediate-filter]");
    if (filterBtn) {
      M.filter = filterBtn.getAttribute("data-mediate-filter") || "all";
      render();
      return;
    }
    const itemBtn = e.target.closest("[data-mediate-key]");
    if (itemBtn) {
      M.selectedKey = itemBtn.getAttribute("data-mediate-key") || "";
      render();
      return;
    }
    const appBtn = e.target.closest("[data-mediate-approve-kb]");
    if (appBtn) {
      appBtn.disabled = true;
      const kb = appBtn.getAttribute("data-mediate-approve-kb");
      const num = appBtn.getAttribute("data-mediate-approve-num");
      const res = await api("PATCH", `/kb/${encodeURIComponent(kb)}/contributions/${encodeURIComponent(num)}`, { action: "approve" });
      if (!res.ok) { appBtn.disabled = false; notify(tr("synd.mediate.failed", { error: errText(res) }), "danger"); return; }
      notify(tr("synd.mediate.approved_done"), "ok");
      await load();
      return;
    }
    const rejBtn = e.target.closest("[data-mediate-reject-kb]");
    if (rejBtn) {
      rejBtn.disabled = true;
      const kb = rejBtn.getAttribute("data-mediate-reject-kb");
      const num = rejBtn.getAttribute("data-mediate-reject-num");
      const reasonSel = $("mediate-reject-reason");
      const reason = (reasonSel && reasonSel.value) || "other";
      const res = await api("PATCH", `/kb/${encodeURIComponent(kb)}/contributions/${encodeURIComponent(num)}`, { action: "reject", reason });
      if (!res.ok) { rejBtn.disabled = false; notify(tr("synd.mediate.failed", { error: errText(res) }), "danger"); return; }
      notify(tr("synd.mediate.rejected_done"), "ok");
      await load();
      return;
    }
    const accBtn = e.target.closest("[data-mediate-accept-kb]");
    if (accBtn) {
      accBtn.disabled = true;
      const kb = accBtn.getAttribute("data-mediate-accept-kb");
      const id = accBtn.getAttribute("data-mediate-accept-id");
      const res = await api("POST", `/api/v1/kbs/${encodeURIComponent(kb)}/bridge-suggestions/${encodeURIComponent(id)}/accept`, { subscribe: true });
      if (!res.ok) { accBtn.disabled = false; notify(tr("synd.mediate.failed", { error: errText(res) }), "danger"); return; }
      notify(tr("synd.mediate.bridge_accepted"), "ok");
      await load();
      return;
    }
    const disBtn = e.target.closest("[data-mediate-dismiss-kb]");
    if (disBtn) {
      disBtn.disabled = true;
      const kb = disBtn.getAttribute("data-mediate-dismiss-kb");
      const id = disBtn.getAttribute("data-mediate-dismiss-id");
      const res = await api("POST", `/api/v1/kbs/${encodeURIComponent(kb)}/bridge-suggestions/${encodeURIComponent(id)}/dismiss`);
      if (!res.ok) { disBtn.disabled = false; notify(tr("synd.mediate.failed", { error: errText(res) }), "danger"); return; }
      notify(tr("synd.mediate.bridge_dismissed"), "ok");
      await load();
      return;
    }
    const verifyBtn = e.target.closest("[data-mediate-verify-real]");
    if (verifyBtn) {
      verifyBtn.disabled = true;
      const docId = verifyBtn.getAttribute("data-mediate-verify-real");
      const targetSel = $("mediate-wv-target-kb");
      const targetKb = targetSel ? targetSel.value : "";
      const pRes = await api("PATCH", `/api/v1/kbs/personal/documents/${encodeURIComponent(docId)}`, { worldview_hint: "real" });
      if (!pRes.ok) { verifyBtn.disabled = false; notify(tr("synd.mediate.failed", { error: errText(pRes) }), "danger"); return; }
      if (targetKb) {
        const cRes = await api("POST", `/kb/${encodeURIComponent(targetKb)}/contributions`, { document: docId });
        if (!cRes.ok) {
          notify(tr("synd.mediate.failed", { error: errText(cRes) }), "danger");
          await load();
          return;
        }
        notify(tr("synd.mediate.verified_and_sent"), "ok");
      } else {
        notify(tr("synd.mediate.verified_done"), "ok");
      }
      if (window.ClaireSyndication && typeof window.ClaireSyndication.reload === "function") window.ClaireSyndication.reload();
      await load();
      return;
    }
    const ficBtn = e.target.closest("[data-mediate-mark-fictional]");
    if (ficBtn) {
      ficBtn.disabled = true;
      const docId = ficBtn.getAttribute("data-mediate-mark-fictional");
      const pRes = await api("PATCH", `/api/v1/kbs/personal/documents/${encodeURIComponent(docId)}`, { worldview_hint: "fictional" });
      if (!pRes.ok) { ficBtn.disabled = false; notify(tr("synd.mediate.failed", { error: errText(pRes) }), "danger"); return; }
      notify(tr("synd.mediate.marked_fictional"), "ok");
      if (window.ClaireSyndication && typeof window.ClaireSyndication.reload === "function") window.ClaireSyndication.reload();
      await load();
    }
  }

  const panel = $("panel-mediate");
  if (panel) panel.addEventListener("click", handleAction);
  const refreshBtn = $("btn-mediate-refresh");
  if (refreshBtn) refreshBtn.addEventListener("click", () => load());

  window.ClaireSyndicationMediation = {
    init(host) {
      M.host = host || null;
      if (IS_OWNER) load();
    },
    open() {
      load();
    },
    load,
    getCounts() {
      return M.data.counts || { total: 0, contributions: 0, bridges: 0, worldview_unverified: 0 };
    },
    getRoutableKbs() {
      return M.data.routable_kbs || [];
    }
  };
})();

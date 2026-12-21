/* The console section /admin/graph (그래프 정비, ALIAS_CORRECTION_DESIGN.md Section 11.2, DOCUMENT_MERGE_AND_SPLIT_DESIGN.md Section 11.1): the cards 개요, 끊긴 참조 정리, 별칭 교정 (settings, state and "지금 점검", report), 엔티티 쌍 검토 현황, and 문서 병합.
 * The alias correction case list and view are in console_alias_correction.js. Each text is a catalog key.
 */
(function (root) {
  "use strict";

  var CUI = root.ClaireConsoleUI;
  var POLL_MS = 2000;
  // The longest wait for one sweep: after it the page stops asking and shows an error.
  var POLL_LIMIT_MS = 30 * 60 * 1000;
  var CLASSES = ["name_collision", "shared_alias", "version_alias"];
  var ACTION_CLASSES = ["remove", "move"];
  var THRESHOLDS = ["t_same", "t_keep", "t_drop", "t_c"];
  var DM_INT_SETTINGS = ["sweep_interval_hours", "max_calls_per_run", "minhash_min_len", "entity_min_shared", "embed_top_k", "max_duplicate_cluster", "max_compilation_cluster"];
  var DM_FLOAT_SETTINGS = [
    ["confidence_threshold", 0.01],
    ["minhash_threshold", 0.01],
    ["entity_jaccard_threshold", 0.01],
    ["embed_cosine_threshold", 0.01],
    ["date_window_days", 0.5],
    ["consecutive_window_seconds", 1]
  ];
  var DM_KINDS = ["duplicate", "compilation", "split"];
  var REF_KEYS = ["dangling_relations_removed", "stale_entity_sources_cleaned", "stale_relation_sources_cleaned", "ghost_entities_pruned", "orphan_embeddings_removed", "fts_reindexed"];

  function tr(key, params) { return root.ClaireI18n.t(key, params); }
  function esc(v) { return CUI.esc(v); }
  function num(v) { return v == null ? "—" : Number(v).toLocaleString(); }
  function when(seconds) { return seconds ? root.ClaireTime.dateTime(Number(seconds)) : "—"; }

  function request(method, url, body) {
    var init = { method: method, credentials: "same-origin", headers: { "Accept": "application/json" } };
    if (body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body);
    }
    return fetch(url, init).then(function (res) {
      return res.json().catch(function () { return null; }).then(function (data) { return { ok: res.ok, status: res.status, data: data }; });
    }).catch(function () { return { ok: false, status: 0, data: null }; });
  }

  function errorText(r) {
    var err = r && r.data && (r.data.error || r.data.detail);
    var code = err && typeof err === "object" ? err.code : err;
    code = code || (r && r.status ? "HTTP " + r.status : "network");
    var key = "console.js.admin.graph.err." + code;
    var text = tr(key);
    return text !== key ? text : tr("console.js.admin.graph.failed", { error: String(code) });
  }

  function show(out, state, text) {
    if (!out) return;
    out.setAttribute("data-state", state);
    out.textContent = text;
  }

  function kbOptions(kbs, withAll, selected) {
    var opts = withAll ? [["all", tr("console.js.admin.graph.kb_all")]] : [];
    kbs.forEach(function (k) { opts.push([k.kb, k.label]); });
    return opts.map(function (o) { return '<option value="' + esc(o[0]) + '"' + (o[0] === selected ? " selected" : "") + ">" + esc(o[1]) + "</option>"; }).join("");
  }

  function kbSelectHtml(selectId, linkId, kbs, withAll, selected) {
    return '<div class="console-select-link-row"><select class="pref-input" id="' + esc(selectId) + '">' + kbOptions(kbs, withAll, selected) + '</select><a class="pref-btn pref-btn-sm" id="' + esc(linkId) + '" href="#" target="_blank" rel="noopener noreferrer" hidden>' + esc(tr("console.js.admin.graph.open_kb")) + "</a></div>";
  }

  function bindKbSelectLink(selectId, linkId) {
    var sel = document.getElementById(selectId);
    var link = document.getElementById(linkId);
    if (!sel || !link) return;
    function sync() {
      var val = sel.value;
      var showLink = Boolean(val && val !== "all");
      link.hidden = !showLink;
      if (showLink) link.setAttribute("href", "/kb/" + encodeURIComponent(val) + "/");
    }
    sel.addEventListener("change", sync);
    sync();
  }

  function dateInputValue(raw) {
    if (!raw) return "";
    var m = String(raw).match(/^(\d{4}-\d{2}-\d{2})/);
    return m ? m[1] : "";
  }

  function toast(msg, tone) {
    if (root.ClaireUi && typeof root.ClaireUi.toast === "function") root.ClaireUi.toast(msg, tone);
  }

  function confirmDialog(title, text, submitLabel) {
    return root.ClaireUi.openDialog({ title: title, icon: "warning", bodyHtml: '<p>' + esc(text) + "</p>", submitLabel: submitLabel, danger: true });
  }

  var state = { overview: null, settings: null, report: null, pair: null, dmSettings: null, dmReport: null, tboxSchema: null, schemaTab: "classes", schemaSelectedClass: "", schemaRelQuery: "", polling: false, dmPolling: false };

  // --- 개요 -------------------------------------------------------------------

  function openCases(oc) { return CLASSES.map(function (c) { return num((oc || {})[c] || 0); }).join(" / "); }

  function overviewCard() {
    var o = state.overview;
    if (!o) return CUI.card({ title: tr("console.js.admin.graph.overview"), icon: "chart", bodyHtml: '<p class="hint">' + esc(tr("console.common.loading")) + "</p>", split: false });
    var rows = o.knowledge_bases.map(function (k) {
      return '<tr data-graph-kb="' + esc(k.kb) + '"><td><a href="/kb/' + esc(k.kb) + '/" target="_blank" rel="noopener noreferrer"><strong>' + esc(k.label) + ' ↗</strong></a> ' + CUI.pill(tr("console.js.admin.graph.kind." + k.kind), "neutral") + "</td><td>" + num(k.entities) + "</td><td>" + num(k.relations) + '</td><td data-graph-broken="' + esc(k.kb) + '">' + num(k.broken_references) + "</td><td>" + openCases(k.open_cases) + '</td><td data-graph-contradictions="' + esc(k.kb) + '">' + num(k.contradictions || 0) + "</td><td>" + num(k.auto_corrections_7d) + "</td></tr>";
    }).join("");
    var op = o.other_personal;
    rows += '<tr data-graph-kb="other-personal"><td>' + esc(tr("console.js.admin.graph.other_personal", { count: op.knowledge_bases })) + "</td><td>" + num(op.entities) + "</td><td>" + num(op.relations) + "</td><td>" + num(op.broken_references) + "</td><td>" + openCases(op.open_cases) + "</td><td>" + num(op.contradictions || 0) + "</td><td>" + num(op.auto_corrections_7d) + "</td></tr>";
    var headers = [tr("console.js.admin.graph.col.kb"), tr("console.js.admin.graph.col.entities"), tr("console.js.admin.graph.col.relations"), tr("console.js.admin.graph.col.broken"), tr("console.js.admin.graph.col.open_cases"), tr("console.js.admin.graph.col.contradictions"), tr("console.js.admin.graph.col.auto_7d")];
    return CUI.card({ title: tr("console.js.admin.graph.overview"), icon: "chart", hint: tr("console.js.admin.graph.overview_hint"), bodyHtml: CUI.table({ headers: headers, bodyHtml: rows, ariaLabel: tr("console.js.admin.graph.overview") }), split: false, id: "admin-graph-overview" });
  }

  function tboxReconcileCard() {
    var kbs = state.overview ? state.overview.knowledge_bases : [];
    var hopsHtml = '<select class="pref-input" id="admin-graph-tbox-hops"><option value="2">' + esc(tr("console.js.admin.graph.tbox_hops_2")) + '</option><option value="3">' + esc(tr("console.js.admin.graph.tbox_hops_3")) + "</option></select>";
    var body = '<div class="console-form-grid">' +
      CUI.field({ label: tr("console.js.admin.graph.kb"), controlHtml: kbSelectHtml("admin-graph-tbox-kb", "admin-graph-tbox-kb-open", kbs, true, "all") }) +
      CUI.field({ label: tr("console.js.admin.graph.tbox_hops"), controlHtml: hopsHtml }) +
      "</div>" +
      CUI.toggleRow({ id: "admin-graph-tbox-migrate-legacy", label: tr("console.js.admin.graph.tbox_migrate_legacy"), desc: tr("console.js.admin.graph.tbox_migrate_legacy_hint"), checked: false }) +
      CUI.actions(
        CUI.btn(tr("console.js.admin.graph.tbox_dry_run"), { id: "admin-graph-tbox-dry-run" }) +
        CUI.btn(tr("console.js.admin.graph.tbox_apply"), { id: "admin-graph-tbox-apply", variant: "accent" }) +
        CUI.result("admin-graph-tbox-result")
      ) +
      '<div id="admin-graph-tbox-output"></div>';
    return CUI.card({ title: tr("console.js.admin.graph.tbox_title"), icon: "bolt", hint: tr("console.js.admin.graph.tbox_hint"), bodyHtml: body, split: false, id: "admin-graph-tbox-reconcile" });
  }

  function tboxOutputHtml(data) {
    var kbName = data.kb === "all" ? tr("console.js.admin.graph.kb_all") : (data.kb_label || data.kb);
    var msgKey = data.dry_run ? "console.js.admin.graph.tbox_dry_run_done" : "console.js.admin.graph.tbox_apply_done";
    var kpis = [
      { label: tr("console.js.admin.graph.tbox_kpi_backfilled"), value: num(data.backfilled_propositions), attrs: { "data-tbox-kpi": "backfilled" } },
      { label: tr("console.js.admin.graph.tbox_kpi_migrated"), value: num(data.legacy_migrated || 0), attrs: { "data-tbox-kpi": "migrated" } },
      { label: tr("console.js.admin.graph.tbox_kpi_symmetry"), value: num(data.symmetry_added), attrs: { "data-tbox-kpi": "symmetry" } },
      { label: tr("console.js.admin.graph.tbox_kpi_transitive"), value: num(data.transitive_added), attrs: { "data-tbox-kpi": "transitive" } },
      { label: tr("console.js.admin.graph.tbox_kpi_contradictions"), value: num(data.contradictions_found), attrs: { "data-tbox-kpi": "contradictions" } },
      { label: tr("console.js.admin.graph.tbox_kpi_tagged"), value: num(data.propositions_tagged), attrs: { "data-tbox-kpi": "tagged" } },
      { label: tr("console.js.admin.graph.tbox_kpi_cleared"), value: num(data.conflicts_cleared), attrs: { "data-tbox-kpi": "cleared" } }
    ];
    return CUI.notice(esc(tr(msgKey, { kb: kbName })), data.dry_run ? "info" : "ok", "", { "data-tbox-mode": data.dry_run ? "dry_run" : "apply" }) + CUI.statRow(kpis);
  }

  function bindTboxReconcile() {
    bindKbSelectLink("admin-graph-tbox-kb", "admin-graph-tbox-kb-open");
    var dryBtn = document.getElementById("admin-graph-tbox-dry-run");
    var applyBtn = document.getElementById("admin-graph-tbox-apply");
    var kbSel = document.getElementById("admin-graph-tbox-kb");
    var hopsSel = document.getElementById("admin-graph-tbox-hops");
    var migrateEl = document.getElementById("admin-graph-tbox-migrate-legacy");
    var out = document.getElementById("admin-graph-tbox-result");
    var box = document.getElementById("admin-graph-tbox-output");
    function runReconcile(dryRun) {
      if (!kbSel || !hopsSel) return;
      if (dryBtn) dryBtn.disabled = true;
      if (applyBtn) applyBtn.disabled = true;
      show(out, "busy", tr("console.js.admin.graph.working"));
      request("POST", "/api/admin/graph/tbox/reconcile", {
        kb: kbSel.value,
        max_hops: parseInt(hopsSel.value, 10) || 2,
        dry_run: dryRun,
        migrate_legacy: !!(migrateEl && migrateEl.checked)
      }).then(function (r) {
        if (dryBtn) dryBtn.disabled = false;
        if (applyBtn) applyBtn.disabled = false;
        if (!r.ok || !r.data) {
          var msg = errorText(r);
          show(out, "error", msg);
          toast(msg, "danger");
          return;
        }
        show(out, "ok", "");
        if (box) box.innerHTML = tboxOutputHtml(r.data);
        if (!dryRun) loadOverview();
      });
    }
    if (dryBtn) dryBtn.addEventListener("click", function () { runReconcile(true); });
    if (applyBtn) applyBtn.addEventListener("click", function () { runReconcile(false); });
  }

  function contradictionPropHtml(kbNumber, p) {
    var triple = "<strong>" + esc(p.subject) + "</strong> " + esc(p.predicate) + (p.object ? " → " + esc(p.object) : (p.literal_text ? ": " + esc(p.literal_text) : ""));
    var meta = '<div class="console-contra-meta">' +
      CUI.pill(tr("console.js.admin.graph.contradictions.origin") + ": " + p.origin, "neutral") +
      (p.rule_id ? CUI.pill(p.rule_id, "accent") : "") +
      "<span>" + esc(tr("console.js.admin.graph.contradictions.confidence")) + ": " + esc(Number(p.confidence != null ? p.confidence : 1).toFixed(2)) + "</span>" +
      "</div>";
    var evHtml = (p.evidence || []).map(function (ev) {
      var quotePart = ev.quote ? '<blockquote class="console-contra-quote">' + esc(ev.quote) + "</blockquote>" : "";
      var docPart = "";
      if (ev.document_url) {
        var docLabel = ev.document_title ? ev.document_title + " ↗" : tr("console.js.admin.graph.contradictions.open_doc");
        docPart = '<div><a href="' + esc(ev.document_url) + '" target="_blank" rel="noopener noreferrer">' + esc(docLabel) + "</a></div>";
      }
      return quotePart + docPart;
    }).join("");
    var controls = '<div class="console-contra-controls">' +
      CUI.field({ label: tr("console.js.admin.graph.contradictions.valid_from"), controlHtml: '<input type="date" class="pref-input" data-prop-vf="' + esc(p.id) + '" value="' + esc(dateInputValue(p.valid_from)) + '"/>' }) +
      CUI.field({ label: tr("console.js.admin.graph.contradictions.valid_to"), controlHtml: '<input type="date" class="pref-input" data-prop-vt="' + esc(p.id) + '" value="' + esc(dateInputValue(p.valid_to)) + '"/>' }) +
      CUI.btn(tr("console.js.admin.graph.contradictions.save_temporal"), { sm: true, variant: "accent", attrs: { "data-prop-save": p.id, "data-prop-kb": kbNumber } }) +
      CUI.btn(tr("console.js.admin.graph.contradictions.retract"), { sm: true, variant: "danger", attrs: { "data-prop-retract": p.id, "data-prop-kb": kbNumber } }) +
      "</div>";
    return '<div class="console-contra-prop" data-prop-id="' + esc(p.id) + '"><div>' + triple + "</div>" + meta + evHtml + controls + "</div>";
  }

  function contradictionsCard() {
    var o = state.overview;
    if (!o) return CUI.card({ title: tr("console.js.admin.graph.contradictions.title"), icon: "warning", bodyHtml: '<p class="hint">' + esc(tr("console.common.loading")) + "</p>", split: false, id: "admin-graph-contradictions" });
    var groups = o.contradictions || [];
    var body;
    if (!groups.length) {
      body = '<p class="hint" data-contradictions-empty>' + esc(tr("console.js.admin.graph.contradictions.none")) + "</p>";
    } else {
      var rows = groups.map(function (g) {
        var kbHref = g.kb_url || ("/kb/" + encodeURIComponent(g.kb) + "/");
        var propsHtml = '<div class="console-contra-list">' + (g.propositions || []).map(function (p) { return contradictionPropHtml(g.kb, p); }).join("") + "</div>";
        return '<tr data-contradiction-group="' + esc(g.group_id) + '" data-contradiction-kb="' + esc(g.kb) + '"><td><a href="' + esc(kbHref) + '" target="_blank" rel="noopener noreferrer"><strong>' + esc(g.kb_label) + ' ↗</strong></a></td><td><code class="pref-mono">' + esc(g.group_id) + "</code></td><td>" + propsHtml + "</td></tr>";
      }).join("");
      body = CUI.table({ headers: [tr("console.js.admin.graph.contradictions.col.kb"), tr("console.js.admin.graph.contradictions.col.group"), tr("console.js.admin.graph.contradictions.col.propositions")], bodyHtml: rows, ariaLabel: tr("console.js.admin.graph.contradictions.title") }) + CUI.result("admin-graph-contradictions-result");
    }
    return CUI.card({ title: tr("console.js.admin.graph.contradictions.title"), icon: "warning", hint: tr("console.js.admin.graph.contradictions.hint"), bodyHtml: body, split: false, id: "admin-graph-contradictions" });
  }

  function bindContradictions() {
    var card = document.getElementById("admin-graph-contradictions");
    if (!card) return;
    var out = document.getElementById("admin-graph-contradictions-result");
    card.querySelectorAll("[data-prop-save]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var propId = btn.getAttribute("data-prop-save");
        var kbNum = btn.getAttribute("data-prop-kb");
        var vfEl = card.querySelector('[data-prop-vf="' + propId + '"]');
        var vtEl = card.querySelector('[data-prop-vt="' + propId + '"]');
        var validFrom = vfEl && vfEl.value ? vfEl.value : null;
        var validTo = vtEl && vtEl.value ? vtEl.value : null;
        btn.disabled = true;
        show(out, "busy", tr("console.js.admin.graph.working"));
        request("PATCH", "/api/admin/graph/propositions/" + encodeURIComponent(propId), {
          kb: kbNum,
          action: "update_temporal",
          valid_from: validFrom,
          valid_to: validTo
        }).then(function (r) {
          btn.disabled = false;
          if (!r.ok) {
            var msg = errorText(r);
            show(out, "error", msg);
            toast(msg, "danger");
            return;
          }
          toast(tr("console.js.admin.graph.contradictions.temporal_saved"), "ok");
          loadOverview();
        });
      });
    });
    card.querySelectorAll("[data-prop-retract]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var propId = btn.getAttribute("data-prop-retract");
        var kbNum = btn.getAttribute("data-prop-kb");
        confirmDialog(
          tr("console.js.admin.graph.contradictions.retract_confirm_title"),
          tr("console.js.admin.graph.contradictions.retract_confirm_text"),
          tr("console.js.admin.graph.contradictions.retract")
        ).then(function (rv) {
          if (rv !== "confirm") return;
          btn.disabled = true;
          show(out, "busy", tr("console.js.admin.graph.working"));
          request("PATCH", "/api/admin/graph/propositions/" + encodeURIComponent(propId), {
            kb: kbNum,
            action: "retract"
          }).then(function (r) {
            btn.disabled = false;
            if (!r.ok) {
              var msg = errorText(r);
              show(out, "error", msg);
              toast(msg, "danger");
              return;
            }
            toast(tr("console.js.admin.graph.contradictions.retracted"), "ok");
            loadOverview();
          });
        });
      });
    });
  }

  // --- 끊긴 참조 정리 ----------------------------------------------------------

  function cleanupCard() {
    var kbs = state.overview ? state.overview.knowledge_bases : [];
    var body = CUI.field({ label: tr("console.js.admin.graph.kb"), controlHtml: kbSelectHtml("admin-graph-ref-kb", "admin-graph-ref-kb-open", kbs, true, "all") }) +
      CUI.actions(CUI.btn(tr("console.js.admin.graph.ref.check"), { id: "admin-graph-ref-check" }) + CUI.btn(tr("console.js.admin.graph.ref.run"), { id: "admin-graph-ref-run", variant: "danger" }) + CUI.result("admin-graph-ref-result")) +
      '<div id="admin-graph-ref-counts"></div>';
    return CUI.card({ title: tr("console.js.admin.graph.ref.title"), icon: "link", hint: tr("console.js.admin.graph.ref.hint"), bodyHtml: body, split: false, id: "admin-graph-references" });
  }

  function countsHtml(data) {
    var rows = REF_KEYS.map(function (k) { return { label: tr("console.js.admin.graph.ref.key." + k), value: num((data.counts || {})[k] || 0), attrs: { "data-ref-key": k } }; });
    rows.unshift({ label: tr("console.js.admin.graph.ref.total"), valueHtml: "<strong>" + num(data.broken_references) + "</strong>", attrs: { "data-ref-total": data.broken_references } });
    return CUI.notice(esc(tr(data.dry_run ? "console.js.admin.graph.ref.checked" : "console.js.admin.graph.ref.cleaned", { kb: data.kb === "all" ? tr("console.js.admin.graph.kb_all") : data.kb })), data.dry_run ? "info" : "ok", "", { "data-ref-mode": data.dry_run ? "check" : "run" }) + CUI.kv(rows);
  }

  function bindCleanup() {
    bindKbSelectLink("admin-graph-ref-kb", "admin-graph-ref-kb-open");
    var check = document.getElementById("admin-graph-ref-check");
    var run = document.getElementById("admin-graph-ref-run");
    var out = document.getElementById("admin-graph-ref-result");
    var countsEl = document.getElementById("admin-graph-ref-counts");
    function kb() { return document.getElementById("admin-graph-ref-kb").value; }
    check.addEventListener("click", function () {
      check.disabled = true;
      show(out, "busy", tr("console.js.admin.graph.working"));
      request("GET", "/api/admin/graph/references?kb=" + encodeURIComponent(kb())).then(function (r) {
        check.disabled = false;
        if (!r.ok) { show(out, "error", errorText(r)); return; }
        show(out, "ok", "");
        countsEl.innerHTML = countsHtml(r.data);
      });
    });
    run.addEventListener("click", function () {
      var target = kb();
      confirmDialog(tr("console.js.admin.graph.ref.confirm_title"), tr("console.js.admin.graph.ref.confirm_text", { kb: target === "all" ? tr("console.js.admin.graph.kb_all") : target }), tr("console.js.admin.graph.ref.run")).then(function (rv) {
        if (rv !== "confirm") return;
        run.disabled = true;
        show(out, "busy", tr("console.js.admin.graph.working"));
        request("POST", "/api/admin/graph/references/cleanup", { kb: target }).then(function (r) {
          run.disabled = false;
          if (!r.ok) { show(out, "error", errorText(r)); return; }
          show(out, "ok", "");
          countsEl.innerHTML = countsHtml(r.data);
          loadOverview();
        });
      });
    });
  }

  // --- 별칭 교정: settings -------------------------------------------------------

  function numberInput(name, value, attrs) {
    var a = Object.assign({ "class": "pref-input", type: "number", name: name, "data-ac-setting": name, value: value == null ? "" : value }, attrs || {});
    return "<input" + Object.keys(a).map(function (k) { return " " + k + '="' + esc(a[k]) + '"'; }).join("") + ">";
  }

  function settingsCard() {
    var data = state.settings;
    if (!data) return CUI.card({ title: tr("console.js.admin.graph.ac.settings"), icon: "settings", bodyHtml: '<p class="hint">' + esc(tr("console.common.loading")) + "</p>", split: false });
    var s = data.settings;
    var r = data.ranges;
    var body = CUI.toggleRow({ id: "admin-graph-ac-sweep-enabled", label: tr("console.js.admin.graph.ac.sweep_enabled"), desc: tr("console.js.admin.graph.ac.sweep_enabled_hint"), checked: !!s.sweep_enabled, attrs: { "data-ac-setting": "sweep_enabled" } });
    var grid = CUI.field({ label: tr("console.js.admin.graph.ac.interval"), controlHtml: numberInput("sweep_interval_hours", s.sweep_interval_hours, { min: r.sweep_interval_hours[0], max: r.sweep_interval_hours[1], step: 1, required: "required" }) });
    THRESHOLDS.forEach(function (k) {
      grid += CUI.field({ label: tr("console.js.admin.graph.ac." + k), controlHtml: numberInput(k, s[k], { min: 0, max: 1, step: 0.01 }), hint: tr("console.js.admin.graph.ac." + k + "_hint") });
    });
    body += '<p class="hint">' + esc(tr("console.js.admin.graph.ac.thresholds_hint")) + "</p>";
    body += '<div class="console-form-grid">' + grid + "</div>";
    ACTION_CLASSES.forEach(function (cls) {
      var role = s["role." + cls];
      var roleSel = '<select class="pref-input" name="role.' + cls + '" data-ac-setting="role.' + cls + '">' + r.roles.map(function (x) { return '<option value="' + x + '"' + (x === role ? " selected" : "") + ">" + esc(tr("console.js.admin.graph.ac.role." + x)) + "</option>"; }).join("") + "</select>";
      var g = CUI.field({ label: tr("console.js.admin.graph.ac.role"), controlHtml: roleSel }) +
        CUI.field({ label: tr("console.js.admin.graph.ac.required_streak"), controlHtml: numberInput("required_streak." + cls, s["required_streak." + cls], { min: r.required_streak[0], max: r.required_streak[1], step: 1, required: "required" }), hint: tr("console.js.admin.graph.ac.required_streak_hint") }) +
        CUI.field({ label: tr("console.js.admin.graph.ac.run_cap"), controlHtml: numberInput("run_cap." + cls, s["run_cap." + cls], { min: r.run_cap[0], max: r.run_cap[1], step: 1 }), hint: tr("console.js.admin.graph.ac.run_cap_hint") });
      body += "<h3>" + esc(tr("console.js.admin.graph.ac.class." + cls)) + '</h3><div class="console-form-grid" data-ac-class="' + cls + '">' + g + "</div>";
    });
    body += CUI.actions(CUI.btn(tr("console.js.admin.graph.ac.save"), { type: "submit", variant: "accent", id: "admin-graph-ac-save" }) + CUI.result("admin-graph-ac-settings-result"));
    return CUI.card({ tag: "form", title: tr("console.js.admin.graph.ac.settings"), icon: "settings", hint: tr("console.js.admin.graph.ac.settings_hint"), bodyHtml: body, split: false, id: "admin-graph-ac-settings" });
  }

  function bindSettings() {
    var form = document.getElementById("admin-graph-ac-settings");
    if (!form || form.tagName !== "FORM") return;
    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      if (!form.reportValidity()) return;
      var out = document.getElementById("admin-graph-ac-settings-result");
      var current = state.settings.settings;
      var body = {};
      Array.prototype.forEach.call(form.querySelectorAll("[data-ac-setting]"), function (el) {
        var name = el.getAttribute("data-ac-setting");
        var value;
        if (name === "sweep_enabled") value = el.checked;
        else if (el.tagName === "SELECT") value = el.value;
        else if (el.value.trim() === "") value = null;
        else value = THRESHOLDS.indexOf(name) >= 0 ? Number(el.value) : parseInt(el.value, 10);
        if (value !== current[name]) body[name] = value;
      });
      if (!Object.keys(body).length) { show(out, "ok", tr("console.js.admin.graph.ac.nochange")); return; }
      show(out, "busy", tr("console.js.common.saving"));
      request("PUT", "/api/admin/alias-correction/settings", body).then(function (r) {
        if (!r.ok) { show(out, "error", errorText(r) + (r.data && r.data.field ? " (" + r.data.field + ")" : "")); return; }
        state.settings = r.data;
        show(out, "ok", tr("console.js.admin.graph.ac.saved"));
        loadReport();
      });
    });
  }

  // --- 별칭 교정: state and sweep ------------------------------------------------

  // The scope of a sweep: the server gives public numbers and labels (never internal IDs).
  function scopeText(last) {
    var sc = last.scope;
    if (!sc) return last.kb_scope === "all" ? tr("console.js.admin.graph.kb_all") : "—";
    if (sc.all) return tr("console.js.admin.graph.kb_all");
    var parts = (sc.knowledge_bases || []).map(function (k) { return k.label; });
    if (sc.other_personal) parts.push(tr("console.js.admin.graph.other_personal", { count: sc.other_personal }));
    return parts.join(", ") || "—";
  }

  function stateCard() {
    var rep = state.report;
    var kbs = state.overview ? state.overview.knowledge_bases : [];
    var body;
    if (!rep) body = '<p class="hint">' + esc(tr("console.common.loading")) + "</p>";
    else {
      var last = rep.last_sweep;
      var circuit = rep.circuit || {};
      var rows = [
        { label: tr("console.js.admin.graph.ac.running"), valueHtml: CUI.pill(tr(rep.running ? "console.js.admin.graph.ac.running_yes" : "console.js.admin.graph.ac.running_no"), rep.running ? "warn" : "neutral", "", { "data-ac-running": rep.running ? "1" : "0" }) },
        { label: tr("console.js.admin.graph.ac.circuit"), valueHtml: CUI.pill(tr(circuit.open ? "console.js.admin.graph.ac.circuit_open" : "console.js.admin.graph.ac.circuit_closed", { seconds: circuit.open_for_s || 0 }), circuit.open ? "danger" : "ok") }
      ];
      if (last) {
        rows.push({ label: tr("console.js.admin.graph.ac.last_sweep"), valueHtml: '<span data-ac-last-sweep="' + esc(last.id) + '">#' + esc(last.id) + " · " + esc(tr("console.js.admin.graph.ac.trigger." + last.trigger)) + ' · <span data-ac-last-scope>' + esc(scopeText(last)) + "</span></span>" });
        rows.push({ label: tr("console.js.admin.graph.ac.started"), value: when(last.started_at) });
        rows.push({ label: tr("console.js.admin.graph.ac.finished"), value: last.finished_at ? when(last.finished_at) : tr("console.js.admin.graph.ac.not_finished") });
        rows.push({ label: tr("console.js.admin.graph.ac.requests"), value: tr("console.js.admin.graph.ac.requests_value", { requests: num(last.requests), tokens: num(last.input_tokens), errors: num(last.errors), auto: num(last.auto_applied) }) });
      } else {
        rows.push({ label: tr("console.js.admin.graph.ac.last_sweep"), valueHtml: '<span data-ac-last-sweep="none">' + esc(tr("console.js.admin.graph.ac.no_sweep")) + "</span>" });
      }
      body = CUI.kv(rows);
    }
    body += CUI.field({ label: tr("console.js.admin.graph.kb"), controlHtml: kbSelectHtml("admin-graph-ac-sweep-kb", "admin-graph-ac-sweep-kb-open", kbs, true, "all") });
    body += CUI.actions(CUI.btn(tr("console.js.admin.graph.ac.sweep_now"), { id: "admin-graph-ac-sweep", variant: "accent", disabled: !!(rep && rep.running) }) + CUI.result("admin-graph-ac-sweep-result"));
    return CUI.card({ title: tr("console.js.admin.graph.ac.state"), icon: "pulse", hint: tr("console.js.admin.graph.ac.state_hint"), bodyHtml: body, split: false, id: "admin-graph-ac-state" });
  }

  function bindSweep() {
    bindKbSelectLink("admin-graph-ac-sweep-kb", "admin-graph-ac-sweep-kb-open");
    var btn = document.getElementById("admin-graph-ac-sweep");
    if (!btn) return;
    btn.addEventListener("click", function () {
      var out = document.getElementById("admin-graph-ac-sweep-result");
      var before = state.report && state.report.last_sweep ? state.report.last_sweep.id : 0;
      btn.disabled = true;
      show(out, "busy", tr("console.js.admin.graph.ac.sweep_started"));
      request("POST", "/api/admin/alias-correction/sweep", { kb: document.getElementById("admin-graph-ac-sweep-kb").value }).then(function (r) {
        if (!r.ok) { btn.disabled = false; show(out, "error", errorText(r)); return; }
        if (r.data && r.data.no_key) show(out, "busy", tr("console.js.admin.graph.ac.sweep_no_key"));
        pollSweep(before);
      });
    });
  }

  // The sweep runs in a thread of the server: ask for the report until a newer sweep is finished.
  // The request of the sweep took the lock of the server, thus "not running" without a newer finished sweep means that the thread failed. After POLL_LIMIT_MS the page stops asking.
  function pollSweep(before) {
    if (state.polling) return;
    state.polling = true;
    var deadline = Date.now() + POLL_LIMIT_MS;
    function out() { return document.getElementById("admin-graph-ac-sweep-result"); }
    var tick = function () {
      request("GET", "/api/admin/alias-correction/report").then(function (r) {
        if (!r.ok && r.status) {
          state.polling = false;
          show(out(), "error", errorText(r));
          return;
        }
        var rep = r.ok ? r.data : null;
        var last = rep && rep.last_sweep;
        if (rep && !rep.running) {
          state.polling = false;
          state.report = rep;
          renderTop();
          if (last && last.id > before && last.finished_at) {
            show(out(), "ok", tr("console.js.admin.graph.ac.sweep_done", { id: last.id, requests: last.requests, auto: last.auto_applied }));
            document.dispatchEvent(new CustomEvent("claire:alias-correction-changed"));
            loadOverview();
            renderBottom();
          } else {
            show(out(), "error", tr("console.js.admin.graph.ac.sweep_failed"));
          }
          return;
        }
        if (Date.now() >= deadline) {
          state.polling = false;
          show(out(), "error", tr("console.js.admin.graph.ac.sweep_timeout", { minutes: Math.round(POLL_LIMIT_MS / 60000) }));
          return;
        }
        root.setTimeout(tick, POLL_MS);
      });
    };
    root.setTimeout(tick, POLL_MS);
  }

  // --- 별칭 교정: report ----------------------------------------------------------

  function reportCard() {
    var rep = state.report;
    if (!rep) return CUI.card({ title: tr("console.js.admin.graph.ac.report"), icon: "chart", bodyHtml: '<p class="hint">' + esc(tr("console.common.loading")) + "</p>", split: false });
    var rows = "";
    ACTION_CLASSES.forEach(function (cls) {
      var c = rep.classes[cls] || { models: {} };
      Object.keys(c.models).forEach(function (model) {
        var m = c.models[model];
        rows += '<tr data-ac-report="' + esc(cls) + '"><td>' + esc(tr("console.js.admin.graph.ac.class." + cls)) + " · " + esc(tr("console.js.admin.graph.ac.role." + c.role)) + '</td><td><code class="pref-mono">' + esc(model) + '</code></td><td data-ac-streak="' + esc(cls) + '">' + esc(m.streak) + " / " + esc(m.required_streak == null ? "—" : m.required_streak) + "</td><td>" + esc(m.labels) + "</td><td>" + esc(m.correct) + " / " + esc(m.wrong) + "</td><td>" + esc(m.precision == null ? "—" : m.precision) + "</td><td>" + esc(m.precision_low95 == null ? "—" : m.precision_low95) + "</td><td>" + esc(m.required_streak_low95 == null ? "—" : m.required_streak_low95) + "</td></tr>";
      });
    });
    var headers = [tr("console.js.admin.graph.ac.col.class"), tr("console.js.admin.graph.ac.col.model"), tr("console.js.admin.graph.ac.col.streak"), tr("console.js.admin.graph.ac.col.labels"), tr("console.js.admin.graph.ac.col.correct_wrong"), tr("console.js.admin.graph.ac.col.precision"), tr("console.js.admin.graph.ac.col.low95"), tr("console.js.admin.graph.ac.col.n_low95")];
    var proposals = Object.keys(rep.proposals || {}).map(function (k) { return tr("console.js.ac.proposal." + k) + " " + rep.proposals[k]; }).join(", ") || "—";
    var body = CUI.table({ headers: headers, bodyHtml: rows, ariaLabel: tr("console.js.admin.graph.ac.report") }) +
      CUI.kv([
        { label: tr("console.js.admin.graph.ac.proposals"), value: proposals },
        { label: tr("console.js.admin.graph.ac.input_tokens"), value: num(rep.input_tokens) }
      ]);
    return CUI.card({ title: tr("console.js.admin.graph.ac.report"), icon: "chart", hint: tr("console.js.admin.graph.ac.report_hint"), bodyHtml: body, split: false, id: "admin-graph-ac-report" });
  }

  // --- 엔티티 쌍 검토 현황 --------------------------------------------------------

  function pairCard() {
    var p = state.pair;
    var body;
    if (!p) body = '<p class="hint">' + esc(tr("console.common.loading")) + "</p>";
    else if (p.error) body = CUI.notice(esc(p.error), "danger");
    else {
      var items = p.items || {};
      var gate = p.gate || {};
      var alias = p.alias_collision || {};
      body = CUI.kv([
        { label: tr("console.js.admin.graph.pair.items"), value: tr("console.js.admin.graph.pair.items_value", { total: num(items.total), consensus: num(items.with_consensus), positives: num(items.positives) }) },
        { label: tr("console.js.admin.graph.pair.gate"), value: tr("console.js.admin.graph.pair.gate_value", { now: num(gate.positives_now), needed: num(gate.positives_needed_with_zero_errors) }) },
        { label: tr("console.js.admin.graph.pair.verdicts"), value: num((p.verdicts || {}).total) },
        { label: tr("console.js.admin.graph.pair.jev"), value: Object.keys(p.jev_by_model || {}).join(", ") || "—" },
        { label: tr("console.js.admin.graph.pair.alias"), value: tr("console.js.admin.graph.pair.alias_value", { total: num(alias.total), consensus: num(alias.with_consensus), same: num(alias.positives) }) }
      ], { "data-graph-pair": "1" });
    }
    return CUI.card({ title: tr("console.js.admin.graph.pair.title"), icon: "users", hint: tr("console.js.admin.graph.pair.hint"), bodyHtml: body, split: false, id: "admin-graph-pair" });
  }

  // --- 문서 병합 ----------------------------------------------------------------

  function dmNumberInput(name, value, attrs) {
    var a = Object.assign({ "class": "pref-input", type: "number", name: name, "data-dm-setting": name, value: value == null ? "" : value }, attrs || {});
    return "<input" + Object.keys(a).map(function (k) { return " " + k + '="' + esc(a[k]) + '"'; }).join("") + ">";
  }

  function dmSweepStateHtml(rep, kbs) {
    var html = "";
    if (!rep) {
      html += '<p class="hint">' + esc(tr("console.common.loading")) + "</p>";
    } else {
      var last = rep.last_sweep;
      var circuit = rep.circuit || {};
      var rows = [
        { label: tr("console.js.admin.graph.dm.running"), valueHtml: CUI.pill(tr(rep.running ? "console.js.admin.graph.ac.running_yes" : "console.js.admin.graph.ac.running_no"), rep.running ? "warn" : "neutral", "", { "data-dm-running": rep.running ? "1" : "0" }) },
        { label: tr("console.js.admin.graph.dm.circuit"), valueHtml: CUI.pill(tr(circuit.open ? "console.js.admin.graph.dm.circuit_open" : "console.js.admin.graph.ac.circuit_closed"), circuit.open ? "danger" : "ok") }
      ];
      if (last) {
        rows.push({ label: tr("console.js.admin.graph.dm.last_sweep"), valueHtml: '<span data-dm-last-sweep="' + esc(last.id) + '">#' + esc(last.id) + " · " + esc(last.trigger || "—") + " · " + esc(scopeText(last)) + "</span>" });
        rows.push({ label: tr("console.js.admin.graph.ac.started"), value: when(last.started_at) });
        rows.push({ label: tr("console.js.admin.graph.ac.finished"), value: last.finished_at ? when(last.finished_at) : tr("console.js.admin.graph.ac.not_finished") });
        if (last.status) rows.push({ label: tr("console.common.status"), value: last.status });
      } else {
        rows.push({ label: tr("console.js.admin.graph.dm.last_sweep"), valueHtml: '<span data-dm-last-sweep="none">' + esc(tr("console.js.admin.graph.ac.no_sweep")) + "</span>" });
      }
      html += CUI.kv(rows);
    }
    html += CUI.field({ label: tr("console.js.admin.graph.kb"), controlHtml: kbSelectHtml("admin-graph-dm-sweep-kb", "admin-graph-dm-sweep-kb-open", kbs, true, "all") });
    html += CUI.actions(CUI.btn(tr("console.js.admin.graph.dm.sweep_now"), { id: "admin-graph-dm-sweep", variant: "accent", disabled: !!(rep && rep.running) }) + CUI.result("admin-graph-dm-sweep-result"));
    return "<h3>" + esc(tr("console.js.admin.graph.dm.sweep_section")) + "</h3>" + html;
  }

  function dmReportHtml(rep) {
    if (!rep) return "<h3>" + esc(tr("console.js.admin.graph.dm.report_section")) + '</h3><p class="hint">' + esc(tr("console.common.loading")) + "</p>";
    var kinds = rep.kinds || rep.labels || {};
    var rows = DM_KINDS.map(function (k) {
      var item = kinds[k] || {};
      var totalLabels = item.labels != null ? item.labels : ((item.correct || 0) + (item.wrong || 0));
      return '<tr data-dm-report="' + esc(k) + '"><td>' + esc(tr("console.js.doc_merge.kind." + k)) + "</td><td>" + num(totalLabels) + "</td><td>" + num(item.correct || 0) + " / " + num(item.wrong || 0) + "</td><td>" + esc(item.precision == null ? "—" : Number(item.precision).toFixed(4)) + "</td><td>" + esc(item.precision_low95 == null ? "—" : Number(item.precision_low95).toFixed(4)) + "</td><td>" + num(item.open || 0) + " / " + num(item.invalid || 0) + "</td></tr>";
    }).join("");
    var headers = [
      tr("console.js.admin.graph.dm.col.kind"),
      tr("console.js.admin.graph.ac.col.labels"),
      tr("console.js.admin.graph.ac.col.correct_wrong"),
      tr("console.js.admin.graph.ac.col.precision"),
      tr("console.js.admin.graph.ac.col.low95"),
      tr("console.js.admin.graph.dm.col.open_invalid")
    ];
    return "<h3>" + esc(tr("console.js.admin.graph.dm.report_section")) + "</h3>" +
      CUI.table({ headers: headers, bodyHtml: rows, ariaLabel: tr("console.js.admin.graph.dm.report_section") });
  }

  function dmCountsHtml(rep) {
    if (!rep) return "<h3>" + esc(tr("console.js.admin.graph.dm.counts_section")) + '</h3><p class="hint">' + esc(tr("console.common.loading")) + "</p>";
    var kbs = rep.knowledge_bases || [];
    var rows = kbs.map(function (k) {
      return '<tr data-dm-kb="' + esc(k.kb) + '"><td><a href="/kb/' + esc(k.kb) + '/" target="_blank" rel="noopener noreferrer"><strong>' + esc(k.label) + ' ↗</strong></a> ' + CUI.pill(tr("console.js.admin.graph.kind." + k.kind), "neutral") + "</td><td>" + num(k.open_candidates) + "</td><td>" + num(k.open_proposals) + "</td><td>" + num(k.open_merges) + "</td><td>" + num(k.split_merges) + "</td></tr>";
    }).join("");
    var op = rep.other_personal || {};
    rows += '<tr data-dm-kb="other-personal"><td>' + esc(tr("console.js.admin.graph.other_personal", { count: op.knowledge_bases || 0 })) + "</td><td>" + num(op.open_candidates || 0) + "</td><td>" + num(op.open_proposals || 0) + "</td><td>" + num(op.open_merges || 0) + "</td><td>" + num(op.split_merges || 0) + "</td></tr>";
    var headers = [
      tr("console.js.admin.graph.col.kb"),
      tr("console.js.admin.graph.dm.col.open_candidates"),
      tr("console.js.admin.graph.dm.col.open_proposals"),
      tr("console.js.admin.graph.dm.col.open_merges"),
      tr("console.js.admin.graph.dm.col.split_merges")
    ];
    return "<h3>" + esc(tr("console.js.admin.graph.dm.counts_section")) + "</h3>" +
      CUI.table({ headers: headers, bodyHtml: rows, ariaLabel: tr("console.js.admin.graph.dm.counts_section") });
  }

  function dmSettingsHtml() {
    var data = state.dmSettings;
    if (!data) return "<h3>" + esc(tr("console.js.admin.graph.dm.settings_section")) + '</h3><p class="hint">' + esc(tr("console.common.loading")) + "</p>";
    var s = data.settings || {};
    var r = data.ranges || {};
    var toggle = CUI.toggleRow({
      id: "admin-graph-dm-sweep-enabled",
      label: tr("console.js.admin.graph.ac.sweep_enabled"),
      desc: tr("console.js.admin.graph.dm.sweep_enabled_hint"),
      checked: !!s.sweep_enabled,
      attrs: { "data-dm-setting": "sweep_enabled" }
    });
    var grid = "";
    DM_INT_SETTINGS.forEach(function (name) {
      var bounds = r[name] || [0, 100000];
      grid += CUI.field({
        label: tr("console.js.admin.graph.dm.setting." + name),
        controlHtml: dmNumberInput(name, s[name], { min: bounds[0], max: bounds[1], step: 1, required: "required" })
      });
    });
    DM_FLOAT_SETTINGS.forEach(function (pair) {
      var name = pair[0];
      var step = pair[1];
      var bounds = r[name] || [0, 1];
      grid += CUI.field({
        label: tr("console.js.admin.graph.dm.setting." + name),
        controlHtml: dmNumberInput(name, s[name], { min: bounds[0], max: bounds[1], step: step, required: "required" })
      });
    });
    return "<h3>" + esc(tr("console.js.admin.graph.dm.settings_section")) + "</h3>" +
      '<form id="admin-graph-dm-settings-form">' + toggle + '<div class="console-form-grid">' + grid + "</div>" +
      CUI.actions(CUI.btn(tr("console.js.admin.graph.ac.save"), { type: "submit", variant: "accent", id: "admin-graph-dm-save" }) + CUI.result("admin-graph-dm-settings-result")) +
      "</form>";
  }

  function docMergeCard() {
    var rep = state.dmReport;
    var kbs = state.overview ? state.overview.knowledge_bases : [];
    var body = dmSweepStateHtml(rep, kbs) + dmReportHtml(rep) + dmCountsHtml(rep) + dmSettingsHtml();
    return CUI.card({
      title: tr("console.js.admin.graph.dm.title"),
      icon: "merge",
      hint: tr("console.js.admin.graph.dm.hint"),
      bodyHtml: body,
      split: false,
      id: "admin-graph-doc-merge"
    });
  }

  function pollDocMergeSweep(before) {
    if (state.dmPolling) return;
    state.dmPolling = true;
    var deadline = Date.now() + POLL_LIMIT_MS;
    function out() { return document.getElementById("admin-graph-dm-sweep-result"); }
    var tick = function () {
      request("GET", "/api/admin/graph/document-merge/report").then(function (r) {
        if (!r.ok && r.status) {
          state.dmPolling = false;
          show(out(), "error", errorText(r));
          return;
        }
        var rep = r.ok ? r.data : null;
        var last = rep && rep.last_sweep;
        if (rep && !rep.running) {
          state.dmPolling = false;
          state.dmReport = rep;
          renderBottom();
          if (last && last.id > before && last.finished_at) {
            show(out(), "ok", tr("console.js.admin.graph.dm.sweep_done", { id: last.id }));
            document.dispatchEvent(new CustomEvent("claire:document-merge-changed"));
            loadOverview();
          } else {
            show(out(), "error", tr("console.js.admin.graph.ac.sweep_failed"));
          }
          return;
        }
        if (Date.now() >= deadline) {
          state.dmPolling = false;
          show(out(), "error", tr("console.js.admin.graph.ac.sweep_timeout", { minutes: Math.round(POLL_LIMIT_MS / 60000) }));
          return;
        }
        root.setTimeout(tick, POLL_MS);
      });
    };
    root.setTimeout(tick, POLL_MS);
  }

  function bindDocMerge() {
    bindKbSelectLink("admin-graph-dm-sweep-kb", "admin-graph-dm-sweep-kb-open");
    var form = document.getElementById("admin-graph-dm-settings-form");
    if (form) {
      form.addEventListener("submit", function (ev) {
        ev.preventDefault();
        if (!form.reportValidity()) return;
        var out = document.getElementById("admin-graph-dm-settings-result");
        var current = (state.dmSettings && state.dmSettings.settings) || {};
        var body = {};
        Array.prototype.forEach.call(form.querySelectorAll("[data-dm-setting]"), function (el) {
          var name = el.getAttribute("data-dm-setting");
          var value;
          if (name === "sweep_enabled") value = el.checked;
          else if (DM_INT_SETTINGS.indexOf(name) >= 0) value = parseInt(el.value, 10);
          else value = Number(el.value);
          if (value !== current[name]) body[name] = value;
        });
        if (!Object.keys(body).length) { show(out, "ok", tr("console.js.admin.graph.ac.nochange")); return; }
        show(out, "busy", tr("console.js.common.saving"));
        request("PUT", "/api/admin/graph/document-merge/settings", body).then(function (r) {
          if (!r.ok) { show(out, "error", errorText(r) + (r.data && r.data.field ? " (" + r.data.field + ")" : "")); return; }
          state.dmSettings = r.data;
          show(out, "ok", tr("console.js.admin.graph.ac.saved"));
        });
      });
    }
    var btn = document.getElementById("admin-graph-dm-sweep");
    if (btn) {
      btn.addEventListener("click", function () {
        var out = document.getElementById("admin-graph-dm-sweep-result");
        var before = state.dmReport && state.dmReport.last_sweep ? state.dmReport.last_sweep.id : 0;
        btn.disabled = true;
        show(out, "busy", tr("console.js.admin.graph.ac.sweep_started"));
        request("POST", "/api/admin/graph/document-merge/sweep", { kb: document.getElementById("admin-graph-dm-sweep-kb").value }).then(function (r) {
          if (!r.ok) { btn.disabled = false; show(out, "error", errorText(r)); return; }
          if (r.data && r.data.no_key) show(out, "busy", tr("console.js.admin.graph.dm.sweep_no_key"));
          pollDocMergeSweep(before);
        });
      });
    }
  }

  // --- TBox 온톨로지 스키마 ------------------------------------------------------

  function tboxClassHierarchyHtml(classes) {
    var byName = {};
    var children = {};
    classes.forEach(function (c) {
      byName[c.name] = c;
      children[c.name] = [];
    });
    var roots = [];
    classes.forEach(function (c) {
      if (c.parent && byName[c.parent]) children[c.parent].push(c);
      else roots.push(c);
    });
    var items = [];
    function walk(node, depth) {
      var selected = state.schemaSelectedClass === node.name;
      var pathText = (node.ancestors && node.ancestors.length) ? node.ancestors.join(" → ") + " → " + node.name : tr("console.js.admin.graph.tbox_schema_root");
      var pills = (node.is_abstract ? " " + CUI.pill(tr("console.js.admin.graph.tbox_schema_abstract"), "neutral") : "") +
        (node.is_generic ? " " + CUI.pill(tr("console.js.admin.graph.tbox_schema_generic"), "accent") : "");
      var disjoints = (node.disjoint_with || []).length
        ? node.disjoint_with.map(function (d) { return CUI.pill(d, "warn"); }).join(" ")
        : esc(tr("console.js.admin.graph.tbox_schema_no_disjoint"));
      items.push(
        '<li class="console-tbox-node" style="--tbox-depth:' + depth + '" data-tbox-class="' + esc(node.name) + '" data-selected="' + (selected ? "true" : "false") + '">' +
        '<div class="console-tbox-head"><button type="button" class="pref-btn pref-btn-sm" data-tbox-pick-class="' + esc(node.name) + '"><strong>' + esc(node.name) + '</strong></button><span class="hint">' + esc(pathText) + "</span>" + pills + "</div>" +
        '<div class="console-contra-meta"><span>' + esc(tr("console.js.admin.graph.tbox_schema_disjoint")) + ":</span> " + disjoints + "</div>" +
        (node.description ? '<p class="hint">' + esc(node.description) + "</p>" : "") +
        "</li>"
      );
      (children[node.name] || []).forEach(function (ch) { walk(ch, depth + 1); });
    }
    roots.forEach(function (r) { walk(r, 0); });
    return '<ul class="console-tbox-tree" id="admin-graph-tbox-classes">' + items.join("") + "</ul>";
  }

  function tboxRelationRowsHtml(relations, query) {
    var q = String(query || "").trim().toLowerCase();
    var filtered = q ? relations.filter(function (r) {
      var hay = [r.name, r.parent || "", (r.domain_types || []).join(" "), (r.range_types || []).join(" "), r.description || ""].join(" ").toLowerCase();
      return hay.indexOf(q) !== -1;
    }) : relations;
    return filtered.map(function (r) {
      var domRng = ((r.domain_types || []).join(", ") || "*") + " → " + ((r.range_types || []).join(", ") || "*");
      var axioms = [];
      if (r.symmetric) axioms.push(CUI.pill(tr("console.js.admin.graph.tbox_schema_axiom_symmetric"), "accent"));
      if (r.transitive) axioms.push(CUI.pill(tr("console.js.admin.graph.tbox_schema_axiom_transitive"), "ok"));
      if (r.acyclic) axioms.push(CUI.pill(tr("console.js.admin.graph.tbox_schema_axiom_acyclic"), "neutral"));
      if (r.exclusive_temporal) axioms.push(CUI.pill(tr("console.js.admin.graph.tbox_schema_axiom_exclusive_temporal"), "warn"));
      if (r.inverse_of) axioms.push(CUI.pill("inverse: " + r.inverse_of, "neutral"));
      var disjoints = (r.disjoint_with || []).length
        ? r.disjoint_with.map(function (d) { return CUI.pill(d, "warn"); }).join(" ")
        : esc(tr("console.js.admin.graph.tbox_schema_no_disjoint"));
      return '<tr data-tbox-relation="' + esc(r.name) + '"><td><strong>' + esc(r.name) + "</strong>" + (r.description ? '<div class="hint">' + esc(r.description) + "</div>" : "") + "</td><td>" + esc(r.parent || "—") + "</td><td>" + esc(domRng) + "</td><td>" + (axioms.join(" ") || "—") + "</td><td>" + disjoints + "</td></tr>";
    }).join("");
  }

  function tboxSchemaCard() {
    var schema = state.tboxSchema;
    if (!schema) return CUI.card({ title: tr("console.js.admin.graph.tbox_schema_title"), icon: "book", bodyHtml: '<p class="hint">' + esc(tr("console.common.loading")) + "</p>", split: false, id: "admin-graph-tbox-schema" });
    var classes = schema.classes || [];
    var relations = schema.relations || [];
    var toggleBtns = CUI.actions(
      CUI.btn(tr("console.js.admin.graph.tbox_schema_classes", { count: classes.length }), { sm: true, variant: state.schemaTab === "classes" ? "accent" : "", attrs: { "data-tbox-schema-tab": "classes", "aria-pressed": state.schemaTab === "classes" ? "true" : "false" } }) +
      CUI.btn(tr("console.js.admin.graph.tbox_schema_relations", { count: relations.length }), { sm: true, variant: state.schemaTab === "relations" ? "accent" : "", attrs: { "data-tbox-schema-tab": "relations", "aria-pressed": state.schemaTab === "relations" ? "true" : "false" } })
    );
    var content = "";
    if (state.schemaTab === "classes") {
      content = tboxClassHierarchyHtml(classes);
    } else {
      var headers = [
        tr("console.js.admin.graph.tbox_schema_col_relation"),
        tr("console.js.admin.graph.tbox_schema_col_parent"),
        tr("console.js.admin.graph.tbox_schema_col_domain_range"),
        tr("console.js.admin.graph.tbox_schema_col_axioms"),
        tr("console.js.admin.graph.tbox_schema_col_disjoint")
      ];
      content = CUI.field({ id: "admin-graph-tbox-rel-search", label: tr("console.js.admin.graph.tbox_schema_search"), controlHtml: '<input id="admin-graph-tbox-rel-search" class="pref-input" type="search" value="' + esc(state.schemaRelQuery) + '" placeholder="' + esc(tr("console.js.admin.graph.tbox_schema_search")) + '"/>' }) +
        CUI.table({ headers: headers, bodyHtml: tboxRelationRowsHtml(relations, state.schemaRelQuery), tbodyId: "admin-graph-tbox-rel-tbody", ariaLabel: tr("console.js.admin.graph.tbox_schema_title") });
    }
    return CUI.card({
      id: "admin-graph-tbox-schema",
      icon: "book",
      title: tr("console.js.admin.graph.tbox_schema_title"),
      badgeHtml: schema.version ? CUI.pill(schema.version, "neutral") : "",
      hint: tr("console.js.admin.graph.tbox_schema_hint"),
      bodyHtml: toggleBtns + content,
      split: false
    });
  }

  function bindTboxSchema() {
    var card = document.getElementById("admin-graph-tbox-schema");
    if (!card) return;
    card.querySelectorAll("[data-tbox-schema-tab]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        state.schemaTab = btn.getAttribute("data-tbox-schema-tab") || "classes";
        card.outerHTML = tboxSchemaCard();
        bindTboxSchema();
      });
    });
    card.querySelectorAll("[data-tbox-pick-class]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var name = btn.getAttribute("data-tbox-pick-class") || "";
        state.schemaSelectedClass = state.schemaSelectedClass === name ? "" : name;
        card.querySelectorAll("[data-tbox-class]").forEach(function (li) {
          li.setAttribute("data-selected", li.getAttribute("data-tbox-class") === state.schemaSelectedClass ? "true" : "false");
        });
      });
    });
    var search = document.getElementById("admin-graph-tbox-rel-search");
    if (search) {
      search.addEventListener("input", function () {
        state.schemaRelQuery = search.value || "";
        var tbody = document.getElementById("admin-graph-tbox-rel-tbody");
        if (tbody && state.tboxSchema) {
          tbody.innerHTML = tboxRelationRowsHtml(state.tboxSchema.relations || [], state.schemaRelQuery);
        }
      });
    }
  }

  // --- render and load -----------------------------------------------------------

  var topHost = null;
  var bottomHost = null;

  function renderTop() {
    if (!topHost) return;
    var refCounts = document.getElementById("admin-graph-ref-counts");
    var keptRef = refCounts ? refCounts.innerHTML : "";
    var tboxOut = document.getElementById("admin-graph-tbox-output");
    var keptTbox = tboxOut ? tboxOut.innerHTML : "";
    topHost.innerHTML = overviewCard() + tboxReconcileCard() + contradictionsCard() + cleanupCard() + settingsCard() + stateCard();
    document.getElementById("admin-graph-ref-counts").innerHTML = keptRef;
    document.getElementById("admin-graph-tbox-output").innerHTML = keptTbox;
    bindTboxReconcile();
    bindContradictions();
    bindCleanup();
    bindSettings();
    bindSweep();
  }

  function renderBottom() {
    if (!bottomHost) return;
    bottomHost.innerHTML = reportCard() + pairCard() + docMergeCard() + tboxSchemaCard();
    bindDocMerge();
    bindTboxSchema();
  }

  function loadOverview() {
    return request("GET", "/api/admin/graph/overview").then(function (r) {
      if (r.ok) state.overview = r.data;
      var card = document.getElementById("admin-graph-overview");
      if (card && state.overview) card.outerHTML = overviewCard();
      var contraCard = document.getElementById("admin-graph-contradictions");
      if (contraCard && state.overview) {
        contraCard.outerHTML = contradictionsCard();
        bindContradictions();
      }
      return r;
    });
  }

  function loadReport() {
    return request("GET", "/api/admin/alias-correction/report").then(function (r) {
      if (r.ok) state.report = r.data;
      var card = document.getElementById("admin-graph-ac-report");
      if (card && state.report) card.outerHTML = reportCard();
      return r;
    });
  }

  function init() {
    topHost = document.querySelector('[data-console-host="admin-graph"]');
    bottomHost = document.querySelector('[data-console-host="admin-graph-more"]');
    if (!topHost) return;
    Promise.all([
      request("GET", "/api/admin/graph/overview"),
      request("GET", "/api/admin/alias-correction/settings"),
      request("GET", "/api/admin/alias-correction/report"),
      request("GET", "/api/admin/pair-review/report"),
      request("GET", "/api/admin/graph/document-merge/settings"),
      request("GET", "/api/admin/graph/document-merge/report"),
      request("GET", "/api/admin/graph/tbox/schema")
    ]).then(function (all) {
      if (all[0].ok) state.overview = all[0].data;
      if (all[1].ok) state.settings = all[1].data;
      if (all[2].ok) state.report = all[2].data;
      state.pair = all[3].ok ? all[3].data : { error: errorText(all[3]) };
      if (all[4].ok) state.dmSettings = all[4].data;
      if (all[5].ok) state.dmReport = all[5].data;
      if (all[6].ok) state.tboxSchema = all[6].data;
      renderTop();
      renderBottom();
      if (!all[1].ok) {
        var card = document.getElementById("admin-graph-ac-settings");
        if (card) card.insertAdjacentHTML("beforeend", CUI.notice(esc(errorText(all[1])), "danger"));
      }
      if (!all[4].ok) {
        var dmCard = document.getElementById("admin-graph-doc-merge");
        if (dmCard) dmCard.insertAdjacentHTML("beforeend", CUI.notice(esc(errorText(all[4])), "danger"));
      }
      if (state.report && state.report.running) {
        // An unfinished last row is the running sweep; else the running sweep has no row yet.
        var last = state.report.last_sweep;
        pollSweep(last ? (last.finished_at ? last.id : last.id - 1) : 0);
      }
      if (state.dmReport && state.dmReport.running) {
        var dmLast = state.dmReport.last_sweep;
        pollDocMergeSweep(dmLast ? (dmLast.finished_at ? dmLast.id : dmLast.id - 1) : 0);
      }
    });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})(window);

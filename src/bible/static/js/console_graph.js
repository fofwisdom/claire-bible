/* The console section /admin/graph (그래프 정비, ALIAS_CORRECTION_DESIGN.md Section 11.2): the cards 개요, 끊긴 참조 정리, 별칭 교정 (settings, state and "지금 점검", report), 엔티티 쌍 검토 현황, and 근사 중복 병합.
 * The case list and the case view are in console_alias_correction.js. Each text is a catalog key.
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
    kbs.forEach(function (k) { opts.push([k.kb, k.label + " (" + k.kb + ")"]); });
    return opts.map(function (o) { return '<option value="' + esc(o[0]) + '"' + (o[0] === selected ? " selected" : "") + ">" + esc(o[1]) + "</option>"; }).join("");
  }

  function confirmDialog(title, text, submitLabel) {
    return root.ClaireUi.openDialog({ title: title, icon: "warning", bodyHtml: '<p>' + esc(text) + "</p>", submitLabel: submitLabel, danger: true });
  }

  var state = { overview: null, settings: null, report: null, pair: null, polling: false };

  // --- 개요 -------------------------------------------------------------------

  function openCases(oc) { return CLASSES.map(function (c) { return num((oc || {})[c] || 0); }).join(" / "); }

  function overviewCard() {
    var o = state.overview;
    if (!o) return CUI.card({ title: tr("console.js.admin.graph.overview"), icon: "chart", bodyHtml: '<p class="hint">' + esc(tr("console.common.loading")) + "</p>", split: false });
    var rows = o.knowledge_bases.map(function (k) {
      return '<tr data-graph-kb="' + esc(k.kb) + '"><td><strong>' + esc(k.label) + '</strong> <code class="pref-mono">' + esc(k.kb) + "</code> " + CUI.pill(tr("console.js.admin.graph.kind." + k.kind), "neutral") + "</td><td>" + num(k.entities) + "</td><td>" + num(k.relations) + '</td><td data-graph-broken="' + esc(k.kb) + '">' + num(k.broken_references) + "</td><td>" + openCases(k.open_cases) + '</td><td data-graph-contradictions="' + esc(k.kb) + '">' + num(k.contradictions || 0) + "</td><td>" + num(k.auto_corrections_7d) + "</td></tr>";
    }).join("");
    var op = o.other_personal;
    rows += '<tr data-graph-kb="other-personal"><td>' + esc(tr("console.js.admin.graph.other_personal", { count: op.knowledge_bases })) + "</td><td>" + num(op.entities) + "</td><td>" + num(op.relations) + "</td><td>" + num(op.broken_references) + "</td><td>" + openCases(op.open_cases) + "</td><td>" + num(op.contradictions || 0) + "</td><td>" + num(op.auto_corrections_7d) + "</td></tr>";
    var headers = [tr("console.js.admin.graph.col.kb"), tr("console.js.admin.graph.col.entities"), tr("console.js.admin.graph.col.relations"), tr("console.js.admin.graph.col.broken"), tr("console.js.admin.graph.col.open_cases"), tr("console.js.admin.graph.col.contradictions"), tr("console.js.admin.graph.col.auto_7d")];
    return CUI.card({ title: tr("console.js.admin.graph.overview"), icon: "chart", hint: tr("console.js.admin.graph.overview_hint"), bodyHtml: CUI.table({ headers: headers, bodyHtml: rows, ariaLabel: tr("console.js.admin.graph.overview") }), split: false, id: "admin-graph-overview" });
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
        var propSummary = (g.propositions || []).map(function (p) {
          return esc(p.subject) + " " + esc(p.predicate) + (p.object ? " -> " + esc(p.object) : (p.literal_text ? ": " + esc(p.literal_text) : ""));
        }).join(" ; ");
        return '<tr data-contradiction-group="' + esc(g.group_id) + '" data-contradiction-kb="' + esc(g.kb) + '"><td><strong>' + esc(g.kb_label) + '</strong> <code class="pref-mono">' + esc(g.kb) + '</code></td><td><code class="pref-mono">' + esc(g.group_id) + "</code></td><td>" + propSummary + "</td></tr>";
      }).join("");
      body = CUI.table({ headers: [tr("console.js.admin.graph.contradictions.col.kb"), tr("console.js.admin.graph.contradictions.col.group"), tr("console.js.admin.graph.contradictions.col.propositions")], bodyHtml: rows, ariaLabel: tr("console.js.admin.graph.contradictions.title") });
    }
    return CUI.card({ title: tr("console.js.admin.graph.contradictions.title"), icon: "warning", hint: tr("console.js.admin.graph.contradictions.hint"), bodyHtml: body, split: false, id: "admin-graph-contradictions" });
  }

  // --- 끊긴 참조 정리 ----------------------------------------------------------

  function cleanupCard() {
    var kbs = state.overview ? state.overview.knowledge_bases : [];
    var body = CUI.field({ label: tr("console.js.admin.graph.kb"), controlHtml: '<select class="pref-input" id="admin-graph-ref-kb">' + kbOptions(kbs, true, "all") + "</select>" }) +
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
    var parts = (sc.knowledge_bases || []).map(function (k) { return k.label + " (" + k.kb + ")"; });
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
    body += CUI.field({ label: tr("console.js.admin.graph.kb"), controlHtml: '<select class="pref-input" id="admin-graph-ac-sweep-kb">' + kbOptions(kbs, true, "all") + "</select>" });
    body += CUI.actions(CUI.btn(tr("console.js.admin.graph.ac.sweep_now"), { id: "admin-graph-ac-sweep", variant: "accent", disabled: !!(rep && rep.running) }) + CUI.result("admin-graph-ac-sweep-result"));
    return CUI.card({ title: tr("console.js.admin.graph.ac.state"), icon: "pulse", hint: tr("console.js.admin.graph.ac.state_hint"), bodyHtml: body, split: false, id: "admin-graph-ac-state" });
  }

  function bindSweep() {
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

  // --- 근사 중복 병합 ------------------------------------------------------------

  function dedupCard() {
    var kbs = state.overview ? state.overview.knowledge_bases : [];
    var body = CUI.field({ label: tr("console.js.admin.graph.kb"), controlHtml: '<select class="pref-input" id="admin-graph-dedup-kb">' + kbOptions(kbs, false, kbs.length ? kbs[0].kb : "") + "</select>" }) +
      CUI.actions(CUI.btn(tr("console.js.admin.graph.dedup.scan"), { id: "admin-graph-dedup-scan", disabled: !kbs.length }) + CUI.result("admin-graph-dedup-result")) +
      '<div id="admin-graph-dedup-clusters"></div>';
    return CUI.card({ title: tr("console.js.admin.graph.dedup.title"), icon: "merge", hint: tr("console.js.admin.graph.dedup.hint"), bodyHtml: body, split: false, id: "admin-graph-dedup" });
  }

  function selectedKb(id) {
    var value = document.getElementById(id).value;
    return (state.overview ? state.overview.knowledge_bases : []).filter(function (k) { return k.kb === value; })[0] || null;
  }

  function clustersHtml(data) {
    var clusters = (data && data.clusters) || [];
    if (!clusters.length) return '<p class="hint" data-dedup-empty>' + esc(tr("console.js.admin.graph.dedup.none")) + "</p>";
    return clusters.map(function (c, i) {
      var rows = c.docs.map(function (d) {
        return "<tr><td><input type=\"radio\" name=\"dedup-keeper-" + i + "\" value=\"" + esc(d.id) + "\"" + (d.id === c.keeper ? " checked" : "") + ' aria-label="' + esc(tr("console.js.admin.graph.dedup.keeper")) + '"></td><td>' + esc(d.title) + '</td><td><code class="pref-mono">' + esc(d.id) + "</code></td><td>" + num(d.len) + "</td></tr>";
      }).join("");
      return "<h3>" + esc(tr("console.js.admin.graph.dedup.cluster", { n: i + 1, score: c.score == null ? "—" : Number(c.score).toFixed(2) })) + "</h3>" +
        CUI.table({ headers: [tr("console.js.admin.graph.dedup.keeper"), tr("console.js.admin.graph.dedup.col.title"), tr("console.js.admin.graph.dedup.col.id"), tr("console.js.admin.graph.dedup.col.len")], bodyHtml: rows }) +
        CUI.actions(CUI.btn(tr("console.js.admin.graph.dedup.merge"), { variant: "danger", sm: true, attrs: { "data-dedup-merge": i } }));
    }).join("");
  }

  function bindDedup() {
    var scan = document.getElementById("admin-graph-dedup-scan");
    var out = document.getElementById("admin-graph-dedup-result");
    var box = document.getElementById("admin-graph-dedup-clusters");
    var last = null;
    var lastKb = null;
    scan.addEventListener("click", function () {
      var kb = selectedKb("admin-graph-dedup-kb");
      if (!kb) return;
      scan.disabled = true;
      show(out, "busy", tr("console.js.admin.graph.working"));
      // POST /dedup/scan has no body (a body is refused).
      request("POST", kb.path + "dedup/scan").then(function (r) {
        scan.disabled = false;
        if (!r.ok) { show(out, "error", errorText(r)); return; }
        last = r.data;
        lastKb = kb;
        show(out, "ok", tr("console.js.admin.graph.dedup.found", { count: (r.data.clusters || []).length, documents: num(r.data.documents) }));
        box.innerHTML = clustersHtml(r.data);
      });
    });
    box.addEventListener("click", function (ev) {
      var btn = ev.target.closest("[data-dedup-merge]");
      if (!btn || !last || !lastKb) return;
      var i = Number(btn.getAttribute("data-dedup-merge"));
      var cluster = last.clusters[i];
      var checked = box.querySelector('input[name="dedup-keeper-' + i + '"]:checked');
      var keeper = checked ? checked.value : cluster.keeper;
      var losers = cluster.docs.map(function (d) { return d.id; }).filter(function (id) { return id !== keeper; });
      confirmDialog(tr("console.js.admin.graph.dedup.confirm_title"), tr("console.js.admin.graph.dedup.confirm_text", { count: losers.length }), tr("console.js.admin.graph.dedup.merge")).then(function (rv) {
        if (rv !== "confirm") return;
        btn.disabled = true;
        request("POST", lastKb.path + "dedup/merge", { keeper: keeper, losers: losers }).then(function (r) {
          if (!r.ok) { btn.disabled = false; show(out, "error", errorText(r)); return; }
          show(out, "ok", tr("console.js.admin.graph.dedup.merged", { count: losers.length }));
          last.clusters.splice(i, 1);
          box.innerHTML = clustersHtml(last);
          loadOverview();
        });
      });
    });
  }

  // --- render and load -----------------------------------------------------------

  var topHost = null;
  var bottomHost = null;

  function renderTop() {
    if (!topHost) return;
    var refCounts = document.getElementById("admin-graph-ref-counts");
    var kept = refCounts ? refCounts.innerHTML : "";
    topHost.innerHTML = overviewCard() + contradictionsCard() + cleanupCard() + settingsCard() + stateCard();
    document.getElementById("admin-graph-ref-counts").innerHTML = kept;
    bindCleanup();
    bindSettings();
    bindSweep();
  }

  function renderBottom() {
    if (!bottomHost) return;
    bottomHost.innerHTML = reportCard() + pairCard() + dedupCard();
    bindDedup();
  }

  function loadOverview() {
    return request("GET", "/api/admin/graph/overview").then(function (r) {
      if (r.ok) state.overview = r.data;
      var card = document.getElementById("admin-graph-overview");
      if (card && state.overview) card.outerHTML = overviewCard();
      var contraCard = document.getElementById("admin-graph-contradictions");
      if (contraCard && state.overview) contraCard.outerHTML = contradictionsCard();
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
      request("GET", "/api/admin/pair-review/report")
    ]).then(function (all) {
      if (all[0].ok) state.overview = all[0].data;
      if (all[1].ok) state.settings = all[1].data;
      if (all[2].ok) state.report = all[2].data;
      state.pair = all[3].ok ? all[3].data : { error: errorText(all[3]) };
      renderTop();
      renderBottom();
      if (!all[1].ok) {
        var card = document.getElementById("admin-graph-ac-settings");
        if (card) card.insertAdjacentHTML("beforeend", CUI.notice(esc(errorText(all[1])), "danger"));
      }
      if (state.report && state.report.running) {
        // An unfinished last row is the running sweep; else the running sweep has no row yet.
        var last = state.report.last_sweep;
        pollSweep(last ? (last.finished_at ? last.id : last.id - 1) : 0);
      }
    });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})(window);

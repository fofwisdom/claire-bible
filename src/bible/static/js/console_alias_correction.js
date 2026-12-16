/* The alias correction panel (ALIAS_CORRECTION_DESIGN.md Section 11.4): the case list with its filters and the case view with the controls 적용, 거부, 보류, 되돌리기, 확인.
 * One panel for three places: /admin/graph (data-ac-scope="admin": the knowledge bases where the server administrator has maintain), the card "별칭 교정" of /settings/kb ("personal"), and the review page of a shared knowledge base ("shared").
 * The verdicts and the actions go to /api/v1/kbs/{kb}/alias-correction/*. ?case=<id> opens that case (the entry address of the notification of an automatic correction). Each text is a catalog key.
 */
(function (root) {
  "use strict";

  var CUI = root.ClaireConsoleUI;
  var LIST_LIMIT = 50;
  var CLASSES = ["name_collision", "shared_alias", "version_alias"];
  var STATUSES = ["open", "proposed", "asked", "applied", "rejected", "kept", "stale", "verify_failed", "rolled_back"];
  var PROPOSALS = ["remove", "move", "duplicate", "keep", "keep_ambiguous", "admit", "unsure"];

  function tr(key, params) { return root.ClaireI18n.t(key, params); }
  function esc(v) { return CUI.esc(v); }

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

  function errorCode(r) {
    var err = r && r.data && r.data.error;
    if (err && typeof err === "object") return String(err.code || "");
    if (err) return String(err);
    return r && r.status ? "HTTP " + r.status : "network";
  }

  function errorText(r) {
    var code = errorCode(r);
    var key = "console.js.ac.err." + code;
    var text = tr(key);
    return text !== key ? text : tr("console.js.ac.failed", { error: code });
  }

  function bootstrap() {
    var node = document.getElementById("console-bootstrap");
    try { return node ? JSON.parse(node.textContent || "{}") : {}; } catch (_) { return {}; }
  }

  function caseFromQuery() {
    try {
      var raw = new URLSearchParams(root.location.search).get("case") || "";
      return /^[0-9]+$/.test(raw) ? Number(raw) : null;
    } catch (_) { return null; }
  }

  function when(seconds) { return seconds ? root.ClaireTime.dateTime(Number(seconds)) : "—"; }
  function pct(v) { return v == null ? "—" : Number(v).toFixed(2); }
  function statusLabel(s) { var k = "console.js.ac.status." + String(s || "").split(":")[0]; var t = tr(k); return t !== k ? t + (String(s).indexOf(":") > 0 ? " (" + String(s).split(":")[1] + ")" : "") : String(s || "—"); }
  function classLabel(c) { return tr("console.js.ac.class." + c); }
  function proposalLabel(p) { return p ? tr("console.js.ac.proposal." + p) : "—"; }
  function actionLabel(a) { return tr("console.js.ac.action." + a); }
  function statusTone(s) {
    if (s === "applied" || s === "kept") return "ok";
    if (s === "rejected" || s === "verify_failed" || String(s).indexOf("engine_error:") === 0) return "danger";
    if (s === "rolled_back" || s === "stale") return "neutral";
    return "warn";
  }

  function entityName(e) {
    if (!e) return "—";
    if (e.missing) return tr("console.js.ac.entity_missing", { id: e.id });
    return e.name + " [" + e.type + "]";
  }

  function v1Base(kb) { return "/api/v1/kbs/" + encodeURIComponent(kb) + "/alias-correction"; }

  function Panel(host) {
    this.host = host;
    this.scope = host.getAttribute("data-ac-scope") || "admin";
    var bs = bootstrap();
    this.kb = this.scope === "personal" ? (bs.personal_kb_number || "") : (this.scope === "shared" ? (bs.kb_number || "") : "all");
    this.filters = { kb: "all", "class": "", status: "", proposal: "", auto: false };
    this.kbs = [];
    this.cases = [];
    this.current = null;
    this.message = null;
    this.wanted = caseFromQuery();
  }

  Panel.prototype.listUrl = function () {
    var q = new URLSearchParams();
    if (this.filters["class"]) q.set("class", this.filters["class"]);
    if (this.filters.status) q.set("status", this.filters.status);
    if (this.filters.proposal) q.set("proposal", this.filters.proposal);
    if (this.filters.auto) q.set("auto", "1");
    q.set("limit", String(LIST_LIMIT));
    if (this.scope === "admin") {
      q.set("kb", this.filters.kb || "all");
      return "/api/admin/alias-correction/cases?" + q.toString();
    }
    return v1Base(this.kb) + "/cases?" + q.toString();
  };

  Panel.prototype.load = function () {
    var self = this;
    if (this.scope !== "admin" && !this.kb) { this.hide(); return Promise.resolve(); }
    return request("GET", this.listUrl()).then(function (r) {
      if (!r.ok) {
        // No capability maintain here (403), or no such knowledge base (404): the panel is not for this account.
        if (self.scope !== "admin" && (r.status === 403 || r.status === 404)) { self.hide(); return; }
        self.cases = [];
        self.message = { tone: "danger", text: errorText(r) };
        self.render();
        return;
      }
      self.cases = (r.data && r.data.cases) || [];
      if (r.data && r.data.knowledge_bases) self.kbs = r.data.knowledge_bases;
      if (self.wanted != null) {
        var found = self.cases.filter(function (c) { return c.id === self.wanted; })[0];
        if (found) self.current = found;
        self.wanted = null;
      } else if (self.current) {
        var same = self.cases.filter(function (c) { return c.id === self.current.id; })[0];
        if (same) self.current = same;
      }
      self.render();
    });
  };

  Panel.prototype.hide = function () {
    this.host.hidden = true;
    this.host.replaceChildren();
  };

  Panel.prototype.select = function (name, value, options) {
    var opts = options.map(function (o) { return '<option value="' + esc(o[0]) + '"' + (String(value) === String(o[0]) ? " selected" : "") + ">" + esc(o[1]) + "</option>"; }).join("");
    return '<select class="pref-input" data-ac-filter="' + esc(name) + '">' + opts + "</select>";
  };

  Panel.prototype.filtersHtml = function () {
    var f = this.filters;
    var fields = [];
    if (this.scope === "admin") {
      var kbOpts = [["all", tr("console.js.ac.filter.kb_all")]].concat(this.kbs.map(function (k) { return [k.kb, k.label + " (" + k.kb + ")"]; }));
      fields.push(CUI.field({ label: tr("console.js.ac.filter.kb"), controlHtml: this.select("kb", f.kb, kbOpts) }));
    }
    fields.push(CUI.field({ label: tr("console.js.ac.filter.class"), controlHtml: this.select("class", f["class"], [["", tr("console.js.ac.filter.any")]].concat(CLASSES.map(function (c) { return [c, classLabel(c)]; }))) }));
    fields.push(CUI.field({ label: tr("console.js.ac.filter.status"), controlHtml: this.select("status", f.status, [["", tr("console.js.ac.filter.any")]].concat(STATUSES.map(function (s) { return [s, statusLabel(s)]; }))) }));
    fields.push(CUI.field({ label: tr("console.js.ac.filter.proposal"), controlHtml: this.select("proposal", f.proposal, [["", tr("console.js.ac.filter.any")]].concat(PROPOSALS.map(function (p) { return [p, proposalLabel(p)]; }))) }));
    var auto = CUI.toggleRow({ id: "ac-filter-auto-" + this.scope, label: tr("console.js.ac.filter.auto"), checked: f.auto, attrs: { "data-ac-filter": "auto" } });
    return '<div class="console-form-grid">' + fields.join("") + "</div>" + auto;
  };

  Panel.prototype.listHtml = function () {
    var self = this;
    if (!this.cases.length) return '<p class="hint" data-ac-empty>' + esc(tr("console.js.ac.empty")) + "</p>";
    var headers = [tr("console.js.ac.col.case"), tr("console.js.ac.col.alias"), tr("console.js.ac.col.holder"), tr("console.js.ac.col.class"), tr("console.js.ac.col.status"), tr("console.js.ac.col.proposal")];
    if (this.scope === "admin") headers.push(tr("console.js.ac.col.kb"));
    headers.push(tr("console.js.ac.col.actions"));
    var rows = this.cases.map(function (c) {
      var cells = [
        "#" + esc(c.id),
        "<strong>" + esc(c.alias) + "</strong>" + (c.alias_present ? "" : " " + CUI.pill(tr("console.js.ac.refused"), "neutral")),
        esc(entityName(c.holder)),
        esc(classLabel(c.case_class)),
        CUI.pill(statusLabel(c.status), statusTone(c.status)) + (c.actions.some(function (a) { return a.actor === "auto"; }) ? " " + CUI.pill(tr("console.js.ac.auto"), "warn") : ""),
        esc(proposalLabel(c.proposal))
      ];
      if (self.scope === "admin") cells.push(esc(c.kb_label));
      cells.push(CUI.btn(tr("console.js.ac.open"), { sm: true, attrs: { "data-ac-open": c.id } }));
      var cur = self.current && self.current.id === c.id ? ' aria-current="true"' : "";
      return '<tr data-ac-case-row="' + esc(c.id) + '"' + cur + "><td>" + cells.join("</td><td>") + "</td></tr>";
    }).join("");
    return CUI.table({ headers: headers, bodyHtml: rows, ariaLabel: tr("console.js.ac.list_label") });
  };

  function answersHtml(c) {
    var a = c.answers;
    if (!a || !a.answers) return '<p class="hint">' + esc(tr(c.queries && c.queries.count ? "console.js.ac.no_answer_ok" : "console.js.ac.not_asked")) + "</p>";
    var rows = Object.keys(a.answers).map(function (key) {
      var ans = a.answers[key] || {};
      var value;
      if (ans.type === "choice") {
        var probs = ans.probabilities || {};
        value = "<strong>" + esc(ans.choice) + "</strong> · " + esc(tr("console.js.ac.confidence", { value: pct(ans.confidence) })) + ' <span class="hint">' + esc(Object.keys(probs).map(function (k) { return k + " " + pct(probs[k]); }).join(", ")) + "</span>";
      } else {
        value = "<strong>" + esc(pct(ans.noul)) + "</strong> · " + esc(tr("console.js.ac.confidence", { value: pct(ans.confidence) }));
      }
      return "<tr><td><code class=\"pref-mono\">" + esc(key) + "</code></td><td>" + value + "</td></tr>";
    }).join("");
    var meta = tr("console.js.ac.answers_meta", { model: a.model || "—", tokens: a.input_tokens == null ? "—" : a.input_tokens, when: when(a.asked_at) });
    return CUI.table({ headers: [tr("console.js.ac.col.question"), tr("console.js.ac.col.answer")], bodyHtml: rows, ariaLabel: tr("console.js.ac.answers") }) + '<p class="hint">' + esc(meta) + "</p>";
  }

  function entityHtml(e, label) {
    if (!e || e.missing) return CUI.kv([{ label: label, value: entityName(e) }]);
    var obs = (e.observations || []).map(function (o) { return "<li>" + esc(o) + "</li>"; }).join("");
    return CUI.kv([
      { label: label, valueHtml: "<strong>" + esc(e.name) + "</strong> [" + esc(e.type) + "] <code class=\"pref-mono\">" + esc(e.id) + "</code>" },
      { label: tr("console.js.ac.aliases"), valueHtml: '<span data-ac-aliases="' + esc(e.id) + '">' + esc((e.aliases || []).join(", ") || "—") + "</span>" },
      { label: tr("console.js.ac.observations"), valueHtml: obs ? "<ul>" + obs + "</ul>" : "—" }
    ]);
  }

  Panel.prototype.controlsHtml = function (c) {
    if (!c.open) return "";
    var actions = c.alias_present ? ["remove", "move"] : ["exclude", "admit"];
    var preset = c.alias_present ? (c.proposal === "move" ? "move" : "remove") : (c.proposal === "admit" ? "admit" : "exclude");
    var actOpts = actions.map(function (a) { return '<option value="' + a + '"' + (a === preset ? " selected" : "") + ">" + esc(tr("console.js.ac.user_action." + a)) + "</option>"; }).join("");
    var target = c.route && c.route.target_entity_id;
    var tgtOpts = (c.others || []).filter(function (o) { return !o.missing; }).map(function (o) { return '<option value="' + esc(o.id) + '"' + (o.id === target ? " selected" : "") + ">" + esc(entityName(o)) + "</option>"; }).join("");
    var fields = CUI.field({ label: tr("console.js.ac.field.action"), controlHtml: '<select class="pref-input" data-ac-action>' + actOpts + "</select>" });
    if (c.alias_present && tgtOpts) fields += CUI.field({ label: tr("console.js.ac.field.target"), controlHtml: '<select class="pref-input" data-ac-target>' + tgtOpts + "</select>", hint: tr("console.js.ac.field.target_hint") });
    fields += CUI.field({ label: tr("console.js.ac.field.note"), controlHtml: '<input class="pref-input" data-ac-note maxlength="500" autocomplete="off">' });
    var buttons = CUI.btn(tr("console.js.ac.apply"), { variant: "accent", attrs: { "data-ac-verdict": "apply" } }) +
      CUI.btn(tr("console.js.ac.reject"), { variant: "danger", attrs: { "data-ac-verdict": "reject" } }) +
      CUI.btn(tr("console.js.ac.unsure"), { attrs: { "data-ac-verdict": "unsure" } });
    return '<h3>' + esc(tr("console.js.ac.decide")) + "</h3>" + '<div class="console-form-grid">' + fields + "</div>" + CUI.actions(buttons + CUI.result("", { "data-ac-result": true }));
  };

  Panel.prototype.actionsHtml = function (c) {
    if (!c.actions.length) return "";
    var rows = c.actions.map(function (a) {
      var state = a.rolled_back_at ? CUI.pill(tr("console.js.ac.rolled_back_by." + (a.rolled_back_by || "person")), "neutral") : CUI.pill(tr("console.js.ac.in_effect"), "ok");
      var btns = "";
      if (!a.rolled_back_at) {
        btns += CUI.btn(tr("console.js.ac.rollback"), { sm: true, variant: "danger", attrs: { "data-ac-rollback": a.id } });
        if (a.actor === "auto" && !a.mine) btns += " " + CUI.btn(tr("console.js.ac.confirm"), { sm: true, attrs: { "data-ac-confirm": a.id } });
      }
      return '<tr data-ac-action-row="' + esc(a.id) + '"><td>#' + esc(a.id) + "</td><td>" + esc(actionLabel(a.action)) + "</td><td>" + esc(tr("console.js.ac.actor." + a.actor)) + "</td><td>" + esc(when(a.applied_at)) + "</td><td>" + state + "</td><td>" + (btns || "—") + "</td></tr>";
    }).join("");
    return "<h3>" + esc(tr("console.js.ac.actions")) + "</h3>" + CUI.table({ headers: [tr("console.js.ac.col.action_id"), tr("console.js.ac.col.action"), tr("console.js.ac.col.actor"), tr("console.js.ac.col.applied"), tr("console.js.ac.col.state"), tr("console.js.ac.col.actions")], bodyHtml: rows, ariaLabel: tr("console.js.ac.actions") });
  };

  Panel.prototype.viewHtml = function (c) {
    var proposal = proposalLabel(c.proposal);
    if (c.route && c.route.target_entity_id) {
      var tgt = (c.others || []).filter(function (o) { return o.id === c.route.target_entity_id; })[0];
      proposal += " → " + (tgt ? entityName(tgt) : c.route.target_entity_id);
    }
    var head = CUI.kv([
      { label: tr("console.js.ac.col.alias"), valueHtml: "<strong>" + esc(c.alias) + "</strong>" + (c.alias_present ? "" : " " + CUI.pill(tr("console.js.ac.refused"), "neutral")) },
      { label: tr("console.js.ac.col.class"), value: classLabel(c.case_class) },
      { label: tr("console.js.ac.col.status"), valueHtml: CUI.pill(statusLabel(c.status), statusTone(c.status), "", { "data-ac-status": c.status }) },
      { label: tr("console.js.ac.col.proposal"), value: proposal },
      { label: tr("console.js.ac.col.kb"), value: c.kb_label + " (" + c.kb + ")" },
      { label: tr("console.js.ac.exclusion"), valueHtml: c.exclusion ? '<span data-ac-exclusion="on">' + esc(tr("console.js.ac.exclusion_on", { alias: c.exclusion.alias, when: when(c.exclusion.created_at) })) + "</span>" : '<span data-ac-exclusion="off">—</span>' },
      { label: tr("console.js.ac.verdicts"), value: Object.keys(c.verdicts.counts).map(function (k) { return tr("console.js.ac.verdict." + k) + " " + c.verdicts.counts[k]; }).join(", ") || "—" }
    ]);
    var others = (c.others || []).map(function (o, i) { return entityHtml(o, tr("console.js.ac.other", { n: i + 1 })); }).join("");
    var evidence = (c.evidence || []).map(function (e) {
      var windows = (e.windows || []).map(function (w) { return "<blockquote>" + esc(w) + "</blockquote>"; }).join("");
      return "<h4>" + esc(e.title || e.document_id) + "</h4>" + (windows || '<p class="hint">' + esc(tr("console.js.ac.no_windows")) + "</p>");
    }).join("") || '<p class="hint">' + esc(tr("console.js.ac.no_evidence")) + "</p>";
    var dup = "";
    if (c.duplicate) dup = '<p class="hint">' + esc(tr("console.js.ac.duplicate", { consensus: c.duplicate.consensus ? tr("console.js.ac.consensus." + c.duplicate.consensus) : tr("console.js.ac.consensus.none") })) + "</p>";
    var body = head + this.message_html() +
      "<h3>" + esc(tr("console.js.ac.holder")) + "</h3>" + entityHtml(c.holder, tr("console.js.ac.holder")) +
      (others ? "<h3>" + esc(tr("console.js.ac.others")) + "</h3>" + others : "") +
      "<h3>" + esc(tr("console.js.ac.evidence")) + "</h3>" + evidence +
      "<h3>" + esc(tr("console.js.ac.answers")) + "</h3>" + answersHtml(c) + dup +
      this.controlsHtml(c) + this.actionsHtml(c);
    var close = CUI.btn(tr("console.js.ac.close"), { sm: true, attrs: { "data-ac-close": true } });
    return CUI.card({ title: tr("console.js.ac.view_title", { id: c.id }), icon: "search", bodyHtml: body, actionsHtml: close, split: false, attrs: { "data-ac-view": c.id } });
  };

  Panel.prototype.message_html = function () {
    if (!this.message) return "";
    return CUI.notice(esc(this.message.text), this.message.tone, "", { "data-ac-message": this.message.tone });
  };

  Panel.prototype.render = function () {
    this.host.hidden = false;
    var title = this.scope === "admin" ? tr("console.js.ac.list_title_admin") : tr("console.js.ac.list_title");
    var hint = this.scope === "admin" ? tr("console.js.ac.list_hint_admin") : tr("console.js.ac.list_hint");
    var list = CUI.card({
      title: title,
      icon: "edit",
      hint: hint,
      bodyHtml: this.filtersHtml() + (this.current ? "" : this.message_html()) + this.listHtml(),
      actionsHtml: CUI.btn(tr("console.js.ac.reload"), { sm: true, attrs: { "data-ac-reload": true } }),
      split: false,
      attrs: { "data-ac-list": this.scope }
    });
    this.host.innerHTML = list + (this.current ? this.viewHtml(this.current) : "");
    if (root.ClaireTime && typeof root.ClaireTime.upgrade === "function") root.ClaireTime.upgrade(this.host);
  };

  Panel.prototype.afterChange = function (r, okText) {
    if (!r.ok) {
      this.message = { tone: "danger", text: errorText(r) };
      this.render();
      return;
    }
    this.current = r.data.case;
    var res = r.data.result || {};
    var text = okText;
    var tone = "ok";
    if (res.status === "verify_failed") { text = tr("console.js.ac.verify_failed", { problems: (res.verify_problems || []).join("; ") }); tone = "warn"; }
    if (res.reason === "no_source") { text = tr("console.js.ac.rollback_no_source"); tone = "warn"; }
    this.message = { tone: tone, text: text };
    this.load();
  };

  Panel.prototype.bind = function () {
    var self = this;
    this.host.addEventListener("change", function (ev) {
      var el = ev.target.closest("[data-ac-filter]");
      if (!el) return;
      var name = el.getAttribute("data-ac-filter");
      self.filters[name] = name === "auto" ? el.checked : el.value;
      self.current = null;
      self.message = null;
      self.load();
    });
    this.host.addEventListener("click", function (ev) {
      var btn = ev.target.closest("button");
      if (!btn || !self.host.contains(btn)) return;
      if (btn.hasAttribute("data-ac-reload")) { self.message = null; self.load(); return; }
      if (btn.hasAttribute("data-ac-close")) { self.current = null; self.message = null; self.render(); return; }
      if (btn.hasAttribute("data-ac-open")) {
        var id = Number(btn.getAttribute("data-ac-open"));
        self.current = self.cases.filter(function (c) { return c.id === id; })[0] || null;
        self.message = null;
        self.render();
        var view = self.host.querySelector("[data-ac-view]");
        if (view && view.scrollIntoView) view.scrollIntoView({ block: "start" });
        return;
      }
      var c = self.current;
      if (!c) return;
      if (btn.hasAttribute("data-ac-verdict")) {
        var verdict = btn.getAttribute("data-ac-verdict");
        var body = { verdict: verdict };
        var note = self.host.querySelector("[data-ac-note]");
        if (note && note.value.trim()) body.note = note.value.trim();
        if (verdict === "apply") {
          body.action = self.host.querySelector("[data-ac-action]").value;
          var target = self.host.querySelector("[data-ac-target]");
          if (body.action === "move" && target) body.target_entity_id = target.value;
        }
        btn.disabled = true;
        request("POST", v1Base(c.kb) + "/cases/" + encodeURIComponent(c.id) + "/verdict", body).then(function (r) {
          self.afterChange(r, tr("console.js.ac.done." + verdict));
        });
        return;
      }
      if (btn.hasAttribute("data-ac-rollback")) {
        btn.disabled = true;
        request("POST", v1Base(c.kb) + "/actions/" + encodeURIComponent(btn.getAttribute("data-ac-rollback")) + "/rollback").then(function (r) {
          self.afterChange(r, tr("console.js.ac.done.rollback"));
        });
        return;
      }
      if (btn.hasAttribute("data-ac-confirm")) {
        btn.disabled = true;
        request("POST", v1Base(c.kb) + "/actions/" + encodeURIComponent(btn.getAttribute("data-ac-confirm")) + "/confirm").then(function (r) {
          self.afterChange(r, tr("console.js.ac.done.confirm"));
        });
      }
    });
    // /admin/graph: a finished sweep loads the list again (console_graph.js sends the event).
    document.addEventListener("claire:alias-correction-changed", function () { self.load(); });
    // Shared KB manage: the selector of console_kb.js changed the knowledge base of the view.
    if (this.scope === "shared") {
      document.addEventListener("claire:alias-correction-kb", function (ev) {
        var kb = ev.detail && ev.detail.kb ? String(ev.detail.kb) : "";
        if (!kb || kb === self.kb) return;
        self.kb = kb;
        self.current = null;
        self.message = null;
        self.load();
      });
    }
  };

  function init() {
    Array.prototype.forEach.call(document.querySelectorAll('[data-console-host="alias-correction"]'), function (host) {
      var panel = new Panel(host);
      panel.bind();
      panel.load();
    });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})(window);

/* Document Merge and Split console panel (DOCUMENT_MERGE_AND_SPLIT_DESIGN.md Section 11).
 * Mounts in /settings/kb (personal tab) and /syndication?stage=contribute&tab=kb_manage&subtab=merge (for moderators and server admin only).
 * Supports deep-links ?proposal=<id> and ?merge=<id>. Every visible text string comes from the i18n catalog.
 */
(function (root) {
  "use strict";

  var CUI = root.ClaireConsoleUI;
  var LIST_LIMIT = 50;
  var PROPOSAL_STATUSES = ["open", "applied", "rejected", "invalid", "expired"];
  var MERGE_STATES = ["open", "split"];

  function tr(key, params) { return root.ClaireI18n.t(key, params); }
  function esc(v) { return CUI.esc(v); }
  function num(v) { return v == null ? "—" : Number(v).toLocaleString(); }
  function when(seconds) { return seconds ? root.ClaireTime.dateTime(Number(seconds)) : "—"; }
  function pct(v) { return v == null ? "—" : Math.round(Number(v) * 100) + "%"; }

  function setFragmentHtml(el, html) {
    if (!el) return;
    if (!html) {
      el.replaceChildren();
      return;
    }
    var range = document.createRange();
    var frag = range.createContextualFragment(html);
    el.replaceChildren(frag);
  }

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
    var err = r && r.data && (r.data.error || r.data.detail);
    if (err && typeof err === "object") return String(err.code || err.message || "");
    if (err) return String(err);
    return r && r.status ? "HTTP " + r.status : "network";
  }

  function errorText(r) {
    var code = errorCode(r);
    var key = "console.js.doc_merge.err." + code;
    var text = tr(key);
    return text !== key ? text : tr("console.js.doc_merge.failed", { error: code });
  }

  function bootstrap() {
    var node = document.getElementById("console-bootstrap");
    try { return node ? JSON.parse(node.textContent || "{}") : {}; } catch (_) { return {}; }
  }

  function idFromQuery(name) {
    try {
      var raw = new URLSearchParams(root.location.search).get(name) || "";
      return /^[0-9]+$/.test(raw) ? Number(raw) : null;
    } catch (_) { return null; }
  }

  function v1Base(kb) { return "/api/v1/kbs/" + encodeURIComponent(kb) + "/document-merges"; }

  function kindLabel(kind) {
    var key = "console.js.doc_merge.kind." + kind;
    var text = tr(key);
    return text !== key ? text : String(kind || "—");
  }

  function proposalStatusLabel(status) {
    var key = "console.js.doc_merge.proposal_status." + status;
    var text = tr(key);
    return text !== key ? text : String(status || "—");
  }

  function proposalStatusTone(status) {
    if (status === "applied") return "ok";
    if (status === "rejected" || status === "invalid") return "danger";
    if (status === "expired") return "neutral";
    return "warn";
  }

  function mergeStateLabel(state) {
    var key = "console.js.doc_merge.merge_state." + state;
    var text = tr(key);
    return text !== key ? text : String(state || "—");
  }

  function mergeStateTone(state) {
    return state === "open" ? "ok" : "neutral";
  }

  function relationLabel(rel) {
    var key = "console.js.doc_merge.relation." + rel;
    var text = tr(key);
    return text !== key ? text : String(rel || "—");
  }

  function splitReasonLabel(reason) {
    if (!reason) return "—";
    var key = "console.js.doc_merge.split_reason." + reason;
    var text = tr(key);
    return text !== key ? text : String(reason);
  }

  function signalLabel(sig) {
    var key = "console.js.doc_merge.signal." + sig;
    var text = tr(key);
    return text !== key ? text : String(sig);
  }

  function safeUrlHtml(url) {
    if (!url) return "—";
    var s = String(url);
    if (/^https?:\/\//i.test(s)) {
      return '<a href="' + esc(s) + '" target="_blank" rel="noopener noreferrer">' + esc(s) + "</a>";
    }
    return '<code class="pref-mono">' + esc(s) + "</code>";
  }

  function docDatesText(doc) {
    var parts = [];
    if (doc.published_at) parts.push(tr("console.js.doc_merge.date_published", { date: doc.published_at }));
    if (doc.fetched_at) parts.push(tr("console.js.doc_merge.date_fetched", { date: when(doc.fetched_at) }));
    return parts.join(" · ") || "—";
  }

  function docLabelById(members, docId) {
    var found = (members || []).filter(function (m) { return (m.id || m.document_id) === docId; })[0];
    return found && found.title ? found.title : String(docId || "—");
  }

  function extractSignalsList(signals) {
    if (!signals) return [];
    if (Array.isArray(signals)) return signals.map(String);
    if (typeof signals !== "object") return [String(signals)];
    var out = [];
    if (Array.isArray(signals.reasons)) out = out.concat(signals.reasons);
    if (Array.isArray(signals.signals)) out = out.concat(signals.signals);
    if (signals.signals_failed) out.push("signals_failed");
    var seen = {};
    return out.filter(function (item) {
      var key = String(item);
      if (seen[key]) return false;
      seen[key] = true;
      return true;
    });
  }

  function quotesMap(judgement) {
    var j = judgement || {};
    if (j.verified_quotes && typeof j.verified_quotes === "object" && !Array.isArray(j.verified_quotes)) {
      return j.verified_quotes;
    }
    var out = {};
    if (Array.isArray(j.evidence)) {
      j.evidence.forEach(function (entry) {
        if (entry && entry.document_id) out[String(entry.document_id)] = Array.isArray(entry.quotes) ? entry.quotes : [];
      });
    } else if (j.evidence && typeof j.evidence === "object") {
      Object.keys(j.evidence).forEach(function (docId) {
        out[docId] = Array.isArray(j.evidence[docId]) ? j.evidence[docId] : [];
      });
    }
    return out;
  }

  function Panel(host) {
    this.host = host;
    this.scope = host.getAttribute("data-dm-scope") || "personal";
    var bs = bootstrap();
    this.kb = this.scope === "personal" ? (bs.personal_kb_number || "") : (bs.kb_number || "");
    this.wantedProposal = idFromQuery("proposal");
    this.wantedMerge = idFromQuery("merge");
    this.filters = {
      proposalStatus: this.wantedProposal != null ? "" : "open",
      mergeState: this.wantedMerge != null ? "" : "open"
    };
    this.proposals = [];
    this.merges = [];
    this.currentProposal = null;
    this.currentMerge = null;
    this.message = null;
  }

  Panel.prototype.hide = function () {
    this.host.hidden = true;
    this.host.replaceChildren();
  };

  Panel.prototype.proposalsUrl = function () {
    var q = new URLSearchParams();
    if (this.filters.proposalStatus) q.set("status", this.filters.proposalStatus);
    q.set("limit", String(LIST_LIMIT));
    return v1Base(this.kb) + "/proposals?" + q.toString();
  };

  Panel.prototype.mergesUrl = function () {
    var q = new URLSearchParams();
    if (this.filters.mergeState) q.set("state", this.filters.mergeState);
    q.set("limit", String(LIST_LIMIT));
    return v1Base(this.kb) + "?" + q.toString();
  };

  Panel.prototype.load = function () {
    var self = this;
    if (!this.kb) {
      this.hide();
      return Promise.resolve();
    }
    return Promise.all([
      request("GET", this.proposalsUrl()),
      request("GET", this.mergesUrl())
    ]).then(function (both) {
      var propRes = both[0];
      var mergeRes = both[1];
      if ((propRes.status === 403 || propRes.status === 404) && (mergeRes.status === 403 || mergeRes.status === 404)) {
        self.hide();
        return;
      }
      if (!propRes.ok) {
        self.proposals = [];
        self.message = { tone: "danger", text: errorText(propRes) };
      } else {
        self.proposals = (propRes.data && propRes.data.proposals) || [];
      }
      if (!mergeRes.ok) {
        self.merges = [];
        if (!self.message) self.message = { tone: "danger", text: errorText(mergeRes) };
      } else {
        self.merges = (mergeRes.data && mergeRes.data.merges) || [];
      }
      if (self.wantedProposal != null) {
        self.currentProposal = self.proposals.filter(function (p) { return p.id === self.wantedProposal; })[0] || null;
        self.wantedProposal = null;
      } else if (self.currentProposal) {
        self.currentProposal = self.proposals.filter(function (p) { return p.id === self.currentProposal.id; })[0] || self.currentProposal;
      }
      if (self.wantedMerge != null) {
        self.currentMerge = self.merges.filter(function (m) { return m.id === self.wantedMerge; })[0] || null;
        self.wantedMerge = null;
      } else if (self.currentMerge) {
        self.currentMerge = self.merges.filter(function (m) { return m.id === self.currentMerge.id; })[0] || self.currentMerge;
      }
      self.render();
    });
  };

  Panel.prototype.selectHtml = function (attrName, value, options) {
    var opts = options.map(function (o) {
      return '<option value="' + esc(o[0]) + '"' + (String(value) === String(o[0]) ? " selected" : "") + ">" + esc(o[1]) + "</option>";
    }).join("");
    return '<select class="pref-input" ' + attrName + '="' + esc(this.scope) + '">' + opts + "</select>";
  };

  Panel.prototype.messageHtml = function () {
    if (!this.message) return "";
    return CUI.notice(esc(this.message.text), this.message.tone, "", { "data-dm-message": this.message.tone });
  };

  Panel.prototype.proposalsListCardHtml = function () {
    var self = this;
    var filterOpts = [["", tr("console.js.doc_merge.filter.all")]].concat(PROPOSAL_STATUSES.map(function (s) { return [s, proposalStatusLabel(s)]; }));
    var filterField = CUI.field({ label: tr("console.js.doc_merge.filter.proposal_status"), controlHtml: this.selectHtml("data-dm-proposal-filter", this.filters.proposalStatus, filterOpts) });
    var tableOrEmpty;
    if (!this.proposals.length) {
      tableOrEmpty = '<p class="hint" data-dm-proposals-empty>' + esc(tr("console.js.doc_merge.proposals.empty")) + "</p>";
    } else {
      var rows = this.proposals.map(function (p) {
        var summary = p.title ? "<strong>" + esc(p.title) + "</strong> " : "";
        var docCount = tr("console.js.doc_merge.member_count", { count: (p.member_ids || []).length });
        var firstTitle = (p.members && p.members[0] && p.members[0].title) ? p.members[0].title : ((p.member_ids || [])[0] || "—");
        var summaryHtml = summary + esc(firstTitle) + ' <span class="hint">(' + esc(docCount) + ")</span>";
        var cur = self.currentProposal && self.currentProposal.id === p.id ? ' aria-current="true"' : "";
        var cells = [
          "#" + esc(p.id),
          CUI.pill(kindLabel(p.kind), "neutral"),
          summaryHtml,
          CUI.pill(proposalStatusLabel(p.status), proposalStatusTone(p.status)),
          esc(when(p.created_at)),
          CUI.btn(tr("console.js.doc_merge.open"), { sm: true, attrs: { "data-dm-open-proposal": p.id } })
        ];
        return '<tr data-dm-proposal-row="' + esc(p.id) + '"' + cur + "><td>" + cells.join("</td><td>") + "</td></tr>";
      }).join("");
      tableOrEmpty = CUI.table({
        headers: [tr("console.js.doc_merge.col.id"), tr("console.js.doc_merge.col.kind"), tr("console.js.doc_merge.col.summary"), tr("console.js.doc_merge.col.status"), tr("console.js.doc_merge.col.created"), tr("console.js.doc_merge.col.actions")],
        bodyHtml: rows,
        ariaLabel: tr("console.js.doc_merge.proposals.title")
      });
    }
    var reloadBtn = CUI.btn(tr("console.js.doc_merge.reload"), { sm: true, attrs: { "data-dm-reload": true } });
    return CUI.card({
      title: tr("console.js.doc_merge.proposals.title"),
      icon: "merge",
      hint: tr("console.js.doc_merge.proposals.hint"),
      bodyHtml: '<div class="console-form-grid">' + filterField + "</div>" + this.messageHtml() + tableOrEmpty,
      actionsHtml: reloadBtn,
      split: false,
      attrs: { "data-dm-proposals-card": this.scope }
    });
  };

  Panel.prototype.proposalDetailCardHtml = function (p) {
    var members = p.members || [];
    var j = p.judgement || {};
    var verdictCounts = (p.verdicts && p.verdicts.counts) || {};
    var verdictSummary = Object.keys(verdictCounts).map(function (k) {
      return tr("console.js.doc_merge.verdict." + k) + " " + verdictCounts[k];
    }).join(", ") || "—";
    var ownVerdict = p.verdicts && p.verdicts.own
      ? tr("console.js.doc_merge.verdict." + p.verdicts.own.verdict) + (p.verdicts.own.note ? " (" + p.verdicts.own.note + ")" : "")
      : "—";

    var kvRows = [
      { label: tr("console.js.doc_merge.col.kind"), valueHtml: CUI.pill(kindLabel(p.kind), "neutral") },
      { label: tr("console.js.doc_merge.col.status"), valueHtml: CUI.pill(proposalStatusLabel(p.status), proposalStatusTone(p.status), "", { "data-dm-proposal-status": p.status }) },
      { label: tr("console.js.doc_merge.col.created"), value: when(p.created_at) },
      { label: tr("console.js.doc_merge.col.decided"), value: when(p.decided_at) },
      { label: tr("console.js.doc_merge.col.model"), value: [p.provider, p.model].filter(Boolean).join(" / ") || "—" },
      { label: tr("console.js.doc_merge.verdicts"), value: verdictSummary },
      { label: tr("console.js.doc_merge.own_verdict"), value: ownVerdict }
    ];
    if (p.kind === "compilation") {
      kvRows.push({ label: tr("console.js.doc_merge.proposed_title"), value: p.title || "—" });
    }
    if (p.merge_id != null) {
      kvRows.push({ label: tr("console.js.doc_merge.target_merge"), valueHtml: CUI.btn("#" + p.merge_id, { sm: true, attrs: { "data-dm-jump-merge": p.merge_id } }) });
    }

    // 1. Members table (NO checkboxes and NO representative selection control — R1).
    var memberRows = members.map(function (m) {
      var titleHtml = "<strong>" + esc(m.title || m.id) + '</strong> <code class="pref-mono">' + esc(m.id) + "</code>";
      if (m.hidden) titleHtml += " " + CUI.pill(tr("console.js.doc_merge.doc_hidden"), "warn");
      if (m.partial) titleHtml += " " + CUI.pill(tr("console.js.doc_merge.doc_partial"), "neutral");
      return "<tr><td>" + titleHtml + "</td><td>" + safeUrlHtml(m.url) + "</td><td>" + esc(docDatesText(m)) + "</td><td>" + esc(tr("console.js.doc_merge.chars", { count: num(m.raw_chars) })) + "</td></tr>";
    }).join("");
    var membersSection = "<h3>" + esc(tr("console.js.doc_merge.section.members")) + "</h3>" +
      CUI.table({
        headers: [tr("console.js.doc_merge.col.doc"), tr("console.js.doc_merge.col.url"), tr("console.js.doc_merge.col.dates"), tr("console.js.doc_merge.col.length")],
        bodyHtml: memberRows,
        ariaLabel: tr("console.js.doc_merge.section.members")
      });

    // Compilation order (when kind is compilation).
    var orderSection = "";
    if (p.kind === "compilation" && Array.isArray(p.order) && p.order.length) {
      var orderItems = p.order.map(function (docId) {
        return "<li><strong>" + esc(docLabelById(members, docId)) + '</strong> <code class="pref-mono">' + esc(docId) + "</code></li>";
      }).join("");
      orderSection = "<h3>" + esc(tr("console.js.doc_merge.section.order")) + '</h3><ol class="console-steps">' + orderItems + "</ol>";
    }

    // 2. Deterministic signals.
    var sigList = extractSignalsList(p.signals);
    var sigHtml;
    if (!sigList.length && !(p.signals && typeof p.signals === "object" && p.signals.details && p.signals.details.length)) {
      sigHtml = '<p class="hint">' + esc(tr("console.js.doc_merge.signals_none")) + "</p>";
    } else {
      var sigPills = sigList.map(function (s) { return CUI.pill(signalLabel(s), s === "signals_failed" ? "warn" : "neutral"); }).join(" ");
      var scoreLine = (p.signals && p.signals.max_score != null) ? '<p class="hint">' + esc(tr("console.js.doc_merge.signal_max_score", { score: Number(p.signals.max_score).toFixed(2) })) + "</p>" : "";
      var detailList = "";
      if (p.signals && Array.isArray(p.signals.details) && p.signals.details.length) {
        var detailRows = p.signals.details.map(function (d) {
          var pair = Array.isArray(d.pair) ? d.pair.map(function (id) { return docLabelById(members, id); }).join(" ↔ ") : "—";
          var pairSigs = (d.signals || []).map(signalLabel).join(", ");
          return "<tr><td>" + esc(pair) + "</td><td>" + esc(pairSigs) + "</td><td>" + esc(d.weight != null ? Number(d.weight).toFixed(2) : "—") + "</td></tr>";
        }).join("");
        detailList = CUI.table({
          headers: [tr("console.js.doc_merge.col.pair"), tr("console.js.doc_merge.col.signals"), tr("console.js.doc_merge.col.weight")],
          bodyHtml: detailRows,
          ariaLabel: tr("console.js.doc_merge.section.signals")
        });
      }
      sigHtml = (sigPills ? '<div class="console-actions">' + sigPills + "</div>" : "") + scoreLine + detailList;
    }
    var signalsSection = "<h3>" + esc(tr("console.js.doc_merge.section.signals")) + "</h3>" + sigHtml;

    // 3. LLM relation, confidence, rationale, and verified quotes side-by-side.
    var qMap = quotesMap(j);
    var quoteCols = (p.member_ids || []).map(function (docId) {
      var qs = Array.isArray(qMap[docId]) ? qMap[docId] : [];
      var qBody = qs.length
        ? qs.map(function (qText) { return "<blockquote>" + esc(qText) + "</blockquote>"; }).join("")
        : '<p class="hint">' + esc(tr("console.js.doc_merge.no_quotes")) + "</p>";
      return '<div><p><strong>' + esc(docLabelById(members, docId)) + '</strong> <code class="pref-mono">' + esc(docId) + "</code></p>" + qBody + "</div>";
    }).join("");
    var llmSection = "<h3>" + esc(tr("console.js.doc_merge.section.llm")) + "</h3>" +
      CUI.kv([
        { label: tr("console.js.doc_merge.llm.relation"), value: j.relation ? relationLabel(j.relation) : "—" },
        { label: tr("console.js.doc_merge.llm.confidence"), value: pct(j.confidence) },
        { label: tr("console.js.doc_merge.llm.rationale"), value: j.rationale || "—" }
      ]) +
      "<h3>" + esc(tr("console.js.doc_merge.section.quotes")) + '</h3><div class="console-form-grid" data-dm-quotes-grid>' + quoteCols + "</div>";

    // 4. Implications before verdict (apply effects).
    var effectsSection = "";
    if (p.effects) {
      var leaves = (p.effects.leaves_lists || []).map(function (id) {
        return docLabelById(members, id) + " (" + id + ")";
      }).join(", ") || tr("console.js.doc_merge.effects.leaves_none");
      var effectRows = [
        { label: tr("console.js.doc_merge.effects.leaves_lists"), value: leaves }
      ];
      if (p.effects.representative_document_id) {
        effectRows.push({
          label: tr("console.js.doc_merge.effects.representative"),
          value: docLabelById(members, p.effects.representative_document_id) + " (" + p.effects.representative_document_id + ")"
        });
      }
      if (p.effects.compiled_title) {
        effectRows.push({ label: tr("console.js.doc_merge.effects.compiled_doc"), value: p.effects.compiled_title });
      }
      if (p.kind === "split" && p.merge_id != null) {
        effectRows.push({ label: tr("console.js.doc_merge.effects.split_merge"), value: "#" + p.merge_id });
      }
      effectRows.push({
        label: tr("console.js.doc_merge.effects.federation"),
        value: p.effects.federation_activity ? tr("console.js.doc_merge.effects.federation_yes") : tr("console.js.doc_merge.effects.federation_no")
      });
      effectsSection = "<h3>" + esc(tr("console.js.doc_merge.section.effects")) + "</h3>" +
        CUI.notice(esc(tr("console.js.doc_merge.effects.hint")), "info", "", { "data-dm-effects-notice": p.id }) +
        CUI.kv(effectRows, { "data-dm-effects": p.id });
    }

    // 5. Verdict buttons (only when open).
    var controlsSection = "";
    if (p.status === "open") {
      var noteField = CUI.field({
        label: tr("console.js.doc_merge.field.note"),
        controlHtml: '<input class="pref-input" data-dm-note maxlength="500" autocomplete="off" placeholder="' + esc(tr("console.js.doc_merge.field.note_placeholder")) + '">'
      });
      var verdictBtns =
        CUI.btn(tr("console.js.doc_merge.btn.apply"), { variant: "accent", attrs: { "data-dm-verdict": "apply" } }) +
        CUI.btn(tr("console.js.doc_merge.btn.reject"), { attrs: { "data-dm-verdict": "reject" } }) +
        CUI.btn(tr("console.js.doc_merge.btn.unsure"), { attrs: { "data-dm-verdict": "unsure" } });
      controlsSection = "<h3>" + esc(tr("console.js.doc_merge.section.verdict")) + "</h3>" +
        '<div class="console-form-grid">' + noteField + "</div>" +
        CUI.actions(verdictBtns + CUI.result("", { "data-dm-verdict-result": p.id }));
    }

    var closeBtn = CUI.btn(tr("console.js.doc_merge.close"), { sm: true, attrs: { "data-dm-close-proposal": true } });
    return CUI.card({
      title: tr("console.js.doc_merge.proposal_view_title", { id: p.id }),
      icon: "search",
      bodyHtml: CUI.kv(kvRows) + membersSection + orderSection + signalsSection + llmSection + effectsSection + controlsSection,
      actionsHtml: closeBtn,
      split: false,
      attrs: { "data-dm-proposal-view": p.id }
    });
  };

  Panel.prototype.mergesListCardHtml = function () {
    var self = this;
    var filterOpts = [["", tr("console.js.doc_merge.filter.all")]].concat(MERGE_STATES.map(function (s) { return [s, mergeStateLabel(s)]; }));
    var filterField = CUI.field({ label: tr("console.js.doc_merge.filter.merge_state"), controlHtml: this.selectHtml("data-dm-merge-filter", this.filters.mergeState, filterOpts) });
    var tableOrEmpty;
    if (!this.merges.length) {
      tableOrEmpty = '<p class="hint" data-dm-merges-empty>' + esc(tr("console.js.doc_merge.merges.empty")) + "</p>";
    } else {
      var rows = this.merges.map(function (m) {
        var docCount = tr("console.js.doc_merge.member_count", { count: (m.members || []).length });
        var firstTitle = (m.members && m.members[0] && m.members[0].title) ? m.members[0].title : ((m.members && m.members[0] && m.members[0].document_id) || "—");
        var summaryHtml = esc(firstTitle) + ' <span class="hint">(' + esc(docCount) + ")</span>";
        var cur = self.currentMerge && self.currentMerge.id === m.id ? ' aria-current="true"' : "";
        var cells = [
          "#" + esc(m.id),
          CUI.pill(kindLabel(m.kind), "neutral"),
          summaryHtml,
          CUI.pill(mergeStateLabel(m.state), mergeStateTone(m.state)),
          esc(when(m.applied_at)),
          CUI.btn(tr("console.js.doc_merge.open"), { sm: true, attrs: { "data-dm-open-merge": m.id } })
        ];
        return '<tr data-dm-merge-row="' + esc(m.id) + '"' + cur + "><td>" + cells.join("</td><td>") + "</td></tr>";
      }).join("");
      tableOrEmpty = CUI.table({
        headers: [tr("console.js.doc_merge.col.id"), tr("console.js.doc_merge.col.kind"), tr("console.js.doc_merge.col.members"), tr("console.js.doc_merge.col.state"), tr("console.js.doc_merge.col.applied_at"), tr("console.js.doc_merge.col.actions")],
        bodyHtml: rows,
        ariaLabel: tr("console.js.doc_merge.merges.title")
      });
    }
    return CUI.card({
      title: tr("console.js.doc_merge.merges.title"),
      icon: "layers",
      hint: tr("console.js.doc_merge.merges.hint"),
      bodyHtml: '<div class="console-form-grid">' + filterField + "</div>" + tableOrEmpty,
      split: false,
      attrs: { "data-dm-merges-card": this.scope }
    });
  };

  Panel.prototype.mergeDetailCardHtml = function (m) {
    var appliedBy = m.applied_by_me ? tr("console.js.doc_merge.actor_you") : tr("console.js.doc_merge.actor_manager");
    var proposalLinkHtml = m.proposal_id != null
      ? CUI.btn("#" + m.proposal_id, { sm: true, attrs: { "data-dm-jump-proposal": m.proposal_id } })
      : "—";
    var chainParts = [];
    if (m.supersedes != null) {
      chainParts.push(tr("console.js.doc_merge.chain.supersedes", { id: m.supersedes }) + " " + CUI.btn("#" + m.supersedes, { sm: true, attrs: { "data-dm-jump-merge": m.supersedes } }));
    }
    if (m.superseded_by != null) {
      chainParts.push(tr("console.js.doc_merge.chain.superseded_by", { id: m.superseded_by }) + " " + CUI.btn("#" + m.superseded_by, { sm: true, attrs: { "data-dm-jump-merge": m.superseded_by } }));
    }
    var chainHtml = chainParts.length ? chainParts.join(" · ") : "—";

    var kvRows = [
      { label: tr("console.js.doc_merge.col.kind"), valueHtml: CUI.pill(kindLabel(m.kind), "neutral") },
      { label: tr("console.js.doc_merge.col.state"), valueHtml: CUI.pill(mergeStateLabel(m.state), mergeStateTone(m.state), "", { "data-dm-merge-state": m.state }) },
      { label: tr("console.js.doc_merge.col.applied_by"), value: appliedBy },
      { label: tr("console.js.doc_merge.col.applied_at"), value: when(m.applied_at) },
      { label: tr("console.js.doc_merge.col.proposal"), valueHtml: proposalLinkHtml },
      { label: tr("console.js.doc_merge.col.chain"), valueHtml: chainHtml }
    ];
    if (m.representative_document_id) {
      kvRows.push({ label: tr("console.js.doc_merge.effects.representative"), valueHtml: '<code class="pref-mono">' + esc(m.representative_document_id) + "</code>" });
    }
    if (m.compiled_document_id) {
      kvRows.push({ label: tr("console.js.doc_merge.effects.compiled_doc"), valueHtml: '<code class="pref-mono">' + esc(m.compiled_document_id) + "</code>" });
    }
    if (m.state === "split") {
      kvRows.push({ label: tr("console.js.doc_merge.col.split_at"), value: when(m.split_at) });
      kvRows.push({ label: tr("console.js.doc_merge.col.split_reason"), value: splitReasonLabel(m.split_reason) });
    }

    var memberRows = (m.members || []).map(function (mem) {
      var roleKey;
      if (m.kind === "compilation") roleKey = "part";
      else if (m.representative_document_id === mem.document_id) roleKey = "representative";
      else roleKey = "copy";
      return "<tr><td>" + esc(mem.position + 1) + "</td><td><strong>" + esc(mem.title || mem.document_id) + '</strong> <code class="pref-mono">' + esc(mem.document_id) + "</code></td><td>" + safeUrlHtml(mem.url) + "</td><td>" + CUI.pill(tr("console.js.doc_merge.role." + roleKey), roleKey === "representative" ? "ok" : "neutral") + "</td></tr>";
    }).join("");
    var membersSection = "<h3>" + esc(tr("console.js.doc_merge.section.members")) + "</h3>" +
      CUI.table({
        headers: [tr("console.js.doc_merge.col.position"), tr("console.js.doc_merge.col.doc"), tr("console.js.doc_merge.col.url"), tr("console.js.doc_merge.col.role")],
        bodyHtml: memberRows,
        ariaLabel: tr("console.js.doc_merge.section.members")
      });

    var splitSection = "";
    if (m.state === "open") {
      var reasonField = CUI.field({
        label: tr("console.js.doc_merge.field.split_reason"),
        controlHtml: '<input class="pref-input" data-dm-split-reason maxlength="500" autocomplete="off" placeholder="' + esc(tr("console.js.doc_merge.field.split_reason_placeholder")) + '">'
      });
      splitSection = "<h3>" + esc(tr("console.js.doc_merge.section.split")) + "</h3>" +
        '<p class="hint">' + esc(tr("console.js.doc_merge.split.hint")) + "</p>" +
        '<div class="console-form-grid">' + reasonField + "</div>" +
        CUI.actions(CUI.btn(tr("console.js.doc_merge.btn.split"), { variant: "danger", attrs: { "data-dm-split": m.id } }) + CUI.result("", { "data-dm-split-result": m.id }));
    }

    var closeBtn = CUI.btn(tr("console.js.doc_merge.close"), { sm: true, attrs: { "data-dm-close-merge": true } });
    return CUI.card({
      title: tr("console.js.doc_merge.merge_view_title", { id: m.id }),
      icon: "doc",
      bodyHtml: CUI.kv(kvRows) + membersSection + splitSection,
      actionsHtml: closeBtn,
      split: false,
      attrs: { "data-dm-merge-view": m.id }
    });
  };

  Panel.prototype.render = function () {
    this.host.hidden = false;
    var html = this.proposalsListCardHtml();
    if (this.currentProposal) html += this.proposalDetailCardHtml(this.currentProposal);
    html += this.mergesListCardHtml();
    if (this.currentMerge) html += this.mergeDetailCardHtml(this.currentMerge);
    setFragmentHtml(this.host, html);
    if (root.ClaireTime && typeof root.ClaireTime.upgrade === "function") root.ClaireTime.upgrade(this.host);
  };

  Panel.prototype.jumpToProposal = function (proposalId) {
    var self = this;
    var found = this.proposals.filter(function (p) { return p.id === proposalId; })[0];
    if (found) {
      this.currentProposal = found;
      this.message = null;
      this.render();
      var view = this.host.querySelector("[data-dm-proposal-view]");
      if (view && view.scrollIntoView) view.scrollIntoView({ block: "start" });
      return;
    }
    this.filters.proposalStatus = "";
    this.wantedProposal = proposalId;
    this.load().then(function () {
      var el = self.host.querySelector("[data-dm-proposal-view]");
      if (el && el.scrollIntoView) el.scrollIntoView({ block: "start" });
    });
  };

  Panel.prototype.jumpToMerge = function (mergeId) {
    var self = this;
    var found = this.merges.filter(function (m) { return m.id === mergeId; })[0];
    if (found) {
      this.currentMerge = found;
      this.message = null;
      this.render();
      var view = this.host.querySelector("[data-dm-merge-view]");
      if (view && view.scrollIntoView) view.scrollIntoView({ block: "start" });
      return;
    }
    this.filters.mergeState = "";
    this.wantedMerge = mergeId;
    this.load().then(function () {
      var el = self.host.querySelector("[data-dm-merge-view]");
      if (el && el.scrollIntoView) el.scrollIntoView({ block: "start" });
    });
  };

  Panel.prototype.bind = function () {
    var self = this;
    this.host.addEventListener("change", function (ev) {
      var propSel = ev.target.closest("[data-dm-proposal-filter]");
      if (propSel) {
        self.filters.proposalStatus = propSel.value;
        self.currentProposal = null;
        self.message = null;
        self.load();
        return;
      }
      var mergeSel = ev.target.closest("[data-dm-merge-filter]");
      if (mergeSel) {
        self.filters.mergeState = mergeSel.value;
        self.currentMerge = null;
        self.message = null;
        self.load();
      }
    });

    this.host.addEventListener("click", function (ev) {
      var btn = ev.target.closest("button");
      if (!btn || !self.host.contains(btn)) return;

      if (btn.hasAttribute("data-dm-reload")) {
        self.message = null;
        self.load();
        return;
      }
      if (btn.hasAttribute("data-dm-close-proposal")) {
        self.currentProposal = null;
        self.message = null;
        self.render();
        return;
      }
      if (btn.hasAttribute("data-dm-close-merge")) {
        self.currentMerge = null;
        self.message = null;
        self.render();
        return;
      }
      if (btn.hasAttribute("data-dm-open-proposal")) {
        var pid = Number(btn.getAttribute("data-dm-open-proposal"));
        self.currentProposal = self.proposals.filter(function (p) { return p.id === pid; })[0] || null;
        self.message = null;
        self.render();
        var pView = self.host.querySelector("[data-dm-proposal-view]");
        if (pView && pView.scrollIntoView) pView.scrollIntoView({ block: "start" });
        return;
      }
      if (btn.hasAttribute("data-dm-open-merge")) {
        var mid = Number(btn.getAttribute("data-dm-open-merge"));
        self.currentMerge = self.merges.filter(function (m) { return m.id === mid; })[0] || null;
        self.message = null;
        self.render();
        var mView = self.host.querySelector("[data-dm-merge-view]");
        if (mView && mView.scrollIntoView) mView.scrollIntoView({ block: "start" });
        return;
      }
      if (btn.hasAttribute("data-dm-jump-proposal")) {
        self.jumpToProposal(Number(btn.getAttribute("data-dm-jump-proposal")));
        return;
      }
      if (btn.hasAttribute("data-dm-jump-merge")) {
        self.jumpToMerge(Number(btn.getAttribute("data-dm-jump-merge")));
        return;
      }

      if (btn.hasAttribute("data-dm-verdict") && self.currentProposal) {
        var p = self.currentProposal;
        var verdict = btn.getAttribute("data-dm-verdict");
        var body = { verdict: verdict };
        var noteEl = self.host.querySelector("[data-dm-note]");
        if (noteEl && noteEl.value.trim()) body.note = noteEl.value.trim();
        btn.disabled = true;
        request("POST", v1Base(self.kb) + "/proposals/" + encodeURIComponent(p.id) + "/verdict", body).then(function (r) {
          if (!r.ok) {
            self.message = { tone: "danger", text: errorText(r) };
            self.render();
            return;
          }
          self.currentProposal = r.data && r.data.proposal ? r.data.proposal : null;
          if (r.data && r.data.merge) self.currentMerge = r.data.merge;
          self.message = { tone: "ok", text: tr("console.js.doc_merge.done." + verdict) };
          self.load();
        });
        return;
      }

      if (btn.hasAttribute("data-dm-split")) {
        var mergeId = Number(btn.getAttribute("data-dm-split"));
        var reasonEl = self.host.querySelector("[data-dm-split-reason]");
        var reason = reasonEl ? reasonEl.value.trim() : "";
        btn.disabled = true;
        request("POST", v1Base(self.kb) + "/" + encodeURIComponent(mergeId) + "/split", { reason: reason }).then(function (r) {
          if (!r.ok) {
            self.message = { tone: "danger", text: errorText(r) };
            self.render();
            return;
          }
          self.currentMerge = r.data && r.data.merge ? r.data.merge : null;
          self.message = { tone: "ok", text: tr("console.js.doc_merge.done.split") };
          self.load();
        });
      }
    });

    document.addEventListener("claire:document-merge-changed", function () { self.load(); });
    if (this.scope === "shared") {
      document.addEventListener("claire:document-merge-kb", function (ev) {
        var kb = ev.detail && ev.detail.kb ? String(ev.detail.kb) : "";
        if (!kb || kb === self.kb) return;
        self.kb = kb;
        self.currentProposal = null;
        self.currentMerge = null;
        self.message = null;
        self.load();
      });
    }
  };

  function init() {
    Array.prototype.forEach.call(document.querySelectorAll('[data-console-host="document-merge"]'), function (host) {
      var panel = new Panel(host);
      panel.bind();
      panel.load();
    });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})(window);

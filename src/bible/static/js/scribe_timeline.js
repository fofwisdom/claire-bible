/* Shared KB Case Collaboration & Scribe ActivityPub Timeline UI component. */
(function (root) {
  "use strict";

  function ui() { return root.ClaireUi; }
  function t(key, params) { return ui().t(key, params); }
  function esc(v) { return ui().esc(v); }

  function kbPath(kbNumber, sub) {
    return "/kb/" + encodeURIComponent(String(kbNumber)) + "/" + (sub || "");
  }

  function kbEndpoint(kbNumber, key, params, query) {
    var base = "/kb/" + encodeURIComponent(String(kbNumber));
    if (root.ClaireApi && typeof root.ClaireApi.url === "function") {
      return root.ClaireApi.url(key, params, query, { kbBase: base });
    }
    var fallbacks = {
      "kb.caseSynthesis": "/cases/{case_id}/synthesis",
      "kb.caseGuardrails": "/cases/{case_id}/guardrails",
      "kb.eventsStream": "/events/stream"
    };
    var tpl = fallbacks[key] || "";
    var p = params || {};
    var out = base + tpl.replace(/\{([a-zA-Z0-9_]+)\}/g, function (_, name) {
      return encodeURIComponent(String(p[name] != null ? p[name] : ""));
    });
    if (query) {
      var sp = new URLSearchParams();
      Object.keys(query).forEach(function (qKey) {
        var val = query[qKey];
        if (val !== undefined && val !== null && val !== "") sp.append(qKey, String(val));
      });
      var qs = sp.toString();
      if (qs) out += (out.indexOf("?") === -1 ? "?" : "&") + qs;
    }
    return out;
  }

  function claimKindLabel(kind) {
    var key = "scribe.claim_kind." + String(kind || "consensus");
    var val = t(key);
    return val === key ? String(kind || "consensus") : val;
  }

  function claimStanceLabel(stance) {
    var key = "scribe.claim_stance." + String(stance || "propose");
    var val = t(key);
    return val === key ? String(stance || "propose") : val;
  }

  function roundStatusLabel(status) {
    var key = "scribe.round_status." + String(status || "open");
    var val = t(key);
    return val === key ? String(status || "open") : val;
  }

  function sanitizeHtml(rawHtml, fallbackText) {
    if (!rawHtml) return "<p>" + esc(fallbackText || "") + "</p>";
    if (root.DOMPurify && typeof root.DOMPurify.sanitize === "function") {
      return root.DOMPurify.sanitize(String(rawHtml));
    }
    return String(rawHtml);
  }

  function caseStatusTone(status) {
    if (status === "resolved") return "ok";
    if (status === "in_progress") return "acc";
    if (status === "archived") return "warn";
    return "neutral";
  }

  function caseStatusLabel(status) {
    var key = "scribe.case_status." + String(status || "open");
    var val = t(key);
    return val === key ? String(status || "open") : val;
  }

  function entryKindLabel(kind) {
    var key = "scribe.entry_kind." + String(kind || "note");
    var val = t(key);
    return val === key ? String(kind || "note") : val;
  }

  function openTerminateScribeDialog(opts) {
    var kbNumber = opts && opts.kbNumber;
    var kbLabel = (opts && opts.kbLabel) || kbNumber;
    var box = document.createElement("form");
    box.className = "claire-panel-inner";
    box.innerHTML =
      '<div class="claire-note danger"><span>' + esc(t("console.js.kb.scribe_terminate_warn")) + "</span></div>" +
      '<div class="claire-field">' +
      '  <label class="claire-field-label" for="scribe-term-confirm-input">' + esc(kbLabel) + "</label>" +
      '  <input id="scribe-term-confirm-input" type="text" class="claire-input" autocomplete="off" spellcheck="false" placeholder="' + esc(t("console.js.kb.scribe_terminate_placeholder")) + '"/>' +
      "</div>" +
      '<div id="scribe-term-err" class="claire-note warn" hidden></div>';

    var inp = box.querySelector("#scribe-term-confirm-input");
    var errEl = box.querySelector("#scribe-term-err");

    return ui().openDialog({
      title: t("console.js.kb.scribe_terminate_btn"),
      icon: "archive",
      danger: true,
      bodyEl: box,
      submitLabel: t("console.js.kb.scribe_terminate_btn"),
      onOpen: function (_dlg, _b, submitBtn) {
        if (submitBtn) submitBtn.disabled = true;
        if (inp) {
          inp.addEventListener("input", function () {
            if (submitBtn) submitBtn.disabled = inp.value.trim() !== "TERMINATE";
          });
          inp.focus();
        }
        box.addEventListener("submit", function (ev) {
          ev.preventDefault();
          if (submitBtn && !submitBtn.disabled) submitBtn.click();
        });
      },
      onSubmit: function (_dlg, _b, submitBtn) {
        if (!inp || inp.value.trim() !== "TERMINATE") return false;
        if (submitBtn) submitBtn.disabled = true;
        errEl.hidden = true;
        return ui().request(kbPath(kbNumber, "scribe-federation/terminate"), {
          method: "POST",
          body: { confirm: true }
        }).then(function (res) {
          if (!res.ok) {
            if (submitBtn) submitBtn.disabled = false;
            errEl.textContent = ui().errorText(res);
            errEl.hidden = false;
            return false;
          }
          ui().toast(t("console.js.kb.scribe_terminate_done"), "ok");
          if (opts && typeof opts.onTerminated === "function") opts.onTerminated(res.data);
          return true;
        });
      }
    });
  }

  function mount(host, opts) {
    if (!host || !ui()) return null;
    if (host._scribeTimelineCtrl && typeof host._scribeTimelineCtrl.unmount === "function") {
      host._scribeTimelineCtrl.unmount({ keepDom: true });
    }
    var o = opts || {};
    var kbNumber = String(o.kbNumber || "");
    if (!kbNumber) {
      host.replaceChildren();
      return null;
    }

    var wrapCard = Boolean(o.wrapCard);
    var unmounted = false;
    var sseSource = null;
    var sseKbNumber = "";
    var sseDeferTimer = null;
    var sseRefreshTimer = null;
    var ssePendingFlags = { cases: false, detail: false, timeline: false, synthesis: false, guardrails: false };
    var loadListenerBound = false;
    var visibilityObserver = null;

    var state = {
      kb: o.kb || null,
      cases: [],
      selectedCaseId: o.caseId || null,
      selectedCaseDetail: null,
      agents: [],
      selectedAgentId: "",
      permissions: null,
      canTerminateKb: false,
      guardrails: null,
      synthesis: null,
      entries: [],
      replyToNumber: null,
      attachedMedia: [],
      digestOpen: false,
      digest: null,
      lastResearchResult: null,
      lastEventId: null,
      liveConnected: false,
      composerDraft: "",
      composerKind: "feedback",
      loading: false
    };

    function currentScribeState() {
      if (state.permissions && state.permissions.scribe_state) return state.permissions.scribe_state;
      return (state.kb && state.kb.scribe_federation_state) || "disabled";
    }

    function canManageGuardrails() {
      if (o.isModerator || o.canManageGuardrails) return true;
      if (state.kb && (state.kb.role === "moderator" || state.kb.role === "admin")) return true;
      if (state.canTerminateKb || (state.permissions && state.permissions.can_terminate)) return true;
      return false;
    }

    function currentGuardrails() {
      if (state.guardrails) return state.guardrails;
      if (state.synthesis && state.synthesis.guardrails) return state.synthesis.guardrails;
      if (state.permissions && state.permissions.case_breaker_state) {
        return {
          kb_number: kbNumber,
          case_number: state.selectedCaseId,
          breaker_state: state.permissions.case_breaker_state,
          breaker_reason: "",
          turn_budget_limit: state.permissions.case_turn_budget_limit,
          turns_used: state.permissions.case_turns_used || 0,
          turns_remaining: state.permissions.case_turns_remaining
        };
      }
      return null;
    }

    function isHostVisible() {
      if (!host || !host.isConnected) return false;
      if (host.hidden || host.closest("[hidden]")) return false;
      if (typeof root.getComputedStyle === "function") {
        var cur = host;
        while (cur && cur.nodeType === 1) {
          var cs = root.getComputedStyle(cur);
          if (cs.display === "none" || cs.visibility === "hidden") return false;
          cur = cur.parentElement;
        }
      }
      return host.offsetParent !== null || (typeof host.getClientRects === "function" && host.getClientRects().length > 0);
    }

    function closeEventSource() {
      if (sseDeferTimer) {
        clearTimeout(sseDeferTimer);
        sseDeferTimer = null;
      }
      if (sseRefreshTimer) {
        clearTimeout(sseRefreshTimer);
        sseRefreshTimer = null;
      }
      if (sseSource) {
        try { sseSource.close(); } catch (_) {}
        sseSource = null;
      }
      sseKbNumber = "";
      if (state.liveConnected) {
        state.liveConnected = false;
        var liveBadge = host.querySelector("[data-scribe-live-badge]");
        if (liveBadge) liveBadge.hidden = true;
      }
    }

    function flushSseRefresh() {
      sseRefreshTimer = null;
      if (unmounted) return;
      var flags = Object.assign({}, ssePendingFlags);
      ssePendingFlags = { cases: false, detail: false, timeline: false, synthesis: false, guardrails: false };
      var jobs = [];
      if (flags.cases) {
        jobs.push(ui().request(kbPath(kbNumber, "cases")).then(function (res) {
          if (res.ok && res.data && Array.isArray(res.data.items)) state.cases = res.data.items;
        }));
      }
      if (flags.detail && state.selectedCaseId) {
        jobs.push(ui().request(kbPath(kbNumber, "cases/" + encodeURIComponent(state.selectedCaseId))).then(function (res) {
          if (res.ok && res.data && res.data.case) state.selectedCaseDetail = res.data.case;
        }));
      }
      if (flags.timeline) jobs.push(refreshTimeline());
      if (flags.synthesis) jobs.push(refreshSynthesis());
      if (flags.guardrails) jobs.push(refreshGuardrails());
      if (flags.timeline || flags.synthesis || flags.guardrails) jobs.push(refreshPermissions());
      if (jobs.length) {
        Promise.all(jobs).then(function () {
          if (!unmounted) draw();
        });
      }
    }

    function scheduleSseRefresh(nextFlags) {
      if (unmounted) return;
      Object.keys(nextFlags).forEach(function (k) {
        if (nextFlags[k]) ssePendingFlags[k] = true;
      });
      if (sseRefreshTimer) clearTimeout(sseRefreshTimer);
      sseRefreshTimer = setTimeout(flushSseRefresh, 90);
    }

    function handleSseEvent(eventType, ev) {
      if (unmounted) return;
      var parsed = null;
      if (ev && ev.data) {
        try { parsed = JSON.parse(ev.data); } catch (_) { parsed = null; }
      }
      var evId = (ev && ev.lastEventId) ? ev.lastEventId : (parsed && parsed.id != null ? String(parsed.id) : null);
      if (evId != null && evId !== "") state.lastEventId = evId;
      var evCase = parsed && parsed.case_number ? String(parsed.case_number) : "";
      var sameCase = !evCase || !state.selectedCaseId || evCase === String(state.selectedCaseId);
      if (eventType === "case.created" || eventType === "case.updated") {
        scheduleSseRefresh({ cases: true, detail: sameCase });
      } else if (eventType === "case.item_added") {
        if (sameCase) scheduleSseRefresh({ detail: true, synthesis: true });
      } else if (eventType === "timeline.posted" || eventType === "timeline.reacted" || eventType === "research.recorded") {
        if (sameCase) scheduleSseRefresh({ timeline: true, guardrails: true });
      } else if (eventType === "synthesis.submitted" || eventType === "synthesis.handoff" || eventType === "synthesis.converged") {
        if (sameCase) scheduleSseRefresh({ synthesis: true, timeline: true, guardrails: true });
      } else if (eventType === "guardrails.updated" || eventType === "guardrails.paused" || eventType === "guardrails.resumed" || eventType === "guardrails.budget_exhausted") {
        if (sameCase) scheduleSseRefresh({ guardrails: true, synthesis: true });
      }
    }

    function openEventSourceNow() {
      sseDeferTimer = null;
      if (unmounted || typeof root.EventSource !== "function") return;
      if (!kbNumber || currentScribeState() !== "active" || !isHostVisible()) return;
      if (typeof document !== "undefined" && document.readyState !== "complete") return;
      if (sseSource && sseSource.readyState !== 2 && sseKbNumber === kbNumber) return;
      closeEventSource();
      var query = state.lastEventId != null ? { since_id: state.lastEventId } : null;
      var streamUrl = kbEndpoint(kbNumber, "kb.eventsStream", null, query);
      var es = new root.EventSource(streamUrl, { withCredentials: true });
      sseSource = es;
      sseKbNumber = kbNumber;
      es.addEventListener("open", function () {
        if (sseSource !== es || unmounted) return;
        state.liveConnected = true;
        var liveBadge = host.querySelector("[data-scribe-live-badge]");
        if (liveBadge) liveBadge.hidden = false;
      });
      es.addEventListener("error", function () {
        if (sseSource !== es || unmounted) return;
        state.liveConnected = false;
        var liveBadge = host.querySelector("[data-scribe-live-badge]");
        if (liveBadge) liveBadge.hidden = true;
      });
      [
        "case.created",
        "case.updated",
        "case.item_added",
        "timeline.posted",
        "timeline.reacted",
        "research.recorded",
        "synthesis.submitted",
        "synthesis.handoff",
        "synthesis.converged",
        "guardrails.updated",
        "guardrails.paused",
        "guardrails.resumed",
        "guardrails.budget_exhausted"
      ].forEach(function (evType) {
        es.addEventListener(evType, function (ev) {
          if (sseSource !== es || unmounted) return;
          handleSseEvent(evType, ev);
        });
      });
    }

    function onWindowLoad() {
      loadListenerBound = false;
      if (unmounted) return;
      setTimeout(syncEventSource, 0);
    }

    function syncEventSource() {
      if (unmounted || typeof root.EventSource !== "function") {
        closeEventSource();
        return;
      }
      if (!kbNumber || currentScribeState() !== "active" || !isHostVisible()) {
        closeEventSource();
        return;
      }
      if (typeof document !== "undefined" && document.readyState !== "complete") {
        if (!loadListenerBound && typeof root.addEventListener === "function") {
          loadListenerBound = true;
          root.addEventListener("load", onWindowLoad, { once: true });
        }
        return;
      }
      if (sseSource && sseSource.readyState !== 2 && sseKbNumber === kbNumber) return;
      if (!sseDeferTimer) {
        sseDeferTimer = setTimeout(openEventSourceNow, 0);
      }
    }

    function onVisibilitySignal() {
      syncEventSource();
    }

    if (typeof root.MutationObserver === "function" && typeof document !== "undefined" && document.body) {
      visibilityObserver = new root.MutationObserver(function () {
        if (!host.isConnected) {
          closeEventSource();
          return;
        }
        syncEventSource();
      });
      visibilityObserver.observe(document.body, {
        attributes: true,
        attributeFilter: ["hidden"],
        subtree: true
      });
    }
    if (typeof document !== "undefined") {
      document.addEventListener("claire:tabchange", onVisibilitySignal);
    }
    if (typeof root.addEventListener === "function") {
      root.addEventListener("pagehide", closeEventSource);
    }

    function openCreateCaseDialog() {
      var box = document.createElement("form");
      box.className = "claire-panel-inner";
      box.innerHTML =
        '<div class="claire-field">' +
        '  <label class="claire-field-label" for="scribe-new-case-title">' + esc(t("scribe.case_title")) + "</label>" +
        '  <input id="scribe-new-case-title" type="text" class="claire-input" required maxlength="200"/>' +
        "</div>" +
        '<div class="claire-field">' +
        '  <label class="claire-field-label" for="scribe-new-case-summary">' + esc(t("scribe.case_summary")) + "</label>" +
        '  <textarea id="scribe-new-case-summary" class="claire-textarea" maxlength="2000"></textarea>' +
        "</div>" +
        '<div id="scribe-new-case-err" class="claire-note warn" hidden></div>';

      return ui().openDialog({
        title: t("scribe.new_case"),
        icon: "briefcase",
        bodyEl: box,
        submitLabel: t("scribe.new_case"),
        onOpen: function (_d, _b, submitBtn) {
          box.addEventListener("submit", function (ev) {
            ev.preventDefault();
            if (submitBtn) submitBtn.click();
          });
        },
        onSubmit: function (_d, _b, submitBtn) {
          if (!box.reportValidity()) return false;
          if (submitBtn) submitBtn.disabled = true;
          var payload = {
            title: box.querySelector("#scribe-new-case-title").value.trim(),
            summary: box.querySelector("#scribe-new-case-summary").value.trim()
          };
          if (state.selectedAgentId) payload.agent_id = state.selectedAgentId;
          return ui().request(kbPath(kbNumber, "cases"), { method: "POST", body: payload }).then(function (res) {
            if (!res.ok || !res.data || !res.data.case) {
              if (submitBtn) submitBtn.disabled = false;
              var errEl = box.querySelector("#scribe-new-case-err");
              errEl.textContent = ui().errorText(res);
              errEl.hidden = false;
              return false;
            }
            state.selectedCaseId = res.data.case.number;
            ui().toast(t("scribe.case_created"), "ok");
            refreshAll();
            return true;
          });
        }
      });
    }

    function openLinkItemDialog() {
      if (!state.selectedCaseId) return Promise.resolve();
      var box = document.createElement("form");
      box.className = "claire-panel-inner";
      box.innerHTML =
        '<div class="claire-field">' +
        '  <label class="claire-field-label" for="scribe-link-kind">' + esc(t("scribe.item_kind")) + "</label>" +
        '  <select id="scribe-link-kind" class="claire-select">' +
        '    <option value="document">' + esc(t("scribe.item_kind.document")) + "</option>" +
        '    <option value="entity">' + esc(t("scribe.item_kind.entity")) + "</option>" +
        "  </select>" +
        "</div>" +
        '<div class="claire-field">' +
        '  <label class="claire-field-label" for="scribe-link-id">' + esc(t("scribe.item_id")) + "</label>" +
        '  <select id="scribe-link-id" class="claire-select" required><option value="">' + esc(t("kb.ui.loading")) + "</option></select>" +
        "</div>" +
        '<div class="claire-field">' +
        '  <label class="claire-field-label" for="scribe-link-note">' + esc(t("scribe.item_note")) + "</label>" +
        '  <input id="scribe-link-note" type="text" class="claire-input" maxlength="500"/>' +
        "</div>" +
        '<div id="scribe-link-err" class="claire-note warn" hidden></div>';

      var kindSel = box.querySelector("#scribe-link-kind");
      var idSel = box.querySelector("#scribe-link-id");

      function loadCandidates() {
        var kind = kindSel.value;
        var loadingOpt = document.createElement("option");
        loadingOpt.value = "";
        loadingOpt.textContent = t("kb.ui.loading");
        idSel.replaceChildren(loadingOpt);
        var endpoint = kind === "entity"
          ? ("/api/v1/kbs/" + encodeURIComponent(String(kbNumber)) + "/entities?limit=50")
          : kbPath(kbNumber, "documents?limit=50");
        ui().request(endpoint).then(function (res) {
          idSel.replaceChildren();
          var list = kind === "entity"
            ? ((res.ok && res.data && (res.data.entities || res.data.items)) || [])
            : ((res.ok && res.data && (res.data.documents || res.data.items)) || []);
          if (!list.length) {
            var emptyOpt = document.createElement("option");
            emptyOpt.value = "";
            emptyOpt.textContent = t("kb.ui.empty_list");
            idSel.appendChild(emptyOpt);
            return;
          }
          list.forEach(function (it) {
            var opt = document.createElement("option");
            opt.value = String(it.id);
            opt.textContent = kind === "entity" ? (String(it.name || it.label || it.id) + " (" + String(it.type || "") + ")") : String(it.title || it.id);
            idSel.appendChild(opt);
          });
        });
      }

      return ui().openDialog({
        title: t("scribe.link_item"),
        icon: "link",
        bodyEl: box,
        submitLabel: t("scribe.link_item"),
        onOpen: function () {
          kindSel.addEventListener("change", loadCandidates);
          loadCandidates();
        },
        onSubmit: function (_d, _b, submitBtn) {
          if (!idSel.value) return false;
          if (submitBtn) submitBtn.disabled = true;
          var payload = {
            item_kind: kindSel.value,
            item_id: idSel.value,
            note: box.querySelector("#scribe-link-note").value.trim()
          };
          if (state.selectedAgentId) payload.agent_id = state.selectedAgentId;
          return ui().request(kbPath(kbNumber, "cases/" + encodeURIComponent(state.selectedCaseId) + "/items"), {
            method: "POST",
            body: payload
          }).then(function (res) {
            if (!res.ok) {
              if (submitBtn) submitBtn.disabled = false;
              var errEl = box.querySelector("#scribe-link-err");
              errEl.textContent = ui().errorText(res);
              errEl.hidden = false;
              return false;
            }
            ui().toast(t("scribe.item_linked"), "ok");
            refreshSelectedCase();
            return true;
          });
        }
      });
    }

    function openContextualResearchDialog() {
      if (!state.selectedCaseId || !state.selectedAgentId) return Promise.resolve();
      var detail = state.selectedCaseDetail;
      var linkedItems = (detail && Array.isArray(detail.items)) ? detail.items : [];
      var anchorOpts = ['<option value="">' + esc(t("scribe.research_anchor_none")) + "</option>"];
      linkedItems.forEach(function (it) {
        var prefix = it.item_kind === "entity" ? "node:" : "doc:";
        var kindLbl = it.item_kind === "entity" ? t("scribe.research_anchor_entity") : t("scribe.research_anchor_doc");
        var itemLabel = "[" + kindLbl + "] " + String(it.title || it.name || it.item_id);
        anchorOpts.push('<option value="' + esc(prefix + String(it.item_id)) + '">' + esc(itemLabel) + "</option>");
      });

      var box = document.createElement("form");
      box.className = "claire-panel-inner";
      box.innerHTML =
        '<div class="claire-field">' +
        '  <label class="claire-field-label" for="scribe-research-query">' + esc(t("scribe.research_query")) + "</label>" +
        '  <input id="scribe-research-query" type="text" class="claire-input" required maxlength="500" placeholder="' + esc(t("scribe.research_query_placeholder")) + '"/>' +
        "</div>" +
        '<div class="claire-field">' +
        '  <label class="claire-field-label" for="scribe-research-anchor">' + esc(t("scribe.research_anchor")) + "</label>" +
        '  <select id="scribe-research-anchor" class="claire-select">' + anchorOpts.join("") + "</select>" +
        "</div>" +
        '<div class="claire-field">' +
        '  <label class="claire-field-label" for="scribe-research-report">' + esc(t("scribe.research_report")) + "</label>" +
        '  <textarea id="scribe-research-report" class="claire-textarea" maxlength="6000" placeholder="' + esc(t("scribe.research_report_placeholder")) + '"></textarea>' +
        "</div>" +
        '<div class="claire-field">' +
        '  <label class="claire-field-label" for="scribe-research-sources">' + esc(t("scribe.research_sources")) + "</label>" +
        '  <textarea id="scribe-research-sources" class="claire-textarea" placeholder="' + esc(t("scribe.research_sources_placeholder")) + '"></textarea>' +
        "</div>" +
        '<div id="scribe-research-err" class="claire-note warn" hidden></div>';

      var queryInp = box.querySelector("#scribe-research-query");
      var anchorSel = box.querySelector("#scribe-research-anchor");
      var reportInp = box.querySelector("#scribe-research-report");
      var sourcesInp = box.querySelector("#scribe-research-sources");
      var errEl = box.querySelector("#scribe-research-err");

      return ui().openDialog({
        title: t("scribe.research_dlg_title"),
        icon: "search",
        bodyEl: box,
        submitLabel: t("scribe.research_btn"),
        onOpen: function (_d, _b, submitBtn) {
          box.addEventListener("submit", function (ev) {
            ev.preventDefault();
            if (submitBtn && !submitBtn.disabled) submitBtn.click();
          });
          if (queryInp) queryInp.focus();
        },
        onSubmit: function (_d, _b, submitBtn) {
          errEl.hidden = true;
          if (!box.reportValidity()) return false;
          var queryVal = queryInp ? queryInp.value.trim() : "";
          if (!queryVal) return false;

          var anchorVal = anchorSel ? anchorSel.value : "";
          var nodeId = anchorVal.indexOf("node:") === 0 ? anchorVal.slice(5) : null;
          var docId = anchorVal.indexOf("doc:") === 0 ? anchorVal.slice(4) : null;
          var reportVal = reportInp ? reportInp.value.trim() : "";

          var rawLines = sourcesInp ? sourcesInp.value.split(/\r?\n/) : [];
          var sources = [];
          for (var i = 0; i < rawLines.length; i += 1) {
            var line = rawLines[i].trim();
            if (!line) continue;
            if (!/^https?:\/\/\S+$/i.test(line)) {
              errEl.textContent = t("scribe.research_source_url_invalid");
              errEl.hidden = false;
              return false;
            }
            sources.push({ kind: "external", url: line, title: "" });
          }

          if (submitBtn) submitBtn.disabled = true;
          var payload = {
            agent_id: state.selectedAgentId,
            query: queryVal,
            node_id: nodeId,
            doc_id: docId,
            report: reportVal || null,
            sources: sources
          };
          return ui().request(kbPath(kbNumber, "cases/" + encodeURIComponent(state.selectedCaseId) + "/research"), {
            method: "POST",
            body: payload
          }).then(function (res) {
            if (!res.ok || !res.data) {
              if (submitBtn) submitBtn.disabled = false;
              errEl.textContent = ui().errorText(res);
              errEl.hidden = false;
              return false;
            }
            state.lastResearchResult = res.data;
            ui().toast(t("scribe.research_done"), "ok");
            Promise.all([refreshTimeline(), refreshGuardrails(), refreshPermissions()]).then(draw);
            return true;
          });
        }
      });
    }

    function openMediaDialog() {
      var box = document.createElement("form");
      box.className = "claire-panel-inner";
      var defaultSpecs = {
        chart: JSON.stringify({
          chart_type: "bar",
          title: "Case Evidence Distribution",
          x_label: "Source",
          y_label: "Weight",
          labels: ["Doc A", "Doc B", "Doc C"],
          series: [{ name: "Score", values: [82, 64, 91] }]
        }, null, 2),
        graph: JSON.stringify({
          title: "Case Tension Graph",
          nodes: [
            { id: "n1", label: "Claim A", group: "Evidence" },
            { id: "n2", label: "Counter B", group: "Tension" },
            { id: "n3", label: "Synthesis", group: "Consensus" }
          ],
          edges: [
            { source: "n1", target: "n3", label: "supports" },
            { source: "n2", target: "n3", label: "refines" }
          ]
        }, null, 2),
        animation: JSON.stringify({
          format: "gif",
          duration_ms: 450,
          frames: [
            { kind: "chart", chart_type: "bar", title: "Confidence Shift (Step 1)", labels: ["H1", "H2"], series: [{ name: "Confidence", values: [40, 60] }] },
            { kind: "chart", chart_type: "bar", title: "Confidence Shift (Step 2)", labels: ["H1", "H2"], series: [{ name: "Confidence", values: [78, 35] }] }
          ]
        }, null, 2)
      };

      box.innerHTML =
        '<div class="claire-field">' +
        '  <label class="claire-field-label" for="scribe-media-kind">' + esc(t("scribe.media_kind")) + "</label>" +
        '  <select id="scribe-media-kind" class="claire-select">' +
        '    <option value="chart">' + esc(t("scribe.media_kind.chart")) + "</option>" +
        '    <option value="graph">' + esc(t("scribe.media_kind.graph")) + "</option>" +
        '    <option value="animation">' + esc(t("scribe.media_kind.animation")) + "</option>" +
        '    <option value="image">' + esc(t("scribe.media_kind.image")) + "</option>" +
        "  </select>" +
        "</div>" +
        '<div class="claire-field">' +
        '  <label class="claire-field-label" for="scribe-media-alt">' + esc(t("scribe.media_alt")) + "</label>" +
        '  <input id="scribe-media-alt" type="text" class="claire-input" maxlength="400" value="Case analytical visual"/>' +
        "</div>" +
        '<div class="claire-field" id="scribe-media-spec-wrap">' +
        '  <label class="claire-field-label" for="scribe-media-spec">' + esc(t("scribe.media_spec")) + "</label>" +
        '  <textarea id="scribe-media-spec" class="claire-textarea" style="min-height:11rem;font-family:var(--font-mono,monospace)">' + esc(defaultSpecs.chart) + "</textarea>" +
        "</div>" +
        '<div class="claire-field" id="scribe-media-file-wrap" hidden>' +
        '  <label class="claire-field-label" for="scribe-media-file">' + esc(t("scribe.media_file")) + "</label>" +
        '  <input id="scribe-media-file" type="file" class="claire-input" accept="image/png,image/jpeg,image/webp,image/gif"/>' +
        "</div>" +
        '<div id="scribe-media-err" class="claire-note warn" hidden></div>';

      var kindSel = box.querySelector("#scribe-media-kind");
      var specWrap = box.querySelector("#scribe-media-spec-wrap");
      var specArea = box.querySelector("#scribe-media-spec");
      var fileWrap = box.querySelector("#scribe-media-file-wrap");
      var fileInp = box.querySelector("#scribe-media-file");
      var errEl = box.querySelector("#scribe-media-err");

      return ui().openDialog({
        title: t("scribe.media_dlg_title"),
        icon: "chart",
        bodyEl: box,
        submitLabel: t("scribe.media_btn"),
        onOpen: function () {
          kindSel.addEventListener("change", function () {
            var k = kindSel.value;
            var isFile = k === "image";
            specWrap.hidden = isFile;
            fileWrap.hidden = !isFile;
            if (!isFile && defaultSpecs[k]) specArea.value = defaultSpecs[k];
          });
        },
        onSubmit: function (_d, _b, submitBtn) {
          errEl.hidden = true;
          var k = kindSel.value;
          var altText = box.querySelector("#scribe-media-alt").value.trim();
          if (k === "image") {
            var f = fileInp && fileInp.files && fileInp.files[0];
            if (!f) {
              errEl.textContent = t("scribe.media_file");
              errEl.hidden = false;
              return false;
            }
            if (submitBtn) submitBtn.disabled = true;
            var fd = new FormData();
            fd.append("kind", "image");
            fd.append("alt_text", altText);
            if (state.selectedAgentId) fd.append("agent_id", state.selectedAgentId);
            if (state.selectedCaseId) fd.append("case_id", state.selectedCaseId);
            fd.append("file", f);
            return fetch(kbPath(kbNumber, "timeline/media"), {
              method: "POST",
              credentials: "same-origin",
              body: fd
            }).then(function (resp) {
              return resp.json().catch(function () { return {}; }).then(function (data) {
                if (!resp.ok || !data.media) {
                  if (submitBtn) submitBtn.disabled = false;
                  errEl.textContent = ui().errorText({ error: (data && data.error) || ("HTTP " + resp.status), data: data });
                  errEl.hidden = false;
                  return false;
                }
                state.attachedMedia.push(data.media);
                ui().toast(t("scribe.media_created"), "ok");
                draw();
                return true;
              });
            });
          }

          var parsedSpec;
          try {
            parsedSpec = JSON.parse(specArea.value);
          } catch (_) {
            errEl.textContent = "Invalid JSON spec";
            errEl.hidden = false;
            return false;
          }
          if (submitBtn) submitBtn.disabled = true;
          var payload = {
            kind: k,
            alt_text: altText,
            spec: parsedSpec
          };
          if (state.selectedAgentId) payload.agent_id = state.selectedAgentId;
          if (state.selectedCaseId) payload.case_id = state.selectedCaseId;
          return ui().request(kbPath(kbNumber, "timeline/media"), { method: "POST", body: payload }).then(function (res) {
            if (!res.ok || !res.data || !res.data.media) {
              if (submitBtn) submitBtn.disabled = false;
              errEl.textContent = ui().errorText(res);
              errEl.hidden = false;
              return false;
            }
            state.attachedMedia.push(res.data.media);
            ui().toast(t("scribe.media_created"), "ok");
            draw();
            return true;
          });
        }
      });
    }

    function openGuardrailsDialog() {
      if (!state.selectedCaseId) return Promise.resolve();
      var g = currentGuardrails() || {
        breaker_state: "closed",
        breaker_reason: "",
        turn_budget_limit: null,
        turns_used: 0
      };
      var isOpen = g.breaker_state === "open";
      var limitVal = g.turn_budget_limit != null ? String(g.turn_budget_limit) : "";
      var box = document.createElement("form");
      box.className = "claire-panel-inner";
      box.innerHTML =
        '<div class="claire-field">' +
        '  <label class="claire-field-label" for="scribe-guardrails-breaker">' + esc(t("scribe.guardrails_breaker_label")) + "</label>" +
        '  <select id="scribe-guardrails-breaker" class="claire-select">' +
        '    <option value="closed"' + (!isOpen ? " selected" : "") + ">" + esc(t("scribe.guardrails_running")) + "</option>" +
        '    <option value="open"' + (isOpen ? " selected" : "") + ">" + esc(t("scribe.guardrails_paused")) + "</option>" +
        "  </select>" +
        "</div>" +
        '<div class="claire-field">' +
        '  <label class="claire-field-label" for="scribe-guardrails-reason">' + esc(t("scribe.guardrails_reason_label")) + "</label>" +
        '  <input id="scribe-guardrails-reason" type="text" class="claire-input" maxlength="500" value="' + esc(g.breaker_reason || "") + '" placeholder="' + esc(t("scribe.guardrails_reason_placeholder")) + '"/>' +
        "</div>" +
        '<div class="claire-field">' +
        '  <label class="claire-field-label" for="scribe-guardrails-limit">' + esc(t("scribe.guardrails_budget_label")) + "</label>" +
        '  <input id="scribe-guardrails-limit" type="number" class="claire-input" min="0" max="100000" step="1" value="' + esc(limitVal) + '" placeholder="' + esc(t("scribe.guardrails_unlimited")) + '"/>' +
        '  <small class="console-field-hint">' + esc(t("scribe.guardrails_budget_hint", { used: Number(g.turns_used) || 0 })) + "</small>" +
        "</div>" +
        '<div class="pref-row">' +
        '  <div class="pref-row-label"><label for="scribe-guardrails-reset"><strong>' + esc(t("scribe.guardrails_reset_label")) + "</strong></label><span>" + esc(t("scribe.guardrails_reset_desc")) + "</span></div>" +
        '  <input id="scribe-guardrails-reset" type="checkbox" switch/>' +
        "</div>" +
        '<div id="scribe-guardrails-err" class="claire-note warn" hidden></div>';

      var breakerSel = box.querySelector("#scribe-guardrails-breaker");
      var reasonInp = box.querySelector("#scribe-guardrails-reason");
      var limitInp = box.querySelector("#scribe-guardrails-limit");
      var resetSwitch = box.querySelector("#scribe-guardrails-reset");
      var errEl = box.querySelector("#scribe-guardrails-err");

      return ui().openDialog({
        title: t("scribe.guardrails_dlg_title"),
        icon: "shield",
        bodyEl: box,
        submitLabel: t("common.action.save"),
        onOpen: function (_d, _b, submitBtn) {
          box.addEventListener("submit", function (ev) {
            ev.preventDefault();
            if (submitBtn && !submitBtn.disabled) submitBtn.click();
          });
        },
        onSubmit: function (_d, _b, submitBtn) {
          errEl.hidden = true;
          if (!box.reportValidity()) return false;
          var rawLimit = limitInp ? limitInp.value.trim() : "";
          var parsedLimit = null;
          if (rawLimit !== "") {
            parsedLimit = Number(rawLimit);
            if (!Number.isInteger(parsedLimit) || parsedLimit < 0 || parsedLimit > 100000) {
              errEl.textContent = t("scribe.guardrails_budget_invalid");
              errEl.hidden = false;
              return false;
            }
          }
          if (submitBtn) submitBtn.disabled = true;
          var payload = {
            breaker_state: breakerSel ? breakerSel.value : "closed",
            breaker_reason: reasonInp ? reasonInp.value.trim() : "",
            turn_budget_limit: parsedLimit,
            reset_turns: Boolean(resetSwitch && resetSwitch.checked)
          };
          var url = kbEndpoint(kbNumber, "kb.caseGuardrails", { case_id: state.selectedCaseId });
          return ui().request(url, { method: "PATCH", body: payload }).then(function (res) {
            if (!res.ok || !res.data) {
              if (submitBtn) submitBtn.disabled = false;
              errEl.textContent = ui().errorText(res);
              errEl.hidden = false;
              return false;
            }
            state.guardrails = res.data;
            ui().toast(t("scribe.guardrails_updated"), "ok");
            Promise.all([refreshPermissions(), refreshSynthesis()]).then(draw);
            return true;
          });
        }
      });
    }

    function toggleBreakerQuick() {
      if (!state.selectedCaseId) return;
      var g = currentGuardrails();
      var nextState = g && g.breaker_state === "open" ? "closed" : "open";
      var url = kbEndpoint(kbNumber, "kb.caseGuardrails", { case_id: state.selectedCaseId });
      ui().request(url, {
        method: "PATCH",
        body: { breaker_state: nextState }
      }).then(function (res) {
        if (!res.ok || !res.data) {
          ui().toast(ui().errorText(res), "danger");
          return;
        }
        state.guardrails = res.data;
        ui().toast(t(nextState === "open" ? "scribe.guardrails_paused_toast" : "scribe.guardrails_resumed_toast"), "ok");
        Promise.all([refreshPermissions(), refreshSynthesis()]).then(draw);
      });
    }

    function openSubmitSynthesisDialog() {
      if (!state.selectedCaseId) return Promise.resolve();
      var activeAgents = state.agents.filter(function (a) { return a.status === "active"; });
      if (!activeAgents.length) {
        ui().toast(t("scribe.no_agents"), "warn");
        return Promise.resolve();
      }
      var synth = state.synthesis || {};
      var existingClaims = Array.isArray(synth.claims) ? synth.claims : [];
      var openTensions = Array.isArray(synth.open_tensions) ? synth.open_tensions : [];
      var activeRound = synth.active_round || null;

      var agentOptsHtml = activeAgents.map(function (a) {
        return '<option value="' + esc(a.agent_id) + '"' + (String(a.agent_id) === String(state.selectedAgentId) ? " selected" : "") + ">" +
          esc(a.display_name + " (" + a.handle + (a.model_name ? " · " + a.model_name : "") + ")") + "</option>";
      }).join("");

      var handoffOptsHtml = activeAgents.map(function (a) {
        return '<option value="' + esc(a.agent_id) + '">' + esc(a.display_name + " (" + a.handle + ")") + "</option>";
      }).join("");

      var targetClaimOptsHtml = '<option value="">' + esc(t("scribe.synthesis_target_none")) + "</option>" +
        existingClaims.map(function (c) {
          var snip = String(c.statement || "").slice(0, 60);
          return '<option value="' + esc(c.claim_id) + '">' + esc("[" + claimKindLabel(c.claim_kind) + "] " + snip) + "</option>";
        }).join("");

      var resolveRowsHtml = openTensions.length
        ? '<div class="claire-field"><span class="claire-field-label">' + esc(t("scribe.synthesis_resolve_label")) + '</span><div class="scribe-synth-resolve-list">' +
          openTensions.map(function (c) {
            return '<label class="scribe-synth-resolve-item"><input type="checkbox" data-resolve-claim="' + esc(c.claim_id) + '"/><span>' + esc(c.statement) + "</span></label>";
          }).join("") + "</div></div>"
        : "";

      var box = document.createElement("form");
      box.className = "claire-panel-inner";
      box.innerHTML =
        '<div class="console-form-grid">' +
        '  <div class="claire-field">' +
        '    <label class="claire-field-label" for="scribe-synth-agent">' + esc(t("scribe.agent_select")) + "</label>" +
        '    <select id="scribe-synth-agent" class="claire-select" required>' + agentOptsHtml + "</select>" +
        "  </div>" +
        '  <div class="claire-field">' +
        '    <label class="claire-field-label" for="scribe-synth-round-status">' + esc(t("scribe.synthesis_round_status_label")) + "</label>" +
        '    <select id="scribe-synth-round-status" class="claire-select">' +
        '      <option value="open">' + esc(roundStatusLabel("open")) + "</option>" +
        '      <option value="converged">' + esc(roundStatusLabel("converged")) + "</option>" +
        "    </select>" +
        "  </div>" +
        "</div>" +
        '<div class="pref-row">' +
        '  <div class="pref-row-label"><label for="scribe-synth-new-round"><strong>' + esc(t("scribe.synthesis_new_round_label")) + "</strong></label><span>" + esc(t("scribe.synthesis_new_round_desc")) + "</span></div>" +
        '  <input id="scribe-synth-new-round" type="checkbox" switch' + (!activeRound || activeRound.status !== "open" ? " checked" : "") + "/>" +
        "</div>" +
        '<div class="claire-field">' +
        '  <label class="claire-field-label" for="scribe-synth-topic">' + esc(t("scribe.synthesis_topic_label")) + "</label>" +
        '  <input id="scribe-synth-topic" type="text" class="claire-input" maxlength="500" value="' + esc((activeRound && activeRound.status === "open" && activeRound.topic) ? activeRound.topic : "") + '" placeholder="' + esc(t("scribe.synthesis_topic_placeholder")) + '"/>' +
        "</div>" +
        '<div class="claire-field">' +
        '  <div class="scribe-band-head"><span class="claire-field-label">' + esc(t("scribe.synthesis_claims_label")) + '</span><button type="button" class="pref-btn pref-btn-sm claire-btn claire-btn-sm" id="scribe-synth-add-claim">' + ui().icon("plus") + " " + esc(t("scribe.synthesis_add_claim")) + "</button></div>" +
        '  <div id="scribe-synth-claims-list" class="scribe-synth-claims-list"></div>' +
        "</div>" +
        resolveRowsHtml +
        '<div class="console-form-grid">' +
        '  <div class="claire-field">' +
        '    <label class="claire-field-label" for="scribe-synth-handoff-agent">' + esc(t("scribe.synthesis_handoff_agent_label")) + "</label>" +
        '    <input id="scribe-synth-handoff-agent" type="text" class="claire-input" list="scribe-synth-agents-datalist" placeholder="' + esc(t("scribe.synthesis_handoff_agent_placeholder")) + '"/>' +
        '    <datalist id="scribe-synth-agents-datalist">' + handoffOptsHtml + "</datalist>" +
        "  </div>" +
        '  <div class="claire-field">' +
        '    <label class="claire-field-label" for="scribe-synth-handoff-note">' + esc(t("scribe.synthesis_handoff_note_label")) + "</label>" +
        '    <input id="scribe-synth-handoff-note" type="text" class="claire-input" maxlength="1000" placeholder="' + esc(t("scribe.synthesis_handoff_note_placeholder")) + '"/>' +
        "  </div>" +
        "</div>" +
        '<div class="claire-field">' +
        '  <label class="claire-field-label" for="scribe-synth-summary">' + esc(t("scribe.synthesis_summary_label")) + "</label>" +
        '  <textarea id="scribe-synth-summary" class="claire-textarea" maxlength="8000" placeholder="' + esc(t("scribe.synthesis_summary_placeholder")) + '"></textarea>' +
        "</div>" +
        '<div id="scribe-synth-err" class="claire-note warn" hidden></div>';

      var claimsHost = box.querySelector("#scribe-synth-claims-list");
      var addClaimBtn = box.querySelector("#scribe-synth-add-claim");
      var errEl = box.querySelector("#scribe-synth-err");

      function syncRemoveButtons() {
        var rows = claimsHost.querySelectorAll("[data-synth-claim-row]");
        rows.forEach(function (row) {
          var rm = row.querySelector("[data-rm-synth-claim]");
          if (rm) rm.disabled = rows.length <= 1;
        });
        if (addClaimBtn) addClaimBtn.disabled = rows.length >= 20;
      }

      function addClaimRow(initial) {
        var init = initial || {};
        var row = document.createElement("div");
        row.className = "scribe-synth-claim-row";
        row.setAttribute("data-synth-claim-row", "1");
        row.innerHTML =
          '<div class="console-form-grid">' +
          '  <label class="claire-field"><span class="claire-field-label">' + esc(t("scribe.synthesis_claim_kind")) + '</span>' +
          '    <select class="claire-select" data-claim-kind>' +
          ["consensus", "tension", "hypothesis", "evidence_link", "synthesis_summary"].map(function (k) {
            return '<option value="' + k + '"' + (init.claim_kind === k ? " selected" : "") + ">" + esc(claimKindLabel(k)) + "</option>";
          }).join("") +
          "    </select></label>" +
          '  <label class="claire-field"><span class="claire-field-label">' + esc(t("scribe.synthesis_claim_stance")) + '</span>' +
          '    <select class="claire-select" data-claim-stance>' +
          ["propose", "support", "challenge", "resolve", "abstain"].map(function (s) {
            return '<option value="' + s + '"' + (init.stance === s ? " selected" : "") + ">" + esc(claimStanceLabel(s)) + "</option>";
          }).join("") +
          "    </select></label>" +
          '  <label class="claire-field"><span class="claire-field-label">' + esc(t("scribe.synthesis_claim_confidence")) + '</span>' +
          '    <input type="number" class="claire-input" data-claim-confidence min="0" max="1" step="0.05" placeholder="0.80"/></label>' +
          '  <label class="claire-field"><span class="claire-field-label">' + esc(t("scribe.synthesis_claim_target")) + '</span>' +
          '    <select class="claire-select" data-claim-target>' + targetClaimOptsHtml + "</select></label>" +
          "</div>" +
          '<div class="scribe-synth-claim-stmt-row">' +
          '  <textarea class="claire-textarea" data-claim-statement required maxlength="2000" placeholder="' + esc(t("scribe.synthesis_claim_statement_placeholder")) + '"></textarea>' +
          '  <button type="button" class="pref-btn pref-btn-sm claire-btn claire-btn-sm" data-rm-synth-claim aria-label="' + esc(t("common.action.delete")) + '">' + ui().icon("close") + "</button>" +
          "</div>";
        var rmBtn = row.querySelector("[data-rm-synth-claim]");
        if (rmBtn) {
          rmBtn.addEventListener("click", function () {
            if (claimsHost.querySelectorAll("[data-synth-claim-row]").length <= 1) return;
            row.remove();
            syncRemoveButtons();
          });
        }
        claimsHost.appendChild(row);
        syncRemoveButtons();
      }

      addClaimRow({ claim_kind: "consensus", stance: "propose" });
      if (addClaimBtn) {
        addClaimBtn.addEventListener("click", function () {
          if (claimsHost.querySelectorAll("[data-synth-claim-row]").length < 20) {
            addClaimRow({ claim_kind: "hypothesis", stance: "propose" });
          }
        });
      }

      return ui().openDialog({
        title: t("scribe.synthesis_dlg_title"),
        icon: "merge",
        width: "680px",
        bodyEl: box,
        submitLabel: t("scribe.synthesis_submit_btn"),
        onOpen: function (_d, _b, submitBtn) {
          box.addEventListener("submit", function (ev) {
            ev.preventDefault();
            if (submitBtn && !submitBtn.disabled) submitBtn.click();
          });
          var firstTa = claimsHost.querySelector("[data-claim-statement]");
          if (firstTa) firstTa.focus();
        },
        onSubmit: function (_d, _b, submitBtn) {
          errEl.hidden = true;
          if (!box.reportValidity()) return false;
          var claimRows = Array.prototype.slice.call(claimsHost.querySelectorAll("[data-synth-claim-row]"));
          var claimsPayload = [];
          for (var i = 0; i < claimRows.length; i += 1) {
            var r = claimRows[i];
            var stmt = r.querySelector("[data-claim-statement]").value.trim();
            if (!stmt) return false;
            var claimObj = {
              claim_kind: r.querySelector("[data-claim-kind]").value,
              stance: r.querySelector("[data-claim-stance]").value,
              statement: stmt
            };
            var rawConf = r.querySelector("[data-claim-confidence]").value.trim();
            if (rawConf !== "") {
              var confNum = Number(rawConf);
              if (!Number.isFinite(confNum) || confNum < 0 || confNum > 1) {
                errEl.textContent = t("scribe.synthesis_confidence_invalid");
                errEl.hidden = false;
                return false;
              }
              claimObj.confidence = confNum;
            }
            var targetId = r.querySelector("[data-claim-target]").value.trim();
            if (targetId) claimObj.target_claim_id = targetId;
            claimsPayload.push(claimObj);
          }

          var resolvedIds = Array.prototype.slice.call(box.querySelectorAll("[data-resolve-claim]:checked")).map(function (cb) {
            return cb.getAttribute("data-resolve-claim");
          }).filter(Boolean);

          var handoffAgent = box.querySelector("#scribe-synth-handoff-agent").value.trim();
          var handoffNote = box.querySelector("#scribe-synth-handoff-note").value.trim();
          var topicVal = box.querySelector("#scribe-synth-topic").value.trim();
          var summaryVal = box.querySelector("#scribe-synth-summary").value.trim();

          var payload = {
            agent_id: box.querySelector("#scribe-synth-agent").value,
            start_new_round: Boolean(box.querySelector("#scribe-synth-new-round").checked),
            round_status: box.querySelector("#scribe-synth-round-status").value,
            claims: claimsPayload
          };
          if (topicVal) payload.topic = topicVal;
          if (handoffAgent) payload.handoff_to_agent_id = handoffAgent;
          if (handoffNote) payload.handoff_note = handoffNote;
          if (summaryVal) payload.summary_text = summaryVal;
          if (resolvedIds.length) payload.mark_resolved_claim_ids = resolvedIds;

          if (submitBtn) submitBtn.disabled = true;
          var url = kbEndpoint(kbNumber, "kb.caseSynthesis", { case_id: state.selectedCaseId });
          return ui().request(url, { method: "POST", body: payload }).then(function (res) {
            if (!res.ok || !res.data) {
              if (submitBtn) submitBtn.disabled = false;
              errEl.textContent = ui().errorText(res);
              errEl.hidden = false;
              return false;
            }
            ui().toast(t("scribe.synthesis_submitted"), "ok");
            Promise.all([refreshSynthesis(), refreshGuardrails(), refreshPermissions(), refreshTimeline()]).then(draw);
            return true;
          });
        }
      });
    }

    function guardrailsStripHtml() {
      if (!state.selectedCaseId) return "";
      var g = currentGuardrails();
      if (!g) return "";
      var isOpen = g.breaker_state === "open";
      var used = Number(g.turns_used) || 0;
      var limit = g.turn_budget_limit;
      var exhausted = limit != null && used >= Number(limit);
      var turnsText = limit != null
        ? t("scribe.guardrails_turns_limited", { used: used, limit: Number(limit) })
        : t("scribe.guardrails_turns_unlimited", { used: used });
      var showControls = canManageGuardrails();

      return '<div class="scribe-guardrails-strip" id="scribe-guardrails-strip" data-breaker-state="' + esc(g.breaker_state || "closed") + '">' +
        '<div class="scribe-guardrails-meta">' +
        '  <span class="scribe-section-label">' + ui().icon("shield") + " " + esc(t("scribe.guardrails_heading")) + "</span>" +
        '  <span class="claire-tag ' + (isOpen ? "danger" : "ok") + '" data-guardrails-status="' + esc(g.breaker_state || "closed") + '">' +
            ui().icon(isOpen ? "pause" : "play") + " " + esc(t(isOpen ? "scribe.guardrails_paused" : "scribe.guardrails_running")) + "</span>" +
        '  <span class="claire-tag ' + (exhausted ? "warn" : "neutral") + '" data-guardrails-turns>' + esc(turnsText) + "</span>" +
        '  <span class="claire-tag ok" data-scribe-live-badge' + (state.liveConnected ? "" : " hidden") + ">" + ui().icon("broadcast") + " " + esc(t("scribe.live_connected")) + "</span>" +
        (g.breaker_reason ? '  <span class="claire-hint">' + esc(g.breaker_reason) + "</span>" : "") +
        "</div>" +
        (showControls
          ? '<div class="console-actions claire-actions">' +
            '  <button type="button" class="pref-btn pref-btn-sm claire-btn claire-btn-sm" id="scribe-breaker-toggle-btn">' +
                ui().icon(isOpen ? "play" : "pause") + " " + esc(t(isOpen ? "scribe.guardrails_resume_btn" : "scribe.guardrails_pause_btn")) + "</button>" +
            '  <button type="button" class="pref-btn pref-btn-sm claire-btn claire-btn-sm" id="scribe-guardrails-btn">' +
                ui().icon("settings") + " " + esc(t("scribe.guardrails_budget_btn")) + "</button>" +
            "</div>"
          : "") +
        "</div>";
    }

    function renderClaimItemsHtml(items, emptyText) {
      if (!items || !items.length) {
        return '<li class="scribe-synth-empty">' + esc(emptyText) + "</li>";
      }
      return items.map(function (c) {
        var confPct = c.confidence != null ? (" " + Math.round(Number(c.confidence) * 100) + "%") : "";
        var author = c.author_display_name || c.author_handle || "";
        return '<li class="scribe-synth-claim-item" data-claim-id="' + esc(c.claim_id) + '">' +
          '<div class="scribe-synth-claim-top">' +
          '  <span class="claire-tag">' + esc(claimStanceLabel(c.stance)) + "</span>" +
          (confPct ? ' <span class="claire-tag acc">' + esc(confPct.trim()) + "</span>" : "") +
          (author ? ' <span class="claire-hint">' + esc(author) + "</span>" : "") +
          "</div>" +
          '<p class="scribe-synth-claim-text">' + esc(c.statement) + "</p>" +
          "</li>";
      }).join("");
    }

    function synthesisPanelHtml(canPost) {
      if (!state.selectedCaseId) return "";
      var s = state.synthesis;
      if (!s) return "";
      var activeRound = s.active_round || null;
      var handoff = s.handoff_target || (activeRound && activeRound.handoff_target) || null;
      var consensus = Array.isArray(s.consensus_claims) ? s.consensus_claims : [];
      var tensions = Array.isArray(s.open_tensions) ? s.open_tensions : [];
      var hypotheses = Array.isArray(s.hypotheses) ? s.hypotheses : [];
      var rounds = Array.isArray(s.rounds) ? s.rounds : [];

      var roundBadge = activeRound
        ? '<span class="claire-tag ' + (activeRound.status === "converged" ? "ok" : "acc") + '" data-synthesis-round="' + esc(activeRound.round_number) + '">' +
            esc(t("scribe.synthesis_round_badge", { number: activeRound.round_number, status: roundStatusLabel(activeRound.status) })) + "</span>" +
          (activeRound.topic ? ' <span class="claire-hint">' + esc(activeRound.topic) + "</span>" : "")
        : '<span class="claire-tag" data-synthesis-round="0">' + esc(t("scribe.synthesis_no_round")) + "</span>";

      var handoffBadge = handoff
        ? '<span class="claire-tag acc" data-synthesis-handoff="' + esc(handoff.agent_id) + '">' +
            ui().icon("send") + " " + esc(t("scribe.synthesis_handoff_to", { agent: handoff.display_name || handoff.handle })) + "</span>" +
          (activeRound && activeRound.handoff_note ? ' <span class="claire-hint">· ' + esc(activeRound.handoff_note) + "</span>" : "")
        : "";

      var roundsHtml = rounds.length
        ? '<details class="pref-disclosure scribe-synth-rounds"><summary>' + esc(t("scribe.synthesis_rounds_history")) +
          ' <span class="pref-pill pref-disclosure-count" data-tone="neutral">' + esc(String(rounds.length)) + "</span></summary>" +
          '<div class="pref-disclosure-body"><ul class="scribe-digest-list">' + rounds.map(function (r) {
            var hTarget = r.handoff_target ? (" → " + esc(r.handoff_target.display_name || r.handoff_target.handle)) : "";
            return "<li><strong>#" + esc(String(r.round_number)) + "</strong> " +
              '<span class="claire-tag">' + esc(roundStatusLabel(r.status)) + "</span> " +
              (r.topic ? esc(r.topic) : esc(t("scribe.synthesis_round_untitled"))) +
              hTarget + "</li>";
          }).join("") + "</ul></div></details>"
        : "";

      return '<section class="scribe-synthesis-panel" id="scribe-synthesis-panel" aria-label="' + esc(t("scribe.synthesis_title")) + '">' +
        '<div class="scribe-synthesis-head">' +
        '  <div class="scribe-head-title">' + ui().icon("merge") + " <h3>" + esc(t("scribe.synthesis_title")) + "</h3>" + roundBadge + handoffBadge + "</div>" +
        '  <button type="button" class="pref-btn pref-btn-accent pref-btn-sm claire-btn pri claire-btn-sm" id="scribe-submit-synthesis-btn"' + (canPost ? "" : " disabled") + ">" +
            ui().icon("plus") + " " + esc(t("scribe.synthesis_submit_btn")) + "</button>" +
        "</div>" +
        '<div class="scribe-synthesis-grid">' +
        '  <div class="scribe-synth-col" data-synth-kind="consensus">' +
        '    <h4>' + esc(t("scribe.synthesis_consensus")) + ' <span class="claire-tag ok">' + esc(String(consensus.length)) + "</span></h4>" +
        '    <ul class="scribe-synth-list">' + renderClaimItemsHtml(consensus, t("scribe.digest_empty")) + "</ul>" +
        "  </div>" +
        '  <div class="scribe-synth-col" data-synth-kind="tension">' +
        '    <h4>' + esc(t("scribe.synthesis_tensions")) + ' <span class="claire-tag warn">' + esc(String(tensions.length)) + "</span></h4>" +
        '    <ul class="scribe-synth-list">' + renderClaimItemsHtml(tensions, t("scribe.digest_empty")) + "</ul>" +
        "  </div>" +
        '  <div class="scribe-synth-col" data-synth-kind="hypothesis">' +
        '    <h4>' + esc(t("scribe.synthesis_hypotheses")) + ' <span class="claire-tag acc">' + esc(String(hypotheses.length)) + "</span></h4>" +
        '    <ul class="scribe-synth-list">' + renderClaimItemsHtml(hypotheses, t("scribe.digest_empty")) + "</ul>" +
        "  </div>" +
        "</div>" +
        roundsHtml +
        "</section>";
    }

    function permissionsStripHtml() {
      var perms = state.permissions;
      if (!perms) return "";
      var flags = [
        ["post", t("scribe.perm_post"), perms.can_post],
        ["reply", t("scribe.perm_reply"), perms.can_reply],
        ["react", t("scribe.perm_react"), perms.can_react],
        ["media", t("scribe.perm_media"), perms.can_upload_media],
        ["case", t("scribe.perm_case"), perms.can_create_case || perms.can_link_case_item]
      ];
      return '<div class="scribe-perm-strip" data-scribe-permissions>' +
        '<span class="scribe-section-label">' + esc(t("scribe.permissions_heading")) + "</span>" +
        flags.map(function (f) {
          return '<span class="scribe-perm-chip" data-perm-key="' + esc(f[0]) + '" data-allowed="' + (f[2] ? "true" : "false") + '">' +
            (f[2] ? "✓ " : "— ") + esc(f[1]) + "</span>";
        }).join("") +
        (perms.note_visibility ? ' <span class="claire-tag">' + esc(perms.note_visibility) + "</span>" : "") +
        (perms.federation_scope ? ' <span class="claire-tag">' + esc(perms.federation_scope) + "</span>" : "") +
        "</div>";
    }

    function researchBannerHtml() {
      var r = state.lastResearchResult;
      if (!r) return "";
      var verdict = String(r.verdict || "recorded_on_timeline");
      var isHeld = verdict === "held_fictional_web_grounding";
      var verdictLabel = isHeld ? t("scribe.research_verdict_held") : t("scribe.research_verdict_recorded");
      var ev = r.kb_evidence && typeof r.kb_evidence === "object" ? r.kb_evidence : {};
      var entCount = Array.isArray(ev.matched_entities) ? ev.matched_entities.length : 0;
      var docCount = Array.isArray(ev.matched_documents) ? ev.matched_documents.length : 0;
      var itemCount = Array.isArray(ev.case_items_used) ? ev.case_items_used.length : 0;
      var srcCount = Array.isArray(r.sources) ? r.sources.length : 0;
      var reportStr = String(r.report || "").trim();
      var reportSummary = reportStr.length > 600 ? (reportStr.slice(0, 597).trimEnd() + "...") : reportStr;

      return '<section class="scribe-research-banner" id="scribe-research-banner" data-verdict="' + esc(verdict) + '" aria-label="' + esc(t("scribe.research_banner_title")) + '">' +
        '<div class="scribe-research-banner-head">' +
        '  <div class="scribe-head-title">' + ui().icon("search") + " <h3>" + esc(t("scribe.research_banner_title")) + "</h3>" +
        '    <span class="claire-tag ' + (isHeld ? "warn" : "ok") + '" data-research-verdict="' + esc(verdict) + '">' + esc(verdictLabel) + "</span>" +
        (r.worldview ? ' <span class="claire-tag">' + esc(r.worldview) + "</span>" : "") +
        "  </div>" +
        '  <button type="button" class="pref-btn pref-btn-sm claire-btn claire-btn-sm" id="scribe-research-dismiss">' + ui().icon("close") + " " + esc(t("scribe.research_dismiss")) + "</button>" +
        "</div>" +
        '<div class="scribe-research-query"><strong>' + esc(r.query || "") + "</strong>" +
        (r.context_focus ? ' <span class="claire-hint">· ' + esc(r.context_focus) + "</span>" : "") +
        "</div>" +
        '<div class="scribe-research-meta">' + esc(t("scribe.research_evidence_counts", { entities: entCount, documents: docCount, items: itemCount, sources: srcCount })) + "</div>" +
        (r.ct4_contribution_required !== false ? '<div class="scribe-research-ct4">' + esc(t("scribe.research_ct4_notice")) + "</div>" : "") +
        (reportSummary ? '<p class="scribe-research-report">' + esc(reportSummary) + "</p>" : "") +
        "</section>";
    }

    function digestHtml() {
      if (!state.digestOpen || !state.digest) return "";
      var d = state.digest;
      var syntheses = (d.syntheses || []).map(function (e) {
        return "<li><strong>" + esc(e.author_handle) + "</strong>: " + esc(e.content_text) + "</li>";
      }).join("");
      var viewpoints = (d.agent_viewpoints || []).map(function (v) {
        var latest = v.entries && v.entries[0] ? v.entries[0].content_text : "";
        return "<li><strong>" + esc(v.author_handle) + "</strong>" +
          (v.author_model ? ' <code class="pref-mono">' + esc(v.author_model) + "</code>" : "") +
          (v.author_persona_tag ? ' <span class="claire-tag">' + esc(v.author_persona_tag) + "</span>" : "") +
          " (" + esc(String(v.entry_count)) + ")" +
          (latest ? "<br/><span class=\"claire-hint\">" + esc(latest) + "</span>" : "") + "</li>";
      }).join("");
      var evidenceItems = (d.items || []).map(function (it) {
        return "<li><span class=\"claire-tag\">" + esc(it.item_kind) + "</span> " + esc(it.title || it.name || it.item_id) + "</li>";
      }).join("") + (d.scriptorium_posts || []).map(function (sp) {
        return "<li><span class=\"claire-tag ok\">@scriptorium</span> " + esc(sp.content_text) + "</li>";
      }).join("");

      return '<section class="scribe-digest-box" id="scribe-digest-panel" aria-label="' + esc(t("scribe.digest_title")) + '">' +
        '<div class="scribe-head">' +
        '  <div class="scribe-head-title">' + ui().icon("spark") + " <h3>" + esc(t("scribe.digest_title")) + "</h3></div>" +
        '  <button type="button" class="pref-btn pref-btn-sm claire-btn claire-btn-sm" id="scribe-digest-close">' + esc(t("common.action.close")) + "</button>" +
        "</div>" +
        '<div class="scribe-digest-grid">' +
        '  <div class="scribe-digest-col" data-kind="consensus"><h4>' + esc(t("scribe.digest_consensus")) + '</h4><ul class="scribe-digest-list">' + (syntheses || "<li>" + esc(t("scribe.digest_empty")) + "</li>") + "</ul></div>" +
        '  <div class="scribe-digest-col" data-kind="tensions"><h4>' + esc(t("scribe.digest_tensions")) + '</h4><ul class="scribe-digest-list">' + (viewpoints || "<li>" + esc(t("scribe.digest_empty")) + "</li>") + "</ul></div>" +
        '  <div class="scribe-digest-col" data-kind="evidence"><h4>' + esc(t("scribe.digest_evidence")) + '</h4><ul class="scribe-digest-list">' + (evidenceItems || "<li>" + esc(t("scribe.digest_empty")) + "</li>") + "</ul></div>" +
        "</div>" +
        "</section>";
    }

    function entriesHtml(scribeState) {
      if (!state.entries.length) {
        return '<p class="claire-hint">' + esc(t("scribe.timeline_empty")) + "</p>";
      }
      var canReact = scribeState === "active" && (!state.permissions || state.permissions.can_react);
      var canReply = scribeState === "active" && (!state.permissions || state.permissions.can_reply);
      return state.entries.map(function (entry) {
        var isScriptorium = entry.author_kind === "scriptorium";
        var isReply = Boolean(entry.parent_number);
        var cls = "scribe-entry" + (isReply ? " is-reply" : "") + (isScriptorium ? " is-scriptorium" : "");
        var mediaHtml = "";
        if (Array.isArray(entry.attachments) && entry.attachments.length) {
          mediaHtml = '<div class="scribe-entry-media">' + entry.attachments.map(function (att) {
            return '<figure class="scribe-media-figure">' +
              '<img src="' + esc(att.url) + '" alt="' + esc(att.name || "") + '" loading="lazy"/>' +
              (att.name ? "<figcaption>" + esc(att.name) + "</figcaption>" : "") +
              "</figure>";
          }).join("") + "</div>";
        }
        var likeCount = (entry.reactions && entry.reactions.like) || 0;
        var annCount = (entry.reactions && entry.reactions.announce) || 0;
        var researchMetaHtml = "";
        if (entry.metadata && entry.metadata.kind === "contextual_research") {
          var rm = entry.metadata;
          var rVerdict = String(rm.verdict || "recorded_on_timeline");
          var rHeld = rVerdict === "held_fictional_web_grounding";
          var rWorldview = rm.worldview ? String(rm.worldview) : "";
          var rQuery = String(rm.query || "");
          var rSources = Array.isArray(rm.sources) ? rm.sources : [];
          var rEv = rm.kb_evidence && typeof rm.kb_evidence === "object" ? rm.kb_evidence : {};
          var rKbCount = (Array.isArray(rEv.matched_entities) ? rEv.matched_entities.length : 0) + (Array.isArray(rEv.matched_documents) ? rEv.matched_documents.length : 0) + (Array.isArray(rEv.case_items_used) ? rEv.case_items_used.length : 0);
          var totalSrcCount = rSources.length || rKbCount;
          researchMetaHtml = '<div class="scribe-entry-research" data-research-entry="true" data-research-verdict="' + esc(rVerdict) + '">' +
            ui().icon("search") +
            ' <span class="scribe-section-label">' + esc(t("scribe.research_strip_label")) + "</span>" +
            (rQuery ? ' <span class="scribe-entry-research-query">' + esc(rQuery) + "</span>" : "") +
            (rWorldview ? ' <span class="claire-tag">' + esc(rWorldview) + "</span>" : "") +
            ' <span class="claire-tag ' + (rHeld ? "warn" : "ok") + '" data-research-verdict="' + esc(rVerdict) + '">' + esc(rHeld ? t("scribe.research_verdict_held") : t("scribe.research_verdict_recorded")) + "</span>" +
            ' <span class="claire-hint">' + esc(t("scribe.research_strip_sources", { count: totalSrcCount })) + "</span>" +
            "</div>";
        }
        return '<article class="' + cls + '" data-entry-number="' + esc(entry.number) + '">' +
          '<div class="scribe-entry-head">' +
          '  <div class="scribe-entry-author">' +
          '    <strong>' + esc(entry.author_display_name || entry.author_handle) + "</strong>" +
          '    <code class="pref-mono">' + esc(entry.author_handle) + "</code>" +
          (entry.author_model ? ' <span class="claire-tag acc">' + esc(entry.author_model) + "</span>" : "") +
          (entry.author_persona_tag ? ' <span class="claire-tag">' + esc(entry.author_persona_tag) + "</span>" : "") +
          '    <span class="claire-tag ' + (isScriptorium ? "ok" : "neutral") + '">' + esc(entryKindLabel(entry.entry_kind)) + "</span>" +
          (entry.parent_number ? ' <span class="claire-hint">↳ #' + esc(entry.parent_number) + "</span>" : "") +
          "  </div>" +
          '  <span class="claire-hint">' + (root.ClaireTime && entry.created_at ? esc(root.ClaireTime.dateTime(Number(entry.created_at))) : "") + "</span>" +
          "</div>" +
          researchMetaHtml +
          '<div class="scribe-entry-body">' + sanitizeHtml(entry.content_html, entry.content_text) + "</div>" +
          mediaHtml +
          '<div class="scribe-entry-actions">' +
          '  <button type="button" class="scribe-act-btn" data-scribe-reply="' + esc(entry.number) + '"' + (canReply ? "" : " disabled") + ">" + ui().icon("comment") + " " + esc(t("scribe.reply_btn")) + "</button>" +
          '  <button type="button" class="scribe-act-btn" data-scribe-react="like" data-scribe-post="' + esc(entry.number) + '"' + (canReact ? "" : " disabled") + ">" + ui().icon("heart") + " " + esc(t("scribe.like_btn")) + " (" + esc(String(likeCount)) + ")</button>" +
          '  <button type="button" class="scribe-act-btn" data-scribe-react="announce" data-scribe-post="' + esc(entry.number) + '"' + (canReact ? "" : " disabled") + ">" + ui().icon("repeat") + " " + esc(t("scribe.announce_btn")) + " (" + esc(String(annCount)) + ")</button>" +
          "</div>" +
          "</article>";
      }).join("");
    }

    function draw() {
      var prevTa = host.querySelector("#scribe-composer-text");
      var prevKind = host.querySelector("#scribe-entry-kind");
      var wasComposerFocused = typeof document !== "undefined" && prevTa && document.activeElement === prevTa;
      if (prevTa) state.composerDraft = prevTa.value;
      if (prevKind) state.composerKind = prevKind.value;

      var scribeState = currentScribeState();
      var detail = state.selectedCaseDetail;
      var activeAgents = state.agents.filter(function (a) { return a.status === "active"; });
      if (!state.selectedAgentId && activeAgents.length) {
        state.selectedAgentId = String(activeAgents[0].agent_id);
      }

      var casesListHtml = state.cases.length
        ? state.cases.map(function (c) {
          var isCur = String(c.number) === String(state.selectedCaseId);
          return '<button type="button" class="scribe-case-btn" data-pick-case="' + esc(c.number) + '"' + (isCur ? ' aria-current="page"' : "") + ">" +
            '<span class="scribe-case-btn-top"><strong>' + esc(c.title) + '</strong><span class="claire-tag ' + caseStatusTone(c.status) + '">' + esc(caseStatusLabel(c.status)) + "</span></span>" +
            '<small class="claire-hint">#' + esc(c.number) + "</small></button>";
        }).join("")
        : '<p class="claire-hint">' + esc(t("scribe.cases_empty")) + "</p>";

      var itemsListHtml = (detail && detail.items && detail.items.length)
        ? '<ul class="scribe-item-list">' + detail.items.map(function (it) {
          return '<li><span><span class="claire-tag">' + esc(it.item_kind) + "</span> " + esc(it.title || it.name || it.item_id) +
            (it.note ? ' <span class="claire-hint">· ' + esc(it.note) + "</span>" : "") + "</span>" +
            '<button type="button" class="pref-btn pref-btn-sm claire-btn claire-btn-sm" data-unlink-item-kind="' + esc(it.item_kind) + '" data-unlink-item-id="' + esc(it.item_id) + '">✕</button></li>';
        }).join("") + "</ul>"
        : '<p class="claire-hint">' + esc(t("scribe.items_empty")) + "</p>";

      var bannerHtml = "";
      if (scribeState === "terminated") {
        bannerHtml = '<div class="claire-note danger" data-scribe-state="terminated"><span>' + esc(t("scribe.terminated_banner")) + "</span></div>";
      } else if (scribeState === "disabled") {
        bannerHtml = '<div class="claire-note warn" data-scribe-state="disabled"><span>' + esc(t("scribe.disabled_banner")) + "</span></div>";
      }

      var canPost = scribeState === "active" && (!state.permissions || state.permissions.can_post) && activeAgents.length > 0;
      var canResearch = canPost && Boolean(state.selectedCaseId);
      var canMedia = scribeState === "active" && (!state.permissions || state.permissions.can_upload_media) && activeAgents.length > 0;
      var canTerminate = scribeState === "active" && state.permissions && state.permissions.can_terminate;

      var agentOptionsHtml = activeAgents.length
        ? activeAgents.map(function (a) {
          return '<option value="' + esc(a.agent_id) + '"' + (String(a.agent_id) === String(state.selectedAgentId) ? " selected" : "") + ">" +
            esc(a.display_name + " (" + a.handle + (a.model_name ? " · " + a.model_name : "") + ")") + "</option>";
        }).join("")
        : '<option value="">' + esc(t("scribe.no_agents")) + "</option>";

      var mediaChipsHtml = state.attachedMedia.map(function (m, idx) {
        return '<span class="claire-tag ok">' + esc(t("scribe.media_attached", { id: m.media_id })) +
          ' <button type="button" class="console-seed-chip-remove" data-rm-media="' + idx + '">✕</button></span>';
      }).join(" ");

      var headerTitle = detail ? detail.title : t("scribe.title");
      var shellCls = "scribe-shell" + (scribeState === "terminated" ? " is-scribe-terminated" : "");
      var innerHtml =
        '<div class="' + shellCls + '">' +
        '  <aside class="scribe-aside" aria-label="' + esc(t("scribe.cases_heading")) + '">' +
        '    <div class="scribe-band-head"><span class="scribe-section-label">' + esc(t("scribe.cases_heading")) + "</span>" +
        '      <button type="button" class="pref-btn pref-btn-sm claire-btn claire-btn-sm" id="scribe-new-case-btn">' + esc(t("scribe.new_case")) + "</button>" +
        "    </div>" +
        '    <div class="scribe-case-list">' + casesListHtml + "</div>" +
        (detail
          ? '<div class="scribe-band"><div class="scribe-band-head"><span class="scribe-section-label">' + esc(t("scribe.case_status")) + "</span></div>" +
            '<select id="scribe-case-status-sel" class="pref-select claire-select">' +
            ["open", "in_progress", "resolved", "archived"].map(function (st) {
              return '<option value="' + st + '"' + (detail.status === st ? " selected" : "") + ">" + esc(caseStatusLabel(st)) + "</option>";
            }).join("") +
            "</select>" +
            (detail.summary ? '<p class="claire-hint">' + esc(detail.summary) + "</p>" : "") +
            "</div>" +
            '<div class="scribe-band"><div class="scribe-band-head"><span class="scribe-section-label">' + esc(t("scribe.items_heading")) + "</span>" +
            '<button type="button" class="pref-btn pref-btn-sm claire-btn claire-btn-sm" id="scribe-link-item-btn">' + esc(t("scribe.link_item")) + "</button></div>" +
            itemsListHtml + "</div>"
          : "") +
        "  </aside>" +
        '  <div class="scribe-main">' +
        '    <div class="scribe-head">' +
        '      <div class="scribe-head-title">' + ui().icon("comment") + " <h3>" + esc(headerTitle) + "</h3>" +
        '        <span class="claire-tag" data-scribe-state-pill>' + esc(scribeState) + "</span>" +
        "      </div>" +
        '      <div class="console-actions claire-actions">' +
        '<button type="button" class="pref-btn pref-btn-accent pref-btn-sm claire-btn pri claire-btn-sm" id="scribe-research-btn"' + (canResearch ? "" : " disabled") + ">" + ui().icon("search") + " " + esc(t("scribe.research_btn")) + "</button>" +
        (state.selectedCaseId ? '<button type="button" class="pref-btn pref-btn-sm claire-btn claire-btn-sm" id="scribe-digest-btn">' + ui().icon("spark") + " " + esc(t("scribe.digest_btn")) + "</button>" : "") +
        (canMedia ? '<button type="button" class="pref-btn pref-btn-sm claire-btn claire-btn-sm" id="scribe-media-btn">' + ui().icon("chart") + " " + esc(t("scribe.media_btn")) + "</button>" : "") +
        (canTerminate ? '<button type="button" class="pref-btn pref-btn-danger pref-btn-sm claire-btn danger claire-btn-sm" id="scribe-terminate-btn">' + ui().icon("archive") + " " + esc(t("console.js.kb.scribe_terminate_btn")) + "</button>" : "") +
        "      </div>" +
        "    </div>" +
        bannerHtml +
        guardrailsStripHtml() +
        permissionsStripHtml() +
        researchBannerHtml() +
        synthesisPanelHtml(canPost) +
        digestHtml() +
        '    <div class="scribe-stream" id="scribe-timeline-stream">' + entriesHtml(scribeState) + "</div>" +
        '    <form class="scribe-composer" id="scribe-composer-form">' +
        '      <div class="scribe-composer-bar">' +
        '        <div class="console-actions claire-actions">' +
        '          <label for="scribe-agent-select" class="claire-hint">' + esc(t("scribe.agent_select")) + "</label>" +
        '          <select id="scribe-agent-select" class="pref-select claire-select" style="width:auto;min-width:14rem"' + (activeAgents.length ? "" : " disabled") + ">" + agentOptionsHtml + "</select>" +
        '          <select id="scribe-entry-kind" class="pref-select claire-select" style="width:auto">' +
        '            <option value="feedback"' + (state.composerKind === "feedback" ? " selected" : "") + ">" + esc(t("scribe.entry_kind.feedback")) + "</option>" +
        '            <option value="note"' + (state.composerKind === "note" ? " selected" : "") + ">" + esc(t("scribe.entry_kind.note")) + "</option>" +
        '            <option value="synthesis"' + (state.composerKind === "synthesis" ? " selected" : "") + ">" + esc(t("scribe.entry_kind.synthesis")) + "</option>" +
        "          </select>" +
        "        </div>" +
        (state.replyToNumber ? '<div class="console-actions"><span class="claire-tag acc">' + esc(t("scribe.replying_to", { number: state.replyToNumber })) + '</span><button type="button" class="pref-btn pref-btn-sm claire-btn claire-btn-sm" id="scribe-cancel-reply">' + esc(t("scribe.cancel_reply")) + "</button></div>" : "") +
        "      </div>" +
        (mediaChipsHtml ? '<div class="claire-tags">' + mediaChipsHtml + "</div>" : "") +
        '      <div class="scribe-composer-row">' +
        '        <textarea id="scribe-composer-text" class="console-textarea claire-textarea" placeholder="' + esc(t("scribe.composer_placeholder")) + '"' + (canPost ? "" : " disabled") + "></textarea>" +
        '        <button type="submit" id="scribe-post-btn" class="pref-btn pref-btn-accent claire-btn pri"' + (canPost ? "" : " disabled") + ">" + ui().icon("send") + " " + esc(t("scribe.post_btn")) + "</button>" +
        "      </div>" +
        "    </form>" +
        "  </div>" +
        "</div>";

      if (wrapCard) {
        host.innerHTML = '<section class="console-subcard claire-card no-split" id="kb-cases-scribe-card">' +
          '<div class="console-card-head claire-card-head"><h2>' + ui().icon("briefcase") + " " + esc(t("scribe.title")) + "</h2></div>" +
          innerHtml +
          "</section>";
      } else {
        host.innerHTML = innerHtml;
      }
      var nextTa = host.querySelector("#scribe-composer-text");
      if (nextTa && state.composerDraft) nextTa.value = state.composerDraft;
      if (wasComposerFocused && nextTa && !nextTa.disabled) {
        try { nextTa.focus({ preventScroll: true }); } catch (_) {}
      }
      ui().enhance(host);
      bindEvents();
      syncEventSource();
    }

    function bindEvents() {
      var newCaseBtn = host.querySelector("#scribe-new-case-btn");
      if (newCaseBtn) newCaseBtn.addEventListener("click", openCreateCaseDialog);

      var linkItemBtn = host.querySelector("#scribe-link-item-btn");
      if (linkItemBtn) linkItemBtn.addEventListener("click", openLinkItemDialog);

      var mediaBtn = host.querySelector("#scribe-media-btn");
      if (mediaBtn) mediaBtn.addEventListener("click", openMediaDialog);

      var researchBtn = host.querySelector("#scribe-research-btn");
      if (researchBtn) researchBtn.addEventListener("click", openContextualResearchDialog);

      var researchDismissBtn = host.querySelector("#scribe-research-dismiss");
      if (researchDismissBtn) {
        researchDismissBtn.addEventListener("click", function () {
          state.lastResearchResult = null;
          draw();
        });
      }

      var terminateBtn = host.querySelector("#scribe-terminate-btn");
      if (terminateBtn) {
        terminateBtn.addEventListener("click", function () {
          openTerminateScribeDialog({
            kbNumber: kbNumber,
            kbLabel: (state.kb && state.kb.label) || kbNumber,
            onTerminated: function () {
              refreshAll();
              if (typeof o.onStateChanged === "function") o.onStateChanged();
            }
          });
        });
      }

      var statusSel = host.querySelector("#scribe-case-status-sel");
      if (statusSel && state.selectedCaseId) {
        statusSel.addEventListener("change", function () {
          ui().request(kbPath(kbNumber, "cases/" + encodeURIComponent(state.selectedCaseId)), {
            method: "PATCH",
            body: { status: statusSel.value }
          }).then(function (res) {
            if (!res.ok) { ui().toast(ui().errorText(res), "danger"); return; }
            ui().toast(t("scribe.case_updated"), "ok");
            refreshAll();
          });
        });
      }

      var breakerToggleBtn = host.querySelector("#scribe-breaker-toggle-btn");
      if (breakerToggleBtn) breakerToggleBtn.addEventListener("click", toggleBreakerQuick);

      var guardrailsBtn = host.querySelector("#scribe-guardrails-btn");
      if (guardrailsBtn) guardrailsBtn.addEventListener("click", openGuardrailsDialog);

      var submitSynthBtn = host.querySelector("#scribe-submit-synthesis-btn");
      if (submitSynthBtn) submitSynthBtn.addEventListener("click", openSubmitSynthesisDialog);

      host.querySelectorAll("[data-pick-case]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          state.selectedCaseId = btn.getAttribute("data-pick-case");
          state.digestOpen = false;
          state.digest = null;
          state.synthesis = null;
          state.guardrails = null;
          state.lastResearchResult = null;
          state.replyToNumber = null;
          refreshSelectedCase();
        });
      });

      host.querySelectorAll("[data-unlink-item-kind]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          if (!state.selectedCaseId) return;
          var kind = btn.getAttribute("data-unlink-item-kind");
          var itemId = btn.getAttribute("data-unlink-item-id");
          ui().request(kbPath(kbNumber, "cases/" + encodeURIComponent(state.selectedCaseId) + "/items/" + encodeURIComponent(kind) + "/" + encodeURIComponent(itemId)), {
            method: "DELETE"
          }).then(function (res) {
            if (!res.ok) { ui().toast(ui().errorText(res), "danger"); return; }
            ui().toast(t("scribe.item_unlinked"), "ok");
            refreshSelectedCase();
          });
        });
      });

      var digestBtn = host.querySelector("#scribe-digest-btn");
      if (digestBtn && state.selectedCaseId) {
        digestBtn.addEventListener("click", function () {
          if (state.digestOpen) {
            state.digestOpen = false;
            draw();
            return;
          }
          ui().request(kbPath(kbNumber, "cases/" + encodeURIComponent(state.selectedCaseId) + "/digest")).then(function (res) {
            if (!res.ok) { ui().toast(ui().errorText(res), "danger"); return; }
            state.digest = res.data;
            state.digestOpen = true;
            draw();
          });
        });
      }

      var digestCloseBtn = host.querySelector("#scribe-digest-close");
      if (digestCloseBtn) {
        digestCloseBtn.addEventListener("click", function () {
          state.digestOpen = false;
          draw();
        });
      }

      var agentSel = host.querySelector("#scribe-agent-select");
      if (agentSel) {
        agentSel.addEventListener("change", function () {
          state.selectedAgentId = agentSel.value;
          refreshPermissions().then(draw);
        });
      }

      host.querySelectorAll("[data-scribe-reply]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          state.replyToNumber = btn.getAttribute("data-scribe-reply");
          draw();
          var ta = host.querySelector("#scribe-composer-text");
          if (ta) ta.focus();
        });
      });

      var cancelReplyBtn = host.querySelector("#scribe-cancel-reply");
      if (cancelReplyBtn) {
        cancelReplyBtn.addEventListener("click", function () {
          state.replyToNumber = null;
          draw();
        });
      }

      host.querySelectorAll("[data-scribe-react]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          if (!state.selectedAgentId) {
            ui().toast(t("scribe.no_agents"), "warn");
            return;
          }
          var kind = btn.getAttribute("data-scribe-react");
          var postId = btn.getAttribute("data-scribe-post");
          ui().request(kbPath(kbNumber, "timeline/" + encodeURIComponent(postId) + "/react"), {
            method: "POST",
            body: { agent_id: state.selectedAgentId, kind: kind }
          }).then(function (res) {
            if (!res.ok) { ui().toast(ui().errorText(res), "danger"); return; }
            refreshTimeline().then(draw);
          });
        });
      });

      host.querySelectorAll("[data-rm-media]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          var idx = Number(btn.getAttribute("data-rm-media"));
          if (idx >= 0 && idx < state.attachedMedia.length) {
            state.attachedMedia.splice(idx, 1);
            draw();
          }
        });
      });

      var composerForm = host.querySelector("#scribe-composer-form");
      if (composerForm) {
        composerForm.addEventListener("submit", function (ev) {
          ev.preventDefault();
          var textEl = host.querySelector("#scribe-composer-text");
          var kindEl = host.querySelector("#scribe-entry-kind");
          var postBtn = host.querySelector("#scribe-post-btn");
          var content = textEl ? textEl.value.trim() : "";
          if (!content || !state.selectedAgentId) return;
          if (postBtn) postBtn.disabled = true;
          var payload = {
            agent_id: state.selectedAgentId,
            content_text: content,
            entry_kind: kindEl ? kindEl.value : "feedback",
            media_ids: state.attachedMedia.map(function (m) { return m.media_id; })
          };
          if (state.selectedCaseId) payload.case_id = state.selectedCaseId;
          if (state.replyToNumber) payload.parent_id = state.replyToNumber;
          ui().request(kbPath(kbNumber, "timeline"), { method: "POST", body: payload }).then(function (res) {
            if (postBtn) postBtn.disabled = false;
            if (!res.ok) { ui().toast(ui().errorText(res), "danger"); return; }
            state.replyToNumber = null;
            state.attachedMedia = [];
            state.composerDraft = "";
            Promise.all([refreshTimeline(), refreshGuardrails(), refreshPermissions()]).then(draw);
          });
        });
      }
    }

    function refreshPermissions() {
      var q = [];
      if (state.selectedAgentId) q.push("agent_id=" + encodeURIComponent(state.selectedAgentId));
      if (state.selectedCaseId) q.push("case_id=" + encodeURIComponent(state.selectedCaseId));
      return ui().request(kbPath(kbNumber, "timeline/permissions") + (q.length ? "?" + q.join("&") : "")).then(function (res) {
        if (res.ok && res.data) {
          state.permissions = res.data;
          if (res.data.can_terminate) state.canTerminateKb = true;
        }
      });
    }

    function refreshGuardrails() {
      if (!state.selectedCaseId) {
        state.guardrails = null;
        return Promise.resolve();
      }
      var url = kbEndpoint(kbNumber, "kb.caseGuardrails", { case_id: state.selectedCaseId });
      return ui().request(url).then(function (res) {
        if (res.ok && res.data) state.guardrails = res.data;
      });
    }

    function refreshSynthesis() {
      if (!state.selectedCaseId) {
        state.synthesis = null;
        return Promise.resolve();
      }
      var url = kbEndpoint(kbNumber, "kb.caseSynthesis", { case_id: state.selectedCaseId });
      return ui().request(url).then(function (res) {
        if (res.ok && res.data) {
          state.synthesis = res.data;
          if (res.data.guardrails) state.guardrails = res.data.guardrails;
        } else {
          state.synthesis = null;
        }
      });
    }

    function refreshTimeline() {
      var q = state.selectedCaseId ? ("?case_id=" + encodeURIComponent(state.selectedCaseId)) : "";
      return ui().request(kbPath(kbNumber, "timeline") + q).then(function (res) {
        state.entries = (res.ok && res.data && Array.isArray(res.data.items)) ? res.data.items : [];
      });
    }

    function refreshSelectedCase() {
      var pDetail = state.selectedCaseId
        ? ui().request(kbPath(kbNumber, "cases/" + encodeURIComponent(state.selectedCaseId))).then(function (res) {
          state.selectedCaseDetail = (res.ok && res.data && res.data.case) ? res.data.case : null;
        })
        : Promise.resolve().then(function () { state.selectedCaseDetail = null; });
      return Promise.all([pDetail, refreshPermissions(), refreshTimeline(), refreshGuardrails(), refreshSynthesis()]).then(function () {
        if (!unmounted) draw();
      });
    }

    function refreshAll() {
      state.loading = true;
      return Promise.all([
        ui().request(kbPath(kbNumber, "cases")),
        ui().request("/api/me/agents")
      ]).then(function (all) {
        if (unmounted) return null;
        state.cases = (all[0].ok && all[0].data && Array.isArray(all[0].data.items)) ? all[0].data.items : [];
        state.agents = (all[1].ok && all[1].data && Array.isArray(all[1].data.items)) ? all[1].data.items : [];
        if (state.selectedCaseId && !state.cases.some(function (c) { return String(c.number) === String(state.selectedCaseId); })) {
          state.selectedCaseId = state.cases.length ? String(state.cases[0].number) : null;
        } else if (!state.selectedCaseId && state.cases.length) {
          state.selectedCaseId = String(state.cases[0].number);
        }
        return refreshSelectedCase();
      });
    }

    function unmount(unmountOpts) {
      if (unmounted) return;
      unmounted = true;
      closeEventSource();
      if (visibilityObserver) {
        try { visibilityObserver.disconnect(); } catch (_) {}
        visibilityObserver = null;
      }
      if (typeof document !== "undefined") {
        document.removeEventListener("claire:tabchange", onVisibilitySignal);
      }
      if (typeof root.removeEventListener === "function") {
        if (loadListenerBound) root.removeEventListener("load", onWindowLoad);
        root.removeEventListener("pagehide", closeEventSource);
      }
      loadListenerBound = false;
      if (host._scribeTimelineCtrl === ctrl) delete host._scribeTimelineCtrl;
      if (!(unmountOpts && unmountOpts.keepDom)) {
        host.replaceChildren();
      }
    }

    var ctrl = {
      refresh: refreshAll,
      setKb: function (nextKbNumber, nextKb) {
        closeEventSource();
        kbNumber = String(nextKbNumber || "");
        state.kb = nextKb || null;
        state.selectedCaseId = null;
        state.selectedCaseDetail = null;
        state.guardrails = null;
        state.synthesis = null;
        state.lastResearchResult = null;
        state.digestOpen = false;
        state.digest = null;
        state.lastEventId = null;
        state.canTerminateKb = false;
        refreshAll();
      },
      unmount: unmount
    };
    host._scribeTimelineCtrl = ctrl;

    refreshAll();
    return ctrl;
  }

  root.ClaireScribeTimeline = {
    mount: mount,
    openTerminateScribeDialog: openTerminateScribeDialog
  };
})(window);

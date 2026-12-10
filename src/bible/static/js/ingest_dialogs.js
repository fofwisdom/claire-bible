(function () {
  "use strict";

  var handlers = null;
  var currentEffortSpec = null;
  var currentExtractionModes = null;
  var currentTargetKbNumber = "";
  var apiProviderAvailable = (function () {
    var cfg = window.__CLAIRE_CONFIG;
    if (cfg && typeof cfg.apiProviderAvailable === "boolean") return cfg.apiProviderAvailable;
    return true;
  })();
  var EXTRACTION_MODES = ["provider", "client"];
  var EXTRACTION_LABELS = { provider: "Ingest now with the API", client: "Wait for the agent client" };
  var EFFORT_LABELS = { none: "None", minimal: "Minimal", low: "Low", medium: "Medium", high: "High", xhigh: "Very high", max: "Maximum" };

  function byId(id) { return document.getElementById(id); }

  function translate(key, vars, fallback) {
    if (handlers && typeof handlers.tr === "function") {
      return handlers.tr(key, vars);
    }
    if (window.ClaireI18n && typeof window.ClaireI18n.t === "function") {
      return window.ClaireI18n.t(key, vars);
    }
    return fallback || key;
  }

  function formatEffortLabel(val) {
    var key = "ws.ingest.effort_" + val;
    var out = translate(key, null, EFFORT_LABELS[val] || val);
    return out === key ? (EFFORT_LABELS[val] || val) : out;
  }

  function renderEffortGrid(grid, spec) {
    if (!grid) return;
    var prefix = grid.getAttribute("data-effort-prefix") || "ingeffort";
    var name = grid.getAttribute("data-effort-name") || "ingest-effort";
    var hintId = grid.getAttribute("data-effort-hint-id") || "";
    var checkedEl = grid.querySelector('input[type="radio"]:checked');
    var prevVal = checkedEl ? checkedEl.value : "";

    var options = (spec && Array.isArray(spec.options)) ? spec.options : [];
    var fixed = !!(spec && spec.fixed);
    var prov = (spec && spec.provider) ? String(spec.provider) : "";
    var model = (spec && spec.model) ? String(spec.model) : "";
    var tierMax = (spec && spec.tier_max_effort) ? String(spec.tier_max_effort) : "";
    var fixedEffort = (spec && spec.fixed_effort) ? String(spec.fixed_effort) : "";

    var choices = ['<div class="ingest-choice"><input id="' + prefix + '-default" type="radio" name="' + name + '" value=""/><label for="' + prefix + '-default" data-i18n="ws.ingest.effort_default">' + String(translate("ws.ingest.effort_default", null, "Default")).replace(/&/g, "&amp;").replace(/</g, "&lt;") + "</label></div>"];
    if (!fixed) {
      for (var i = 0; i < options.length; i++) {
        var opt = String(options[i] || "").trim().toLowerCase();
        if (!opt) continue;
        var safeOpt = opt.replace(/[^a-z0-9_-]/g, "");
        var lbl = formatEffortLabel(safeOpt);
        choices.push('<div class="ingest-choice"><input id="' + prefix + "-" + safeOpt + '" type="radio" name="' + name + '" value="' + safeOpt + '"/><label for="' + prefix + "-" + safeOpt + '" data-i18n="ws.ingest.effort_' + safeOpt + '">' + String(lbl).replace(/&/g, "&amp;").replace(/</g, "&lt;") + "</label></div>");
      }
    }
    grid.innerHTML = choices.join("");

    var targetVal = (!fixed && prevVal && options.indexOf(prevVal) >= 0) ? prevVal : "";
    var radioToSelect = byId(prefix + "-" + (targetVal || "default"));
    if (radioToSelect) radioToSelect.checked = true;

    var hintEl = hintId ? byId(hintId) : null;
    if (hintEl) {
      if (!spec) {
        hintEl.setAttribute("data-i18n", "ws.ingest.effort_hint");
        hintEl.textContent = translate("ws.ingest.effort_hint", null, "");
      } else if (prov === "mock") {
        hintEl.removeAttribute("data-i18n");
        hintEl.textContent = translate("ws.ingest.effort_mock_hint", null, "Mock provider ignores reasoning options");
      } else if (fixed) {
        hintEl.removeAttribute("data-i18n");
        if (fixedEffort) {
          hintEl.textContent = translate("ws.ingest.effort_fixed_hint_val", { effort: formatEffortLabel(fixedEffort), provider: prov, model: model || "-" }, "Fixed at " + fixedEffort);
        } else {
          hintEl.textContent = translate("ws.ingest.effort_fixed_hint", { provider: prov || "unavailable", model: model || "-" }, "Fixed by model");
        }
      } else if (tierMax) {
        hintEl.removeAttribute("data-i18n");
        hintEl.textContent = translate("ws.ingest.effort_tier_hint", { provider: prov, model: model || "-", tier: formatEffortLabel(tierMax) }, prov + " (" + (model || "-") + ", max " + tierMax + ")");
      } else if (prov) {
        hintEl.removeAttribute("data-i18n");
        hintEl.textContent = translate("ws.ingest.effort_provider_hint", { provider: prov, model: model || "-" }, prov + " (" + (model || "-") + ")");
      }
    }
  }

  function renderEffortGrids(spec) {
    if (spec !== undefined) currentEffortSpec = spec || null;
    var grids = document.querySelectorAll(".ingest-choice-grid.effort");
    for (var i = 0; i < grids.length; i++) {
      renderEffortGrid(grids[i], currentEffortSpec);
    }
  }

  // The extraction modes of the account in the display order (``extraction_modes`` of GET stats, AED4-rev): the API first and checked when the account has one, then the queue of the agent client. Without an API the grid has only the queue and shows the hint.
  function renderExtractionGrid(grid, modes, keepSelection) {
    if (!grid) return;
    var prefix = grid.getAttribute("data-extraction-prefix") || "ingextraction";
    var name = grid.getAttribute("data-extraction-name") || "ingest-extraction";
    var hintId = grid.getAttribute("data-extraction-hint-id") || "";
    var known = Array.isArray(modes);
    var list = [];
    var src = known ? modes : EXTRACTION_MODES;
    for (var i = 0; i < src.length; i++) {
      if (EXTRACTION_MODES.indexOf(src[i]) >= 0 && list.indexOf(src[i]) < 0) list.push(src[i]);
    }
    if (!list.length) list = EXTRACTION_MODES.slice();
    var checkedEl = grid.querySelector('input[type="radio"]:checked');
    var prevVal = checkedEl ? checkedEl.value : "";
    var html = [];
    for (var j = 0; j < list.length; j++) {
      var m = list[j];
      html.push('<div class="ingest-choice"><input id="' + prefix + "-" + m + '" type="radio" name="' + name + '" value="' + m + '"/><label for="' + prefix + "-" + m + '" data-i18n-title="ws.ingest.extraction_' + m + '_title" title="' + escHtml(translate("ws.ingest.extraction_" + m + "_title", null, "")) + '" data-i18n="ws.ingest.extraction_' + m + '">' + escHtml(translate("ws.ingest.extraction_" + m, null, EXTRACTION_LABELS[m])) + "</label></div>");
    }
    grid.innerHTML = html.join("");
    var target = (keepSelection && list.indexOf(prevVal) >= 0) ? prevVal : list[0];
    var radio = byId(prefix + "-" + target);
    if (radio) radio.checked = true;
    var hintEl = hintId ? byId(hintId) : null;
    if (hintEl) hintEl.hidden = !(known && list.indexOf("provider") < 0);
    syncApiOnly(grid);
  }

  // The queue of the agent client makes the effort of the same form inactive: the server keeps the full source and calls no LLM.
  function syncApiOnly(grid) {
    var form = grid && grid.closest ? grid.closest("form") : null;
    if (!form) return;
    var checked = grid.querySelector('input[type="radio"]:checked');
    var client = !!checked && checked.value === "client";
    var sets = form.querySelectorAll("fieldset[data-api-only]");
    for (var i = 0; i < sets.length; i++) sets[i].disabled = client;
  }

  function syncAddButtonState() {
    var addBtn = byId("addbtn");
    if (addBtn) {
      if (apiProviderAvailable && addBtn.getAttribute("data-api-disabled") === "1" && !Array.isArray(currentExtractionModes) && !(window.__CLAIRE_CONFIG && typeof window.__CLAIRE_CONFIG.apiProviderAvailable === "boolean")) {
        apiProviderAvailable = false;
      }
      if (!apiProviderAvailable) {
        var reason = translate("nav.ingest_disabled_no_api", null, "No API provider is configured for your account.");
        addBtn.disabled = true;
        addBtn.setAttribute("aria-disabled", "true");
        addBtn.setAttribute("data-api-disabled", "1");
        addBtn.setAttribute("data-i18n-title", "nav.ingest_disabled_no_api");
        addBtn.title = reason;
        addBtn.setAttribute("aria-description", reason);
        if (window.ClaireAppBar && typeof window.ClaireAppBar.closePopovers === "function") {
          window.ClaireAppBar.closePopovers();
        }
      } else {
        addBtn.disabled = false;
        addBtn.removeAttribute("aria-disabled");
        addBtn.removeAttribute("data-api-disabled");
        addBtn.setAttribute("data-i18n-title", "nav.ingest_menu");
        addBtn.title = translate("nav.ingest_menu", null, "Ingestion actions");
        addBtn.removeAttribute("aria-description");
      }
    }
    var popMenu = byId("pop-ingest-menu");
    if (popMenu) {
      var opts = popMenu.querySelectorAll("[data-ingest-cmd]");
      for (var i = 0; i < opts.length; i++) {
        opts[i].disabled = !apiProviderAvailable;
        if (!apiProviderAvailable) opts[i].setAttribute("aria-disabled", "true");
        else opts[i].removeAttribute("aria-disabled");
      }
    }
  }

  function setApiProviderAvailable(available) {
    var next = Boolean(available);
    var changed = (next !== apiProviderAvailable);
    apiProviderAvailable = next;
    syncAddButtonState();
    if (changed) {
      try {
        document.dispatchEvent(new CustomEvent("claire:api-provider-change", { detail: { available: apiProviderAvailable } }));
      } catch (_) {}
    }
  }

  function renderExtractionGrids(modes, keepSelection) {
    if (modes !== undefined) {
      currentExtractionModes = Array.isArray(modes) ? modes.slice() : null;
      if (Array.isArray(modes)) setApiProviderAvailable(modes.indexOf("provider") >= 0);
    }
    var grids = document.querySelectorAll(".ingest-choice-grid.extraction");
    for (var i = 0; i < grids.length; i++) {
      renderExtractionGrid(grids[i], currentExtractionModes, keepSelection);
    }
  }

  // GET /stats of the personal knowledge base (where each ingest writes) gives the extraction modes of the account. The syndication page uses it for the item dialog.
  function refreshExtractionModes() {
    return fetch("/stats", { cache: "no-store", credentials: "same-origin", headers: { "Accept": "application/json" } }).then(function (r) {
      return r.ok ? r.json() : null;
    }).then(function (d) {
      if (d && Array.isArray(d.extraction_modes)) renderExtractionGrids(d.extraction_modes, true);
    }).catch(function () {});
  }

  // The value of the request field ``extraction_mode``: the checked mode of the radio group ``name``.
  function selectedExtractionMode(name) {
    var el = document.querySelector('input[name="' + name + '"]:checked');
    return el ? el.value : "";
  }

  // The value of the request field ``renditions``: the checked additional rendition templates, in the template order (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.3 rule 1). The standard rendition is always made and is not in the list.
  function selectedRenditions() {
    return Array.prototype.map.call(document.querySelectorAll('input[name="ingest-rendition"]:checked'), function (el) { return el.value; });
  }

  // The regenerate dialog names the renditions to make again (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.3). The full extraction (all, graph, refetch) always makes the standard rendition (대표 정리본) again; a refetch removes the additional renditions as stale (O29).
  function regenBodyState() {
    var comp = document.querySelector('input[name="regen-comp"]:checked');
    var value = comp ? comp.value : "all";
    var refetchEl = byId("regenrefetch");
    var refetch = !!(refetchEl && refetchEl.checked);
    return { body: value !== "summary" || refetch, full: value === "all" || value === "graph" || refetch, refetch: refetch };
  }

  function syncRegenRenditions() {
    var box = byId("regen-renditions");
    if (!box) return;
    var st = regenBodyState();
    box.hidden = !st.body;
    Array.prototype.forEach.call(box.querySelectorAll('input[name="regen-rendition"]'), function (el) {
      if (el.value === "standard") {
        if (st.full) el.checked = true;
        el.disabled = st.full;
      } else {
        if (st.refetch) el.checked = false;
        el.disabled = st.refetch;
      }
    });
    var rule = byId("regen-renditions-rule");
    if (rule) {
      var text = st.refetch ? translate("ws.regen.renditions_rule_refetch", null, "") : (st.full ? translate("ws.regen.renditions_rule_full", null, "") : "");
      rule.textContent = text;
      rule.hidden = !text;
    }
  }

  // The value of the request field ``renditions`` of ``/regenerate``: the checked templates, or null when the request does not regenerate the body.
  function selectedRegenRenditions() {
    if (!regenBodyState().body) return null;
    return Array.prototype.map.call(document.querySelectorAll('input[name="regen-rendition"]:checked'), function (el) { return el.value; });
  }

  function closeDialog(id) {
    var dlg = typeof id === "string" ? byId(id) : id;
    if (dlg && dlg.open) dlg.close();
  }

  function showMsg(id, text, isError) {
    var el = byId(id);
    if (!el) return;
    el.textContent = text || "";
    if (!text) el.removeAttribute("data-state");
    else el.setAttribute("data-state", isError ? "error" : "ok");
  }

  function openIngestDialog(opts) {
    if (!apiProviderAvailable) return;
    var dlg = byId("modal-ingest");
    if (!dlg) return;
    opts = opts || {};
    currentTargetKbNumber = opts.targetKbNumber ? String(opts.targetKbNumber) : "";
    showMsg("ingest-modal-msg", "", false);
    var noticesEl = byId("ingest-notices");
    if (noticesEl) noticesEl.replaceChildren();
    var sharedNoticeEl = byId("ingest-shared-onestop-notice");
    var formEl = byId("form-ingest");
    if (!sharedNoticeEl && formEl) {
      sharedNoticeEl = document.createElement("div");
      sharedNoticeEl.id = "ingest-shared-onestop-notice";
      sharedNoticeEl.className = "claire-note ok";
      sharedNoticeEl.setAttribute("role", "note");
      sharedNoticeEl.hidden = true;
      var anchor = byId("ingest-fiction-notice") || formEl.querySelector(".ingest-field");
      if (anchor && anchor.parentNode) anchor.parentNode.insertBefore(sharedNoticeEl, anchor);
      else formEl.appendChild(sharedNoticeEl);
    }
    if (sharedNoticeEl) {
      if (opts.sharedTargetNotice) {
        sharedNoticeEl.textContent = opts.sharedTargetNotice;
        sharedNoticeEl.hidden = false;
      } else {
        sharedNoticeEl.textContent = "";
        sharedNoticeEl.hidden = true;
      }
    }
    renderExtractionGrid(byId("ingest-extraction-grid"), opts.extractionModes !== undefined ? opts.extractionModes : currentExtractionModes, false);
    renderEffortGrid(byId("ingest-effort-grid"), opts.effortSpec !== undefined ? opts.effortSpec : currentEffortSpec);
    Array.prototype.forEach.call(document.querySelectorAll('input[name="ingest-rendition"]'), function (el) { el.checked = false; });
    if (!dlg.open) dlg.showModal();
    var ta = byId("ingin");
    if (ta) ta.focus();
  }

  function openReingestDialog(opts) {
    if (!apiProviderAvailable) return;
    var dlg = byId("modal-reingest");
    if (!dlg) return;
    opts = opts || {};
    showMsg("reingest-modal-msg", "", false);
    renderEffortGrid(byId("reingest-effort-grid"), opts.effortSpec !== undefined ? opts.effortSpec : currentEffortSpec);
    var targetEl = byId("reingtarget");
    if (targetEl && typeof opts.target === "string") targetEl.value = opts.target;
    var subEl = byId("reingest-selected-doc");
    if (subEl) {
      if (opts.selectedDocLabel) {
        subEl.hidden = false;
        subEl.innerHTML = opts.selectedDocLabel;
      } else {
        subEl.hidden = true;
        subEl.textContent = "";
      }
    }
    if (!dlg.open) dlg.showModal();
    if (targetEl) targetEl.focus();
  }

  function openRegenDialog(opts) {
    if (!apiProviderAvailable) return;
    var dlg = byId("modal-regen");
    if (!dlg) return;
    opts = opts || {};
    showMsg("regen-modal-msg", "", false);
    var resEl = byId("regenresult");
    if (resEl) resEl.replaceChildren();
    renderEffortGrid(byId("regen-effort-grid"), opts.effortSpec !== undefined ? opts.effortSpec : currentEffortSpec);
    var targetEl = byId("regentarget");
    if (targetEl && typeof opts.target === "string") targetEl.value = opts.target;
    var subEl = byId("regen-selected-doc");
    if (subEl) {
      if (opts.selectedDocLabel) {
        subEl.hidden = false;
        subEl.innerHTML = opts.selectedDocLabel;
      } else {
        subEl.hidden = true;
        subEl.textContent = "";
      }
    }
    var comp = opts.component || "all";
    var radio = byId("regencomp-" + comp);
    if (radio) radio.checked = true;
    Array.prototype.forEach.call(document.querySelectorAll('input[name="regen-rendition"]'), function (el) { el.checked = el.value === "standard"; });
    syncRegenRenditions();
    if (!dlg.open) dlg.showModal();
    if (targetEl) targetEl.focus();
  }

  function notifyQueueRefresh() {
    if (window.ClaireAppBar && typeof window.ClaireAppBar.refreshIngestQueue === "function") {
      window.ClaireAppBar.refreshIngestQueue();
    }
  }

  function scheduleQueueRefresh(result) {
    window.setTimeout(notifyQueueRefresh, 400);
    Promise.resolve(result).then(notifyQueueRefresh, notifyQueueRefresh);
  }

  function bindEvents() {
    document.addEventListener("change", function (ev) {
      var input = ev.target;
      var grid = input && input.closest ? input.closest(".ingest-choice-grid.extraction") : null;
      if (grid) syncApiOnly(grid);
      if (input && (input.name === "regen-comp" || input.id === "regenrefetch")) syncRegenRenditions();
    });

    document.addEventListener("click", function (ev) {
      var closeBtn = ev.target && ev.target.closest("[data-close-dialog]");
      if (closeBtn) {
        closeDialog(closeBtn.getAttribute("data-close-dialog"));
        return;
      }
      var cmdBtn = ev.target && ev.target.closest("[data-ingest-cmd]");
      if (cmdBtn) {
        if (!apiProviderAvailable || cmdBtn.disabled || cmdBtn.getAttribute("aria-disabled") === "true") return;
        var cmd = cmdBtn.getAttribute("data-ingest-cmd");
        if (window.ClaireAppBar) window.ClaireAppBar.closePopovers();
        if (!handlers) return;
        if (cmd === "ingest" && typeof handlers.openIngest === "function") handlers.openIngest();
        else if (cmd === "reingest" && typeof handlers.openReingest === "function") handlers.openReingest();
        else if (cmd === "regen" && typeof handlers.openRegen === "function") handlers.openRegen();
      }
    });

    var formIngest = byId("form-ingest");
    if (formIngest && formIngest.dataset.bound !== "1") {
      formIngest.dataset.bound = "1";
      formIngest.addEventListener("submit", function (ev) {
        ev.preventDefault();
        if (handlers && typeof handlers.submitIngest === "function") {
          scheduleQueueRefresh(handlers.submitIngest());
        }
      });
    }

    var formReingest = byId("form-reingest");
    if (formReingest && formReingest.dataset.bound !== "1") {
      formReingest.dataset.bound = "1";
      formReingest.addEventListener("submit", function (ev) {
        ev.preventDefault();
        if (handlers && typeof handlers.submitReingest === "function") {
          scheduleQueueRefresh(handlers.submitReingest());
        }
      });
    }

    var formRegen = byId("form-regen");
    if (formRegen && formRegen.dataset.bound !== "1") {
      formRegen.dataset.bound = "1";
      formRegen.addEventListener("submit", function (ev) {
        ev.preventDefault();
        if (handlers && typeof handlers.submitRegen === "function") {
          scheduleQueueRefresh(handlers.submitRegen(false));
        }
      });
    }

    var dryRunBtn = byId("btn-regen-dryrun");
    if (dryRunBtn && dryRunBtn.dataset.bound !== "1") {
      dryRunBtn.dataset.bound = "1";
      dryRunBtn.addEventListener("click", function () {
        if (handlers && typeof handlers.submitRegen === "function") handlers.submitRegen(true);
      });
    }

    // Design Section 8.7: the standing message of the ingest form has the link "make a shared knowledge base". A page without the dialogs of the shared knowledge bases opens the console page that has the same action.
    var createKbBtn = byId("btn-ingest-create-kb");
    if (createKbBtn && createKbBtn.dataset.bound !== "1") {
      createKbBtn.dataset.bound = "1";
      createKbBtn.addEventListener("click", function () {
        closeDialog("modal-ingest");
        if (window.ClaireKbDialogs && typeof window.ClaireKbDialogs.openCreateKbDialog === "function") {
          window.ClaireKbDialogs.openCreateKbDialog({ defaultKnowledgeType: "fictional" });
        } else {
          window.location.assign("/settings/kb");
        }
      });
    }

    document.addEventListener("click", function (ev) {
      var btn = ev.target && ev.target.closest ? ev.target.closest("[data-campaign-contribute]") : null;
      if (btn) contributeToTheme(btn);
    });
  }

  function escHtml(v) {
    return String(v == null ? "" : v).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }

  // The notices of an ingest result (design Section 8.7 rule 2): a document that looks like fiction shows with the action "Contribute to this theme". The form shows the standing message each time, thus the notice "fiction_standing_message" has no use here.
  function ingestNoticesHtml(result) {
    var notices = (result && Array.isArray(result.notices)) ? result.notices : [];
    var h = "";
    for (var i = 0; i < notices.length; i++) {
      var n = notices[i] || {};
      if (n.code !== "fiction_like_document" || !n.document || !n.theme) continue;
      h += '<div class="claire-note fic campaign-notice" role="note"><span>' + escHtml(translate("campaign.fiction_like", { theme: n.theme_label || n.theme }, n.message || "")) + "</span>" +
        '<button type="button" class="claire-btn claire-btn-sm pri" data-campaign-contribute="' + escHtml(n.document) + '" data-campaign-theme="' + escHtml(n.theme) + '">' + escHtml(translate("campaign.contribute_action", null, "Contribute to this theme")) + "</button>" +
        '<span class="campaign-notice-msg" role="status" aria-live="polite"></span></div>';
    }
    return h;
  }

  // The text of a failed request: the catalog text of the error code (ClaireUi.errorText of shared_ui.js, which each page with this script loads first).
  function errorText(code) {
    if (window.ClaireUi && typeof window.ClaireUi.errorText === "function") return window.ClaireUi.errorText({ error: code });
    return translate("campaign.contribute_failed", { error: code }, "");
  }

  // POST /submissions with the document and the theme of the notice (design Section 9.2).
  function contributeToTheme(btn) {
    var doc = btn.getAttribute("data-campaign-contribute");
    var theme = btn.getAttribute("data-campaign-theme");
    var msg = btn.parentNode ? btn.parentNode.querySelector(".campaign-notice-msg") : null;
    btn.disabled = true;
    fetch("/submissions", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Accept": "application/json", "Content-Type": "application/json" },
      body: JSON.stringify({ documents: [doc], theme: theme })
    }).then(function (resp) {
      return resp.json().catch(function () { return null; }).then(function (data) {
        if (!resp.ok) {
          btn.disabled = false;
          if (msg) msg.textContent = errorText((data && (data.error || data.detail)) || ("HTTP " + resp.status));
          return;
        }
        var items = (data && data.submission && data.submission.items) || [];
        var targets = (items[0] && items[0].targets) || [];
        var sent = targets.filter(function (t) { return t.state !== "skipped"; }).length;
        btn.hidden = true;
        if (msg) msg.textContent = sent ? translate("campaign.contribute_done", { count: sent }, "") : translate("campaign.contribute_none", null, "");
      });
    }).catch(function () {
      btn.disabled = false;
      if (msg) msg.textContent = errorText("network_error");
    });
  }

  var bound = false;

  function refreshStandaloneStats() {
    return fetch("/stats", { cache: "no-store", credentials: "same-origin", headers: { "Accept": "application/json" } }).then(function (r) {
      return r.ok ? r.json() : null;
    }).then(function (d) {
      if (!d) return;
      if (Array.isArray(d.extraction_modes)) renderExtractionGrids(d.extraction_modes, true);
      if (d.ingest_effort) renderEffortGrids(d.ingest_effort);
    }).catch(function () {});
  }

  function createStandaloneHandlers() {
    return {
      openIngest: function () {
        openIngestDialog({ effortSpec: currentEffortSpec, extractionModes: currentExtractionModes });
        refreshStandaloneStats();
      },
      submitIngest: function () {
        var payloadEl = byId("ingin");
        var submitBtn = byId("btn-submit-ingest");
        var payload = payloadEl ? payloadEl.value.trim() : "";
        if (!payload) return Promise.resolve();
        var extractionMode = selectedExtractionMode("ingest-extraction");
        var toClient = extractionMode === "client";
        var effortChoice = document.querySelector('input[name="ingest-effort"]:checked');
        var renditions = selectedRenditions();
        var bodyObj = { payload: payload, full_content: true, extraction_mode: extractionMode, renditions: renditions, async_renditions: true };
        if (!toClient && effortChoice && effortChoice.value) bodyObj.effort = effortChoice.value;
        if (submitBtn) submitBtn.disabled = true;
        showMsg("ingest-modal-msg", translate("synd.kb.ingest.sending", null, "Ingesting..."), false);
        return fetch("/ingest", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json", "Accept": "application/json" },
          body: JSON.stringify(bodyObj)
        }).then(function (resp) {
          return resp.json().catch(function () { return {}; }).then(function (data) {
            if (!resp.ok || data.error) {
              showMsg("ingest-modal-msg", translate("synd.kb.ingest.failed", { error: data.detail || data.error || resp.status }, "Failed"), true);
              return;
            }
            var noticesHtml = ingestNoticesHtml(data);
            var noticesEl = byId("ingest-notices");
            var baseMsg = data.staged ? translate("synd.ingest.staged", { id: data.document_id || "" }, "Staged") : translate("synd.kb.ingest.completed", { id: data.document_id || "" }, "Done");
            if (payloadEl) payloadEl.value = "";
            if (noticesHtml && noticesEl) {
              noticesEl.innerHTML = noticesHtml;
              showMsg("ingest-modal-msg", baseMsg, false);
            } else {
              closeDialog("modal-ingest");
            }
          });
        }).catch(function (err) {
          showMsg("ingest-modal-msg", translate("synd.kb.ingest.failed", { error: err && err.message ? err.message : String(err) }, "Failed"), true);
        }).finally(function () {
          if (submitBtn) submitBtn.disabled = false;
        });
      },
      openReingest: function () {
        openReingestDialog({ effortSpec: currentEffortSpec });
        refreshStandaloneStats();
      },
      submitReingest: function () {
        var targetEl = byId("reingtarget");
        var untombEl = byId("reinguntombstone");
        var submitBtn = byId("btn-submit-reingest");
        var target = targetEl ? targetEl.value.trim() : "";
        if (!target) return Promise.resolve();
        var effortChoice = document.querySelector('input[name="reingest-effort"]:checked');
        var bodyObj = { target: target, full_content: true, untombstone: !!(untombEl && untombEl.checked) };
        if (effortChoice && effortChoice.value) bodyObj.effort = effortChoice.value;
        if (submitBtn) submitBtn.disabled = true;
        showMsg("reingest-modal-msg", translate("ws.reingest.starting", null, "Re-ingesting..."), false);
        return fetch("/reingest", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json", "Accept": "application/json" },
          body: JSON.stringify(bodyObj)
        }).then(function (resp) {
          return resp.json().catch(function () { return {}; }).then(function (data) {
            if (!resp.ok || data.error) {
              showMsg("reingest-modal-msg", translate("ws.reingest.failed", null, "Failed") + " " + String(data.detail || data.error || resp.status), true);
              return;
            }
            closeDialog("modal-reingest");
          });
        }).catch(function (err) {
          showMsg("reingest-modal-msg", translate("ws.reingest.failed", null, "Failed") + " " + String(err && err.message ? err.message : err), true);
        }).finally(function () {
          if (submitBtn) submitBtn.disabled = false;
        });
      },
      openRegen: function () {
        openRegenDialog({ effortSpec: currentEffortSpec });
        refreshStandaloneStats();
      },
      submitRegen: function (isDryRun) {
        var targetEl = byId("regentarget");
        var refetchEl = byId("regenrefetch");
        var resDiv = byId("regenresult");
        var submitBtn = byId("btn-submit-regen");
        var compChoice = document.querySelector('input[name="regen-comp"]:checked');
        var effortChoice = document.querySelector('input[name="regen-effort"]:checked');
        var target = targetEl ? targetEl.value.trim() : "";
        var component = compChoice ? compChoice.value : "all";
        if (!target) return Promise.resolve();
        var renditions = selectedRegenRenditions();
        if (renditions !== null && !renditions.length) {
          showMsg("regen-modal-msg", translate("ws.regen.need_rendition", null, ""), true);
          return Promise.resolve();
        }
        if (isDryRun && resDiv) {
          resDiv.replaceChildren();
          var loadingP = document.createElement("p");
          loadingP.className = "claire-dialog-sub";
          loadingP.textContent = translate("ws.regen.analyzing", null, "Analyzing...");
          resDiv.appendChild(loadingP);
        }
        if (!isDryRun && submitBtn) submitBtn.disabled = true;
        var bodyObj = { target: target, component: component, dry_run: !!isDryRun, refetch: !!(refetchEl && refetchEl.checked) };
        if (renditions !== null) bodyObj.renditions = renditions;
        if (effortChoice && effortChoice.value) bodyObj.effort = effortChoice.value;
        return fetch("/regenerate", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json", "Accept": "application/json" },
          body: JSON.stringify(bodyObj)
        }).then(function (resp) {
          return resp.json().catch(function () { return {}; }).then(function (data) {
            if (!resp.ok || data.error) {
              var errText = translate(isDryRun ? "ws.common.dry_run_failed" : "ws.regen.failed", null, "Failed") + " " + String(data.detail || data.error || resp.status);
              if (isDryRun && resDiv) {
                resDiv.replaceChildren();
                var errP = document.createElement("p");
                errP.className = "claire-dialog-msg";
                errP.setAttribute("data-state", "error");
                errP.textContent = errText;
                resDiv.appendChild(errP);
              } else {
                showMsg("regen-modal-msg", errText, true);
              }
              return;
            }
            if (isDryRun) {
              var tgts = data.targets || [];
              if (resDiv) {
                var items = tgts.map(function (t) {
                  return "<li><b>" + escHtml(t.title || t.document_id) + "</b> <small>(" + escHtml(t.document_id) + ")</small></li>";
                }).join("");
                resDiv.innerHTML = '<div style="padding:10px;background:var(--card-bg);border:1px solid var(--border);border-radius:6px"><p class="claire-dialog-sub">' + escHtml(translate("ws.regen.dry_counts", { count: data.count || tgts.length, component: component }, String(tgts.length))) + "</p>" + (items ? '<ul style="margin:6px 0;padding-left:18px;font-size:12px">' + items + "</ul>" : "") + "</div>";
              }
              return;
            }
            closeDialog("modal-regen");
          });
        }).catch(function (err) {
          showMsg("regen-modal-msg", translate("ws.regen.failed", null, "Failed") + " " + String(err && err.message ? err.message : err), true);
        }).finally(function () {
          if (!isDryRun && submitBtn) submitBtn.disabled = false;
        });
      }
    };
  }

  function installStandaloneFallback() {
    syncAddButtonState();
    if (handlers !== null) return;
    var addBtn = byId("addbtn");
    if (!addBtn || !byId("modal-ingest")) return;
    window.ClaireIngestDialogs.init(createStandaloneHandlers());
    if (!addBtn.hidden) refreshStandaloneStats();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", installStandaloneFallback);
  } else {
    window.setTimeout(installStandaloneFallback, 0);
  }

  window.ClaireIngestDialogs = {
    init: function (cfg) {
      handlers = cfg || {};
      if (!bound) {
        bound = true;
        bindEvents();
      }
      syncAddButtonState();
      if (handlers.effortSpec !== undefined) {
        renderEffortGrids(handlers.effortSpec);
      }
    },
    isApiProviderAvailable: function () {
      return apiProviderAvailable;
    },
    setApiProviderAvailable: setApiProviderAvailable,
    syncAddButtonState: syncAddButtonState,
    setEffortSpec: function (spec) {
      renderEffortGrids(spec);
    },
    getEffortSpec: function () {
      return currentEffortSpec;
    },
    setExtractionModes: function (modes) {
      renderExtractionGrids(modes, true);
    },
    getExtractionModes: function () {
      return currentExtractionModes;
    },
    resetExtractionGrid: function (id) {
      renderExtractionGrid(byId(id), currentExtractionModes, false);
    },
    getTargetKbNumber: function () {
      return currentTargetKbNumber;
    },
    selectedExtractionMode: selectedExtractionMode,
    selectedRenditions: selectedRenditions,
    selectedRegenRenditions: selectedRegenRenditions,
    refreshExtractionModes: refreshExtractionModes,
    openIngestDialog: openIngestDialog,
    openReingestDialog: openReingestDialog,
    openRegenDialog: openRegenDialog,
    closeDialog: closeDialog,
    showMsg: showMsg,
    ingestNoticesHtml: ingestNoticesHtml
  };
})();

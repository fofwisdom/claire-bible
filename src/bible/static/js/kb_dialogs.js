/* Dialogs for shared knowledge bases and themes (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Sections 8 to 10). Each request goes to a route of docs/implementation/API_HTTP_CONTRACT.md. */
(function (root) {
  "use strict";

  function ui() { return root.ClaireUi; }
  function t(key, params) { return ui().t(key, params); }
  function esc(v) { return ui().esc(v); }
  function errText(res) { return ui().errorText(res); }

  // Reason codes of a rejection and of a removal (contributions.py REASON_CODES).
  var REASON_CODES = ["off_subject", "wrong_knowledge_type", "duplicate", "low_quality", "spam", "other"];

  function knowledgeTypeTag(knowledgeType) {
    return '<span class="claire-tag ' + (knowledgeType === "fictional" ? "fic" : "acc") + '">' + esc(t(knowledgeType === "fictional" ? "kb.knowledge_type.fictional" : "kb.knowledge_type.real")) + "</span>";
  }

  // What a transfer of one document of the personal knowledge base to a shared knowledge base of the knowledge type ``knowledgeType`` gives, from the statement counts of the document (GET /documents: statement_counts; KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 9). To a real shared knowledge base: the real statements go in and the fictional statements stay out; a statement that is not judged, or no real statement, refuses the document. To a fictional one: all statements go in. No counts or no knowledge type: no preview.
  function contributionPreview(counts, knowledgeType) {
    if (!counts || (knowledgeType !== "real" && knowledgeType !== "fictional")) return null;
    var real = Number(counts.real) || 0;
    var fictional = Number(counts.fictional) || 0;
    var unjudged = Number(counts.unjudged) || 0;
    if (knowledgeType === "fictional") return { refusal: null, kept: real + fictional + unjudged, dropped: 0, projected_from_mixed: false, requires_text_review: false };
    if (unjudged > 0) return { refusal: "worldview_unjudged", kept: 0, dropped: 0, projected_from_mixed: false, requires_text_review: false };
    if (real === 0) return { refusal: "worldview_no_real_statement", kept: 0, dropped: fictional, projected_from_mixed: false, requires_text_review: false };
    return { refusal: null, kept: real, dropped: fictional, projected_from_mixed: fictional > 0, requires_text_review: fictional > 0 };
  }

  function contributionPreviewHtml(docId, counts, knowledgeType, homeHref) {
    var preview = contributionPreview(counts, knowledgeType);
    if (!preview) return "";
    var text;
    if (preview.refusal) text = t("kb.dlg.preview_refused", { reason: errText({ error: preview.refusal }) });
    else if (knowledgeType === "fictional") text = t("kb.dlg.preview_all", { count: preview.kept });
    else text = t("kb.dlg.preview_real", { kept: preview.kept, dropped: preview.dropped });
    var html = '<span class="claire-hint" data-contrib-preview="' + esc(docId) + '" data-preview-state="' + (preview.refusal ? "refused" : "go") + '"' + (preview.refusal ? ' data-preview-refusal="' + esc(preview.refusal) + '"' : "") + ">" + esc(text) + "</span>";
    if (!preview.refusal && preview.dropped > 0) {
      var baseHome = String(homeHref || "/").replace(/\/+$/, "") + "/";
      var openHref = baseHome + "documents";
      html += '<div class="claire-note warn" data-projection-notice="' + esc(docId) + '" style="margin-top:4px">' +
        '<span>' + esc(t("kb.dlg.preview_projection_notice", { dropped: preview.dropped })) + '</span>' +
        '<a class="claire-btn sec claire-btn-sm" href="' + esc(openHref) + '">' + esc(t("kb.dlg.preview_open_doc")) + "</a></div>";
    }
    return html;
  }

  // POST /api/v1/kbs/personal/documents/{id}/worldview-judgement for each document, one after the other (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 14). The result is the list of the texts of the documents that the judgement did not complete.
  function judgeDocuments(docIds) {
    var open = [];
    var chain = Promise.resolve();
    docIds.forEach(function (docId) {
      chain = chain.then(function () {
        return ui().request("/api/v1/kbs/personal/documents/" + encodeURIComponent(docId) + "/worldview-judgement", { method: "POST" }).then(function (res) {
          var first = res.ok && res.data && res.data.documents ? res.data.documents[0] : null;
          if (!ui().judgementDone(first)) open.push(docId + ": " + ui().judgementText(res));
        });
      });
    });
    return chain.then(function () { return open; });
  }

  function stateLabel(state) {
    var key = "kb.state." + state;
    var text = t(key);
    return text === key ? String(state || "") : text;
  }

  function seedPickerLabels() {
    return {
      empty: t("kb.dlg.seed_picker_empty"),
      freeTextBlocked: t("kb.dlg.seed_picker_free_text_blocked"),
      maxReached: t("kb.dlg.seed_picker_max_reached"),
      remove: function (item) { return t("kb.dlg.seed_picker_remove", { name: (item && item.name) || "" }); },
      countFormat: function (count, max) { return t("kb.dlg.seed_picker_count", { count: count, max: max }); }
    };
  }

  // Delegate to ClaireConsoleUI.mountEntityPicker when console_ui.js is loaded; keep a search-only fallback for non-console pages (/themes, /kbs, workspace).
  function mountSeedPicker(containerEl, opts) {
    if (root.ClaireConsoleUI && typeof root.ClaireConsoleUI.mountEntityPicker === "function") {
      return root.ClaireConsoleUI.mountEntityPicker(containerEl, opts);
    }
    var o = opts || {};
    var idPrefix = o.idPrefix || "seed-picker";
    var maxItems = Number(o.maxItems) > 0 ? Number(o.maxItems) : 20;
    var items = Array.isArray(o.initialItems) ? o.initialItems.slice() : [];
    var options = [];
    var activeIdx = -1;
    var timer = null;
    var reqSeq = 0;

    containerEl.innerHTML =
      '<div class="claire-field console-entity-picker" data-entity-picker="' + esc(idPrefix) + '">' +
      '  <div class="console-card-head"><label class="claire-field-label" for="' + esc(idPrefix) + '-input">' + esc(o.label || "") + '</label><span class="claire-hint console-picker-count" data-picker-count></span></div>' +
      (o.hint ? '  <p class="claire-hint">' + esc(o.hint) + "</p>" : "") +
      '  <div class="console-picker-wrap">' +
      '    <input id="' + esc(idPrefix) + '-input" type="search" class="claire-input console-picker-input" role="combobox" aria-autocomplete="list" aria-expanded="false" aria-controls="' + esc(idPrefix) + '-listbox" aria-activedescendant="" aria-invalid="false" autocomplete="off" autocorrect="off" autocapitalize="none" spellcheck="false" placeholder="' + esc(o.placeholder || "") + '"/>' +
      '    <ul id="' + esc(idPrefix) + '-listbox" class="console-picker-listbox" role="listbox" hidden></ul>' +
      "  </div>" +
      '  <p id="' + esc(idPrefix) + '-status" class="claire-hint console-picker-status" role="status" aria-live="polite" data-picker-status></p>' +
      '  <ul class="claire-tags console-seed-chips" role="list"></ul>' +
      "</div>";

    var input = containerEl.querySelector("#" + idPrefix + "-input");
    var listbox = containerEl.querySelector("#" + idPrefix + "-listbox");
    var statusEl = containerEl.querySelector("#" + idPrefix + "-status");
    var countEl = containerEl.querySelector("[data-picker-count]");
    var chipsEl = containerEl.querySelector(".console-seed-chips");

    function itemKey(it) {
      return String((it && it.type) || "") + "::" + String((it && (it.norm_name || it.name)) || "").toLowerCase();
    }
    function setStatus(msg, isErr) {
      statusEl.textContent = msg || "";
      if (isErr) {
        statusEl.setAttribute("data-state", "error");
        input.setAttribute("aria-invalid", "true");
      } else {
        statusEl.removeAttribute("data-state");
        input.setAttribute("aria-invalid", "false");
      }
    }
    function renderChips() {
      var lbls = o.labels || {};
      if (countEl) countEl.textContent = typeof lbls.countFormat === "function" ? lbls.countFormat(items.length, maxItems) : (items.length + "/" + maxItems);
      chipsEl.innerHTML = items.map(function (it, idx) {
        var meta = typeof o.formatChipMeta === "function" ? o.formatChipMeta(it) : "";
        var rmLabel = typeof lbls.remove === "function" ? lbls.remove(it) : ("Remove " + (it.name || ""));
        return '<li class="claire-tag console-seed-chip" data-seed-type="' + esc(it.type) + '" data-seed-name="' + esc(it.name) + '">' +
          '<span class="claire-tag">' + esc(it.type) + "</span> <strong>" + esc(it.name) + "</strong>" +
          (meta ? ' <span class="claire-hint">' + esc(meta) + "</span>" : "") +
          ' <button type="button" class="console-seed-chip-remove" data-seed-remove="' + idx + '" aria-label="' + esc(rmLabel) + '">×</button></li>';
      }).join("");
    }
    function renderOptions() {
      var lbls = o.labels || {};
      if (!options.length) {
        listbox.innerHTML = '<li class="console-picker-option" aria-disabled="true">' + esc(lbls.empty || "") + "</li>";
        activeIdx = -1;
        input.setAttribute("aria-activedescendant", "");
        return;
      }
      listbox.innerHTML = options.map(function (it, idx) {
        var badge = typeof o.formatOptionBadge === "function" ? o.formatOptionBadge(it) : "";
        var selected = idx === activeIdx;
        return '<li id="' + esc(idPrefix) + '-opt-' + idx + '" class="console-picker-option" role="option" data-opt-idx="' + idx + '" data-seed-type="' + esc(it.type) + '" data-seed-name="' + esc(it.name) + '" aria-selected="' + (selected ? "true" : "false") + '">' +
          '<span class="claire-tag">' + esc(it.type) + "</span> <strong>" + esc(it.name) + "</strong>" +
          (badge ? ' <span class="claire-tag">' + esc(badge) + "</span>" : "") + "</li>";
      }).join("");
      input.setAttribute("aria-activedescendant", activeIdx >= 0 ? (idPrefix + "-opt-" + activeIdx) : "");
    }
    function closeList() {
      listbox.hidden = true;
      input.setAttribute("aria-expanded", "false");
      input.setAttribute("aria-activedescendant", "");
      activeIdx = -1;
    }
    function loadOptions(q) {
      if (typeof o.fetchOptions !== "function") return;
      var mySeq = ++reqSeq;
      Promise.resolve(o.fetchOptions(q)).then(function (list) {
        if (mySeq !== reqSeq) return;
        options = Array.isArray(list) ? list : [];
        activeIdx = options.length ? 0 : -1;
        renderOptions();
        listbox.hidden = false;
        input.setAttribute("aria-expanded", "true");
      });
    }
    function pickOption(idx) {
      var it = options[idx];
      if (!it) return;
      var lbls = o.labels || {};
      var key = itemKey(it);
      if (items.some(function (x) { return itemKey(x) === key; })) {
        input.value = "";
        closeList();
        return;
      }
      if (items.length >= maxItems) {
        setStatus(lbls.maxReached || "Max reached", true);
        closeList();
        return;
      }
      items = items.concat([it]);
      setStatus("", false);
      input.value = "";
      closeList();
      renderChips();
      if (typeof o.onChange === "function") o.onChange(items.slice());
    }

    input.addEventListener("input", function () {
      setStatus("", false);
      if (timer) clearTimeout(timer);
      var q = input.value.trim();
      if (!q) { options = []; closeList(); return; }
      timer = setTimeout(function () { loadOptions(q); }, 180);
    });
    input.addEventListener("keydown", function (ev) {
      if (ev.isComposing || ev.keyCode === 229) return;
      if (ev.key === "ArrowDown" && options.length) {
        ev.preventDefault();
        activeIdx = activeIdx < options.length - 1 ? activeIdx + 1 : 0;
        renderOptions();
      } else if (ev.key === "ArrowUp" && options.length) {
        ev.preventDefault();
        activeIdx = activeIdx > 0 ? activeIdx - 1 : options.length - 1;
        renderOptions();
      } else if (ev.key === "Escape") {
        closeList();
      } else if (ev.key === "Enter") {
        ev.preventDefault();
        if (!listbox.hidden && activeIdx >= 0 && options[activeIdx]) {
          pickOption(activeIdx);
        } else {
          var lbls = o.labels || {};
          setStatus(lbls.freeTextBlocked || "Select from search results", true);
        }
      }
    });
    listbox.addEventListener("mousedown", function (ev) {
      var opt = ev.target && ev.target.closest ? ev.target.closest("[data-opt-idx]") : null;
      if (!opt) return;
      ev.preventDefault();
      pickOption(Number(opt.getAttribute("data-opt-idx")));
    });
    chipsEl.addEventListener("click", function (ev) {
      var btn = ev.target && ev.target.closest ? ev.target.closest("[data-seed-remove]") : null;
      if (!btn) return;
      var idx = Number(btn.getAttribute("data-seed-remove"));
      if (idx >= 0 && idx < items.length) {
        items.splice(idx, 1);
        setStatus("", false);
        renderChips();
        if (typeof o.onChange === "function") o.onChange(items.slice());
      }
    });
    renderChips();
    return {
      getItems: function () { return items.slice(); },
      setItems: function (next) { items = Array.isArray(next) ? next.slice(0, maxItems) : []; renderChips(); },
      refresh: function () { renderChips(); }
    };
  }

  // The documents of the personal knowledge base of the requester, as a list with check boxes. ``homeHref`` is the path of that knowledge base ("/" or "/@user/"). Each row has the statement counts of the document by worldview; with ``knowledgeType`` (the knowledge type of the one target), each row also has the preview of the transfer (``contributionPreview``).
  // GET …/documents gives one page ("documents", "next_before", "total"): the parameter "q" is the search text (200 characters or less), and "before" is the cursor of the next page. A selected document stays in the list when the search text changes.
  function loadDocumentChoices(box, homeHref, knowledgeType) {
    var base = (homeHref || "/") + "documents";
    var docs = [];
    var picked = {};
    var docMeta = {};
    var nextBefore = null;
    var total = null;
    var query = "";
    var serial = 0;
    var timer = null;
    box.innerHTML = '<div class="claire-field"><label class="claire-field-label" for="kb-doc-search">' + esc(t("kb.dlg.doc_search")) + '</label><input id="kb-doc-search" type="search" class="claire-input" maxlength="200" autocomplete="off"/></div><div data-doc-list><p class="claire-hint">' + esc(t("kb.ui.loading")) + "</p></div>";
    var searchInput = box.querySelector("#kb-doc-search");
    var listBox = box.querySelector("[data-doc-list]");

    function rowHtml(id, title, checked, counts) {
      var countsHtml = ui().statementCountsHtml(counts);
      var preview = contributionPreviewHtml(id, counts, knowledgeType, homeHref);
      return '<label class="claire-srow" data-doc-row="' + esc(id) + '"><input type="checkbox" name="doc" value="' + esc(id) + '"' + (checked ? " checked" : "") + '/><span class="claire-srow-info"><strong>' + esc(title || id) + "</strong>" + countsHtml + preview + "</span></label>";
    }

    function draw(failure) {
      var inPage = {};
      docs.forEach(function (d) { inPage[String(d.id)] = true; });
      // The selected documents that the current search does not show come first.
      var rows = Object.keys(picked).filter(function (id) { return !inPage[id]; }).map(function (id) { return rowHtml(id, picked[id].title, true, picked[id].counts); }).concat(docs.map(function (d) { return rowHtml(d.id, d.title, Object.prototype.hasOwnProperty.call(picked, String(d.id)), d.statement_counts || null); }));
      var h = "";
      if (failure) h += '<div class="claire-note warn">' + esc(errText(failure)) + "</div>";
      if (rows.length) h += '<fieldset class="claire-field" style="border:0;padding:0;margin:0;max-height:260px;overflow:auto"><legend class="claire-field-label">' + esc(t("kb.dlg.pick_documents")) + "</legend>" + rows.join("") + "</fieldset>";
      else if (!failure) h += '<p class="claire-hint">' + esc(t(query ? "kb.dlg.doc_search_empty" : "kb.dlg.no_documents")) + "</p>";
      if (total != null && docs.length) h += '<p class="claire-hint" data-doc-count>' + esc(t("kb.dlg.doc_count", { shown: docs.length, total: total })) + "</p>";
      if (nextBefore) h += '<div class="claire-actions"><button type="button" class="claire-btn sec claire-btn-sm" data-doc-more>' + esc(t("kb.dlg.doc_more")) + "</button></div>";
      listBox.innerHTML = h;
    }

    function load(more) {
      serial += 1;
      var mine = serial;
      var params = [];
      if (query) params.push("q=" + encodeURIComponent(query));
      if (more && nextBefore) params.push("before=" + encodeURIComponent(nextBefore));
      return ui().request(base + (params.length ? "?" + params.join("&") : "")).then(function (res) {
        // An answer of an older request (the search text changed) is not shown.
        if (mine !== serial) return;
        if (!res.ok) {
          if (!more) { docs = []; nextBefore = null; total = null; }
          draw(res);
          return;
        }
        var page = (res.data && res.data.documents) || [];
        page.forEach(function (d) {
          var key = String(d.id);
          docMeta[key] = { title: d.title || key, counts: d.statement_counts || null };
          if (picked[key]) picked[key].counts = docMeta[key].counts;
        });
        docs = more ? docs.concat(page) : page;
        nextBefore = (res.data && res.data.next_before) || null;
        total = res.data && typeof res.data.total === "number" ? res.data.total : null;
        draw(null);
      });
    }

    listBox.addEventListener("change", function (ev) {
      var input = ev.target;
      if (!input || input.name !== "doc") return;
      if (input.checked) {
        var meta = docMeta[String(input.value)];
        var label = input.closest("label");
        var strong = label && label.querySelector("strong");
        picked[input.value] = meta ? { title: meta.title, counts: meta.counts } : { title: strong ? strong.textContent : (label ? label.textContent : input.value), counts: null };
      } else {
        delete picked[input.value];
      }
    });
    listBox.addEventListener("click", function (ev) {
      var btn = ev.target && ev.target.closest ? ev.target.closest("[data-doc-more]") : null;
      if (!btn) return;
      btn.disabled = true;
      load(true);
    });
    function search() {
      if (timer) clearTimeout(timer);
      timer = null;
      var next = searchInput.value.trim();
      if (next === query) return;
      query = next;
      load(false);
    }
    searchInput.addEventListener("input", function () {
      if (timer) clearTimeout(timer);
      timer = setTimeout(search, 300);
    });
    // Enter in the search field starts the search; it does not send the dialog.
    searchInput.addEventListener("keydown", function (ev) {
      if (ev.key !== "Enter") return;
      ev.preventDefault();
      search();
    });
    // ``reload``: read the first page again (the statement counts change after a judgement); the selection stays.
    return { ready: load(false), reload: function () { return load(false); } };
  }

  function selectedDocuments(opts, box) {
    if (opts && opts.documentId) return [String(opts.documentId)];
    return Array.prototype.slice.call(box.querySelectorAll('input[name="doc"]:checked')).map(function (x) { return x.value; });
  }

  // The result of POST /submissions: each item with its theme and the state of each target (design Section 9.2 rule 8).
  function submissionResultHtml(submission) {
    var rows = [];
    ((submission && submission.items) || []).forEach(function (item) {
      if (item.code === "no_theme") {
        rows.push({ document: item.document, theme: t("kb.dlg.result_no_theme"), kb: "", state: "" });
        return;
      }
      if (!(item.targets || []).length) rows.push({ document: item.document, theme: item.theme_label || item.theme, kb: t("kb.dlg.result_no_target"), state: "" });
      (item.targets || []).forEach(function (target) {
        // A target on another server (federation design Section 12.1) has its server after the label; its state is the decision of that server.
        var kb = target.remote ? t("kb.dlg.remote_kb_label", { label: target.label || target.actor, server: target.server }) : (target.label || target.knowledge_base);
        rows.push({ document: item.document, theme: item.theme_label || item.theme || "—", kb: kb, state: stateLabel(target.state) + (target.reason ? " (" + errText({ error: target.reason }) + ")" : "") });
      });
    });
    return ui().renderTable({
      caption: t("kb.dlg.result_title"),
      columns: [
        { label: t("kb.dlg.col_document"), key: "document" },
        { label: t("kb.dlg.col_theme"), key: "theme" },
        { label: t("kb.dlg.col_kb"), key: "kb" },
        { label: t("kb.dlg.col_state"), key: "state" }
      ],
      rows: rows
    });
  }

  // Direct contribution (design Section 9.1): POST /kb/{number}/contributions with one document of the personal knowledge base. An account contributes directly only where it is an active member, thus the list is GET /kb?joined=true. ``opts.kbNumber`` selects the target without the list.
  // A shared knowledge base of another server where the account has the role collaborator (a grant in its term, GET /api/kb/remote-grants; federation design Section 12.2 rule 4) is a direct target too: POST /submissions with {"documents": [...], "remote_knowledge_base": <id>}. The other server decides; the submission page shows its decision.
  function openNoThemePicker(opts) {
    opts = opts || {};
    var box = document.createElement("div");
    box.className = "claire-panel-inner";
    box.innerHTML = '<p class="claire-hint">' + esc(t(opts.kbNumber ? "kb.dlg.direct_desc" : "kb.dlg.no_theme_desc")) + "</p>" +
      '<div id="claire-direct-docs"></div><div id="claire-no-theme-list"></div><div id="claire-remote-kb-list"></div><div id="claire-direct-msg" class="claire-note warn" hidden></div><div id="claire-direct-result"></div>';
    var docBox = box.querySelector("#claire-direct-docs");
    var listBox = box.querySelector("#claire-no-theme-list");
    var remoteBox = box.querySelector("#claire-remote-kb-list");
    var directResult = box.querySelector("#claire-direct-result");
    var msgBox = box.querySelector("#claire-direct-msg");
    var docChoices = null;

    var createBtn = document.createElement("button");
    createBtn.type = "button";
    createBtn.className = "claire-btn sec";
    createBtn.textContent = t("kb.dlg.create_title");

    // POST /kb/{number}/contributions for each selected document (or for ``onlyDocs``). The answer of a copy has the counts of the firewall: ``kept_statements`` went in, ``dropped_statements`` (fictional statements) stayed out (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 9). A document with statements that are not judged gets ``worldview_unjudged``: the message has a button that judges these documents and contributes them again.
    function contribute(kbNumber, button, dlg, onlyDocs) {
      var documents = onlyDocs || selectedDocuments(opts, docBox);
      if (!documents.length) {
        msgBox.textContent = t("kb.dlg.need_document");
        msgBox.hidden = false;
        return;
      }
      button.disabled = true;
      msgBox.replaceChildren();
      msgBox.hidden = true;
      var failures = [];
      var unjudgedIds = [];
      var kept = 0;
      var dropped = 0;
      var chain = Promise.resolve();
      documents.forEach(function (documentId) {
        chain = chain.then(function () {
          return ui().request("/kb/" + encodeURIComponent(kbNumber) + "/contributions", { method: "POST", body: { document: documentId } }).then(function (res) {
            if (!res.ok) {
              if (res.data && res.data.error === "worldview_unjudged") unjudgedIds.push(documentId);
              failures.push(documentId + ": " + errText(res));
            } else if (res.data && res.data.contribution && res.data.contribution.state === "failed") {
              failures.push(documentId + ": " + errText({ error: res.data.contribution.reason }));
            } else if (res.data) {
              kept += Number(res.data.kept_statements) || 0;
              dropped += Number(res.data.dropped_statements) || 0;
            }
          });
        });
      });
      chain.then(function () {
        button.disabled = false;
        if (failures.length) {
          msgBox.replaceChildren();
          var textSpan = document.createElement("span");
          textSpan.textContent = failures.join(" · ");
          msgBox.appendChild(textSpan);
          if (unjudgedIds.length > 0) {
            var judgeBtn = document.createElement("button");
            judgeBtn.type = "button";
            judgeBtn.className = "claire-btn pri claire-btn-sm";
            judgeBtn.setAttribute("data-judge-worldview-retry", "1");
            judgeBtn.textContent = t("kb.dlg.judge_and_retry");
            var note = document.createElement("span");
            note.className = "claire-hint";
            note.textContent = t("worldview.judge.tokens_note");
            judgeBtn.addEventListener("click", function () {
              judgeBtn.disabled = true;
              judgeBtn.setAttribute("aria-busy", "true");
              button.disabled = true;
              judgeDocuments(unjudgedIds).then(function (open) {
                if (docChoices) docChoices.reload();
                if (open.length) {
                  judgeBtn.disabled = false;
                  judgeBtn.removeAttribute("aria-busy");
                  button.disabled = false;
                  textSpan.textContent = open.join(" · ");
                  ui().announce(textSpan.textContent);
                  return;
                }
                contribute(kbNumber, button, dlg, unjudgedIds);
              });
            });
            msgBox.appendChild(judgeBtn);
            msgBox.appendChild(note);
          }
          msgBox.hidden = false;
          ui().announce(textSpan.textContent);
        }
        if (failures.length < documents.length) {
          var doneMsg = t("kb.dlg.contrib_done") + " " + t("kb.dlg.contrib_counts", { kept: kept, dropped: dropped });
          if (dropped > 0) doneMsg += " " + t("kb.dlg.preview_projection_notice", { dropped: dropped });
          ui().toast(doneMsg, dropped > 0 ? "warn" : "ok");
          if (opts.onSubmitted) opts.onSubmitted();
          if (!failures.length) dlg.close("submitted");
        }
      });
    }

    function contributeRemote(remoteId, button) {
      var documents = selectedDocuments(opts, docBox);
      if (!documents.length) {
        msgBox.textContent = t("kb.dlg.need_document");
        msgBox.hidden = false;
        return;
      }
      button.disabled = true;
      msgBox.hidden = true;
      ui().request("/submissions", { method: "POST", body: { documents: documents, remote_knowledge_base: Number(remoteId) } }).then(function (res) {
        button.disabled = false;
        if (!res.ok) {
          msgBox.textContent = errText(res) + (res.data && res.data.limit ? " (" + res.data.limit + ")" : "");
          msgBox.hidden = false;
          return;
        }
        // The dialog stays open with the state of each target: the offer waits for the decision of the other server, or the target was skipped with a reason.
        directResult.innerHTML = submissionResultHtml(res.data.submission);
        ui().enhance(directResult);
        ui().toast(t("kb.dlg.contrib_done"), "ok");
        if (opts.onSubmitted) opts.onSubmitted(res.data);
      });
    }

    function drawRemoteTargets(grants) {
      var targets = (grants || []).filter(function (g) { return g.state === "active" && g.remote_id != null; });
      if (!targets.length) return;
      remoteBox.innerHTML = ui().renderTable({
        caption: t("kb.dlg.remote_targets"),
        columns: [
          { label: t("kb.dlg.col_kb"), render: function (g) { return "<strong>" + esc(t("kb.dlg.remote_kb_label", { label: g.label || g.knowledge_base, server: g.server })) + "</strong>"; } },
          { label: t("kb.pub.col_role"), render: function () { return esc(t("kb.role.collaborator")); } },
          { label: "", actions: true, render: function (g) { return '<button type="button" class="claire-btn pri claire-btn-sm" data-pick-remote-kb="' + esc(g.remote_id) + '">' + esc(t("kb.dlg.submit_here")) + "</button>"; } }
        ],
        rows: targets
      });
      remoteBox.addEventListener("click", function (ev) {
        var btn = ev.target && ev.target.closest ? ev.target.closest("[data-pick-remote-kb]") : null;
        if (btn) contributeRemote(btn.getAttribute("data-pick-remote-kb"), btn);
      });
    }

    return ui().openDialog({
      title: t(opts.kbNumber ? "kb.dlg.direct_title" : "kb.dlg.no_theme_title"),
      icon: "folder",
      bodyEl: box,
      extraFooterButtons: opts.kbNumber ? [] : [createBtn],
      submitLabel: opts.kbNumber ? t("kb.dlg.submit_here") : null,
      onOpen: function (dlg) {
        createBtn.addEventListener("click", function () {
          dlg.close("create");
          openCreateKbDialog({ onCreated: function () { if (opts.onSubmitted) opts.onSubmitted(); } });
        });
        if (opts.documentId) {
          var singlePreview = contributionPreviewHtml(opts.documentId, opts.statementCounts || null, opts.kbNumber ? opts.knowledgeType : null, opts.homeHref);
          docBox.innerHTML = '<div class="claire-srow"><div class="claire-srow-info"><strong>' + esc(opts.documentTitle || opts.documentId) + "</strong>" + (opts.statementCounts ? ui().statementCountsHtml(opts.statementCounts) : "") + singlePreview + "</div></div>";
        } else docChoices = loadDocumentChoices(docBox, opts.homeHref, opts.kbNumber ? opts.knowledgeType : null);
        if (opts.kbNumber) return;
        ui().request("/api/kb/remote-grants").then(function (res) { if (res.ok && res.data) drawRemoteTargets(res.data.grants); });
        ui().request("/kb?joined=true").then(function (res) {
          var items = (res.ok && res.data && res.data.knowledge_bases) || [];
          if (!res.ok || !items.length) {
            listBox.innerHTML = '<div class="claire-note warn">' + esc(res.ok ? t("kb.dlg.no_kbs_yet") : errText(res)) + "</div>";
            return;
          }
          listBox.innerHTML = ui().renderTable({
            caption: t("kb.dlg.no_theme_title"),
            columns: [
              { label: t("kb.dlg.col_kb"), render: function (r) { return "<strong>" + esc(r.label) + "</strong> " + knowledgeTypeTag(r.knowledge_type); } },
              { label: t("kb.pub.col_role"), render: function (r) { return esc(t("kb.role." + r.role)); } },
              { label: "", actions: true, render: function (r) { return r.state === "archived" ? esc(stateLabel("archived")) : '<button type="button" class="claire-btn pri claire-btn-sm" data-pick-kb="' + esc(r.number) + '">' + esc(t("kb.dlg.submit_here")) + "</button>"; } }
            ],
            rows: items
          });
          listBox.addEventListener("click", function (ev) {
            var btn = ev.target && ev.target.closest ? ev.target.closest("[data-pick-kb]") : null;
            if (btn) contribute(btn.getAttribute("data-pick-kb"), btn, dlg);
          });
        });
      },
      onSubmit: function (dlg, _b, submitBtn) {
        contribute(opts.kbNumber, submitBtn, dlg);
        return false;
      }
    });
  }

  // Contribution to a theme (design Section 9.2): POST /submissions with {"documents": [...], "theme"?: "<number>"}. Without ``theme`` the server routes each document by its theme match.
  function openContribPreview(opts) {
    opts = opts || {};
    var box = document.createElement("div");
    box.className = "claire-panel-inner";
    box.innerHTML = '<p class="claire-hint">' + esc(t("kb.dlg.contrib_preview_desc")) + "</p>" +
      '<div id="claire-contrib-docs"></div><div id="claire-contrib-targets"></div>';
    var docBox = box.querySelector("#claire-contrib-docs");
    var resultBox = box.querySelector("#claire-contrib-targets");
    var done = false;

    var pickDirectBtn = document.createElement("button");
    pickDirectBtn.type = "button";
    pickDirectBtn.className = "claire-btn sec";
    pickDirectBtn.textContent = t("kb.dlg.pick_kb_direct");

    return ui().openDialog({
      title: t("kb.dlg.contrib_title"),
      icon: "merge",
      bodyEl: box,
      extraFooterButtons: [pickDirectBtn],
      submitLabel: t(opts.theme ? "kb.dlg.contrib_submit_this_theme" : "kb.dlg.contrib_submit_theme"),
      onOpen: function (dlg) {
        pickDirectBtn.addEventListener("click", function () {
          dlg.close("direct");
          openNoThemePicker(opts);
        });
        if (opts.documentId) docBox.innerHTML = '<div class="claire-srow"><div class="claire-srow-info"><strong>' + esc(opts.documentTitle || opts.documentId) + "</strong></div></div>";
        else loadDocumentChoices(docBox, opts.homeHref);
        if (opts.theme) resultBox.innerHTML = '<div class="claire-note ok"><span>' + esc(t("kb.dlg.target_theme_label", { label: opts.themeLabel || opts.theme })) + "</span></div>";
      },
      onSubmit: function (_dlg, _b, submitBtn) {
        if (done) return true;
        var documents = selectedDocuments(opts, docBox);
        if (!documents.length) {
          resultBox.innerHTML = '<div class="claire-note warn">' + esc(t("kb.dlg.need_document")) + "</div>";
          return false;
        }
        if (submitBtn) submitBtn.disabled = true;
        var payload = { documents: documents };
        if (opts.theme) payload.theme = String(opts.theme);
        return ui().request("/submissions", { method: "POST", body: payload }).then(function (res) {
          if (submitBtn) submitBtn.disabled = false;
          if (!res.ok) {
            resultBox.innerHTML = '<div class="claire-note warn">' + esc(errText(res)) + (res.data && res.data.limit ? " (" + esc(res.data.limit) + ")" : "") + "</div>";
            return false;
          }
          // The dialog stays open with the state of each target. An item without a theme has the code "no_theme": the person contributes it directly or makes a shared knowledge base (Section 9.2 rule 3).
          done = true;
          resultBox.innerHTML = submissionResultHtml(res.data.submission);
          ui().enhance(resultBox);
          if (submitBtn) submitBtn.textContent = t("common.action.close");
          ui().toast(t("kb.dlg.contrib_done"), "ok");
          if (opts.onSubmitted) opts.onSubmitted(res.data);
          return false;
        });
      }
    });
  }

  // Contributor search combobox + bulk Shared KB participant copy helper.
  function mountContributorPicker(containerEl, opts) {
    var o = opts || {};
    var idPrefix = o.idPrefix || "kb-contrib-picker";
    var selectedAccounts = [];
    var selectedKbs = {};
    var searchResults = [];
    var activeIdx = -1;
    var reqSeq = 0;
    var timer = null;

    containerEl.innerHTML =
      '<div class="claire-panel-inner" data-contributor-picker="' + esc(idPrefix) + '">' +
      '  <div class="console-card-head"><strong class="claire-field-label">' + esc(t("kb.dlg.contrib_section")) + '</strong><span class="claire-tag" data-contrib-count></span></div>' +
      '  <div class="claire-field">' +
      '    <label class="claire-field-label" for="' + esc(idPrefix) + '-search">' + esc(t("kb.dlg.contrib_search_label")) + "</label>" +
      '    <div class="console-picker-wrap">' +
      '      <input id="' + esc(idPrefix) + '-search" type="search" class="claire-input" role="combobox" aria-autocomplete="list" aria-expanded="false" aria-controls="' + esc(idPrefix) + '-listbox" aria-activedescendant="" autocomplete="off" spellcheck="false" placeholder="' + esc(t("kb.dlg.contrib_search_placeholder")) + '"/>' +
      '      <ul id="' + esc(idPrefix) + '-listbox" class="console-picker-listbox" role="listbox" hidden></ul>' +
      "    </div>" +
      "  </div>" +
      '  <ul class="claire-tags" data-contrib-chips role="list"></ul>' +
      '  <div class="claire-field">' +
      '    <label class="claire-field-label" for="' + esc(idPrefix) + '-role">' + esc(t("kb.dlg.contrib_role_label")) + "</label>" +
      '    <select id="' + esc(idPrefix) + '-role" name="contributor_role" class="claire-select">' +
      '      <option value="member" selected>' + esc(t("kb.dlg.contrib_role_member")) + "</option>" +
      '      <option value="collaborator">' + esc(t("kb.dlg.contrib_role_collaborator")) + "</option>" +
      "    </select>" +
      "  </div>" +
      '  <div class="claire-field">' +
      '    <span class="claire-field-label">' + esc(t("kb.dlg.contrib_copy_label")) + "</span>" +
      '    <p class="claire-hint">' + esc(t("kb.dlg.contrib_copy_hint")) + "</p>" +
      '    <div data-copy-kb-list><p class="claire-hint">' + esc(t("kb.ui.loading")) + "</p></div>" +
      "  </div>" +
      "</div>";

    var searchInput = containerEl.querySelector("#" + idPrefix + "-search");
    var listbox = containerEl.querySelector("#" + idPrefix + "-listbox");
    var chipsEl = containerEl.querySelector("[data-contrib-chips]");
    var countEl = containerEl.querySelector("[data-contrib-count]");
    var roleSel = containerEl.querySelector("#" + idPrefix + "-role");
    var copyListEl = containerEl.querySelector("[data-copy-kb-list]");

    function updateCount() {
      var total = selectedAccounts.length + Object.keys(selectedKbs).length;
      if (countEl) {
        countEl.textContent = t("kb.dlg.contrib_queued_count", { count: total });
      }
    }

    function renderChips() {
      updateCount();
      if (!selectedAccounts.length) {
        chipsEl.replaceChildren();
        return;
      }
      chipsEl.innerHTML = selectedAccounts.map(function (acc, idx) {
        var label = acc.display_name || acc.username || acc.account;
        var handle = acc.username ? " @" + acc.username : "";
        return '<li class="claire-tag" data-contrib-account="' + esc(acc.account) + '">' +
          "<strong>" + esc(label) + "</strong>" +
          (handle ? ' <span class="claire-hint">' + esc(handle) + "</span>" : "") +
          ' <button type="button" class="console-seed-chip-remove" data-contrib-rm="' + idx + '" aria-label="' + esc(t("kb.dlg.contrib_remove", { name: label })) + '">✕</button>' +
          "</li>";
      }).join("");
    }

    function closeList() {
      listbox.hidden = true;
      searchInput.setAttribute("aria-expanded", "false");
      searchInput.setAttribute("aria-activedescendant", "");
      activeIdx = -1;
    }

    function renderListbox() {
      if (!searchResults.length) {
        listbox.innerHTML = '<li class="console-picker-option" aria-disabled="true">' + esc(t("kb.dlg.contrib_search_empty")) + "</li>";
        activeIdx = -1;
        searchInput.setAttribute("aria-activedescendant", "");
        return;
      }
      listbox.innerHTML = searchResults.map(function (acc, idx) {
        var selected = idx === activeIdx;
        var label = acc.display_name || acc.username || acc.account;
        var meta = (acc.username ? "@" + acc.username + " · " : "") + acc.account;
        return '<li id="' + esc(idPrefix) + '-opt-' + idx + '" class="console-picker-option" role="option" data-contrib-opt="' + idx + '" aria-selected="' + (selected ? "true" : "false") + '">' +
          "<strong>" + esc(label) + '</strong> <span class="claire-hint">' + esc(meta) + "</span></li>";
      }).join("");
      searchInput.setAttribute("aria-activedescendant", activeIdx >= 0 ? (idPrefix + "-opt-" + activeIdx) : "");
    }

    function pickOption(idx) {
      var item = searchResults[idx];
      if (!item) return;
      if (!selectedAccounts.some(function (x) { return String(x.account) === String(item.account); })) {
        selectedAccounts.push(item);
        renderChips();
      }
      searchInput.value = "";
      closeList();
    }

    function runSearch(q) {
      var seq = ++reqSeq;
      ui().request("/api/accounts/search?q=" + encodeURIComponent(String(q || "").trim()) + "&limit=20").then(function (res) {
        if (seq !== reqSeq) return;
        searchResults = (res.ok && res.data && Array.isArray(res.data.items)) ? res.data.items : [];
        activeIdx = searchResults.length ? 0 : -1;
        renderListbox();
        listbox.hidden = false;
        searchInput.setAttribute("aria-expanded", "true");
      });
    }

    searchInput.addEventListener("focus", function () {
      runSearch(searchInput.value.trim());
    });
    searchInput.addEventListener("input", function () {
      if (timer) clearTimeout(timer);
      timer = setTimeout(function () { runSearch(searchInput.value.trim()); }, 160);
    });
    searchInput.addEventListener("keydown", function (ev) {
      if (ev.isComposing || ev.keyCode === 229) return;
      if (ev.key === "ArrowDown" && searchResults.length) {
        ev.preventDefault();
        activeIdx = activeIdx < searchResults.length - 1 ? activeIdx + 1 : 0;
        renderListbox();
      } else if (ev.key === "ArrowUp" && searchResults.length) {
        ev.preventDefault();
        activeIdx = activeIdx > 0 ? activeIdx - 1 : searchResults.length - 1;
        renderListbox();
      } else if (ev.key === "Escape") {
        closeList();
      } else if (ev.key === "Enter") {
        if (!listbox.hidden && activeIdx >= 0 && searchResults[activeIdx]) {
          ev.preventDefault();
          pickOption(activeIdx);
        }
      }
    });
    listbox.addEventListener("mousedown", function (ev) {
      var opt = ev.target && ev.target.closest ? ev.target.closest("[data-contrib-opt]") : null;
      if (!opt) return;
      ev.preventDefault();
      pickOption(Number(opt.getAttribute("data-contrib-opt")));
    });
    chipsEl.addEventListener("click", function (ev) {
      var rm = ev.target && ev.target.closest ? ev.target.closest("[data-contrib-rm]") : null;
      if (!rm) return;
      var idx = Number(rm.getAttribute("data-contrib-rm"));
      if (idx >= 0 && idx < selectedAccounts.length) {
        selectedAccounts.splice(idx, 1);
        renderChips();
      }
    });
    searchInput.addEventListener("blur", function () {
      setTimeout(closeList, 150);
    });

    ui().request("/kb").then(function (res) {
      var items = ((res.ok && res.data && res.data.knowledge_bases) || []).filter(function (k) {
        return !k.is_personal && String(k.number) !== String(o.excludeKbNumber || "");
      });
      if (!items.length) {
        copyListEl.innerHTML = '<p class="claire-hint">' + esc(t("kb.dlg.contrib_copy_none")) + "</p>";
        return;
      }
      copyListEl.innerHTML = '<div class="claire-panel-inner" style="max-height:140px;overflow:auto">' + items.map(function (kb) {
        return '<label class="claire-srow" style="justify-content:flex-start;gap:8px">' +
          '<input type="checkbox" data-copy-kb="' + esc(kb.number) + '"/>' +
          '<span class="claire-srow-info"><strong>' + esc(kb.label || kb.number) + '</strong> <code class="pref-mono">' + esc(kb.number) + "</code></span>" +
          "</label>";
      }).join("") + "</div>";
      copyListEl.addEventListener("change", function (ev) {
        var cb = ev.target && ev.target.closest ? ev.target.closest("[data-copy-kb]") : null;
        if (!cb) return;
        var num = cb.getAttribute("data-copy-kb");
        if (cb.checked) selectedKbs[num] = true;
        else delete selectedKbs[num];
        updateCount();
      });
    });

    renderChips();
    return {
      getContributorAccounts: function () { return selectedAccounts.map(function (x) { return String(x.account); }); },
      getCopyKbNumbers: function () { return Object.keys(selectedKbs); },
      getRole: function () { return roleSel ? roleSel.value : "member"; }
    };
  }

  // POST /kb: label, knowledge_type (required), description, seed_entities (at most 20), contributor_accounts, copy_members_from_kbs, contributor_role, scribe_federation, scribe_note_visibility, scribe_federation_scope.
  function openCreateKbDialog(opts) {
    var box = document.createElement("form");
    box.className = "claire-panel-inner";
    box.noValidate = true;
    var defaultKnowledgeType = (opts && opts.defaultKnowledgeType) === "fictional" ? "fictional" : "real";
    box.innerHTML =
      '<div id="claire-similar-kbs" class="claire-panel-inner"><p class="claire-hint">' + esc(t("kb.dlg.loading_similar")) + "</p></div>" +
      '<div class="claire-field">' +
      '  <label class="claire-field-label" for="newkb-label">' + esc(t("kb.dlg.field_name")) + "</label>" +
      '  <input id="newkb-label" name="label" class="claire-input" required maxlength="80" data-validate data-error-id="newkb-label-err" aria-invalid="false"/>' +
      '  <span id="newkb-label-err" class="claire-error" hidden></span>' +
      "</div>" +
      '<fieldset class="claire-field" style="border:0;padding:0;margin:0"><legend class="claire-field-label">' + esc(t("kb.knowledge_type.label")) + "</legend>" +
      '  <div class="claire-chips">' +
      '    <label class="claire-chip"><input type="radio" name="knowledge_type" value="real"' + (defaultKnowledgeType === "real" ? " checked" : "") + "/><span>" + esc(t("kb.knowledge_type.real")) + "</span></label>" +
      '    <label class="claire-chip"><input type="radio" name="knowledge_type" value="fictional"' + (defaultKnowledgeType === "fictional" ? " checked" : "") + "/><span>" + esc(t("kb.knowledge_type.fictional")) + "</span></label>" +
      "  </div>" +
      "</fieldset>" +
      '<div class="claire-field">' +
      '  <label class="claire-field-label" for="newkb-desc">' + esc(t("kb.dlg.field_desc")) + "</label>" +
      '  <textarea id="newkb-desc" name="description" class="claire-textarea" maxlength="400"></textarea>' +
      "</div>" +
      '<div id="newkb-seeds-host"></div>' +
      '<div id="newkb-contrib-host"></div>' +
      '<div class="claire-panel-inner" id="newkb-scribe-section">' +
      '  <div class="pref-row">' +
      '    <div class="pref-row-label">' +
      '      <label for="newkb-scribe-switch"><strong>' + esc(t("kb.dlg.scribe_enable")) + "</strong></label>" +
      '      <span>' + esc(t("kb.dlg.scribe_enable_desc")) + "</span>" +
      "    </div>" +
      '    <input id="newkb-scribe-switch" name="scribe_federation" type="checkbox" switch/>' +
      "  </div>" +
      '  <div id="newkb-scribe-options" class="claire-panel-inner" hidden>' +
      '    <div class="claire-field">' +
      '      <label class="claire-field-label" for="newkb-scribe-vis">' + esc(t("kb.dlg.scribe_vis_label")) + "</label>" +
      '      <select id="newkb-scribe-vis" name="scribe_note_visibility" class="claire-select">' +
      '        <option value="">' + esc(t("kb.dlg.scribe_vis_unset")) + "</option>" +
      '        <option value="public">' + esc(t("kb.dlg.scribe_vis_public")) + "</option>" +
      '        <option value="unlisted">' + esc(t("kb.dlg.scribe_vis_unlisted")) + "</option>" +
      '        <option value="followers">' + esc(t("kb.dlg.scribe_vis_followers")) + "</option>" +
      '        <option value="kb">' + esc(t("kb.dlg.scribe_vis_kb")) + "</option>" +
      "      </select>" +
      "    </div>" +
      '    <div class="claire-field">' +
      '      <label class="claire-field-label" for="newkb-scribe-scope">' + esc(t("kb.dlg.scribe_scope_label")) + "</label>" +
      '      <select id="newkb-scribe-scope" name="scribe_federation_scope" class="claire-select">' +
      '        <option value="local_only" selected>' + esc(t("kb.dlg.scribe_scope_local_only")) + "</option>" +
      '        <option value="external_allowed">' + esc(t("kb.dlg.scribe_scope_external_allowed")) + "</option>" +
      "      </select>" +
      "    </div>" +
      '    <div class="claire-note warn"><span>' + esc(t("kb.dlg.scribe_warn")) + "</span></div>" +
      "  </div>" +
      "</div>" +
      '<div id="newkb-form-err" class="claire-note warn" hidden></div>';

    var seedPicker = null;
    var contribPicker = null;
    return ui().openDialog({
      title: t("kb.dlg.create_title"),
      icon: "plus",
      bodyEl: box,
      submitLabel: t("kb.dlg.create_title"),
      onOpen: function (_dlg, _b, submitBtn) {
        // KNOWLEDGE_FEDERATION_DESIGN.md Section 8.3 rule 4: the shared knowledge bases of this server and of other servers near the subject, before the account makes a new one. GET /api/kb/similar gives "knowledge_bases" (remote, server, number, label, knowledge_type, url, score) and "matched" (false: the account typed no text, and the list has the knowledge bases of the type).
        var similarSeq = 0;
        var similarTimer = null;
        function loadExisting() {
          var knowledgeType = (box.querySelector('input[name="knowledge_type"]:checked') || {}).value || defaultKnowledgeType;
          var query = "knowledge_type=" + encodeURIComponent(knowledgeType) + "&label=" + encodeURIComponent(box.querySelector("#newkb-label").value.trim().slice(0, 200));
          var pickedSeeds = seedPicker ? seedPicker.getItems() : [];
          pickedSeeds.slice(0, 20).forEach(function (seed) {
            if (seed && seed.name) query += "&seed=" + encodeURIComponent(String(seed.name).slice(0, 200));
          });
          var seq = ++similarSeq;
          ui().request("/api/kb/similar?" + query).then(function (res) {
            if (seq !== similarSeq) return;
            var host = box.querySelector("#claire-similar-kbs");
            var items = (res.ok && res.data && res.data.knowledge_bases) || [];
            if (!items.length) {
              host.innerHTML = '<p class="claire-hint">' + esc(t(res.ok && res.data && res.data.matched ? "kb.dlg.similar_no_match" : "kb.dlg.similar_none")) + "</p>";
              return;
            }
            host.innerHTML = '<div class="claire-note"><span>' + esc(t(res.data.matched ? "kb.dlg.similar_matched" : "kb.dlg.similar_exists")) + "</span></div>" +
              '<div class="claire-tags">' + items.map(function (it) {
                var cls = "claire-tag " + (it.knowledge_type === "fictional" ? "fic" : "acc");
                if (it.remote && !ui().webUrl(it.url)) return '<span class="' + cls + '" data-similar-remote="' + esc(it.server) + '">' + esc(it.label) + " · " + esc(it.server) + "</span>";
                if (it.remote) return '<a class="' + cls + '" data-similar-remote="' + esc(it.server) + '" href="' + esc(ui().webUrl(it.url)) + '" target="_blank" rel="noopener noreferrer">' + esc(it.label) + " · " + esc(it.server) + "</a>";
                return '<a class="' + cls + '" href="/kb/' + esc(it.number) + '/">' + esc(it.label) + "</a>";
              }).join("") + "</div>";
          });
        }
        function loadExistingSoon() {
          if (similarTimer) clearTimeout(similarTimer);
          similarTimer = setTimeout(loadExisting, 300);
        }
        seedPicker = mountSeedPicker(box.querySelector("#newkb-seeds-host"), {
          idPrefix: "newkb-seeds",
          label: t("kb.dlg.field_seeds"),
          hint: t("kb.dlg.seed_picker_hint"),
          placeholder: t("kb.dlg.seed_picker_placeholder"),
          maxItems: 20,
          initialItems: [],
          fetchOptions: function (q) {
            return ui().request("/api/seed-entities/search?scope=shared&q=" + encodeURIComponent(String(q || "").trim()) + "&limit=25").then(function (res) {
              return (res.ok && res.data && Array.isArray(res.data.entities)) ? res.data.entities : [];
            });
          },
          formatOptionBadge: function (item) {
            return item && item.source ? t("kb.dlg.seed_source." + item.source) : "";
          },
          formatChipMeta: function (item) {
            return item && Array.isArray(item.aliases) && item.aliases.length ? t("kb.dlg.seed_aliases_meta", { aliases: item.aliases.slice(0, 3).join(", ") }) : "";
          },
          onChange: function () {
            loadExistingSoon();
          },
          labels: seedPickerLabels()
        });
        contribPicker = mountContributorPicker(box.querySelector("#newkb-contrib-host"), { idPrefix: "newkb-contrib" });
        var scribeSwitch = box.querySelector("#newkb-scribe-switch");
        var scribeOpts = box.querySelector("#newkb-scribe-options");
        if (scribeSwitch && scribeOpts) {
          scribeSwitch.addEventListener("change", function () {
            scribeOpts.hidden = !scribeSwitch.checked;
          });
        }
        loadExisting();
        box.querySelectorAll('input[name="knowledge_type"]').forEach(function (input) { input.addEventListener("change", loadExisting); });
        box.querySelector("#newkb-label").addEventListener("input", loadExistingSoon);
        box.addEventListener("submit", function (ev) {
          ev.preventDefault();
          if (submitBtn) submitBtn.click();
        });
      },
      onSubmit: function (_dlg, _b, submitBtn) {
        var labelEl = box.querySelector("#newkb-label");
        if (!box.reportValidity()) return false;
        var seeds = (seedPicker ? seedPicker.getItems() : []).map(function (s) { return { type: s.type, name: s.name }; });
        if (seeds.length > 20) return false;
        if (submitBtn) submitBtn.disabled = true;
        var payload = {
          label: labelEl.value.trim(),
          knowledge_type: (box.querySelector('input[name="knowledge_type"]:checked') || {}).value,
          description: box.querySelector("#newkb-desc").value.trim()
        };
        if (seeds.length) payload.seed_entities = seeds;
        if (contribPicker) {
          var accounts = contribPicker.getContributorAccounts();
          var copyKbs = contribPicker.getCopyKbNumbers();
          if (accounts.length) payload.contributor_accounts = accounts;
          if (copyKbs.length) payload.copy_members_from_kbs = copyKbs;
          if (accounts.length || copyKbs.length) payload.contributor_role = contribPicker.getRole();
        }
        var scribeSwitch = box.querySelector("#newkb-scribe-switch");
        if (scribeSwitch && scribeSwitch.checked) {
          payload.scribe_federation = true;
          var visEl = box.querySelector("#newkb-scribe-vis");
          var scopeEl = box.querySelector("#newkb-scribe-scope");
          if (visEl && visEl.value) payload.scribe_note_visibility = visEl.value;
          if (scopeEl && scopeEl.value) payload.scribe_federation_scope = scopeEl.value;
        }
        return ui().request("/kb", { method: "POST", body: payload }).then(function (res) {
          var errBox = box.querySelector("#newkb-form-err");
          if (!res.ok || !res.data || !res.data.knowledge_base) {
            if (submitBtn) submitBtn.disabled = false;
            errBox.textContent = errText(res);
            errBox.hidden = false;
            return false;
          }
          ui().toast(t("kb.dlg.create_done"), "ok");
          if (opts && opts.onCreated) opts.onCreated(res.data.knowledge_base);
          return true;
        });
      }
    });
  }

  function reasonSelectHtml(id) {
    return '<div class="claire-field"><label class="claire-field-label" for="' + id + '">' + esc(t("kb.dlg.remove_reason")) + "</label>" +
      '<select id="' + id + '" name="reason" class="claire-select" required>' +
      REASON_CODES.map(function (code) { return '<option value="' + code + '">' + esc(t("kb.reason." + code)) + "</option>"; }).join("") +
      "</select></div>";
  }

  // POST /kb/{number}/contributions/{contribution}/remove with a reason code (design Section 9.6): the copy is purged and a tombstone stays.
  function openRemoveContributionDialog(opts) {
    var box = document.createElement("form");
    box.className = "claire-panel-inner";
    box.innerHTML = '<div class="claire-note danger"><span>' + esc(t("kb.dlg.remove_warn")) + "</span></div>" + reasonSelectHtml("rm-reason") + '<div id="rm-err" class="claire-note warn" hidden></div>';

    return ui().openDialog({
      title: t("kb.dlg.remove_title"),
      icon: "trash",
      danger: true,
      bodyEl: box,
      submitLabel: t("kb.dlg.remove_submit"),
      onSubmit: function (_dlg, _b, submitBtn) {
        if (submitBtn) submitBtn.disabled = true;
        return ui().request("/kb/" + encodeURIComponent(opts.kbNumber) + "/contributions/" + encodeURIComponent(opts.contribNumber) + "/remove", {
          method: "POST",
          body: { reason: box.querySelector("#rm-reason").value }
        }).then(function (res) {
          if (!res.ok) {
            if (submitBtn) submitBtn.disabled = false;
            var errEl = box.querySelector("#rm-err");
            errEl.textContent = errText(res);
            errEl.hidden = false;
            return false;
          }
          ui().toast(t("kb.dlg.remove_done"), "ok");
          if (opts && opts.onRemoved) opts.onRemoved(res.data);
          return true;
        });
      }
    });
  }

  // PATCH /kb/{number}/contributions/{contribution} with {"action": "reject", "reason": "<code>"}: a reject needs a reason code (design Section 9.4).
  function openRejectContributionDialog(opts) {
    var box = document.createElement("form");
    box.className = "claire-panel-inner";
    box.innerHTML = reasonSelectHtml("rj-reason") + '<div id="rj-err" class="claire-note warn" hidden></div>';

    return ui().openDialog({
      title: t("kb.dlg.reject_title"),
      icon: "block",
      danger: true,
      bodyEl: box,
      submitLabel: t("kb.dlg.reject_submit"),
      onSubmit: function (_dlg, _b, submitBtn) {
        if (submitBtn) submitBtn.disabled = true;
        return ui().request("/kb/" + encodeURIComponent(opts.kbNumber) + "/contributions/" + encodeURIComponent(opts.contribNumber), {
          method: "PATCH",
          body: { action: "reject", reason: box.querySelector("#rj-reason").value }
        }).then(function (res) {
          if (!res.ok) {
            if (submitBtn) submitBtn.disabled = false;
            var errEl = box.querySelector("#rj-err");
            errEl.textContent = errText(res);
            errEl.hidden = false;
            return false;
          }
          if (opts && opts.onRejected) opts.onRejected(res.data);
          return true;
        });
      }
    });
  }

  // POST /api/admin/themes/{number}/merge with {"into": "<number>"} (design Section 8.3). The two themes have one knowledge type.
  function openMergeThemeDialog(opts) {
    var src = (opts && opts.sourceTheme) || {};
    var sameType = ((opts && opts.themes) || []).filter(function (th) {
      return String(th.number) !== String(src.number) && th.knowledge_type === src.knowledge_type && th.state !== "merged";
    });
    var box = document.createElement("form");
    box.className = "claire-panel-inner";
    if (!sameType.length) {
      box.innerHTML = '<div class="claire-note warn">' + esc(t("kb.dlg.merge_none")) + "</div>";
    } else {
      box.innerHTML =
        '<div class="claire-note warn">' + esc(t("kb.dlg.merge_warn", { label: src.label || src.number })) + "</div>" +
        '<div class="claire-field"><label class="claire-field-label" for="merge-into">' + esc(t("kb.dlg.merge_target")) + "</label>" +
        '<select id="merge-into" class="claire-select" required>' +
        sameType.map(function (th) { return '<option value="' + esc(th.number) + '">' + esc(th.label) + " (" + esc(th.number) + ")</option>"; }).join("") +
        "</select></div>" +
        '<div id="merge-err" class="claire-note warn" hidden></div>';
    }
    return ui().openDialog({
      title: t("kb.dlg.merge_title"),
      icon: "merge",
      danger: true,
      bodyEl: box,
      submitLabel: sameType.length ? t("kb.dlg.merge_submit") : null,
      onSubmit: function (_dlg, _b, submitBtn) {
        if (!sameType.length) return true;
        if (submitBtn) submitBtn.disabled = true;
        return ui().request("/api/admin/themes/" + encodeURIComponent(src.number) + "/merge", {
          method: "POST",
          body: { into: box.querySelector("#merge-into").value }
        }).then(function (res) {
          if (!res.ok) {
            if (submitBtn) submitBtn.disabled = false;
            var errEl = box.querySelector("#merge-err");
            errEl.textContent = errText(res);
            errEl.hidden = false;
            return false;
          }
          ui().toast(t("kb.dlg.merge_done"), "ok");
          if (opts && opts.onMerged) opts.onMerged(res.data);
          return true;
        });
      }
    });
  }

  // DELETE /kb/{number}/ (the admin, with a recent sign-in): the first request gives the plan only; "?apply=true" deletes (design Section 10.1). The request helper opens the re-authentication dialog for 401 "reauth_required" and sends the request again.
  function openDeleteKbDialog(opts) {
    var kbNumber = opts && opts.kbNumber;
    var box = document.createElement("div");
    box.className = "claire-panel-inner";
    box.innerHTML = '<p class="claire-hint">' + esc(t("kb.dlg.delete_dry_loading")) + "</p>";
    var canApply = false;

    return ui().openDialog({
      title: t("kb.dlg.delete_title", { label: (opts && opts.kbLabel) || kbNumber }),
      icon: "trash",
      danger: true,
      bodyEl: box,
      submitLabel: t("kb.dlg.delete_apply"),
      onOpen: function (_dlg, _b, submitBtn) {
        if (submitBtn) submitBtn.disabled = true;
        ui().request("/kb/" + encodeURIComponent(kbNumber) + "/", { method: "DELETE" }).then(function (res) {
          if (!res.ok || !res.data || !res.data.would_delete) {
            box.innerHTML = '<div class="claire-note warn">' + esc(errText(res)) + "</div>";
            return;
          }
          canApply = true;
          if (submitBtn) submitBtn.disabled = false;
          var wd = res.data.would_delete;
          box.innerHTML =
            '<div class="claire-note danger"><span>' + esc(t("kb.dlg.delete_impact")) + "</span></div>" +
            '<div class="claire-kpis">' +
            '<div class="claire-kpi"><strong>' + esc(wd.documents || 0) + "</strong><span>" + esc(t("kb.dlg.col_docs")) + "</span></div>" +
            '<div class="claire-kpi"><strong>' + esc(wd.entities || 0) + "</strong><span>" + esc(t("kb.dlg.col_entities")) + "</span></div>" +
            '<div class="claire-kpi"><strong>' + esc(wd.relations || 0) + "</strong><span>" + esc(t("kb.dlg.col_relations")) + "</span></div>" +
            '<div class="claire-kpi"><strong>' + esc(wd.members || 0) + "</strong><span>" + esc(t("kb.dlg.col_members")) + "</span></div>" +
            '<div class="claire-kpi"><strong>' + esc(wd.contributions || 0) + "</strong><span>" + esc(t("kb.dlg.col_contributions")) + "</span></div>" +
            "</div>";
        });
      },
      onSubmit: function (_dlg, _b, submitBtn) {
        if (!canApply) return false;
        if (submitBtn) submitBtn.disabled = true;
        return ui().request("/kb/" + encodeURIComponent(kbNumber) + "/?apply=true", { method: "DELETE" }).then(function (res) {
          if (!res.ok) {
            if (submitBtn) submitBtn.disabled = false;
            ui().toast(errText(res), "danger");
            return false;
          }
          ui().toast(t("kb.dlg.delete_done"), "ok");
          if (opts && opts.onDeleted) opts.onDeleted(res.data);
          return true;
        });
      }
    });
  }

  // PATCH /kb/{number}/ with "knowledge_type" (the capability "settings": a moderator or the admin), or POST /api/admin/kb/{number}/worldview-override for an admin fictional -> real override.
  function openKnowledgeTypeDialog(opts) {
    var kbNumber = opts && opts.kbNumber;
    var current = (opts && opts.current) === "fictional" ? "fictional" : "real";
    var isAdmin = !!(opts && opts.isAdmin);
    var box = document.createElement("div");
    box.className = "claire-panel-inner";
    var html =
      '<fieldset class="claire-field" style="border:0;padding:0;margin:0"><legend class="claire-field-label">' + esc(t("kb.knowledge_type.label")) + "</legend>" +
      '  <div class="claire-chips">' +
      '    <label class="claire-chip"><input type="radio" name="kb_type_change" value="real"' + (current === "real" ? " checked" : "") + "/><span>" + esc(t("kb.knowledge_type.real")) + "</span></label>" +
      '    <label class="claire-chip"><input type="radio" name="kb_type_change" value="fictional"' + (current === "fictional" ? " checked" : "") + "/><span>" + esc(t("kb.knowledge_type.fictional")) + "</span></label>" +
      "  </div>" +
      "</fieldset>" +
      '<div class="claire-note warn"><span>' + esc(t("kb.knowledge_type.change_effect")) + "</span></div>";
    if (isAdmin && current === "fictional") {
      html +=
        '<div id="kb-type-override-wrap" hidden>' +
        '  <div class="claire-note warn"><span>' + esc(t("kb.knowledge_type.override_warn")) + "</span></div>" +
        '  <div class="claire-field"><label class="claire-field-label" for="kb-type-reason">' + esc(t("kb.knowledge_type.override_reason")) + '</label><textarea id="kb-type-reason" class="claire-textarea" maxlength="500" rows="3"></textarea></div>' +
        "</div>";
    }
    html += '<div id="kb-type-err" class="claire-note danger" role="alert" hidden></div>';
    box.innerHTML = html;

    var overrideWrap = box.querySelector("#kb-type-override-wrap");
    var reasonEl = box.querySelector("#kb-type-reason");
    var errEl = box.querySelector("#kb-type-err");

    function chosen() {
      var inp = box.querySelector('input[name="kb_type_change"]:checked');
      return inp ? inp.value : current;
    }

    function showErr(msg) {
      if (!errEl) return;
      errEl.textContent = msg || "";
      errEl.hidden = !msg;
    }

    function syncState(submitBtn) {
      var val = chosen();
      var isAdminOverride = isAdmin && current === "fictional" && val === "real";
      if (overrideWrap) overrideWrap.hidden = !isAdminOverride;
      if (reasonEl) reasonEl.required = isAdminOverride;
      if (submitBtn) submitBtn.disabled = val === current || (isAdminOverride && !(reasonEl && reasonEl.value.trim()));
    }

    return ui().openDialog({
      title: t("kb.knowledge_type.change_title", { label: (opts && opts.kbLabel) || kbNumber }),
      icon: "edit",
      bodyEl: box,
      submitLabel: t("kb.knowledge_type.change_apply"),
      onOpen: function (_dlg, _b, submitBtn) {
        syncState(submitBtn);
        box.addEventListener("change", function () { showErr(""); syncState(submitBtn); });
        if (reasonEl) reasonEl.addEventListener("input", function () { showErr(""); syncState(submitBtn); });
      },
      onSubmit: function (_dlg, _b, submitBtn) {
        showErr("");
        var value = chosen();
        if (value === current) return false;
        var isAdminOverride = isAdmin && current === "fictional" && value === "real";
        var url = "/kb/" + encodeURIComponent(kbNumber) + "/";
        var reqOpts = { method: "PATCH", body: { knowledge_type: value } };
        if (isAdminOverride) {
          var reason = reasonEl ? reasonEl.value.trim() : "";
          if (!reason || reason.length > 500) {
            showErr(errText({ error: "reason_required" }));
            return false;
          }
          url = "/api/admin/kb/" + encodeURIComponent(kbNumber) + "/worldview-override";
          reqOpts = { method: "POST", body: { target_worldview: "real", reason: reason } };
        }
        if (submitBtn) submitBtn.disabled = true;
        return ui().request(url, reqOpts).then(function (res) {
          if (!res.ok) {
            if (submitBtn) submitBtn.disabled = false;
            var msg = errText(res);
            showErr(msg);
            ui().toast(msg, "danger");
            return false;
          }
          ui().toast(t("kb.knowledge_type.change_done"), "ok");
          if (opts && opts.onChanged) opts.onChanged((res.data && res.data.knowledge_base) || null);
          return true;
        });
      }
    });
  }

  // The membership of the requester in a shared knowledge base. ``kb`` is the item of GET /kb or of GET /kb/{number}/ (JSON): "membership_state" is "active", "pending", "banned", or null; "role" is the role of an active membership.
  function membershipOf(kb) {
    var state = (kb && kb.membership_state) || (kb && kb.role ? "active" : "");
    return { state: state, role: state === "active" ? ((kb && kb.role) || "member") : "" };
  }

  // The actions of a signed-in account on one shared knowledge base: join and leave (design Section 10.2), direct contribution (Section 9.1), and the link to the review page. The public page of the knowledge base and the workspace use the same buttons. ``opts.isAdmin``: the requester is the admin.
  function kbActionsHtml(kb, opts) {
    var membership = membershipOf(kb);
    var archived = kb.state === "archived";
    var small = opts && opts.small ? " claire-btn-sm" : "";
    var h = "";
    if (membership.role) {
      if (!archived) h += '<button type="button" class="claire-btn pri' + small + '" data-kb-act="direct">' + ui().icon("merge") + " " + esc(t("kb.pub.kb_direct_contribute")) + "</button>";
      h += '<button type="button" class="claire-btn sec' + small + '" data-kb-act="leave">' + esc(t("kb.pub.kb_leave")) + "</button>";
    } else if (membership.state === "pending") {
      h += '<button type="button" class="claire-btn sec' + small + '" data-kb-act="leave">' + esc(t("kb.pub.kb_withdraw_join")) + "</button>";
    } else if (!archived && membership.state !== "banned") {
      h += '<button type="button" class="claire-btn pri' + small + '" data-kb-act="join">' + esc(t(kb.join_policy === "open" ? "kb.pub.kb_join" : "kb.pub.kb_join_request")) + "</button>";
    }
    if ((opts && opts.isAdmin) || membership.role === "moderator" || membership.role === "collaborator") h += '<a class="claire-btn sec' + small + '" href="' + esc("/syndication?stage=contribute&tab=kb_manage&kb=" + encodeURIComponent(kb.number)) + '">' + esc(t("kb.pub.kb_review_manage")) + "</a>";
    return h;
  }

  // The notice of a join request that waits, or of a ban. Without one of them: no text.
  function kbMembershipNoteHtml(kb) {
    var state = membershipOf(kb).state;
    if (state === "pending") return '<div class="claire-note ok"><span>' + esc(t("kb.pub.kb_join_pending")) + "</span></div>";
    if (state === "banned") return '<div class="claire-note danger"><span>' + esc(t("kb.pub.kb_banned")) + "</span></div>";
    return "";
  }

  // The handlers of the buttons of ``kbActionsHtml`` in ``host``. ``opts.homeHref`` is the path of the personal knowledge base of the requester; ``opts.onChanged`` runs after a membership change or a contribution.
  function bindKbActions(host, kb, opts) {
    opts = opts || {};
    var membershipUrl = "/kb/" + encodeURIComponent(kb.number) + "/membership";
    function changed() { if (opts.onChanged) opts.onChanged(); }
    host.querySelectorAll("[data-kb-act]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var act = btn.getAttribute("data-kb-act");
        if (act === "join" || act === "leave") {
          btn.disabled = true;
          // POST /kb/{number}/membership: the join policy "open" gives an active membership, "approval" a pending one. DELETE: leave, or withdraw the join request.
          ui().request(membershipUrl, act === "join" ? { method: "POST", body: {} } : { method: "DELETE" }).then(function (res) {
            btn.disabled = false;
            if (!res.ok) { ui().toast(errText(res), "danger"); return; }
            changed();
          });
        } else if (act === "direct") {
          openNoThemePicker({ kbNumber: kb.number, knowledgeType: kb.knowledge_type, homeHref: opts.homeHref, onSubmitted: changed });
        }
      });
    });
  }

  root.ClaireKbDialogs = {
    REASON_CODES: REASON_CODES,
    knowledgeTypeTag: knowledgeTypeTag,
    contributionPreview: contributionPreview,
    stateLabel: stateLabel,
    membershipOf: membershipOf,
    kbActionsHtml: kbActionsHtml,
    kbMembershipNoteHtml: kbMembershipNoteHtml,
    bindKbActions: bindKbActions,
    mountContributorPicker: mountContributorPicker,
    openNoThemePicker: openNoThemePicker,
    openContribPreview: openContribPreview,
    openCreateKbDialog: openCreateKbDialog,
    openRemoveContributionDialog: openRemoveContributionDialog,
    openRejectContributionDialog: openRejectContributionDialog,
    openMergeThemeDialog: openMergeThemeDialog,
    openDeleteKbDialog: openDeleteKbDialog,
    openKnowledgeTypeDialog: openKnowledgeTypeDialog
  };
})(window);

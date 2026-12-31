/* Shared KB Case Collaboration & Scribe ActivityPub Timeline UI component. */
(function (root) {
  "use strict";

  function ui() { return root.ClaireUi; }
  function t(key, params) { return ui().t(key, params); }
  function esc(v) { return ui().esc(v); }

  function kbPath(kbNumber, sub) {
    return "/kb/" + encodeURIComponent(String(kbNumber)) + "/" + (sub || "");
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
    var o = opts || {};
    var kbNumber = String(o.kbNumber || "");
    if (!kbNumber) {
      host.replaceChildren();
      return null;
    }

    var wrapCard = Boolean(o.wrapCard);
    var state = {
      kb: o.kb || null,
      cases: [],
      selectedCaseId: o.caseId || null,
      selectedCaseDetail: null,
      agents: [],
      selectedAgentId: "",
      permissions: null,
      entries: [],
      replyToNumber: null,
      attachedMedia: [],
      digestOpen: false,
      digest: null,
      loading: false
    };

    function currentScribeState() {
      if (state.permissions && state.permissions.scribe_state) return state.permissions.scribe_state;
      return (state.kb && state.kb.scribe_federation_state) || "disabled";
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
        (state.selectedCaseId ? '<button type="button" class="pref-btn pref-btn-sm claire-btn claire-btn-sm" id="scribe-digest-btn">' + ui().icon("spark") + " " + esc(t("scribe.digest_btn")) + "</button>" : "") +
        (canMedia ? '<button type="button" class="pref-btn pref-btn-sm claire-btn claire-btn-sm" id="scribe-media-btn">' + ui().icon("chart") + " " + esc(t("scribe.media_btn")) + "</button>" : "") +
        (canTerminate ? '<button type="button" class="pref-btn pref-btn-danger pref-btn-sm claire-btn danger claire-btn-sm" id="scribe-terminate-btn">' + ui().icon("archive") + " " + esc(t("console.js.kb.scribe_terminate_btn")) + "</button>" : "") +
        "      </div>" +
        "    </div>" +
        bannerHtml +
        permissionsStripHtml() +
        digestHtml() +
        '    <div class="scribe-stream" id="scribe-timeline-stream">' + entriesHtml(scribeState) + "</div>" +
        '    <form class="scribe-composer" id="scribe-composer-form">' +
        '      <div class="scribe-composer-bar">' +
        '        <div class="console-actions claire-actions">' +
        '          <label for="scribe-agent-select" class="claire-hint">' + esc(t("scribe.agent_select")) + "</label>" +
        '          <select id="scribe-agent-select" class="pref-select claire-select" style="width:auto;min-width:14rem"' + (activeAgents.length ? "" : " disabled") + ">" + agentOptionsHtml + "</select>" +
        '          <select id="scribe-entry-kind" class="pref-select claire-select" style="width:auto">' +
        '            <option value="feedback">' + esc(t("scribe.entry_kind.feedback")) + "</option>" +
        '            <option value="note">' + esc(t("scribe.entry_kind.note")) + "</option>" +
        '            <option value="synthesis">' + esc(t("scribe.entry_kind.synthesis")) + "</option>" +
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
      ui().enhance(host);
      bindEvents();
    }

    function bindEvents() {
      var newCaseBtn = host.querySelector("#scribe-new-case-btn");
      if (newCaseBtn) newCaseBtn.addEventListener("click", openCreateCaseDialog);

      var linkItemBtn = host.querySelector("#scribe-link-item-btn");
      if (linkItemBtn) linkItemBtn.addEventListener("click", openLinkItemDialog);

      var mediaBtn = host.querySelector("#scribe-media-btn");
      if (mediaBtn) mediaBtn.addEventListener("click", openMediaDialog);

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

      host.querySelectorAll("[data-pick-case]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          state.selectedCaseId = btn.getAttribute("data-pick-case");
          state.digestOpen = false;
          state.digest = null;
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
            refreshTimeline().then(draw);
          });
        });
      }
    }

    function refreshPermissions() {
      var q = [];
      if (state.selectedAgentId) q.push("agent_id=" + encodeURIComponent(state.selectedAgentId));
      if (state.selectedCaseId) q.push("case_id=" + encodeURIComponent(state.selectedCaseId));
      return ui().request(kbPath(kbNumber, "timeline/permissions") + (q.length ? "?" + q.join("&") : "")).then(function (res) {
        if (res.ok && res.data) state.permissions = res.data;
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
      return Promise.all([pDetail, refreshPermissions(), refreshTimeline()]).then(draw);
    }

    function refreshAll() {
      state.loading = true;
      return Promise.all([
        ui().request(kbPath(kbNumber, "cases")),
        ui().request("/api/me/agents")
      ]).then(function (all) {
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

    refreshAll();
    return {
      refresh: refreshAll,
      setKb: function (nextKbNumber, nextKb) {
        kbNumber = String(nextKbNumber || "");
        state.kb = nextKb || null;
        state.selectedCaseId = null;
        refreshAll();
      }
    };
  }

  root.ClaireScribeTimeline = {
    mount: mount,
    openTerminateScribeDialog: openTerminateScribeDialog
  };
})(window);

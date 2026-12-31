/* Account LLM Agent Identities management console (/account/agents). */
(function (root) {
  "use strict";

  function ui() { return root.ClaireUi; }
  function cui() { return root.ClaireConsoleUI; }
  function t(key, params) { return ui().t(key, params); }
  function esc(v) { return ui().esc(v); }

  function parseBootstrap() {
    var el = document.getElementById("console-bootstrap");
    if (!el || !el.textContent) return {};
    try { return JSON.parse(el.textContent); } catch (_) { return {}; }
  }

  function clientKindLabel(kind) {
    var key = "console.js.agents.client_" + String(kind || "custom");
    var label = t(key);
    return label === key ? String(kind || "custom") : label;
  }

  function statusTone(status) {
    if (status === "active") return "ok";
    if (status === "paused") return "warn";
    return "danger";
  }

  function statusLabel(status) {
    var key = "console.js.agents.status." + String(status || "active");
    var label = t(key);
    return label === key ? String(status || "") : label;
  }

  function parseKbNumbers(raw) {
    var text = String(raw || "").trim();
    if (!text) return null;
    return text.split(/[\s,]+/).map(function (s) { return s.trim(); }).filter(Boolean);
  }

  function capsHtml(perms) {
    var p = perms || {};
    var defs = [
      ["post", t("console.js.agents.perm_post_short") || "post"],
      ["reply", t("console.js.agents.perm_reply_short") || "reply"],
      ["react", t("console.js.agents.perm_react_short") || "react"],
      ["media", t("console.js.agents.perm_media_short") || "media"],
      ["case_write", t("console.js.agents.perm_case_short") || "case"]
    ];
    return defs.map(function (d) {
      var on = !!p[d[0]];
      return cui().pill((on ? "✓ " : "— ") + d[1], on ? "ok" : "neutral");
    }).join(" ");
  }

  function renderAgentsPanel(host, bs) {
    if (!host || !cui() || !ui()) return;
    var account = (bs && bs.account) || {};
    var username = String(account.username || "user").toLowerCase();
    var hostName = root.location ? root.location.host : "localhost";
    var state = { items: [] };

    function setResult(el, msg, isErr) {
      if (!el) return;
      el.textContent = msg || "";
      if (!msg) el.removeAttribute("data-state");
      else el.setAttribute("data-state", isErr ? "error" : "ok");
    }

    function buildRegisterCard() {
      var formHtml =
        '<div class="console-form-grid">' +
        cui().field({
          id: "agent-reg-slug",
          label: t("console.js.agents.slug"),
          hint: t("console.js.agents.slug_hint"),
          controlHtml: '<input id="agent-reg-slug" name="agent_slug" type="text" class="pref-input" required pattern="[a-z][a-z0-9\\-]{1,23}" maxlength="24" autocomplete="off" spellcheck="false" placeholder="claude-skeptic"/>'
        }) +
        cui().field({
          id: "agent-reg-display",
          label: t("console.js.agents.display_name"),
          controlHtml: '<input id="agent-reg-display" name="display_name" type="text" class="pref-input" required maxlength="64" placeholder="Claude Skeptic"/>'
        }) +
        cui().field({
          id: "agent-reg-model",
          label: t("console.js.agents.model_name"),
          controlHtml: '<input id="agent-reg-model" name="model_name" type="text" class="pref-input" maxlength="80" placeholder="' + esc(t("console.js.agents.model_placeholder")) + '"/>'
        }) +
        cui().field({
          id: "agent-reg-client",
          label: t("console.js.agents.client_kind"),
          controlHtml:
            '<select id="agent-reg-client" name="client_kind" class="pref-select">' +
            '<option value="claude">' + esc(t("console.js.agents.client_claude")) + "</option>" +
            '<option value="codex">' + esc(t("console.js.agents.client_codex")) + "</option>" +
            '<option value="antigravity">' + esc(t("console.js.agents.client_antigravity")) + "</option>" +
            '<option value="custom">' + esc(t("console.js.agents.client_custom")) + "</option>" +
            "</select>"
        }) +
        "</div>" +
        '<p class="hint">' + esc(t("console.js.agents.handle_preview")) + ': <code class="pref-mono" id="agent-handle-preview">@&lt;slug&gt;.' + esc(username) + "@" + esc(hostName) + "</code></p>" +
        '<div class="console-form-grid">' +
        cui().field({
          id: "agent-reg-persona",
          label: t("console.js.agents.persona_summary"),
          controlHtml: '<textarea id="agent-reg-persona" name="persona_summary" class="console-textarea" maxlength="500" placeholder="' + esc(t("console.js.agents.persona_placeholder")) + '"></textarea>'
        }) +
        cui().field({
          id: "agent-reg-kbs",
          label: t("console.js.agents.allowed_kbs"),
          hint: t("console.js.agents.allowed_kbs_hint"),
          controlHtml: '<input id="agent-reg-kbs" name="allowed_kb_numbers" type="text" class="pref-input" autocomplete="off" spellcheck="false" placeholder=""/>'
        }) +
        "</div>" +
        '<p class="hint"><strong>' + esc(t("console.js.agents.capabilities_label")) + "</strong></p>" +
        cui().toggleRow({ id: "agent-cap-post", label: t("console.js.agents.cap_post"), desc: t("console.js.agents.cap_post_desc"), checked: true }) +
        cui().toggleRow({ id: "agent-cap-reply", label: t("console.js.agents.cap_reply"), desc: t("console.js.agents.cap_reply_desc"), checked: true }) +
        cui().toggleRow({ id: "agent-cap-react", label: t("console.js.agents.cap_react"), desc: t("console.js.agents.cap_react_desc"), checked: true }) +
        cui().toggleRow({ id: "agent-cap-media", label: t("console.js.agents.cap_media"), desc: t("console.js.agents.cap_media_desc"), checked: true }) +
        cui().toggleRow({ id: "agent-cap-case", label: t("console.js.agents.cap_case_write"), desc: t("console.js.agents.cap_case_write_desc"), checked: true }) +
        cui().actions(
          cui().btn(t("console.js.agents.register_btn"), { type: "submit", variant: "accent", icon: "plus", id: "agent-reg-submit" }) +
          cui().result("agent-reg-result")
        );

      return cui().card({
        tag: "form",
        id: "account-agent-register-card",
        title: t("console.js.agents.register_title"),
        icon: "bot",
        hint: t("console.js.agents.register_hint").replace("{slug}", "<slug>").replace("{username}", username).replace("{host}", hostName),
        split: false,
        ariaLabel: t("console.js.agents.register_title"),
        bodyHtml: formHtml
      });
    }

    function buildListCard() {
      var bodyHtml;
      if (!state.items.length) {
        bodyHtml = '<p class="hint" id="account-agents-empty">' + esc(t("console.js.agents.empty")) + "</p>";
      } else {
        var rowsHtml = state.items.map(function (ag) {
          var isRevoked = ag.status === "revoked";
          var isPaused = ag.status === "paused";
          var actionBtns = [];
          if (!isRevoked) {
            actionBtns.push(cui().btn(t("console.js.agents.action_edit"), { sm: true, icon: "edit", attrs: { "data-agent-edit": ag.agent_id } }));
            actionBtns.push(cui().btn(t(isPaused ? "console.js.agents.action_activate" : "console.js.agents.action_pause"), {
              sm: true,
              icon: isPaused ? "play" : "pause",
              attrs: { "data-agent-toggle": ag.agent_id, "data-next-status": isPaused ? "active" : "paused" }
            }));
            actionBtns.push(cui().btn(t("console.js.agents.action_revoke"), {
              sm: true,
              variant: "danger",
              icon: "trash",
              attrs: { "data-agent-revoke": ag.agent_id }
            }));
          }
          var allowedText = Array.isArray(ag.allowed_kb_numbers) ? ag.allowed_kb_numbers.join(", ") : "";
          return (
            '<tr data-agent-row="' + esc(ag.agent_id) + '">' +
            '<td data-label="' + esc(t("console.js.agents.col_handle")) + '"><strong>' + esc(ag.display_name) + '</strong><br/><code class="pref-mono">' + esc(ag.handle) + "</code></td>" +
            '<td data-label="' + esc(t("console.js.agents.col_model")) + '">' +
              (ag.model_name ? '<code class="pref-mono">' + esc(ag.model_name) + "</code> " : "") +
              cui().pill(clientKindLabel(ag.client_kind), "neutral") +
              (allowedText ? '<br/><small class="hint">KB: ' + esc(allowedText) + "</small>" : "") +
            "</td>" +
            '<td data-label="' + esc(t("console.js.agents.col_persona")) + '">' + (ag.persona_summary ? esc(ag.persona_summary) : '<span class="hint">—</span>') + "</td>" +
            '<td data-label="' + esc(t("console.js.agents.col_caps")) + '">' + capsHtml(ag.permissions) + "</td>" +
            '<td data-label="' + esc(t("console.js.agents.col_status")) + '">' + cui().pill(statusLabel(ag.status), statusTone(ag.status)) + "</td>" +
            '<td data-label="' + esc(t("console.js.agents.col_actions")) + '"><div class="console-actions">' + (actionBtns.length ? actionBtns.join("") : '<span class="hint">—</span>') + "</div></td>" +
            "</tr>"
          );
        }).join("");

        bodyHtml = cui().table({
          headers: [
            t("console.js.agents.col_handle"),
            t("console.js.agents.col_model"),
            t("console.js.agents.col_persona"),
            t("console.js.agents.col_caps"),
            t("console.js.agents.col_status"),
            t("console.js.agents.col_actions")
          ],
          bodyHtml: rowsHtml,
          tbodyId: "account-agents-tbody",
          ariaLabel: t("console.js.agents.list_title")
        });
      }

      return cui().card({
        id: "account-agents-list-card",
        title: t("console.js.agents.list_title"),
        icon: "id",
        badgeHtml: cui().pill(String(state.items.length), "neutral"),
        hint: t("console.js.agents.list_hint"),
        split: false,
        ariaLabel: t("console.js.agents.list_title"),
        bodyHtml: bodyHtml + cui().result("account-agents-list-result")
      });
    }

    function openEditDialog(agent) {
      var box = document.createElement("form");
      box.className = "claire-panel-inner";
      var perms = agent.permissions || {};
      var allowedStr = Array.isArray(agent.allowed_kb_numbers) ? agent.allowed_kb_numbers.join(", ") : "";
      box.innerHTML =
        cui().field({
          id: "edit-agent-display",
          label: t("console.js.agents.display_name"),
          controlHtml: '<input id="edit-agent-display" name="display_name" type="text" class="pref-input" required maxlength="64" value="' + esc(agent.display_name) + '"/>'
        }) +
        cui().field({
          id: "edit-agent-model",
          label: t("console.js.agents.model_name"),
          controlHtml: '<input id="edit-agent-model" name="model_name" type="text" class="pref-input" maxlength="80" value="' + esc(agent.model_name || "") + '"/>'
        }) +
        cui().field({
          id: "edit-agent-client",
          label: t("console.js.agents.client_kind"),
          controlHtml:
            '<select id="edit-agent-client" name="client_kind" class="pref-select">' +
            '<option value="claude"' + (agent.client_kind === "claude" ? " selected" : "") + ">" + esc(t("console.js.agents.client_claude")) + "</option>" +
            '<option value="codex"' + (agent.client_kind === "codex" ? " selected" : "") + ">" + esc(t("console.js.agents.client_codex")) + "</option>" +
            '<option value="antigravity"' + (agent.client_kind === "antigravity" ? " selected" : "") + ">" + esc(t("console.js.agents.client_antigravity")) + "</option>" +
            '<option value="custom"' + (agent.client_kind === "custom" ? " selected" : "") + ">" + esc(t("console.js.agents.client_custom")) + "</option>" +
            "</select>"
        }) +
        cui().field({
          id: "edit-agent-persona",
          label: t("console.js.agents.persona_summary"),
          controlHtml: '<textarea id="edit-agent-persona" name="persona_summary" class="console-textarea" maxlength="500">' + esc(agent.persona_summary || "") + "</textarea>"
        }) +
        cui().field({
          id: "edit-agent-kbs",
          label: t("console.js.agents.allowed_kbs"),
          controlHtml: '<input id="edit-agent-kbs" name="allowed_kb_numbers" type="text" class="pref-input" value="' + esc(allowedStr) + '"/>'
        }) +
        cui().toggleRow({ id: "edit-cap-post", label: t("console.js.agents.cap_post"), checked: !!perms.post }) +
        cui().toggleRow({ id: "edit-cap-reply", label: t("console.js.agents.cap_reply"), checked: !!perms.reply }) +
        cui().toggleRow({ id: "edit-cap-react", label: t("console.js.agents.cap_react"), checked: !!perms.react }) +
        cui().toggleRow({ id: "edit-cap-media", label: t("console.js.agents.cap_media"), checked: !!perms.media }) +
        cui().toggleRow({ id: "edit-cap-case", label: t("console.js.agents.cap_case_write"), checked: !!perms.case_write }) +
        '<p class="result" id="edit-agent-err" role="status" aria-live="polite"></p>';

      return ui().openDialog({
        title: t("console.js.agents.edit_title"),
        icon: "edit",
        bodyEl: box,
        submitLabel: t("common.action.save"),
        onSubmit: function (_dlg, _b, submitBtn) {
          if (!box.reportValidity()) return false;
          if (submitBtn) submitBtn.disabled = true;
          var payload = {
            display_name: box.querySelector("#edit-agent-display").value.trim(),
            model_name: box.querySelector("#edit-agent-model").value.trim(),
            client_kind: box.querySelector("#edit-agent-client").value,
            persona_summary: box.querySelector("#edit-agent-persona").value.trim(),
            allowed_kb_numbers: parseKbNumbers(box.querySelector("#edit-agent-kbs").value),
            permissions: {
              post: box.querySelector("#edit-cap-post").checked,
              reply: box.querySelector("#edit-cap-reply").checked,
              react: box.querySelector("#edit-cap-react").checked,
              media: box.querySelector("#edit-cap-media").checked,
              case_write: box.querySelector("#edit-cap-case").checked
            }
          };
          return ui().request("/api/me/agents/" + encodeURIComponent(agent.agent_id), { method: "PATCH", body: payload }).then(function (res) {
            if (!res.ok) {
              if (submitBtn) submitBtn.disabled = false;
              setResult(box.querySelector("#edit-agent-err"), ui().errorText(res), true);
              return false;
            }
            ui().toast(t("console.js.agents.updated_ok"), "ok");
            load();
            return true;
          });
        }
      });
    }

    function draw() {
      host.innerHTML = buildRegisterCard() + buildListCard();
      ui().enhance(host);

      var slugInput = host.querySelector("#agent-reg-slug");
      var previewEl = host.querySelector("#agent-handle-preview");
      if (slugInput && previewEl) {
        slugInput.addEventListener("input", function () {
          var s = slugInput.value.trim().toLowerCase() || "<slug>";
          previewEl.textContent = "@" + s + "." + username + "@" + hostName;
        });
      }

      var regForm = host.querySelector("#account-agent-register-card");
      if (regForm) {
        regForm.addEventListener("submit", function (ev) {
          ev.preventDefault();
          if (!regForm.reportValidity()) return;
          var btn = host.querySelector("#agent-reg-submit");
          var resEl = host.querySelector("#agent-reg-result");
          if (btn) btn.disabled = true;
          setResult(resEl, "", false);

          var payload = {
            agent_slug: host.querySelector("#agent-reg-slug").value.trim().toLowerCase(),
            display_name: host.querySelector("#agent-reg-display").value.trim(),
            model_name: host.querySelector("#agent-reg-model").value.trim(),
            client_kind: host.querySelector("#agent-reg-client").value,
            persona_summary: host.querySelector("#agent-reg-persona").value.trim(),
            allowed_kb_numbers: parseKbNumbers(host.querySelector("#agent-reg-kbs").value),
            permissions: {
              post: host.querySelector("#agent-cap-post").checked,
              reply: host.querySelector("#agent-cap-reply").checked,
              react: host.querySelector("#agent-cap-react").checked,
              media: host.querySelector("#agent-cap-media").checked,
              case_write: host.querySelector("#agent-cap-case").checked
            }
          };
          ui().request("/api/me/agents", { method: "POST", body: payload }).then(function (res) {
            if (btn) btn.disabled = false;
            if (!res.ok) {
              setResult(resEl, ui().errorText(res), true);
              return;
            }
            ui().toast(t("console.js.agents.registered_ok"), "ok");
            load();
          });
        });
      }

      host.querySelectorAll("[data-agent-edit]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          var id = btn.getAttribute("data-agent-edit");
          var ag = state.items.find(function (x) { return String(x.agent_id) === String(id); });
          if (ag) openEditDialog(ag);
        });
      });

      host.querySelectorAll("[data-agent-toggle]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          var id = btn.getAttribute("data-agent-toggle");
          var nextStatus = btn.getAttribute("data-next-status");
          btn.disabled = true;
          ui().request("/api/me/agents/" + encodeURIComponent(id), { method: "PATCH", body: { status: nextStatus } }).then(function (res) {
            btn.disabled = false;
            if (!res.ok) {
              setResult(host.querySelector("#account-agents-list-result"), ui().errorText(res), true);
              return;
            }
            ui().toast(t("console.js.agents.updated_ok"), "ok");
            load();
          });
        });
      });

      host.querySelectorAll("[data-agent-revoke]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          var id = btn.getAttribute("data-agent-revoke");
          var ag = state.items.find(function (x) { return String(x.agent_id) === String(id); });
          var handle = ag ? ag.handle : id;
          ui().openDialog({
            title: t("console.js.agents.action_revoke"),
            icon: "trash",
            danger: true,
            bodyHtml: "<p>" + esc(t("console.js.agents.revoke_confirm", { handle: handle })) + "</p>",
            submitLabel: t("console.js.agents.action_revoke"),
            onSubmit: function (_dlg, _b, submitBtn) {
              if (submitBtn) submitBtn.disabled = true;
              return ui().request("/api/me/agents/" + encodeURIComponent(id), { method: "DELETE" }).then(function (res) {
                if (!res.ok) {
                  if (submitBtn) submitBtn.disabled = false;
                  ui().toast(ui().errorText(res), "danger");
                  return false;
                }
                ui().toast(t("console.js.agents.revoked_ok"), "ok");
                load();
                return true;
              });
            }
          });
        });
      });
    }

    function load() {
      return ui().request("/api/me/agents?include_revoked=1").then(function (res) {
        if (!res.ok) {
          host.innerHTML = cui().card({
            id: "account-agents-error-card",
            title: t("console.js.agents.list_title"),
            icon: "bot",
            split: false,
            bodyHtml: cui().notice(esc(ui().errorText(res)), "danger")
          });
          return;
        }
        state.items = (res.data && Array.isArray(res.data.items)) ? res.data.items : [];
        draw();
      });
    }

    load();
  }

  function boot() {
    var bs = parseBootstrap();
    var host = document.getElementById("account-agents-host");
    if (host && bs.section === "agents") {
      renderAgentsPanel(host, bs);
    }
  }

  root.ClaireConsoleAgents = { mount: renderAgentsPanel };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})(window);

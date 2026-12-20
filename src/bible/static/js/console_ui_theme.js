/* UI theme selection cards: #server-ui-theme (/admin/server) and #settings-ui-theme (/account/profile).
 * Each card declares data-ui-theme-mode ("server" or "account") and data-ui-theme-endpoint.
 * On save, updates <link id="claire-ui-theme-link">, document.documentElement.dataset.uiTheme,
 * the card status pill, and notifies window.__CLAIRE_ON_THEME_CHANGE when defined.
 */
(function () {
  "use strict";

  var LINK_ID = "claire-ui-theme-link";

  function tr(key, params) {
    if (window.ClaireI18n && typeof window.ClaireI18n.t === "function") {
      return window.ClaireI18n.t(key, params);
    }
    return key;
  }

  function showResult(card, state, text) {
    var out = card.querySelector("[data-ui-theme-result]");
    if (!out) return;
    out.setAttribute("data-state", state);
    out.textContent = text;
  }

  function findOption(select, themeId) {
    if (!select) return null;
    for (var i = 0; i < select.options.length; i++) {
      if (select.options[i].value === themeId) return select.options[i];
    }
    return null;
  }

  function optionMeta(select, themeId) {
    var opt = findOption(select, themeId);
    if (!opt) return { name: themeId, desc: "", href: "" };
    return {
      name: opt.getAttribute("data-name") || opt.textContent || themeId,
      desc: opt.getAttribute("data-desc") || "",
      href: opt.getAttribute("data-href") || ""
    };
  }

  function updateDesc(card, select) {
    var descEl = card.querySelector("[data-ui-theme-desc]");
    if (!descEl || !select) return;
    descEl.textContent = optionMeta(select, select.value).desc;
  }

  function updatePill(pill, text, tone) {
    if (!pill) return;
    pill.textContent = text;
    pill.setAttribute("data-tone", tone);
  }

  function applyTheme(effectiveId, href) {
    var link = document.getElementById(LINK_ID);
    if (href) {
      if (!link) {
        link = document.createElement("link");
        link.id = LINK_ID;
        link.rel = "stylesheet";
        document.head.appendChild(link);
      }
      if (link.getAttribute("href") !== href) {
        link.setAttribute("href", href);
      }
    } else if (link && link.parentNode) {
      link.parentNode.removeChild(link);
    }
    document.documentElement.dataset.uiTheme = effectiveId;
    if (typeof window.__CLAIRE_ON_THEME_CHANGE === "function") {
      try {
        window.__CLAIRE_ON_THEME_CHANGE(effectiveId);
      } catch (_) {
        // Ignore listener errors so the save confirmation stays visible.
      }
    }
  }

  function bindCard(card) {
    if (card.dataset.uiThemeBound === "1") return;
    card.dataset.uiThemeBound = "1";

    var mode = card.getAttribute("data-ui-theme-mode") || "account";
    var endpoint = card.getAttribute("data-ui-theme-endpoint") || "";
    if (!endpoint) return;

    var form = card.querySelector("[data-ui-theme-form]");
    var follow = card.querySelector("[data-ui-theme-follow]");
    var picker = card.querySelector("[data-ui-theme-picker]");
    var select = card.querySelector("[data-ui-theme-select]");
    var saveBtn = card.querySelector("[data-ui-theme-save]");
    var pill = card.querySelector("[data-ui-theme-pill]");

    function syncPicker() {
      if (picker && follow) picker.hidden = Boolean(follow.checked);
      updateDesc(card, select);
    }

    if (select) {
      select.addEventListener("change", function () {
        updateDesc(card, select);
      });
    }
    if (follow) {
      follow.addEventListener("change", syncPicker);
    }

    function sendSave() {
      var method = mode === "server" ? "PUT" : "PATCH";
      var value = mode === "account" && follow && follow.checked ? null : (select ? select.value : null);

      if (saveBtn) saveBtn.disabled = true;
      showResult(card, "busy", tr("console.js.common.saving"));

      fetch(endpoint, {
        method: method,
        credentials: "same-origin",
        headers: { "Accept": "application/json", "Content-Type": "application/json" },
        body: JSON.stringify({ ui_theme: value })
      }).then(function (res) {
        return res.json().catch(function () { return null; }).then(function (data) {
          return { ok: res.ok, status: res.status, data: data };
        });
      }).then(function (r) {
        if (saveBtn) saveBtn.disabled = false;
        if (!r.ok || !r.data) {
          var errCode = (r.data && r.data.error) || ("HTTP " + r.status);
          if (errCode === "invalid_ui_theme") {
            showResult(card, "error", tr("console.js.ui_theme.invalid"));
          } else {
            showResult(card, "error", tr("console.js.ui_theme.save_failed", { error: errCode }));
          }
          return;
        }

        if (mode === "server") {
          var savedId = r.data.ui_theme || value || "default";
          var serverMeta = optionMeta(select, savedId);
          var serverHref = Object.prototype.hasOwnProperty.call(r.data, "href") ? r.data.href : serverMeta.href;
          applyTheme(savedId, serverHref);
          updatePill(pill, tr("console.js.ui_theme.state_active", { theme: serverMeta.name }), "ok");
          showResult(card, "ok", tr("console.js.ui_theme.saved_server", { theme: serverMeta.name }));
          return;
        }

        var effectiveId = r.data.effective_ui_theme || r.data.server_ui_theme || value || "default";
        var effectiveMeta = optionMeta(select, effectiveId);
        var accountHref = Object.prototype.hasOwnProperty.call(r.data, "href") ? r.data.href : effectiveMeta.href;
        var isFollowing = r.data.ui_theme === null || r.data.ui_theme === undefined;
        applyTheme(effectiveId, accountHref);
        if (follow) follow.checked = isFollowing;
        syncPicker();
        if (isFollowing) {
          updatePill(pill, tr("console.js.ui_theme.state_follow", { theme: effectiveMeta.name }), "neutral");
          showResult(card, "ok", tr("console.js.ui_theme.saved_follow", { theme: effectiveMeta.name }));
        } else {
          updatePill(pill, tr("console.js.ui_theme.state_own", { theme: effectiveMeta.name }), "ok");
          showResult(card, "ok", tr("console.js.ui_theme.saved_own", { theme: effectiveMeta.name }));
        }
      }).catch(function () {
        if (saveBtn) saveBtn.disabled = false;
        showResult(card, "error", tr("console.js.ui_theme.save_failed", { error: "network" }));
      });
    }

    if (form) {
      form.addEventListener("submit", function (event) {
        event.preventDefault();
        sendSave();
      });
    } else if (saveBtn) {
      saveBtn.addEventListener("click", sendSave);
    }

    syncPicker();
  }

  function init() {
    document.querySelectorAll("#server-ui-theme, #settings-ui-theme").forEach(bindCard);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();

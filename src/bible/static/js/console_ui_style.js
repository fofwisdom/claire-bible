/* UI style selection cards: #server-ui-style (/admin/server) and #settings-ui-style (/account/profile).
 * Each card declares data-ui-style-mode ("server" or "account") and data-ui-style-endpoint.
 * On save, updates <link id="claire-ui-style-link">, document.documentElement.dataset.uiStyle,
 * the card status pill, and notifies window.__CLAIRE_ON_COLOR_SCHEME_CHANGE when defined.
 */
(function () {
  "use strict";

  var LINK_ID = "claire-ui-style-link";

  function tr(key, params) {
    if (window.ClaireI18n && typeof window.ClaireI18n.t === "function") {
      return window.ClaireI18n.t(key, params);
    }
    return key;
  }

  function showResult(card, state, text) {
    var out = card.querySelector("[data-ui-style-result]");
    if (!out) return;
    out.setAttribute("data-state", state);
    out.textContent = text;
  }

  function findOption(select, styleId) {
    if (!select) return null;
    for (var i = 0; i < select.options.length; i++) {
      if (select.options[i].value === styleId) return select.options[i];
    }
    return null;
  }

  function optionMeta(select, styleId) {
    var opt = findOption(select, styleId);
    if (!opt) return { name: styleId, desc: "", href: "" };
    return {
      name: opt.getAttribute("data-name") || opt.textContent || styleId,
      desc: opt.getAttribute("data-desc") || "",
      href: opt.getAttribute("data-href") || ""
    };
  }

  function updateDesc(card, select) {
    var descEl = card.querySelector("[data-ui-style-desc]");
    if (!descEl || !select) return;
    descEl.textContent = optionMeta(select, select.value).desc;
  }

  function updatePill(pill, text, tone) {
    if (!pill) return;
    pill.textContent = text;
    pill.setAttribute("data-tone", tone);
  }

  function syncStyleTables(activeId) {
    document.querySelectorAll("[data-ui-style-table]").forEach(function (table) {
      var activeLabel = table.getAttribute("data-label-active") || "";
      var installedLabel = table.getAttribute("data-label-installed") || "";
      table.querySelectorAll("tr[data-ui-style-row]").forEach(function (row) {
        var isActive = row.getAttribute("data-ui-style-row") === activeId;
        var rowPill = row.querySelector("[data-ui-style-row-state]");
        updatePill(rowPill, isActive ? activeLabel : installedLabel, isActive ? "ok" : "neutral");
      });
    });
  }

  function applyUiStyle(effectiveId, href) {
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
    document.documentElement.dataset.uiStyle = effectiveId;
    if (typeof window.__CLAIRE_ON_COLOR_SCHEME_CHANGE === "function") {
      try {
        window.__CLAIRE_ON_COLOR_SCHEME_CHANGE(effectiveId);
      } catch (_) {
        // Ignore listener errors so the save confirmation stays visible.
      }
    }
  }

  function bindCard(card) {
    if (card.dataset.uiStyleBound === "1") return;
    card.dataset.uiStyleBound = "1";

    var mode = card.getAttribute("data-ui-style-mode") || "account";
    var endpoint = card.getAttribute("data-ui-style-endpoint") || "";
    if (!endpoint) return;

    var form = card.querySelector("[data-ui-style-form]");
    var follow = card.querySelector("[data-ui-style-follow]");
    var picker = card.querySelector("[data-ui-style-picker]");
    var select = card.querySelector("[data-ui-style-select]");
    var saveBtn = card.querySelector("[data-ui-style-save]");
    var pill = card.querySelector("[data-ui-style-pill]");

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
        body: JSON.stringify({ ui_style: value })
      }).then(function (res) {
        return res.json().catch(function () { return null; }).then(function (data) {
          return { ok: res.ok, status: res.status, data: data };
        });
      }).then(function (r) {
        if (saveBtn) saveBtn.disabled = false;
        if (!r.ok || !r.data) {
          var errCode = (r.data && r.data.error) || ("HTTP " + r.status);
          if (errCode === "invalid_ui_style") {
            showResult(card, "error", tr("console.js.ui_style.invalid"));
          } else {
            showResult(card, "error", tr("console.js.ui_style.save_failed", { error: errCode }));
          }
          return;
        }

        if (mode === "server") {
          var savedId = r.data.ui_style || value || "default";
          var serverMeta = optionMeta(select, savedId);
          var serverHref = Object.prototype.hasOwnProperty.call(r.data, "href") ? r.data.href : serverMeta.href;
          applyUiStyle(savedId, serverHref);
          syncStyleTables(savedId);
          updatePill(pill, tr("console.js.ui_style.state_active", { style: serverMeta.name }), "ok");
          showResult(card, "ok", tr("console.js.ui_style.saved_server", { style: serverMeta.name }));
          return;
        }

        var effectiveId = r.data.effective_ui_style || r.data.server_ui_style || value || "default";
        var effectiveMeta = optionMeta(select, effectiveId);
        var accountHref = Object.prototype.hasOwnProperty.call(r.data, "href") ? r.data.href : effectiveMeta.href;
        var isFollowing = r.data.ui_style === null || r.data.ui_style === undefined;
        applyUiStyle(effectiveId, accountHref);
        if (follow) follow.checked = isFollowing;
        syncPicker();
        if (isFollowing) {
          updatePill(pill, tr("console.js.ui_style.state_follow", { style: effectiveMeta.name }), "neutral");
          showResult(card, "ok", tr("console.js.ui_style.saved_follow", { style: effectiveMeta.name }));
        } else {
          updatePill(pill, tr("console.js.ui_style.state_own", { style: effectiveMeta.name }), "ok");
          showResult(card, "ok", tr("console.js.ui_style.saved_own", { style: effectiveMeta.name }));
        }
      }).catch(function () {
        if (saveBtn) saveBtn.disabled = false;
        showResult(card, "error", tr("console.js.ui_style.save_failed", { error: "network" }));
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
    document.querySelectorAll("#server-ui-style, #settings-ui-style").forEach(bindCard);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();

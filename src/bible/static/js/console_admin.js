/* Claire Admin Console controller (/admin/*, /syndication?stage=contribute&tab=oversight|themes). */
(function () {
  "use strict";

  // Each text of this script is a catalog key (ClaireI18n, static/locales/{en,ko}.json).
  var tr = function (key, params) { return window.ClaireI18n.t(key, params); };

  function parseBootstrap() {
    var el = document.getElementById("console-bootstrap");
    if (!el || !el.textContent) return null;
    try {
      return JSON.parse(el.textContent);
    } catch (_err) {
      return null;
    }
  }

  function escHtml(val) {
    return String(val == null ? "" : val).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }

  // The text of an instant in the zone of the account (ClaireTime, time.js), or "—" when there is no instant.
  function formatTs(ts) {
    var n = Number(ts);
    if (!Number.isFinite(n) || n <= 0) return "—";
    return window.ClaireTime.dateTime(n);
  }

  var pendingReauthCallback = null;

  function openReauthModal(retryCallback) {
    var modal = document.getElementById("console-reauth-modal");
    var errEl = document.getElementById("console-reauth-result") || document.getElementById("console-reauth-error");
    var pwInput = document.getElementById("console-reauth-password");
    if (!modal) return;
    pendingReauthCallback = typeof retryCallback === "function" ? retryCallback : null;
    if (errEl) {
      errEl.hidden = true;
      errEl.textContent = "";
    }
    if (pwInput) pwInput.value = "";
    modal.hidden = false;
    if (pwInput) pwInput.focus();
  }

  function closeReauthModal() {
    var modal = document.getElementById("console-reauth-modal");
    var pwInput = document.getElementById("console-reauth-password");
    if (pwInput) pwInput.value = "";
    if (modal) modal.hidden = true;
    pendingReauthCallback = null;
  }

  function bindReauthModal() {
    var modal = document.getElementById("console-reauth-modal");
    if (!modal) return;
    var form = document.getElementById("console-reauth-form");
    var errEl = document.getElementById("console-reauth-result") || document.getElementById("console-reauth-error");
    var pwInput = document.getElementById("console-reauth-password");
    var closeButtons = modal.querySelectorAll("[data-console-reauth-close], [data-console-reauth-cancel]");
    for (var i = 0; i < closeButtons.length; i++) {
      closeButtons[i].addEventListener("click", function () {
        closeReauthModal();
      });
    }
    if (form) {
      form.addEventListener("submit", function (ev) {
        ev.preventDefault();
        var password = pwInput ? pwInput.value : "";
        if (!password) {
          if (errEl) {
            errEl.textContent = tr("console.js.admin.reauth.password_needed");
            errEl.hidden = false;
          }
          return;
        }
        fetch("/api/auth/reauth", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json", "Accept": "application/json" },
          body: JSON.stringify({ password: password })
        }).then(function (resp) {
          return resp.json().catch(function () { return {}; }).then(function (body) {
            return { status: resp.status, body: body };
          });
        }).then(function (res) {
          if (res.status === 200) {
            var cb = pendingReauthCallback;
            closeReauthModal();
            if (cb) cb();
            return;
          }
          if (errEl) {
            // POST /api/auth/reauth gives an error code (403 "invalid_password", 409 "password_not_set", 429 "too_many_attempts", 403 "step_up_requires_session"): the dialog shows the catalog text of the code, and the general text for a code without text.
            var code = res.body && typeof res.body.error === "string" ? res.body.error : "";
            var codeText = "";
            if (/^[a-z0-9_]+$/.test(code)) {
              ["console.js.common.error.", "console.js.account.error."].forEach(function (prefix) {
                var text = tr(prefix + code);
                if (!codeText && text !== prefix + code) codeText = text;
              });
            }
            errEl.textContent = codeText || tr("console.js.admin.reauth.failed");
            errEl.hidden = false;
          }
        }).catch(function () {
          if (errEl) {
            errEl.textContent = tr("console.js.admin.network_error");
            errEl.hidden = false;
          }
        });
      });
    }
  }

  function bindThemeSelector() {
    var sel = document.getElementById("console-kb-select");
    if (!sel) return;
    sel.addEventListener("change", function () {
      var val = sel.value;
      var url = new URL(window.location.href);
      if (val) {
        url.searchParams.set("kb", val);
      } else {
        url.searchParams.delete("kb");
      }
      window.location.assign(url.toString());
    });
  }

  function showStatusBanner(el, message, isError) {
    if (!el) return;
    el.hidden = false;
    el.className = isError ? "result err" : "result ok";
    el.setAttribute("data-state", isError ? "error" : "ok");
    el.textContent = message;
  }

  function initAccountsSection(bootstrap) {
    var statusEl = document.getElementById("admin-accounts-result") || document.getElementById("admin-accounts-status");
    var table = document.getElementById("admin-accounts-tbody") || document.getElementById("admin-members-section");
    if (table) {
      table.addEventListener("click", function (ev) {
        var btn = ev.target.closest("[data-account-action]");
        if (!btn) return;
        var publicId = btn.getAttribute("data-public-id") || "";
        var action = btn.getAttribute("data-account-action") || "";
        if (!publicId || !action) return;
        var payload = { public_id: publicId, action: action };
        var performPatch = function () {
          fetch("/api/admin/accounts", {
            method: "PATCH",
            credentials: "same-origin",
            headers: { "Content-Type": "application/json", "Accept": "application/json" },
            body: JSON.stringify(payload)
          }).then(function (resp) {
            return resp.json().catch(function () { return {}; }).then(function (body) {
              return { status: resp.status, body: body };
            });
          }).then(function (res) {
            if (res.status === 200) {
              showStatusBanner(statusEl, tr("console.js.admin.accounts.updated") + " " + publicId + " (" + action + ")", false);
              window.location.reload();
              return;
            }
            if (res.status === 401 && res.body && res.body.error === "reauth_required") {
              openReauthModal(performPatch);
              return;
            }
            showStatusBanner(statusEl, tr("console.js.admin.accounts.failed") + " " + ((res.body && (res.body.detail || res.body.error)) || res.status), true);
          }).catch(function () {
            showStatusBanner(statusEl, tr("console.js.admin.accounts.network_error"), true);
          });
        };
        // The purge confirmation has the option "Delete the activity records" (shared knowledge base design Section 13.2): the contributions of the account stay in the shared knowledge bases without the credit in each case; with the option, the submissions and the reason texts that the account wrote also go.
        if (action === "purge" && window.ClaireUi) {
          var ui = window.ClaireUi;
          ui.openDialog({
            title: tr("console.js.admin.accounts.purge_title"),
            icon: "trash",
            danger: true,
            bodyHtml: '<div class="claire-note danger"><span>' + ui.esc(tr("console.js.admin.accounts.purge_warn", { account: publicId })) + "</span></div>" +
              "<p>" + ui.esc(tr("console.js.admin.accounts.purge_contributions_stay")) + "</p>" +
              '<div class="pref-row"><div class="pref-row-label"><label for="admin-purge-activity"><strong>' + ui.esc(tr("console.js.admin.accounts.purge_activity_label")) + "</strong></label><span>" + ui.esc(tr("console.js.admin.accounts.purge_activity_hint")) + '</span></div><input id="admin-purge-activity" type="checkbox" switch/></div>',
            submitLabel: tr("console.js.admin.accounts.purge_submit"),
            onSubmit: function (_dlg, body) {
              var box = body.querySelector("#admin-purge-activity");
              if (box && box.checked) payload.delete_activity_records = true;
              performPatch();
              return true;
            }
          });
          return;
        }
        performPatch();
      });
    }

    var accountsSection = document.getElementById("console-section-accounts");
    if (accountsSection) {
      accountsSection.addEventListener("submit", function (ev) {
        var form = ev.target.closest("[data-admin-email-form]");
        if (!form) return;
        ev.preventDefault();
        var publicId = form.getAttribute("data-public-id") || "";
        var emailInput = form.elements.namedItem("email");
        var emailVal = emailInput ? String(emailInput.value || "").trim() : "";
        var submitBtn = form.querySelector("button[type=submit]");
        var card = form.closest(".console-subcard");
        var localResult = card ? card.querySelector("[data-admin-email-result]") : null;
        var outEl = localResult || statusEl;
        if (!publicId || !emailVal) return;
        var emailEndpoint = window.ClaireApi ? window.ClaireApi.url("admin.accountsEmail") : "/api/admin/accounts/email";
        var runEmailSave = function () {
          if (submitBtn) submitBtn.disabled = true;
          fetch(emailEndpoint, {
            method: "POST",
            credentials: "same-origin",
            headers: { "Content-Type": "application/json", "Accept": "application/json" },
            body: JSON.stringify({ public_id: publicId, email: emailVal })
          }).then(function (resp) {
            return resp.json().catch(function () { return {}; }).then(function (body) {
              return { status: resp.status, body: body };
            });
          }).then(function (res) {
            if (submitBtn) submitBtn.disabled = false;
            if (res.status === 200 && res.body && res.body.ok) {
              var savedEmail = res.body.email ? String(res.body.email) : emailVal;
              if (emailInput) emailInput.value = savedEmail;
              var emailTarget = accountsSection.querySelector('[data-account-email="' + publicId + '"] [data-account-email-text]');
              if (emailTarget) emailTarget.textContent = savedEmail;
              showStatusBanner(outEl, tr("console.js.admin.accounts.email_saved", { email: savedEmail }), false);
              if (localResult && statusEl && localResult !== statusEl) {
                showStatusBanner(statusEl, tr("console.js.admin.accounts.email_saved", { email: savedEmail }), false);
              }
              return;
            }
            var needStepUp = res.body && (
              (res.status === 401 && res.body.error === "reauth_required") ||
              (res.status === 403 && res.body.error === "step_up_required")
            );
            if (needStepUp) {
              openReauthModal(runEmailSave);
              return;
            }
            var errCode = res.body && typeof res.body.error === "string" ? res.body.error : "";
            var errKey = errCode && /^[a-z0-9_]+$/.test(errCode) ? "console.js.admin.accounts.email_error." + errCode : "";
            var localized = errKey && tr(errKey) !== errKey ? tr(errKey) : "";
            var fallback = (res.body && (res.body.message || res.body.detail || res.body.error)) || res.status;
            showStatusBanner(outEl, tr("console.js.admin.accounts.email_failed") + " " + (localized || fallback), true);
          }).catch(function () {
            if (submitBtn) submitBtn.disabled = false;
            showStatusBanner(outEl, tr("console.js.admin.accounts.network_error"), true);
          });
        };
        runEmailSave();
      });
    }

    var previewBtn = document.getElementById("admin-retired-preview-btn");
    var releaseForm = document.getElementById("admin-retired-release-form");
    var retiredTbody = document.getElementById("admin-retired-tbody");
    var usernameInput = document.getElementById("admin-retired-username-input");
    var usernameResult = document.getElementById("admin-retired-result");

    function runUsernameRelease(uname, applyFlag) {
      var clean = String(uname || "").trim();
      if (!clean) {
        showStatusBanner(usernameResult, tr("console.js.admin.usernames.needed"), true);
        return;
      }
      var execRelease = function () {
        fetch("/api/admin/usernames/release", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json", "Accept": "application/json" },
          body: JSON.stringify({ username: clean, apply: Boolean(applyFlag) })
        }).then(function (resp) {
          return resp.json().catch(function () { return {}; }).then(function (body) {
            return { status: resp.status, body: body };
          });
        }).then(function (res) {
          if (res.status === 200 && res.body) {
            var label = applyFlag ? tr("console.js.admin.usernames.released") + " " : tr("console.js.admin.usernames.preview") + " ";
            showStatusBanner(usernameResult, label + JSON.stringify(res.body), false);
            return;
          }
          if (res.status === 401 && res.body && res.body.error === "reauth_required") {
            openReauthModal(execRelease);
            return;
          }
          showStatusBanner(usernameResult, tr("console.js.admin.usernames.failed") + " " + ((res.body && (res.body.detail || res.body.error)) || res.status), true);
        }).catch(function () {
          showStatusBanner(usernameResult, tr("console.js.admin.network_error"), true);
        });
      };
      execRelease();
    }

    if (previewBtn) {
      previewBtn.addEventListener("click", function () {
        runUsernameRelease(usernameInput ? usernameInput.value : "", false);
      });
    }
    if (releaseForm) {
      releaseForm.addEventListener("submit", function (ev) {
        ev.preventDefault();
        runUsernameRelease(usernameInput ? usernameInput.value : "", true);
      });
    }
    if (retiredTbody) {
      retiredTbody.addEventListener("click", function (ev) {
        var pBtn = ev.target.closest("[data-retired-preview]");
        if (pBtn) {
          runUsernameRelease(pBtn.getAttribute("data-retired-preview") || "", false);
          return;
        }
        var rBtn = ev.target.closest("[data-retired-release]");
        if (rBtn) {
          runUsernameRelease(rBtn.getAttribute("data-retired-release") || "", true);
        }
      });
    }

    var traceFilter = document.getElementById("admin-signup-trace-filter");
    var traceTree = document.getElementById("admin-signup-trace-tree");
    var traceEmpty = document.getElementById("admin-signup-trace-empty");
    if (traceFilter && traceTree) {
      var applyTraceFilter = function () {
        var q = String(traceFilter.value || "").trim().toLowerCase();
        var rootLis = Array.prototype.filter.call(traceTree.children, function (el) {
          return el.tagName === "LI";
        });
        var visitNode = function (li) {
          var childUl = null;
          for (var i = 0; i < li.children.length; i++) {
            if (li.children[i].tagName === "UL") {
              childUl = li.children[i];
              break;
            }
          }
          var childMatch = false;
          if (childUl) {
            for (var j = 0; j < childUl.children.length; j++) {
              if (childUl.children[j].tagName === "LI" && visitNode(childUl.children[j])) {
                childMatch = true;
              }
            }
          }
          var hay = (
            (li.getAttribute("data-trace-username") || "") + " " +
            (li.getAttribute("data-trace-invite-code") || "") + " " +
            (li.getAttribute("data-trace-path") || "") + " " +
            (li.getAttribute("data-trace-account-id") || "") + " " +
            (li.firstElementChild ? (li.firstElementChild.textContent || "") : "")
          ).toLowerCase();
          var selfMatch = !q || hay.indexOf(q) !== -1;
          var visible = selfMatch || childMatch;
          li.hidden = !visible;
          return visible;
        };
        var anyVisible = false;
        for (var k = 0; k < rootLis.length; k++) {
          if (visitNode(rootLis[k])) anyVisible = true;
        }
        if (traceEmpty) traceEmpty.hidden = anyVisible;
      };
      traceFilter.addEventListener("input", applyTraceFilter);
    }
  }

  // --- /admin/idp: one card for each IdP entry and the add form (external IdP completion design Section 12.5) ---
  function initIdpSection(bootstrap) {
    var host = document.getElementById("admin-idp-host");
    if (!host) return;
    var ui = window.ClaireConsoleUI;
    var entries = Array.isArray(bootstrap.idp_providers) ? bootstrap.idp_providers.slice() : [];
    // The state of the status check at the IdP (accounts outside the check, failed checks, accounts that the check suspended).
    var statusCheck = bootstrap.idp_status_check && typeof bootstrap.idp_status_check === "object" ? bootstrap.idp_status_check : null;
    // Issuer URLs that still have linked accounts in auth.db but are not served by any current IdP entry.
    var orphanedIssuers = Array.isArray(bootstrap.idp_orphaned_issuers) ? bootstrap.idp_orphaned_issuers.slice() : [];
    // The fields that `PUT /api/admin/idp` takes. The other fields of an entry (secret state, linked accounts, URLs) come from the server and do not go back.
    var STORED_FIELDS = ["id", "type", "display_name", "client_id", "enabled", "allow_signup", "trusted_signup", "signup_claim", "signup_claim_values", "issuer", "scopes", "tenant_id", "reauth_max_age", "reauth_session"];
    var CHECK_ERRORS = { unreachable: true, not_json: true, no_jwks_uri: true, not_https: true, invalid_url: true, too_large: true, timeout: true };

    function stored(entry) {
      var out = {};
      STORED_FIELDS.forEach(function (name) { out[name] = entry[name]; });
      return out;
    }

    function splitList(text, separator) {
      return String(text || "").split(separator).map(function (part) { return part.trim(); }).filter(function (part) { return part !== ""; });
    }

    function errorText(res) {
      var code = res.body && typeof res.body.error === "string" ? res.body.error : "";
      var key = "console.js.admin.idp.error." + code;
      var params = {};
      if (res.body && typeof res.body.conflict_count === "number") params.count = res.body.conflict_count;
      var text = code && /^[a-z0-9_]+$/.test(code) && tr(key, params) !== key ? tr(key, params) : tr("console.js.admin.idp.save_failed") + " " + (code || res.status);
      // An entry check error names the entry by its place in the list.
      if (res.body && typeof res.body.index === "number" && res.sent && res.sent[res.body.index]) text += " (" + res.sent[res.body.index].id + ")";
      return text;
    }

    function statusOf(scope) {
      return (scope || host).querySelector("[data-idp-result]");
    }

    function send(method, url, payload) {
      var init = { method: method, credentials: "same-origin", headers: { "Accept": "application/json" } };
      if (payload !== undefined) {
        init.headers["Content-Type"] = "application/json";
        init.body = JSON.stringify(payload);
      }
      return fetch(url, init).then(function (resp) {
        return resp.json().catch(function () { return {}; }).then(function (body) { return { status: resp.status, body: body }; });
      });
    }

    // One save at a time: a second change while a save is in progress would send a list that does not have the first change.
    var busy = false;

    function setBusy(value) {
      busy = value;
      host.setAttribute("aria-busy", value ? "true" : "false");
    }

    // Read the stored list and draw the cards again. Resolves to false when the list is not readable: the page then keeps its content.
    function reload() {
      return send("GET", "/api/admin/idp").then(function (res) {
        if (res.status !== 200 || !Array.isArray(res.body.providers)) return false;
        entries = res.body.providers;
        statusCheck = res.body.status_check && typeof res.body.status_check === "object" ? res.body.status_check : null;
        orphanedIssuers = Array.isArray(res.body.orphaned_issuers) ? res.body.orphaned_issuers : [];
        render();
        return true;
      }).catch(function () { return false; });
    }

    // After a change that the server stored: show the new state, or tell that the page could not read it.
    function afterStored(message, scopeId) {
      return reload().then(function (ok) {
        showStatusBanner(statusOf(cardOf(scopeId)), ok ? message : tr("console.js.admin.idp.reload_failed"), !ok);
      });
    }

    // Save the full list. A 401 opens the step-up dialog, and a 409 asks for the confirmation of XI1 (with an option to migrate issuer changes); both send the same list again.
    function saveList(next, message, scopeId, confirmOrphans, migrateIssuers) {
      var payload = { providers: next.map(stored) };
      if (confirmOrphans) payload.confirm_orphans = true;
      if (migrateIssuers) payload.migrate_issuers = true;
      setBusy(true);
      return send("PUT", "/api/admin/idp", payload).then(function (res) {
        res.sent = payload.providers;
        if (res.status === 200) {
          var doneMessage = res.body && typeof res.body.migrated_identities === "number" && res.body.migrated_identities > 0
            ? tr("console.js.admin.idp.saved_migrated", { count: res.body.migrated_identities, sessions: res.body.ended_sessions || 0 })
            : message;
          return afterStored(doneMessage, scopeId);
        }
        // The save did not occur: the switches show the saved state again. The forms keep what the administrator typed.
        restoreSwitches();
        if (res.status === 401 && res.body && res.body.error === "reauth_required") {
          openReauthModal(function () { saveList(next, message, scopeId, confirmOrphans, migrateIssuers); });
          return;
        }
        if (res.status === 409 && res.body && res.body.error === "idp_entry_has_links" && window.ClaireUi) {
          var orphanEntries = Array.isArray(res.body.entries) ? res.body.entries : [];
          var names = orphanEntries.map(function (entry) { return entry.id; }).join(", ");
          var issuerChanges = orphanEntries.filter(function (entry) { return entry.change === "issuer"; });
          var otherChanges = orphanEntries.filter(function (entry) { return entry.change !== "issuer"; });
          var bodyHtml = '<div class="claire-note danger"><span>' + window.ClaireUi.esc(tr("console.js.admin.idp.orphan_warn", { entries: names, count: res.body.linked_accounts })) + "</span></div>";
          if (issuerChanges.length) {
            var changeList = issuerChanges.map(function (entry) {
              return "<li>" + window.ClaireUi.esc(tr("console.js.admin.idp.migrate_dialog_item", { id: entry.id, old_issuer: entry.old_issuer || "", new_issuer: entry.new_issuer || "", count: entry.linked_accounts })) + "</li>";
            }).join("");
            bodyHtml += "<ul>" + changeList + "</ul>" +
              ui.toggleRow({
                id: "idp-migrate-issuers-toggle",
                label: tr("console.js.admin.idp.migrate_toggle_label"),
                desc: tr("console.js.admin.idp.migrate_toggle_desc"),
                checked: false,
                attrs: { "data-idp-migrate-toggle": "" }
              });
          }
          window.ClaireUi.openDialog({
            title: tr("console.js.admin.idp.orphan_title"),
            icon: "alert",
            danger: true,
            bodyHtml: bodyHtml,
            submitLabel: tr("console.js.admin.idp.orphan_submit"),
            onSubmit: function (_dlg, body) {
              var toggle = body ? body.querySelector("[data-idp-migrate-toggle]") : null;
              var shouldMigrate = Boolean(toggle && toggle.checked);
              if (shouldMigrate) {
                saveList(next, message, scopeId, otherChanges.length > 0, true);
              } else {
                saveList(next, message, scopeId, true, false);
              }
              return true;
            }
          });
          return;
        }
        showStatusBanner(statusOf(cardOf(scopeId)), errorText(res), true);
      }).catch(function () {
        restoreSwitches();
        showStatusBanner(statusOf(cardOf(scopeId)), tr("console.js.admin.idp.save_network_error"), true);
      }).then(function () {
        setBusy(false);
      });
    }

    // Migrate orphaned identity links from an old issuer URL to a configured OIDC entry.
    function migrateIssuer(targetId, fromIssuer) {
      setBusy(true);
      return send("POST", "/api/admin/idp/" + encodeURIComponent(targetId) + "/migrate-issuer", { from_issuer: fromIssuer }).then(function (res) {
        if (res.status === 200) {
          var migrated = res.body && typeof res.body.migrated_identities === "number" ? res.body.migrated_identities : 0;
          var sessions = res.body && typeof res.body.ended_sessions === "number" ? res.body.ended_sessions : 0;
          return afterStored(tr("console.js.admin.idp.orphaned.migrated", { count: migrated, sessions: sessions, target: targetId }), targetId);
        }
        if (res.status === 401 && res.body && res.body.error === "reauth_required") {
          openReauthModal(function () { migrateIssuer(targetId, fromIssuer); });
          return;
        }
        showStatusBanner(statusOf(host.querySelector("[data-idp-orphaned]")), errorText(res), true);
      }).catch(function () {
        showStatusBanner(statusOf(host.querySelector("[data-idp-orphaned]")), tr("console.js.admin.idp.save_network_error"), true);
      }).then(function () {
        setBusy(false);
      });
    }

    function restoreSwitches() {
      entries.forEach(function (entry) {
        var card = cardOf(entry.id);
        if (!card || card.getAttribute("data-idp-entry") !== entry.id) return;
        Array.prototype.forEach.call(card.querySelectorAll("[data-idp-switch]"), function (toggle) {
          var name = toggle.getAttribute("data-idp-switch");
          toggle.checked = entry[name] === true;
          if (name === "trusted_signup") toggle.disabled = !entry.allow_signup;
        });
      });
    }

    function cardOf(id) {
      var cards = host.querySelectorAll("[data-idp-entry]");
      for (var i = 0; i < cards.length; i += 1) {
        if (cards[i].getAttribute("data-idp-entry") === id) return cards[i];
      }
      return host.querySelector("[data-idp-add]");
    }

    function input(name, value, attrs) {
      var extra = "";
      Object.keys(attrs || {}).forEach(function (key) { extra += " " + key + '="' + ui.esc(attrs[key]) + '"'; });
      return '<input name="' + name + '" type="text" class="pref-input" value="' + ui.esc(value == null ? "" : value) + '"' + extra + "/>";
    }

    // The fields of an entry: the edit form of a card and the add form use the same fields.
    function fieldsHtml(entry, isNew) {
      var typeOptions = ["oidc"].map(function (type) {
        return '<option value="' + type + '"' + (entry.type === type || !entry.type ? " selected" : "") + ">" + ui.esc(tr("console.js.admin.idp.type." + type)) + "</option>";
      }).join("");
      return (isNew ? ui.field({ label: tr("console.js.admin.idp.field.id"), controlHtml: input("id", entry.id, { required: "", pattern: "[a-z0-9][a-z0-9\\-]{0,31}", maxlength: "32" }), hint: tr("console.js.admin.idp.field.id_hint") }) : "") +
        ui.field({ label: tr("console.js.admin.idp.field.type"), controlHtml: '<select name="type" class="pref-select">' + typeOptions + "</select>" }) +
        ui.field({ label: tr("console.js.admin.idp.field.display_name"), controlHtml: input("display_name", entry.display_name, { required: "", maxlength: "64" }) }) +
        ui.field({ label: tr("console.js.admin.idp.field.issuer"), controlHtml: input("issuer", entry.issuer, { placeholder: "https://sso.example.org/realms/claire" }), hint: tr("console.js.admin.idp.field.issuer_hint") }) +
        ui.field({ label: tr("console.js.admin.idp.field.client_id"), controlHtml: input("client_id", entry.client_id, { required: "", maxlength: "255" }) }) +
        ui.field({ label: tr("console.js.admin.idp.field.scopes"), controlHtml: input("scopes", (entry.scopes || []).join(" ")), hint: tr("console.js.admin.idp.field.scopes_hint") }) +
        ui.field({ label: tr("console.js.admin.idp.field.signup_claim"), controlHtml: input("signup_claim", entry.signup_claim, { maxlength: "64", placeholder: "groups" }), hint: tr("console.js.admin.idp.field.signup_claim_hint") }) +
        ui.field({ label: tr("console.js.admin.idp.field.signup_claim_values"), controlHtml: input("signup_claim_values", (entry.signup_claim_values || []).join(", "), { placeholder: "claire-users" }), hint: tr("console.js.admin.idp.field.signup_claim_values_hint") }) +
        ui.field({ label: tr("console.js.admin.idp.field.tenant_id"), controlHtml: input("tenant_id", entry.tenant_id) }) +
        // The step-up settings have no default: the administrator gives them for an OpenID Connect entry (the setup steps give the values for Keycloak and Authentik).
        ui.field({ label: tr("console.js.admin.idp.field.reauth_max_age"), controlHtml: '<input name="reauth_max_age" type="number" class="pref-input" min="0" max="300" step="1" value="' + ui.esc(entry.reauth_max_age == null ? "" : entry.reauth_max_age) + '" data-idp-oidc-only/>', hint: tr("console.js.admin.idp.field.reauth_max_age_hint") }) +
        ui.field({ label: tr("console.js.admin.idp.field.reauth_session"), controlHtml: '<select name="reauth_session" class="pref-select" data-idp-oidc-only><option value="">' + ui.esc(tr("console.js.admin.idp.field.choose")) + "</option>" + ["same", "new"].map(function (mode) { return '<option value="' + mode + '"' + (entry.reauth_session === mode ? " selected" : "") + ">" + ui.esc(tr("console.js.admin.idp.reauth_session." + mode)) + "</option>"; }).join("") + "</select>", hint: tr("console.js.admin.idp.field.reauth_session_hint") });
    }

    // The step-up settings are required for OpenID Connect entries.
    function syncTypeFields(form) {
      var isOidc = !form.elements.type || form.elements.type.value === "oidc";
      Array.prototype.forEach.call(form.querySelectorAll("[data-idp-oidc-only]"), function (control) {
        control.required = isOidc;
        control.disabled = !isOidc;
      });
    }

    // Read the fields of a form into an entry. The switches of a card are not in the form: they keep their values from `base`.
    function readFields(form, base) {
      var value = function (name) { return form.elements[name] ? String(form.elements[name].value).trim() : ""; };
      var type = value("type") || "oidc";
      var claim = value("signup_claim");
      var values = splitList(value("signup_claim_values"), ",");
      return Object.assign({}, base, {
        id: base.id != null ? base.id : value("id"),
        type: type,
        display_name: value("display_name"),
        issuer: value("issuer"),
        client_id: value("client_id"),
        scopes: splitList(value("scopes"), /\s+/),
        signup_claim: claim === "" && !values.length ? null : claim,
        signup_claim_values: values,
        tenant_id: value("tenant_id") || null,
        reauth_max_age: type === "oidc" && value("reauth_max_age") !== "" ? Number(value("reauth_max_age")) : null,
        reauth_session: type === "oidc" ? value("reauth_session") || null : null
      });
    }

    function urlRow(label, url, name) {
      return { label: label, valueHtml: '<code class="pref-mono" data-idp-url="' + name + '">' + ui.esc(url) + "</code> " + ui.btn(tr("console.js.admin.idp.copy"), { sm: true, attrs: { "data-idp-copy": url, "aria-label": tr("console.js.admin.idp.copy") + ": " + label } }) };
    }

    function entryCard(entry) {
      var filter = entry.signup_claim ? entry.signup_claim + " ∈ {" + (entry.signup_claim_values || []).join(", ") + "}" : tr("console.js.admin.idp.filter_none");
      var badges = ui.pill(tr("console.js.admin.idp.type." + entry.type), "neutral") + " " +
        ui.pill(entry.secret_configured ? tr("console.js.admin.idp.secret_configured") : tr("console.js.admin.idp.secret_missing"), entry.secret_configured ? "ok" : "warn", "", { "data-idp-secret-state": entry.secret_configured ? "configured" : "missing" });
      // Claire permits a configuration with a risk and tells the risk here.
      var warnings = (Array.isArray(entry.warnings) ? entry.warnings : []).map(function (code) {
        return ui.notice(ui.esc(tr("console.js.admin.idp.warning." + code)), "warn", "", { "data-idp-warning": code });
      }).join("");
      var body = warnings +
        // Each switch has an ID, so its text is its label, and a name with the entry, so a screen reader tells the entries apart.
        ["enabled", "allow_signup", "trusted_signup"].map(function (name) {
          var label = tr("console.js.admin.idp.switch." + name);
          return ui.toggleRow({ id: "idp-" + entry.id + "-" + name, label: label, desc: tr("console.js.admin.idp.switch." + name + "_desc"), checked: entry[name] === true, disabled: name === "trusted_signup" && !entry.allow_signup, attrs: { "data-idp-switch": name, "aria-label": label + ": " + entry.display_name } });
        }).join("") +
        ui.kv([
          { label: tr("console.js.admin.idp.field.issuer"), value: entry.issuer },
          { label: tr("console.js.admin.idp.field.client_id"), value: entry.client_id },
          { label: tr("console.js.admin.idp.field.scopes"), value: (entry.scopes || []).join(" ") },
          { label: tr("console.js.admin.idp.filter"), value: filter, attrs: { "data-idp-filter": "" } },
          { label: tr("console.js.admin.idp.reauth"), value: entry.type !== "oidc" || entry.reauth_session == null ? tr("console.js.admin.idp.reauth_none") : "max_age=" + entry.reauth_max_age + " · " + tr("console.js.admin.idp.reauth_session." + entry.reauth_session), attrs: { "data-idp-reauth": "" } },
          { label: tr("console.js.admin.idp.linked_accounts"), value: String(entry.linked_accounts), attrs: { "data-idp-linked": "" } },
          urlRow(tr("console.js.admin.idp.url.callback"), entry.callback_url, "callback"),
          urlRow(tr("console.js.admin.idp.url.backchannel_logout"), entry.backchannel_logout_url, "backchannel-logout"),
          urlRow(tr("console.js.admin.idp.url.post_logout_redirect"), entry.post_logout_redirect_url, "post-logout-redirect")
        ]) +
        // The client secret is write-only: the field is always empty, and no answer of the server holds the value.
        '<form data-idp-secret-form autocomplete="off">' +
        ui.field({ label: tr("console.js.admin.idp.secret"), controlHtml: '<input name="client_secret" type="password" class="pref-input" autocomplete="new-password" required/>', hint: tr("console.js.admin.idp.secret_hint") }) +
        ui.actions(ui.btn(tr("console.js.admin.idp.secret_set"), { type: "submit", variant: "accent" }) + (entry.secret_configured ? ui.btn(tr("console.js.admin.idp.secret_remove"), { variant: "danger", attrs: { "data-idp-secret-remove": "" } }) : "")) +
        "</form>" +
        (entry.type === "oidc" ? ui.actions(ui.btn(tr("console.js.admin.idp.check"), { icon: "restore", attrs: { "data-idp-check": "" } })) + '<div data-idp-check-result hidden></div>' : "") +
        '<details class="pref-disclosure" data-idp-edit><summary>' + ui.esc(tr("console.js.admin.idp.edit")) + '</summary><form data-idp-edit-form>' + fieldsHtml(entry, false) + ui.actions(ui.btn(tr("common.action.save"), { type: "submit", variant: "accent" })) + "</form></details>" +
        ui.actions(ui.btn(tr("console.js.admin.idp.remove"), { variant: "danger", attrs: { "data-idp-remove": "" } })) +
        ui.result(null, { "data-idp-result": "" });
      return ui.card({ title: entry.display_name + " (" + entry.id + ")", icon: "id", badgeHtml: badges, bodyHtml: body, ariaLabel: entry.display_name + " (" + entry.id + ")", attrs: { "data-idp-entry": entry.id } });
    }

    // One list of the status check: a notice with the meaning of the list, and a table with one row for each account.
    function statusList(name, rows, tone, lastHeader, lastCell) {
      if (!Array.isArray(rows) || !rows.length) return "";
      var headers = [tr("console.js.admin.idp.status.account"), tr("console.js.admin.idp.status.entry")].concat(lastHeader ? [lastHeader] : []);
      var body = rows.map(function (row) {
        var account = row.username ? "@" + row.username : "#" + row.public_id;
        return "<tr><td>" + ui.esc(account) + "</td><td>" + ui.esc(row.entry || "—") + "</td>" + (lastHeader ? "<td>" + ui.esc(lastCell(row)) + "</td>" : "") + "</tr>";
      }).join("");
      return '<div data-idp-status-list="' + name + '">' + ui.notice(ui.esc(tr("console.js.admin.idp.status." + name)), tone) + ui.table({ headers: headers, bodyHtml: body, ariaLabel: tr("console.js.admin.idp.status." + name + "_label") }) + "</div>";
    }

    function statusCard() {
      if (!statusCheck) return "";
      // A server with no IdP entry and no account of an IdP has nothing to check: no card.
      var rows = [statusCheck.outside_check, statusCheck.failures, statusCheck.suspended_by_idp].some(function (list) { return Array.isArray(list) && list.length > 0; });
      if (!entries.length && !Number(statusCheck.checked_accounts) && !rows) return "";
      var lists = statusList("outside_check", statusCheck.outside_check, "warn") +
        statusList("failures", statusCheck.failures, "warn", tr("console.js.admin.idp.status.last_result"), function (row) { return String(row.result || "").replace(/^error:/, "") + " · " + formatTs(row.at); }) +
        statusList("suspended_by_idp", statusCheck.suspended_by_idp, "info", tr("console.js.admin.idp.status.since"), function (row) { return formatTs(row.at); });
      var body = ui.kv([{ label: tr("console.js.admin.idp.status.checked"), value: String(statusCheck.checked_accounts), attrs: { "data-idp-status-checked": "" } }]) + (lists || ui.notice(ui.esc(tr("console.js.admin.idp.status.all_ok")), "info", "", { "data-idp-status-ok": "" }));
      return ui.card({ title: tr("console.js.admin.idp.status.title"), icon: "restore", hint: tr("console.js.admin.idp.status.hint", { minutes: Math.round(Number(statusCheck.interval_seconds) / 60) }), bodyHtml: body, attrs: { "data-idp-status": "" } });
    }

    function orphanedIssuersCard() {
      if (!orphanedIssuers.length) return "";
      var oidcEntries = entries.filter(function (entry) { return entry.type === "oidc"; });
      var noTargetNotice = oidcEntries.length ? "" : ui.notice(ui.esc(tr("console.js.admin.idp.orphaned.no_target")), "info");
      var rows = orphanedIssuers.map(function (item) {
        var meta = tr("console.js.admin.idp.orphaned.item_meta", { count: item.linked_accounts, identities: item.identities });
        var providersText = Array.isArray(item.provider_ids) && item.provider_ids.length
          ? " · " + tr("console.js.admin.idp.orphaned.item_providers", { providers: item.provider_ids.join(", ") })
          : "";
        var optionsHtml = oidcEntries.map(function (entry) {
          return '<option value="' + ui.esc(entry.id) + '">' + ui.esc(entry.display_name + " (" + entry.id + ")") + "</option>";
        }).join("");
        var disabledAttr = oidcEntries.length ? "" : " disabled";
        return '<form class="pref-row" data-idp-orphan-row data-orphan-issuer="' + ui.esc(item.issuer) + '">' +
          '<div class="pref-row-label"><strong><code class="pref-mono">' + ui.esc(item.issuer) + "</code></strong><span>" + ui.esc(meta + providersText) + "</span></div>" +
          '<div class="console-actions">' +
          '<select name="target_entry" class="pref-select" aria-label="' + ui.esc(tr("console.js.admin.idp.orphaned.target_label", { issuer: item.issuer })) + '"' + disabledAttr + ">" + optionsHtml + "</select>" +
          ui.btn(tr("console.js.admin.idp.orphaned.migrate_btn"), { type: "submit", variant: "accent", disabled: !oidcEntries.length, attrs: { "data-idp-migrate-submit": "" } }) +
          "</div></form>";
      }).join("");
      var body = ui.notice(ui.esc(tr("console.js.admin.idp.orphaned.notice")), "warn") + noTargetNotice + rows + ui.result(null, { "data-idp-result": "" });
      return ui.card({ title: tr("console.js.admin.idp.orphaned.title"), icon: "alert", bodyHtml: body, attrs: { "data-idp-orphaned": "" } });
    }

    function addCard() {
      var blank = { id: "", type: "oidc", display_name: "", issuer: "", client_id: "", scopes: ["openid", "email", "profile", "offline_access"], signup_claim: null, signup_claim_values: [], tenant_id: null, reauth_max_age: null, reauth_session: null };
      return ui.card({ tag: "form", title: tr("console.js.admin.idp.add_title"), icon: "plus", hint: tr("console.js.admin.idp.add_hint"), attrs: { "data-idp-add": "" }, bodyHtml: fieldsHtml(blank, true) + ui.actions(ui.btn(tr("console.js.admin.idp.add_submit"), { type: "submit", variant: "accent" })) + ui.result(null, { "data-idp-result": "" }) });
    }

    function render() {
      // The cards are drawn again: an open edit form stays open, and the focus goes back to the same switch.
      var open = Array.prototype.map.call(host.querySelectorAll("[data-idp-entry] details[open]"), function (node) { return node.closest("[data-idp-entry]").getAttribute("data-idp-entry"); });
      var focusId = document.activeElement && host.contains(document.activeElement) ? document.activeElement.id : "";
      host.innerHTML = orphanedIssuersCard() + (entries.length ? entries.map(entryCard).join("") : ui.notice(ui.esc(tr("console.js.admin.idp.empty")), "info", "", { "data-idp-empty": "" })) + statusCard() + addCard();
      open.forEach(function (id) {
        var card = cardOf(id);
        var details = card && card.getAttribute("data-idp-entry") === id ? card.querySelector("details[data-idp-edit]") : null;
        if (details) details.open = true;
      });
      Array.prototype.forEach.call(host.querySelectorAll("form[data-idp-add], form[data-idp-edit-form]"), syncTypeFields);
      var focused = focusId ? document.getElementById(focusId) : null;
      if (focused) focused.focus();
    }

    function checkResultHtml(report) {
      var yesNo = function (value) { return value ? tr("console.js.admin.idp.check.yes") : tr("console.js.admin.idp.check.no"); };
      if (!report.discovery || !report.discovery.reachable) {
        var code = report.discovery && report.discovery.error ? report.discovery.error : "unreachable";
        return ui.notice(ui.esc(tr("console.js.admin.idp.check.discovery_failed") + " (" + (CHECK_ERRORS[code] ? tr("console.js.admin.idp.check.error." + code) : code) + ")"), "warn", "", { "data-idp-check-state": "failed" });
      }
      var algs = report.signing_algorithms || { supported: [], accepted: [] };
      var jwks = report.jwks || { reachable: false, key_types: [] };
      var good = report.issuer.match && Boolean(report.endpoints.authorization_endpoint) && Boolean(report.endpoints.token_endpoint) && algs.accepted.length > 0 && jwks.reachable && jwks.key_types.length > 0 && report.secret_configured;
      return ui.notice(ui.esc(good ? tr("console.js.admin.idp.check.good") : tr("console.js.admin.idp.check.attention")), good ? "ok" : "warn", "", { "data-idp-check-state": good ? "good" : "attention" }) +
        ui.kv([
          { label: tr("console.js.admin.idp.check.issuer_match"), value: yesNo(report.issuer.match) + (report.issuer.match ? "" : " (" + (report.issuer.document || "-") + ")") },
          { label: "authorization_endpoint", value: report.endpoints.authorization_endpoint || "-" },
          { label: "token_endpoint", value: report.endpoints.token_endpoint || "-" },
          { label: "jwks_uri", value: report.endpoints.jwks_uri || "-" },
          { label: "end_session_endpoint", value: report.endpoints.end_session_endpoint || "-" },
          { label: "backchannel_logout_supported", value: yesNo(report.backchannel_logout_supported) },
          { label: "backchannel_logout_session_supported", value: yesNo(report.backchannel_logout_session_supported) },
          { label: tr("console.js.admin.idp.check.algorithms"), value: (algs.accepted.join(", ") || tr("console.js.admin.idp.check.none")) + " / " + (algs.supported.join(", ") || "-") },
          { label: tr("console.js.admin.idp.check.key_types"), value: jwks.reachable ? (jwks.key_types.join(", ") || "-") : tr("console.js.admin.idp.check.jwks_failed") + (jwks.error ? " (" + (CHECK_ERRORS[jwks.error] ? tr("console.js.admin.idp.check.error." + jwks.error) : jwks.error) + ")" : "") },
          { label: tr("console.js.admin.idp.check.offline_access"), value: yesNo(report.offline_access_listed) },
          { label: tr("console.js.admin.idp.check.secret"), value: yesNo(report.secret_configured) }
        ]);
    }

    function secretRequest(card, id, method, payload, message) {
      setBusy(true);
      return send(method, "/api/admin/idp/" + encodeURIComponent(id) + "/secret", payload).then(function (res) {
        if (res.status === 200) {
          return afterStored(message, id);
        }
        if (res.status === 401 && res.body && res.body.error === "reauth_required") {
          openReauthModal(function () { secretRequest(card, id, method, payload, message); });
          return;
        }
        showStatusBanner(statusOf(card), errorText(res), true);
      }).catch(function () {
        showStatusBanner(statusOf(card), tr("console.js.admin.idp.save_network_error"), true);
      }).then(function () {
        setBusy(false);
      });
    }

    host.addEventListener("change", function (ev) {
      if (ev.target.name === "type" && ev.target.form) {
        syncTypeFields(ev.target.form);
        return;
      }
      var toggle = ev.target.closest("[data-idp-switch]");
      var card = ev.target.closest("[data-idp-entry]");
      if (!toggle || !card) return;
      if (busy) {
        // A save is in progress: this change does not start a second one, and the switch goes back.
        restoreSwitches();
        return;
      }
      var id = card.getAttribute("data-idp-entry");
      var name = toggle.getAttribute("data-idp-switch");
      var next = entries.map(function (entry) {
        if (entry.id !== id) return entry;
        var changed = Object.assign({}, entry);
        changed[name] = Boolean(toggle.checked);
        // The trusted signup needs the signup: without the signup, the trust goes off too.
        if (!changed.allow_signup) changed.trusted_signup = false;
        return changed;
      });
      saveList(next, tr("console.js.admin.idp.saved"), id);
    });

    host.addEventListener("click", function (ev) {
      var card = ev.target.closest("[data-idp-entry]");
      var copy = ev.target.closest("[data-idp-copy]");
      if (copy) {
        var copyFailed = function () { showStatusBanner(statusOf(card), tr("console.js.admin.idp.copy_failed"), true); };
        // The clipboard is there only on an https page (or localhost).
        if (!navigator.clipboard) copyFailed();
        else navigator.clipboard.writeText(copy.getAttribute("data-idp-copy")).then(function () { showStatusBanner(statusOf(card), tr("console.js.admin.idp.copied"), false); }, copyFailed);
        return;
      }
      if (!card) return;
      var id = card.getAttribute("data-idp-entry");
      var checkButton = ev.target.closest("[data-idp-check]");
      if (busy && !checkButton) return;
      if (ev.target.closest("[data-idp-remove]")) {
        saveList(entries.filter(function (entry) { return entry.id !== id; }), tr("console.js.admin.idp.removed") + " " + id, id);
        return;
      }
      if (ev.target.closest("[data-idp-secret-remove]")) {
        secretRequest(card, id, "DELETE", undefined, tr("console.js.admin.idp.secret_removed"));
        return;
      }
      if (checkButton) {
        // The check can take some seconds: one check at a time for an entry.
        checkButton.disabled = true;
        send("POST", "/api/admin/idp/" + encodeURIComponent(id) + "/check").then(function (res) {
          // The cards can be drawn again while the check runs: the result goes into the card that is in the page now.
          var current = cardOf(id);
          if (!current || current.getAttribute("data-idp-entry") !== id) return;
          if (res.status !== 200) {
            showStatusBanner(statusOf(current), tr("console.js.admin.idp.check_failed"), true);
            return;
          }
          var out = current.querySelector("[data-idp-check-result]");
          out.innerHTML = checkResultHtml(res.body);
          out.hidden = false;
        }).catch(function () {
          showStatusBanner(statusOf(cardOf(id)), tr("console.js.admin.idp.save_network_error"), true);
        }).then(function () {
          var button = cardOf(id) ? cardOf(id).querySelector("[data-idp-check]") : null;
          if (button) button.disabled = false;
        });
      }
    });

    host.addEventListener("submit", function (ev) {
      ev.preventDefault();
      if (busy) return;
      var card = ev.target.closest("[data-idp-entry]");
      if (ev.target.matches("[data-idp-orphan-row]")) {
        var fromIssuer = ev.target.getAttribute("data-orphan-issuer") || "";
        var targetId = ev.target.elements.target_entry ? String(ev.target.elements.target_entry.value || "") : "";
        var targetEntry = entries.filter(function (entry) { return entry.id === targetId; })[0];
        if (!fromIssuer || !targetEntry || !window.ClaireUi) return;
        var orphanItem = orphanedIssuers.filter(function (item) { return item.issuer === fromIssuer; })[0];
        var orphanCount = orphanItem ? orphanItem.linked_accounts : 0;
        var esc = window.ClaireUi.esc;
        window.ClaireUi.openDialog({
          title: tr("console.js.admin.idp.orphaned.confirm_title"),
          icon: "alert",
          bodyHtml: '<div class="claire-note warn"><span>' + esc(tr("console.js.admin.idp.orphaned.confirm_warn", { from_issuer: fromIssuer, to_issuer: targetEntry.issuer, target: targetEntry.display_name + " (" + targetEntry.id + ")", count: orphanCount })) + "</span></div>" +
            "<p>" + esc(tr("console.js.admin.idp.orphaned.confirm_detail")) + "</p>",
          submitLabel: tr("console.js.admin.idp.orphaned.confirm_submit"),
          onSubmit: function () {
            migrateIssuer(targetEntry.id, fromIssuer);
            return true;
          }
        });
        return;
      }
      if (ev.target.matches("[data-idp-add]")) {
        // A new entry is off: the administrator sets its secret and checks it, then turns it on. The sign-in page shows only an entry that is on.
        var added = readFields(ev.target, { enabled: false, allow_signup: false, trusted_signup: false });
        if (entries.some(function (entry) { return entry.id === added.id; })) {
          showStatusBanner(statusOf(ev.target), tr("console.js.admin.idp.error.duplicate_idp_id"), true);
          return;
        }
        saveList(entries.concat([added]), tr("console.js.admin.idp.added") + " " + added.id, added.id);
        return;
      }
      if (!card) return;
      var id = card.getAttribute("data-idp-entry");
      if (ev.target.matches("[data-idp-secret-form]")) {
        var field = ev.target.elements.client_secret;
        var value = field.value;
        // The field is empty again before the request: the value is not kept in the page.
        field.value = "";
        secretRequest(card, id, "PUT", { client_secret: value }, tr("console.js.admin.idp.secret_saved"));
        return;
      }
      if (ev.target.matches("[data-idp-edit-form]")) {
        var base = entries.filter(function (entry) { return entry.id === id; })[0];
        var edited = readFields(ev.target, base);
        saveList(entries.map(function (entry) { return entry.id === id ? edited : entry; }), tr("console.js.admin.idp.saved"), id);
      }
    });

    render();
  }

  function initAuditSection() {
    var auditTabs = document.getElementById("admin-audit-tabs");
    if (auditTabs && window.ClaireUi) {
      window.ClaireUi.enhance(auditTabs);
    }
    var auditTbody = document.getElementById("pref-mcp-audit-tbody");
    var statusFilter = document.getElementById("admin-mcp-filter-status");
    var toolFilter = document.getElementById("admin-mcp-filter-tool");
    var limitFilter = document.getElementById("admin-mcp-filter-limit");
    var refreshBtn = document.getElementById("admin-mcp-refresh-btn");

    function loadMcpTelemetry() {
      if (!auditTbody) return;
      var params = new URLSearchParams();
      var limitVal = limitFilter && limitFilter.value ? limitFilter.value : "50";
      params.set("limit", limitVal);
      if (statusFilter && statusFilter.value) params.set("status", statusFilter.value);
      if (toolFilter && toolFilter.value.trim()) params.set("tool_name", toolFilter.value.trim());

      fetch("/api/admin/mcp/telemetry?" + params.toString(), {
        method: "GET",
        credentials: "same-origin",
        headers: { "Accept": "application/json" }
      }).then(function (resp) {
        return resp.json().catch(function () { return {}; }).then(function (body) {
          return { status: resp.status, body: body };
        });
      }).then(function (res) {
        if (res.status !== 200 || !res.body || !Array.isArray(res.body.records)) return;
        if (res.body.records.length === 0) {
          auditTbody.innerHTML = '<tr><td colspan="7" style="color:var(--muted);text-align:center;">' + tr("console.js.admin.mcp.audit_empty") + '</td></tr>';
          return;
        }
        auditTbody.innerHTML = res.body.records.map(function (r) {
          return "<tr><td><code>" + escHtml(r.ts || "—") + "</code></td><td><code>" + escHtml(r.call_type || "—") + "</code></td><td><code>" + escHtml(r.tool_name || "—") + '</code></td><td><span class="badge">' + escHtml(r.status) + "</span></td><td>" + escHtml(r.duration_ms) + " ms</td><td>" + escHtml(r.response_bytes || 0) + " B</td><td><code>" + escHtml(r.client_id || "—") + "</code></td></tr>";
        }).join("");
      }).catch(function () {});
    }

    loadMcpTelemetry();
    if (refreshBtn) {
      refreshBtn.addEventListener("click", function () {
        loadMcpTelemetry();
      });
    }
    if (statusFilter) {
      statusFilter.addEventListener("change", function () {
        loadMcpTelemetry();
      });
    }
  }

  // --- /admin/storage: object storage settings and the connection test (FEDERATION_REMOTE_READING_DESIGN.md Section 9.2, unit FP4-1). The server renders the form with the values and the texts; only the changed values go to the server. ---

  // --- /admin/federation, tab "Known servers" (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Sections 10 and 11) ---

  var SERVERS_API = "/api/admin/federation/servers";
  // The filters of GET /api/admin/federation/servers (federation_servers.SERVER_FILTERS), in the order of the chips.
  var SERVER_FILTERS = ["all", "claire", "failing", "unavailable", "limit", "suspend", "unverified"];
  // The number of failed UTC days that makes a server "unavailable" (known_servers.UNAVAILABLE_FAILURE_DAYS).
  var UNAVAILABLE_FAILURE_DAYS = 7;
  // The keys of server_purge.server_counts. A purge deletes the data of each key (design Section 9).
  var SERVER_COUNT_KEYS = ["followers", "following", "timeline_items", "opinions", "reactions", "quote_authorizations", "notifications", "media_entries", "client_tasks", "knowledge_bases", "listed_documents", "kb_followers", "kb_follows", "offers", "grants", "outbox_tasks", "journal_rows", "renditions", "document_copies"];
  // The keys of server_purge.suspend_counts that "suspend" deletes (design Section 8.3), for the domain and each subdomain. The copies of documents in knowledge bases stay (decision A6).
  var SUSPEND_COUNT_KEYS = ["followers", "following", "timeline_items", "opinions", "reactions", "quote_authorizations", "notifications", "media_entries", "knowledge_bases", "listed_documents", "kb_followers"];
  // The numbers of the overview card.
  var OVERVIEW_COUNT_KEYS = ["followers", "following", "timeline_items", "opinions", "media_entries", "media_bytes", "document_copies"];
  var SEVERITIES = ["none", "limit", "suspend"];
  var SEVERITY_TONE = { none: "neutral", limit: "warn", suspend: "danger" };
  var AVAILABILITY_TONE = { available: "ok", failing: "warn", unavailable: "danger" };

  function initKnownServers(host, fmt) {
    var ui = window.ClaireUi;
    var cui = window.ClaireConsoleUI;
    var esc = cui.esc;
    var S = "console.js.admin.federation.servers.";
    var st = { filter: "all", q: "", servers: [], counts: null, next: null, listError: null, selected: "", detail: null, detailError: null, listSeq: 0, searchTimer: 0 };

    var serverUrl = function (domain, tail) { return SERVERS_API + "/" + encodeURIComponent(domain) + (tail || ""); };
    // The text of a failed request: the text of the code for this page ("console.js.admin.federation.code.<code>"), else the shared text of the code.
    var failText = function (r) {
      var code = String((r && r.error) || "");
      if (/^[a-z0-9_]+$/.test(code)) {
        var key = "console.js.admin.federation.code." + code;
        var text = tr(key);
        if (text !== key) return text;
      }
      return ui.errorText(r);
    };
    var countValue = function (counts, key) {
      var n = counts && counts[key] != null ? Number(counts[key]) : 0;
      return key === "media_bytes" ? tr(S + "mib", { value: (n / 1048576).toFixed(1) }) : String(n);
    };
    var software = function (s) { return s.software_name ? s.software_name + (s.software_version ? " " + s.software_version : "") : tr(S + "not_read"); };
    var severityOf = function (s) { return s.moderation ? s.moderation.severity : "none"; };
    var severityLabel = function (severity) { return tr(S + "severity." + severity); };
    // The reason of a refusal: a code of the sidecar (for example "invalidSignature", the catalog key "invalid_signature") or of Claire (for example "blocked_domain").
    var rejectedReason = function (reason) {
      var key = S + "rejected_reason." + String(reason == null ? "" : reason).replace(/[A-Z]/g, function (c) { return "_" + c.toLowerCase(); });
      var text = tr(key);
      return text === key ? fmt.fedCodeText(reason) : text;
    };

    // The badges of a server (design Section 11 item 1): "Claire", the availability when it is not "available", the severity when it is not "none", and "not verified".
    var badges = function (s) {
      var out = [];
      if (s.claire) out.push(cui.pill(tr(S + "badge.claire"), "ap", "", { "data-server-badge": "claire" }));
      if (s.known && s.availability === "failing") out.push(cui.pill(tr(S + "badge.failing", { days: s.delivery_failure_days, total: UNAVAILABLE_FAILURE_DAYS }), "warn", "", { "data-server-badge": "failing" }));
      if (s.known && s.availability === "unavailable") out.push(cui.pill(tr(S + "availability.unavailable"), "danger", "", { "data-server-badge": "unavailable" }));
      var severity = severityOf(s);
      if (severity !== "none") out.push(cui.pill(severityLabel(severity), SEVERITY_TONE[severity], "", { "data-server-badge": severity }));
      if (s.known && !s.verified) out.push(cui.pill(tr(S + "badge.unverified"), "neutral", "", { "data-server-badge": "unverified" }));
      // A domain with a moderation rule and no known server (federation_servers.server_entry).
      if (!s.known) out.push(cui.pill(tr(S + "badge.rule_only"), "prop", "", { "data-server-badge": "rule_only" }));
      return out.join(" ");
    };

    // --- Frame: the toolbar card stays; the chips, the list, and the detail change ---

    host.innerHTML = cui.card({
      id: "admin-servers-toolbar",
      title: tr(S + "title"),
      icon: "server",
      hint: tr(S + "hint"),
      bodyHtml: '<div class="console-form-row">' +
        cui.field({ id: "admin-servers-q", label: tr(S + "search_label"), controlHtml: '<input id="admin-servers-q" type="search" class="pref-input" placeholder="' + esc(tr(S + "search_placeholder")) + '" maxlength="253" autocomplete="off" spellcheck="false"/>' }) +
        '<form id="admin-servers-add-form" class="console-form-row">' +
        cui.field({ id: "admin-servers-add-domain", label: tr(S + "add_label"), controlHtml: '<input id="admin-servers-add-domain" class="pref-input" placeholder="other.example.org" maxlength="253" autocomplete="off" spellcheck="false" required/>' }) +
        cui.btn(tr(S + "add_btn"), { type: "submit", variant: "accent", id: "admin-servers-add-btn" }) +
        "</form></div>" +
        '<fieldset class="claire-chips" id="admin-servers-filters" aria-label="' + esc(tr(S + "filter_label")) + '"></fieldset>'
    }) + '<div class="claire-split" id="admin-servers-split"><div class="claire-list-col" id="admin-servers-list" aria-label="' + esc(tr(S + "list_label")) + '"></div><div class="claire-detail-col" id="admin-servers-detail"></div></div>';
    var filtersEl = host.querySelector("#admin-servers-filters");
    var listEl = host.querySelector("#admin-servers-list");
    var detailEl = host.querySelector("#admin-servers-detail");
    var searchEl = host.querySelector("#admin-servers-q");

    var drawFilters = function () {
      filtersEl.innerHTML = '<legend class="sr-only">' + esc(tr(S + "filter_label")) + "</legend>" + SERVER_FILTERS.map(function (name) {
        var count = st.counts && st.counts[name] != null ? String(st.counts[name]) : "—";
        return '<label class="claire-chip" data-server-filter="' + name + '"><input type="radio" name="admin-servers-filter" value="' + name + '"' + (st.filter === name ? " checked" : "") + "/><span>" + esc(tr(S + "filter." + name)) + ' <b data-server-filter-count="' + name + '">' + esc(count) + "</b></span></label>";
      }).join("");
    };

    var drawList = function () {
      var html = "";
      if (st.listError) html += cui.notice(esc(failText(st.listError)), "danger", "", { "data-servers-error": "" });
      if (!st.servers.length) {
        html += cui.card({ bodyHtml: '<p class="hint" data-servers-empty>' + esc(tr(st.q || st.filter !== "all" ? S + "empty_filtered" : S + "empty")) + "</p>" });
      }
      html += st.servers.map(function (s) {
        return '<button type="button" class="claire-list-item" data-server-pick="' + esc(s.domain) + '"' + (s.domain === st.selected ? ' aria-current="true"' : "") + ">" +
          '<span class="claire-list-item-row"><strong>' + esc(s.domain) + "</strong></span>" +
          '<span class="claire-list-item-sub"><span>' + esc(s.known ? software(s) : tr(S + "rule_only_sub")) + "</span>" + badges(s) + "</span></button>";
      }).join("");
      if (st.next) html += cui.actions(cui.btn(tr(S + "more"), { attrs: { "data-servers-more": "" } }));
      listEl.innerHTML = html;
    };

    // --- Detail: overview, availability, moderation, knowledge federation, purge (design Section 11 item 2) ---

    var overviewCard = function (d) {
      var s = d.server;
      var rows = [];
      if (s.known) {
        rows = [
          { label: tr(S + "field.software"), value: software(s) + (s.claire ? " · " + tr(S + "server_actor_ok") : ""), attrs: { "data-server-field": "software" } },
          { label: tr(S + "field.source"), value: fmt.fedCodeLabel("console.js.admin.federation.known.source.", s.source), attrs: { "data-server-field": "source" } },
          { label: tr(S + "field.created"), value: fmt.fedTime(s.created_at), attrs: { "data-server-field": "created" } },
          { label: tr(S + "field.last_contact"), value: fmt.fedTime(s.last_contact_at), attrs: { "data-server-field": "last_contact" } },
          { label: tr(S + "field.last_rejected"), value: s.last_rejected_at ? tr(S + "rejected_value", { time: fmt.fedTime(s.last_rejected_at), reason: rejectedReason(s.last_rejected_reason), count: s.rejected_count }) : "—", attrs: { "data-server-field": "last_rejected" } },
          { label: tr(S + "field.last_read"), value: fmt.fedTime(s.last_read_at) + (s.read_requested_at ? " · " + tr(S + "read_requested") : ""), attrs: { "data-server-field": "last_read" } }
        ];
      }
      var notes = "";
      if (!s.known) notes += cui.notice(esc(tr(S + "rule_only_note")), "info", "", { "data-server-note": "rule_only" });
      if (s.known && !s.verified) notes += cui.notice(esc(tr(S + "unverified_note")), "warn", "", { "data-server-note": "unverified" });
      if (s.known && s.last_error) notes += cui.notice(esc(tr("console.js.admin.federation.known.error_server", { time: fmt.fedTime(s.last_error_at), error: fmt.fedCodeText(s.last_error) })), "warn", "", { "data-server-note": "read_error", "data-known-code": s.last_error });
      // The sidecar reads no server that is suspended or "unavailable" (design Section 6.4 item 1): the route gives 409 for such a server.
      var readable = s.known && s.status !== "blocked" && s.availability !== "unavailable";
      return cui.card({
        id: "admin-server-overview",
        titleHtml: esc(s.domain),
        badgeHtml: badges(s),
        actionsHtml: readable ? cui.actions(cui.btn(tr(S + "read_now"), { sm: true, id: "admin-server-read", attrs: { "data-server-act": "read" } })) : "",
        bodyHtml: (rows.length ? cui.kv(rows, { "data-server-overview": "" }) : "") + notes +
          cui.statRow(OVERVIEW_COUNT_KEYS.map(function (key) { return { value: countValue(d.counts, key), label: tr(S + "count." + key), attrs: { "data-server-count": key } }; }))
      });
    };

    var availabilityCard = function (d) {
      var s = d.server;
      if (!s.known) return "";
      var state = s.availability;
      var days = Number(s.delivery_failure_days || 0);
      var marks = "";
      for (var i = 0; i < UNAVAILABLE_FAILURE_DAYS; i += 1) marks += '<i class="console-day' + (i < days ? " is-on" : "") + '"></i>';
      var restartedBy = s.delivery_restarted_by ? (s.delivery_restarted_by === "inbound" ? tr(S + "restarted_by.inbound") : tr(S + "restarted_by.admin")) : "";
      var rows = [
        { label: tr(S + "field.failure_days"), valueHtml: '<span class="console-days' + (days >= UNAVAILABLE_FAILURE_DAYS ? " is-full" : "") + '" role="img" aria-label="' + esc(tr(S + "failure_days_label", { days: days, total: UNAVAILABLE_FAILURE_DAYS })) + '">' + marks + "</span> " + esc(tr(S + "failure_days_value", { days: days, total: UNAVAILABLE_FAILURE_DAYS })), attrs: { "data-server-field": "failure_days", "data-failure-days": String(days) } },
        { label: tr(S + "field.last_success"), value: fmt.fedTime(s.delivery_last_success_at), attrs: { "data-server-field": "last_success" } },
        { label: tr(S + "field.failing_since"), value: fmt.fedTime(s.delivery_failing_since) + (s.delivery_last_error ? " · " + tr(S + "last_error", { error: s.delivery_last_error }) : ""), attrs: { "data-server-field": "failing_since" } },
        { label: tr(S + "field.unavailable_at"), value: fmt.fedTime(s.delivery_unavailable_at), attrs: { "data-server-field": "unavailable_at" } },
        { label: tr(S + "field.restarted"), value: s.delivery_restarted_at ? fmt.fedTime(s.delivery_restarted_at) + " · " + restartedBy : "—", attrs: { "data-server-field": "restarted" } }
      ];
      return cui.card({
        id: "admin-server-availability",
        // The detail column is narrow: the card keeps its head above its body, as the other subcards of the detail (console_shell.js splits a card with a heading and controls into two columns).
        split: false,
        title: tr(S + "availability.title"),
        icon: "pulse",
        badgeHtml: cui.pill(tr(S + "availability." + state), AVAILABILITY_TONE[state], "", { "data-server-availability": state }),
        actionsHtml: state === "unavailable" ? cui.actions(cui.btn(tr(S + "restart"), { variant: "accent", sm: true, id: "admin-server-restart", attrs: { "data-server-act": "restart" } })) : "",
        bodyHtml: '<p class="hint">' + esc(tr(S + "availability_text." + state)) + "</p>" + cui.kv(rows) +
          (severityOf(s) === "suspend" ? cui.notice(esc(tr(S + "availability_suspended")), "info") : "")
      });
    };

    // The values of the form of the stored rule, or of no rule. With "suspend" the two options that have no effect are off.
    var storedRule = function (d) {
      var r = d.rule;
      if (!r) return { severity: "none", reject_media: false, reject_reports: false, obfuscate: false, note: "", public_comment: "" };
      var suspend = r.severity === "suspend";
      return { severity: r.severity, reject_media: !suspend && r.reject_media, reject_reports: !suspend && r.reject_reports, obfuscate: r.obfuscate, note: r.note, public_comment: r.public_comment };
    };

    var moderationCard = function (d) {
      var s = d.server;
      var r = storedRule(d);
      var suspend = r.severity === "suspend";
      var applied = s.moderation;
      var radios = SEVERITIES.map(function (severity) {
        return '<label class="console-radio-opt has-desc" data-severity-option="' + severity + '"><input type="radio" name="severity" value="' + severity + '"' + (r.severity === severity ? " checked" : "") + "/><span><strong>" + esc(severityLabel(severity)) + '</strong><small class="console-field-hint">' + esc(tr(S + "severity_desc." + severity)) + "</small></span></label>";
      }).join("");
      var options = cui.toggleRow({ id: "admin-server-reject-media", label: tr(S + "option.reject_media"), desc: tr(S + "option.reject_media_desc"), checked: r.reject_media, disabled: suspend, attrs: { name: "reject_media", "data-moderation-option": "reject_media" } }) +
        cui.toggleRow({ id: "admin-server-reject-reports", label: tr(S + "option.reject_reports"), desc: tr(S + "option.reject_reports_desc") + " " + tr(S + "option.reject_reports_now"), checked: r.reject_reports, disabled: suspend, attrs: { name: "reject_reports", "data-moderation-option": "reject_reports" } }) +
        cui.toggleRow({ id: "admin-server-obfuscate", label: tr(S + "option.obfuscate"), descHtml: esc(tr(S + "option.obfuscate_desc")) + ' <code class="pref-mono" data-obfuscated-domain>' + esc(d.obfuscated_domain) + "</code> " + esc(tr(S + "option.obfuscate_no_list")), checked: r.obfuscate, attrs: { name: "obfuscate", "data-moderation-option": "obfuscate" } });
      var parentNote = applied && applied.domain !== s.domain ? cui.notice(esc(tr(S + "rule_of_parent", { domain: applied.domain, severity: severityLabel(applied.severity) })), "warn", "", { "data-server-note": "parent_rule" }) : "";
      return '<form class="console-subcard no-split" id="admin-server-moderation" novalidate>' +
        '<div class="console-card-head"><h2>' + cui.icon("shield") + " " + esc(tr(S + "moderation.title")) + " " + cui.pill(severityLabel(d.rule ? d.rule.severity : "none"), SEVERITY_TONE[d.rule ? d.rule.severity : "none"], "", { "data-server-severity": d.rule ? d.rule.severity : "none" }) + "</h2></div>" +
        parentNote +
        '<fieldset class="console-fieldset" id="admin-server-severity"><legend>' + esc(tr(S + "moderation.severity")) + '</legend><div class="console-radio-list">' + radios + "</div></fieldset>" +
        "<div>" + options + "</div>" +
        cui.field({ id: "admin-server-note", label: tr(S + "moderation.note"), controlHtml: '<textarea id="admin-server-note" name="note" class="console-textarea" rows="2" maxlength="200">' + esc(r.note) + "</textarea>" }) +
        cui.field({ id: "admin-server-public-comment", label: tr(S + "moderation.public_comment"), hint: tr(S + "moderation.public_comment_hint"), controlHtml: '<input id="admin-server-public-comment" name="public_comment" class="pref-input" maxlength="200" autocomplete="off" value="' + esc(r.public_comment) + '"/>' }) +
        cui.actions(cui.btn(tr(S + "moderation.save"), { type: "submit", variant: "accent", id: "admin-server-moderation-save", disabled: true }) +
          (d.rule ? cui.btn(tr(S + "moderation.remove"), { id: "admin-server-moderation-remove", attrs: { "data-server-act": "remove-rule" } }) : "") +
          '<span class="hint">' + esc(tr(S + "moderation.scope")) + "</span>") +
        "</form>";
    };

    var knowledgeCard = function (d) {
      var s = d.server;
      var k = d.knowledge;
      if (!k) {
        return cui.card({ id: "admin-server-knowledge", title: tr(S + "knowledge.title"), icon: "share", bodyHtml: '<p class="hint" data-server-knowledge="none">' + esc(tr(S + "knowledge.not_claire")) + "</p>" });
      }
      var kbRead = k.kb_read || null;
      var severity = severityOf(s);
      var rows = [
        { label: tr(S + "knowledge.server_actor"), value: s.server_actor || "—", attrs: { "data-server-field": "server_actor" } },
        { label: tr("console.js.admin.federation.known.field.kb_count"), value: k.kb_count == null ? "—" : String(k.kb_count), attrs: { "data-server-field": "kb_count" } },
        { label: tr("console.js.admin.federation.known.field.kb_read"), value: fmt.fedTime(kbRead && kbRead.last_read_at) + (kbRead && kbRead.last_read_at ? " (" + tr("console.js.admin.federation.known.kb_read_result", { stored: kbRead.stored, refused: kbRead.refused }) + ")" : ""), attrs: { "data-server-field": "kb_read" } },
        // The root page shows only the Claire servers without a rule "limit" or "suspend" (design Section 6.6, SD3).
        { label: tr(S + "knowledge.root_page"), value: severity === "none" ? tr(S + "knowledge.root_page_shown") : tr(S + "knowledge.root_page_hidden", { severity: severityLabel(severity) }), attrs: { "data-server-field": "root_page" } }
      ];
      var notes = [];
      if (kbRead && kbRead.last_error) notes.push([tr("console.js.admin.federation.known.error_kb_read", { time: fmt.fedTime(kbRead.last_error_at), error: fmt.fedCodeText(kbRead.last_error) }), kbRead.last_error]);
      if (kbRead && kbRead.refused_code) notes.push([tr("console.js.admin.federation.known.error_refused", { count: kbRead.refused, code: fmt.fedCodeText(kbRead.refused_code) }), kbRead.refused_code]);
      return cui.card({
        id: "admin-server-knowledge",
        title: tr(S + "knowledge.title"),
        icon: "share",
        badgeHtml: cui.pill(tr(S + "badge.claire"), "ap"),
        bodyHtml: cui.kv(rows, { "data-server-knowledge": "claire" }) +
          notes.map(function (pair) { return cui.notice(esc(pair[0]), "warn", "", { "data-known-error": "", "data-known-code": pair[1] }); }).join("") +
          // The shared knowledge bases of the server from the store of remote knowledge bases. The name is the link to the page on that server.
          ui.renderTable({
            caption: tr("console.js.admin.federation.known.kbs_caption", { domain: s.domain }),
            emptyText: tr("console.js.admin.federation.known.kbs_empty"),
            columns: [
              { label: ui.t("kb.dlg.col_kb"), render: function (kb) { return /^https?:\/\//i.test(String(kb.url || "")) ? '<a href="' + esc(kb.url) + '" target="_blank" rel="noopener noreferrer">' + esc(kb.label) + "</a>" : esc(kb.label); } },
              { label: ui.t("kb.knowledge_type.label"), render: function (kb) { return esc(ui.t(kb.knowledge_type === "fictional" ? "kb.knowledge_type.fictional" : "kb.knowledge_type.real")); } },
              { label: ui.t("kb.dlg.col_docs"), render: function (kb) { return esc(kb.documents == null ? "—" : kb.documents); } },
              { label: ui.t("kb.dlg.col_entities"), render: function (kb) { return esc(kb.entities == null ? "—" : kb.entities); } },
              { label: ui.t("kb.dlg.col_relations"), render: function (kb) { return esc(kb.relations == null ? "—" : kb.relations); } }
            ],
            rows: k.kbs || []
          })
      });
    };

    // The list of the data that an action deletes, with the numbers of server_purge.server_counts.
    var deletionList = function (counts, keys, attr) {
      return '<ul class="console-steps" ' + attr + ">" + keys.map(function (key) {
        return '<li data-deleted-key="' + key + '">' + esc(tr(S + "count." + key)) + ": <b>" + esc(countValue(counts, key)) + "</b>" + (key === "media_entries" ? " (" + esc(countValue(counts, "media_bytes")) + ")" : "") + "</li>";
      }).join("") + "</ul>";
    };

    var purgeCard = function (d) {
      return cui.card({
        id: "admin-server-purge",
        title: tr(S + "purge.title"),
        icon: "trash",
        actionsHtml: cui.actions(cui.btn(tr(S + "purge.open"), { variant: "danger", sm: true, id: "admin-server-purge-open", attrs: { "data-server-act": "purge" } })),
        bodyHtml: '<p class="hint">' + esc(tr(S + "purge.text")) + "</p>" + deletionList(d.counts, SERVER_COUNT_KEYS, "data-purge-counts")
      });
    };

    var drawDetail = function () {
      if (!st.selected) {
        detailEl.innerHTML = cui.card({ bodyHtml: '<p class="hint" data-server-none>' + esc(tr(S + "select")) + "</p>" });
        return;
      }
      if (st.detailError) {
        detailEl.innerHTML = cui.card({ titleHtml: esc(st.selected), bodyHtml: cui.notice(esc(failText(st.detailError)), "danger", "", { "data-server-error": "" }) });
        return;
      }
      if (!st.detail) {
        detailEl.innerHTML = cui.card({ titleHtml: esc(st.selected), bodyHtml: '<p class="hint">' + esc(tr(S + "loading")) + "</p>" });
        return;
      }
      var d = st.detail;
      detailEl.innerHTML = overviewCard(d) + availabilityCard(d) + moderationCard(d) + knowledgeCard(d) + purgeCard(d);
      ui.enhance(detailEl);
    };

    // --- Requests ---

    var loadDetail = function () {
      var domain = st.selected;
      st.detail = null;
      st.detailError = null;
      drawDetail();
      if (!domain) return Promise.resolve();
      // GET …/servers/{domain} gives {"server", "rule", "obfuscated_domain", "counts", "suspend_counts", "knowledge"} (federation_servers.py, server_get).
      return ui.request(serverUrl(domain)).then(function (r) {
        if (domain !== st.selected) return;
        st.detail = r.ok ? r.data : null;
        st.detailError = r.ok ? null : r;
        drawDetail();
      });
    };

    // GET /api/admin/federation/servers?filter=&q=&cursor= gives {"servers", "counts", "filter", "next_cursor"}. "more" is true for the next page.
    var loadList = function (more) {
      st.listSeq += 1;
      var seq = st.listSeq;
      var params = ["filter=" + encodeURIComponent(st.filter)];
      if (st.q) params.push("q=" + encodeURIComponent(st.q));
      if (more && st.next) params.push("cursor=" + encodeURIComponent(st.next));
      return ui.request(SERVERS_API + "?" + params.join("&")).then(function (r) {
        if (seq !== st.listSeq) return null;
        st.listError = r.ok ? null : r;
        if (r.ok && r.data) {
          st.servers = more ? st.servers.concat(r.data.servers || []) : (r.data.servers || []);
          st.counts = r.data.counts || null;
          st.next = r.data.next_cursor || null;
        } else if (!more) {
          st.servers = [];
          st.next = null;
        }
        var keep = st.servers.some(function (s) { return s.domain === st.selected; });
        drawFilters();
        if (more && keep) {
          drawList();
          return null;
        }
        if (!keep) st.selected = st.servers.length ? String(st.servers[0].domain) : "";
        drawList();
        return loadDetail();
      });
    };

    // Send a change. The request helper opens the step-up dialog for 401 "reauth_required" and sends the change again.
    var change = function (button, method, url, body) {
      if (button) button.disabled = true;
      return ui.request(url, { method: method, body: body }).then(function (r) {
        if (button && button.isConnected) button.disabled = false;
        if (!r.ok) ui.toast(failText(r), "danger");
        return r;
      });
    };
    var deletedTotal = function (deleted) {
      var total = 0;
      Object.keys(deleted || {}).forEach(function (key) { total += Number(deleted[key]) || 0; });
      return total;
    };

    var formRule = function (form) {
      var severity = form.elements.severity.value;
      var suspend = severity === "suspend";
      return {
        severity: severity,
        reject_media: !suspend && form.elements.reject_media.checked,
        reject_reports: !suspend && form.elements.reject_reports.checked,
        obfuscate: form.elements.obfuscate.checked,
        note: form.elements.note.value.trim(),
        public_comment: form.elements.public_comment.value.trim()
      };
    };

    var syncModerationForm = function (form) {
      if (!st.detail) return;
      var suspend = form.elements.severity.value === "suspend";
      ["reject_media", "reject_reports"].forEach(function (name) {
        var input = form.elements[name];
        input.disabled = suspend;
        if (suspend) input.checked = false;
      });
      var save = form.querySelector("#admin-server-moderation-save");
      if (save) save.disabled = JSON.stringify(formRule(form)) === JSON.stringify(storedRule(st.detail));
    };

    // PUT …/moderation gives {"domain", "before", "after", "deleted", "media_files_deleted", "server"}.
    var saveRule = function (form, rule) {
      var domain = st.detail.server.domain;
      change(form.querySelector("#admin-server-moderation-save"), "PUT", serverUrl(domain, "/moderation"), rule).then(function (r) {
        if (!r.ok) return;
        var data = r.data || {};
        var total = deletedTotal(data.deleted);
        ui.toast(tr(data.after ? S + "moderation.saved" : S + "moderation.saved_none", { domain: domain }) + (data.deleted ? " " + tr(S + "deleted_summary", { count: total, files: data.media_files_deleted || 0 }) : ""), "ok");
        loadList(false);
      });
    };

    var confirmSuspend = function (form, rule) {
      var d = st.detail;
      var bodyHtml = "<p>" + esc(tr(S + "suspend.intro", { domain: d.server.domain })) + "</p>" + deletionList(d.suspend_counts, SUSPEND_COUNT_KEYS, "data-suspend-counts") + cui.notice(esc(tr(S + "suspend.copies_stay")), "info");
      ui.openDialog({
        title: tr(S + "suspend.title", { domain: d.server.domain }),
        icon: "block",
        bodyHtml: bodyHtml,
        danger: true,
        submitLabel: tr(S + "suspend.submit"),
        onOpen: function (dlg, _body, submitBtn) {
          dlg.id = "admin-server-suspend-dialog";
          if (submitBtn) submitBtn.id = "admin-server-suspend-confirm";
        }
      }).then(function (choice) {
        if (choice === "confirm") saveRule(form, rule);
      });
    };

    var openPurge = function () {
      var d = st.detail;
      var domain = d.server.domain;
      var bodyHtml = "<p>" + esc(tr(S + "purge.intro", { domain: domain })) + "</p>" + deletionList(d.counts, SERVER_COUNT_KEYS, "data-purge-dialog-counts") +
        cui.notice(esc(tr(S + "purge.rule_stays")), "info") +
        cui.field({ id: "admin-server-purge-confirm", label: tr(S + "purge.confirm_label"), controlHtml: '<input id="admin-server-purge-confirm" class="pref-input" autocomplete="off" spellcheck="false" placeholder="' + esc(domain) + '"/>' });
      // The text that the admin typed in the dialog.
      var typed = "";
      ui.openDialog({
        title: tr(S + "purge.dialog_title", { domain: domain }),
        icon: "trash",
        bodyHtml: bodyHtml,
        danger: true,
        submitLabel: tr(S + "purge.submit"),
        onOpen: function (dlg, body, submitBtn) {
          dlg.id = "admin-server-purge-dialog";
          if (!submitBtn) return;
          submitBtn.id = "admin-server-purge-go";
          // The button is active only when the typed text is the domain.
          submitBtn.disabled = true;
          var input = body.querySelector("#admin-server-purge-confirm");
          input.addEventListener("input", function () {
            typed = input.value.trim().toLowerCase();
            submitBtn.disabled = typed !== domain;
          });
        }
      }).then(function (choice) {
        if (choice !== "confirm") return;
        // POST …/purge with {"confirm": "<the typed domain>"} gives {"purged", "domain", "deleted", "media_files_deleted", "rule"}. The server compares the typed text with the domain again.
        change(null, "POST", serverUrl(domain, "/purge"), { confirm: typed }).then(function (r) {
          if (!r.ok) return;
          var data = r.data || {};
          ui.toast(tr(S + "purge.done", { domain: domain }) + " " + tr(S + "deleted_summary", { count: deletedTotal(data.deleted), files: data.media_files_deleted || 0 }), "ok");
          if (!data.rule && st.selected === domain) st.selected = "";
          loadList(false);
        });
      });
    };

    var removeRule = function (button) {
      var domain = st.detail.server.domain;
      ui.openDialog({
        title: tr(S + "moderation.remove_title", { domain: domain }),
        bodyHtml: "<p>" + esc(tr(S + "moderation.remove_text")) + "</p>",
        submitLabel: tr(S + "moderation.remove"),
        onOpen: function (dlg) { dlg.id = "admin-server-remove-rule-dialog"; }
      }).then(function (choice) {
        if (choice !== "confirm") return;
        // DELETE …/moderation gives {"removed", "domain", "before"}.
        change(button, "DELETE", serverUrl(domain, "/moderation")).then(function (r) {
          if (!r.ok) return;
          ui.toast(tr(S + "moderation.removed", { domain: domain }), "ok");
          loadList(false);
        });
      });
    };

    // --- Events (delegated: the content of the host changes) ---

    host.addEventListener("click", function (ev) {
      var pick = ev.target.closest("[data-server-pick]");
      if (pick) {
        st.selected = pick.getAttribute("data-server-pick");
        listEl.querySelectorAll("[data-server-pick]").forEach(function (item) {
          if (item.getAttribute("data-server-pick") === st.selected) item.setAttribute("aria-current", "true");
          else item.removeAttribute("aria-current");
        });
        loadDetail();
        return;
      }
      var more = ev.target.closest("[data-servers-more]");
      if (more) {
        more.disabled = true;
        loadList(true);
        return;
      }
      var act = ev.target.closest("[data-server-act]");
      if (!act || !st.detail) return;
      var domain = st.detail.server.domain;
      var name = act.getAttribute("data-server-act");
      if (name === "read") {
        // POST …/read with {} gives {"server"}.
        change(act, "POST", serverUrl(domain, "/read"), {}).then(function (r) {
          if (!r.ok) return;
          ui.toast(tr(S + "read_done", { domain: domain }), "ok");
          loadDetail();
        });
      } else if (name === "restart") {
        // POST …/delivery-restart with {} gives {"server"}; 409 "not_unavailable" when the state changed.
        change(act, "POST", serverUrl(domain, "/delivery-restart"), {}).then(function (r) {
          if (r.ok) ui.toast(tr(S + "restart_done", { domain: domain }), "ok");
          loadList(false);
        });
      } else if (name === "purge") {
        openPurge();
      } else if (name === "remove-rule") {
        removeRule(act);
      }
    });

    host.addEventListener("change", function (ev) {
      if (ev.target.name === "admin-servers-filter") {
        st.filter = ev.target.value;
        loadList(false);
        return;
      }
      var form = ev.target.closest("#admin-server-moderation");
      if (form) syncModerationForm(form);
    });

    host.addEventListener("input", function (ev) {
      if (ev.target === searchEl) {
        clearTimeout(st.searchTimer);
        st.searchTimer = setTimeout(function () {
          st.q = searchEl.value.trim().toLowerCase();
          loadList(false);
        }, 250);
        return;
      }
      var form = ev.target.closest("#admin-server-moderation");
      if (form) syncModerationForm(form);
    });

    host.addEventListener("submit", function (ev) {
      var form = ev.target;
      if (form.id === "admin-servers-add-form") {
        ev.preventDefault();
        var input = form.querySelector("#admin-servers-add-domain");
        var value = input.value.trim();
        if (!value) return;
        // POST /api/admin/federation/servers with {"domain"} gives {"server", "created"}: 201 for a new server, 200 for a known server.
        change(form.querySelector("#admin-servers-add-btn"), "POST", SERVERS_API, { domain: value }).then(function (r) {
          if (!r.ok) return;
          var added = String((r.data && r.data.server && r.data.server.domain) || value);
          ui.toast(tr(r.data && r.data.created ? "console.js.admin.federation.known.added" : "console.js.admin.federation.known.already", { domain: added }), "ok");
          input.value = "";
          searchEl.value = "";
          st.q = "";
          st.filter = "all";
          st.selected = added;
          loadList(false);
        });
        return;
      }
      if (form.id === "admin-server-moderation") {
        ev.preventDefault();
        if (!st.detail) return;
        var rule = formRule(form);
        // A change to "suspend" asks for a confirmation that lists what is deleted (design Section 11 item 2).
        if (rule.severity === "suspend" && storedRule(st.detail).severity !== "suspend") confirmSuspend(form, rule);
        else saveRule(form, rule);
      }
    });

    drawFilters();
    drawList();
    drawDetail();
    loadList(false);

    return {
      selectDomain: function (domain) {
        var d = String(domain || "").trim().toLowerCase();
        if (!d) return;
        st.filter = "all";
        st.q = d;
        st.selected = d;
        if (searchEl) searchEl.value = d;
        var addEl = host.querySelector("#admin-servers-add-domain");
        if (addEl) addEl.value = d;
        drawFilters();
        loadList(false);
      }
    };
  }

  function initStorageSection() {
    var form = document.getElementById("admin-storage-form");
    var result = document.getElementById("admin-storage-result");
    var testBtn = document.getElementById("admin-storage-test");
    var testState = document.getElementById("admin-storage-test-state");
    if (!form) return;

    function msg(name) { return form.getAttribute("data-msg-" + name) || ""; }

    function setResult(text, isError) {
      if (!result) return;
      result.textContent = text;
      result.setAttribute("data-state", isError ? "error" : "ok");
    }

    function send(method, url, payload) {
      var init = { method: method, credentials: "same-origin", headers: { "Accept": "application/json" } };
      if (payload !== undefined) {
        init.headers["Content-Type"] = "application/json";
        init.body = JSON.stringify(payload);
      }
      return fetch(url, init).then(function (resp) {
        return resp.json().catch(function () { return null; }).then(function (body) {
          return { ok: resp.ok, status: resp.status, body: body };
        });
      });
    }

    // Sends a change. When the server asks for recent authentication, the shared dialog opens and the change is sent again after it.
    function sendChange(method, url, payload, onDone) {
      var attempt = function () {
        send(method, url, payload).then(function (res) {
          if (res.status === 401 && res.body && res.body.error === "reauth_required") {
            setResult(msg("reauth"), true);
            openReauthModal(attempt);
            return;
          }
          onDone(res);
        }).catch(function () {
          setResult(msg("network"), true);
        });
      };
      attempt();
    }

    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      var update = {};
      var fields = form.querySelectorAll("[data-storage-initial]");
      Array.prototype.forEach.call(fields, function (field) {
        if (field.disabled || String(field.value) === field.getAttribute("data-storage-initial")) return;
        update[field.name] = field.value;
      });
      if (!Object.keys(update).length) {
        setResult(msg("nochange"), false);
        return;
      }
      sendChange("PUT", "/api/admin/storage", update, function (res) {
        if (!res.ok) {
          var detail = res.body && typeof res.body.detail === "string" ? " " + res.body.detail : "";
          setResult(msg("failed") + detail, true);
          return;
        }
        Array.prototype.forEach.call(fields, function (field) {
          if (field.name === "secret_key") {
            if (field.value) field.setAttribute("placeholder", "••••••••");
            field.value = "";
            return;
          }
          field.setAttribute("data-storage-initial", String(field.value));
        });
        setResult(msg("saved"), false);
      });
    });

    if (testBtn) {
      testBtn.addEventListener("click", function () {
        testBtn.disabled = true;
        setResult(msg("testing"), false);
        sendChange("POST", "/api/admin/storage/test", {}, function (res) {
          testBtn.disabled = false;
          if (res.status === 409) {
            setResult(msg("not_configured"), true);
            return;
          }
          var test = res.body && res.body.test;
          if (!res.ok || !test) {
            setResult(msg("failed"), true);
            return;
          }
          if (testState) {
            testState.textContent = "";
            var badge = document.createElement("span");
            badge.className = test.ok ? "badge badge-enabled" : "badge badge-disabled";
            badge.setAttribute("data-storage-test-state", test.ok ? "ok" : "failed");
            badge.textContent = test.ok ? msg("test_ok") : msg("test_failed") + " " + String(test.failed_operation || "");
            testState.appendChild(badge);
          }
          if (test.ok) setResult(msg("test_ok"), false);
          else setResult(msg("test_failed") + " " + String(test.failed_operation || "") + (test.detail ? " (" + test.detail + ")" : ""), true);
        });
      });
    }
  }

  // --- /admin/translation: the translation service of the server (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md unit FNU4). The server renders the form with the values and the texts; only the changed values go to the server. ---
  function initTranslationSection() {
    var form = document.getElementById("admin-translation-form");
    var result = document.getElementById("admin-translation-result");
    var testBtn = document.getElementById("admin-translation-test");
    var testState = document.getElementById("admin-translation-test-state");
    if (!form) return;

    function msg(name) { return form.getAttribute("data-msg-" + name) || ""; }

    function setResult(text, isError) {
      if (!result) return;
      result.textContent = text;
      result.setAttribute("data-state", isError ? "error" : "ok");
    }

    // Sends a change. When the server asks for recent authentication, the shared dialog opens and the change is sent again after it.
    function sendChange(method, url, payload, onDone) {
      var attempt = function () {
        fetch(url, { method: method, credentials: "same-origin", headers: { "Accept": "application/json", "Content-Type": "application/json" }, body: JSON.stringify(payload) }).then(function (resp) {
          return resp.json().catch(function () { return null; }).then(function (body) {
            if (resp.status === 401 && body && body.error === "reauth_required") {
              setResult(msg("reauth"), true);
              openReauthModal(attempt);
              return;
            }
            onDone({ ok: resp.ok, status: resp.status, body: body });
          });
        }).catch(function () {
          setResult(msg("network"), true);
        });
      };
      attempt();
    }

    // The fields that the selected service uses: the key for the three hosted services and optionally for LibreTranslate, the address for LibreTranslate, the region for Azure.
    function showFields() {
      var provider = form.elements.provider.value;
      var visible = { api_key: provider !== "none", endpoint: provider === "libretranslate", region: provider === "azure", daily_characters: provider !== "none" };
      Object.keys(visible).forEach(function (name) {
        var field = form.elements[name];
        var row = field ? field.closest(".console-field") : null;
        if (row) row.hidden = !visible[name];
      });
    }

    form.elements.provider.addEventListener("change", showFields);
    showFields();

    form.addEventListener("submit", function (ev) {
      ev.preventDefault();
      var update = {};
      var fields = form.querySelectorAll("[data-translation-initial]");
      Array.prototype.forEach.call(fields, function (field) {
        if (String(field.value) === field.getAttribute("data-translation-initial")) return;
        update[field.name] = field.name === "daily_characters" ? Number(field.value) : field.value;
      });
      if (!Object.keys(update).length) {
        setResult(msg("nochange"), false);
        return;
      }
      sendChange("PUT", "/api/admin/translation", update, function (res) {
        if (!res.ok) {
          var detail = res.body && typeof res.body.detail === "string" ? " " + res.body.detail : "";
          setResult(msg("failed") + detail, true);
          return;
        }
        var view = res.body && res.body.translation ? res.body.translation : {};
        Array.prototype.forEach.call(fields, function (field) {
          if (field.name === "api_key") {
            field.setAttribute("placeholder", view.api_key_set ? "••••••••" : "");
            field.value = "";
            return;
          }
          field.setAttribute("data-translation-initial", String(field.value));
        });
        var badge = document.querySelector('[data-translation-field="provider"]');
        var option = form.elements.provider.options[form.elements.provider.selectedIndex];
        if (badge && option) {
          badge.textContent = option.textContent;
          badge.className = "badge " + (form.elements.provider.value === "none" ? "badge-disabled" : "badge-enabled");
        }
        setResult(msg("saved"), false);
      });
    });

    if (testBtn) {
      testBtn.addEventListener("click", function () {
        testBtn.disabled = true;
        setResult(msg("testing"), false);
        sendChange("POST", "/api/admin/translation/test", {}, function (res) {
          testBtn.disabled = false;
          if (res.status === 409) {
            setResult(msg("not_configured"), true);
            return;
          }
          var test = res.body && res.body.test;
          if (!res.ok || !test) {
            setResult(msg("failed"), true);
            return;
          }
          if (testState) {
            testState.textContent = "";
            var badge = document.createElement("span");
            badge.className = test.ok ? "badge badge-enabled" : "badge badge-disabled";
            badge.setAttribute("data-translation-test-state", test.ok ? "ok" : "failed");
            badge.textContent = test.ok ? msg("passed") : msg("test_failed") + " " + String(test.error_code || "");
            testState.appendChild(badge);
          }
          if (test.ok) {
            // The server gives the translated sample as plain text.
            setResult(msg("test_ok") + " " + String(test.translated || ""), false);
          } else {
            setResult(msg("test_failed") + " " + String(test.error_code || "") + (test.detail ? " (" + test.detail + ")" : ""), true);
          }
        });
      });
    }
  }

  // --- /admin/plugins: switch plugins on and off (docs/implementation/INGESTION.md section 2.2). The server renders the table, the texts, and the dialog content of each plugin; switching on sends the digest that the administrator saw and the enabled plugins of the overlap group (replace). ---

  function initPluginsSection() {
    var policyCard = document.getElementById("admin-plugins-policy");
    var policyResult = document.getElementById("admin-plugins-policy-result");
    var autoEnableInput = document.getElementById("admin-plugins-auto-enable");
    var submissionPolicySelect = document.getElementById("admin-plugins-submission-policy");
    var autoReviewInput = document.getElementById("admin-plugins-auto-review");
    var autoActivateInput = document.getElementById("admin-plugins-auto-activate");

    function savePolicy(payload, control, onRevert, successMsgAttr) {
      if (control) control.disabled = true;
      fetch("/api/admin/plugins", {
        method: "PUT",
        credentials: "same-origin",
        headers: { "Accept": "application/json", "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      }).then(function (resp) {
        return resp.json().catch(function () { return null; }).then(function (body) {
          if (!resp.ok) {
            if (onRevert) onRevert();
            if (control) control.disabled = false;
            if (policyResult && policyCard) {
              policyResult.textContent = (body && body.detail) || policyCard.getAttribute("data-msg-failed") || "";
            }
            return;
          }
          if (body && Array.isArray(body.enabled_plugins) && body.enabled_plugins.length > 0) {
            window.location.reload();
            return;
          }
          if (control) control.disabled = false;
          if (policyResult && policyCard) {
            policyResult.textContent = policyCard.getAttribute(successMsgAttr) || policyCard.getAttribute("data-msg-policy-saved") || "";
          }
        });
      }).catch(function () {
        if (onRevert) onRevert();
        if (control) control.disabled = false;
        if (policyResult && policyCard) {
          policyResult.textContent = policyCard.getAttribute("data-msg-network") || "";
        }
      });
    }

    if (policyCard && autoEnableInput) {
      autoEnableInput.addEventListener("change", function () {
        var desired = Boolean(autoEnableInput.checked);
        savePolicy(
          { auto_enable_new: desired },
          autoEnableInput,
          function () { autoEnableInput.checked = !desired; },
          desired ? "data-msg-saved-on" : "data-msg-saved-off"
        );
      });
    }
    if (policyCard && submissionPolicySelect) {
      var prevSubPolicy = submissionPolicySelect.value;
      submissionPolicySelect.addEventListener("change", function () {
        var desired = submissionPolicySelect.value;
        var revertTo = prevSubPolicy;
        savePolicy(
          { agent_adapter_submission_policy: desired },
          submissionPolicySelect,
          function () { submissionPolicySelect.value = revertTo; },
          "data-msg-policy-saved"
        );
        prevSubPolicy = desired;
      });
    }
    if (policyCard && autoReviewInput) {
      autoReviewInput.addEventListener("change", function () {
        var desired = Boolean(autoReviewInput.checked);
        savePolicy(
          { auto_review_submitted_adapters: desired },
          autoReviewInput,
          function () { autoReviewInput.checked = !desired; },
          "data-msg-policy-saved"
        );
      });
    }
    if (policyCard && autoActivateInput) {
      autoActivateInput.addEventListener("change", function () {
        var desired = Boolean(autoActivateInput.checked);
        savePolicy(
          { auto_activate_reviewed_adapters: desired },
          autoActivateInput,
          function () { autoActivateInput.checked = !desired; },
          "data-msg-policy-saved"
        );
      });
    }

    var subCard = document.getElementById("admin-plugin-submissions-card");
    var subResult = document.getElementById("admin-plugin-submissions-result");
    var subDialog = document.getElementById("admin-plugin-submission-dialog");
    var subDialogTitle = document.getElementById("admin-plugin-submission-dialog-title");
    var subDialogBody = document.getElementById("admin-plugin-submission-dialog-body");
    var rejectDialog = document.getElementById("admin-plugin-submission-reject-dialog");
    var rejectTitle = document.getElementById("admin-plugin-submission-reject-title");
    var rejectReasonInput = document.getElementById("admin-plugin-submission-reject-reason");

    function subMsg(name) {
      return subCard ? (subCard.getAttribute("data-msg-" + name) || "") : "";
    }

    function subLabel(name) {
      return subCard ? (subCard.getAttribute("data-label-" + name) || name) : name;
    }

    function setSubResult(text) {
      if (subResult) subResult.textContent = text;
    }

    function appendSectionHeading(container, text) {
      var h = document.createElement("h3");
      h.style.margin = "0";
      h.style.fontSize = "13px";
      h.textContent = text;
      container.appendChild(h);
    }

    function appendPre(container, text) {
      var pre = document.createElement("pre");
      pre.className = "pref-mono";
      pre.style.margin = "0";
      pre.style.padding = "8px";
      pre.style.overflowX = "auto";
      pre.style.whiteSpace = "pre-wrap";
      pre.style.fontSize = "12px";
      pre.textContent = text;
      container.appendChild(pre);
    }

    function renderSubmissionDetail(detail) {
      if (!subDialog || !subDialogTitle || !subDialogBody) return;
      var tpl = subDialog.getAttribute("data-title-template") || "{id}";
      subDialogTitle.textContent = tpl.replace("{id}", detail.submission_id || "");
      var nodes = [];
      var frag = document.createDocumentFragment();

      appendSectionHeading(frag, subLabel("metadata"));
      var dl = document.createElement("dl");
      dl.className = "console-kv";
      var pairs = [
        ["ID", detail.submission_id || "-"],
        ["Plugin", (detail.plugin_id || "-") + (detail.revision != null ? " (r" + detail.revision + ")" : "")],
        [subLabel("failed-url"), detail.failed_url || "-"],
        [subLabel("digest"), detail.digest || "-"],
        [subLabel("summary"), detail.summary || "-"]
      ];
      pairs.forEach(function (pair) {
        var dt = document.createElement("dt");
        dt.textContent = pair[0];
        var dd = document.createElement("dd");
        dd.textContent = String(pair[1]);
        dl.appendChild(dt);
        dl.appendChild(dd);
      });
      frag.appendChild(dl);

      appendSectionHeading(frag, subLabel("static"));
      var staticFindings = Array.isArray(detail.static_findings) ? detail.static_findings : [];
      if (staticFindings.length === 0) {
        var noneP = document.createElement("p");
        noneP.className = "hint";
        noneP.style.margin = "0";
        noneP.textContent = subLabel("none");
        frag.appendChild(noneP);
      } else {
        var ul = document.createElement("ul");
        ul.style.margin = "0";
        staticFindings.forEach(function (entry) {
          var li = document.createElement("li");
          li.textContent = typeof entry === "string" ? entry : JSON.stringify(entry);
          ul.appendChild(li);
        });
        frag.appendChild(ul);
      }

      appendSectionHeading(frag, subLabel("review"));
      if (detail.review_report) {
        appendPre(frag, JSON.stringify(detail.review_report, null, 2));
      } else {
        var noReview = document.createElement("p");
        noReview.className = "hint";
        noReview.style.margin = "0";
        noReview.textContent = subLabel("none");
        frag.appendChild(noReview);
      }

      appendSectionHeading(frag, subLabel("conformance"));
      if (detail.conformance_report) {
        appendPre(frag, JSON.stringify(detail.conformance_report, null, 2));
      } else {
        var noConf = document.createElement("p");
        noConf.className = "hint";
        noConf.style.margin = "0";
        noConf.textContent = subLabel("none");
        frag.appendChild(noConf);
      }

      appendSectionHeading(frag, subLabel("files"));
      var filesObj = detail.files && typeof detail.files === "object" ? detail.files : {};
      var fileNames = Object.keys(filesObj).sort();
      if (fileNames.length === 0) {
        var noFiles = document.createElement("p");
        noFiles.className = "hint";
        noFiles.style.margin = "0";
        noFiles.textContent = subLabel("none");
        frag.appendChild(noFiles);
      } else {
        fileNames.forEach(function (name) {
          var detailsEl = document.createElement("details");
          var summaryEl = document.createElement("summary");
          summaryEl.className = "pref-mono";
          summaryEl.textContent = name;
          detailsEl.appendChild(summaryEl);
          appendPre(detailsEl, String(filesObj[name] == null ? "" : filesObj[name]));
          frag.appendChild(detailsEl);
        });
      }

      nodes.push(frag);
      subDialogBody.replaceChildren.apply(subDialogBody, nodes);
      subDialog.showModal();
    }

    function postSubmissionAction(url, payload, btn, okMsgKey) {
      if (btn) btn.disabled = true;
      fetch(url, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Accept": "application/json", "Content-Type": "application/json" },
        body: JSON.stringify(payload || {})
      }).then(function (resp) {
        return resp.json().catch(function () { return null; }).then(function (body) {
          if (!resp.ok) {
            if (btn) btn.disabled = false;
            setSubResult((body && (body.detail || body.error)) || subMsg("failed"));
            return;
          }
          setSubResult(subMsg(okMsgKey));
          window.location.reload();
        });
      }).catch(function () {
        if (btn) btn.disabled = false;
        setSubResult(subMsg("network"));
      });
    }

    if (subCard) {
      subCard.addEventListener("click", function (ev) {
        var btn = ev.target && ev.target.closest ? ev.target.closest("[data-submission-action]") : null;
        if (!btn) return;
        var action = btn.getAttribute("data-submission-action") || "";
        var subId = btn.getAttribute("data-submission-id") || "";
        if (!subId) return;
        if (action === "inspect") {
          btn.disabled = true;
          fetch("/api/admin/plugin-submissions/" + encodeURIComponent(subId), {
            method: "GET",
            credentials: "same-origin",
            headers: { "Accept": "application/json" }
          }).then(function (resp) {
            return resp.json().catch(function () { return null; }).then(function (body) {
              btn.disabled = false;
              if (!resp.ok || !body) {
                setSubResult((body && (body.detail || body.error)) || subMsg("failed"));
                return;
              }
              renderSubmissionDetail(body);
            });
          }).catch(function () {
            btn.disabled = false;
            setSubResult(subMsg("network"));
          });
          return;
        }
        if (action === "review") {
          postSubmissionAction(
            "/api/admin/plugin-submissions/" + encodeURIComponent(subId) + "/review",
            {},
            btn,
            "review-done"
          );
          return;
        }
        if (action === "approve") {
          var digest = btn.getAttribute("data-submission-digest") || "";
          postSubmissionAction(
            "/api/admin/plugin-submissions/" + encodeURIComponent(subId) + "/approve",
            { digest: digest },
            btn,
            "approved"
          );
          return;
        }
        if (action === "reject") {
          if (!rejectDialog || !rejectTitle || !rejectReasonInput) return;
          var rTpl = rejectDialog.getAttribute("data-title-template") || "{id}";
          rejectTitle.textContent = rTpl.replace("{id}", subId);
          rejectReasonInput.value = "";
          rejectDialog.returnValue = "";
          rejectDialog.onclose = function () {
            if (rejectDialog.returnValue !== "confirm") return;
            postSubmissionAction(
              "/api/admin/plugin-submissions/" + encodeURIComponent(subId) + "/reject",
              { reason: rejectReasonInput.value || "" },
              btn,
              "rejected"
            );
          };
          rejectDialog.showModal();
        }
      });
    }

    var card = document.getElementById("admin-plugins-card");
    var dialog = document.getElementById("admin-plugin-dialog");
    var result = document.getElementById("admin-plugins-result");
    if (!card) return;

    function msg(name) { return card.getAttribute("data-msg-" + name.replace(/_/g, "-")) || ""; }

    function setResult(text) {
      if (result) result.textContent = text;
    }

    function put(id, payload, onOk, onFail) {
      fetch("/api/admin/plugins/" + encodeURIComponent(id), {
        method: "PUT",
        credentials: "same-origin",
        headers: { "Accept": "application/json", "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      }).then(function (resp) {
        return resp.json().catch(function () { return null; }).then(function (body) {
          if (!resp.ok) {
            var code = body && body.error ? String(body.error) : "";
            setResult(msg(code) || msg("failed"));
            onFail();
            return;
          }
          onOk();
        });
      }).catch(function () {
        setResult(msg("network"));
        onFail();
      });
    }

    function askToSwitchOn(input) {
      var id = input.getAttribute("data-plugin-switch");
      var template = card.querySelector('template[data-plugin-dialog-body="' + CSS.escape(id) + '"]');
      var title = document.getElementById("admin-plugin-dialog-title");
      var body = document.getElementById("admin-plugin-dialog-body");
      var confirmBtn = document.getElementById("admin-plugin-dialog-confirm");
      if (!dialog || !template || !title || !body || !confirmBtn) return;
      var titleTemplate = dialog.getAttribute("data-title-template") || "{name}";
      title.textContent = titleTemplate.replace("{name}", input.getAttribute("data-plugin-name") || id);
      body.textContent = "";
      body.appendChild(template.content.cloneNode(true));
      confirmBtn.textContent = input.getAttribute("data-plugin-confirm") || "";
      var replaceNode = body.querySelector("[data-plugin-replace]");
      var replace = replaceNode ? JSON.parse(replaceNode.getAttribute("data-plugin-replace") || "[]") : [];
      dialog.returnValue = "";
      dialog.onclose = function () {
        if (dialog.returnValue !== "confirm") return;
        input.disabled = true;
        put(id, { enabled: true, digest: input.getAttribute("data-plugin-digest"), replace: replace }, function () {
          window.location.reload();
        }, function () {
          input.disabled = false;
        });
      };
      dialog.showModal();
    }

    Array.prototype.forEach.call(card.querySelectorAll("input[data-plugin-switch]"), function (input) {
      input.addEventListener("change", function () {
        var id = input.getAttribute("data-plugin-switch");
        if (input.checked) {
          input.checked = false;
          askToSwitchOn(input);
          return;
        }
        input.disabled = true;
        put(id, { enabled: false }, function () {
          window.location.reload();
        }, function () {
          input.checked = true;
          input.disabled = false;
        });
      });
    });
  }

  // --- /admin/federation: readiness checks, sidecar heartbeat (Fedify sidecar design Sections 9.2, 11, and 12), known servers (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 11), inbox journal. Federation has no switch. ---

  function initFederationSection() {
    var FED_ERROR_TEXT = {
      step_up_requires_session: tr("console.js.common.error.step_up_requires_session"),
      forbidden: tr("console.js.admin.error.forbidden"),
      invalid_request: tr("console.js.common.error.invalid_request")
    };
    var readinessTbody = document.getElementById("admin-federation-readiness-tbody");
    var readinessResult = document.getElementById("admin-federation-readiness-result");
    var refreshBtn = document.getElementById("admin-federation-refresh");
    var heartbeatDl = document.getElementById("admin-federation-heartbeat");

    function setResult(el, text, isError) {
      if (!el) return;
      el.textContent = text;
      el.setAttribute("data-state", isError ? "error" : "ok");
    }

    function clear(node) {
      while (node && node.firstChild) node.removeChild(node.firstChild);
    }

    function cell(text) {
      var td = document.createElement("td");
      td.textContent = text == null ? "" : String(text);
      return td;
    }

    function messageRow(tbody, colSpan, text, marker) {
      var row = document.createElement("tr");
      if (marker) row.setAttribute(marker, "");
      var td = cell(text);
      td.colSpan = colSpan;
      td.style.color = "var(--muted)";
      td.style.textAlign = "center";
      row.appendChild(td);
      tbody.appendChild(row);
    }

    function send(method, url, payload) {
      var init = { method: method, credentials: "same-origin", headers: { "Accept": "application/json" } };
      if (payload !== undefined) {
        init.headers["Content-Type"] = "application/json";
        init.body = JSON.stringify(payload);
      }
      return fetch(url, init).then(function (resp) {
        return resp.json().catch(function () { return null; }).then(function (body) {
          return { ok: resp.ok, status: resp.status, body: body };
        });
      });
    }

    function errorText(res) {
      var body = res.body;
      if (body && typeof body.error === "string" && FED_ERROR_TEXT[body.error]) return FED_ERROR_TEXT[body.error];
      if (body && typeof body.detail === "string" && body.detail) return body.detail;
      return tr("console.js.common.http_error", { status: res.status });
    }

    // Sends a change. When the server asks for recent authentication, the shared dialog opens and the change is sent again after it.
    function sendChange(method, url, payload, resultEl, onDone) {
      var attempt = function () {
        send(method, url, payload).then(function (res) {
          if (res.status === 401 && res.body && res.body.error === "reauth_required") {
            setResult(resultEl, tr("console.js.admin.federation.reauth_needed"), true);
            openReauthModal(attempt);
            return;
          }
          onDone(res);
        }).catch(function () {
          setResult(resultEl, tr("console.js.admin.federation.network_error"), true);
        });
      };
      attempt();
    }

    function readinessGroupSummary(groupItems) {
      var reqTotal = 0;
      var reqPassed = 0;
      var reqFailed = 0;
      var warnFailed = 0;
      var skipped = 0;
      groupItems.forEach(function (item) {
        if (item.applies === false) {
          skipped += 1;
          return;
        }
        if (item.level === "warning") {
          if (!item.passed) warnFailed += 1;
          return;
        }
        reqTotal += 1;
        if (item.passed) reqPassed += 1;
        else reqFailed += 1;
      });
      var parts = [tr("console.js.admin.readiness.group_summary.required", { passed: reqPassed, total: reqTotal })];
      if (reqFailed > 0) parts.push(tr("console.js.admin.readiness.group_summary.failed", { count: reqFailed }));
      if (warnFailed > 0) parts.push(tr("console.js.admin.readiness.group_summary.warnings", { count: warnFailed }));
      if (skipped > 0) parts.push(tr("console.js.admin.readiness.group_summary.skipped", { count: skipped }));
      return parts.join(" · ");
    }

    function readinessText(item) {
      var nameKey = "console.js.admin.readiness.item." + String(item.id || "").toLowerCase() + ".name";
      var nameText = tr(nameKey);
      if (nameText === nameKey) nameText = item.name;
      var detailText = item.detail;
      if (item.code) {
        var codeKey = "console.js.admin.readiness.code." + item.code;
        var localized = tr(codeKey, item.values || {});
        if (localized !== codeKey) {
          detailText = localized;
          // A failed item whose code comes from the party of the answer also tells all failed paths (GF8), the signature form (GF9), or the media type of the request (GF10).
          var ownText = { paths_not_routed: true, signed_request_failed: true };
          if (!item.passed && item.values && !ownText[item.code]) {
            ["paths", "forms", "media_type"].forEach(function (name) {
              if (item.values[name]) detailText += " " + tr("console.js.admin.readiness.suffix." + name, item.values);
            });
          }
        }
      }
      return { name: nameText, detail: detailText };
    }

    function renderReadiness(readiness) {
      if (!readinessTbody) return;
      clear(readinessTbody);
      var items = (readiness && readiness.items) || [];
      if (!items.length) {
        messageRow(readinessTbody, 5, tr("console.js.admin.readiness.empty"));
        setResult(readinessResult, tr("console.js.admin.readiness.some_failed"), true);
        return;
      }
      var groups = ["account", "knowledge", "operation"];
      var ungrouped = items.filter(function (item) { return groups.indexOf(item.group) === -1; });
      var renderGroup = function (groupId, groupItems) {
        if (!groupItems.length) return;
        if (groupId) {
          var headRow = document.createElement("tr");
          headRow.setAttribute("data-readiness-group", groupId);
          headRow.style.background = "var(--surface-2, rgba(128,128,128,0.08))";
          var th = document.createElement("th");
          th.colSpan = 5;
          th.style.textAlign = "left";
          var titleSpan = document.createElement("strong");
          titleSpan.textContent = tr("console.js.admin.readiness.group." + groupId + ".title");
          var summarySpan = document.createElement("span");
          summarySpan.setAttribute("data-readiness-group-summary", groupId);
          summarySpan.style.marginLeft = "10px";
          summarySpan.style.fontWeight = "400";
          summarySpan.style.color = "var(--muted)";
          summarySpan.textContent = readinessGroupSummary(groupItems);
          th.appendChild(titleSpan);
          th.appendChild(summarySpan);
          headRow.appendChild(th);
          readinessTbody.appendChild(headRow);
        }
        groupItems.forEach(function (item) {
          var applies = item.applies !== false;
          var level = item.level || "required";
          var texts = readinessText(item);
          var row = document.createElement("tr");
          row.setAttribute("data-readiness-item", String(item.id));
          if (groupId) row.setAttribute("data-readiness-group-of", groupId);
          row.setAttribute("data-readiness-level", level);
          row.setAttribute("data-readiness-applies", applies ? "1" : "0");
          row.setAttribute("data-readiness-passed", item.passed ? "1" : "0");
          var tdId = document.createElement("td");
          var code = document.createElement("code");
          code.textContent = String(item.id);
          tdId.appendChild(code);
          var tdLevel = document.createElement("td");
          var levelTag = document.createElement("span");
          levelTag.className = level === "warning" ? "claire-tag warn" : "claire-tag";
          levelTag.textContent = tr("console.js.admin.readiness.level." + level);
          tdLevel.appendChild(levelTag);
          var tdState = document.createElement("td");
          var pill = document.createElement("span");
          if (!applies) {
            pill.className = "badge";
            pill.textContent = tr("console.js.admin.readiness.not_applicable");
          } else {
            pill.className = item.passed ? "badge badge-enabled" : (level === "warning" ? "claire-tag warn" : "badge badge-disabled");
            pill.textContent = item.passed ? tr("console.js.admin.readiness.passed") : tr("console.js.admin.readiness.failed");
          }
          tdState.appendChild(pill);
          [tdId, cell(texts.name), tdLevel, tdState, cell(texts.detail)].forEach(function (td) { row.appendChild(td); });
          readinessTbody.appendChild(row);
        });
      };
      groups.forEach(function (g) {
        renderGroup(g, items.filter(function (item) { return item.group === g; }));
      });
      if (ungrouped.length) renderGroup("", ungrouped);
      var warnFailed = items.some(function (item) { return item.applies !== false && item.level === "warning" && !item.passed; });
      if (readiness && readiness.passed) {
        setResult(readinessResult, tr(warnFailed ? "console.js.admin.readiness.required_passed_with_warning" : "console.js.admin.readiness.all_passed"), false);
      } else {
        setResult(readinessResult, tr("console.js.admin.readiness.some_failed"), true);
      }
    }

    function formatLoopState(loop) {
      if (!loop) return tr("console.js.admin.sidecar.loop_unavailable");
      var progressText;
      if (loop.progress_at == null) {
        progressText = tr("console.js.admin.sidecar.loop_no_progress");
      } else {
        var ageSec = Math.max(0, Math.round((Date.now() / 1000) - Number(loop.progress_at)));
        progressText = tr("console.js.admin.sidecar.loop_progress_age", { seconds: ageSec });
      }
      var errText = loop.error ? fedCodeText(loop.error) : tr("console.js.admin.sidecar.loop_error_none");
      return tr("console.js.admin.sidecar.loop_summary", { progress: progressText, error: errText });
    }

    function renderHeartbeat(heartbeat) {
      if (!heartbeatDl) return;
      clear(heartbeatDl);
      var rows;
      if (!heartbeat) {
        rows = [[tr("console.js.admin.sidecar.heartbeat"), tr("console.js.admin.sidecar.no_heartbeat")]];
      } else {
        var check = heartbeat.self_check || {};
        var loops = heartbeat.loops || {};
        var host = heartbeat.public_host || {};
        var hostText = (host.addresses || []).map(function (entry) { return entry.address + " (" + entry["class"] + ")"; }).join(", ") || tr("console.js.admin.sidecar.public_host_unresolved");
        var traffic = heartbeat.traffic;
        var inboundText = tr("console.js.admin.sidecar.traffic_unavailable");
        var deliveryText = inboundText;
        if (traffic && traffic.inbound_verified && traffic.inbound_rejected && traffic.deliveries) {
          var failedTries = 0;
          Object.keys(traffic.deliveries.failed || {}).forEach(function (name) { failedTries += Number(traffic.deliveries.failed[name]) || 0; });
          inboundText = tr("console.js.admin.sidecar.traffic_inbound_summary", { count: traffic.inbound_verified.count, hosts: traffic.inbound_verified.hosts, rejected: traffic.inbound_rejected.count });
          deliveryText = tr("console.js.admin.sidecar.traffic_deliveries_summary", { succeeded: traffic.deliveries.succeeded, failed: failedTries });
        }
        rows = [
          [tr("console.js.admin.sidecar.last_heartbeat"), formatTs(heartbeat.received_at)],
          [tr("console.js.admin.sidecar.contract_version"), heartbeat.contract_version],
          [tr("console.js.admin.sidecar.sidecar_version"), heartbeat.sidecar_version],
          [tr("console.js.admin.sidecar.queue_depth"), heartbeat.queue_depth],
          [tr("console.js.admin.sidecar.self_check"), check.ok === true ? tr("console.js.admin.readiness.passed") : (check.ok === false ? tr("console.js.admin.readiness.failed") : tr("console.js.admin.sidecar.self_check_pending"))],
          [tr("console.js.admin.sidecar.loop_knowledge_reads"), formatLoopState(loops.knowledge_reads), "knowledge_reads"],
          [tr("console.js.admin.sidecar.loop_knowledge_exchange"), formatLoopState(loops.knowledge_exchange), "knowledge_exchange"],
          [tr("console.js.admin.sidecar.public_host"), hostText, null, "public_host"],
          [tr("console.js.admin.sidecar.traffic_inbound"), inboundText, null, "traffic_inbound"],
          [tr("console.js.admin.sidecar.traffic_deliveries"), deliveryText, null, "traffic_deliveries"]
        ];
      }
      heartbeatDl.setAttribute("data-heartbeat", heartbeat ? "present" : "absent");
      rows.forEach(function (row) {
        var dt = document.createElement("dt");
        dt.textContent = row[0];
        var dd = document.createElement("dd");
        if (row[2]) dd.setAttribute("data-sidecar-loop", row[2]);
        if (row[3]) dd.setAttribute("data-sidecar-row", row[3]);
        dd.textContent = row[1] == null ? "-" : String(row[1]);
        heartbeatDl.appendChild(dt);
        heartbeatDl.appendChild(dd);
      });
    }

    // Reading settings of the server (FEDERATION_REMOTE_READING_DESIGN.md Section 10, console fields of unit FP4-5). The server renders the form with the values and the texts; only the changed values go to the server.
    var readingForm = document.getElementById("admin-federation-reading-form");
    var readingResult = document.getElementById("admin-federation-reading-result");
    if (readingForm) {
      readingForm.addEventListener("submit", function (ev) {
        ev.preventDefault();
        var update = {};
        var fields = readingForm.querySelectorAll("[data-reading-initial]");
        Array.prototype.forEach.call(fields, function (field) {
          if (String(field.value) === field.getAttribute("data-reading-initial")) return;
          var scale = Number(field.getAttribute("data-reading-scale") || "0");
          update[field.name] = scale ? Math.round(Number(field.value) * scale) : field.value;
        });
        if (!Object.keys(update).length) {
          setResult(readingResult, readingForm.getAttribute("data-msg-nochange"), false);
          return;
        }
        sendChange("PUT", "/api/admin/federation/reading", update, readingResult, function (res) {
          if (!res.ok) {
            var detail = res.body && typeof res.body.detail === "string" ? " " + res.body.detail : "";
            setResult(readingResult, readingForm.getAttribute("data-msg-failed") + detail, true);
            return;
          }
          Array.prototype.forEach.call(fields, function (field) { field.setAttribute("data-reading-initial", String(field.value)); });
          setResult(readingResult, readingForm.getAttribute("data-msg-saved"), false);
        });
      });
    }

    function loadState() {
      if (refreshBtn) refreshBtn.disabled = true;
      return send("GET", "/api/admin/federation").then(function (res) {
        if (!res.ok || !res.body) {
          setResult(readinessResult, tr("console.js.admin.federation.load_failed") + " " + errorText(res), true);
          return;
        }
        renderReadiness(res.body.readiness);
        renderHeartbeat(res.body.heartbeat);
      }).catch(function () {
        setResult(readinessResult, tr("console.js.admin.federation.load_network_error"), true);
      }).then(function () {
        if (refreshBtn) refreshBtn.disabled = false;
      });
    }

    if (refreshBtn) {
      refreshBtn.addEventListener("click", function () {
        setResult(readinessResult, tr("console.js.admin.readiness.in_work"), false);
        loadState();
      });
    }

    loadState();

    // The tabs of the section: switches and state, known servers, inbox journal (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 11).
    var fedTabs = document.getElementById("admin-federation-tabs");
    if (fedTabs && window.ClaireUi) {
      window.ClaireUi.enhance(fedTabs);
    }

    var autoToggle = document.getElementById("admin-fed-auto-contrib-toggle");
    if (autoToggle && window.ClaireUi) {
      // GET and PUT /api/admin/auto-contribution: {"state": "on" | "off"} is the server switch of the automatic contribution (design Section 9.9).
      window.ClaireUi.request("/api/admin/auto-contribution").then(function (r) {
        if (r.ok && r.data) autoToggle.checked = r.data.state === "on";
        else autoToggle.disabled = true;
      });
      autoToggle.addEventListener("change", function () {
        var next = autoToggle.checked;
        window.ClaireUi.request("/api/admin/auto-contribution", { method: "PUT", body: { state: next ? "on" : "off" } }).then(function (r) {
          if (!r.ok) {
            autoToggle.checked = !next;
            window.ClaireUi.toast(window.ClaireUi.errorText(r), "danger");
            return;
          }
          autoToggle.checked = r.data.state === "on";
          window.ClaireUi.toast(tr("console.js.admin.themes.saved"), "ok");
        });
      });
    }

    var fedTime = function (value) {
      // A time of the known servers is a number of seconds; a time of the journal is an ISO 8601 text.
      if (value == null || value === "") return "—";
      var seconds = typeof value === "number" ? value : Date.parse(String(value)) / 1000;
      return isNaN(seconds) ? String(value) : window.ClaireTime.dateTime(seconds);
    };
    // The catalog text of a code (a state, a source); a code without text shows as the code.
    var fedCodeLabel = function (prefix, code) {
      var key = prefix + code;
      var text = tr(key);
      return text === key ? String(code == null ? "" : code) : text;
    };
    // The catalog text of an error or refusal code of the knowledge federation (a journal row, a read of a known server): the text for this page ("console.js.admin.federation.code.<code>"), else the shared error text ("kb.err.<code>", "kb.reason.<code>"), else the general text with the code. The page never shows a code alone.
    var fedCodeText = function (code) {
      var c = String(code == null ? "" : code);
      if (/^[a-z0-9_]+$/.test(c)) {
        var keys = ["console.js.admin.federation.code." + c, "kb.err." + c, "kb.reason." + c];
        for (var i = 0; i < keys.length; i++) {
          var text = tr(keys[i]);
          if (text !== keys[i]) return text;
        }
      }
      return tr("console.js.admin.federation.code_unknown", { code: c });
    };

    // The tab "Known servers" (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 11). initKnownServers has the code of the tab.
    var knownHost = document.getElementById("admin-federation-known-host");
    var knownApi = null;
    if (knownHost && window.ClaireUi && window.ClaireConsoleUI) {
      knownApi = initKnownServers(knownHost, { fedTime: fedTime, fedCodeLabel: fedCodeLabel, fedCodeText: fedCodeText });
    }

    var journalHost = document.getElementById("admin-federation-journal-host");
    if (journalHost && window.ClaireUi) {
      // The states of journal.STATES. The filter "all" sends no parameter "status".
      var JOURNAL_STATES = ["received", "processed", "failed", "refused"];
      var jStatus = "all";
      var jRows = [];
      var jNext = null;
      var jError = null;
      var drawJournal = function () {
        var ui = window.ClaireUi;
        var stateTone = { failed: "danger", processed: "ok" };
        journalHost.innerHTML = '<section class="console-subcard claire-card"><div class="console-card-head claire-card-head"><h2><span data-icon="list"></span> ' + ui.esc(tr("console.js.admin.federation.journal.title")) + "</h2>" +
          ui.renderChips({
            name: "fed-journal-status",
            label: tr("console.js.admin.federation.journal.filter_label"),
            value: jStatus,
            options: [{ value: "all", label: tr("console.js.admin.federation.journal.state.all") }].concat(JOURNAL_STATES.map(function (state) { return { value: state, label: tr("console.js.admin.federation.journal.state." + state) }; }))
          }) + "</div>" +
          (jError ? '<div class="claire-note warn"><span>' + ui.esc(ui.errorText(jError)) + "</span></div>" : "") +
          ui.renderTable({
            caption: tr("console.js.admin.federation.journal.title"),
            emptyText: tr("console.js.admin.federation.journal.empty"),
            columns: [
              { label: tr("console.js.admin.federation.journal.col_activity"), render: function (e) { return ui.esc(e.activity_type) + (e.kind ? ' <span class="claire-hint">' + ui.esc(e.kind) + "</span>" : ""); } },
              { label: tr("console.js.admin.federation.journal.col_actor"), render: function (e) { return '<span style="overflow-wrap:anywhere">' + ui.esc(e.actor) + "</span>"; } },
              { label: tr("console.js.admin.federation.journal.col_state"), render: function (e) {
                return '<span class="claire-tag ' + (stateTone[e.status] || "warn") + '">' + ui.esc(fedCodeLabel("console.js.admin.federation.journal.state.", e.status)) + "</span>" +
                  // The error code shows as its catalog text; the code is in "title" and "data-journal-code".
                  (e.error_code ? ' <span data-journal-code="' + ui.esc(e.error_code) + '" title="' + ui.esc(e.error_code) + '">' + ui.esc(fedCodeText(e.error_code)) + "</span>" : "") +
                  (e.error_detail ? ' <span class="claire-hint" style="overflow-wrap:anywhere">' + ui.esc(e.error_detail) + "</span>" : "");
              } },
              { label: tr("console.js.admin.federation.journal.col_attempts"), render: function (e) { return ui.esc(e.attempts == null ? "—" : e.attempts); } },
              { label: tr("console.js.admin.federation.journal.col_time"), render: function (e) { return ui.esc(fedTime(e.received_at)); } },
              // "replayable" is true for a row whose state is in journal.REPLAY_STATES ("failed", "received").
              { label: "", actions: true, render: function (e) { return e.replayable ? '<button type="button" class="pref-btn pref-btn-sm claire-btn claire-btn-sm" data-replay-j="' + ui.esc(e.id) + '">' + ui.esc(tr("console.js.admin.federation.journal.replay")) + "</button>" : "—"; } }
            ],
            rows: jRows
          }) +
          (jNext != null ? '<div class="console-actions claire-actions"><button type="button" class="pref-btn claire-btn sec" data-journal-more>' + ui.esc(tr("console.js.admin.federation.journal.more")) + "</button></div>" : "") + "</section>";
        journalHost.querySelectorAll('input[name="fed-journal-status"]').forEach(function (inp) {
          inp.addEventListener("change", function () { jStatus = inp.value; loadJournal(false); });
        });
        var moreBtn = journalHost.querySelector("[data-journal-more]");
        if (moreBtn) moreBtn.addEventListener("click", function () { moreBtn.disabled = true; loadJournal(true); });
        journalHost.querySelectorAll("[data-replay-j]").forEach(function (b) {
          b.addEventListener("click", function () {
            var entryId = b.getAttribute("data-replay-j");
            b.disabled = true;
            // POST …/journal/{id}/replay takes an empty object and gives {"entry": {...}} with the new state of the row.
            ui.request("/api/admin/federation/journal/" + encodeURIComponent(entryId) + "/replay", { method: "POST", body: {} }).then(function (rr) {
              if (!rr.ok) {
                b.disabled = false;
                ui.toast(ui.errorText(rr), "danger");
                return;
              }
              var entry = rr.data && rr.data.entry;
              if (entry) {
                jRows = jRows.map(function (row) { return String(row.id) === String(entry.id) ? entry : row; });
                ui.toast(tr("console.js.admin.federation.journal.replay_done", { state: fedCodeLabel("console.js.admin.federation.journal.state.", entry.status) }), entry.status === "processed" ? "ok" : "danger");
              }
              drawJournal();
            });
          });
        });
      };
      // GET /api/admin/federation/journal?status=&max_id= gives {"entries": [...], "next_max_id": number | null}, the newest first. "more" is true for the next page.
      var loadJournal = function (more) {
        var ui = window.ClaireUi;
        var query = [];
        if (jStatus !== "all") query.push("status=" + encodeURIComponent(jStatus));
        if (more && jNext != null) query.push("max_id=" + encodeURIComponent(jNext));
        ui.request("/api/admin/federation/journal" + (query.length ? "?" + query.join("&") : "")).then(function (r) {
          var entries = (r.ok && r.data && r.data.entries) || [];
          jError = r.ok ? null : r;
          if (r.ok) {
            jRows = more ? jRows.concat(entries) : entries;
            jNext = r.data && r.data.next_max_id != null ? r.data.next_max_id : null;
          } else if (!more) {
            jRows = [];
            jNext = null;
          }
          drawJournal();
        });
      };
      loadJournal(false);
    }

    var reportsHost = document.getElementById("admin-federation-reports-host");
    if (reportsHost && window.ClaireUi && window.ClaireConsoleUI) {
      initFederationReports(reportsHost, { fedTime: fedTime, fedCodeText: fedCodeText }, knownApi);
    }

    var privateHost = document.getElementById("admin-federation-private-host");
    if (privateHost && window.ClaireUi && window.ClaireConsoleUI) {
      initPrivateAllowlist(privateHost, { fedTime: fedTime, fedCodeText: fedCodeText });
    }
  }

  // Inbound Flag moderation queue on /admin/federation (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md unit FNU2b).
  function initFederationReports(host, fmt, knownApi) {
    var ui = window.ClaireUi;
    var cui = window.ClaireConsoleUI;
    var esc = cui.esc;
    var R = "console.js.admin.federation.reports.";
    var REPORT_STATES = ["open", "resolved", "dismissed", "all"];
    var STATE_TONE = { open: "warn", resolved: "ok", dismissed: "neutral" };
    var st = { status: "open", domain: "", rows: [], counts: { all: 0, open: 0, resolved: 0, dismissed: 0 }, next: null, error: null, seq: 0, timer: 0 };

    var reportFailText = function (res) {
      var code = String((res && res.error) || "");
      if (/^[a-z0-9_]+$/.test(code)) {
        var key = "console.js.admin.federation.code." + code;
        var text = tr(key);
        if (text !== key) return text;
      }
      return ui.errorText(res);
    };

    var safeHref = function (val) {
      return /^https?:\/\//i.test(String(val || "")) ? String(val) : "";
    };

    var targetHtml = function (r) {
      var lines = [];
      if (r.target_actor_handle) lines.push("<strong>" + esc(r.target_actor_handle) + "</strong>");
      if (r.target_actor_iri) {
        var href = safeHref(r.target_actor_iri);
        lines.push(href ? '<a class="tt-ext-link" href="' + esc(href) + '" target="_blank" rel="noopener noreferrer nofollow"><code class="pref-mono">' + esc(r.target_actor_iri) + "</code></a>" : '<code class="pref-mono">' + esc(r.target_actor_iri) + "</code>");
      }
      var iris = Array.isArray(r.object_iris) ? r.object_iris : [];
      if (iris.length) {
        lines.push(iris.map(function (iri) {
          var href = safeHref(iri);
          return href ? '<div><a class="tt-ext-link" href="' + esc(href) + '" target="_blank" rel="noopener noreferrer nofollow"><code class="pref-mono">' + esc(iri) + "</code></a></div>" : '<div><code class="pref-mono">' + esc(iri) + "</code></div>";
        }).join(""));
      }
      return lines.length ? '<div style="overflow-wrap:anywhere">' + lines.join("<br/>") + "</div>" : "—";
    };

    var reporterHtml = function (r) {
      var parts = ['<div style="overflow-wrap:anywhere"><code class="pref-mono">' + esc(r.reporter_actor_iri || "") + "</code></div>"];
      if (r.reporter_host) {
        parts.push('<div style="margin-top:4px">' + cui.btn(tr(R + "domain_rule", { domain: r.reporter_host }), { sm: true, attrs: { "data-report-domain-rule": r.reporter_host } }) + "</div>");
      }
      return parts.join("");
    };

    var contentHtml = function (r) {
      var parts = [];
      parts.push('<div style="overflow-wrap:anywhere">' + (r.content ? esc(r.content) : "—") + "</div>");
      if (r.resolution_note) {
        parts.push('<div class="hint" style="overflow-wrap:anywhere">' + esc(tr(R + "resolution_note", { note: r.resolution_note })) + "</div>");
      }
      return parts.join("");
    };

    var statusHtml = function (r) {
      var pill = cui.pill(tr(R + "state." + r.status), STATE_TONE[r.status] || "neutral", "", { "data-report-state": r.status });
      var when = r.resolved_at ? '<div class="hint">' + esc(fmt.fedTime(r.resolved_at)) + "</div>" : "";
      return pill + when;
    };

    var actionsHtml = function (r) {
      if (r.status !== "open") return "—";
      return '<div class="console-actions">' +
        cui.btn(tr(R + "resolve"), { variant: "accent", sm: true, attrs: { "data-report-act": "resolve", "data-report-id": r.id } }) +
        cui.btn(tr(R + "dismiss"), { sm: true, attrs: { "data-report-act": "dismiss", "data-report-id": r.id } }) +
        "</div>";
    };

    host.innerHTML = cui.card({
      id: "admin-federation-reports",
      title: tr(R + "title"),
      icon: "flag",
      hint: tr(R + "hint"),
      bodyHtml: '<div class="console-form-row" style="margin-bottom:10px">' +
        cui.field({ id: "admin-reports-domain-q", label: tr(R + "domain_label"), controlHtml: '<input id="admin-reports-domain-q" type="search" class="pref-input" placeholder="' + esc(tr(R + "domain_placeholder")) + '" maxlength="253" autocomplete="off" spellcheck="false"/>' }) +
        cui.btn(tr(R + "domain_clear"), { attrs: { id: "admin-reports-domain-clear", hidden: true } }) +
        '</div><div id="admin-reports-chips" style="margin-bottom:10px"></div><div id="admin-reports-table-wrap"></div>'
    });

    var domainEl = host.querySelector("#admin-reports-domain-q");
    var clearBtn = host.querySelector("#admin-reports-domain-clear");
    var chipsEl = host.querySelector("#admin-reports-chips");
    var bodyEl = host.querySelector("#admin-reports-table-wrap");

    var draw = function () {
      if (clearBtn) clearBtn.hidden = !st.domain;
      chipsEl.innerHTML = ui.renderChips({
        name: "fed-report-status",
        label: tr(R + "filter_label"),
        value: st.status,
        options: REPORT_STATES.map(function (s) {
          var n = st.counts && st.counts[s] != null ? " (" + st.counts[s] + ")" : "";
          return { value: s, label: tr(R + "state." + s) + n };
        })
      });
      var html = "";
      if (st.error) html += cui.notice(esc(reportFailText(st.error)), "danger", "", { "data-reports-error": "" });
      html += ui.renderTable({
        caption: tr(R + "title"),
        emptyText: tr(R + "empty"),
        columns: [
          { label: tr(R + "col_target"), render: targetHtml },
          { label: tr(R + "col_reporter"), render: reporterHtml },
          { label: tr(R + "col_content"), render: contentHtml },
          { label: tr(R + "col_state"), render: statusHtml },
          { label: tr(R + "col_time"), render: function (r) { return esc(fmt.fedTime(r.created_at)); } },
          { label: "", actions: true, render: actionsHtml }
        ],
        rows: st.rows
      });
      if (st.next != null) {
        html += cui.actions(cui.btn(tr(R + "more"), { attrs: { "data-reports-more": "" } }));
      }
      bodyEl.innerHTML = html;
      ui.hydrateIcons(host);
    };

    var loadReports = function (more) {
      var seq = ++st.seq;
      var query = ["status=" + encodeURIComponent(st.status)];
      if (st.domain) query.push("domain=" + encodeURIComponent(st.domain));
      if (more && st.next != null) query.push("cursor=" + encodeURIComponent(st.next));
      return ui.request("/api/admin/federation/reports?" + query.join("&")).then(function (r) {
        if (seq !== st.seq) return;
        st.error = r.ok ? null : r;
        if (r.ok && r.data) {
          var list = Array.isArray(r.data.reports) ? r.data.reports : [];
          st.rows = more ? st.rows.concat(list) : list;
          st.counts = r.data.counts || st.counts;
          st.next = r.data.next_cursor != null ? r.data.next_cursor : null;
        } else if (!more) {
          st.rows = [];
          st.next = null;
        }
        draw();
      });
    };

    var decideReport = function (reportId, action) {
      var titleKey = action === "resolve" ? "dialog_resolve_title" : "dialog_dismiss_title";
      var bodyHtml = '<p class="hint">' + esc(tr(R + "dialog_intro")) + "</p>" +
        cui.field({ id: "admin-report-note", label: tr(R + "note_label"), controlHtml: '<textarea id="admin-report-note" class="console-textarea" maxlength="500" rows="3"></textarea>' });
      ui.openDialog({
        title: tr(R + titleKey),
        icon: action === "resolve" ? "check-circle" : "close",
        bodyHtml: bodyHtml,
        submitLabel: tr(R + action),
        onOpen: function (dlg) { dlg.id = "admin-report-decide-dialog"; },
        onSubmit: function (_dlg, body, submitBtn) {
          var noteEl = body.querySelector("#admin-report-note");
          var note = noteEl ? noteEl.value.trim() : "";
          if (submitBtn) submitBtn.disabled = true;
          return ui.request("/api/admin/federation/reports/" + encodeURIComponent(reportId) + "/" + action, { method: "POST", body: note ? { note: note } : {} }).then(function (res) {
            if (!res.ok) {
              if (submitBtn) submitBtn.disabled = false;
              ui.toast(reportFailText(res), "danger");
              if (res.data && res.data.error === "report_already_closed") {
                loadReports(false);
                return true;
              }
              return false;
            }
            ui.toast(tr(R + action + "_done"), "ok");
            loadReports(false);
            return true;
          });
        }
      });
    };

    host.addEventListener("change", function (ev) {
      if (ev.target && ev.target.name === "fed-report-status") {
        st.status = ev.target.value;
        loadReports(false);
      }
    });

    if (domainEl) {
      domainEl.addEventListener("input", function () {
        clearTimeout(st.timer);
        st.timer = setTimeout(function () {
          st.domain = domainEl.value.trim().toLowerCase();
          loadReports(false);
        }, 250);
      });
    }

    if (clearBtn && domainEl) {
      clearBtn.addEventListener("click", function () {
        domainEl.value = "";
        st.domain = "";
        loadReports(false);
      });
    }

    host.addEventListener("click", function (ev) {
      var more = ev.target.closest("[data-reports-more]");
      if (more) {
        more.disabled = true;
        loadReports(true);
        return;
      }
      var ruleBtn = ev.target.closest("[data-report-domain-rule]");
      if (ruleBtn) {
        var domain = ruleBtn.getAttribute("data-report-domain-rule") || "";
        var knownTab = document.querySelector('#admin-federation-tabs [role="tab"][data-tab="known"]');
        if (knownTab) knownTab.click();
        if (knownApi && typeof knownApi.selectDomain === "function") knownApi.selectDomain(domain);
        return;
      }
      var actBtn = ev.target.closest("[data-report-act]");
      if (actBtn) {
        var reportId = actBtn.getAttribute("data-report-id") || "";
        var action = actBtn.getAttribute("data-report-act") || "";
        if (reportId && (action === "resolve" || action === "dismiss")) decideReport(reportId, action);
      }
    });

    draw();
    loadReports(false);
  }

  // Private network FQDN allowlist, blocked-subdomain notices, and bounded Related Host Discovery on /admin/federation (PRIVATE_NETWORK_FEDERATION_DESIGN.md Section 9).
  function initPrivateAllowlist(host, fmt) {
    var ui = window.ClaireUi;
    var cui = window.ClaireConsoleUI;
    var esc = cui.esc;
    var P = "console.js.admin.federation.private.";
    var API = "/api/admin/federation/private-allowlist";
    var STEP_TONE = { ok: "ok", skipped: "neutral", not_found: "warn", blocked: "danger", error: "danger" };
    var IP_CLASS_TONE = { private: "accent", public: "ok", prohibited: "danger", unresolved: "warn" };
    var st = {
      entries: [],
      blockedEvents: [],
      maxEntries: 100,
      devAllowAllPrivate: false,
      sidecarAvailable: true,
      loadError: null,
      discovery: null,
      discoveryBusy: false
    };

    var privateFailText = function (res) {
      var code = String((res && res.error) || "");
      if (/^[a-z0-9_]+$/.test(code)) {
        var keys = [P + "error." + code, "console.js.admin.federation.code." + code];
        for (var i = 0; i < keys.length; i += 1) {
          var text = tr(keys[i]);
          if (text !== keys[i]) return text;
        }
      }
      return ui.errorText(res);
    };

    var setBanner = function (el, text, state) {
      if (!el) return;
      el.textContent = text || "";
      if (state) el.setAttribute("data-state", state);
      else el.removeAttribute("data-state");
    };

    var matchesEntries = function (hostname, entries) {
      for (var i = 0; i < entries.length; i += 1) {
        var e = entries[i];
        if (hostname === e.host) return true;
        if (e.include_subdomains && hostname.length > e.host.length + 1 && hostname.slice(hostname.length - e.host.length - 1) === "." + e.host) return true;
      }
      return false;
    };

    var syncDiscoveryCandidates = function () {
      if (!st.discovery || !Array.isArray(st.discovery.candidates)) return;
      st.discovery.candidates = st.discovery.candidates.map(function (c) {
        var next = Object.assign({}, c);
        if (c.reason === "own_host") return next;
        var allowed = matchesEntries(c.host, st.entries);
        next.already_allowed = allowed;
        if (allowed) {
          next.selectable = false;
          next.reason = "already_allowed";
        } else if (c.ip_class === "prohibited") {
          next.selectable = false;
          next.reason = "prohibited_ip";
        } else if (c.ip_class === "public") {
          next.selectable = false;
          next.reason = "public_host";
        } else if (c.ip_class === "unresolved") {
          next.selectable = true;
          next.reason = "dns_unresolved";
        } else {
          next.selectable = true;
          next.reason = null;
        }
        return next;
      });
    };

    // Mount Card 2 (Allowed Private FQDNs) and Card 3 (Related Host Discovery) directly as top-level sibling cards inside host.
    host.innerHTML = cui.card({
      id: "admin-fed-private-list-card",
      title: tr(P + "title"),
      icon: "lock",
      hint: tr(P + "hint"),
      split: false,
      bodyHtml: '<div id="admin-fed-private-notices"></div>' +
        '<form id="admin-fed-private-add-form">' +
        '<div class="console-form-row">' +
        cui.field({ id: "admin-fed-private-host", label: tr(P + "field.host"), controlHtml: '<input id="admin-fed-private-host" name="host" type="text" class="pref-input" maxlength="253" autocomplete="off" spellcheck="false" placeholder="' + esc(tr(P + "field.host_placeholder")) + '" required/>' }) +
        cui.field({ id: "admin-fed-private-note", label: tr(P + "field.note"), controlHtml: '<input id="admin-fed-private-note" name="note" type="text" class="pref-input" maxlength="200" autocomplete="off" placeholder="' + esc(tr(P + "field.note_placeholder")) + '"/>' }) +
        cui.btn(tr(P + "add_btn"), { type: "submit", variant: "accent", id: "admin-fed-private-add-btn" }) +
        "</div>" +
        cui.toggleRow({ id: "admin-fed-private-subdomains", label: tr(P + "subdomains_label"), desc: tr(P + "subdomains_hint"), checked: false, attrs: { name: "include_subdomains" } }) +
        "</form>" +
        cui.table({
          headers: [tr(P + "col.host"), tr(P + "col.subdomains"), tr(P + "col.note"), tr(P + "col.updated"), tr(P + "col.actions")],
          tbodyId: "admin-fed-private-tbody",
          bodyHtml: "",
          ariaLabel: tr(P + "title")
        }) +
        cui.result("admin-fed-private-result")
    }) + cui.card({
      id: "admin-fed-private-discover-card",
      title: tr(P + "discover.title"),
      icon: "search",
      hint: tr(P + "discover.hint"),
      split: false,
      bodyHtml: '<div id="admin-fed-private-discover-unavail"></div>' +
        '<form id="admin-fed-private-discover-form" class="console-form-row">' +
        cui.field({ id: "admin-fed-private-discover-target", label: tr(P + "discover.target_label"), controlHtml: '<input id="admin-fed-private-discover-target" name="target" type="text" class="pref-input" maxlength="512" autocomplete="off" spellcheck="false" placeholder="' + esc(tr(P + "discover.target_placeholder")) + '" required/>' }) +
        cui.btn(tr(P + "discover.run_btn"), { type: "submit", variant: "accent", id: "admin-fed-private-discover-btn" }) +
        "</form>" +
        '<div id="admin-fed-private-discover-output"></div>' +
        cui.result("admin-fed-private-discover-result")
    });

    ui.hydrateIcons(host);
    ui.enhanceSwitches(host);

    var noticesEl = host.querySelector("#admin-fed-private-notices");
    var addForm = host.querySelector("#admin-fed-private-add-form");
    var hostInput = host.querySelector("#admin-fed-private-host");
    var noteInput = host.querySelector("#admin-fed-private-note");
    var subInput = host.querySelector("#admin-fed-private-subdomains");
    var addBtn = host.querySelector("#admin-fed-private-add-btn");
    var tbodyEl = host.querySelector("#admin-fed-private-tbody");
    var listResult = host.querySelector("#admin-fed-private-result");
    var discoverUnavail = host.querySelector("#admin-fed-private-discover-unavail");
    var discoverForm = host.querySelector("#admin-fed-private-discover-form");
    var discoverTarget = host.querySelector("#admin-fed-private-discover-target");
    var discoverBtn = host.querySelector("#admin-fed-private-discover-btn");
    var discoverOutput = host.querySelector("#admin-fed-private-discover-output");
    var discoverResult = host.querySelector("#admin-fed-private-discover-result");

    var renderBlockedCard = function () {
      var existing = document.getElementById("admin-fed-private-blocked-card");
      if (!st.blockedEvents.length) {
        if (existing) existing.remove();
        return;
      }
      var rowsHtml = st.blockedEvents.map(function (ev) {
        var ctxKey = P + "blocked.context." + ev.context;
        var ctxLabel = tr(ctxKey);
        if (ctxLabel === ctxKey) ctxLabel = String(ev.context || "");
        return '<tr data-private-blocked-row="' + esc(ev.host) + '">' +
          '<td data-label="' + esc(tr(P + "blocked.col_host")) + '"><code class="pref-mono">' + esc(ev.host) + "</code></td>" +
          '<td data-label="' + esc(tr(P + "blocked.col_parent")) + '"><code class="pref-mono">' + esc(ev.parent_host) + "</code></td>" +
          '<td data-label="' + esc(tr(P + "blocked.col_context")) + '">' + cui.pill(ctxLabel, "neutral") + "</td>" +
          '<td data-label="' + esc(tr(P + "blocked.col_count")) + '">' + esc(ev.count) + "</td>" +
          '<td data-label="' + esc(tr(P + "blocked.col_last_seen")) + '">' + esc(fmt.fedTime(ev.last_seen_at)) + "</td>" +
          '<td data-label="' + esc(tr(P + "col.actions")) + '"><div class="console-actions">' +
          cui.btn(tr(P + "blocked.add_btn"), { variant: "accent", sm: true, attrs: { "data-private-blocked-add": ev.host } }) +
          cui.btn(tr(P + "blocked.dismiss_btn"), { sm: true, attrs: { "data-private-blocked-dismiss": ev.host } }) +
          "</div></td></tr>";
      }).join("");
      var cardHtml = cui.card({
        id: "admin-fed-private-blocked-card",
        title: tr(P + "blocked.title"),
        icon: "warning",
        split: false,
        actionsHtml: cui.btn(tr(P + "blocked.clear_all"), { sm: true, attrs: { "data-private-blocked-clear-all": "" } }),
        bodyHtml: cui.notice(esc(tr(P + "blocked.notice")), "warn") +
          cui.table({
            headers: [tr(P + "blocked.col_host"), tr(P + "blocked.col_parent"), tr(P + "blocked.col_context"), tr(P + "blocked.col_count"), tr(P + "blocked.col_last_seen"), tr(P + "col.actions")],
            bodyHtml: rowsHtml,
            ariaLabel: tr(P + "blocked.title")
          })
      });
      var tpl = document.createElement("template");
      tpl.innerHTML = cardHtml;
      var nextCard = tpl.content.firstElementChild;
      if (existing) existing.replaceWith(nextCard);
      else host.insertBefore(nextCard, host.firstChild);
      ui.hydrateIcons(nextCard);
    };

    var renderList = function () {
      var notices = cui.notice(esc(tr(P + "policy_notice")), "info");
      if (st.devAllowAllPrivate) notices += cui.notice(esc(tr(P + "dev_bypass_notice")), "warn", "", { "data-private-dev-bypass": "" });
      if (st.loadError) notices += cui.notice(esc(privateFailText(st.loadError)), "danger", "", { "data-private-load-error": "" });
      noticesEl.innerHTML = notices;

      if (!st.entries.length) {
        tbodyEl.innerHTML = '<tr><td colspan="5" style="color:var(--muted);text-align:center;" data-private-empty>' + esc(tr(P + "empty")) + "</td></tr>";
      } else {
        tbodyEl.innerHTML = st.entries.map(function (entry) {
          var checked = entry.include_subdomains ? " checked" : "";
          var switchAria = tr(P + "subdomains_toggle_aria", { host: entry.host });
          return '<tr data-private-entry-row="' + esc(entry.host) + '">' +
            '<td data-label="' + esc(tr(P + "col.host")) + '"><code class="pref-mono">' + esc(entry.host) + "</code></td>" +
            '<td data-label="' + esc(tr(P + "col.subdomains")) + '"><input type="checkbox" switch data-private-toggle-subdomains="' + esc(entry.host) + '"' + checked + ' aria-label="' + esc(switchAria) + '"/></td>' +
            '<td data-label="' + esc(tr(P + "col.note")) + '"><span style="overflow-wrap:anywhere">' + (entry.note ? esc(entry.note) : "—") + "</span></td>" +
            '<td data-label="' + esc(tr(P + "col.updated")) + '">' + esc(fmt.fedTime(entry.updated_at || entry.created_at)) + "</td>" +
            '<td data-label="' + esc(tr(P + "col.actions")) + '">' + cui.btn(tr(P + "remove_btn"), { variant: "danger", sm: true, attrs: { "data-private-remove": entry.host } }) + "</td></tr>";
        }).join("");
        ui.enhanceSwitches(tbodyEl);
      }
    };

    var renderDiscovery = function () {
      if (!st.sidecarAvailable) {
        discoverUnavail.innerHTML = cui.notice(esc(tr(P + "discover.sidecar_unavailable")), "warn", "", { "data-private-sidecar-unavailable": "" });
      } else {
        discoverUnavail.replaceChildren();
      }
      if (discoverBtn) discoverBtn.disabled = !st.sidecarAvailable || st.discoveryBusy;
      if (!st.discovery) {
        discoverOutput.replaceChildren();
        return;
      }
      var data = st.discovery;
      var html = "";
      if (data.software && data.software.name) {
        var swName = data.software.version ? data.software.name + " " + data.software.version : data.software.name;
        html += '<p class="hint" data-private-discover-software>' + esc(tr(P + "discover.software", { name: swName })) + "</p>";
      }
      var steps = Array.isArray(data.steps) ? data.steps : [];
      if (steps.length) {
        html += '<div class="console-actions" data-private-discover-steps>' + steps.map(function (s) {
          var stepKey = P + "discover.step." + s.step;
          var stepLabel = tr(stepKey);
          if (stepLabel === stepKey) stepLabel = String(s.step || "");
          var stKey = P + "discover.step_status." + s.status;
          var stLabel = tr(stKey);
          if (stLabel === stKey) stLabel = String(s.status || "");
          return cui.pill(stepLabel + ": " + stLabel, STEP_TONE[s.status] || "neutral", "", { "data-private-discover-step": s.step, "data-private-discover-step-status": s.status });
        }).join("") + "</div>";
      }
      var candidates = Array.isArray(data.candidates) ? data.candidates : [];
      var rowsHtml = "";
      if (!candidates.length) {
        rowsHtml = '<tr><td colspan="5" style="color:var(--muted);text-align:center;" data-private-discover-empty>' + esc(tr(P + "discover.empty")) + "</td></tr>";
      } else {
        rowsHtml = candidates.map(function (c) {
          var selectable = Boolean(c.selectable);
          var checked = selectable && c.ip_class === "private" ? " checked" : "";
          var disabled = selectable ? "" : " disabled";
          var sourcesHtml = (Array.isArray(c.sources) ? c.sources : []).map(function (src) {
            return '<code class="pref-mono">' + esc(src) + "</code>";
          }).join(", ") || "—";
          var clsKey = P + "discover.ip_class." + c.ip_class;
          var clsLabel = tr(clsKey);
          if (clsLabel === clsKey) clsLabel = String(c.ip_class || "");
          var reasonKey = P + "discover.reason." + (c.reason || "ready");
          var reasonLabel = tr(reasonKey);
          if (reasonLabel === reasonKey) reasonLabel = String(c.reason || "");
          return '<tr data-private-discover-row="' + esc(c.host) + '">' +
            '<td data-label="' + esc(tr(P + "discover.col_select")) + '"><input type="checkbox" data-private-discover-check="' + esc(c.host) + '"' + checked + disabled + ' aria-label="' + esc(tr(P + "discover.select_aria", { host: c.host })) + '"/></td>' +
            '<td data-label="' + esc(tr(P + "discover.col_host")) + '"><code class="pref-mono">' + esc(c.host) + "</code></td>" +
            '<td data-label="' + esc(tr(P + "discover.col_sources")) + '">' + sourcesHtml + "</td>" +
            '<td data-label="' + esc(tr(P + "discover.col_ip_class")) + '">' + cui.pill(clsLabel, IP_CLASS_TONE[c.ip_class] || "neutral", "", { "data-private-ip-class": c.ip_class }) + "</td>" +
            '<td data-label="' + esc(tr(P + "discover.col_status")) + '">' + esc(reasonLabel) + "</td></tr>";
        }).join("");
      }
      html += cui.table({
        headers: [tr(P + "discover.col_select"), tr(P + "discover.col_host"), tr(P + "discover.col_sources"), tr(P + "discover.col_ip_class"), tr(P + "discover.col_status")],
        bodyHtml: rowsHtml,
        ariaLabel: tr(P + "discover.title")
      });
      if (candidates.length) {
        var anySelectable = candidates.some(function (c) { return Boolean(c.selectable); });
        html += cui.actions(cui.btn(tr(P + "discover.confirm_btn"), { variant: "accent", id: "admin-fed-private-discover-confirm", disabled: !anySelectable, attrs: { "data-private-discover-confirm": "" } }));
      }
      discoverOutput.innerHTML = html;
      ui.hydrateIcons(discoverOutput);
    };

    var renderAll = function () {
      renderBlockedCard();
      renderList();
      renderDiscovery();
    };

    var applyAllowlistPayload = function (data) {
      if (!data || typeof data !== "object") return;
      if (Array.isArray(data.entries)) st.entries = data.entries;
      if (Array.isArray(data.blocked_events)) st.blockedEvents = data.blocked_events;
      if (data.max_entries != null) st.maxEntries = Number(data.max_entries);
      if (typeof data.dev_allow_all_private === "boolean") st.devAllowAllPrivate = data.dev_allow_all_private;
      if (typeof data.sidecar_available === "boolean") st.sidecarAvailable = data.sidecar_available;
      syncDiscoveryCandidates();
      renderAll();
    };

    var loadAllowlist = function () {
      return ui.request(API).then(function (res) {
        st.loadError = res.ok ? null : res;
        if (res.ok && res.data) {
          applyAllowlistPayload(res.data);
        } else {
          renderAll();
        }
      });
    };

    var addMessage = function (data) {
      var added = data && Array.isArray(data.added) ? data.added : [];
      var existing = data && Array.isArray(data.existing) ? data.existing : [];
      if (added.length) return tr(P + "added", { count: added.length, hosts: added.join(", ") });
      if (existing.length) return tr(P + "already_exists", { hosts: existing.join(", ") });
      return tr(P + "saved");
    };

    if (addForm) {
      addForm.addEventListener("submit", function (ev) {
        ev.preventDefault();
        var hostVal = hostInput ? String(hostInput.value || "").trim() : "";
        var noteVal = noteInput ? String(noteInput.value || "").trim() : "";
        var includeSub = Boolean(subInput && subInput.checked);
        if (!hostVal) return;
        if (addBtn) addBtn.disabled = true;
        ui.request(API, { method: "POST", body: { entries: [{ host: hostVal, include_subdomains: includeSub, note: noteVal }] } }).then(function (res) {
          if (addBtn) addBtn.disabled = false;
          if (!res.ok) {
            var errMsg = privateFailText(res);
            setBanner(listResult, errMsg, "error");
            ui.toast(errMsg, "danger");
            return;
          }
          if (hostInput) hostInput.value = "";
          if (noteInput) noteInput.value = "";
          if (subInput) subInput.checked = false;
          applyAllowlistPayload(res.data);
          var okMsg = addMessage(res.data);
          setBanner(listResult, okMsg, "ok");
          ui.toast(okMsg, "ok");
        });
      });
    }

    if (discoverForm) {
      discoverForm.addEventListener("submit", function (ev) {
        ev.preventDefault();
        var target = discoverTarget ? String(discoverTarget.value || "").trim() : "";
        if (!target || !st.sidecarAvailable || st.discoveryBusy) return;
        st.discoveryBusy = true;
        if (discoverBtn) discoverBtn.disabled = true;
        setBanner(discoverResult, tr(P + "discover.running"), "busy");
        ui.request(API + "/discover", { method: "POST", body: { target: target } }).then(function (res) {
          st.discoveryBusy = false;
          if (discoverBtn) discoverBtn.disabled = !st.sidecarAvailable;
          if (!res.ok || !res.data) {
            var errMsg = privateFailText(res);
            setBanner(discoverResult, errMsg, "error");
            ui.toast(errMsg, "danger");
            return;
          }
          st.discovery = res.data;
          syncDiscoveryCandidates();
          setBanner(discoverResult, "", "");
          renderDiscovery();
        });
      });
    }

    host.addEventListener("change", function (ev) {
      var toggle = ev.target && ev.target.closest ? ev.target.closest("[data-private-toggle-subdomains]") : null;
      if (!toggle) return;
      var hostName = toggle.getAttribute("data-private-toggle-subdomains") || "";
      if (!hostName) return;
      var nextVal = Boolean(toggle.checked);
      toggle.disabled = true;
      ui.request(API + "/" + encodeURIComponent(hostName), { method: "PATCH", body: { include_subdomains: nextVal } }).then(function (res) {
        if (!res.ok) {
          toggle.checked = !nextVal;
          toggle.disabled = false;
          var errMsg = privateFailText(res);
          setBanner(listResult, errMsg, "error");
          ui.toast(errMsg, "danger");
          return;
        }
        applyAllowlistPayload(res.data);
        var okMsg = tr(P + "updated", { host: hostName });
        setBanner(listResult, okMsg, "ok");
        ui.toast(okMsg, "ok");
      });
    });

    host.addEventListener("click", function (ev) {
      var removeBtn = ev.target && ev.target.closest ? ev.target.closest("[data-private-remove]") : null;
      if (removeBtn) {
        var rmHost = removeBtn.getAttribute("data-private-remove") || "";
        if (!rmHost) return;
        ui.openDialog({
          title: tr(P + "remove_confirm_title"),
          icon: "trash",
          danger: true,
          bodyHtml: "<p>" + esc(tr(P + "remove_confirm_text", { host: rmHost })) + "</p>",
          submitLabel: tr(P + "remove_btn"),
          onOpen: function (dlg) { dlg.id = "admin-fed-private-remove-dialog"; },
          onSubmit: function (_dlg, _body, submitBtn) {
            if (submitBtn) submitBtn.disabled = true;
            return ui.request(API + "/" + encodeURIComponent(rmHost), { method: "DELETE" }).then(function (res) {
              if (!res.ok) {
                if (submitBtn) submitBtn.disabled = false;
                var errMsg = privateFailText(res);
                setBanner(listResult, errMsg, "error");
                ui.toast(errMsg, "danger");
                return false;
              }
              applyAllowlistPayload(res.data);
              var okMsg = tr(P + "removed", { host: rmHost });
              setBanner(listResult, okMsg, "ok");
              ui.toast(okMsg, "ok");
              return true;
            });
          }
        });
        return;
      }

      var blockedAdd = ev.target && ev.target.closest ? ev.target.closest("[data-private-blocked-add]") : null;
      if (blockedAdd) {
        var addHost = blockedAdd.getAttribute("data-private-blocked-add") || "";
        if (!addHost) return;
        blockedAdd.disabled = true;
        ui.request(API, { method: "POST", body: { entries: [{ host: addHost, include_subdomains: false, note: "" }] } }).then(function (res) {
          if (!res.ok) {
            blockedAdd.disabled = false;
            var errMsg = privateFailText(res);
            setBanner(listResult, errMsg, "error");
            ui.toast(errMsg, "danger");
            return;
          }
          applyAllowlistPayload(res.data);
          var okMsg = addMessage(res.data);
          setBanner(listResult, okMsg, "ok");
          ui.toast(okMsg, "ok");
        });
        return;
      }

      var blockedDismiss = ev.target && ev.target.closest ? ev.target.closest("[data-private-blocked-dismiss]") : null;
      if (blockedDismiss) {
        var dismissHost = blockedDismiss.getAttribute("data-private-blocked-dismiss") || "";
        if (!dismissHost) return;
        blockedDismiss.disabled = true;
        ui.request(API + "/blocked/" + encodeURIComponent(dismissHost), { method: "DELETE" }).then(function (res) {
          if (!res.ok) {
            blockedDismiss.disabled = false;
            var errMsg = privateFailText(res);
            setBanner(listResult, errMsg, "error");
            ui.toast(errMsg, "danger");
            return;
          }
          applyAllowlistPayload(res.data);
          var okMsg = tr(P + "blocked.dismissed", { host: dismissHost });
          setBanner(listResult, okMsg, "ok");
          ui.toast(okMsg, "ok");
        });
        return;
      }

      var blockedClearAll = ev.target && ev.target.closest ? ev.target.closest("[data-private-blocked-clear-all]") : null;
      if (blockedClearAll) {
        blockedClearAll.disabled = true;
        ui.request(API + "/blocked", { method: "DELETE" }).then(function (res) {
          if (!res.ok) {
            blockedClearAll.disabled = false;
            var errMsg = privateFailText(res);
            setBanner(listResult, errMsg, "error");
            ui.toast(errMsg, "danger");
            return;
          }
          var cleared = res.data && res.data.cleared != null ? Number(res.data.cleared) : 0;
          applyAllowlistPayload(res.data);
          var okMsg = tr(P + "blocked.cleared_all", { count: cleared });
          setBanner(listResult, okMsg, "ok");
          ui.toast(okMsg, "ok");
        });
        return;
      }

      var confirmBtn = ev.target && ev.target.closest ? ev.target.closest("[data-private-discover-confirm]") : null;
      if (confirmBtn) {
        var checkedBoxes = Array.prototype.slice.call(discoverOutput.querySelectorAll('input[data-private-discover-check]:checked:not(:disabled)'));
        var selectedHosts = checkedBoxes.map(function (box) { return box.getAttribute("data-private-discover-check") || ""; }).filter(Boolean);
        if (!selectedHosts.length) {
          setBanner(discoverResult, tr(P + "discover.no_selection"), "error");
          return;
        }
        confirmBtn.disabled = true;
        var batch = selectedHosts.map(function (h) { return { host: h, include_subdomains: false, note: "" }; });
        ui.request(API, { method: "POST", body: { entries: batch } }).then(function (res) {
          if (!res.ok) {
            confirmBtn.disabled = false;
            var errMsg = privateFailText(res);
            setBanner(discoverResult, errMsg, "error");
            ui.toast(errMsg, "danger");
            return;
          }
          applyAllowlistPayload(res.data);
          var okMsg = addMessage(res.data);
          setBanner(discoverResult, okMsg, "ok");
          ui.toast(okMsg, "ok");
        });
      }
    });

    renderAll();
    loadAllowlist();
  }

  // The embedding model of each shared knowledge base, with the mark "re-embed required" (GET /kb as the admin gives "embed_provider", "embed_model", and "reembed_required").
  function initProvidersEmbedCard() {
    var host = document.getElementById("admin-providers-embed-host");
    var ui = window.ClaireUi;
    if (!host || !ui) return;
    ui.request("/kb").then(function (r) {
      var kbs = (r.ok && r.data && r.data.knowledge_bases) || [];
      var counts = {};
      var reembed = {};
      kbs.forEach(function (k) {
        var m = k.embed_model ? (k.embed_provider ? k.embed_provider + " / " : "") + k.embed_model : tr("console.js.admin.providers.embed_none");
        counts[m] = (counts[m] || 0) + 1;
        if (k.reembed_required) reembed[m] = (reembed[m] || 0) + 1;
      });
      var rows = Object.keys(counts).map(function (m) { return { model: m, kbs: counts[m], reembed: reembed[m] || 0 }; });
      host.innerHTML = '<section class="console-subcard claire-card" aria-label="' + ui.esc(tr("console.js.admin.providers.embed_card")) + '"><h2><span data-icon="database"></span> ' + ui.esc(tr("console.js.admin.providers.embed_card")) + "</h2>" +
        ui.renderTable({
          caption: tr("console.js.admin.providers.embed_card"),
          columns: [
            { label: tr("console.js.admin.providers.embed_model"), render: function (x) { return '<code class="pref-mono">' + ui.esc(x.model) + "</code>"; } },
            { label: ui.t("kb.pub.nav_kbs"), key: "kbs" },
            { label: ui.t("kb.pub.reembed_badge"), render: function (x) { return x.reembed ? '<span class="claire-tag danger">' + ui.esc(x.reembed) + "</span>" : '<span class="claire-tag ok">0</span>'; } }
          ],
          rows: rows
        }) + "</section>";
      ui.enhance(host);
    });
  }

  // Shared KB oversight (/syndication?stage=contribute&tab=oversight, design Section 10.3): all shared knowledge bases, those without an active moderator, moderator assignment, failed merge jobs. There is no admin list route: the list is GET /kb as the admin, which has "active_moderators" and "reembed_required".
  function initAdminKbSection(opts) {
    var host = document.getElementById("admin-kb-host");
    var ui = window.ClaireUi;
    var dlgs = window.ClaireKbDialogs;
    if (!host || !ui || !dlgs) return;
    if (host.dataset.adminKbMounted === "1") {
      if (opts && opts.reload && typeof host._adminKbReload === "function") host._adminKbReload();
      return;
    }
    host.dataset.adminKbMounted = "1";
    var filterVal = "all";
    var items = [];
    var failed = {};
    var loadError = null;

    function load() {
      ui.request("/kb").then(function (r) {
        items = (r.ok && r.data && r.data.knowledge_bases) || [];
        loadError = r.ok ? null : r;
        // The failed merge jobs: the contributions with the state "failed" of each shared knowledge base.
        return Promise.all(items.map(function (k) {
          return ui.request("/kb/" + encodeURIComponent(k.number) + "/contributions?state=failed").then(function (cr) {
            failed[String(k.number)] = (cr.ok && cr.data && cr.data.contributions) || [];
          });
        }));
      }).then(draw);
    }

    function failures(k) { return failed[String(k.number)] || []; }

    function draw() {
      var filtered = items.filter(function (k) {
        if (filterVal === "warn") return !k.active_moderators || !!k.reembed_required || failures(k).length > 0;
        return true;
      });
      // The knowledge bases without an active moderator come first (design Section 10.2). The sort is stable: the sequence of the server stays in each of the two groups.
      filtered.sort(function (a, b) { return (a.active_moderators > 0 ? 1 : 0) - (b.active_moderators > 0 ? 1 : 0); });
      host.innerHTML = '<section class="console-subcard claire-card" aria-label="' + ui.esc(tr("console.js.admin.kb.title")) + '">' +
        '<div class="console-card-head claire-card-head"><h2><span data-icon="folder"></span> ' + ui.esc(tr("console.js.admin.kb.title")) + "</h2>" +
        ui.renderChips({
          name: "admin-kb-filter",
          label: tr("console.js.admin.kb.filter_label"),
          value: filterVal,
          options: [
            { value: "all", label: tr("console.js.admin.kb.filter_all") },
            { value: "warn", label: tr("console.js.admin.kb.filter_warn") }
          ]
        }) + "</div>" +
        (loadError ? '<div class="claire-note warn"><span>' + ui.esc(ui.errorText(loadError)) + "</span></div>" : "") +
        ui.renderTable({
          caption: tr("console.js.admin.kb.title"),
          columns: [
            { label: ui.t("kb.dlg.col_kb"), render: function (k) { return '<a href="/kb/' + ui.esc(k.number) + '/"><strong>' + ui.esc(k.label) + '</strong></a> <code class="pref-mono">' + ui.esc(k.number) + "</code>"; } },
            { label: ui.t("kb.knowledge_type.label"), render: function (k) { return dlgs.knowledgeTypeTag(k.knowledge_type); } },
            { label: ui.t("kb.pub.col_mods"), render: function (k) {
              return k.active_moderators > 0 ? ui.esc(k.active_moderators) : '<span class="claire-tag warn">' + ui.esc(ui.t("kb.pub.no_mod_warn")) + "</span>";
            } },
            { label: ui.t("kb.dlg.col_state"), render: function (k) {
              var h = '<span class="claire-tag ' + (k.state === "archived" ? "warn" : "ok") + '">' + ui.esc(dlgs.stateLabel(k.state)) + "</span>";
              if (k.reembed_required) h += ' <span class="claire-tag danger">' + ui.esc(ui.t("kb.pub.reembed_badge")) + "</span>";
              if (failures(k).length) h += ' <span class="claire-tag danger">' + ui.esc(tr("console.js.admin.kb.failed_count", { count: failures(k).length })) + "</span>";
              return h;
            } },
            { label: ui.t("kb.pub.col_actions"), actions: true, render: function (k) {
              var menu = [
                { href: "/syndication?stage=contribute&tab=kb_manage&kb=" + encodeURIComponent(k.number), label: ui.t("kb.pub.kb_review_manage"), icon: "inbox" },
                { action: "assign_mod", value: k.number, label: tr("console.js.admin.kb.assign_mod"), icon: "user" },
                { action: "change_type", value: k.number, label: tr("kb.knowledge_type.change"), icon: "edit" }
              ];
              if (failures(k).length) menu.push({ action: "retry_merge", value: k.number, label: tr("console.js.admin.kb.retry_merge"), icon: "restore" });
              menu.push({ sep: true });
              menu.push({ action: "delete_kb", value: k.number, label: tr("console.js.admin.kb.delete_kb"), icon: "trash", danger: true });
              return ui.renderRowMenu(menu, k.label || k.number);
            } }
          ],
          rows: filtered
        }) + "</section>";
      ui.enhance(host);
      host.querySelectorAll('input[name="admin-kb-filter"]').forEach(function (inp) {
        inp.addEventListener("change", function () { filterVal = inp.value; draw(); });
      });
    }

    host.addEventListener("click", function (ev) {
      var link = ev.target && ev.target.closest ? ev.target.closest("a.claire-menu-item[href]") : null;
      if (link && window.ClaireSyndicationMediation && typeof window.ClaireSyndicationMediation.openKbManage === "function") {
        try {
          var u = new URL(link.getAttribute("href"), window.location.origin);
          var kbParam = u.searchParams.get("kb");
          if (u.pathname === "/syndication" && u.searchParams.get("tab") === "kb_manage" && kbParam && !ev.metaKey && !ev.ctrlKey && !ev.shiftKey && !ev.altKey && ev.button === 0) {
            ev.preventDefault();
            var pop = link.closest("[popover]");
            if (pop && typeof pop.hidePopover === "function") { try { pop.hidePopover(); } catch (_e) {} }
            window.ClaireSyndicationMediation.openKbManage(kbParam);
            return;
          }
        } catch (_err) {}
      }
      var mi = ev.target && ev.target.closest ? ev.target.closest("[data-menu-action]") : null;
      if (!mi) return;
      var act = mi.getAttribute("data-menu-action");
      var kbNum = mi.getAttribute("data-menu-value");
      var kb = items.find(function (k) { return String(k.number) === String(kbNum); }) || {};
      if (act === "assign_mod") {
        ui.openDialog({
          title: tr("console.js.admin.kb.assign_mod"),
          icon: "user",
          bodyHtml: '<label class="console-field claire-field" for="admin-assign-acc">' + ui.esc(tr("console.js.admin.kb.assign_prompt_label")) + '<input id="admin-assign-acc" class="pref-input claire-input" inputmode="numeric" pattern="[0-9]+" required/></label>',
          onSubmit: function (_d, body) {
            var acc = body.querySelector("#admin-assign-acc").value.trim();
            if (!acc) return false;
            // PUT /api/admin/kb/{number}/moderators/{account}: the account is its public number. The route needs a recent sign-in; the request helper opens the re-authentication dialog.
            return ui.request("/api/admin/kb/" + encodeURIComponent(kbNum) + "/moderators/" + encodeURIComponent(acc), { method: "PUT" }).then(function (res) {
              if (!res.ok) { ui.toast(ui.errorText(res), "danger"); return false; }
              load();
              return true;
            });
          }
        });
      } else if (act === "change_type") {
        dlgs.openKnowledgeTypeDialog({ kbNumber: kbNum, kbLabel: kb.label, current: kb.effective_knowledge_type || kb.knowledge_type, isAdmin: true, onChanged: function () { load(); } });
      } else if (act === "retry_merge") {
        // POST /kb/{number}/contributions/{contribution}/retry for each failed contribution.
        Promise.all(failures(kb).map(function (c) {
          return ui.request("/kb/" + encodeURIComponent(kbNum) + "/contributions/" + encodeURIComponent(c.number) + "/retry", { method: "POST", body: {} });
        })).then(function (results) {
          var bad = results.filter(function (res) { return !res.ok || (res.data && res.data.contribution && res.data.contribution.state === "failed"); });
          if (bad.length) ui.toast(ui.errorText(bad[0].ok ? { error: bad[0].data.contribution.reason } : bad[0]), "danger");
          load();
        });
      } else if (act === "delete_kb") {
        dlgs.openDeleteKbDialog({ kbNumber: kbNum, kbLabel: kb.label, onDeleted: function () { load(); } });
      }
    });
    host._adminKbReload = load;
    load();
  }

  // The review of the shadow records of the same-subject source merge (docs/implementation/EXPANSION.md §3.1): a person gives each record a verdict, and the report compares the model with the verdicts. Only this WebUI gives verdicts; the CLI of the agents reads only.
  function initExpansionReview(host) {
    var ui = window.ClaireUi;
    if (!host || !ui) return;
    var pendingOnly = true;

    function percent(value) { return value == null ? tr("console.js.admin.expansion_review.no_data") : (Math.round(Number(value) * 1000) / 10) + "%"; }
    function score(value) { return value == null ? "—" : Number(value).toFixed(2); }
    function link(title, url, fallback) {
      var text = ui.esc(title || fallback);
      var href = ui.webUrl(url);
      return href ? '<a href="' + ui.esc(href) + '" target="_blank" rel="noopener noreferrer">' + text + "</a>" : text;
    }

    function render(data) {
      var report = data.report || {};
      var records = data.records || [];
      var h = '<section class="console-subcard claire-card no-split" aria-label="' + ui.esc(tr("console.js.admin.expansion_review.title")) + '">';
      h += '<h2><span data-icon="merge"></span> ' + ui.esc(tr("console.js.admin.expansion_review.title")) + "</h2>";
      h += '<p class="hint">' + ui.esc(tr("console.js.admin.expansion_review.desc")) + "</p>";
      if (data.mode !== "shadow") h += '<div class="claire-note warn" data-review-mode-off><span>' + ui.esc(tr("console.js.admin.expansion_review.mode_off")) + "</span></div>";
      h += '<div class="pref-stat-row" data-review-report>';
      h += '<div class="pref-stat"><b>' + ui.esc(report.records || 0) + "</b><span>" + ui.esc(tr("console.js.admin.expansion_review.records")) + "</span></div>";
      h += '<div class="pref-stat"><b>' + ui.esc(report.judged || 0) + "</b><span>" + ui.esc(tr("console.js.admin.expansion_review.judged")) + "</span></div>";
      h += '<div class="pref-stat"><b>' + ui.esc(report.pending || 0) + "</b><span>" + ui.esc(tr("console.js.admin.expansion_review.pending")) + "</span></div>";
      h += '<div class="pref-stat"><b data-metric="precision">' + ui.esc(percent(report.precision)) + "</b><span>" + ui.esc(tr("console.js.admin.expansion_review.precision")) + "</span></div>";
      h += '<div class="pref-stat"><b data-metric="recall">' + ui.esc(percent(report.recall)) + "</b><span>" + ui.esc(tr("console.js.admin.expansion_review.recall")) + "</span></div>";
      h += '<div class="pref-stat"><b data-metric="accuracy">' + ui.esc(percent(report.accuracy)) + "</b><span>" + ui.esc(tr("console.js.admin.expansion_review.accuracy")) + "</span></div>";
      h += "</div>";
      h += '<p class="hint">' + ui.esc(tr("console.js.admin.expansion_review.matrix", { tp: report.tp || 0, fp: report.fp || 0, fn: report.fn || 0, tn: report.tn || 0 })) + "</p>";
      h += '<div class="pref-row"><div class="pref-row-label"><label for="admin-expansion-pending-only"><strong>' + ui.esc(tr("console.js.admin.expansion_review.pending_only")) + '</strong></label></div><input id="admin-expansion-pending-only" type="checkbox" switch data-review-pending ' + (pendingOnly ? "checked" : "") + "/></div>";
      if (!records.length) {
        h += '<p class="hint" data-review-empty>' + ui.esc(tr("console.js.admin.expansion_review.empty")) + "</p>";
      }
      h += '<ul class="claire-review-list" data-review-list>';
      records.forEach(function (r) {
        var model = r.same_subject ? tr("console.js.admin.expansion_review.model_same") : tr("console.js.admin.expansion_review.model_different");
        var verdict = r.verdict ? tr("console.js.admin.expansion_review.verdict_" + r.verdict) : tr("console.js.admin.expansion_review.verdict_none");
        h += '<li data-record="' + ui.esc(r.id) + '">';
        h += "<div><strong>#" + ui.esc(r.id) + "</strong> " + link(r.parent.title, r.parent.url, r.parent.document_id) + " → " + link(r.child.title, r.child.url, r.child.url) + "</div>";
        h += '<div class="hint">' + ui.esc(tr("console.js.admin.expansion_review.model", { model: model, relevance: score(r.relevance), quality: score(r.quality) })) + "</div>";
        if (r.reason) h += '<div class="hint">' + ui.esc(tr("console.js.admin.expansion_review.reason", { reason: r.reason })) + "</div>";
        h += '<div data-review-verdict>' + ui.esc(tr("console.js.admin.expansion_review.verdict", { verdict: verdict })) + (r.verdict_note ? " — " + ui.esc(r.verdict_note) : "") + "</div>";
        h += '<div class="console-actions claire-actions">';
        h += '<input type="text" class="pref-input claire-input" maxlength="500" data-review-note placeholder="' + ui.esc(tr("console.js.admin.expansion_review.note")) + '" value="' + ui.esc(r.verdict_note || "") + '"/>';
        h += '<button type="button" class="pref-btn pref-btn-sm" data-verdict="same">' + ui.esc(tr("console.js.admin.expansion_review.set_same")) + "</button>";
        h += '<button type="button" class="pref-btn pref-btn-sm" data-verdict="different">' + ui.esc(tr("console.js.admin.expansion_review.set_different")) + "</button>";
        if (r.verdict) h += '<button type="button" class="pref-btn pref-btn-danger pref-btn-sm" data-verdict="clear">' + ui.esc(tr("console.js.admin.expansion_review.clear")) + "</button>";
        h += "</div></li>";
      });
      h += "</ul></section>";
      host.innerHTML = h;
      ui.enhance(host);
      host.querySelector("[data-review-pending]").addEventListener("change", function (ev) {
        pendingOnly = ev.target.checked;
        load();
      });
      host.querySelectorAll("[data-verdict]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          var item = btn.closest("[data-record]");
          var value = btn.getAttribute("data-verdict");
          var note = item.querySelector("[data-review-note]").value;
          ui.request("/api/admin/expansion/shadow/" + encodeURIComponent(item.getAttribute("data-record")) + "/verdict", {
            method: "PUT",
            body: { verdict: value === "clear" ? null : value, note: value === "clear" ? "" : note }
          }).then(function (res) {
            if (!res.ok) { ui.toast(ui.errorText(res), "danger"); return; }
            ui.toast(tr("console.js.admin.expansion_review.saved"), "success");
            load();
          });
        });
      });
    }

    function load() {
      ui.request("/api/admin/expansion/shadow?limit=100" + (pendingOnly ? "&pending=1" : "")).then(function (res) {
        if (!res.ok) {
          host.innerHTML = '<section class="console-subcard claire-card"><h2><span data-icon="merge"></span> ' + ui.esc(tr("console.js.admin.expansion_review.title")) + '</h2><div class="claire-note warn"><span>' + ui.esc(ui.errorText(res)) + "</span></div></section>";
          ui.enhance(host);
          return;
        }
        render(res.data || {});
      });
    }
    load();
  }

  // Theme judgement (/syndication?stage=contribute&tab=themes, design Section 10.3): the themes, the last judgement run, the thresholds, the reputation numbers, the adjustments of Section 8.3, and the agreement of decisions.
  function initAdminThemesV2(host, opts) {
    var ui = window.ClaireUi;
    var dlgs = window.ClaireKbDialogs;
    if (!host || !ui || !dlgs) return;
    if (host.dataset.adminThemesMounted === "1") {
      if (opts && opts.reload && typeof host._adminThemesReload === "function") host._adminThemesReload();
      return;
    }
    host.dataset.adminThemesMounted = "1";
    var activeTab = "judge";
    var selectedThemeNum = "";
    var lastReport = null;

    // The catalog text of a setting key or of a report field; a key without text shows as the key.
    function settingLabel(prefix, name) {
      var key = prefix + name;
      var text = tr(key);
      return text === key ? String(name) : text;
    }

    // "min" is the lowest value that the server takes; the default is 0.
    function numberField(id, label, value, step, min) {
      return '<label class="console-field claire-field" for="' + id + '">' + ui.esc(label) + '<input id="' + id + '" type="number" class="pref-input claire-input" min="' + (min || "0") + '" step="' + step + '" value="' + ui.esc(value == null ? "" : value) + '"/></label>';
    }
    function percent(value) { return value == null ? "—" : Math.round(Number(value) * 100) + "%"; }
    function fail(res) { ui.toast(ui.errorText(res), "danger"); }
    function topEntitiesOf(th) { return Array.isArray(th && th.top_entities) ? th.top_entities.map(function (s) { return String(s || "").trim(); }).filter(Boolean) : []; }

    function load() {
      Promise.all([
        ui.request("/api/admin/themes"),
        ui.request("/api/admin/reputations"),
        ui.request("/api/admin/auto-contribution")
      ]).then(function (all) {
        var thRes = all[0], repRes = all[1], autoRes = all[2];
        var data = (thRes.ok && thRes.data) || {};
        var themes = data.themes || [];
        var cfg = data.settings || {};
        var agreement = data.decision_agreement || [];
        var repSettings = (repRes.ok && repRes.data && repRes.data.settings) || {};
        var accounts = (repRes.ok && repRes.data && repRes.data.accounts) || [];
        var autoSettings = (autoRes.ok && autoRes.data && autoRes.data.settings) || {};
        var levels = { good: 0, limited: 0, low: 0 };
        accounts.forEach(function (a) { if (levels[a.level] != null) levels[a.level] += 1; });
        if (!themes.some(function (x) { return String(x.number) === selectedThemeNum; })) selectedThemeNum = themes.length ? String(themes[0].number) : "";
        var curTh = themes.find(function (x) { return String(x.number) === selectedThemeNum; }) || null;
        var lastRun = data.last_run_at ? window.ClaireTime.dateTime(Number(data.last_run_at)) : "—";

        var judgeHtml = '<section class="console-subcard claire-card">' +
          '<div class="console-card-head claire-card-head"><h2><span data-icon="bolt"></span> ' + ui.esc(tr("console.js.admin.themes.tab_judge")) + "</h2>" +
          '<button type="button" class="pref-btn pref-btn-accent claire-btn pri" id="adm-th-run-now">' + ui.esc(tr("console.js.admin.themes.run_now")) + "</button></div>" +
          (thRes.ok ? "" : '<div class="claire-note warn"><span>' + ui.esc(ui.errorText(thRes)) + "</span></div>") +
          '<div class="pref-stat-row claire-kpis">' +
          '<div class="pref-stat claire-kpi"><strong>' + ui.esc(themes.filter(function (x) { return x.state === "active"; }).length) + "</strong><span>" + ui.esc(tr("console.js.admin.themes.kpi_themes")) + "</span></div>" +
          '<div class="pref-stat claire-kpi"><strong>' + ui.esc(levels.good) + " / " + ui.esc(levels.limited) + " / " + ui.esc(levels.low) + "</strong><span>" + ui.esc(tr("console.js.admin.themes.kpi_levels")) + "</span></div>" +
          '<div class="pref-stat claire-kpi"><strong>' + ui.esc(lastRun) + "</strong><span>" + ui.esc(tr("console.js.admin.themes.kpi_last_run")) + "</span></div>" +
          "</div>" +
          (lastReport ? '<div class="claire-note ok"><span>' + ui.esc(tr("console.js.admin.themes.run_done")) + " " + ui.esc(Object.keys(lastReport).map(function (k) { return settingLabel("console.js.admin.themes.report.", k) + ": " + (typeof lastReport[k] === "object" ? JSON.stringify(lastReport[k]) : lastReport[k]); }).join(" · ")) + "</span></div>" : "") +
          '<form id="adm-th-thresh-form" class="console-form-grid">' +
          numberField("th-tm", tr("console.js.admin.themes.th_theme_match"), cfg.theme_match_threshold, "0.01") +
          numberField("th-dm", tr("console.js.admin.themes.th_doc_match"), cfg.document_match_threshold, "0.01") +
          numberField("th-am", tr("console.js.admin.themes.th_auto_min"), autoSettings.auto_match_threshold, "0.01") +
          numberField("th-ar", tr("console.js.admin.themes.th_auto_run_documents"), autoSettings.auto_run_documents, "1") +
          // The keys of contributions.LIMITS are integers of 1 or more; "remote_revision_min_seconds" is 0 or more (contributions._LIMIT_MINIMUM).
          numberField("th-sx", tr("console.js.admin.themes.th_submission_max_documents"), cfg.submission_max_documents, "1", "1") +
          // The limits for contributions that accounts of other servers offer (KNOWLEDGE_FEDERATION_DESIGN.md KS2, KS3): keys of PUT /api/admin/themes/settings.
          numberField("th-ra", tr("console.js.admin.themes.th_remote_account_pending_limit"), cfg.remote_account_pending_limit, "1", "1") +
          numberField("th-rd", tr("console.js.admin.themes.th_remote_domain_pending_limit"), cfg.remote_domain_pending_limit, "1", "1") +
          numberField("th-ro", tr("console.js.admin.themes.th_remote_domain_daily_offers"), cfg.remote_domain_daily_offers, "1", "1") +
          // The limits of the knowledge federation for each other server (KNOWLEDGE_FEDERATION.md Section 14.1): keys of PUT /api/admin/themes/settings.
          numberField("th-da", tr("console.js.admin.themes.th_remote_domain_daily_activities"), cfg.remote_domain_daily_activities, "1", "1") +
          numberField("th-db", tr("console.js.admin.themes.th_remote_domain_daily_bytes"), cfg.remote_domain_daily_bytes, "1", "1") +
          numberField("th-kf", tr("console.js.admin.themes.th_kb_followers_limit"), cfg.kb_followers_limit, "1", "1") +
          numberField("th-df", tr("console.js.admin.themes.th_remote_domain_followers_limit"), cfg.remote_domain_followers_limit, "1", "1") +
          numberField("th-rm", tr("console.js.admin.themes.th_remote_revision_min_seconds"), cfg.remote_revision_min_seconds, "1", "0") +
          numberField("th-dv", tr("console.js.admin.themes.th_remote_domain_daily_revisions"), cfg.remote_domain_daily_revisions, "1", "1") +
          '<div class="console-actions claire-actions" style="grid-column:1 / -1"><button type="submit" class="pref-btn pref-btn-accent claire-btn pri">' + ui.esc(tr("console.js.admin.themes.save_thresholds")) + "</button></div></form></section>" +
          '<section class="console-subcard claire-card" id="adm-th-principles"><h2><span data-icon="list"></span> ' + ui.esc(tr("console.js.admin.themes.principles_title")) + '</h2><ol class="console-theme-principles">' +
          "<li><strong>" + ui.esc(tr("console.js.admin.themes.principles_clustering_title")) + '</strong><p class="hint claire-hint">' + ui.esc(tr("console.js.admin.themes.principles_clustering_desc")) + "</p></li>" +
          "<li><strong>" + ui.esc(tr("console.js.admin.themes.principles_worldview_title")) + '</strong><p class="hint claire-hint">' + ui.esc(tr("console.js.admin.themes.principles_worldview_desc")) + "</p></li>" +
          "<li><strong>" + ui.esc(tr("console.js.admin.themes.principles_schedule_title")) + '</strong><p class="hint claire-hint">' + ui.esc(tr("console.js.admin.themes.principles_schedule_desc")) + "</p></li>" +
          "<li><strong>" + ui.esc(tr("console.js.admin.themes.principles_admin_title")) + '</strong><p class="hint claire-hint">' + ui.esc(tr("console.js.admin.themes.principles_admin_desc")) + "</p></li>" +
          "</ol></section>";

        var adjLeft = '<div class="claire-list-col">' +
          '<button type="button" class="pref-btn pref-btn-sm claire-btn claire-btn-sm" id="adm-th-create">' + ui.esc(tr("console.js.admin.themes.create_theme")) + "</button>" +
          (themes.length ? themes.map(function (th) {
            var thEnts = topEntitiesOf(th);
            var entPreview = thEnts.length ? thEnts.slice(0, 3).join(" · ") : tr("console.js.admin.themes.no_top_entities");
            return '<button type="button" class="claire-list-item' + (curTh && String(curTh.number) === String(th.number) ? " active" : "") + '" data-pick-th="' + ui.esc(th.number) + '"><div class="claire-list-item-row"><strong>' + ui.esc(th.label) + "</strong>" + dlgs.knowledgeTypeTag(th.knowledge_type) + '</div><div class="claire-list-item-sub"><span>' + ui.esc(tr("console.js.admin.themes.state_" + th.state)) + (th.label_locked ? " · " + ui.esc(tr("console.js.admin.themes.label_locked")) : "") + '</span><span class="console-theme-entities-preview" data-theme-top-entities-preview>' + ui.esc(entPreview) + "</span></div></button>";
          }).join("") : '<div class="console-subcard claire-card"><p class="hint claire-hint">' + ui.esc(ui.t("kb.ui.empty_list")) + "</p></div>") + "</div>";

        var curTopEntities = topEntitiesOf(curTh);
        var topEntitiesHtml = '<div class="console-theme-entities" data-theme-top-entities><span class="console-theme-entities-label">' + ui.esc(tr("console.js.admin.themes.top_entities_label")) + '</span><div class="claire-tags">' + (curTopEntities.length ? curTopEntities.map(function (ent) { return '<span class="claire-tag">' + ui.esc(ent) + "</span>"; }).join("") : '<span class="hint claire-hint">' + ui.esc(tr("console.js.admin.themes.no_top_entities")) + "</span>") + "</div></div>";

        var adjRight = '<div class="claire-detail-col"><div class="console-subcard claire-card">' + (curTh ? (
          '<div class="console-card-head claire-card-head"><h3><a href="/themes/' + ui.esc(curTh.number) + '/" target="_blank" rel="noopener noreferrer">' + ui.esc(curTh.label) + ' ↗</a></h3><div class="console-actions claire-actions">' +
          (curTh.label_locked ? '<button type="button" class="pref-btn pref-btn-sm claire-btn sec claire-btn-sm" id="adm-th-unlock">' + ui.esc(tr("console.js.admin.themes.unlock_label")) + "</button>" : "") +
          (curTh.state !== "merged" ? '<button type="button" class="pref-btn pref-btn-danger pref-btn-sm claire-btn danger claire-btn-sm" id="adm-th-merge">' + ui.esc(tr("console.js.admin.themes.merge_btn")) + "</button>" : "") +
          '<button type="button" class="pref-btn pref-btn-danger pref-btn-sm claire-btn danger claire-btn-sm" id="adm-th-delete">' + ui.esc(tr("console.js.admin.themes.delete_btn")) + "</button>" +
          "</div></div>" +
          topEntitiesHtml +
          '<form id="adm-th-rename-form" class="console-form-row"><label class="console-field claire-field" for="adm-th-label" style="flex:1;min-width:220px">' + ui.esc(tr("console.js.admin.themes.rename_label")) + '<input id="adm-th-label" class="pref-input claire-input" value="' + ui.esc(curTh.label) + '" required/></label><button type="submit" class="pref-btn claire-btn sec">' + ui.esc(tr("console.js.admin.themes.rename_btn")) + "</button></form>" +
          ui.renderTable({
            caption: curTh.label,
            columns: [
              // A shared knowledge base of another server ("remote" true) has the link to its origin and the domain of its server; its adjustments use "remote_id".
              { label: ui.t("kb.dlg.col_kb"), render: function (k) {
                if (k.remote) return (ui.webUrl(k.url) ? '<a href="' + ui.esc(ui.webUrl(k.url)) + '" target="_blank" rel="noopener noreferrer">' + ui.esc(k.label) + " ↗</a>" : ui.esc(k.label)) + ' <span class="claire-hint">' + ui.esc(k.server) + "</span>";
                var isCanonical = Boolean(!k.is_personal && curTh.canonical_kb_number && String(k.number) === String(curTh.canonical_kb_number));
                return '<a href="/kb/' + ui.esc(k.number) + '/" target="_blank" rel="noopener noreferrer">' + ui.esc(k.label) + ' ↗</a> <span class="claire-hint">' + ui.esc(ui.t(k.is_personal ? "themes.kb_personal" : "themes.kb_shared")) + "</span>" + (isCanonical ? ' <span class="claire-tag acc" data-theme-canonical-pill="' + ui.esc(k.number) + '">' + ui.esc(tr("console.js.admin.themes.canonical_pill")) + "</span>" : "");
              } },
              { label: tr("console.js.admin.themes.col_membership"), render: function (k) { return '<span class="claire-tag' + (k.excluded ? " danger" : (k.pinned ? " ok" : "")) + '">' + ui.esc(tr(k.excluded ? "console.js.admin.themes.member_excluded" : (k.pinned ? "console.js.admin.themes.member_pinned" : "console.js.admin.themes.member_computed"))) + "</span>" + (k.score != null ? ' <span class="claire-hint">' + ui.esc(Number(k.score).toFixed(2)) + "</span>" : ""); } },
              { label: ui.t("kb.pub.col_actions"), actions: true, render: function (k) {
                // A merged theme takes no adjustment (409 "theme_merged"): it has no membership menu.
                if (curTh.state === "merged") return "—";
                var menu = [];
                var ref = k.remote ? "remote:" + k.remote_id : k.number;
                if (!k.pinned) menu.push({ action: "th_pin", value: ref, label: tr("console.js.admin.themes.pin_kb"), icon: "plus" });
                if (!k.excluded) menu.push({ action: "th_exclude", value: ref, label: tr("console.js.admin.themes.exclude_kb"), icon: "block", danger: true });
                if (k.pinned || k.excluded) menu.push({ action: "th_computed", value: ref, label: tr("console.js.admin.themes.reset_kb"), icon: "restore" });
                if (!k.remote && !k.is_personal) {
                  var isCanonical = Boolean(curTh.canonical_kb_number && String(k.number) === String(curTh.canonical_kb_number));
                  if (menu.length) menu.push({ sep: true });
                  if (isCanonical) {
                    menu.push({ action: "th_canonical_clear", value: k.number, label: tr("console.js.admin.themes.canonical_clear"), icon: "close" });
                  } else if (!k.excluded) {
                    menu.push({ action: "th_canonical_set", value: k.number, label: tr("console.js.admin.themes.canonical_set"), icon: "check" });
                  }
                }
                return ui.renderRowMenu(menu, k.label);
              } }
            ],
            rows: curTh.knowledge_bases || []
          }) +
          (curTh.state !== "merged" ? '<form id="adm-th-pin-form" class="console-form-row"><label class="console-field claire-field" for="adm-th-pin-kb" style="flex:1;min-width:220px">' + ui.esc(tr("console.js.admin.themes.pin_number_label")) + '<input id="adm-th-pin-kb" class="pref-input claire-input" inputmode="numeric" pattern="[0-9]+" required/></label><button type="submit" class="pref-btn claire-btn sec">' + ui.esc(tr("console.js.admin.themes.pin_kb")) + "</button></form>" : "")
        ) : '<p class="hint claire-hint">' + ui.esc(ui.t("kb.ui.empty_list")) + "</p>") + "</div></div>";

        var agreeHtml = '<section class="console-subcard claire-card"><h2><span data-icon="chart"></span> ' + ui.esc(tr("console.js.admin.themes.tab_agree")) + "</h2>" +
          '<p class="hint claire-hint">' + ui.esc(tr("console.js.admin.themes.agree_hint")) + "</p>" + ui.renderTable({
          caption: tr("console.js.admin.themes.tab_agree"),
          columns: [
            { label: ui.t("kb.dlg.col_kb"), render: function (a) { return a.knowledge_base ? '<a href="/kb/' + ui.esc(a.knowledge_base) + '/">' + ui.esc(a.label || a.knowledge_base) + "</a>" : "—"; } },
            { label: tr("console.js.admin.themes.col_decisions"), render: function (a) { return ui.esc(a.decisions); } },
            { label: tr("console.js.admin.themes.col_agreement"), render: function (a) { return ui.esc(percent(a.agreement)); } }
          ],
          rows: agreement
        }) + "</section>";

        var repHtml = '<section class="console-subcard claire-card"><h2><span data-icon="users"></span> ' + ui.esc(tr("console.js.admin.themes.tab_rep")) + "</h2>" +
          '<form id="adm-rep-form" class="console-form-grid">' + Object.keys(repSettings).map(function (key) {
          return '<label class="console-field claire-field" for="rep-' + ui.esc(key) + '">' + ui.esc(settingLabel("console.js.admin.themes.rep.", key)) + '<input id="rep-' + ui.esc(key) + '" data-rep-key="' + ui.esc(key) + '" type="number" class="pref-input claire-input" min="0" step="any" value="' + ui.esc(repSettings[key]) + '"/></label>';
        }).join("") + '<div class="console-actions claire-actions" style="grid-column:1 / -1"><button type="submit" class="pref-btn pref-btn-accent claire-btn pri">' + ui.esc(tr("console.js.admin.themes.rep_save")) + "</button></div></form>" +
          ui.renderTable({
            caption: tr("console.js.admin.themes.tab_rep"),
            columns: [
              { label: ui.t("kb.dlg.col_account"), render: function (a) { return ui.esc(a.display_name || a.account) + ' <span class="claire-hint">' + ui.esc(a.account) + "</span>"; } },
              { label: tr("console.js.admin.themes.col_level"), render: function (a) { return '<span class="claire-tag ' + (a.level === "good" ? "ok" : (a.level === "limited" ? "warn" : "danger")) + '">' + ui.esc(ui.t("kb.level." + a.level)) + "</span>"; } },
              { label: ui.t("console.js.kb.rep_approval_180"), render: function (a) { return ui.esc(percent(a.approval_rate)) + ' <span class="claire-hint">' + ui.esc(a.decisions || 0) + "</span>"; } }
            ],
            rows: accounts
          }) + "</section>";

        host.innerHTML = ui.renderTabs({
          id: "admin-themes-tabs",
          ariaLabel: tr("console.js.admin.themes.title"),
          active: activeTab,
          tabs: [
            { id: "judge", label: tr("console.js.admin.themes.tab_judge"), icon: "bolt", html: judgeHtml },
            { id: "adj", label: tr("console.js.admin.themes.tab_adj"), icon: "folder", html: '<div class="claire-split">' + adjLeft + adjRight + "</div>" },
            { id: "agree", label: tr("console.js.admin.themes.tab_agree"), icon: "chart", html: agreeHtml },
            { id: "rep", label: tr("console.js.admin.themes.tab_rep"), icon: "users", html: repHtml }
          ]
        });
        ui.enhance(host);

        var tRoot = host.querySelector("#admin-themes-tabs");
        if (tRoot) tRoot.addEventListener("claire:tabchange", function (ev) { activeTab = ev.detail.tab; });
        var runBtn = host.querySelector("#adm-th-run-now");
        if (runBtn) runBtn.addEventListener("click", function () {
          runBtn.disabled = true;
          ui.request("/api/admin/themes/judge", { method: "POST", body: {} }).then(function (rr) {
            if (!rr.ok) { runBtn.disabled = false; fail(rr); return; }
            lastReport = (rr.data && rr.data.report) || {};
            load();
          });
        });
        var tForm = host.querySelector("#adm-th-thresh-form");
        if (tForm) tForm.addEventListener("submit", function (ev) {
          ev.preventDefault();
          // The two thresholds of the judgement and each key of contributions.LIMITS are keys of PUT /api/admin/themes/settings; "auto_match_threshold" and "auto_run_documents" are keys of PUT /api/admin/auto-contribution. An empty field is not sent: the server keeps its value.
          var put = function (body, id, key) {
            var raw = host.querySelector(id).value;
            if (raw !== "") body[key] = Number(raw);
          };
          var themeBody = {}, autoBody = {};
          put(themeBody, "#th-tm", "theme_match_threshold");
          put(themeBody, "#th-dm", "document_match_threshold");
          put(themeBody, "#th-sx", "submission_max_documents");
          put(themeBody, "#th-ra", "remote_account_pending_limit");
          put(themeBody, "#th-rd", "remote_domain_pending_limit");
          put(themeBody, "#th-ro", "remote_domain_daily_offers");
          put(themeBody, "#th-da", "remote_domain_daily_activities");
          put(themeBody, "#th-db", "remote_domain_daily_bytes");
          put(themeBody, "#th-kf", "kb_followers_limit");
          put(themeBody, "#th-df", "remote_domain_followers_limit");
          put(themeBody, "#th-rm", "remote_revision_min_seconds");
          put(themeBody, "#th-dv", "remote_domain_daily_revisions");
          put(autoBody, "#th-am", "auto_match_threshold");
          put(autoBody, "#th-ar", "auto_run_documents");
          Promise.all([
            Object.keys(themeBody).length ? ui.request("/api/admin/themes/settings", { method: "PUT", body: themeBody }) : Promise.resolve({ ok: true }),
            Object.keys(autoBody).length ? ui.request("/api/admin/auto-contribution", { method: "PUT", body: autoBody }) : Promise.resolve({ ok: true })
          ]).then(function (results) {
            var bad = results.find(function (rr) { return !rr.ok; });
            if (bad) { fail(bad); return; }
            ui.toast(tr("console.js.admin.themes.saved"), "ok");
            load();
          });
        });
        var repForm = host.querySelector("#adm-rep-form");
        if (repForm) repForm.addEventListener("submit", function (ev) {
          ev.preventDefault();
          var body = {};
          repForm.querySelectorAll("[data-rep-key]").forEach(function (input) {
            var key = input.getAttribute("data-rep-key");
            if (input.value !== "" && Number(input.value) !== Number(repSettings[key])) body[key] = Number(input.value);
          });
          if (!Object.keys(body).length) return;
          ui.request("/api/admin/reputations/settings", { method: "PUT", body: body }).then(function (rr) {
            if (!rr.ok) { fail(rr); return; }
            ui.toast(tr("console.js.admin.themes.saved"), "ok");
            load();
          });
        });
        host.querySelectorAll("[data-pick-th]").forEach(function (b) {
          b.addEventListener("click", function () { selectedThemeNum = b.getAttribute("data-pick-th"); load(); });
        });
        var cBtn = host.querySelector("#adm-th-create");
        if (cBtn) cBtn.addEventListener("click", function () {
          ui.openDialog({
            title: tr("console.js.admin.themes.create_theme"),
            icon: "plus",
            bodyHtml: '<p class="hint claire-hint">' + ui.esc(tr("console.js.admin.themes.create_hint")) + "</p>" +
              '<label class="console-field claire-field" for="new-ct-lbl">' + ui.esc(tr("console.js.admin.themes.rename_label")) + '<input id="new-ct-lbl" class="pref-input claire-input" required/></label>' +
              '<label class="console-field claire-field" for="new-ct-knowledge-type">' + ui.esc(ui.t("kb.knowledge_type.label")) + '<select id="new-ct-knowledge-type" class="pref-select claire-select"><option value="real">' + ui.esc(ui.t("kb.knowledge_type.real")) + '</option><option value="fictional">' + ui.esc(ui.t("kb.knowledge_type.fictional")) + "</option></select></label>",
            onSubmit: function (_d, body) {
              var lbl = body.querySelector("#new-ct-lbl").value.trim();
              if (!lbl) return false;
              return ui.request("/api/admin/themes", { method: "POST", body: { label: lbl, knowledge_type: body.querySelector("#new-ct-knowledge-type").value } }).then(function (rr) {
                if (!rr.ok) { fail(rr); return false; }
                if (rr.data && rr.data.theme) selectedThemeNum = String(rr.data.theme.number);
                load();
                return true;
              });
            }
          });
        });
        function patchTheme(body, successMsg) {
          ui.request("/api/admin/themes/" + encodeURIComponent(curTh.number), { method: "PATCH", body: body }).then(function (rr) {
            if (!rr.ok) { fail(rr); return; }
            if (successMsg) ui.toast(successMsg, "ok");
            load();
          });
        }
        function setMembership(kb, membership) {
          // "remote:<id>" is a shared knowledge base of another server (the row menu makes this value).
          var member = String(kb).indexOf("remote:") === 0 ? "/remote-knowledge-bases/" + encodeURIComponent(String(kb).slice(7)) : "/knowledge-bases/" + encodeURIComponent(kb);
          ui.request("/api/admin/themes/" + encodeURIComponent(curTh.number) + member, { method: "PUT", body: { membership: membership } }).then(function (rr) {
            if (!rr.ok) { fail(rr); return; }
            load();
          });
        }
        var unlockBtn = host.querySelector("#adm-th-unlock");
        if (unlockBtn && curTh) unlockBtn.addEventListener("click", function () { patchTheme({ label_locked: false }); });
        var renameForm = host.querySelector("#adm-th-rename-form");
        if (renameForm && curTh) renameForm.addEventListener("submit", function (ev) {
          ev.preventDefault();
          var label = host.querySelector("#adm-th-label").value.trim();
          if (label) patchTheme({ label: label });
        });
        var pinForm = host.querySelector("#adm-th-pin-form");
        if (pinForm && curTh) pinForm.addEventListener("submit", function (ev) {
          ev.preventDefault();
          var kb = host.querySelector("#adm-th-pin-kb").value.trim();
          if (kb) setMembership(kb, "pinned");
        });
        var mergeBtn = host.querySelector("#adm-th-merge");
        if (mergeBtn && curTh) mergeBtn.addEventListener("click", function () {
          dlgs.openMergeThemeDialog({ sourceTheme: curTh, themes: themes, onMerged: function (merged) { selectedThemeNum = merged && merged.theme ? String(merged.theme.number) : ""; load(); } });
        });
        var deleteBtn = host.querySelector("#adm-th-delete");
        if (deleteBtn && curTh) deleteBtn.addEventListener("click", function () {
          ui.openDialog({
            title: tr("console.js.admin.themes.delete_title", { label: curTh.label }),
            icon: "trash",
            danger: true,
            bodyHtml: '<div class="claire-note danger"><span>' + ui.esc(tr("console.js.admin.themes.delete_confirm_warn", { label: curTh.label })) + "</span></div>",
            submitLabel: tr("console.js.admin.themes.delete_submit"),
            onSubmit: function (_d, _b, submitBtn) {
              if (submitBtn) submitBtn.disabled = true;
              return ui.request("/api/admin/themes/" + encodeURIComponent(curTh.number), { method: "DELETE" }).then(function (rr) {
                if (!rr.ok) { if (submitBtn) submitBtn.disabled = false; fail(rr); return false; }
                ui.toast(tr("console.js.admin.themes.delete_done"), "ok");
                selectedThemeNum = "";
                load();
                return true;
              });
            }
          });
        });
        host.querySelectorAll("[data-menu-action]").forEach(function (mi) {
          mi.addEventListener("click", function () {
            if (!curTh) return;
            var act = mi.getAttribute("data-menu-action");
            if (act === "th_canonical_set") {
              patchTheme({ canonical_kb_number: mi.getAttribute("data-menu-value") }, tr("console.js.admin.themes.canonical_saved"));
              return;
            }
            if (act === "th_canonical_clear") {
              patchTheme({ canonical_kb_number: null }, tr("console.js.admin.themes.canonical_cleared"));
              return;
            }
            setMembership(mi.getAttribute("data-menu-value"), act === "th_pin" ? "pinned" : (act === "th_exclude" ? "excluded" : "computed"));
          });
        });
      });
    }
    host._adminThemesReload = load;
    load();
  }

  function initServerSection() {
    var toggle = document.getElementById("admin-member-invites-toggle");
    var resultEl = document.getElementById("server-invites-policy-result");
    if (!toggle || !window.ClaireUi) return;
    toggle.addEventListener("change", function () {
      var next = Boolean(toggle.checked);
      toggle.disabled = true;
      window.ClaireUi.request("/api/admin/server/invites", {
        method: "POST",
        body: { member_invites_enabled: next }
      }).then(function (r) {
        toggle.disabled = false;
        if (!r.ok || !r.data) {
          toggle.checked = !next;
          var errMsg = r.error === "reauth_cancelled" ? tr("console.js.admin.server.invites_reauth_cancelled") : (window.ClaireUi.errorText(r) || tr("console.js.admin.server.invites_failed"));
          showStatusBanner(resultEl, errMsg, true);
          return;
        }
        var saved = Boolean(r.data.member_invites_enabled);
        toggle.checked = saved;
        var okMsg = tr(saved ? "console.js.admin.server.invites_enabled" : "console.js.admin.server.invites_disabled");
        showStatusBanner(resultEl, okMsg, false);
        window.ClaireUi.toast(okMsg, "ok");
      });
    });
  }

  // /admin/webmcp: the server policy switch of WebMCP. Only this browser keeps the state (localStorage); the server side is not implemented.
  function initWebmcpSection() {
    var webmcpToggle = document.getElementById("admin-webmcp-enabled");
    var webmcpHint = document.getElementById("admin-webmcp-policy-hint");
    if (!webmcpToggle) return;
    try {
      var saved = window.localStorage.getItem("claire_admin_webmcp_enabled");
      if (saved === "0") webmcpToggle.checked = false;
    } catch (_e) {}
    var syncHint = function () {
      if (!webmcpHint) return;
      webmcpHint.textContent = webmcpToggle.checked ? tr("console.js.admin.webmcp.on") : tr("console.js.admin.webmcp.off");
    };
    syncHint();
    webmcpToggle.addEventListener("change", function () {
      try {
        window.localStorage.setItem("claire_admin_webmcp_enabled", webmcpToggle.checked ? "1" : "0");
      } catch (_e) {}
      syncHint();
    });
  }

  function initAdminSection(bootstrap) {
    var panels = window.ClaireManagePanels || {};
    var section = bootstrap.section;
    if (section === "server") {
      initServerSection();
    } else if (section === "providers") {
      var provHost = document.getElementById("admin-providers-host");
      if (provHost && typeof panels.renderProviderManager === "function") {
        panels.renderProviderManager(provHost, { showClose: false, canWrite: true, isAdmin: true });
      }
      initProvidersEmbedCard();
    } else if (section === "limits") {
      var limHost = document.getElementById("admin-limits-host");
      if (limHost && typeof panels.renderLimitManager === "function") {
        panels.renderLimitManager(limHost, { showClose: false, canWrite: true, isAdmin: true });
      }
    } else if (section === "shadows") {
      // LABORATORY_DESIGN.md LB3: the review of the same-subject source merge is on /laboratory/shadows.
      initExpansionReview(document.getElementById("admin-expansion-review-host"));
    } else if (section === "themes") {
      var themeHost = document.getElementById("admin-themes-host");
      if (themeHost) initAdminThemesV2(themeHost);
    } else if (section === "kb") {
      initAdminKbSection();
    } else if (section === "accounts") {
      initAccountsSection(bootstrap);
    } else if (section === "idp") {
      initIdpSection(bootstrap);
    } else if (section === "audit") {
      initAuditSection();
    } else if (section === "webmcp") {
      initWebmcpSection();
    } else if (section === "federation") {
      initFederationSection();
    } else if (section === "storage") {
      initStorageSection();
    } else if (section === "translation") {
      initTranslationSection();
    } else if (section === "plugins") {
      initPluginsSection();
    }
  }

  function init() {
    bindThemeSelector();
    bindReauthModal();
    var bootstrap = parseBootstrap();
    if (!bootstrap || (bootstrap.area !== "admin" && bootstrap.area !== "moderation" && bootstrap.area !== "laboratory")) return;
    initAdminSection(bootstrap);
  }

  window.ClaireConsoleAdmin = {
    mountKbOversight: function (opts) { initAdminKbSection(opts); },
    mountThemes: function (opts) {
      var themeHost = document.getElementById("admin-themes-host");
      if (themeHost) initAdminThemesV2(themeHost, opts);
    }
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();

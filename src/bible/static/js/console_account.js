/* Claire user console controller for the /account sections profile, security, federation, and providers. Design P3-a.
 * Calls only existing APIs: /api/me, /api/me/password, /api/auth/reauth, /api/me/identities*, /api/me/provider-keys*, /api/federation/status, /api/federation/followers.
 * Server text goes into the DOM only through textContent. No inline handlers. No /admin/* calls.
 */
(function () {
  "use strict";

  // Each text of this script is a catalog key (ClaireI18n, static/locales/{en,ko}.json).
  var tr = function (key, params) { return window.ClaireI18n.t(key, params); };

  var ERROR_TEXT = {
    reauth_required: tr("console.js.common.error.reauth_required"),
    step_up_required: tr("console.js.common.error.reauth_required"),
    step_up_requires_session: tr("console.js.common.error.step_up_requires_session"),
    invalid_password: tr("console.js.common.error.invalid_password"),
    password_not_set: tr("console.js.account.error.password_not_set"),
    too_many_attempts: tr("console.js.common.error.too_many_attempts"),
    password_managed_by_idp: tr("console.js.common.error.password_managed_by_idp"),
    identity_managed_by_idp: tr("console.js.common.error.identity_managed_by_idp"),
    invalid_display_name: tr("console.js.account.error.invalid_display_name"),
    invalid_summary: tr("console.js.account.error.invalid_summary"),
    invalid_email: tr("console.js.account.error.invalid_email"),
    email_already_in_use: tr("console.js.account.error.email_already_in_use"),
    rauthy_unavailable: tr("console.js.account.error.rauthy_unavailable"),
    user_not_found: tr("console.js.account.error.rauthy_user_not_found"),
    account_not_active: tr("console.js.account.error.account_not_active"),
    invalid_request: tr("console.js.common.error.invalid_request"),
    unsupported_provider: tr("console.js.account.error.unsupported_provider"),
    invalid_api_key: tr("console.js.account.error.invalid_api_key"),
    key_not_found: tr("console.js.account.keys.empty"),
    key_unreadable: tr("console.js.account.error.key_unreadable"),
    follower_not_found: tr("console.js.account.error.follower_not_found"),
    cannot_unlink_last_credential: tr("console.js.account.error.cannot_unlink_last_credential"),
    passkey_not_found: tr("console.js.account.error.passkey_not_found"),
    unauthorized: tr("console.js.common.error.unauthorized")
  };


  function parseBootstrap() {
    var el = document.getElementById("console-bootstrap");
    if (!el || !el.textContent) return null;
    try {
      return JSON.parse(el.textContent);
    } catch (_err) {
      return null;
    }
  }

  // A <time> element in the zone of the account (ClaireTime, time.js), or "-" when the value is not an instant.
  function timeNode(value) {
    return (typeof value === "number" && window.ClaireTime.element(value, "dateTime")) || "-";
  }

  function resultEl(scope) {
    return scope ? scope.querySelector("[data-settings-result]") : null;
  }

  function show(scope, text, isError) {
    var out = resultEl(scope);
    if (!out) return;
    out.textContent = text;
    out.setAttribute("data-state", isError ? "error" : "ok");
  }

  function errorText(status, body) {
    if (body && body.error === "password_rejected" && body.message) return body.message;
    if (body && body.error === "username_rejected" && body.message) return body.message;
    if (body && body.error === "invalid_email") {
      if (body.reason && /^[a-z0-9_]+$/.test(body.reason)) {
        var reasonKey = "console.js.account.error.email_" + body.reason;
        var reasonText = tr(reasonKey);
        if (reasonText !== reasonKey) return reasonText;
      }
      if (body.message) return body.message;
    }
    if (body && body.error === "key_verification_unavailable") {
      return tr("console.js.account.error.key_verification_unavailable");
    }
    if (body && body.error === "key_verification_failed") {
      return tr("console.js.account.error.key_verification_failed") + (body.message ? " " + body.message : "");
    }
    if (body && typeof body.error === "string" && ERROR_TEXT[body.error]) return ERROR_TEXT[body.error];
    if (body && typeof body.detail === "string" && body.detail) return body.detail + " (HTTP " + status + ")";
    return tr("console.js.common.http_error", { status: status });
  }

  function focusReauth() {
    var form = document.querySelector("form[data-settings-form='reauth']");
    if (!form) return;
    var field = form.querySelector("input[name='password']");
    if (field) field.focus();
  }

  function request(method, url, payload) {
    var init = { method: method, credentials: "same-origin", headers: { "Accept": "application/json" } };
    if (payload !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(payload);
    }
    return fetch(url, init).then(function (res) {
      return res.json().catch(function () { return null; }).then(function (body) {
        if (res.status === 401 && body && body.error === "reauth_required") focusReauth();
        return { ok: res.ok, status: res.status, body: body };
      });
    });
  }

  // --- /account/providers: metadata only. The server never returns key text or partial characters. ---

  function renderModelPolicy(policy) {
    if (!policy) return;
    // The administrator values are only the defaults. Each allowed model can be selected (no baseline).
    var defaults = (policy.admin_defaults || {}).extract_graph || {};
    var prefs = policy.model_prefs || {};
    var modelSel = document.querySelector("[data-byok-model-select]");
    if (modelSel) {
      while (modelSel.firstChild) modelSel.removeChild(modelSel.firstChild);
      var defOpt = document.createElement("option");
      defOpt.value = "";
      defOpt.textContent = tr("console.js.account.byok.model_auto", { model: defaults.model || "-" });
      modelSel.appendChild(defOpt);
      var preferredVal = prefs.model || "";
      if (preferredVal && prefs.effort && !/-(?:none|minimal|low|medium|high|xhigh|max)$/i.test(preferredVal)) {
        preferredVal = preferredVal + "-" + String(prefs.effort).toLowerCase();
      }
      (Array.isArray(policy.allowed_models) ? policy.allowed_models : []).forEach(function (m) {
        if (!m) return;
        var opt = document.createElement("option");
        opt.value = String(m);
        opt.textContent = String(m);
        if (preferredVal && preferredVal === m) opt.selected = true;
        modelSel.appendChild(opt);
      });
    }
  }

  function refreshKeys() {
    return request("GET", "/api/me/provider-keys?include_policy=1").then(function (r) {
      if (r.ok && r.body && r.body.model_policy) renderModelPolicy(r.body.model_policy);
    });
  }

  // After a change of the key, the page reads /account/providers again and replaces the two cards that the change touches: what applies (#settings-effective) and the key card (#settings-keys). The message stays next to the buttons of the new key card.
  function refreshProviderCards(text, isError) {
    return fetch("/account/providers", { credentials: "same-origin", headers: { "Accept": "text/html" } }).then(function (res) {
      return res.ok ? res.text() : null;
    }).then(function (html) {
      if (!html) return;
      var doc = new DOMParser().parseFromString(html, "text/html");
      ["settings-effective", "settings-keys"].forEach(function (id) {
        var fresh = doc.getElementById(id);
        var current = document.getElementById(id);
        if (fresh && current) current.replaceWith(document.importNode(fresh, true));
      });
      var form = document.getElementById("settings-keys");
      if (form) {
        bindForm(form);
        show(form, text, isError);
      }
      if (window.ClaireUi && typeof window.ClaireUi.enhance === "function") window.ClaireUi.enhance(document.getElementById("settings-effective"));
      return refreshKeys();
    });
  }

  // --- /account/security: Rauthy MFA and passkeys ---

  function rauthySecurityBox() {
    return document.querySelector("[data-rauthy-security]");
  }

  function renderRauthySecurityStatus(status) {
    var box = rauthySecurityBox();
    if (!box || !status) return;
    var mfaDd = box.querySelector("[data-rauthy-sec-field='mfa']");
    if (mfaDd) {
      mfaDd.replaceChildren();
      var pill = document.createElement("span");
      pill.className = "pref-pill";
      if (status.status === "not_linked") {
        pill.setAttribute("data-tone", "neutral");
        pill.textContent = tr("console.js.account.rauthy_security.not_linked");
      } else if (status.status !== "ok") {
        pill.setAttribute("data-tone", "warn");
        pill.textContent = tr("console.js.account.rauthy_security.unavailable");
      } else if (status.mfa_enabled) {
        pill.setAttribute("data-tone", "ok");
        pill.textContent = tr("console.js.account.rauthy_security.mfa_active");
      } else {
        pill.setAttribute("data-tone", "neutral");
        pill.textContent = tr("console.js.account.rauthy_security.mfa_inactive");
      }
      mfaDd.appendChild(pill);
    }
    var countDd = box.querySelector("[data-rauthy-sec-field='passkey_count']");
    if (countDd) {
      var count = typeof status.passkey_count === "number" ? status.passkey_count : 0;
      countDd.textContent = status.status === "ok" ? tr("console.js.account.rauthy_security.passkey_count", { count: count }) : "-";
    }
    var tbody = document.getElementById("rauthy-passkeys-tbody") || box.querySelector("[data-rauthy-passkeys-tbody]");
    if (!tbody) return;
    while (tbody.firstChild) tbody.removeChild(tbody.firstChild);
    var items = Array.isArray(status.passkeys) ? status.passkeys : [];
    if (!items.length) {
      var tr0 = document.createElement("tr");
      var td0 = document.createElement("td");
      td0.colSpan = 4;
      td0.style.color = "var(--muted)";
      td0.style.textAlign = "center";
      td0.textContent = status.status === "not_linked"
        ? tr("console.js.account.rauthy_security.not_linked")
        : (status.status !== "ok" ? tr("console.js.account.rauthy_security.unavailable") : tr("console.js.account.rauthy_security.empty"));
      tr0.appendChild(td0);
      tbody.appendChild(tr0);
      return;
    }
    items.forEach(function (pk) {
      var row = document.createElement("tr");
      var name = String(pk.name || "");
      [name, timeNode(pk.registered_at), timeNode(pk.last_used_at)].forEach(function (text) {
        var td = document.createElement("td");
        td.append(text);
        row.appendChild(td);
      });
      var tdBtn = document.createElement("td");
      var btn = document.createElement("button");
      btn.type = "button";
      btn.className = "pref-btn pref-btn-danger";
      btn.textContent = tr("console.js.account.rauthy_security.delete");
      btn.setAttribute("data-passkey-delete", name);
      tdBtn.appendChild(btn);
      row.appendChild(tdBtn);
      tbody.appendChild(row);
    });
  }

  function loadRauthySecurity(announce) {
    var box = rauthySecurityBox();
    if (!box) return Promise.resolve();
    return request("GET", "/api/me/security/rauthy").then(function (r) {
      if (r.ok && r.body) {
        renderRauthySecurityStatus(r.body);
        if (announce) show(box, tr("console.js.account.rauthy_security.refreshed"), false);
      } else {
        show(box, tr("console.js.account.rauthy_security.load_failed") + " " + errorText(r.status, r.body), true);
      }
    });
  }

  function bindRauthySecurity() {
    var box = rauthySecurityBox();
    if (!box) return;
    loadRauthySecurity(false).catch(function () {
      show(box, tr("console.js.common.network_error"), true);
    });
    box.addEventListener("click", function (ev) {
      var refreshBtn = ev.target.closest("[data-rauthy-security-refresh]");
      if (refreshBtn) {
        refreshBtn.disabled = true;
        loadRauthySecurity(true).catch(function () {
          show(box, tr("console.js.common.network_error"), true);
        }).then(function () {
          refreshBtn.disabled = false;
        });
        return;
      }
      var delBtn = ev.target.closest("[data-passkey-delete]");
      if (delBtn) {
        var name = delBtn.getAttribute("data-passkey-delete") || "";
        if (!name || !window.confirm(tr("console.js.account.rauthy_security.delete_confirm", { name: name }))) return;
        delBtn.disabled = true;
        var submitDelete = function () {
          return request("DELETE", "/api/me/security/rauthy/passkeys/" + encodeURIComponent(name));
        };
        submitDelete().then(function (r) {
          if (needsStepUp(r) && box.getAttribute("data-reauth-mode") !== "session") {
            return openStepUpDialog({
              text: tr("console.js.account.stepup.passkey_text"),
              confirm: tr("console.js.account.stepup.passkey_confirm")
            }).then(function (confirmed) {
              if (!confirmed) return null;
              return submitDelete();
            });
          }
          return r;
        }).then(function (r) {
          if (!r) return;
          if (r.ok) {
            show(box, tr("console.js.account.rauthy_security.deleted", { name: name }), false);
            return loadRauthySecurity(false);
          }
          show(box, errorText(r.status, r.body), true);
        }).catch(function () {
          show(box, tr("console.js.common.network_error"), true);
        }).then(function () {
          delBtn.disabled = false;
        });
      }
    });
  }

  // --- /account/security: linked identities ---

  function identitiesBox() {
    return document.querySelector("[data-settings-identities]");
  }

  function renderIdentities(items, providerNames) {
    var tbody = document.querySelector("[data-identities-tbody]");
    if (!tbody) return;
    while (tbody.firstChild) tbody.removeChild(tbody.firstChild);
    if (!items.length) {
      var tr0 = document.createElement("tr");
      var td0 = document.createElement("td");
      td0.colSpan = 4;
      td0.style.color = "var(--muted)";
      td0.style.textAlign = "center";
      td0.textContent = tr("console.js.account.identities.empty");
      tr0.appendChild(td0);
      tbody.appendChild(tr0);
      return;
    }
    items.forEach(function (ident) {
      var row = document.createElement("tr");
      var name = providerNames[ident.provider_id] || ident.provider_id;
      [String(name), timeNode(ident.linked_at), timeNode(ident.last_login_at)].forEach(function (text) {
        var td = document.createElement("td");
        td.append(text);
        row.appendChild(td);
      });
      var tdBtn = document.createElement("td");
      if (ident.managed === true) {
        // The origin link of an account that a trusted IdP entry manages has no unlink action (the server refuses it with 409 "identity_managed_by_idp").
        tdBtn.textContent = tr("console.js.account.identities.managed");
        tdBtn.setAttribute("data-identity-managed", String(ident.provider_id));
      } else {
        var btn = document.createElement("button");
        btn.type = "button";
        btn.className = "pref-btn pref-btn-danger";
        btn.textContent = tr("console.js.account.identities.unlink");
        btn.setAttribute("data-identity-unlink", String(ident.provider_id));
        btn.setAttribute("data-identity-sub", String(ident.sub));
        tdBtn.appendChild(btn);
      }
      row.appendChild(tdBtn);
      tbody.appendChild(row);
    });
  }

  function loadIdentities(providerNames) {
    var box = identitiesBox();
    if (!box) return Promise.resolve();
    return request("GET", "/api/me/identities").then(function (r) {
      if (r.ok && Array.isArray(r.body)) {
        renderIdentities(r.body, providerNames);
      } else {
        show(box, tr("console.js.account.identities.load_failed") + " " + errorText(r.status, r.body), true);
      }
    });
  }

  function bindIdentities(bootstrapExtra) {
    var box = identitiesBox();
    if (!box) return;
    var providerNames = {};
    (bootstrapExtra.identity_providers || []).forEach(function (p) {
      providerNames[p.id] = p.display_name;
    });
    loadIdentities(providerNames).catch(function () {
      show(box, tr("console.js.common.network_error"), true);
    });
    box.addEventListener("click", function (ev) {
      var linkBtn = ev.target.closest("[data-identity-link]");
      if (linkBtn) {
        var pid = linkBtn.getAttribute("data-identity-link") || "";
        linkBtn.disabled = true;
        request("POST", "/api/me/identities/oidc/" + encodeURIComponent(pid) + "/start").then(function (r) {
          var target = r.ok && r.body ? r.body.authorization_url : null;
          if (typeof target === "string" && /^https?:\/\//i.test(target)) {
            window.location.assign(target);
            return;
          }
          show(box, r.ok ? tr("console.js.account.identities.bad_auth_url") : errorText(r.status, r.body), true);
        }).catch(function () {
          show(box, tr("console.js.common.network_error"), true);
        }).then(function () {
          linkBtn.disabled = false;
        });
        return;
      }
      var unlinkBtn = ev.target.closest("[data-identity-unlink]");
      if (unlinkBtn) {
        var providerId = unlinkBtn.getAttribute("data-identity-unlink") || "";
        var sub = unlinkBtn.getAttribute("data-identity-sub") || "";
        if (!window.confirm(tr("console.js.account.identities.unlink_confirm"))) return;
        unlinkBtn.disabled = true;
        var url = "/api/me/identities/oidc/" + encodeURIComponent(providerId) + "?sub=" + encodeURIComponent(sub);
        request("DELETE", url).then(function (r) {
          if (r.ok) {
            show(box, tr("console.js.account.identities.unlinked"), false);
            return loadIdentities(providerNames);
          }
          show(box, errorText(r.status, r.body), true);
        }).catch(function () {
          show(box, tr("console.js.common.network_error"), true);
        }).then(function () {
          unlinkBtn.disabled = false;
        });
      }
    });
  }

  // --- /account/federation: actor state and followers (Fedify sidecar design Sections 9.2 and 11) ---

  // The server has the same table (console_federation_panels.ACTOR_STATE_TEXT).
  var ACTOR_STATE_TEXT = {
    active: tr("console.js.account.federation.state.active"),
    account_not_active: tr("console.js.account.federation.state.account_not_active"),
    no_username: tr("console.js.account.federation.state.no_username")
  };

  function setFederationField(name, text) {
    var dd = document.querySelector("[data-federation-field='" + name + "']");
    if (dd) dd.textContent = text;
  }

  function renderFederationStatus(status) {
    setFederationField("handle", status.handle || tr("console.js.account.federation.handle_unset"));
    setFederationField("actor_id", status.actor_id || "-");
    setFederationField("actor_state", ACTOR_STATE_TEXT[status.actor_state] || String(status.actor_state));
    // An account is an actor regardless of profile discoverability.
    setFederationField("discoverable", tr(status.discoverable ? "console.js.account.federation.discoverable.on" : "console.js.account.federation.discoverable.off"));
    if (status.followers && typeof status.followers.total === "number") {
      setFederationField("followers_total", status.followers.total.toLocaleString("en-US"));
    }
    var card = document.getElementById("settings-federation-status");
    if (card) card.setAttribute("data-actor-state", String(status.actor_state));
  }

  function followerRow(item) {
    var row = document.createElement("tr");
    row.setAttribute("data-follower", String(item.id));
    var tdActor = document.createElement("td");
    var code = document.createElement("code");
    code.className = "pref-mono";
    code.textContent = String(item.actor_iri);
    tdActor.appendChild(code);
    var tdTime = document.createElement("td");
    tdTime.append(timeNode(item.created_at));
    var tdBtn = document.createElement("td");
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "pref-btn pref-btn-danger";
    btn.textContent = tr("console.js.account.followers.remove");
    btn.setAttribute("data-follower-remove", String(item.actor_iri));
    tdBtn.appendChild(btn);
    [tdActor, tdTime, tdBtn].forEach(function (td) { row.appendChild(td); });
    return row;
  }

  function bindFederation() {
    var box = document.querySelector("[data-federation-followers]");
    if (!box) return;
    var tbody = box.querySelector("[data-followers-tbody]");
    var more = box.querySelector("[data-followers-more]");
    var nextMaxId = null;

    function showEmptyRow() {
      var row = document.createElement("tr");
      row.setAttribute("data-followers-empty", "");
      var td = document.createElement("td");
      td.colSpan = 3;
      td.style.color = "var(--muted)";
      td.style.textAlign = "center";
      td.textContent = tr("console.js.account.followers.empty");
      row.appendChild(td);
      tbody.appendChild(row);
    }

    // Gets one page. Without a cursor the list starts again from the newest follower.
    function loadPage(maxId) {
      var url = "/api/federation/followers" + (maxId ? "?max_id=" + encodeURIComponent(maxId) : "");
      return request("GET", url).then(function (r) {
        if (!r.ok || !r.body || !Array.isArray(r.body.items)) {
          show(box, tr("console.js.account.followers.load_failed") + " " + errorText(r.status, r.body), true);
          return;
        }
        if (!maxId) {
          while (tbody.firstChild) tbody.removeChild(tbody.firstChild);
          if (!r.body.items.length) showEmptyRow();
        }
        r.body.items.forEach(function (item) { tbody.appendChild(followerRow(item)); });
        nextMaxId = typeof r.body.next_max_id === "string" ? r.body.next_max_id : null;
        if (more) more.hidden = !nextMaxId;
        if (typeof r.body.total === "number") setFederationField("followers_total", r.body.total.toLocaleString("en-US"));
      });
    }

    function refreshStatus() {
      return request("GET", "/api/federation/status").then(function (r) {
        if (r.ok && r.body) renderFederationStatus(r.body);
      });
    }

    loadPage(null).catch(function () {
      show(box, tr("console.js.common.network_error"), true);
    });
    if (more) {
      more.addEventListener("click", function () {
        if (!nextMaxId) return;
        more.disabled = true;
        loadPage(nextMaxId).catch(function () {
          show(box, tr("console.js.common.network_error"), true);
        }).then(function () {
          more.disabled = false;
        });
      });
    }
    box.addEventListener("click", function (ev) {
      var btn = ev.target.closest("[data-follower-remove]");
      if (!btn) return;
      var actorIri = btn.getAttribute("data-follower-remove") || "";
      if (!window.confirm(tr("console.js.account.followers.remove_confirm"))) return;
      btn.disabled = true;
      request("DELETE", "/api/federation/followers", { actor_iri: actorIri }).then(function (r) {
        // An unknown follower means that the row left the list in the meantime. The list is read again in the two cases.
        if (r.ok || (r.body && r.body.error === "follower_not_found")) {
          show(box, r.ok ? tr("console.js.account.followers.removed") : errorText(r.status, r.body), !r.ok);
          return loadPage(null).then(refreshStatus);
        }
        show(box, errorText(r.status, r.body), true);
        btn.disabled = false;
      }).catch(function () {
        show(box, tr("console.js.common.network_error"), true);
        btn.disabled = false;
      });
    });
  }

  // --- form handlers ---

  function needsStepUp(r) {
    return Boolean(!r.ok && r.body && ((r.status === 401 && r.body.error === "reauth_required") || (r.status === 403 && r.body.error === "step_up_required")));
  }

  var handlers = {
    "username": function (form) {
      var input = form.elements.namedItem("username");
      var value = input ? input.value : "";
      var submit = function () {
        return request("POST", "/api/me/username", { username: value });
      };
      return submit().then(function (r) {
        if (!r.ok && r.status === 401 && r.body && r.body.error === "reauth_required" && form.getAttribute("data-reauth-mode") !== "session") {
          return openStepUpDialog({
            text: tr("console.js.account.stepup.username_text"),
            confirm: tr("console.js.account.stepup.username_confirm")
          }).then(function (confirmed) {
            if (!confirmed) return null;
            return submit();
          });
        }
        return r;
      }).then(function (r) {
        if (!r) return;
        if (!r.ok || !r.body) {
          show(form, errorText(r.status, r.body), true);
          return;
        }
        if (input && r.body.username) input.value = String(r.body.username);
        var dd = document.querySelector("[data-account-field='username']");
        if (dd && r.body.username) dd.textContent = "@" + String(r.body.username);
        if (r.body.previous_username && r.body.username && r.body.previous_username !== r.body.username) {
          var prevPrefix = "/@" + String(r.body.previous_username) + "/";
          var nextPrefix = "/@" + String(r.body.username) + "/";
          document.querySelectorAll("a[href]").forEach(function (a) {
            var href = a.getAttribute("href");
            if (href && href.indexOf(prevPrefix) === 0) {
              a.setAttribute("href", nextPrefix + href.slice(prevPrefix.length));
            }
          });
        }
        if (r.body.changed && document.getElementById("settings-federation-status")) {
          request("GET", "/api/federation/status").then(function (fr) {
            if (fr.ok && fr.body) renderFederationStatus(fr.body);
          });
        }
        if (!r.body.changed) {
          show(form, tr("console.js.account.username.unchanged"), false);
        } else if (!r.body.case_only && r.body.federation_update_queued) {
          show(form, tr("console.js.account.username.saved_retired_federated", { previous: "@" + String(r.body.previous_username) }), false);
        } else if (!r.body.case_only) {
          show(form, tr("console.js.account.username.saved_retired", { previous: "@" + String(r.body.previous_username) }), false);
        } else if (r.body.federation_update_queued) {
          show(form, tr("console.js.account.username.saved_federated"), false);
        } else {
          show(form, tr("console.js.account.username.saved"), false);
        }
      });
    },
    "email": function (form) {
      var input = form.elements.namedItem("email");
      var value = input ? input.value : "";
      var emailUrl = window.ClaireApi ? window.ClaireApi.url("me.email") : "/api/me/email";
      var submit = function () {
        return request("POST", emailUrl, { email: value });
      };
      return submit().then(function (r) {
        if (needsStepUp(r) && form.getAttribute("data-reauth-mode") !== "session") {
          return openStepUpDialog({
            text: tr("console.js.account.stepup.email_text"),
            confirm: tr("console.js.account.stepup.email_confirm")
          }).then(function (confirmed) {
            if (!confirmed) return null;
            return submit();
          });
        }
        return r;
      }).then(function (r) {
        if (!r) return;
        if (!r.ok || !r.body) {
          show(form, errorText(r.status, r.body), true);
          return;
        }
        if (input && r.body.email) input.value = String(r.body.email);
        var dd = document.querySelector("[data-account-field='email']");
        if (dd) {
          var nextEmail = r.body.email ? String(r.body.email) : "";
          var synced = Boolean(r.body.rauthy_synced);
          dd.replaceChildren();
          var valSpan = document.createElement("span");
          valSpan.setAttribute("data-account-email-value", "");
          valSpan.textContent = nextEmail || tr("console.js.account.email.unset");
          dd.appendChild(valSpan);
          if (nextEmail) {
            dd.appendChild(document.createTextNode(" "));
            var pill = document.createElement("span");
            pill.className = "pref-pill";
            pill.setAttribute("data-tone", synced ? "ok" : "neutral");
            pill.setAttribute("data-account-email-sync", synced ? "synced" : "local");
            pill.textContent = synced ? tr("console.js.account.email.synced") : tr("console.js.account.email.not_synced");
            dd.appendChild(pill);
          }
        }
        show(form, r.body.rauthy_synced ? tr("console.js.account.email.saved_synced") : tr("console.js.account.email.saved"), false);
      });
    },
    "display-name": function (form) {
      var value = form.elements.namedItem("display_name").value;
      return request("PATCH", "/api/me", { display_name: value }).then(function (r) {
        show(form, r.ok ? tr("console.js.common.saved") : errorText(r.status, r.body), !r.ok);
        if (r.ok && r.body) {
          var dd = document.querySelector("[data-account-field='display_name']");
          if (dd) dd.textContent = String(r.body.display_name);
        }
      });
    },
    "summary": function (form) {
      var value = form.elements.namedItem("summary").value;
      return request("PATCH", "/api/me", { summary: value }).then(function (r) {
        show(form, r.ok ? tr("console.js.common.saved") : errorText(r.status, r.body), !r.ok);
        if (r.ok && r.body) {
          var dd = document.querySelector("[data-account-field='summary']");
          if (dd) dd.textContent = r.body.summary ? String(r.body.summary) : tr("console.settings.account.summary_unset");
        }
      });
    },
    "reauth": function (form) {
      var field = form.elements.namedItem("password");
      var value = field.value;
      field.value = "";
      return request("POST", "/api/auth/reauth", { password: value }).then(function (r) {
        value = "";
        show(form, r.ok ? tr("console.js.account.reauth.done") : errorText(r.status, r.body), !r.ok);
      });
    },
    "password": function (form) {
      var current = form.elements.namedItem("current_password");
      var next = form.elements.namedItem("new_password");
      var confirm = form.elements.namedItem("new_password_confirm");
      if (next.value !== confirm.value) {
        show(form, tr("console.js.account.password.mismatch"), true);
        return Promise.resolve();
      }
      var payload = { new_password: next.value };
      if (current && current.value) payload.current_password = current.value;
      var submit = function () {
        return request("POST", "/api/me/password", payload);
      };
      return submit().then(function (r) {
        if (needsStepUp(r) && form.getAttribute("data-reauth-mode") !== "session") {
          return openStepUpDialog({
            text: tr("console.js.account.stepup.password_text"),
            confirm: tr("console.js.account.stepup.password_confirm")
          }).then(function (confirmed) {
            if (!confirmed) return null;
            return submit();
          });
        }
        return r;
      }).then(function (r) {
        if (!r) return;
        if (current) current.value = "";
        next.value = "";
        confirm.value = "";
        if (r.ok) {
          var n = r.body && typeof r.body.other_sessions_revoked === "number" ? r.body.other_sessions_revoked : 0;
          show(form, tr("console.js.account.password.saved", { count: n }), false);
          var dd = document.querySelector("[data-account-field='password']");
          if (dd && !form.hasAttribute("data-rauthy-password")) dd.textContent = tr("console.js.account.password.set");
        } else {
          show(form, errorText(r.status, r.body), true);
        }
      });
    },
    // One card for the key (#settings-keys): the button that the person pressed selects the action. Each result shows next to the buttons.
    "provider-key": function (form, submitter) {
      var action = (submitter && submitter.value) || "save";
      var provider = form.elements.namedItem("provider").value;
      var field = form.elements.namedItem("api_key");
      var modelEl = form.elements.namedItem("model");
      var hasKey = form.getAttribute("data-has-key") === "true";
      if (action === "verify") {
        busy(form);
        return request("POST", "/api/me/provider-keys/verify", { provider: provider }).then(function (r) {
          if (r.ok && r.body) {
            return refreshProviderCards((r.body.ok ? tr("console.js.account.keys.valid") + " " : tr("console.js.account.keys.rejected") + " ") + (r.body.message || ""), !r.body.ok);
          }
          show(form, errorText(r.status, r.body), true);
        });
      }
      if (action === "delete") {
        if (!window.confirm(tr("console.js.account.keys.delete_confirm"))) return Promise.resolve();
        busy(form);
        return request("DELETE", "/api/me/provider-keys?provider=" + encodeURIComponent(provider)).then(function (r) {
          if (r.ok) return refreshProviderCards(tr("console.js.account.keys.deleted"), false);
          show(form, errorText(r.status, r.body), true);
        });
      }
      var value = field ? field.value : "";
      if (!value && !hasKey) {
        show(form, tr("console.js.account.keys.need_key"), true);
        if (field) field.focus();
        return Promise.resolve();
      }
      busy(form);
      if (!value) {
        // Only the model changes: the key is not sent again.
        return request("PATCH", "/api/me/provider-keys", { provider: provider, model: modelEl ? modelEl.value : "" }).then(function (r) {
          if (r.ok) return refreshProviderCards(tr("console.js.account.keys.model_saved"), false);
          show(form, errorText(r.status, r.body), true);
        });
      }
      field.value = "";
      var payload = { provider: provider, api_key: value };
      if (modelEl && modelEl.value) payload.model = modelEl.value;
      return request("PUT", "/api/me/provider-keys", payload).then(function (r) {
        value = "";
        if (r.ok) return refreshProviderCards(tr("console.js.account.keys.saved"), false);
        show(form, errorText(r.status, r.body), true);
      });
    }
  };

  // The status next to the buttons while the request runs (forms guide: announce the result with role="status"; disable the buttons only after a valid submit, against a double post).
  function busy(form) {
    var out = resultEl(form);
    if (!out) return;
    out.textContent = tr("console.js.common.saving");
    out.setAttribute("data-state", "busy");
  }

  function bindForm(form) {
    var handler = handlers[form.getAttribute("data-settings-form")];
    if (!handler || form.dataset.bound === "1") return;
    form.dataset.bound = "1";
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      var buttons = form.querySelectorAll("button[type=submit]");
      Array.prototype.forEach.call(buttons, function (b) { b.disabled = true; });
      handler(form, event.submitter || null).catch(function () {
        show(form, tr("console.js.common.network_error"), true);
      }).then(function () {
        // A refresh can replace the form: the buttons of the old form need no reset then.
        Array.prototype.forEach.call(buttons, function (b) { b.disabled = false; });
      });
    });
  }

  function bindForms() {
    Array.prototype.forEach.call(document.querySelectorAll("form[data-settings-form]"), bindForm);
  }

  // --- Step-up dialog: a change that needs recent authentication opens it (the USERNAME change). The caller gives the text and the label of the confirm button. The profile switch does not use it. ---

  // Resolves to true after POST /api/auth/reauth succeeds, and to false when the user closes the dialog.
  function openStepUpDialog(opts) {
    return new Promise(function (resolve) {
      var dialog = document.createElement("dialog");
      dialog.className = "console-step-up";
      dialog.setAttribute("data-step-up-dialog", "");
      dialog.setAttribute("aria-labelledby", "step-up-title");
      var form = document.createElement("form");
      form.setAttribute("method", "dialog");
      var title = document.createElement("h2");
      title.id = "step-up-title";
      title.textContent = tr("console.js.account.stepup.title");
      var text = document.createElement("p");
      text.className = "hint";
      text.textContent = opts.text;
      text.setAttribute("data-reauth-password", "");
      var label = document.createElement("label");
      label.textContent = tr("console.js.account.stepup.password");
      var field = document.createElement("input");
      field.type = "password";
      field.name = "password";
      field.className = "pref-input";
      field.required = true;
      field.autocomplete = "current-password";
      label.appendChild(field);
      label.setAttribute("data-reauth-password", "");
      // The place of the IdP buttons: an account with a linked IdP can confirm its identity there (the page loads again after the IdP, so the person does the change again).
      var idps = document.createElement("div");
      idps.className = "console-actions";
      idps.setAttribute("data-reauth-idps", "");
      idps.hidden = true;
      var result = document.createElement("p");
      result.className = "result";
      result.setAttribute("data-settings-result", "");
      result.setAttribute("role", "status");
      result.setAttribute("aria-live", "polite");
      var confirm = document.createElement("button");
      confirm.type = "submit";
      confirm.className = "pref-btn pref-btn-accent";
      confirm.setAttribute("data-step-up-confirm", "");
      confirm.setAttribute("data-reauth-password", "");
      confirm.textContent = opts.confirm;
      var cancel = document.createElement("button");
      cancel.type = "button";
      cancel.className = "pref-btn";
      cancel.setAttribute("data-step-up-cancel", "");
      cancel.textContent = tr("common.action.cancel");
      [title, text, label, idps, result, confirm, cancel].forEach(function (node) { form.appendChild(node); });
      dialog.appendChild(form);
      document.body.appendChild(dialog);
      if (window.ClaireConsoleUI && typeof window.ClaireConsoleUI.mountReauth === "function") window.ClaireConsoleUI.mountReauth(dialog);

      var confirmed = false;
      dialog.addEventListener("close", function () {
        field.value = "";
        dialog.remove();
        resolve(confirmed);
      });
      cancel.addEventListener("click", function () { dialog.close(); });
      form.addEventListener("submit", function (event) {
        event.preventDefault();
        var value = field.value;
        field.value = "";
        confirm.disabled = true;
        request("POST", "/api/auth/reauth", { password: value }).then(function (r) {
          value = "";
          if (r.ok) {
            confirmed = true;
            dialog.close();
            return;
          }
          show(form, errorText(r.status, r.body), true);
          field.focus();
        }).catch(function () {
          show(form, tr("console.js.common.network_error"), true);
        }).then(function () {
          confirm.disabled = false;
        });
      });
      dialog.showModal();
      if (!field.disabled) field.focus();
    });
  }

  function bindToggles() {
    var toggles = document.querySelectorAll("input[data-settings-toggle='profile-public']");
    Array.prototype.forEach.call(toggles, function (input) {
      input.addEventListener("change", function () {
        var section = input.closest("section") || input.parentElement;
        var checked = input.checked;
        input.disabled = true;
        // The change needs no confirmation of identity: the switch shows or hides the content of the account.
        request("PATCH", "/api/me", { profile_public: checked ? 1 : 0 }).then(function (r) {
          if (r.ok) {
            show(section, tr("console.js.common.saved"), false);
            var dd = document.querySelector("[data-account-field='profile_public']");
            if (dd) dd.textContent = checked ? tr("console.js.account.profile.public") : tr("console.js.account.profile.private");
          } else {
            input.checked = !checked;
            show(section, errorText(r.status, r.body), true);
          }
        }).catch(function () {
          input.checked = !checked;
          show(section, tr("console.js.common.network_error"), true);
        }).then(function () {
          input.disabled = false;
        });
      });
    });

    // Schema v37: the sources of the documents of the personal knowledge base for other readers. No step-up: the change shows or hides links only.
    var sourceToggle = document.querySelector("input[data-settings-toggle='personal-source-public']");
    if (sourceToggle) {
      sourceToggle.addEventListener("change", function () {
        var section = sourceToggle.closest("[data-source-public]") || sourceToggle.parentElement;
        var checked = sourceToggle.checked;
        sourceToggle.disabled = true;
        request("PATCH", "/api/me", { personal_source_public: checked }).then(function (r) {
          if (r.ok) {
            show(section, tr("console.js.common.saved"), false);
          } else {
            sourceToggle.checked = !checked;
            show(section, errorText(r.status, r.body), true);
          }
        }).catch(function () {
          sourceToggle.checked = !checked;
          show(section, tr("console.js.common.network_error"), true);
        }).then(function () {
          sourceToggle.disabled = false;
        });
      });
    }

    // The option "Delete my activity records" (shared knowledge base design Section 13.2) is a field of the purge action of the admin (PATCH /api/admin/accounts, "delete_activity_records"; console_admin.js). An account has no request that deletes itself, thus this page has no control for the option.
  }

  // The entity language selector (ontology.label_language). The setting changes API responses only, thus the page does not load again.
  function bindEntityLanguageSelect() {
    var select = document.querySelector("select[data-settings-entity-language]");
    if (!select) return;
    var saved = select.value;
    select.addEventListener("change", function () {
      var section = select.closest("section") || select.parentElement;
      var fail = function () {
        select.value = saved;
        show(section, tr("console.js.account.entity_language_error"), true);
      };
      select.disabled = true;
      request("PATCH", "/api/me", { entity_language: select.value || null }).then(function (r) {
        if (r.ok) {
          saved = select.value;
          show(section, tr("console.js.common.saved"), false);
        } else {
          fail();
        }
      }).catch(fail).then(function () {
        select.disabled = false;
      });
    });
  }

  function init() {
    var bootstrap = parseBootstrap();
    if (!bootstrap || bootstrap.area !== "account") return;
    var section = bootstrap.section;
    if (["profile", "security", "federation", "providers"].indexOf(section) < 0) return;
    var extra = bootstrap.settings_account || {};
    bindForms();
    if (section === "profile") {
      bindToggles();
        bindEntityLanguageSelect();
    } else if (section === "security") {
      bindRauthySecurity();
      bindIdentities(extra);
    } else if (section === "federation") {
      bindFederation();
    } else if (section === "providers") {
      if (extra.keys_mode === "byok") {
        refreshKeys();
      }
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();

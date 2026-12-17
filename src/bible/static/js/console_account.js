/* Claire user console controller for the /account sections profile, security, federation, and providers. Design P3-a.
 * Calls only existing APIs: /api/me, /api/me/password, /api/auth/reauth, /api/me/identities*, /api/me/provider-keys*, /api/federation/status, /api/federation/followers, /api/account/federation/blocks, /api/account/profile*.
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
    account_not_active: tr("console.js.account.error.account_not_active"),
    invalid_request: tr("console.js.common.error.invalid_request"),
    unsupported_provider: tr("console.js.account.error.unsupported_provider"),
    invalid_api_key: tr("console.js.account.error.invalid_api_key"),
    key_not_found: tr("console.js.account.keys.empty"),
    key_unreadable: tr("console.js.account.error.key_unreadable"),
    follower_not_found: tr("console.js.account.error.follower_not_found"),
    invalid_target: tr("console.js.account.blocks.error.invalid_target"),
    self_block: tr("console.js.account.blocks.error.self_block"),
    blocked_domain: tr("console.js.account.blocks.error.blocked_domain"),
    unsupported_media_type: tr("console.js.account.profile.error.unsupported_media_type"),
    invalid_image: tr("console.js.account.profile.error.invalid_image"),
    file_too_large: tr("console.js.account.profile.error.file_too_large"),
    invalid_fields: tr("console.js.account.profile.error.invalid_fields"),
    too_many_fields: tr("console.js.account.profile.error.too_many_fields"),
    not_actor: tr("console.js.account.portable.error.not_actor"),
    invalid_gateway: tr("console.js.account.portable.error.invalid_gateway"),
    invalid_alias: tr("console.js.account.portable.error.invalid_alias"),
    weak_passphrase: tr("console.js.account.portable.error.weak_passphrase"),
    did_already_registered: tr("console.js.account.portable.error.did_already_registered"),
    invalid_bundle: tr("console.js.account.portable.error.invalid_bundle"),
    invalid_passphrase: tr("console.js.account.portable.error.invalid_passphrase"),
    invalid_did: tr("console.js.account.portable.error.invalid_did"),
    invalid_private_key: tr("console.js.account.portable.error.invalid_private_key"),
    invalid_actor_path: tr("console.js.account.portable.error.invalid_actor_path"),
    self_move: tr("console.js.account.portable.error.self_move"),
    already_moved: tr("console.js.account.portable.error.already_moved"),
    invalid_media_digest: tr("console.js.account.portable.error.invalid_media_digest"),
    cannot_unlink_last_credential: tr("console.js.account.error.cannot_unlink_last_credential"),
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
    var wrap = document.createElement("div");
    wrap.style.display = "flex";
    wrap.style.alignItems = "center";
    wrap.style.gap = "0.5rem";
    wrap.style.minWidth = "0";

    var rawName = item && (item.name || item.display_name);
    var handle = item && item.handle ? String(item.handle) : "";
    var cleanHandle = handle.replace(/^@+/, "").trim();
    var atIdx = cleanHandle.indexOf("@");
    var shortHandle = atIdx > 0 ? ("@" + cleanHandle.slice(0, atIdx)) : "";
    var displayName = rawName ? String(rawName) : (shortHandle || tr("home.connections.unknown_account"));
    var initialSrc = (rawName || handle || "").replace(/^@+/, "").trim();
    var initial = initialSrc ? initialSrc.slice(0, 1).toUpperCase() : "?";

    var ava = document.createElement("span");
    ava.setAttribute("aria-hidden", "true");
    ava.style.width = "2rem";
    ava.style.height = "2rem";
    ava.style.borderRadius = "0.375rem";
    ava.style.border = "1px solid var(--border)";
    ava.style.background = "var(--panel-bg)";
    ava.style.display = "inline-grid";
    ava.style.placeItems = "center";
    ava.style.flex = "none";
    ava.style.overflow = "hidden";
    ava.style.fontSize = "0.75rem";
    ava.style.fontWeight = "700";

    var avatarUrl = typeof item.avatar_url === "string" && /^(\/|https?:\/\/)/i.test(item.avatar_url.trim()) ? item.avatar_url.trim() : "";
    if (avatarUrl) {
      var img = document.createElement("img");
      img.src = avatarUrl;
      img.alt = "";
      img.loading = "lazy";
      img.decoding = "async";
      img.style.width = "100%";
      img.style.height = "100%";
      img.style.objectFit = "cover";
      img.style.display = "block";
      img.addEventListener("error", function () {
        img.remove();
        ava.textContent = initial;
      });
      ava.appendChild(img);
    } else {
      ava.textContent = initial;
    }

    var textCol = document.createElement("div");
    textCol.style.display = "flex";
    textCol.style.flexDirection = "column";
    textCol.style.gap = "0.125rem";
    textCol.style.minWidth = "0";
    var strong = document.createElement("strong");
    strong.style.overflowWrap = "anywhere";
    strong.textContent = displayName;
    textCol.appendChild(strong);
    if (handle) {
      var code = document.createElement("code");
      code.className = "pref-mono";
      code.textContent = handle;
      textCol.appendChild(code);
    } else if (item && item.host) {
      var hostSpan = document.createElement("span");
      hostSpan.className = "hint";
      hostSpan.textContent = String(item.host);
      textCol.appendChild(hostSpan);
    } else {
      var iriCode = document.createElement("code");
      iriCode.className = "pref-mono";
      iriCode.textContent = String(item.actor_iri || "");
      textCol.appendChild(iriCode);
    }

    wrap.appendChild(ava);
    wrap.appendChild(textCol);
    tdActor.appendChild(wrap);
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

  function blockRow(item) {
    var row = document.createElement("tr");
    row.setAttribute("data-block", String(item.id));
    var tdActor = document.createElement("td");
    if (item.display_name) {
      var strong = document.createElement("strong");
      strong.textContent = String(item.display_name);
      tdActor.appendChild(strong);
      tdActor.appendChild(document.createTextNode(" "));
    }
    var code = document.createElement("code");
    code.className = "pref-mono";
    code.textContent = String(item.actor_iri || item.request || "");
    tdActor.appendChild(code);
    var tdTime = document.createElement("td");
    tdTime.append(timeNode(item.created_at));
    var tdBtn = document.createElement("td");
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "pref-btn";
    btn.textContent = tr("console.js.account.blocks.unblock");
    btn.setAttribute("data-block-remove", String(item.id));
    tdBtn.appendChild(btn);
    [tdActor, tdTime, tdBtn].forEach(function (td) { row.appendChild(td); });
    return row;
  }

  function bindBlockedActors() {
    var box = document.querySelector("[data-federation-blocks]");
    if (!box) return;
    var tbody = box.querySelector("[data-blocks-tbody]");
    var more = box.querySelector("[data-blocks-more]");
    var form = box.querySelector("[data-blocks-form]");
    var targetInput = form ? form.querySelector("input[name='target']") : null;
    var submitBtn = form ? form.querySelector("[data-blocks-submit]") : null;
    var nextMaxId = null;

    function showEmptyRow() {
      var row = document.createElement("tr");
      row.setAttribute("data-blocks-empty", "");
      var td = document.createElement("td");
      td.colSpan = 3;
      td.style.color = "var(--muted)";
      td.style.textAlign = "center";
      td.textContent = tr("console.js.account.blocks.empty");
      row.appendChild(td);
      tbody.appendChild(row);
    }

    function loadPage(maxId) {
      var url = "/api/account/federation/blocks?limit=40" + (maxId ? "&max_id=" + encodeURIComponent(maxId) : "");
      return request("GET", url).then(function (r) {
        if (!r.ok || !r.body || !Array.isArray(r.body.items)) {
          show(box, tr("console.js.account.blocks.load_failed") + " " + errorText(r.status, r.body), true);
          return;
        }
        if (!maxId) {
          while (tbody.firstChild) tbody.removeChild(tbody.firstChild);
          if (!r.body.items.length) showEmptyRow();
        }
        r.body.items.forEach(function (item) { tbody.appendChild(blockRow(item)); });
        nextMaxId = typeof r.body.next_max_id === "string" ? r.body.next_max_id : null;
        if (more) more.hidden = !nextMaxId;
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
    if (form && targetInput) {
      form.addEventListener("submit", function (ev) {
        ev.preventDefault();
        var target = targetInput.value.trim();
        if (!target) return;
        if (submitBtn) submitBtn.disabled = true;
        request("POST", "/api/account/federation/blocks", { target: target }).then(function (r) {
          if (r.ok && r.body) {
            targetInput.value = "";
            show(box, tr(r.body.created ? "console.js.account.blocks.added" : "console.js.account.blocks.already"), false);
            return loadPage(null);
          }
          show(box, errorText(r.status, r.body), true);
        }).catch(function () {
          show(box, tr("console.js.common.network_error"), true);
        }).then(function () {
          if (submitBtn) submitBtn.disabled = false;
        });
      });
    }
    box.addEventListener("click", function (ev) {
      var btn = ev.target.closest("[data-block-remove]");
      if (!btn) return;
      var blockId = btn.getAttribute("data-block-remove") || "";
      btn.disabled = true;
      request("DELETE", "/api/account/federation/blocks/" + encodeURIComponent(blockId)).then(function (r) {
        if (r.ok || (r.body && r.body.error === "block_not_found")) {
          show(box, r.ok ? tr("console.js.account.blocks.removed") : errorText(r.status, r.body), !r.ok);
          return loadPage(null);
        }
        show(box, errorText(r.status, r.body), true);
        btn.disabled = false;
      }).catch(function () {
        show(box, tr("console.js.common.network_error"), true);
        btn.disabled = false;
      });
    });
  }

  function bindFederation() {
    bindBlockedActors();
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

    var hideCollectionsToggle = document.querySelector("input[data-settings-toggle='hide-collections']");
    if (hideCollectionsToggle) {
      request("GET", "/api/account/profile").then(function (r) {
        if (r.ok && r.body && typeof r.body.hide_collections === "boolean") {
          hideCollectionsToggle.checked = r.body.hide_collections;
        }
      }).catch(function () {});
      hideCollectionsToggle.addEventListener("change", function () {
        var section = hideCollectionsToggle.closest("[data-federation-hide-collections]") || hideCollectionsToggle.parentElement;
        var checked = hideCollectionsToggle.checked;
        hideCollectionsToggle.disabled = true;
        request("PATCH", "/api/account/profile", { hide_collections: checked }).then(function (r) {
          if (r.ok && r.body) {
            hideCollectionsToggle.checked = Boolean(r.body.hide_collections);
            show(section, tr("console.js.account.hide_collections_saved"), false);
          } else {
            hideCollectionsToggle.checked = !checked;
            show(section, errorText(r.status, r.body), true);
          }
        }).catch(function () {
          hideCollectionsToggle.checked = !checked;
          show(section, tr("console.js.common.network_error"), true);
        }).then(function () {
          hideCollectionsToggle.disabled = false;
        });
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
          dd.replaceChildren();
          var valSpan = document.createElement("span");
          valSpan.setAttribute("data-account-email-value", "");
          valSpan.textContent = nextEmail || tr("console.js.account.email.unset");
          dd.appendChild(valSpan);
        }
        show(form, tr("console.js.account.email.saved"), false);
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
    "profile-fields": function (form) {
      var list = form.querySelector("[data-profile-fields-list]");
      var rows = list ? Array.prototype.slice.call(list.querySelectorAll("[data-profile-field-row]")) : [];
      var fields = [];
      for (var i = 0; i < rows.length; i += 1) {
        var nameEl = rows[i].querySelector("input[name='field_name']");
        var valEl = rows[i].querySelector("input[name='field_value']");
        var name = nameEl ? nameEl.value.trim() : "";
        var value = valEl ? valEl.value.trim() : "";
        if (!name && !value) continue;
        if (!name || !value) {
          show(form, tr("console.js.account.profile.error.invalid_fields"), true);
          return Promise.resolve();
        }
        fields.push({ name: name, value: value });
      }
      return request("PATCH", "/api/account/profile", { fields: fields }).then(function (r) {
        show(form, r.ok ? tr("console.js.common.saved") : errorText(r.status, r.body), !r.ok);
        if (r.ok && r.body && Array.isArray(r.body.fields) && list) {
          renderProfileFieldsList(list, r.body.fields);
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
          if (dd) dd.textContent = tr("console.js.account.password.set");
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

    // The automatic translation of the account (unit FNU4). No step-up: the selection changes only what the reader sees.
    var translationAuto = document.querySelector("select[data-translation-auto]");
    if (translationAuto) {
      translationAuto.addEventListener("change", function () {
        var card = translationAuto.closest("#settings-translation") || translationAuto.parentElement;
        var value = translationAuto.value;
        translationAuto.disabled = true;
        request("PUT", "/api/translations/preference", { auto: value }).then(function (r) {
          if (r.ok) {
            translationAuto.setAttribute("data-translation-saved", value);
            show(card, tr("console.js.common.saved"), false);
          } else {
            translationAuto.value = translationAuto.getAttribute("data-translation-saved") || "off";
            show(card, errorText(r.status, r.body), true);
          }
        }).catch(function () {
          translationAuto.value = translationAuto.getAttribute("data-translation-saved") || "off";
          show(card, tr("console.js.common.network_error"), true);
        }).then(function () {
          translationAuto.disabled = false;
        });
      });
    }

    var indexableToggle = document.querySelector("input[data-settings-toggle='indexable']");
    if (indexableToggle) {
      indexableToggle.addEventListener("change", function () {
        var section = indexableToggle.closest("[data-profile-indexable]") || indexableToggle.parentElement;
        var checked = indexableToggle.checked;
        indexableToggle.disabled = true;
        request("PATCH", "/api/account/profile", { indexable: checked }).then(function (r) {
          if (r.ok && r.body) {
            indexableToggle.checked = Boolean(r.body.indexable);
            show(section, tr("console.js.common.saved"), false);
          } else {
            indexableToggle.checked = !checked;
            show(section, errorText(r.status, r.body), true);
          }
        }).catch(function () {
          indexableToggle.checked = !checked;
          show(section, tr("console.js.common.network_error"), true);
        }).then(function () {
          indexableToggle.disabled = false;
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

  var MAX_PROFILE_FIELDS = 4;

  function makeProfileFieldRow(entry) {
    var row = document.createElement("div");
    row.className = "console-profile-field-row";
    row.setAttribute("data-profile-field-row", "");

    var nameLabel = document.createElement("label");
    nameLabel.className = "console-field";
    nameLabel.textContent = tr("console.js.account.profile.field_name");
    var nameInput = document.createElement("input");
    nameInput.type = "text";
    nameInput.name = "field_name";
    nameInput.className = "pref-input";
    nameInput.maxLength = 128;
    nameInput.value = entry && entry.name ? String(entry.name) : "";
    nameInput.placeholder = tr("console.js.account.profile.field_name_placeholder");
    nameLabel.appendChild(nameInput);

    var valLabel = document.createElement("label");
    valLabel.className = "console-field";
    valLabel.textContent = tr("console.js.account.profile.field_value");
    var valInput = document.createElement("input");
    valInput.type = "text";
    valInput.name = "field_value";
    valInput.className = "pref-input";
    valInput.maxLength = 512;
    valInput.value = entry && entry.value ? String(entry.value) : "";
    valInput.placeholder = tr("console.js.account.profile.field_value_placeholder");
    valLabel.appendChild(valInput);

    var rmBtn = document.createElement("button");
    rmBtn.type = "button";
    rmBtn.className = "pref-btn";
    rmBtn.setAttribute("data-profile-field-remove", "");
    rmBtn.textContent = tr("console.js.account.profile.field_remove");

    row.appendChild(nameLabel);
    row.appendChild(valLabel);
    row.appendChild(rmBtn);
    return row;
  }

  function syncProfileFieldAddBtn(form) {
    if (!form) return;
    var addBtn = form.querySelector("[data-profile-field-add]");
    var count = form.querySelectorAll("[data-profile-field-row]").length;
    if (addBtn) addBtn.disabled = count >= MAX_PROFILE_FIELDS;
  }

  function renderProfileFieldsList(list, fields) {
    if (!list) return;
    while (list.firstChild) list.removeChild(list.firstChild);
    var items = Array.isArray(fields) ? fields.slice(0, MAX_PROFILE_FIELDS) : [];
    if (!items.length) items = [{ name: "", value: "" }];
    items.forEach(function (entry) { list.appendChild(makeProfileFieldRow(entry)); });
    syncProfileFieldAddBtn(list.closest("form"));
  }

  function syncProfileMediaPreview(card, kind, media) {
    if (!card) return;
    var img = card.querySelector("[data-profile-" + kind + "-img]");
    var rm = card.querySelector("[data-profile-" + kind + "-remove]");
    var url = media && typeof media.url === "string" && /^(\/|https?:\/\/)/i.test(media.url) ? media.url : "";
    if (img) {
      if (url) {
        img.src = url;
        img.hidden = false;
      } else {
        img.removeAttribute("src");
        img.hidden = true;
      }
    }
    if (rm) rm.hidden = !url;
  }

  function bindProfileMediaAndFields() {
    var mediaCard = document.querySelector("[data-profile-media]");
    var fieldsForm = document.querySelector("form[data-settings-form='profile-fields']");
    var fieldsList = fieldsForm ? fieldsForm.querySelector("[data-profile-fields-list]") : null;
    if (fieldsList) renderProfileFieldsList(fieldsList, []);

    if (fieldsForm && fieldsList) {
      var addBtn = fieldsForm.querySelector("[data-profile-field-add]");
      if (addBtn) {
        addBtn.addEventListener("click", function () {
          if (fieldsList.querySelectorAll("[data-profile-field-row]").length >= MAX_PROFILE_FIELDS) return;
          fieldsList.appendChild(makeProfileFieldRow({ name: "", value: "" }));
          syncProfileFieldAddBtn(fieldsForm);
        });
      }
      fieldsList.addEventListener("click", function (ev) {
        var rm = ev.target.closest("[data-profile-field-remove]");
        if (!rm) return;
        var row = rm.closest("[data-profile-field-row]");
        if (row) row.remove();
        if (!fieldsList.querySelectorAll("[data-profile-field-row]").length) {
          fieldsList.appendChild(makeProfileFieldRow({ name: "", value: "" }));
        }
        syncProfileFieldAddBtn(fieldsForm);
      });
    }

    if (mediaCard) {
      ["avatar", "header"].forEach(function (kind) {
        var fileInput = mediaCard.querySelector("[data-profile-" + kind + "-file]");
        var upBtn = mediaCard.querySelector("[data-profile-" + kind + "-upload]");
        var rmBtn = mediaCard.querySelector("[data-profile-" + kind + "-remove]");
        if (upBtn && fileInput) {
          upBtn.addEventListener("click", function () {
            var file = fileInput.files && fileInput.files[0];
            if (!file) {
              show(mediaCard, tr("console.js.account.profile.choose_file"), true);
              return;
            }
            upBtn.disabled = true;
            var fd = new FormData();
            fd.append("file", file);
            fetch("/api/account/profile/" + kind, { method: "POST", credentials: "same-origin", headers: { Accept: "application/json" }, body: fd })
              .then(function (res) {
                return res.json().catch(function () { return null; }).then(function (body) { return { ok: res.ok, status: res.status, body: body }; });
              })
              .then(function (r) {
                if (r.ok && r.body) {
                  fileInput.value = "";
                  syncProfileMediaPreview(mediaCard, kind, r.body[kind]);
                  show(mediaCard, tr("console.js.common.saved"), false);
                } else {
                  show(mediaCard, errorText(r.status, r.body), true);
                }
              })
              .catch(function () {
                show(mediaCard, tr("console.js.common.network_error"), true);
              })
              .then(function () {
                upBtn.disabled = false;
              });
          });
        }
        if (rmBtn) {
          rmBtn.addEventListener("click", function () {
            rmBtn.disabled = true;
            request("DELETE", "/api/account/profile/" + kind).then(function (r) {
              if (r.ok && r.body) {
                syncProfileMediaPreview(mediaCard, kind, r.body[kind]);
                show(mediaCard, tr("console.js.common.saved"), false);
              } else {
                show(mediaCard, errorText(r.status, r.body), true);
              }
            }).catch(function () {
              show(mediaCard, tr("console.js.common.network_error"), true);
            }).then(function () {
              rmBtn.disabled = false;
            });
          });
        }
      });
    }

    if (mediaCard || fieldsForm || document.querySelector("input[data-settings-toggle='indexable']")) {
      request("GET", "/api/account/profile").then(function (r) {
        if (!r.ok || !r.body) return;
        syncProfileMediaPreview(mediaCard, "avatar", r.body.avatar);
        syncProfileMediaPreview(mediaCard, "header", r.body.header);
        if (fieldsList) renderProfileFieldsList(fieldsList, r.body.fields);
        var idxToggle = document.querySelector("input[data-settings-toggle='indexable']");
        if (idxToggle && typeof r.body.indexable === "boolean") idxToggle.checked = r.body.indexable;
      }).catch(function () {});
    }
  }

  function runWithStepUp(submitFn, stepUpOpts) {
    return submitFn().then(function (r) {
      if (r && !r.ok && r.status === 401 && r.body && r.body.error === "reauth_required") {
        return openStepUpDialog(stepUpOpts).then(function (confirmed) {
          if (!confirmed) return null;
          return submitFn();
        });
      }
      return r;
    });
  }

  function parsePortableList(raw) {
    return String(raw || "").split(/[\n,]+/).map(function (s) { return s.trim(); }).filter(Boolean);
  }

  function applyPortableData(box, data) {
    if (!box || !data) return;
    var setField = function (name, val) {
      var el = box.querySelector("[data-portable-field='" + name + "']");
      if (el) el.textContent = val || "-";
    };
    setField("portable_did", data.portable_did || "-");
    setField("compatible_id", data.compatible_id || "-");
    setField("actor_path", data.actor_path || "-");
    setField("moved_to", data.moved_to || "-");
    setField("moved_locked", data.moved_locked ? tr("console.js.account.portable.moved_locked_on") : tr("console.js.account.portable.moved_locked_off"));
    ["portable_did", "compatible_id"].forEach(function (key) {
      var btn = box.querySelector("[data-portable-copy='" + key + "']");
      if (btn) btn.hidden = !data[key];
    });
    var gw = box.querySelector("#pref-portable-gateways");
    if (gw && Array.isArray(data.gateways)) gw.value = data.gateways.join("\n");
    var al = box.querySelector("#pref-portable-aliases");
    if (al && Array.isArray(data.aliases)) al.value = data.aliases.join("\n");
    var moveInput = box.querySelector("#pref-portable-move-target");
    var moveArm = box.querySelector("[data-portable-move-arm]");
    var moveConfirmWrap = box.querySelector("[data-portable-move-confirm-wrap]");
    var lockToggle = box.querySelector("[data-portable-move-lock]");
    var unlockWrap = box.querySelector("[data-portable-unlock-wrap]");
    if (data.moved_to) {
      if (moveInput) { moveInput.value = String(data.moved_to); moveInput.disabled = true; }
      if (moveArm) moveArm.disabled = true;
      if (moveConfirmWrap) moveConfirmWrap.hidden = true;
      if (lockToggle) lockToggle.disabled = true;
    } else {
      if (moveInput) { moveInput.value = ""; moveInput.disabled = false; }
      if (moveArm) moveArm.disabled = false;
      if (lockToggle) lockToggle.disabled = false;
    }
    if (unlockWrap) unlockWrap.hidden = !data.moved_locked;
  }

  function bindPortableFederation() {
    var box = document.querySelector("[data-federation-portable]");
    if (!box) return;

    request("GET", "/api/account/federation/portable").then(function (r) {
      if (r.ok && r.body) applyPortableData(box, r.body);
    }).catch(function () {});

    box.addEventListener("click", function (ev) {
      var copyBtn = ev.target.closest("[data-portable-copy]");
      if (!copyBtn) return;
      var key = copyBtn.getAttribute("data-portable-copy");
      var field = box.querySelector("[data-portable-field='" + key + "']");
      var val = field ? field.textContent : "";
      if (!val || val === "-") return;
      if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
        navigator.clipboard.writeText(val).then(function () {
          show(box, tr("console.js.account.portable.copied"), false);
        }).catch(function () {
          show(box, tr("console.js.account.portable.copied"), false);
        });
      } else {
        show(box, tr("console.js.account.portable.copied"), false);
      }
    });

    var metaForm = box.querySelector("[data-portable-meta-form]");
    if (metaForm) {
      metaForm.addEventListener("submit", function (ev) {
        ev.preventDefault();
        var saveBtn = metaForm.querySelector("[data-portable-meta-save]");
        var gw = metaForm.elements.namedItem("gateways");
        var al = metaForm.elements.namedItem("aliases");
        var payload = {
          gateways: parsePortableList(gw ? gw.value : ""),
          aliases: parsePortableList(al ? al.value : "")
        };
        if (saveBtn) saveBtn.disabled = true;
        request("PATCH", "/api/account/federation/portable", payload).then(function (r) {
          if (r.ok && r.body) {
            applyPortableData(box, r.body);
            show(box, tr("console.js.common.saved"), false);
          } else {
            show(box, errorText(r.status, r.body), true);
          }
        }).catch(function () {
          show(box, tr("console.js.common.network_error"), true);
        }).then(function () {
          if (saveBtn) saveBtn.disabled = false;
        });
      });
    }

    var exportForm = box.querySelector("[data-portable-export-form]");
    if (exportForm) {
      exportForm.addEventListener("submit", function (ev) {
        ev.preventDefault();
        var passEl = exportForm.elements.namedItem("passphrase");
        var pass = passEl ? String(passEl.value || "") : "";
        if (pass.length < 12) {
          show(box, tr("console.js.account.portable.error.weak_passphrase"), true);
          return;
        }
        var btn = exportForm.querySelector("[data-portable-export-btn]");
        var includeMediaEl = exportForm.querySelector("[data-portable-export-include-media]");
        var includeMedia = includeMediaEl ? Boolean(includeMediaEl.checked) : true;
        if (btn) btn.disabled = true;
        runWithStepUp(
          function () { return request("POST", "/api/account/federation/portable/export", { passphrase: pass, include_media: includeMedia }); },
          { text: tr("console.js.account.stepup.portable_export_text"), confirm: tr("console.js.account.stepup.portable_export_confirm") }
        ).then(function (r) {
          if (!r) return;
          if (!r.ok || !r.body) {
            show(box, errorText(r.status, r.body), true);
            return;
          }
          var blob = new Blob([JSON.stringify(r.body, null, 2)], { type: "application/json" });
          var url = URL.createObjectURL(blob);
          var link = document.createElement("a");
          link.href = url;
          link.download = "claire-portable-bundle.json";
          document.body.appendChild(link);
          link.click();
          link.remove();
          URL.revokeObjectURL(url);
          if (passEl) passEl.value = "";
          show(box, tr("console.js.account.portable.exported"), false);
        }).catch(function () {
          show(box, tr("console.js.common.network_error"), true);
        }).then(function () {
          if (btn) btn.disabled = false;
        });
      });
    }

    var importForm = box.querySelector("[data-portable-import-form]");
    if (importForm) {
      var modeEl = importForm.querySelector("[data-portable-import-mode]");
      var syncImportMode = function () {
        var mode = modeEl ? modeEl.value : "bundle";
        importForm.querySelectorAll("[data-portable-import-group]").forEach(function (grp) {
          grp.hidden = grp.getAttribute("data-portable-import-group") !== mode;
        });
      };
      if (modeEl) modeEl.addEventListener("change", syncImportMode);
      syncImportMode();

      var fileEl = importForm.querySelector("[data-portable-import-file]");
      var bundleEl = importForm.querySelector("[data-portable-import-bundle]");
      if (fileEl && bundleEl) {
        fileEl.addEventListener("change", function () {
          var f = fileEl.files && fileEl.files[0];
          if (!f || typeof f.text !== "function") return;
          f.text().then(function (txt) { bundleEl.value = txt; }).catch(function () {});
        });
      }

      importForm.addEventListener("submit", function (ev) {
        ev.preventDefault();
        var mode = modeEl ? modeEl.value : "bundle";
        var payload;
        if (mode === "bundle") {
          var rawJson = bundleEl ? String(bundleEl.value || "").trim() : "";
          var parsed = null;
          try { parsed = rawJson ? JSON.parse(rawJson) : null; } catch (_err) { parsed = null; }
          if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
            show(box, tr("console.js.account.portable.error.invalid_bundle"), true);
            return;
          }
          var importPassEl = importForm.querySelector("[data-portable-import-pass]");
          var importPass = importPassEl ? String(importPassEl.value || "") : "";
          if (!importPass) {
            show(box, tr("console.js.account.portable.error.invalid_passphrase"), true);
            return;
          }
          payload = { mode: "bundle", bundle: parsed, passphrase: importPass };
        } else {
          var didEl = importForm.elements.namedItem("portable_did");
          var keyEl = importForm.elements.namedItem("private_key");
          var pathEl = importForm.elements.namedItem("actor_path");
          var prevGwEl = importForm.elements.namedItem("previous_gateways");
          var prevActorEl = importForm.elements.namedItem("previous_actor_iri");
          var rawKey = keyEl ? String(keyEl.value || "").trim() : "";
          var keyVal = rawKey;
          if (rawKey.charAt(0) === "{") {
            try { keyVal = JSON.parse(rawKey); } catch (_err) {
              show(box, tr("console.js.account.portable.error.invalid_private_key"), true);
              return;
            }
          }
          payload = {
            mode: "raw",
            portable_did: didEl ? String(didEl.value || "").trim() : "",
            private_key: keyVal,
            actor_path: pathEl ? String(pathEl.value || "").trim() : "",
            previous_gateways: parsePortableList(prevGwEl ? prevGwEl.value : ""),
            previous_actor_iri: prevActorEl && prevActorEl.value.trim() ? prevActorEl.value.trim() : null
          };
        }
        var btn = importForm.querySelector("[data-portable-import-btn]");
        if (btn) btn.disabled = true;
        runWithStepUp(
          function () { return request("POST", "/api/account/federation/portable/import", payload); },
          { text: tr("console.js.account.stepup.portable_import_text"), confirm: tr("console.js.account.stepup.portable_import_confirm") }
        ).then(function (r) {
          if (!r) return;
          if (!r.ok || !r.body) {
            show(box, errorText(r.status, r.body), true);
            return;
          }
          if (r.body.portable) applyPortableData(box, r.body.portable);
          request("GET", "/api/federation/status").then(function (fr) {
            if (fr.ok && fr.body) applyFederationStatus(fr.body);
          }).catch(function () {});
          var counts = r.body.imported || {};
          show(box, tr("console.js.account.portable.imported", { notes: counts.notes || 0, followers: counts.followers || 0, following: counts.following || 0 }), false);
          importForm.reset();
          syncImportMode();
        }).catch(function () {
          show(box, tr("console.js.common.network_error"), true);
        }).then(function () {
          if (btn) btn.disabled = false;
        });
      });
    }

    var moveForm = box.querySelector("[data-portable-move-form]");
    if (moveForm) {
      var armBtn = moveForm.querySelector("[data-portable-move-arm]");
      var confirmWrap = moveForm.querySelector("[data-portable-move-confirm-wrap]");
      var cancelBtn = moveForm.querySelector("[data-portable-move-cancel]");
      var submitBtn = moveForm.querySelector("[data-portable-move-submit]");
      var targetEl = moveForm.elements.namedItem("target_actor_iri");
      if (armBtn && confirmWrap) {
        armBtn.addEventListener("click", function () {
          if (targetEl && typeof targetEl.reportValidity === "function" && !targetEl.reportValidity()) return;
          armBtn.hidden = true;
          confirmWrap.hidden = false;
        });
      }
      if (cancelBtn && armBtn && confirmWrap) {
        cancelBtn.addEventListener("click", function () {
          confirmWrap.hidden = true;
          armBtn.hidden = false;
        });
      }
      moveForm.addEventListener("submit", function (ev) {
        ev.preventDefault();
        var target = targetEl ? String(targetEl.value || "").trim() : "";
        if (!target) return;
        var lockEl = moveForm.querySelector("[data-portable-move-lock]");
        var lockAfterMove = lockEl ? Boolean(lockEl.checked) : true;
        if (submitBtn) submitBtn.disabled = true;
        runWithStepUp(
          function () { return request("POST", "/api/account/federation/portable/move", { target_actor_iri: target, lock_after_move: lockAfterMove }); },
          { text: tr("console.js.account.stepup.portable_move_text"), confirm: tr("console.js.account.stepup.portable_move_confirm") }
        ).then(function (r) {
          if (!r) return;
          if (!r.ok || !r.body) {
            show(box, errorText(r.status, r.body), true);
            return;
          }
          if (confirmWrap) confirmWrap.hidden = true;
          if (armBtn) armBtn.hidden = false;
          applyPortableData(box, r.body.portable || { moved_to: target, moved_locked: lockAfterMove });
          show(box, tr("console.js.account.portable.moved"), false);
        }).catch(function () {
          show(box, tr("console.js.common.network_error"), true);
        }).then(function () {
          if (submitBtn) submitBtn.disabled = false;
        });
      });

      var unlockBtn = moveForm.querySelector("[data-portable-unlock-btn]");
      if (unlockBtn) {
        unlockBtn.addEventListener("click", function () {
          unlockBtn.disabled = true;
          runWithStepUp(
            function () { return request("POST", "/api/account/federation/portable/unlock"); },
            { text: tr("console.js.account.stepup.portable_unlock_text"), confirm: tr("console.js.account.stepup.portable_unlock_confirm") }
          ).then(function (r) {
            if (!r) return;
            if (!r.ok || !r.body) {
              show(box, errorText(r.status, r.body), true);
              return;
            }
            applyPortableData(box, r.body.portable || { moved_to: null, moved_locked: false });
            show(box, tr("console.js.account.portable.unlocked"), false);
          }).catch(function () {
            show(box, tr("console.js.common.network_error"), true);
          }).then(function () {
            unlockBtn.disabled = false;
          });
        });
      }
    }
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
      bindProfileMediaAndFields();
    } else if (section === "security") {
      bindIdentities(extra);
    } else if (section === "federation") {
      bindFederation();
      bindPortableFederation();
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

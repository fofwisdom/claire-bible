/* Interactions with a post of an ActivityPub timeline: reply, boost (Announce), like (Like), quote (FEP-044f), and bookmark (USER_HOME_ACTIVITYPUB_DESIGN.md Section 5).
 *
 * The module does not know the page. A page that shows posts (the User Home now, stage 1 of /syndication later) puts barHtml(post) into each post, calls load() with the object addresses, and gives each click to handleClick().
 * A post is known by its object address. An account of this server gets an item of its federation client for the address (POST /api/federation/posts/item), and each action uses the routes of the item, thus the sidecar sends the activities. A page that knows the item already gives it with seed().
 * A visitor without a session gets the dialog of the remote interaction: the visitor gives a Fediverse ID, the module reads the Activity Intents of the home server of the visitor (FEP-3b86, GET /api/federation/intents), and the action opens there.
 * The module puts no content of a post into the page: its texts are catalog keys, and an address is an attribute or a text node.
 */
(function () {
  "use strict";

  var STATES_PATH = "/api/federation/posts/states";
  var ITEM_PATH = "/api/federation/posts/item";
  var TIMELINE_PATH = "/api/federation/timeline/";
  var NOTES_PATH = "/api/federation/notes";
  var INTENTS_PATH = "/api/federation/intents";
  var ID_STORAGE_KEY = "claire.fediverse_id";
  var ACTIONS = ["reply", "boost", "favourite", "quote", "bookmark"];
  // Action: the state key, the icon, the label when off, the label when on.
  var TOGGLES = {
    favourite: ["favourited", "heart", "post.act.favourite", "post.act.unfavourite"],
    boost: ["boosted", "repeat", "post.act.boost", "post.act.unboost"],
    bookmark: ["starred", "bookmark", "post.act.bookmark", "post.act.unbookmark"]
  };
  // Action without a state: the icon and the label.
  var PLAIN = { reply: ["comment", "post.act.reply"], quote: ["quote", "post.act.quote"] };
  // Action of a visitor: the intent of FEP-3b86 and the parameter that gets the address of the post. A quote has no intent: the post opens on the home server (Object).
  var INTENTS = { favourite: ["Like", "object"], boost: ["Announce", "object"], reply: ["Create", "inReplyTo"], quote: ["Object", "object"] };

  // viewer: "unknown" until the first answer of the states route, then "account" or "visitor".
  var S = { viewer: "unknown", actor: false, states: {}, compose: null, pending: null, openPanel: null };

  function tr(key, params) {
    if (window.ClaireI18n && typeof window.ClaireI18n.t === "function") return window.ClaireI18n.t(key, params);
    return typeof window.tr === "function" ? window.tr(key, params) : key;
  }

  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  function icon(name) {
    return window.ClaireIcons && typeof window.ClaireIcons.svg === "function" ? window.ClaireIcons.svg(name) : "";
  }

  function stateOf(object) {
    return S.states[object] || { item_id: null, favourited: false, boosted: false, starred: false };
  }

  function request(method, path, body) {
    var options = { method: method, credentials: "same-origin", cache: "no-store", headers: { Accept: "application/json" } };
    if (body !== undefined) {
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(body);
    }
    return fetch(path, options).then(function (resp) {
      return resp.json().catch(function () { return {}; }).then(function (data) {
        return { ok: resp.ok, status: resp.status, data: data || {} };
      });
    }).catch(function () {
      return { ok: false, status: 0, data: {} };
    });
  }

  function countHtml(value) {
    return typeof value === "number" ? '<span class="api-count" data-api-count>' + esc(String(value)) + "</span>" : "";
  }

  // The bar of one post. post: object_iri, and optional replies, likes, announces, quotes (numbers), quote_policy, author (a name for the dialogs), author_handle (the first mention chip of a reply).
  function barHtml(post) {
    var object = String(post.object_iri || "");
    if (!object) return "";
    var counts = { reply: post.replies, favourite: post.likes, boost: post.announces, quote: post.quotes };
    var buttons = ACTIONS.map(function (action) {
      var spec = TOGGLES[action];
      var label = tr(spec ? spec[2] : PLAIN[action][1]);
      return '<button type="button" class="api-btn" data-api-action="' + action + '"' + (spec ? ' aria-pressed="false"' : "") + ' title="' + esc(label) + '" aria-label="' + esc(label) + '">'
        + icon(spec ? spec[1] : PLAIN[action][0]) + countHtml(counts[action]) + "</button>";
    }).join("");
    return '<div class="api-bar" data-api-object="' + esc(object) + '" data-api-quote-policy="' + esc(post.quote_policy || "public") + '" data-api-author="' + esc(post.author || "") + '" data-api-author-handle="' + esc(post.author_handle || "") + '">'
      + buttons + '<span class="api-msg" role="status"></span></div>';
  }

  function syncBar(bar) {
    var state = stateOf(bar.getAttribute("data-api-object"));
    var visitor = S.viewer === "visitor";
    ACTIONS.forEach(function (action) {
      var btn = bar.querySelector('[data-api-action="' + action + '"]');
      if (!btn) return;
      var spec = TOGGLES[action];
      var label = tr(spec ? spec[2] : PLAIN[action][1]);
      var off = false;
      if (spec) {
        var on = Boolean(state[spec[0]]);
        btn.setAttribute("aria-pressed", on ? "true" : "false");
        label = tr(on ? spec[3] : spec[2]);
      }
      if (action === "bookmark") {
        // A bookmark is private data of an account of this server: a visitor has none.
        btn.hidden = visitor;
      } else if (action === "quote" && bar.getAttribute("data-api-quote-policy") === "nobody") {
        off = true;
        label = tr("post.act.quote_off");
      }
      btn.disabled = off;
      btn.title = label;
      btn.setAttribute("aria-label", label);
    });
  }

  function refresh(root) {
    var scope = root || document;
    scope.querySelectorAll(".api-bar").forEach(syncBar);
    if (S.openPanel && S.openPanel.node && !S.openPanel.node.isConnected) {
      var matchingBar = Array.prototype.find.call(scope.querySelectorAll(".api-bar"), function (bar) {
        return bar.getAttribute("data-api-object") === S.openPanel.object;
      }) || barsOf(S.openPanel.object)[0];
      if (matchingBar) {
        matchingBar.insertAdjacentElement("afterend", S.openPanel.node);
        S.openPanel.bar = matchingBar;
        S.openPanel.trigger = matchingBar.querySelector('[data-api-action="' + S.openPanel.action + '"]');
        if (S.openPanel.trigger) S.openPanel.trigger.setAttribute("aria-expanded", "true");
      } else {
        S.openPanel = null;
      }
    }
  }

  function barsOf(object) {
    return Array.prototype.filter.call(document.querySelectorAll(".api-bar"), function (bar) {
      return bar.getAttribute("data-api-object") === object;
    });
  }

  function setState(object, changes) {
    var next = Object.assign({}, stateOf(object));
    Object.keys(changes).forEach(function (key) { next[key] = changes[key]; });
    S.states[object] = next;
    barsOf(object).forEach(syncBar);
    return next;
  }

  function bumpCount(object, action, delta) {
    barsOf(object).forEach(function (bar) {
      var el = bar.querySelector('[data-api-action="' + action + '"] [data-api-count]');
      if (el) el.textContent = String(Math.max(0, (parseInt(el.textContent, 10) || 0) + delta));
    });
  }

  function say(object, key) {
    barsOf(object).forEach(function (bar) {
      var el = bar.querySelector(".api-msg");
      if (el) el.textContent = key ? tr(key) : "";
    });
  }

  function errorKey(result) {
    var code = result.data && result.data.error;
    if (code === "not_actor") return "post.msg.not_actor";
    if (code === "blocked_domain") return "post.msg.blocked_domain";
    if (code === "object_not_found" || code === "item_not_found") return "post.msg.gone";
    return "post.msg.failed";
  }

  // The states of the caller for the addresses. The first answer tells if the caller is an account of this server.
  // A page that knows that the viewer has no account gives viewer.account false: then no request goes out (the route gives 404 to a visitor).
  function load(objects, viewer) {
    if (viewer && viewer.account === false && S.viewer !== "account") {
      S.viewer = "visitor";
      refresh();
      return Promise.resolve(S.viewer);
    }
    var list = (objects || []).filter(function (iri, index, all) { return typeof iri === "string" && iri && all.indexOf(iri) === index; }).slice(0, 100);
    var done = request("POST", STATES_PATH, { objects: list }).then(function (result) {
      if (result.ok && result.data.states) {
        S.viewer = "account";
        S.actor = Boolean(result.data.actor);
        Object.keys(result.data.states).forEach(function (iri) { S.states[iri] = result.data.states[iri]; });
      } else if (S.viewer === "unknown") {
        S.viewer = "visitor";
      }
      refresh();
      return S.viewer;
    });
    S.pending = done;
    return done;
  }

  // A page that has the items of the account already (stage 1 of /syndication) gives them: no request is necessary.
  function seed(states, viewer) {
    Object.keys(states || {}).forEach(function (iri) { S.states[iri] = Object.assign({}, stateOf(iri), states[iri]); });
    if (viewer) {
      S.viewer = "account";
      S.actor = Boolean(viewer.actor);
    }
    refresh();
  }

  function ready() {
    if (S.viewer !== "unknown") return Promise.resolve(S.viewer);
    return S.pending || load([]);
  }

  function ensureItem(object) {
    var state = stateOf(object);
    if (state.item_id) return Promise.resolve(state);
    return request("POST", ITEM_PATH, { object: object }).then(function (result) {
      if (!result.ok) return Promise.reject(result);
      return setState(object, result.data);
    });
  }

  function toggle(object, action) {
    var spec = TOGGLES[action];
    return ensureItem(object).then(function (state) {
      var on = !state[spec[0]];
      var path = TIMELINE_PATH + encodeURIComponent(state.item_id);
      // The bookmark is the star of the item: it makes no activity.
      var sent = action === "bookmark" ? request("PATCH", path, { starred: on }) : request(on ? "POST" : "DELETE", path + "/" + action);
      return sent.then(function (result) {
        if (!result.ok) return Promise.reject(result);
        var before = stateOf(object);
        var changes = action === "bookmark" ? { starred: Boolean(result.data.item && result.data.item.starred) } : { favourited: Boolean(result.data.favourited), boosted: Boolean(result.data.boosted) };
        var after = setState(object, changes);
        // The count changes at once. The server of the post counts the activity when the delivery comes.
        if (action !== "bookmark" && before[spec[0]] !== after[spec[0]]) bumpCount(object, action, after[spec[0]] ? 1 : -1);
        document.dispatchEvent(new CustomEvent("claire:post-interaction", { detail: { object: object, action: action, state: after } }));
      });
    });
  }

  function closePanel(restoreFocus) {
    if (!S.openPanel) return;
    var active = S.openPanel;
    S.openPanel = null;
    if (active.trigger) active.trigger.setAttribute("aria-expanded", "false");
    if (active.node && active.node.parentNode) active.node.parentNode.removeChild(active.node);
    if (restoreFocus && active.trigger && active.trigger.isConnected && typeof active.trigger.focus === "function") active.trigger.focus();
  }

  function hasOpenPanel() {
    return Boolean(S.openPanel && S.openPanel.node && S.openPanel.node.isConnected);
  }

  function node(tag, className, text) {
    var el = document.createElement(tag);
    if (className) el.className = className;
    if (text != null) el.textContent = text;
    return el;
  }

  // RFC 6570 for the forms that the intents use: {name} gets the percent-encoded value, and {?a,b} or {&a,b} gets the named values. A name without a value gets an empty string (FEP-3b86 Section 3.2).
  function expand(template, values) {
    return String(template).replace(/\{([?&]?)([^{}]*)\}/g, function (_all, operator, names) {
      var list = names.split(",").map(function (name) { return name.trim().replace(/[*]$|:\d+$/, ""); });
      if (!operator) return list.map(function (name) { return encodeURIComponent(values[name] == null ? "" : values[name]); }).join(",");
      var pairs = list.filter(function (name) { return values[name] != null; }).map(function (name) { return encodeURIComponent(name) + "=" + encodeURIComponent(values[name]); });
      return pairs.length ? operator + pairs.join("&") : "";
    });
  }

  function httpsAddress(value) {
    try {
      var url = new URL(value);
      return url.protocol === "https:" ? url.href : null;
    } catch (_) {
      return null;
    }
  }

  // The address on the home server of the visitor for the action, in the sequence of FEP-3b86 Section 7.2: the intent of the action, the Object intent, the older subscribe template, then the fixed path of Mastodon.
  function remoteAddress(found, host, action, object) {
    var spec = INTENTS[action];
    var intents = (found && found.intents) || {};
    // The home server closes the window after the action or its cancel.
    var values = { "on-success": "(close)", "on-cancel": "(close)" };
    var template = intents[spec[0]];
    if (template && (spec[0] !== "Create" || template.indexOf("inReplyTo") !== -1)) {
      values[spec[1]] = object;
      return httpsAddress(expand(template, values));
    }
    if (intents.Object) return httpsAddress(expand(intents.Object, { object: object }));
    if (found && found.subscribe) return httpsAddress(expand(found.subscribe, { uri: object }));
    return /^[a-z0-9.-]+(:\d+)?$/i.test(host) && host.indexOf(".") > 0 ? "https://" + host + "/authorize_interaction?uri=" + encodeURIComponent(object) : null;
  }

  function storedId() {
    try { return window.localStorage.getItem(ID_STORAGE_KEY) || ""; } catch (_) { return ""; }
  }

  function storeId(value) {
    try { window.localStorage.setItem(ID_STORAGE_KEY, value); } catch (_) { /* The browser gives no storage: the visitor types the ID again. */ }
  }

  // Inline remote interaction panel for a visitor: opens beneath the post's action bar without a modal dialog.
  function openRemote(bar, trigger, object, action) {
    if (S.openPanel && S.openPanel.kind === "remote" && S.openPanel.bar === bar && S.openPanel.object === object && S.openPanel.action === action) {
      closePanel(true);
      return;
    }
    closePanel(false);
    var panel = node("section", "api-panel api-remote");
    panel.setAttribute("role", "region");
    var titleId = "api-remote-title-" + String(Math.random()).slice(2, 8);
    panel.setAttribute("aria-labelledby", titleId);
    var form = node("form", "api-panel-body");
    var title = node("h3", "api-panel-title", tr("post.remote.title"));
    title.id = titleId;
    var lead = node("p", "api-panel-lead", tr("post.remote.lead"));
    var label = node("label", "api-field");
    label.appendChild(node("span", "", tr("post.remote.id_label")));
    var input = node("input");
    input.type = "text";
    input.name = "account";
    input.autocomplete = "off";
    input.spellcheck = false;
    input.placeholder = "@name@mastodon.example";
    input.value = storedId();
    label.appendChild(input);
    var address = node("code", "api-address", object);
    var error = node("p", "api-panel-error");
    error.setAttribute("role", "alert");
    var row = node("div", "api-panel-actions");
    var signIn = node("a", "api-link", tr("post.remote.sign_in"));
    signIn.href = "/login";
    var copy = node("button", "api-panel-btn", tr("post.remote.copy"));
    copy.type = "button";
    var open = node("button", "api-panel-btn pri", tr("post.remote.open"));
    open.type = "submit";
    var close = node("button", "api-panel-btn", tr("post.dialog.close"));
    close.type = "button";
    [signIn, close, copy, open].forEach(function (el) { row.appendChild(el); });
    [title, lead, label, address, error, row].forEach(function (el) { form.appendChild(el); });
    panel.appendChild(form);
    var update = function () { open.disabled = !input.value.trim(); };
    update();
    input.addEventListener("input", update);
    close.addEventListener("click", function () { closePanel(true); });
    copy.addEventListener("click", function () {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(object).then(function () { copy.textContent = tr("post.remote.copied"); }, function () {});
      }
    });
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      var typed = input.value.trim();
      error.textContent = "";
      // A full Fediverse ID gives the intents of its home server. A domain only gives the fixed path.
      var full = typed.replace(/^acct:/i, "").replace(/^@/, "").indexOf("@") > 0;
      var host = typed.replace(/^https?:\/\//i, "").replace(/[/?#].*$/, "").replace(/^.*@/, "");
      var lookup = full ? request("GET", INTENTS_PATH + "?account=" + encodeURIComponent(typed)) : Promise.resolve({ ok: false, status: 0, data: {} });
      open.disabled = true;
      lookup.then(function (result) {
        open.disabled = false;
        if (full && !result.ok && result.data.error && result.data.error !== "account_not_found") {
          error.textContent = tr(result.data.error === "blocked_domain" ? "post.msg.blocked_domain" : "post.remote.invalid");
          return;
        }
        var targetUrl = remoteAddress(result.ok ? result.data : null, host, action, object);
        if (targetUrl === null) { error.textContent = tr("post.remote.invalid"); return; }
        storeId(typed);
        window.open(targetUrl, "_blank", "noopener,noreferrer");
        closePanel(true);
      });
    });
    bar.insertAdjacentElement("afterend", panel);
    if (trigger) trigger.setAttribute("aria-expanded", "true");
    S.openPanel = { kind: "remote", node: panel, bar: bar, trigger: trigger, object: object, action: action };
    input.focus();
  }

  // Inline compose panel for reply or quote, mounted directly beneath the post's action bar.
  function openCompose(bar, trigger, mode, object, author, authorHandle) {
    if (S.openPanel && S.openPanel.kind === "compose" && S.openPanel.bar === bar && S.openPanel.object === object && S.openPanel.action === mode) {
      closePanel(true);
      return;
    }
    closePanel(false);
    var MF = window.ClaireMentionField || null;
    var panel = node("section", "api-panel api-compose");
    panel.setAttribute("role", "region");
    var titleId = "api-compose-title-" + String(Math.random()).slice(2, 8);
    panel.setAttribute("aria-labelledby", titleId);
    var form = node("form", "api-panel-body");
    var title = node("h3", "api-panel-title", tr(mode === "reply" ? "post.reply.title" : "post.quote.title"));
    title.id = titleId;
    var context = node("p", "api-panel-lead", author ? tr(mode === "reply" ? "post.reply.to" : "post.quote.of", { name: author }) : object);
    var label = node("label", "api-field");
    label.appendChild(node("span", "", tr("post.compose.content_label")));
    var text = node("textarea");
    text.name = "content";
    text.rows = 4;
    text.required = true;
    label.appendChild(text);
    var mentionHost = node("div", "api-field");
    var mentions = MF ? MF.create({ host: mentionHost, t: tr }) : null;
    if (mentions) mentions.set(mode === "reply" && authorHandle ? [authorHandle] : []);
    var error = node("p", "api-panel-error");
    error.setAttribute("role", "alert");
    var row = node("div", "api-panel-actions");
    var cancel = node("button", "api-panel-btn", tr("post.dialog.cancel"));
    cancel.type = "button";
    var send = node("button", "api-panel-btn pri", tr(mode === "reply" ? "post.reply.send" : "post.quote.send"));
    send.type = "submit";
    [cancel, send].forEach(function (el) { row.appendChild(el); });
    [title, context, mentionHost, label, error, row].forEach(function (el) { form.appendChild(el); });
    panel.appendChild(form);
    cancel.addEventListener("click", function () { closePanel(true); });
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      if (!text.value.trim()) { error.textContent = tr("post.compose.empty"); return; }
      if (mentions && !mentions.commit()) return;
      send.disabled = true;
      error.textContent = "";
      ensureItem(object)
        .then(function (state) {
          var body = { content: mentions ? MF.composeContent(mentions.handles(), text.value) : text.value };
          body[mode === "reply" ? "in_reply_to" : "quote_of"] = String(state.item_id);
          return request("POST", NOTES_PATH, body);
        })
        .then(function (result) {
          if (!result.ok) return Promise.reject(result);
          closePanel(true);
          say(object, mode === "reply" ? "post.msg.reply_sent" : "post.msg.quote_sent");
          document.dispatchEvent(new CustomEvent("claire:post-interaction", { detail: { object: object, action: mode, state: stateOf(object), note: result.data.note || null } }));
        })
        .catch(function (result) { error.textContent = tr(errorKey(result || {})); })
        .then(function () { send.disabled = false; });
    });
    bar.insertAdjacentElement("afterend", panel);
    if (trigger) trigger.setAttribute("aria-expanded", "true");
    S.openPanel = { kind: "compose", node: panel, bar: bar, trigger: trigger, object: object, action: mode };
    text.focus();
  }

  function act(bar, trigger, action) {
    var object = bar.getAttribute("data-api-object");
    say(object, "");
    return ready().then(function (viewer) {
      if (viewer === "visitor") {
        if (action !== "bookmark") openRemote(bar, trigger, object, action);
        return;
      }
      // The reply, the like, the boost, and the quote are activities of an actor. The bookmark needs no actor.
      if (action !== "bookmark" && !S.actor) { say(object, "post.msg.not_actor"); return; }
      if (action === "quote" || action === "reply") {
        return ensureItem(object).then(function (state) {
          var target = { mode: action, object_iri: object, item_id: state.item_id, author: bar.getAttribute("data-api-author") || "", author_handle: bar.getAttribute("data-api-author-handle") || "" };
          if (typeof S.compose === "function" && S.compose(target)) return;
          openCompose(bar, trigger, action, object, target.author, target.author_handle);
        });
      }
      return toggle(object, action);
    }).catch(function (result) {
      say(object, errorKey(result || {}));
    });
  }

  // Gives true when the click was on a control of a bar.
  function handleClick(event) {
    var btn = event.target && event.target.closest ? event.target.closest(".api-bar [data-api-action]") : null;
    if (!btn) return false;
    var bar = btn.closest(".api-bar");
    if (btn.disabled || bar.dataset.apiBusy === "1") return true;
    bar.dataset.apiBusy = "1";
    act(bar, btn, btn.getAttribute("data-api-action")).then(function () { delete bar.dataset.apiBusy; });
    return true;
  }

  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && hasOpenPanel()) {
      event.preventDefault();
      event.stopPropagation();
      closePanel(true);
    }
  }, true);

  // compose(target) of the page opens its own inline compose panel and gives true. target: mode (reply or quote), object_iri, item_id, author, author_handle.
  function configure(options) {
    S.compose = options && typeof options.compose === "function" ? options.compose : null;
  }

  window.ClaireApInteractions = { barHtml: barHtml, load: load, seed: seed, refresh: refresh, handleClick: handleClick, configure: configure, closePanel: closePanel, hasOpenPanel: hasOpenPanel };
})();

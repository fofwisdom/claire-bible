/* Interactions with a post of an ActivityPub timeline: favourite (Like), boost (Announce), quote (FEP-044f), and bookmark (USER_HOME_ACTIVITYPUB_DESIGN.md Section 5).
 *
 * The module does not know the page. A page that shows posts (the User Home now, stage 1 of /syndication later) puts barHtml(post) into each post, calls load() with the object addresses, and gives each click to handleClick().
 * A post is known by its object address. An account of this server gets an item of its federation client for the address (POST /api/federation/posts/item), and each action uses the routes of the item, thus the sidecar sends the activities. A page that knows the item already gives it with seed().
 * A visitor without a session gets the dialog of the remote interaction: the post opens on the server of the visitor (/authorize_interaction?uri=).
 * The module puts no content of a post into the page: its texts are catalog keys, and an address is an attribute or a text node.
 */
(function () {
  "use strict";

  var STATES_PATH = "/api/federation/posts/states";
  var ITEM_PATH = "/api/federation/posts/item";
  var TIMELINE_PATH = "/api/federation/timeline/";
  var NOTES_PATH = "/api/federation/notes";
  var ACTIONS = ["favourite", "boost", "quote", "bookmark"];
  // Action: the state key, the icon, the label when off, the label when on.
  var TOGGLES = {
    favourite: ["favourited", "heart", "post.act.favourite", "post.act.unfavourite"],
    boost: ["boosted", "repeat", "post.act.boost", "post.act.unboost"],
    bookmark: ["starred", "bookmark", "post.act.bookmark", "post.act.unbookmark"]
  };

  // viewer: "unknown" until the first answer of the states route, then "account" or "visitor".
  var S = { viewer: "unknown", actor: false, states: {}, compose: null, pending: null, remoteDialog: null, quoteDialog: null };

  function tr(key, params) {
    if (window.ClaireI18n && typeof window.ClaireI18n.t === "function") return window.ClaireI18n.t(key, params);
    return typeof window.tr === "function" ? window.tr(key, params) : key;
  }

  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"]/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c];
    });
  }

  function icon(name) {
    return window.ClaireIcons && typeof window.ClaireIcons.svg === "function" ? window.ClaireIcons.svg(name) : "";
  }

  function stateOf(object) {
    return S.states[object] || { item_id: null, favourited: false, boosted: false, starred: false, own: false };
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

  // The bar of one post. post: object_iri, and optional likes, announces, quotes (numbers), quote_policy, author (a name for the dialogs).
  function barHtml(post) {
    var object = String(post.object_iri || "");
    if (!object) return "";
    var counts = { favourite: post.likes, boost: post.announces, quote: post.quotes };
    var buttons = ACTIONS.map(function (action) {
      var spec = TOGGLES[action];
      var label = tr(spec ? spec[2] : "post.act.quote");
      return '<button type="button" class="api-btn" data-api-action="' + action + '"' + (spec ? ' aria-pressed="false"' : "") + ' title="' + esc(label) + '" aria-label="' + esc(label) + '">'
        + icon(spec ? spec[1] : "quote") + countHtml(counts[action]) + "</button>";
    }).join("");
    return '<div class="api-bar" data-api-object="' + esc(object) + '" data-api-quote-policy="' + esc(post.quote_policy || "public") + '" data-api-author="' + esc(post.author || "") + '">'
      + buttons + '<span class="api-msg" role="status"></span></div>';
  }

  function syncBar(bar) {
    var state = stateOf(bar.getAttribute("data-api-object"));
    var visitor = S.viewer === "visitor";
    ACTIONS.forEach(function (action) {
      var btn = bar.querySelector('[data-api-action="' + action + '"]');
      if (!btn) return;
      var spec = TOGGLES[action];
      var label = tr(spec ? spec[2] : "post.act.quote");
      var off = false;
      if (spec) {
        var on = Boolean(state[spec[0]]);
        btn.setAttribute("aria-pressed", on ? "true" : "false");
        label = tr(on ? spec[3] : spec[2]);
      }
      if (action === "bookmark") {
        // A bookmark is private data of an account of this server: a visitor has none.
        btn.hidden = visitor;
      } else if (state.own) {
        off = true;
        label = tr("post.act.own");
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
    (root || document).querySelectorAll(".api-bar").forEach(syncBar);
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
    if (code === "own_item") return "post.act.own";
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

  function dialog(className, labelId) {
    var dlg = document.createElement("dialog");
    dlg.className = "api-dialog " + className;
    dlg.setAttribute("closedby", "any");
    dlg.setAttribute("aria-labelledby", labelId);
    if (!("closedBy" in HTMLDialogElement.prototype)) {
      dlg.addEventListener("click", function (event) { if (event.target === dlg) dlg.close(); });
    }
    document.body.appendChild(dlg);
    return dlg;
  }

  function node(tag, className, text) {
    var el = document.createElement(tag);
    if (className) el.className = className;
    if (text != null) el.textContent = text;
    return el;
  }

  function remoteAddress(domain, object) {
    var host = String(domain || "").trim().replace(/^https?:\/\//i, "").replace(/[/?#].*$/, "");
    return /^[a-z0-9.-]+(:\d+)?$/i.test(host) && host.indexOf(".") > 0 ? "https://" + host + "/authorize_interaction?uri=" + encodeURIComponent(object) : null;
  }

  // The dialog of a visitor: the post opens on the server of the visitor, where the account of the visitor does the action.
  function openRemote(object) {
    if (!S.remoteDialog) {
      var dlg = dialog("api-remote", "api-remote-title");
      var form = node("form", "api-dialog-body");
      form.method = "dialog";
      var title = node("h2", "api-dialog-title", tr("post.remote.title"));
      title.id = "api-remote-title";
      var lead = node("p", "api-dialog-lead", tr("post.remote.lead"));
      var label = node("label", "api-field");
      label.appendChild(node("span", "", tr("post.remote.server_label")));
      var input = node("input");
      input.type = "text";
      input.name = "domain";
      input.autocomplete = "off";
      input.spellcheck = false;
      input.placeholder = "mastodon.example";
      label.appendChild(input);
      var address = node("code", "api-address");
      var row = node("div", "api-dialog-actions");
      var signIn = node("a", "api-link", tr("post.remote.sign_in"));
      signIn.href = "/login";
      var copy = node("button", "api-dialog-btn", tr("post.remote.copy"));
      copy.type = "button";
      var open = node("button", "api-dialog-btn pri", tr("post.remote.open"));
      open.type = "submit";
      var close = node("button", "api-dialog-btn", tr("post.dialog.close"));
      close.type = "button";
      [signIn, close, copy, open].forEach(function (el) { row.appendChild(el); });
      [title, lead, label, address, row].forEach(function (el) { form.appendChild(el); });
      dlg.appendChild(form);
      var update = function () { open.disabled = remoteAddress(input.value, dlg.dataset.object) === null; };
      input.addEventListener("input", update);
      close.addEventListener("click", function () { dlg.close(); });
      copy.addEventListener("click", function () {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(dlg.dataset.object).then(function () { copy.textContent = tr("post.remote.copied"); }, function () {});
        }
      });
      form.addEventListener("submit", function (event) {
        var target = remoteAddress(input.value, dlg.dataset.object);
        if (target === null) { event.preventDefault(); return; }
        window.open(target, "_blank", "noopener,noreferrer");
      });
      S.remoteDialog = { dlg: dlg, address: address, copy: copy, update: update };
    }
    var R = S.remoteDialog;
    R.dlg.dataset.object = object;
    R.address.textContent = object;
    R.copy.textContent = tr("post.remote.copy");
    R.update();
    R.dlg.showModal();
  }

  // The dialog of a quote, for a page that has no compose dialog of its own. The note is public, and the quote waits for the answer of the author (FEP-044f).
  function openQuote(object, author) {
    if (!S.quoteDialog) {
      var dlg = dialog("api-quote", "api-quote-title");
      var form = node("form", "api-dialog-body");
      var title = node("h2", "api-dialog-title", tr("post.quote.title"));
      title.id = "api-quote-title";
      var context = node("p", "api-dialog-lead");
      var label = node("label", "api-field");
      label.appendChild(node("span", "", tr("post.quote.content_label")));
      var text = node("textarea");
      text.name = "content";
      text.rows = 5;
      text.required = true;
      label.appendChild(text);
      var error = node("p", "api-dialog-error");
      error.setAttribute("role", "alert");
      var row = node("div", "api-dialog-actions");
      var cancel = node("button", "api-dialog-btn", tr("post.dialog.cancel"));
      cancel.type = "button";
      var send = node("button", "api-dialog-btn pri", tr("post.quote.send"));
      send.type = "submit";
      [cancel, send].forEach(function (el) { row.appendChild(el); });
      [title, context, label, error, row].forEach(function (el) { form.appendChild(el); });
      dlg.appendChild(form);
      cancel.addEventListener("click", function () { dlg.close(); });
      form.addEventListener("submit", function (event) {
        event.preventDefault();
        var target = dlg.dataset.object;
        if (!text.value.trim()) { error.textContent = tr("post.quote.empty"); return; }
        send.disabled = true;
        error.textContent = "";
        ensureItem(target)
          .then(function (state) { return request("POST", NOTES_PATH, { content: text.value, quote_of: String(state.item_id) }); })
          .then(function (result) {
            if (!result.ok) return Promise.reject(result);
            text.value = "";
            dlg.close();
            say(target, "post.msg.quote_sent");
            document.dispatchEvent(new CustomEvent("claire:post-interaction", { detail: { object: target, action: "quote", state: stateOf(target), note: result.data.note || null } }));
          })
          .catch(function (result) { error.textContent = tr(errorKey(result || {})); })
          .then(function () { send.disabled = false; });
      });
      S.quoteDialog = { dlg: dlg, context: context, text: text, error: error };
    }
    var Q = S.quoteDialog;
    Q.dlg.dataset.object = object;
    Q.context.textContent = author ? tr("post.quote.of", { name: author }) : object;
    Q.error.textContent = "";
    Q.dlg.showModal();
    Q.text.focus();
  }

  function act(bar, action) {
    var object = bar.getAttribute("data-api-object");
    say(object, "");
    return ready().then(function (viewer) {
      if (viewer === "visitor") {
        if (action !== "bookmark") openRemote(object);
        return;
      }
      // The favourite, the boost, and the quote are activities of an actor. The bookmark needs no actor.
      if (action !== "bookmark" && !S.actor) { say(object, "post.msg.not_actor"); return; }
      if (action === "quote") {
        return ensureItem(object).then(function (state) {
          var target = { object_iri: object, item_id: state.item_id, author: bar.getAttribute("data-api-author") || "" };
          if (typeof S.compose === "function" && S.compose(target)) return;
          openQuote(object, target.author);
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
    act(bar, btn.getAttribute("data-api-action")).then(function () { delete bar.dataset.apiBusy; });
    return true;
  }

  // compose(target) of the page opens its own quote dialog and gives true. target: object_iri, item_id, author.
  function configure(options) {
    S.compose = options && typeof options.compose === "function" ? options.compose : null;
  }

  window.ClaireApInteractions = { barHtml: barHtml, load: load, seed: seed, refresh: refresh, handleClick: handleClick, configure: configure };
})();

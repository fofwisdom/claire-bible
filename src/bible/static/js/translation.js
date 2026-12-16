/* Translation of a post or a document for the reader (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md unit FNU4).
 *
 * The module does not know the page. A page that shows posts puts controlHtml(...) into each post, calls observe(root) after each render, and reads fieldsFor(object, part) when it makes the HTML of a post: when the translation shows, the page writes the translated fields in place of the original fields. The module tells the page each change with the function that configure({ onChange }) got; the page then makes that post again.
 * A post is known by its object address. The server translates only a public object that it has (POST /api/translations); the module never sends text.
 * Only a signed-in account gets the controls: the state route gives a visitor no answer, and the module then shows nothing.
 * The reader starts a translation with the button. A post in a language outside the preferred languages asks the server alone when it comes into view: the server gives the translation that it has stored for the post (another reader got it), and with the automatic translation of the account it makes a new one.
 * The module puts no content of a post into the page: its texts are catalog keys, and a language or a service name is a text in escaped HTML.
 */
(function () {
  "use strict";

  var STATE_PATH = "/api/translations/state";
  var TRANSLATE_PATH = "/api/translations";
  // The automatic requests that run at the same time.
  var MAX_RUNNING = 3;
  var PROVIDER_NAMES = { deepl: "DeepL", google: "Google", azure: "Azure", libretranslate: "LibreTranslate" };
  // The answers of the server that stay as a message, and their catalog keys.
  var REASON_KEYS = { same_language: "post.translate.same_language", reader_language: "post.translate.same_language", no_text: "post.translate.no_text" };
  var ERROR_KEYS = { daily_limit: "post.translate.daily_limit", rate_limited: "post.translate.rate_limited", translation_not_configured: "post.translate.not_configured", not_found: "post.translate.not_found" };

  // state: null until the answer of the state route. entries: one record for each object and part.
  // watched: the controls that the observer looks at.
  var S = { state: null, statePromise: null, entries: {}, onChange: null, observer: null, watched: [], queue: [], running: 0 };

  function tr(key, params) {
    if (window.ClaireI18n && typeof window.ClaireI18n.t === "function") return window.ClaireI18n.t(key, params);
    return typeof window.tr === "function" ? window.tr(key, params) : key;
  }

  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  function primary(tag) {
    return String(tag || "").toLowerCase().replace(/_/g, "-").split("-")[0];
  }

  function keyOf(object, part) {
    return String(part || "post") + "\n" + String(object);
  }

  function entryOf(object, part) {
    var key = keyOf(object, part);
    if (!S.entries[key]) S.entries[key] = { status: "idle", shown: false, fields: null, meta: null, message: null, autoTried: false };
    return S.entries[key];
  }

  // The name of a language in the interface language, or the tag when the browser has no name for it.
  function languageName(tag) {
    if (!tag) return "";
    try {
      var names = new Intl.DisplayNames([document.documentElement.getAttribute("lang") || "en"], { type: "language" });
      return names.of(String(tag)) || String(tag);
    } catch (_) {
      return String(tag);
    }
  }

  function loadState() {
    if (!S.statePromise) {
      S.statePromise = fetch(STATE_PATH, { credentials: "same-origin", headers: { "Accept": "application/json" } })
        .then(function (r) { return r.ok ? r.json() : { available: false, signed_in: false }; })
        .catch(function () { return { available: false, signed_in: false }; })
        .then(function (state) {
          S.state = state && typeof state === "object" ? state : { available: false, signed_in: false };
          return S.state;
        });
    }
    return S.statePromise;
  }

  // What the reader gets for a post in `language` (a tag, or null when the post names none): "none" (no control), "manual" (the button), or "auto" (the button, and the request starts when the post comes into view).
  function wants(language, options) {
    var state = S.state;
    var hasPublisher = Boolean(options && options.hasPublisher);
    if (!state || state.signed_in === false || (!state.available && !hasPublisher) || !Array.isArray(state.languages) || !state.languages.length) return "none";
    var target = primary(state.target_language || state.languages[0]);
    if (language && primary(language) === target) return "none";
    // The server decides for a post without a language (the script rule, or the language of a stored translation).
    if (!language) return "auto";
    if (state.auto === "not_first") return "auto";
    // With "off" the automatic request sends nothing to a translation service: it gives only a translation that the server has stored for the post. Thus "off" asks for the same posts as "unlisted".
    var listed = state.languages.some(function (item) { return primary(item) === primary(language); });
    return listed ? "manual" : "auto";
  }

  // The translated fields of a post while its translation shows, else null.
  function fieldsFor(object, part) {
    var entry = S.entries[keyOf(object, part)];
    return entry && entry.status === "done" && entry.shown ? entry.fields : null;
  }

  // The control of a post: the button, the state of a request, or the line of a translation with the switch between the original and the translation. An empty string when the reader gets no control.
  function controlHtml(options) {
    var object = options && options.object;
    if (!object) return "";
    var part = (options && options.part) || "post";
    var entry = S.entries[keyOf(object, part)];
    var want = wants(options.language || null, options);
    if (want === "none" && (!entry || entry.status === "idle")) return "";
    var attrs = ' data-tr-object="' + esc(object) + '" data-tr-part="' + esc(part) + '"';
    var status = entry ? entry.status : "idle";
    if (status === "working") {
      return '<span class="tr-control" data-tr-state="working"' + attrs + '><span class="tr-status" role="status">' + esc(tr("post.translate.working")) + "</span></span>";
    }
    if (status === "done") {
      var meta = entry.meta || {};
      var isPublisher = meta.origin === "publisher";
      var provider = PROVIDER_NAMES[meta.provider] || String(meta.provider || "");
      var line = "";
      if (isPublisher) {
        line = meta.source_language
          ? tr("post.translate.done_source", { source: languageName(meta.source_language) })
          : "";
      } else {
        line = meta.source_language
          ? tr("post.translate.done", { source: languageName(meta.source_language), provider: provider })
          : tr("post.translate.done_unknown", { provider: provider });
      }
      var badge = isPublisher
        ? '<span class="tr-origin-badge" data-tr-origin="publisher">' + esc(tr("post.translate.origin_publisher")) + "</span>"
        : "";
      return '<span class="tr-control" data-tr-state="' + (entry.shown ? "shown" : "hidden") + '"' + (meta.origin ? ' data-tr-origin="' + esc(meta.origin) + '"' : "") + attrs + ">"
        + (entry.shown && line ? '<span class="tr-status">' + esc(line) + "</span>" : "")
        + (entry.shown ? badge : "")
        + '<button type="button" class="tr-btn" data-tr-toggle="1">' + esc(tr(entry.shown ? "post.translate.show_original" : "post.translate.show_translation")) + "</button></span>";
    }
    var message = entry && entry.message ? '<span class="tr-status" role="status">' + esc(entry.message) + "</span>" : "";
    var auto = want === "auto" && !(entry && entry.autoTried) ? ' data-tr-auto="1"' : "";
    // A post that needs no translation after a request keeps only the message.
    var button = status === "none" ? "" : '<button type="button" class="tr-btn" data-tr-request="1">' + esc(tr("post.translate.action")) + "</button>";
    return '<span class="tr-control" data-tr-state="' + esc(status) + '"' + attrs + auto + ">" + message + button + "</span>";
  }

  function changed(object, part) {
    if (typeof S.onChange === "function") S.onChange(object, part);
  }

  function request(object, part, mode) {
    var entry = entryOf(object, part);
    if (entry.status === "working") return Promise.resolve(entry);
    entry.status = "working";
    entry.message = null;
    changed(object, part);
    return fetch(TRANSLATE_PATH, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "Accept": "application/json" },
      body: JSON.stringify({ object: object, part: part, mode: mode })
    })
      .then(function (r) {
        return r.json().catch(function () { return null; }).then(function (body) { return { ok: r.ok, body: body }; });
      })
      .catch(function () { return { ok: false, body: null }; })
      .then(function (res) {
        var body = res.body || {};
        if (res.ok && body.translated === true) {
          entry.status = "done";
          entry.shown = true;
          entry.fields = body;
          entry.meta = { provider: body.provider, source_language: body.source_language, target_language: body.target_language, origin: body.origin || "provider" };
        } else if (res.ok) {
          // No translation. An automatic request leaves the button; a manual request tells the reason.
          entry.status = mode === "manual" && REASON_KEYS[body.reason] ? "none" : "idle";
          entry.message = mode === "manual" ? tr(REASON_KEYS[body.reason] || "post.translate.failed") : null;
        } else {
          entry.status = mode === "manual" ? "error" : "idle";
          entry.message = mode === "manual" ? tr(ERROR_KEYS[body.error] || "post.translate.failed") : null;
        }
        changed(object, part);
        return entry;
      });
  }

  function pump() {
    while (S.running < MAX_RUNNING && S.queue.length) {
      var job = S.queue.shift();
      S.running += 1;
      request(job.object, job.part, "auto").then(function () {
        S.running -= 1;
        pump();
      });
    }
  }

  function startAuto(control) {
    var object = control.getAttribute("data-tr-object");
    var part = control.getAttribute("data-tr-part") || "post";
    if (!object) return;
    var entry = entryOf(object, part);
    if (entry.autoTried || entry.status !== "idle") return;
    entry.autoTried = true;
    S.queue.push({ object: object, part: part });
    pump();
  }

  // Looks at the controls under `root` after a render: a control of the automatic translation starts its request when it comes into view.
  function observe(root) {
    var scope = root || document;
    // A render of the page replaces its controls. The observer lets go of the controls that are not in the page now, thus it does not keep them in memory.
    if (S.observer) {
      S.watched = S.watched.filter(function (control) {
        if (control.isConnected) return true;
        S.observer.unobserve(control);
        return false;
      });
    }
    var controls = scope.querySelectorAll('.tr-control[data-tr-auto="1"]');
    if (!controls.length) return;
    if (typeof IntersectionObserver !== "function") {
      Array.prototype.forEach.call(controls, startAuto);
      return;
    }
    if (!S.observer) {
      S.observer = new IntersectionObserver(function (records) {
        records.forEach(function (record) {
          if (!record.isIntersecting) return;
          S.observer.unobserve(record.target);
          S.watched = S.watched.filter(function (control) { return control !== record.target; });
          startAuto(record.target);
        });
      }, { rootMargin: "200px" });
    }
    Array.prototype.forEach.call(controls, function (control) {
      if (S.watched.indexOf(control) >= 0) return;
      S.watched.push(control);
      S.observer.observe(control);
    });
  }

  // Gives a click to the module. Returns true when the click was on a control of this module.
  function handleClick(event) {
    var target = event.target && event.target.closest ? event.target.closest("[data-tr-request], [data-tr-toggle]") : null;
    if (!target) return false;
    var control = target.closest(".tr-control");
    var object = control && control.getAttribute("data-tr-object");
    if (!object) return false;
    var part = control.getAttribute("data-tr-part") || "post";
    event.preventDefault();
    event.stopPropagation();
    if (target.hasAttribute("data-tr-toggle")) {
      var entry = entryOf(object, part);
      entry.shown = !entry.shown;
      changed(object, part);
    } else {
      request(object, part, "manual");
    }
    return true;
  }

  // onChange(object, part): the page makes the post with that address again (its text and its control).
  function configure(options) {
    S.onChange = options && typeof options.onChange === "function" ? options.onChange : null;
  }

  window.ClaireTranslation = {
    load: loadState,
    configure: configure,
    wants: wants,
    fieldsFor: fieldsFor,
    controlHtml: controlHtml,
    observe: observe,
    handleClick: handleClick,
    request: request,
    languageName: languageName
  };
})();

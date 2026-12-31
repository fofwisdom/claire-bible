/* Canonical frontend API endpoint registry and request helpers (classic script / IIFE). */
(function (root) {
  "use strict";

  var KB_PATHS = Object.freeze({
    "kb.document": "/document",
    "kb.documentSeen": "/document/seen",
    "kb.documentPin": "/document/pin",
    "kb.documentTitle": "/document/title",
    "kb.documentPresentation": "/document/presentation",
    "kb.documentPresentationGenerate": "/document/presentation/generate",
    "kb.share": "/share",
    "kb.graph": "/graph",
    "kb.documents": "/documents",
    "kb.stats": "/stats",
    "kb.reingest": "/reingest",
    "kb.regenerate": "/regenerate",
    "kb.membersBulk": "/members/bulk",
    "kb.scribeTerminate": "/scribe-federation/terminate",
    "kb.cases": "/cases",
    "kb.case": "/cases/{case_id}",
    "kb.caseItems": "/cases/{case_id}/items",
    "kb.caseItem": "/cases/{case_id}/items/{item_kind}/{item_id}",
    "kb.caseDigest": "/cases/{case_id}/digest",
    "kb.timeline": "/timeline",
    "kb.timelinePermissions": "/timeline/permissions",
    "kb.timelineMedia": "/timeline/media",
    "kb.timelineReact": "/timeline/{post_id}/react",
    "kb.caseSynthesis": "/cases/{case_id}/synthesis",
    "kb.caseGuardrails": "/cases/{case_id}/guardrails",
    "kb.eventsStream": "/events/stream",
    "kb.eventsInbox": "/events/inbox",
    "kb.eventsAck": "/events/ack",
    "kb.webhooks": "/webhooks",
    "kb.webhook": "/webhooks/{webhook_id}",
    "kb.webhookRotateSecret": "/webhooks/{webhook_id}/rotate-secret",
    "kb.webhookDeliveries": "/webhooks/{webhook_id}/deliveries"
  });

  var ENDPOINTS = Object.freeze(Object.assign({
    "auth.reauth": "/api/auth/reauth",
    "system.locale": "/api/locale",
    "system.stats": "/stats",
    "accounts.search": "/api/accounts/search",
    "me.agents": "/api/me/agents",
    "me.agent": "/api/me/agents/{agent_id}",
    "scribe.media": "/media/scribe/{media_id}",
    "federation.status": "/api/federation/status",
    "federation.publish": "/api/federation/publish",
    "federation.publishPreview": "/api/federation/publish-preview",
    "federation.withdraw": "/api/federation/withdraw",
    "syndication.dispatch": "/api/syndication/dispatch",
    "syndication.dispatches": "/api/syndication/dispatches",
    "ingest.create": "/ingest",
    "me.profile": "/api/me",
    "me.username": "/api/me/username",
    "me.email": "/api/me/email",
    "me.oauthGrants": "/api/v1/me/oauth/grants",
    "admin.accounts": "/api/admin/accounts",
    "admin.accountsEmail": "/api/admin/accounts/email",
    "admin.mcpTelemetry": "/api/admin/mcp/telemetry",
    "v1.documentRenditions": "/api/v1/kbs/{kb}/documents/{doc_id}/renditions",
    "v1GetGraphIntelligence": "/api/v1/kbs/{kb}/graph/intelligence",
    "v1GetThemeGraphIntelligence": "/api/v1/themes/{theme_number}/graph/intelligence",
    "v1GetEntitySimilarity": "/api/v1/kbs/{kb}/entities/{entity_id}/similarity",
    "v1ListEntities": "/api/v1/kbs/{kb}/entities"
  }, KB_PATHS));

  var ENDPOINT_PRIORITIES = Object.freeze({
    "kb.documentSeen": "low",
    "system.stats": "low",
    "kb.stats": "low",
    "admin.mcpTelemetry": "low"
  });

  function hasOwn(obj, key) {
    return Object.prototype.hasOwnProperty.call(obj, key);
  }

  function formatKbBase(rawBase) {
    if (rawBase == null) return "";
    var base = String(rawBase).trim();
    if (!base || base === "/") return "";
    base = base.replace(/\/+$/, "");
    if (!base) return "";
    if (base.charAt(0) !== "/" && !/^https?:\/\//i.test(base)) {
      base = "/" + base;
    }
    return base;
  }

  function url(key, params, query, opts) {
    if (typeof key !== "string" || !hasOwn(ENDPOINTS, key)) {
      throw new Error("Unknown API endpoint key: " + String(key));
    }
    var template = ENDPOINTS[key];
    var p = params || {};
    var path = template.replace(/\{([a-zA-Z0-9_]+)\}/g, function (_, name) {
      if (!hasOwn(p, name) || p[name] === undefined || p[name] === null || String(p[name]) === "") {
        throw new Error("Missing required route parameter '" + name + "' for endpoint '" + key + "'");
      }
      return encodeURIComponent(String(p[name]));
    });
    if (hasOwn(KB_PATHS, key) && opts && opts.kbBase) {
      var prefix = formatKbBase(opts.kbBase);
      if (prefix) {
        path = prefix + path;
      }
    }
    if (query) {
      var searchParams = query instanceof URLSearchParams ? new URLSearchParams(query.toString()) : new URLSearchParams();
      if (!(query instanceof URLSearchParams)) {
        Object.keys(query).forEach(function (qKey) {
          var qVal = query[qKey];
          if (qVal === null || qVal === undefined) return;
          if (Array.isArray(qVal)) {
            qVal.forEach(function (item) {
              if (item !== null && item !== undefined) searchParams.append(qKey, String(item));
            });
          } else {
            searchParams.append(qKey, String(qVal));
          }
        });
      }
      var qs = searchParams.toString();
      if (qs) {
        path += (path.indexOf("?") === -1 ? "?" : "&") + qs;
      }
    }
    return path;
  }

  function priorityOf(key) {
    return typeof key === "string" && hasOwn(ENDPOINT_PRIORITIES, key) ? ENDPOINT_PRIORITIES[key] : undefined;
  }

  function makeTimeoutReason() {
    if (typeof DOMException === "function") {
      return new DOMException("The operation timed out.", "TimeoutError");
    }
    var err = new Error("The operation timed out.");
    err.name = "TimeoutError";
    return err;
  }

  function createTimeoutSignal(timeoutMs) {
    if (typeof timeoutMs !== "number" || !Number.isFinite(timeoutMs) || timeoutMs <= 0) {
      return undefined;
    }
    if (typeof AbortSignal !== "undefined" && typeof AbortSignal.timeout === "function") {
      return AbortSignal.timeout(timeoutMs);
    }
    if (typeof AbortController !== "undefined") {
      var controller = new AbortController();
      var timer = setTimeout(function () {
        controller.abort(makeTimeoutReason());
      }, timeoutMs);
      if (timer && typeof timer.unref === "function") {
        timer.unref();
      }
      return controller.signal;
    }
    return undefined;
  }

  function buildSignal(userSignal, timeoutMs) {
    var timeoutSignal = createTimeoutSignal(timeoutMs);
    if (userSignal && timeoutSignal) {
      if (typeof AbortSignal !== "undefined" && typeof AbortSignal.any === "function") {
        return AbortSignal.any([userSignal, timeoutSignal]);
      }
      if (typeof AbortController !== "undefined") {
        var combined = new AbortController();
        var forwardAbort = function (source) {
          if (!combined.signal.aborted) {
            combined.abort(source.reason);
          }
        };
        if (userSignal.aborted) {
          forwardAbort(userSignal);
        } else if (timeoutSignal.aborted) {
          forwardAbort(timeoutSignal);
        } else {
          userSignal.addEventListener("abort", function () { forwardAbort(userSignal); }, { once: true });
          timeoutSignal.addEventListener("abort", function () { forwardAbort(timeoutSignal); }, { once: true });
        }
        return combined.signal;
      }
    }
    return timeoutSignal || userSignal || undefined;
  }

  function classifyError(err, signal) {
    if (err && err.name === "TimeoutError") return "timeout";
    if (signal && signal.aborted && signal.reason && signal.reason.name === "TimeoutError") return "timeout";
    if (err && err.name === "AbortError") return "aborted";
    if (signal && signal.aborted) return "aborted";
    return "network_error";
  }

  function request(keyOrUrl, opts) {
    var options = opts || {};
    var isRegistered = typeof keyOrUrl === "string" && hasOwn(ENDPOINTS, keyOrUrl);
    var targetUrl = isRegistered ? url(keyOrUrl, options.params, options.query, { kbBase: options.kbBase }) : String(keyOrUrl);

    var reqOpts = {};
    if (options.method !== undefined) reqOpts.method = options.method;
    if (options.credentials !== undefined) reqOpts.credentials = options.credentials;
    if (options.headers !== undefined) reqOpts.headers = options.headers;
    if (options.body !== undefined) reqOpts.body = options.body;
    if (options.signal !== undefined) reqOpts.signal = options.signal;
    if (options.timeoutMs !== undefined) reqOpts.timeoutMs = options.timeoutMs;
    if (options.cache !== undefined) reqOpts.cache = options.cache;
    if (options.keepalive !== undefined) reqOpts.keepalive = options.keepalive;
    if (options._retried !== undefined) reqOpts._retried = options._retried;

    if (options.priority !== undefined) {
      reqOpts.priority = options.priority;
    } else if (isRegistered) {
      var defaultPriority = priorityOf(keyOrUrl);
      if (defaultPriority !== undefined) {
        reqOpts.priority = defaultPriority;
      }
    }

    if (root.ClaireUi && typeof root.ClaireUi.request === "function") {
      return root.ClaireUi.request(targetUrl, reqOpts);
    }

    var headers = Object.assign({ "Accept": "application/json" }, reqOpts.headers || {});
    var init = {
      method: reqOpts.method || "GET",
      credentials: reqOpts.credentials || "same-origin",
      headers: headers
    };
    if (reqOpts.priority !== undefined) {
      init.priority = reqOpts.priority;
    }
    if (reqOpts.cache !== undefined) {
      init.cache = reqOpts.cache;
    }
    if (reqOpts.keepalive !== undefined) {
      init.keepalive = Boolean(reqOpts.keepalive);
    }
    var signal = buildSignal(reqOpts.signal, reqOpts.timeoutMs);
    if (signal) {
      init.signal = signal;
    }
    if (reqOpts.body !== undefined) {
      if (typeof reqOpts.body === "string") {
        init.body = reqOpts.body;
      } else {
        headers["Content-Type"] = headers["Content-Type"] || "application/json";
        init.body = JSON.stringify(reqOpts.body);
      }
    }
    return fetch(targetUrl, init).then(function (resp) {
      return resp.json().catch(function () { return null; }).then(function (data) {
        return {
          ok: resp.ok,
          status: resp.status,
          data: data,
          error: !resp.ok ? ((data && (data.error || data.detail)) || ("HTTP " + resp.status)) : null
        };
      });
    }).catch(function (err) {
      return { ok: false, status: 0, data: null, error: classifyError(err, signal) };
    });
  }

  root.ClaireApi = Object.freeze({
    KB_PATHS: KB_PATHS,
    ENDPOINTS: ENDPOINTS,
    ENDPOINT_PRIORITIES: ENDPOINT_PRIORITIES,
    url: url,
    priorityOf: priorityOf,
    buildSignal: buildSignal,
    request: request
  });
})(typeof window !== "undefined" ? window : globalThis);

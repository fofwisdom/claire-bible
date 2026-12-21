/* Cross-layer theme subscriptions, bridge suggestion queue, and manual bridge controls for /settings/kb and /syndication?stage=contribute&tab=kb_manage. */
(function (root) {
  "use strict";

  var CUI = root.ClaireConsoleUI;
  var SUGGESTION_STATUSES = ["pending", "accepted", "dismissed", "all"];
  var BRIDGE_KINDS = ["about_work", "discusses_fictional", "based_on_real", "same_subject_cross_layer", "canon_variant_of"];
  var BRIDGE_STATUSES = ["active", "stale", "rejected"];
  var ENTITIES_LIMIT = 100;

  function ui() { return root.ClaireUi; }
  function tr(key, params) { return root.ClaireI18n.t(key, params); }
  function esc(v) { return CUI.esc(v); }

  function bootstrap() {
    var node = document.getElementById("console-bootstrap");
    try { return node ? JSON.parse(node.textContent || "{}") : {}; } catch (_) { return {}; }
  }

  function request(method, url, body) {
    if (ui() && typeof ui().request === "function") {
      return ui().request(url, body !== undefined ? { method: method, body: body } : { method: method });
    }
    var init = { method: method, credentials: "same-origin", headers: { "Accept": "application/json" } };
    if (body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body);
    }
    return fetch(url, init).then(function (res) {
      return res.json().catch(function () { return null; }).then(function (data) {
        return { ok: res.ok, status: res.status, data: data, error: !res.ok ? ((data && (data.error || data.detail)) || ("HTTP " + res.status)) : null };
      });
    }).catch(function () { return { ok: false, status: 0, data: null, error: "network" }; });
  }

  function errorCode(r) {
    var err = r && r.data && r.data.error;
    if (err && typeof err === "object") return String(err.code || "");
    if (err) return String(err);
    if (r && r.error && typeof r.error === "object") return String(r.error.code || "");
    if (r && r.error) return String(r.error);
    return r && r.status ? "HTTP " + r.status : "network";
  }

  function errorText(r) {
    var code = errorCode(r);
    var key = "console.js.layers.err." + code;
    var text = tr(key);
    if (text !== key) return text;
    var errObj = r && r.data && r.data.error;
    if (errObj && typeof errObj === "object" && errObj.message) return String(errObj.message);
    return tr("console.js.layers.failed", { error: code });
  }

  function setResult(el, state, text) {
    if (!el) return;
    el.setAttribute("data-state", state);
    el.textContent = text || "";
  }

  function toast(msg, tone) {
    if (ui() && typeof ui().toast === "function") ui().toast(msg, tone);
  }

  function themeHref(number) {
    return "/themes/" + encodeURIComponent(number) + "/";
  }

  function kbHref(number) {
    return "/kb/" + encodeURIComponent(number) + "/";
  }

  function themeLink(number, label) {
    if (!number) return esc(label || "—");
    return '<a href="' + esc(themeHref(number)) + '" target="_blank" rel="noopener noreferrer">' + esc(label || number) + " ↗</a>";
  }

  function kbLink(number, label) {
    if (!number) return esc(label || "—");
    return '<a href="' + esc(kbHref(number)) + '" target="_blank" rel="noopener noreferrer">' + esc(label || number) + " ↗</a>";
  }

  function newTabLink(id, href, label, attrs) {
    var attrStr = attrs ? Object.keys(attrs).map(function (k) { return " " + k + '="' + esc(attrs[k]) + '"'; }).join("") : "";
    var hid = href ? "" : " hidden";
    return '<a class="pref-btn pref-btn-sm"' + (id ? ' id="' + esc(id) + '"' : "") + ' href="' + esc(href || "#") + '" target="_blank" rel="noopener noreferrer"' + attrStr + hid + ">" + esc(label || tr("console.js.layers.open_new_tab")) + "</a>";
  }

  function sortAndTrimEntities(list) {
    return (list || []).slice().sort(function (a, b) {
      var deg = (b.degree || 0) - (a.degree || 0);
      if (deg !== 0) return deg;
      return String(a.name || "").localeCompare(String(b.name || ""));
    }).slice(0, ENTITIES_LIMIT);
  }

  function Panel(host) {
    this.host = host;
    this.scope = host.getAttribute("data-layers-scope") || "personal";
    this.bs = bootstrap();
    this.kb = this.scope === "personal" ? (this.bs.personal_kb_number || "") : (this.bs.kb_number || "");
    this.archived = false;
    this.layersData = null;
    this.suggestions = [];
    this.bridges = [];
    this.suggStatus = "pending";
    this.subscribeOnAccept = true;
    this.bridgeKindFilter = "";
    this.bridgeStatusFilter = "";
    this.sourceEntities = null;
    this.targetEntitiesByKb = {};
    this.subTargetKind = "";
    this.manualForm = { sourceEntityId: "", targetKind: "", targetThemeNumber: "", targetKbNumber: "", targetEntityId: "", bridgeKind: "about_work", shareTheme: false, rationale: "" };
    this.loadSeq = 0;
  }

  Panel.prototype.hide = function () {
    this.host.hidden = true;
    this.host.replaceChildren();
  };

  Panel.prototype.setKb = function (nextKb, archived) {
    var normalized = String(nextKb || "");
    var nextArchived = Boolean(archived);
    if (normalized === this.kb && nextArchived === this.archived && (this.layersData || this.loadSeq > 0)) return;
    this.kb = normalized;
    this.archived = nextArchived;
    this.layersData = null;
    this.suggestions = [];
    this.bridges = [];
    this.sourceEntities = null;
    this.targetEntitiesByKb = {};
    this.subTargetKind = "";
    this.manualForm.sourceEntityId = "";
    this.manualForm.targetKind = "";
    this.manualForm.targetThemeNumber = "";
    this.manualForm.targetKbNumber = "";
    this.manualForm.targetEntityId = "";
    if (!this.kb) {
      this.hide();
      return;
    }
    this.host.hidden = false;
    this.loadAll();
  };

  Panel.prototype.baseUrl = function () {
    return "/api/v1/kbs/" + encodeURIComponent(this.kb);
  };

  Panel.prototype.sourceEntityHref = function (entityId) {
    if (!entityId) return "";
    if (this.scope === "personal") {
      var username = this.bs && this.bs.account && this.bs.account.username;
      var base = username ? "/@" + encodeURIComponent(username) + "/" : "/";
      return base + "entities?anchor=" + encodeURIComponent(entityId) + "&layers=1";
    }
    return this.kb ? kbHref(this.kb).replace(/\/?$/, "/") + "entities?anchor=" + encodeURIComponent(entityId) + "&layers=1" : "";
  };

  Panel.prototype.targetEntityHref = function (targetKbNumber, entityId) {
    if (!targetKbNumber || !entityId) return "";
    return kbHref(targetKbNumber).replace(/\/?$/, "/") + "entities?anchor=" + encodeURIComponent(entityId) + "&layers=1";
  };

  Panel.prototype.entityLinkHtml = function (href, name, type) {
    var main = href ? '<a href="' + esc(href) + '" target="_blank" rel="noopener noreferrer">' + esc(name || "—") + " ↗</a>" : "<strong>" + esc(name || "—") + "</strong>";
    return main + (type ? ' <span class="hint">[' + esc(type) + "]</span>" : "");
  };

  Panel.prototype.resolvedTargetKbForTheme = function (themeNumber) {
    var data = this.layersData || {};
    var subs = data.subscriptions || [];
    var themes = data.available_themes || [];
    var sub = subs.filter(function (s) { return (s.target_kind || "theme") !== "kb" && String(s.target_theme_number || s.theme_number || "") === String(themeNumber); })[0];
    if (sub && sub.canonical_kb_number) {
      return { kbNumber: sub.canonical_kb_number, label: sub.canonical_kb_label || sub.canonical_kb_number };
    }
    var th = themes.filter(function (t) { return String(t.theme_number) === String(themeNumber); })[0];
    if (th && th.canonical_kb_number) {
      return { kbNumber: th.canonical_kb_number, label: th.canonical_kb_label || th.canonical_kb_number };
    }
    return { kbNumber: "", label: "" };
  };

  Panel.prototype.resolvedManualTargetKb = function () {
    if (this.manualForm.targetKind === "kb") {
      var kbs = (this.layersData && this.layersData.available_kbs) || [];
      var hit = kbs.filter(function (k) { return String(k.kb_number) === String(this.manualForm.targetKbNumber); }, this)[0];
      return hit ? { kbNumber: String(hit.kb_number), label: hit.label || String(hit.kb_number) } : { kbNumber: "", label: "" };
    }
    return this.resolvedTargetKbForTheme(this.manualForm.targetThemeNumber);
  };

  Panel.prototype.bridgesUrl = function () {
    var q = new URLSearchParams();
    if (this.bridgeKindFilter) q.set("bridge_kind", this.bridgeKindFilter);
    if (this.bridgeStatusFilter) q.set("status", this.bridgeStatusFilter);
    var qs = q.toString();
    return this.baseUrl() + "/bridges" + (qs ? "?" + qs : "");
  };

  Panel.prototype.suggestionsUrl = function () {
    var q = new URLSearchParams();
    q.set("status", this.suggStatus || "pending");
    q.set("limit", "50");
    return this.baseUrl() + "/bridge-suggestions?" + q.toString();
  };

  Panel.prototype.loadKbEntities = function (kbNumber) {
    if (!kbNumber) return Promise.resolve([]);
    var endpoint = (root.ClaireApi && typeof root.ClaireApi.url === "function" && root.ClaireApi.ENDPOINTS && root.ClaireApi.ENDPOINTS.v1ListEntities)
      ? root.ClaireApi.url("v1ListEntities", { kb: kbNumber }, { limit: ENTITIES_LIMIT })
      : ("/api/v1/kbs/" + encodeURIComponent(kbNumber) + "/entities?limit=" + ENTITIES_LIMIT);
    return request("GET", endpoint).then(function (r) {
      if (!r.ok || !r.data) return [];
      var list = Array.isArray(r.data.items) ? r.data.items : (Array.isArray(r.data.entities) ? r.data.entities : []);
      return sortAndTrimEntities(list);
    });
  };

  Panel.prototype.loadTargetEntitiesForSelectedTheme = function () {
    var self = this;
    var info = this.resolvedManualTargetKb();
    if (!info.kbNumber) return Promise.resolve([]);
    if (this.targetEntitiesByKb[info.kbNumber]) return Promise.resolve(this.targetEntitiesByKb[info.kbNumber]);
    return this.loadKbEntities(info.kbNumber).then(function (ents) {
      self.targetEntitiesByKb[info.kbNumber] = ents;
      return ents;
    });
  };

  Panel.prototype.loadAll = function () {
    var self = this;
    if (!this.kb) {
      this.hide();
      return Promise.resolve();
    }
    var seq = ++this.loadSeq;
    return Promise.all([
      request("GET", this.baseUrl() + "/layers"),
      request("GET", this.suggestionsUrl()),
      request("GET", this.bridgesUrl()),
      this.sourceEntities ? Promise.resolve(this.sourceEntities) : this.loadKbEntities(this.kb)
    ]).then(function (all) {
      if (seq !== self.loadSeq) return;
      var layersRes = all[0];
      var suggRes = all[1];
      var bridgesRes = all[2];
      if (!layersRes.ok) {
        if (layersRes.status === 403 || layersRes.status === 404) {
          self.hide();
          return;
        }
        self.layersData = { max_subscriptions: 0, subscriptions: [], available_themes: [], available_kbs: [], loadError: errorText(layersRes) };
      } else {
        self.layersData = layersRes.data || { max_subscriptions: 0, subscriptions: [], available_themes: [], available_kbs: [] };
      }
      self.suggestions = suggRes.ok && suggRes.data ? (suggRes.data.items || []) : [];
      self.bridges = bridgesRes.ok && bridgesRes.data ? (bridgesRes.data.items || []) : [];
      self.sourceEntities = Array.isArray(all[3]) ? all[3] : [];

      var themes = (self.layersData && self.layersData.available_themes) || [];
      var kbs = (self.layersData && self.layersData.available_kbs) || [];
      if (!self.manualForm.targetKind || (self.manualForm.targetKind === "theme" && !themes.length && kbs.length) || (self.manualForm.targetKind === "kb" && !kbs.length && themes.length)) {
        self.manualForm.targetKind = kbs.length ? "kb" : (themes.length ? "theme" : "kb");
      }
      if (!self.manualForm.targetThemeNumber || !themes.some(function (t) { return String(t.theme_number) === String(self.manualForm.targetThemeNumber); })) {
        self.manualForm.targetThemeNumber = themes.length ? String(themes[0].theme_number) : "";
      }
      if (!self.manualForm.targetKbNumber || !kbs.some(function (k) { return String(k.kb_number) === String(self.manualForm.targetKbNumber); })) {
        self.manualForm.targetKbNumber = kbs.length ? String(kbs[0].kb_number) : "";
      }
      return self.loadTargetEntitiesForSelectedTheme().then(function () {
        if (seq !== self.loadSeq) return;
        self.render();
      });
    });
  };

  Panel.prototype.loadSuggestions = function () {
    var self = this;
    return request("GET", this.suggestionsUrl()).then(function (r) {
      self.suggestions = r.ok && r.data ? (r.data.items || []) : [];
      self.render();
    });
  };

  Panel.prototype.loadBridges = function () {
    var self = this;
    return request("GET", this.bridgesUrl()).then(function (r) {
      self.bridges = r.ok && r.data ? (r.data.items || []) : [];
      self.render();
    });
  };

  Panel.prototype.subscriptionsCardHtml = function () {
    var data = this.layersData || {};
    var subs = data.subscriptions || [];
    var themes = data.available_themes || [];
    var kbs = data.available_kbs || [];
    var maxSubs = data.max_subscriptions != null ? data.max_subscriptions : 0;
    var byTheme = {};
    themes.forEach(function (t) { byTheme[String(t.theme_number)] = t; });
    var subscribedKbNums = {};
    subs.forEach(function (s) {
      if ((s.target_kind || "theme") === "kb" && s.target_kb_number) subscribedKbNums[String(s.target_kb_number)] = true;
    });

    var body = "";
    if (data.loadError) {
      body += CUI.notice(esc(data.loadError), "danger");
    }
    if (!subs.length) {
      body += '<p class="hint" data-layers-subs-empty>' + esc(tr("console.js.layers.subscriptions_empty")) + "</p>";
    } else {
      var headers = [
        tr("console.js.layers.col_target"),
        tr("console.js.layers.col_worldview"),
        tr("console.js.layers.col_canonical_kb"),
        tr("console.js.layers.col_preferred_kb"),
        tr("console.js.layers.col_auto_lexicon"),
        tr("console.js.layers.col_mode"),
        tr("console.js.layers.col_actions")
      ];
      var self = this;
      var rows = subs.map(function (s) {
        var isKb = (s.target_kind || (s.target_kb_number && !s.target_theme_number && !s.theme_number ? "kb" : "theme")) === "kb";
        var targetNum = isKb ? String(s.target_kb_number || "") : String(s.target_theme_number || s.theme_number || "");
        var targetLabel = isKb ? (s.target_kb_label || s.target_kb_number || "") : (s.target_theme_label || s.theme_label || targetNum);
        var kindPill = CUI.pill(tr(isKb ? "console.js.layers.kind_kb" : "console.js.layers.kind_theme"), isKb ? "accent" : "neutral");
        var targetCell = kindPill + " " + (isKb ? kbLink(targetNum, targetLabel) : themeLink(targetNum, targetLabel));
        var thMeta = isKb ? {} : (byTheme[targetNum] || {});
        var candidates = thMeta.candidate_kbs || [];
        var prefVal = s.preferred_kb_number || "";
        var prefOpts = '<option value="">' + esc(tr("console.js.layers.preferred_kb_auto")) + "</option>" + candidates.map(function (c) {
          return '<option value="' + esc(c.kb_number) + '"' + (String(prefVal) === String(c.kb_number) ? " selected" : "") + ">" + esc(c.label) + "</option>";
        }).join("");
        var openTargetKb = prefVal || s.canonical_kb_number || "";
        var prefCtrl = isKb
          ? '<span class="hint">—</span>'
          : '<div class="console-select-link-row"><select class="pref-select" data-layer-pref="' + esc(targetNum) + '"' + (self.archived ? " disabled" : "") + ">" + prefOpts + "</select>" + newTabLink("", openTargetKb ? kbHref(openTargetKb) : "", tr("console.js.layers.open_new_tab"), { "data-layer-pref-open": targetNum, "data-default-kb": s.canonical_kb_number || "" }) + "</div>";
        var autoSwitch = '<input type="checkbox" switch data-layer-auto="' + esc(targetNum) + '"' + (s.auto_ground_ingest ? " checked" : "") + (self.archived ? " disabled" : "") + ' aria-label="' + esc(tr("console.js.layers.col_auto_lexicon")) + '"/>';
        var modeTone = s.mode === "active" ? "ok" : (s.mode === "paused" ? "warn" : "neutral");
        var unsubBtn = self.archived ? "—" : CUI.btn(tr("console.js.layers.unsubscribe_btn"), { sm: true, variant: "danger", attrs: { "data-layer-unsubscribe": targetNum, "data-layer-theme-label": targetLabel } });
        var canonCell = isKb ? kbLink(targetNum, targetLabel) : (s.canonical_kb_number ? kbLink(s.canonical_kb_number, s.canonical_kb_label || s.canonical_kb_number) : "—");
        return '<tr data-layer-sub="' + esc(targetNum) + '" data-layer-kind="' + (isKb ? "kb" : "theme") + '">' +
          '<td data-label="' + esc(headers[0]) + '">' + targetCell + "</td>" +
          '<td data-label="' + esc(headers[1]) + '">' + CUI.pill(tr("console.js.layers.worldview." + s.knowledge_type), s.knowledge_type === "fictional" ? "accent" : "neutral") + "</td>" +
          '<td data-label="' + esc(headers[2]) + '">' + canonCell + "</td>" +
          '<td data-label="' + esc(headers[3]) + '">' + prefCtrl + "</td>" +
          '<td data-label="' + esc(headers[4]) + '">' + autoSwitch + "</td>" +
          '<td data-label="' + esc(headers[5]) + '">' + CUI.pill(tr("console.js.layers.mode." + s.mode), modeTone) + "</td>" +
          '<td data-label="' + esc(headers[6]) + '">' + unsubBtn + "</td>" +
          "</tr>";
      }).join("");
      body += CUI.table({ headers: headers, bodyHtml: rows, ariaLabel: tr("console.js.layers.subscriptions_title") });
    }

    var availableThemesToSub = themes.filter(function (t) { return !t.subscribed; });
    var availableKbsToSub = kbs.filter(function (k) { return !subscribedKbNums[String(k.kb_number)]; });
    if (!this.archived && (availableThemesToSub.length || availableKbsToSub.length)) {
      if (!this.subTargetKind || (this.subTargetKind === "theme" && !availableThemesToSub.length) || (this.subTargetKind === "kb" && !availableKbsToSub.length)) {
        this.subTargetKind = availableKbsToSub.length ? "kb" : "theme";
      }
      var kindOpts = (availableKbsToSub.length ? '<option value="kb"' + (this.subTargetKind === "kb" ? " selected" : "") + ">" + esc(tr("console.js.layers.kind_kb")) + "</option>" : "") +
        (availableThemesToSub.length ? '<option value="theme"' + (this.subTargetKind === "theme" ? " selected" : "") + ">" + esc(tr("console.js.layers.kind_theme")) + "</option>" : "");
      var targetFieldsHtml = "";
      if (this.subTargetKind === "kb") {
        var firstKb = availableKbsToSub[0];
        var kbOpts = availableKbsToSub.map(function (k) {
          return '<option value="' + esc(k.kb_number) + '">' + esc(k.label) + " (" + esc(tr("console.js.layers.worldview." + (k.knowledge_type === "fictional" ? "fictional" : "real"))) + ")</option>";
        }).join("");
        targetFieldsHtml = CUI.field({
          id: "layers-sub-kb",
          label: tr("console.js.layers.subscribe_kb_label"),
          controlHtml: '<div class="console-select-link-row"><select id="layers-sub-kb" class="pref-select">' + kbOpts + "</select>" + newTabLink("layers-sub-kb-open", firstKb ? kbHref(firstKb.kb_number) : "", tr("console.js.layers.open_kb")) + "</div>"
        });
      } else {
        var firstTh = availableThemesToSub[0];
        var thOpts = availableThemesToSub.map(function (t) {
          return '<option value="' + esc(t.theme_number) + '">' + esc(t.label) + " (" + esc(tr("console.js.layers.worldview." + t.knowledge_type)) + ")</option>";
        }).join("");
        var candOpts = '<option value="">' + esc(tr("console.js.layers.preferred_kb_auto")) + "</option>" + (firstTh.candidate_kbs || []).map(function (c) {
          return '<option value="' + esc(c.kb_number) + '">' + esc(c.label) + "</option>";
        }).join("");
        var initialPrefHref = firstTh.canonical_kb_number ? kbHref(firstTh.canonical_kb_number) : "";
        targetFieldsHtml = CUI.field({
          id: "layers-sub-theme",
          label: tr("console.js.layers.subscribe_theme_label"),
          controlHtml: '<div class="console-select-link-row"><select id="layers-sub-theme" class="pref-select">' + thOpts + "</select>" + newTabLink("layers-sub-theme-open", themeHref(firstTh.theme_number), tr("console.js.layers.open_theme")) + "</div>"
        }) + CUI.field({
          id: "layers-sub-pref",
          label: tr("console.js.layers.subscribe_preferred_kb_label"),
          controlHtml: '<div class="console-select-link-row"><select id="layers-sub-pref" class="pref-select">' + candOpts + "</select>" + newTabLink("layers-sub-pref-open", initialPrefHref, tr("console.js.layers.open_kb")) + "</div>"
        });
      }
      body += "<h3>" + esc(tr("console.js.layers.subscribe_form_title")) + "</h3>" +
        '<form id="layers-subscribe-form">' +
        '<div class="console-form-grid">' +
        CUI.field({ id: "layers-sub-kind", label: tr("console.js.layers.subscribe_target_kind"), controlHtml: '<select id="layers-sub-kind" class="pref-select">' + kindOpts + "</select>" }) +
        targetFieldsHtml +
        "</div>" +
        CUI.toggleRow({ id: "layers-sub-auto", label: tr("console.js.layers.auto_lexicon_label"), checked: true }) +
        CUI.actions(CUI.btn(tr("console.js.layers.subscribe_btn"), { type: "submit", variant: "accent", id: "layers-sub-submit", icon: "plus" }) + CUI.result("layers-sub-result")) +
        "</form>";
    }

    return CUI.card({
      id: "layers-subscriptions-card",
      icon: "layers",
      title: tr("console.js.layers.subscriptions_title"),
      badgeHtml: CUI.pill(tr("console.js.layers.subscriptions_limit", { count: subs.length, max: maxSubs }), maxSubs > 0 && subs.length >= maxSubs ? "warn" : "neutral"),
      hint: tr("console.js.layers.subscriptions_hint"),
      actionsHtml: CUI.btn(tr("console.js.layers.reload"), { sm: true, attrs: { "data-layers-reload": "1" } }),
      bodyHtml: body,
      split: false
    });
  };

  Panel.prototype.suggestionsCardHtml = function () {
    var self = this;
    var filterBtns = SUGGESTION_STATUSES.map(function (st) {
      var label = st === "all" ? tr("console.js.layers.filter_all") : tr("console.js.layers.suggestion_status." + st);
      return CUI.btn(label, {
        sm: true,
        variant: self.suggStatus === st ? "accent" : "",
        attrs: { "data-sugg-filter": st, "aria-pressed": self.suggStatus === st ? "true" : "false" }
      });
    }).join("");
    var body = CUI.actions(filterBtns) +
      (this.archived ? "" : CUI.toggleRow({ id: "layers-sugg-subscribe", label: tr("console.js.layers.subscribe_on_accept"), checked: this.subscribeOnAccept }));

    if (!this.suggestions.length) {
      body += '<p class="hint" data-layers-sugg-empty>' + esc(tr("console.js.layers.suggestions_empty")) + "</p>";
    } else {
      var headers = [
        tr("console.js.layers.col_source_entity"),
        tr("console.js.layers.col_bridge_kind"),
        tr("console.js.layers.col_target_entity"),
        tr("console.js.layers.col_theme"),
        tr("console.js.layers.col_score"),
        tr("console.js.layers.col_status"),
        tr("console.js.layers.col_actions")
      ];
      var rows = this.suggestions.map(function (s) {
        var srcHtml = self.entityLinkHtml(self.sourceEntityHref(s.source_entity_id), s.source_entity_name, s.source_entity_type);
        var tgtHtml = self.entityLinkHtml(self.targetEntityHref(s.target_kb_number, s.target_entity_id), s.target_name, s.target_entity_type) +
          (s.target_kb_number ? '<div class="hint">' + kbLink(s.target_kb_number, s.target_kb_label || s.target_kb_number) + "</div>" : "") +
          (s.target_summary ? '<div class="hint">' + esc(s.target_summary) + "</div>" : "");
        var themeHtml = s.target_theme_number ? (CUI.pill(tr("console.js.layers.kind_theme"), "neutral") + " " + themeLink(s.target_theme_number, s.target_theme_label)) : (s.target_kb_number ? (CUI.pill(tr("console.js.layers.kind_kb"), "accent") + " " + kbLink(s.target_kb_number, s.target_kb_label || s.target_kb_number)) : esc(s.target_theme_label || "—"));
        var statusTone = s.status === "accepted" ? "ok" : (s.status === "dismissed" ? "neutral" : "warn");
        var actionHtml = "—";
        if (!self.archived && s.status === "pending") {
          actionHtml = CUI.actions(
            CUI.btn(tr("console.js.layers.accept_btn"), { sm: true, variant: "accent", attrs: { "data-sugg-accept": s.id } }) +
            CUI.btn(tr("console.js.layers.dismiss_btn"), { sm: true, attrs: { "data-sugg-dismiss": s.id } })
          );
        }
        return '<tr data-sugg-id="' + esc(s.id) + '">' +
          '<td data-label="' + esc(headers[0]) + '">' + srcHtml + "</td>" +
          '<td data-label="' + esc(headers[1]) + '">' + CUI.pill(tr("console.js.layers.bridge_kind." + s.proposed_bridge_kind), "neutral") + "</td>" +
          '<td data-label="' + esc(headers[2]) + '">' + tgtHtml + "</td>" +
          '<td data-label="' + esc(headers[3]) + '">' + themeHtml + "</td>" +
          '<td data-label="' + esc(headers[4]) + '">' + esc(Number(s.score || 0).toFixed(2)) + "</td>" +
          '<td data-label="' + esc(headers[5]) + '">' + CUI.pill(tr("console.js.layers.suggestion_status." + s.status), statusTone) + "</td>" +
          '<td data-label="' + esc(headers[6]) + '">' + actionHtml + "</td>" +
          "</tr>";
      }).join("");
      body += CUI.table({ headers: headers, bodyHtml: rows, ariaLabel: tr("console.js.layers.suggestions_title") });
    }

    return CUI.card({
      id: "layers-suggestions-card",
      icon: "spark",
      title: tr("console.js.layers.suggestions_title"),
      hint: tr("console.js.layers.suggestions_hint"),
      bodyHtml: body,
      split: false
    });
  };

  Panel.prototype.bridgesCardHtml = function () {
    var self = this;
    var kindOpts = '<option value="">' + esc(tr("console.js.layers.filter_all")) + "</option>" + BRIDGE_KINDS.map(function (k) {
      return '<option value="' + esc(k) + '"' + (self.bridgeKindFilter === k ? " selected" : "") + ">" + esc(tr("console.js.layers.bridge_kind." + k)) + "</option>";
    }).join("");
    var statusOpts = '<option value="">' + esc(tr("console.js.layers.filter_all")) + "</option>" + BRIDGE_STATUSES.map(function (st) {
      return '<option value="' + esc(st) + '"' + (self.bridgeStatusFilter === st ? " selected" : "") + ">" + esc(tr("console.js.layers.bridge_status." + st)) + "</option>";
    }).join("");

    var body = '<div class="console-form-grid">' +
      CUI.field({ id: "layers-bridge-filter-kind", label: tr("console.js.layers.filter_kind"), controlHtml: '<select id="layers-bridge-filter-kind" class="pref-select">' + kindOpts + "</select>" }) +
      CUI.field({ id: "layers-bridge-filter-status", label: tr("console.js.layers.filter_status"), controlHtml: '<select id="layers-bridge-filter-status" class="pref-select">' + statusOpts + "</select>" }) +
      "</div>";

    if (!this.bridges.length) {
      body += '<p class="hint" data-layers-bridges-empty>' + esc(tr("console.js.layers.bridges_empty")) + "</p>";
    } else {
      var headers = [
        tr("console.js.layers.col_source_entity"),
        tr("console.js.layers.col_bridge_kind"),
        tr("console.js.layers.col_target_entity"),
        tr("console.js.layers.col_theme"),
        tr("console.js.layers.col_origin"),
        tr("console.js.layers.col_status"),
        tr("console.js.layers.col_actions")
      ];
      var rows = this.bridges.map(function (b) {
        var srcHtml = self.entityLinkHtml(self.sourceEntityHref(b.source_entity_id), b.source_entity_name, b.source_entity_type);
        var targetKbRef = b.target_kb_number || b.canonical_kb_number;
        var targetKbLabel = b.target_kb_label || b.canonical_kb_label || targetKbRef;
        var tgtHtml = self.entityLinkHtml(self.targetEntityHref(targetKbRef, b.target_entity_id), b.target_name, b.target_entity_type) +
          (targetKbRef ? '<div class="hint">' + kbLink(targetKbRef, targetKbLabel) + "</div>" : "") +
          (b.rationale ? '<div class="hint">' + esc(b.rationale) + "</div>" : "");
        var themeHtml = b.target_theme_number ? (CUI.pill(tr("console.js.layers.kind_theme"), "neutral") + " " + themeLink(b.target_theme_number, b.target_theme_label)) : (targetKbRef ? (CUI.pill(tr("console.js.layers.kind_kb"), "accent") + " " + kbLink(targetKbRef, targetKbLabel)) : esc(b.target_theme_label || "—"));
        var statusTone = b.status === "active" ? "ok" : (b.status === "rejected" ? "danger" : "warn");
        var isVirtual = b.origin === "global_real_auto" || b.origin === "theme_inherited";
        var graphHref = self.sourceEntityHref(b.source_entity_id);
        var btns = graphHref ? '<a class="pref-btn pref-btn-sm" href="' + esc(graphHref) + '" target="_blank" rel="noopener noreferrer">' + esc(tr("console.js.layers.open_graph_25d")) + "</a>" : "";
        if (!self.archived) {
          if (b.status !== "rejected") {
            btns += CUI.btn(tr(isVirtual ? "console.js.layers.hide_auto_btn" : "console.js.layers.reject_btn"), { sm: true, attrs: { "data-bridge-reject": b.id } });
          }
          if (!isVirtual) {
            btns += CUI.btn(tr("console.js.layers.delete_btn"), { sm: true, variant: "danger", attrs: { "data-bridge-delete": b.id } });
          }
        }
        var actionHtml = btns ? CUI.actions(btns) : "—";
        return '<tr data-bridge-id="' + esc(b.id) + '">' +
          '<td data-label="' + esc(headers[0]) + '">' + srcHtml + "</td>" +
          '<td data-label="' + esc(headers[1]) + '">' + CUI.pill(tr("console.js.layers.bridge_kind." + b.bridge_kind), "accent") + "</td>" +
          '<td data-label="' + esc(headers[2]) + '">' + tgtHtml + "</td>" +
          '<td data-label="' + esc(headers[3]) + '">' + themeHtml + "</td>" +
          '<td data-label="' + esc(headers[4]) + '">' + CUI.pill(tr("console.js.layers.bridge_origin." + b.origin), "neutral") + "</td>" +
          '<td data-label="' + esc(headers[5]) + '">' + CUI.pill(tr("console.js.layers.bridge_status." + b.status), statusTone) + "</td>" +
          '<td data-label="' + esc(headers[6]) + '">' + actionHtml + "</td>" +
          "</tr>";
      }).join("");
      body += CUI.table({ headers: headers, bodyHtml: rows, ariaLabel: tr("console.js.layers.bridges_title") });
    }

    var themes = (this.layersData && this.layersData.available_themes) || [];
    var kbs = (this.layersData && this.layersData.available_kbs) || [];
    if (!this.archived) {
      var srcEnts = this.sourceEntities || [];
      if (srcEnts.length && !srcEnts.some(function (e) { return String(e.id) === String(self.manualForm.sourceEntityId); })) {
        this.manualForm.sourceEntityId = String(srcEnts[0].id);
      }
      var srcOpts = srcEnts.length
        ? srcEnts.map(function (e) { return '<option value="' + esc(e.id) + '"' + (String(self.manualForm.sourceEntityId) === String(e.id) ? " selected" : "") + ">" + esc(e.name) + " [" + esc(e.type) + "]</option>"; }).join("")
        : '<option value="">' + esc(tr("console.js.layers.manual_no_entities")) + "</option>";

      var manualKindTargetOpts = (kbs.length ? '<option value="kb"' + (self.manualForm.targetKind === "kb" ? " selected" : "") + ">" + esc(tr("console.js.layers.kind_kb")) + "</option>" : "") +
        (themes.length ? '<option value="theme"' + (self.manualForm.targetKind === "theme" ? " selected" : "") + ">" + esc(tr("console.js.layers.kind_theme")) + "</option>" : "");
      var thOpts = themes.length
        ? themes.map(function (t) { return '<option value="' + esc(t.theme_number) + '"' + (String(self.manualForm.targetThemeNumber) === String(t.theme_number) ? " selected" : "") + ">" + esc(t.label) + " (" + esc(tr("console.js.layers.worldview." + t.knowledge_type)) + ")</option>"; }).join("")
        : '<option value="">' + esc(tr("console.js.layers.manual_no_target_kb")) + "</option>";
      var kbOptsManual = kbs.length
        ? kbs.map(function (k) { return '<option value="' + esc(k.kb_number) + '"' + (String(self.manualForm.targetKbNumber) === String(k.kb_number) ? " selected" : "") + ">" + esc(k.label) + " (" + esc(tr("console.js.layers.worldview." + (k.knowledge_type === "fictional" ? "fictional" : "real"))) + ")</option>"; }).join("")
        : '<option value="">' + esc(tr("console.js.layers.manual_no_target_kb")) + "</option>";

      var targetKbInfo = this.resolvedManualTargetKb();
      var targetEnts = targetKbInfo.kbNumber ? (this.targetEntitiesByKb[targetKbInfo.kbNumber] || []) : [];
      if (targetEnts.length && !targetEnts.some(function (e) { return String(e.id) === String(self.manualForm.targetEntityId); })) {
        this.manualForm.targetEntityId = String(targetEnts[0].id);
      } else if (!targetEnts.length) {
        this.manualForm.targetEntityId = "";
      }
      var tgtOpts = targetEnts.length
        ? targetEnts.map(function (e) { return '<option value="' + esc(e.id) + '"' + (String(self.manualForm.targetEntityId) === String(e.id) ? " selected" : "") + ">" + esc(e.name) + " [" + esc(e.type) + "]</option>"; }).join("")
        : '<option value="">' + esc(tr(targetKbInfo.kbNumber ? "console.js.layers.manual_no_entities" : "console.js.layers.manual_no_target_kb")) + "</option>";

      var manualKindOpts = BRIDGE_KINDS.map(function (k) {
        return '<option value="' + esc(k) + '"' + (self.manualForm.bridgeKind === k ? " selected" : "") + ">" + esc(tr("console.js.layers.bridge_kind." + k)) + "</option>";
      }).join("");
      var resolvedHint = targetKbInfo.kbNumber
        ? tr("console.js.layers.manual_target_kb_resolved") + ": " + kbLink(targetKbInfo.kbNumber, targetKbInfo.label)
        : esc(tr("console.js.layers.manual_no_target_kb"));
      var manualTargetFieldHtml = self.manualForm.targetKind === "kb"
        ? CUI.field({
          id: "layers-manual-kb",
          label: tr("console.js.layers.manual_target_kb"),
          controlHtml: '<div class="console-select-link-row"><select id="layers-manual-kb" class="pref-select"' + (kbs.length ? "" : " disabled") + ">" + kbOptsManual + "</select>" + newTabLink("layers-manual-kb-open", this.manualForm.targetKbNumber ? kbHref(this.manualForm.targetKbNumber) : "", tr("console.js.layers.open_kb")) + "</div>"
        })
        : CUI.field({
          id: "layers-manual-theme",
          label: tr("console.js.layers.manual_target_theme"),
          controlHtml: '<div class="console-select-link-row"><select id="layers-manual-theme" class="pref-select"' + (themes.length ? "" : " disabled") + ">" + thOpts + "</select>" + newTabLink("layers-manual-theme-open", this.manualForm.targetThemeNumber ? themeHref(this.manualForm.targetThemeNumber) : "", tr("console.js.layers.open_theme")) + "</div>",
          hintHtml: '<span id="layers-manual-target-kb-info">' + resolvedHint + "</span>"
        });
      var hasTargetTarget = self.manualForm.targetKind === "kb" ? kbs.length > 0 : themes.length > 0;

      var shareThemeRow = self.scope === "shared"
        ? CUI.toggleRow({ id: "layers-manual-scope-theme", label: tr("console.js.layers.manual_share_theme"), checked: Boolean(self.manualForm.shareTheme) })
        : "";
      body += "<h3>" + esc(tr("console.js.layers.manual_form_title")) + "</h3>" +
        '<form id="layers-manual-bridge-form">' +
        '<div class="console-form-grid">' +
        CUI.field({ id: "layers-manual-source", label: tr("console.js.layers.manual_source_entity"), controlHtml: '<select id="layers-manual-source" class="pref-select"' + (srcEnts.length ? "" : " disabled") + ">" + srcOpts + "</select>" }) +
        (manualKindTargetOpts ? CUI.field({ id: "layers-manual-target-kind", label: tr("console.js.layers.manual_target_kind"), controlHtml: '<select id="layers-manual-target-kind" class="pref-select">' + manualKindTargetOpts + "</select>" }) : "") +
        manualTargetFieldHtml +
        CUI.field({ id: "layers-manual-target", label: tr("console.js.layers.manual_target_entity"), controlHtml: '<select id="layers-manual-target" class="pref-select"' + (targetEnts.length ? "" : " disabled") + ">" + tgtOpts + "</select>" }) +
        CUI.field({ id: "layers-manual-kind", label: tr("console.js.layers.manual_bridge_kind"), controlHtml: '<select id="layers-manual-kind" class="pref-select">' + manualKindOpts + "</select>" }) +
        CUI.field({ id: "layers-manual-rationale", label: tr("console.js.layers.manual_rationale"), controlHtml: '<input id="layers-manual-rationale" class="pref-input" maxlength="500" value="' + esc(this.manualForm.rationale) + '" placeholder="' + esc(tr("console.js.layers.manual_rationale_placeholder")) + '"/>' }) +
        "</div>" +
        shareThemeRow +
        CUI.actions(CUI.btn(tr("console.js.layers.manual_submit"), { type: "submit", variant: "accent", id: "layers-manual-submit", icon: "plus", disabled: !(srcEnts.length && hasTargetTarget && targetEnts.length) }) + CUI.result("layers-manual-result")) +
        "</form>";
    }

    return CUI.card({
      id: "layers-bridges-card",
      icon: "link",
      title: tr("console.js.layers.bridges_title"),
      hint: tr("console.js.layers.bridges_hint"),
      bodyHtml: body,
      split: false
    });
  };

  Panel.prototype.render = function () {
    this.host.hidden = false;
    this.host.innerHTML = this.subscriptionsCardHtml() + this.suggestionsCardHtml() + this.bridgesCardHtml();
    if (ui() && typeof ui().enhance === "function") ui().enhance(this.host);
    this.bind();
  };

  Panel.prototype.bind = function () {
    var self = this;
    var host = this.host;
    var themes = (this.layersData && this.layersData.available_themes) || [];
    var byTheme = {};
    themes.forEach(function (t) { byTheme[String(t.theme_number)] = t; });

    var reloadBtn = host.querySelector("[data-layers-reload]");
    if (reloadBtn) reloadBtn.addEventListener("click", function () { self.loadAll(); });

    host.querySelectorAll("[data-layer-pref]").forEach(function (sel) {
      sel.addEventListener("change", function () {
        var themeNum = sel.getAttribute("data-layer-pref");
        var openEl = host.querySelector('[data-layer-pref-open="' + themeNum + '"]');
        var chosen = sel.value || "";
        if (openEl) {
          var targetKb = chosen || openEl.getAttribute("data-default-kb") || "";
          openEl.hidden = !targetKb;
          if (targetKb) openEl.setAttribute("href", kbHref(targetKb));
        }
        sel.disabled = true;
        request("PATCH", self.baseUrl() + "/layers/" + encodeURIComponent(themeNum), { preferred_kb_number: chosen || null }).then(function (r) {
          sel.disabled = false;
          if (!r.ok) { toast(errorText(r), "danger"); self.loadAll(); return; }
          toast(tr("console.js.layers.saved"), "ok");
          self.targetEntitiesByKb = {};
          self.loadAll();
        });
      });
    });

    host.querySelectorAll("[data-layer-auto]").forEach(function (sw) {
      sw.addEventListener("change", function () {
        var themeNum = sw.getAttribute("data-layer-auto");
        var next = Boolean(sw.checked);
        sw.disabled = true;
        request("PATCH", self.baseUrl() + "/layers/" + encodeURIComponent(themeNum), { auto_ground_ingest: next }).then(function (r) {
          sw.disabled = false;
          if (!r.ok) { sw.checked = !next; toast(errorText(r), "danger"); return; }
          toast(tr("console.js.layers.saved"), "ok");
          self.loadAll();
        });
      });
    });

    host.querySelectorAll("[data-layer-unsubscribe]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var themeNum = btn.getAttribute("data-layer-unsubscribe");
        var themeLabel = btn.getAttribute("data-layer-theme-label") || themeNum;
        ui().openDialog({
          title: tr("console.js.layers.unsubscribe_title"),
          icon: "warning",
          danger: true,
          submitLabel: tr("console.js.layers.unsubscribe_btn"),
          bodyHtml: "<p>" + esc(tr("console.js.layers.unsubscribe_body", { theme: themeLabel })) + "</p>" +
            '<div class="console-radio-list">' +
            '<label class="console-radio-opt"><input type="radio" name="layers-unsub-mode" value="stale" checked/><span>' + esc(tr("console.js.layers.unsubscribe_stale")) + "</span></label>" +
            '<label class="console-radio-opt"><input type="radio" name="layers-unsub-mode" value="purge"/><span>' + esc(tr("console.js.layers.unsubscribe_purge")) + "</span></label>" +
            "</div>",
          onSubmit: function (_dlg, bodyEl) {
            var picked = bodyEl.querySelector('input[name="layers-unsub-mode"]:checked');
            var purge = picked && picked.value === "purge";
            return request("DELETE", self.baseUrl() + "/layers/" + encodeURIComponent(themeNum) + "?purge_bridges=" + (purge ? "true" : "false")).then(function (r) {
              if (!r.ok) { toast(errorText(r), "danger"); return false; }
              toast(tr("console.js.layers.unsubscribed_done"), "ok");
              self.loadAll();
              return true;
            });
          }
        });
      });
    });

    var subKindSel = host.querySelector("#layers-sub-kind");
    var subKbSel = host.querySelector("#layers-sub-kb");
    var subKbOpen = host.querySelector("#layers-sub-kb-open");
    var subThemeSel = host.querySelector("#layers-sub-theme");
    var subPrefSel = host.querySelector("#layers-sub-pref");
    var subThemeOpen = host.querySelector("#layers-sub-theme-open");
    var subPrefOpen = host.querySelector("#layers-sub-pref-open");
    if (subKindSel) {
      subKindSel.addEventListener("change", function () {
        self.subTargetKind = subKindSel.value === "kb" ? "kb" : "theme";
        self.render();
      });
    }
    if (subKbSel && subKbOpen) {
      subKbSel.addEventListener("change", function () {
        subKbOpen.hidden = !subKbSel.value;
        if (subKbSel.value) subKbOpen.setAttribute("href", kbHref(subKbSel.value));
      });
    }
    function syncSubSelectLinks() {
      if (!subThemeSel || !subPrefSel) return;
      var th = byTheme[String(subThemeSel.value)] || null;
      if (subThemeOpen) {
        subThemeOpen.hidden = !th;
        if (th) subThemeOpen.setAttribute("href", themeHref(th.theme_number));
      }
      var kbTarget = subPrefSel.value || (th && th.canonical_kb_number) || "";
      if (subPrefOpen) {
        subPrefOpen.hidden = !kbTarget;
        if (kbTarget) subPrefOpen.setAttribute("href", kbHref(kbTarget));
      }
    }
    if (subThemeSel && subPrefSel) {
      subThemeSel.addEventListener("change", function () {
        var th = byTheme[String(subThemeSel.value)] || {};
        var cands = th.candidate_kbs || [];
        subPrefSel.innerHTML = '<option value="">' + esc(tr("console.js.layers.preferred_kb_auto")) + "</option>" + cands.map(function (c) {
          return '<option value="' + esc(c.kb_number) + '">' + esc(c.label) + "</option>";
        }).join("");
        syncSubSelectLinks();
      });
      subPrefSel.addEventListener("change", syncSubSelectLinks);
      syncSubSelectLinks();
    }

    var subForm = host.querySelector("#layers-subscribe-form");
    if (subForm) {
      subForm.addEventListener("submit", function (ev) {
        ev.preventDefault();
        var out = host.querySelector("#layers-sub-result");
        var btn = host.querySelector("#layers-sub-submit");
        var autoEl = host.querySelector("#layers-sub-auto");
        var payload = { mode: "active", auto_ground_ingest: autoEl ? Boolean(autoEl.checked) : true };
        if (self.subTargetKind === "kb") {
          var targetKbNumber = subKbSel ? subKbSel.value : "";
          if (!targetKbNumber) return;
          payload.target_kb_number = targetKbNumber;
        } else {
          var targetThemeNumber = subThemeSel ? subThemeSel.value : "";
          if (!targetThemeNumber) return;
          payload.target_theme_number = targetThemeNumber;
          payload.preferred_kb_number = subPrefSel && subPrefSel.value ? subPrefSel.value : null;
        }
        if (btn) btn.disabled = true;
        setResult(out, "busy", tr("console.js.common.saving"));
        request("POST", self.baseUrl() + "/layers", payload).then(function (r) {
          if (btn) btn.disabled = false;
          if (!r.ok) {
            var msg = errorText(r);
            setResult(out, "error", msg);
            toast(msg, "danger");
            return;
          }
          toast(tr("console.js.layers.subscribed_done"), "ok");
          self.loadAll();
        });
      });
    }

    host.querySelectorAll("[data-sugg-filter]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        self.suggStatus = btn.getAttribute("data-sugg-filter") || "pending";
        self.loadSuggestions();
      });
    });

    var subOnAccept = host.querySelector("#layers-sugg-subscribe");
    if (subOnAccept) {
      subOnAccept.addEventListener("change", function () {
        self.subscribeOnAccept = Boolean(subOnAccept.checked);
      });
    }

    host.querySelectorAll("[data-sugg-accept]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var id = btn.getAttribute("data-sugg-accept");
        btn.disabled = true;
        request("POST", self.baseUrl() + "/bridge-suggestions/" + encodeURIComponent(id) + "/accept", { subscribe: self.subscribeOnAccept }).then(function (r) {
          if (!r.ok) { btn.disabled = false; toast(errorText(r), "danger"); return; }
          toast(tr("console.js.layers.suggestion_accepted"), "ok");
          self.loadAll();
        });
      });
    });

    host.querySelectorAll("[data-sugg-dismiss]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var id = btn.getAttribute("data-sugg-dismiss");
        btn.disabled = true;
        request("POST", self.baseUrl() + "/bridge-suggestions/" + encodeURIComponent(id) + "/dismiss").then(function (r) {
          if (!r.ok) { btn.disabled = false; toast(errorText(r), "danger"); return; }
          toast(tr("console.js.layers.suggestion_dismissed"), "ok");
          self.loadAll();
        });
      });
    });

    var filterKind = host.querySelector("#layers-bridge-filter-kind");
    if (filterKind) {
      filterKind.addEventListener("change", function () {
        self.bridgeKindFilter = filterKind.value || "";
        self.loadBridges();
      });
    }
    var filterStatus = host.querySelector("#layers-bridge-filter-status");
    if (filterStatus) {
      filterStatus.addEventListener("change", function () {
        self.bridgeStatusFilter = filterStatus.value || "";
        self.loadBridges();
      });
    }

    host.querySelectorAll("[data-bridge-reject]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var id = btn.getAttribute("data-bridge-reject");
        btn.disabled = true;
        request("DELETE", self.baseUrl() + "/bridges/" + encodeURIComponent(id) + "?reject=true").then(function (r) {
          if (!r.ok) { btn.disabled = false; toast(errorText(r), "danger"); return; }
          toast(tr("console.js.layers.bridge_rejected"), "ok");
          self.loadBridges();
        });
      });
    });

    host.querySelectorAll("[data-bridge-delete]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var id = btn.getAttribute("data-bridge-delete");
        btn.disabled = true;
        request("DELETE", self.baseUrl() + "/bridges/" + encodeURIComponent(id)).then(function (r) {
          if (!r.ok) { btn.disabled = false; toast(errorText(r), "danger"); return; }
          toast(tr("console.js.layers.bridge_deleted"), "ok");
          self.loadBridges();
        });
      });
    });

    var manSrc = host.querySelector("#layers-manual-source");
    var manTargetKind = host.querySelector("#layers-manual-target-kind");
    var manTheme = host.querySelector("#layers-manual-theme");
    var manKb = host.querySelector("#layers-manual-kb");
    var manTarget = host.querySelector("#layers-manual-target");
    var manKind = host.querySelector("#layers-manual-kind");
    var manRationale = host.querySelector("#layers-manual-rationale");
    var manScopeTheme = host.querySelector("#layers-manual-scope-theme");
    if (manSrc) manSrc.addEventListener("change", function () { self.manualForm.sourceEntityId = manSrc.value; });
    if (manTarget) manTarget.addEventListener("change", function () { self.manualForm.targetEntityId = manTarget.value; });
    if (manKind) manKind.addEventListener("change", function () { self.manualForm.bridgeKind = manKind.value; });
    if (manRationale) manRationale.addEventListener("input", function () { self.manualForm.rationale = manRationale.value; });
    if (manScopeTheme) manScopeTheme.addEventListener("change", function () { self.manualForm.shareTheme = Boolean(manScopeTheme.checked); });
    if (manTargetKind) {
      manTargetKind.addEventListener("change", function () {
        self.manualForm.targetKind = manTargetKind.value === "kb" ? "kb" : "theme";
        self.manualForm.targetEntityId = "";
        self.loadTargetEntitiesForSelectedTheme().then(function () { self.render(); });
      });
    }
    if (manTheme) {
      manTheme.addEventListener("change", function () {
        self.manualForm.targetThemeNumber = manTheme.value;
        self.manualForm.targetEntityId = "";
        self.loadTargetEntitiesForSelectedTheme().then(function () { self.render(); });
      });
    }
    if (manKb) {
      manKb.addEventListener("change", function () {
        self.manualForm.targetKbNumber = manKb.value;
        self.manualForm.targetEntityId = "";
        self.loadTargetEntitiesForSelectedTheme().then(function () { self.render(); });
      });
    }

    var manForm = host.querySelector("#layers-manual-bridge-form");
    if (manForm) {
      manForm.addEventListener("submit", function (ev) {
        ev.preventDefault();
        var out = host.querySelector("#layers-manual-result");
        var btn = host.querySelector("#layers-manual-submit");
        var payload = {
          source_entity_id: manSrc ? manSrc.value : "",
          target_entity_id: manTarget ? manTarget.value : "",
          bridge_kind: manKind ? manKind.value : "about_work",
          scope: (self.scope === "shared" && self.manualForm.shareTheme) ? "theme" : "kb",
          rationale: manRationale ? manRationale.value.trim() : ""
        };
        if (self.manualForm.targetKind === "kb") {
          payload.target_kb_number = manKb ? manKb.value : "";
          if (!payload.source_entity_id || !payload.target_kb_number || !payload.target_entity_id) return;
        } else {
          payload.target_theme_number = manTheme ? manTheme.value : "";
          if (!payload.source_entity_id || !payload.target_theme_number || !payload.target_entity_id) return;
        }
        if (btn) btn.disabled = true;
        setResult(out, "busy", tr("console.js.common.saving"));
        request("POST", self.baseUrl() + "/bridges", payload).then(function (r) {
          if (btn) btn.disabled = false;
          if (!r.ok) {
            var msg = errorText(r);
            setResult(out, "error", msg);
            toast(msg, "danger");
            return;
          }
          self.manualForm.rationale = "";
          toast(tr("console.js.layers.manual_created"), "ok");
          self.loadAll();
        });
      });
    }
  };

  function boot() {
    var hosts = document.querySelectorAll('[data-console-host="layers-bridges"]');
    if (!hosts.length) return;
    Array.prototype.forEach.call(hosts, function (host) {
      var panel = new Panel(host);
      if (panel.scope === "shared") {
        document.addEventListener("claire:layers-kb", function (ev) {
          var detail = (ev && ev.detail) || {};
          panel.setKb(detail.kb, detail.archived);
        });
      }
      if (panel.kb) panel.loadAll();
      else panel.hide();
    });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})(window);

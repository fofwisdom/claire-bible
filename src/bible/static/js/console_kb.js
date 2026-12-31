/* Console pages /settings/kb and /syndication?stage=contribute&tab=kb_manage (SHARED_KNOWLEDGE_BASES_AND_THEMES_DESIGN.md Section 10.3). Each request goes to a route of docs/implementation/API_HTTP_CONTRACT.md. */
(function (root) {
  "use strict";

  function ui() { return root.ClaireUi; }
  function dlgs() { return root.ClaireKbDialogs; }
  function t(key, params) { return ui().t(key, params); }
  function esc(v) { return ui().esc(v); }
  function fail(res) { ui().toast(ui().errorText(res), "danger"); }
  function kbUrl(number, route) { return "/kb/" + encodeURIComponent(number) + "/" + (route || ""); }
  function kbApiUrl(number, key, params, query) {
    var base = "/kb/" + encodeURIComponent(number);
    if (root.ClaireApi && typeof root.ClaireApi.url === "function") {
      return root.ClaireApi.url(key, params, query, { kbBase: base });
    }
    var fallbacks = {
      "kb.webhooks": "/webhooks",
      "kb.webhook": "/webhooks/{webhook_id}",
      "kb.webhookRotateSecret": "/webhooks/{webhook_id}/rotate-secret",
      "kb.webhookDeliveries": "/webhooks/{webhook_id}/deliveries"
    };
    var tpl = fallbacks[key] || "";
    var p = params || {};
    var out = base + tpl.replace(/\{([a-zA-Z0-9_]+)\}/g, function (_, name) {
      return encodeURIComponent(String(p[name] != null ? p[name] : ""));
    });
    if (query) {
      var sp = new URLSearchParams();
      Object.keys(query).forEach(function (qKey) {
        if (query[qKey] != null) sp.append(qKey, String(query[qKey]));
      });
      var qs = sp.toString();
      if (qs) out += "?" + qs;
    }
    return out;
  }
  function docReadHref(baseHref, docId) {
    var base = String(baseHref || "/");
    if (base.charAt(base.length - 1) !== "/") base += "/";
    return docId ? base + "documents" : base;
  }
  function roleLabel(role) { return role ? t("kb.role." + role) : "—"; }
  function levelTag(level) { return '<span class="claire-tag ' + (level === "good" ? "ok" : (level === "limited" ? "warn" : "danger")) + '">' + esc(t("kb.level." + level)) + "</span>"; }
  function percent(value) { return value == null ? "—" : Math.round(Number(value) * 100) + "%"; }
  function stateTag(state) { return '<span class="claire-tag ' + (state === "visible" || state === "accepted" ? "ok" : (state === "rejected" || state === "removed" || state === "failed" ? "danger" : "warn")) + '">' + esc(dlgs().stateLabel(state)) + "</span>"; }
  // The reason of a decision or of a log entry: the catalog text of a reason code, else the text as it is.
  function reasonText(reason) {
    var code = String(reason || "");
    if (!code) return "";
    var key = "kb.reason." + code;
    var text = t(key);
    if (text !== key) return text;
    // A log entry of a member who left has the role name as its reason.
    var roleKey = "kb.role." + code;
    var roleText = t(roleKey);
    return roleText === roleKey ? code : roleText;
  }
  // A shared knowledge base of another server (federation design Section 12): its label with a link to its page on that server, and the tag of the server.
  function remoteKbHtml(label, url, server) {
    var name = /^https?:\/\//.test(String(url || "")) ? '<a href="' + esc(url) + '" target="_blank" rel="noopener noreferrer">' + esc(label) + "</a>" : esc(label);
    return name + ' <span class="claire-tag">' + esc(t("console.js.kb.curate_remote_tag", { server: server })) + "</span>";
  }
  // The tab that the query (?tab=<id>) or URL hash (#layers) names, when it is one of the tabs of the page.
  function tabFromQuery(tabs, first) {
    var wanted = "";
    try { wanted = new URLSearchParams(root.location.search).get("tab") || ""; } catch (_) { wanted = ""; }
    if (!wanted && root.location.hash) wanted = String(root.location.hash).replace(/^#/, "");
    return tabs.indexOf(wanted) !== -1 ? wanted : first;
  }
  function dateText(seconds) { return seconds ? window.ClaireTime.dateTime(Number(seconds)) : "—"; }
  // The state of a grant of the role collaborator across servers: active, ended (the end time is past), or revoked.
  function grantStateTag(state) { return '<span class="claire-tag ' + (state === "active" ? "ok" : (state === "revoked" ? "danger" : "warn")) + '">' + esc(t("console.js.kb.grant_state." + state)) + "</span>"; }
  // The contributor withdraws a contribution while it is not approved and not closed (design Section 9.4; DELETE /kb/{number}/contributions/{contribution}).
  function canWithdraw(c) { return !!c && !c.approved && c.state !== "rejected" && c.state !== "removed"; }

  // The alias correction panel (console_alias_correction.js, ALIAS_CORRECTION_DESIGN.md Sections 11.1 and 11.4) and the document merge panel (console_document_merge.js, DOCUMENT_MERGE_AND_SPLIT_DESIGN.md Section 11) each show in one tab only. The server renders their hosts in hidden parks ([data-ac-park], [data-dm-park]). Each draw of the tabs moves those nodes into their tab slots; before a new draw they go back to the park.
  var ALIAS_PERSONAL = "settings-kb-alias-host";
  var ALIAS_SHARED = "settings-kb-manage-alias-host";
  var DM_PERSONAL = "settings-kb-doc-merge-host";
  var DM_SHARED = "settings-kb-manage-doc-merge-host";
  var LAYERS_PERSONAL = "settings-kb-layers-host";
  var LAYERS_SHARED = "settings-kb-manage-layers-host";
  function aliasSlot(hostId) { return '<div data-ac-slot="' + esc(hostId) + '"></div>'; }
  function parkAliasPanel(hostId) {
    var panel = document.getElementById(hostId);
    var park = document.querySelector('[data-ac-park="' + hostId + '"]');
    if (panel && park && panel.parentNode !== park) park.appendChild(panel);
  }
  function placeAliasPanel(scope, hostId) {
    var panel = document.getElementById(hostId);
    var slot = scope.querySelector('[data-ac-slot="' + hostId + '"]');
    if (panel && slot) slot.appendChild(panel);
  }
  function dmSlot(hostId) { return '<div data-dm-slot="' + esc(hostId) + '"></div>'; }
  function parkDmPanel(hostId) {
    var panel = document.getElementById(hostId);
    var park = document.querySelector('[data-dm-park="' + hostId + '"]');
    if (panel && park && panel.parentNode !== park) park.appendChild(panel);
  }
  function placeDmPanel(scope, hostId) {
    var panel = document.getElementById(hostId);
    var slot = scope.querySelector('[data-dm-slot="' + hostId + '"]');
    if (panel && slot) slot.appendChild(panel);
  }
  function layersSlot(hostId) { return '<div data-layers-slot="' + esc(hostId) + '"></div>'; }
  function parkLayersPanel(hostId) {
    var panel = document.getElementById(hostId);
    var park = document.querySelector('[data-layers-park="' + hostId + '"]');
    if (panel && park && panel.parentNode !== park) park.appendChild(panel);
  }
  function placeLayersPanel(scope, hostId) {
    var panel = document.getElementById(hostId);
    var slot = scope.querySelector('[data-layers-slot="' + hostId + '"]');
    if (panel && slot) slot.appendChild(panel);
  }
  function syncHashTab(host, tabsId, validTabs) {
    var hashTab = root.location.hash ? String(root.location.hash).replace(/^#/, "") : "";
    if (!hashTab || validTabs.indexOf(hashTab) === -1) return;
    var btn = host.querySelector("#" + tabsId + ' [role="tab"][data-tab="' + hashTab + '"]');
    if (btn && btn.getAttribute("aria-selected") !== "true") btn.click();
  }

  function seedPickerLabels() {
    return {
      empty: t("kb.dlg.seed_picker_empty"),
      freeTextBlocked: t("kb.dlg.seed_picker_free_text_blocked"),
      maxReached: t("kb.dlg.seed_picker_max_reached"),
      remove: function (item) { return t("kb.dlg.seed_picker_remove", { name: (item && item.name) || "" }); },
      countFormat: function (count, max) { return t("kb.dlg.seed_picker_count", { count: count, max: max }); }
    };
  }

  function renderSettingsKb(host, bs) {
    // ?tab=<id> or #layers selects the initial tab (docs/design/PWA_NOTIFICATION_DESIGN.md PN4 rule 5).
    var personalTabs = ["personal", "subs", "rule", "rep", "mem", "layers"];
    var activeTab = tabFromQuery(personalTabs, "personal");
    var hashBound = false;
    var account = (bs && bs.account) || {};
    // The path of the personal knowledge base of the account: "/@user/" in both server modes (KNOWLEDGE_FEDERATION_DESIGN.md Section 15 rule 2); "/" only for an account without a USERNAME.
    var homeHref = account.username ? "/@" + encodeURIComponent(account.username) + "/" : "/";
    var state = { personal: null, joined: [], memberships: [], subs: [], rule: null, matches: { edges: [], matched_kbs: [], candidates: [] }, serverSwitch: false, rep: null, mutual: [], autos: [], mine: [], blocks: [], themes: [], grants: [], selectedFilter: null, excludedKbs: {}, ruleActive: false, draftIncludeUploads: false, draftSeeds: [] };
    var ruleSeedPicker = null;
    var candDisclosureCtrl = null;
    var histDisclosureCtrl = null;
    var blocksDisclosureCtrl = null;
    var dryRunSeq = 0;

    function loadAll() {
      return Promise.all([
        // GET /kb: each shared knowledge base has "role" and "membership_state" of the requester. A join request ("pending") and a ban ("banned") have no role, thus the list is not "?joined=true".
        ui().request("/kb"),
        ui().request("/submissions"),
        ui().request("/api/auto-rule"),
        ui().request("/api/reputation"),
        ui().request("/api/mutual-collaborations"),
        ui().request("/api/contributions?origin=auto"),
        ui().request("/api/contributions"),
        ui().request("/themes"),
        // GET /api/contribution-blocks: the identifiers of the documents with the flag "never contribute". The list of GET /documents has pages, thus it is not the source of this list.
        ui().request("/api/contribution-blocks"),
        // GET /api/kb/remote-grants: the grants of the role collaborator that the account got from shared knowledge bases of other servers (federation design Section 12.2).
        ui().request("/api/kb/remote-grants")
      ]).then(function (all) {
        var data = function (i) { return (all[i].ok && all[i].data) || {}; };
        var autoData = data(2);
        state.personal = data(0).personal_kb || null;
        state.memberships = (data(0).knowledge_bases || []).filter(function (k) { return !!k.membership_state; });
        state.joined = state.memberships.filter(function (k) { return k.membership_state === "active"; });
        state.subs = data(1).submissions || [];
        state.rule = autoData.rule || null;
        state.matches = autoData.matches || { edges: [], matched_kbs: [], candidates: [] };
        state.serverSwitch = !!autoData.server_switch;
        state.ruleActive = !!(state.rule && state.rule.state === "active");
        state.draftIncludeUploads = !!(state.rule && state.rule.include_uploads);
        state.draftSeeds = Array.isArray(state.rule && state.rule.seed_entities) ? state.rule.seed_entities.slice() : [];
        state.excludedKbs = {};
        ((state.rule && state.rule.excluded_kbs) || []).forEach(function (k) {
          var num = typeof k === "object" && k ? k.number : k;
          if (num != null && String(num) !== "") state.excludedKbs[String(num)] = true;
        });
        state.selectedFilter = null;
        state.rep = all[3].ok ? all[3].data : null;
        state.mutual = data(4).mutual_collaborations || [];
        state.autos = data(5).contributions || [];
        state.mine = data(6).contributions || [];
        state.themes = (data(7).themes || []).filter(function (th) { return th.state === "active"; });
        state.blocks = data(8).documents || [];
        state.grants = data(9).grants || [];
        draw(all[0].ok ? null : all[0]);
      });
    }

    // An automatic contribution to a shared knowledge base of another server (GET /api/contributions, federation design Section 12.3) has "remote_target": the server decides it, and this server has no number for it.
    function kbLink(c) {
      if (c.remote_target) return remoteKbHtml(c.label || c.remote_target.actor, c.remote_target.url, c.remote_target.server);
      return c.knowledge_base ? '<a href="' + esc(kbUrl(c.knowledge_base)) + '">' + esc(c.label || c.knowledge_base) + "</a>" : "—";
    }
    // The reason of a decision: a reason code of the reviewers, or (for a target on another server) the reason that it was skipped or rejected; then the delivery state of an offer that is not delivered.
    function contribReason(c) {
      var h = c.reason ? " " + esc(c.remote_target ? ui().errorText({ error: c.reason }) : reasonText(c.reason)) : "";
      var delivery = c.remote_target && c.remote_target.delivery && c.remote_target.delivery !== "delivered" ? c.remote_target.delivery : null;
      return h + (delivery ? ' <span class="claire-hint">' + esc(t("console.js.kb.subs_delivery." + delivery)) + "</span>" : "");
    }
    function withdrawBtn(kb, contribution) { return '<button type="button" class="pref-btn pref-btn-sm claire-btn claire-btn-sm" data-withdraw-kb="' + esc(kb) + '" data-withdraw-c="' + esc(contribution) + '">' + esc(t("console.js.kb.withdraw_btn")) + "</button>"; }

    function buildPersonalTab(loadError) {
      var pkb = state.personal;
      var stats = (pkb && pkb.stats) || {};
      var reviewed = state.joined.filter(function (k) { return k.role === "moderator" || k.role === "collaborator"; });
      var h = "";
      if (loadError) h += '<div class="claire-note warn"><span>' + esc(ui().errorText(loadError)) + "</span></div>";
      h += '<section class="console-subcard claire-card"><div class="console-card-head claire-card-head"><h2>' + ui().icon("folder") + " " + esc(t("console.js.kb.personal_card")) + "</h2>" +
        '<a class="pref-btn pref-btn-sm claire-btn claire-btn-sm" href="' + esc(homeHref) + '">' + esc(t("console.js.kb.open_workspace")) + "</a></div>";
      if (pkb) {
        h += '<div class="pref-row"><div class="pref-row-label"><strong>' + esc(pkb.label) + ' <span class="claire-tag">' + esc(pkb.number) + "</span></strong>" +
          "<span>" + esc(t("kb.dlg.col_docs")) + ": " + esc(stats.documents || 0) + " · " + esc(t("kb.dlg.col_entities")) + ": " + esc(stats.entities || 0) + "</span></div></div>";
        h += '<div class="pref-row"><div class="pref-row-label"><label for="kb-personal-public"><strong>' + esc(t("console.js.kb.public_toggle")) + "</strong></label><span>" + esc(t("console.js.kb.public_hint")) + "</span></div>" +
          '<input id="kb-personal-public" type="checkbox" switch data-personal-public' + (pkb.is_public ? " checked" : "") + "/></div>";
        // The worldview judgement of all documents that are not judged (KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md Section 14). Only the owner starts it, because each document is one call to the provider of the server.
        h += '<div class="pref-row"><div class="pref-row-label"><strong>' + esc(t("worldview.judge.all_title")) + "</strong><span>" + esc(t("worldview.judge.all_desc")) + " " + esc(t("worldview.judge.tokens_note")) + '</span><span class="claire-hint" id="kb-judge-all-msg"></span></div>' +
          '<button type="button" class="pref-btn pref-btn-sm claire-btn claire-btn-sm" id="kb-judge-all-btn">' + esc(t("worldview.judge.all_button")) + "</button></div>";
      } else {
        h += '<p class="hint claire-hint">' + esc(t("kb.ui.empty_list")) + "</p>";
      }
      h += "</section>";
      h += '<section class="console-subcard claire-card"><div class="console-card-head claire-card-head"><h2>' + ui().icon("users") + " " + esc(t("console.js.kb.moderated_card")) + "</h2>" +
        '<div class="console-actions claire-actions"><a class="pref-btn pref-btn-sm claire-btn claire-btn-sm" href="/themes">' + esc(t("kb.pub.nav_themes")) + "</a>" +
        '<button type="button" class="pref-btn pref-btn-accent pref-btn-sm claire-btn pri claire-btn-sm" id="kb-create-btn">' + ui().icon("plus") + " " + esc(t("kb.dlg.create_title")) + "</button></div></div>";
      h += ui().renderTable({
        caption: t("console.js.kb.moderated_card"),
        columns: [
          { label: t("kb.dlg.col_kb"), render: function (r) { return '<a href="' + esc(kbUrl(r.number)) + '"><strong>' + esc(r.label) + "</strong></a> " + dlgs().knowledgeTypeTag(r.knowledge_type) + (r.state === "archived" ? " " + stateTag("archived") : ""); } },
          { label: t("kb.pub.col_role"), render: function (r) { return '<span class="claire-tag ok">' + esc(roleLabel(r.role)) + "</span>"; } },
          { label: t("kb.dlg.col_docs"), render: function (r) { return esc((r.stats && r.stats.documents) || 0); } },
          { label: t("kb.pub.col_actions"), actions: true, render: function (r) { return '<a class="pref-btn pref-btn-sm claire-btn claire-btn-sm" href="/syndication?stage=contribute&amp;tab=kb_manage&amp;kb=' + esc(r.number) + '">' + esc(t("kb.pub.kb_review_manage")) + "</a>"; } }
        ],
        rows: reviewed
      });
      h += "</section>";
      return h;
    }

    function buildPersonalTabWithAlias(loadError) { return buildPersonalTab(loadError) + aliasSlot(ALIAS_PERSONAL) + dmSlot(DM_PERSONAL); }

    function buildSubsTab() {
      var rows = [];
      state.subs.forEach(function (sub) {
        (sub.items || []).forEach(function (item) {
          var theme = item.code === "no_theme" ? t("kb.dlg.result_no_theme") : (item.theme_label || item.theme || "—");
          if (!(item.targets || []).length) rows.push({ doc: item.title || item.document, theme: theme, routed: item.routed_by, score: item.score });
          (item.targets || []).forEach(function (target) {
            // A target on another server (federation design Section 12.1): the state is the decision of that server; it has no contribution of this server, so it has no withdrawal.
            rows.push({ doc: item.title || item.document, theme: theme, routed: item.routed_by, score: item.score, kb: target.knowledge_base, kbLabel: target.label || target.knowledge_base || target.actor, state: target.state, reason: target.reason, approved: !!target.approved, contribution: target.contribution, remote: target.remote ? target : null });
          });
        });
      });
      var h = '<section class="console-subcard claire-card"><div class="console-card-head claire-card-head"><h2>' + ui().icon("merge") + " " + esc(t("console.js.kb.subs_card")) + "</h2>" +
        '<button type="button" class="pref-btn pref-btn-accent pref-btn-sm claire-btn pri claire-btn-sm" id="kb-submit-btn">' + esc(t("kb.dlg.contrib_title")) + "</button></div>";
      h += ui().renderTable({
        caption: t("console.js.kb.subs_card"),
        columns: [
          { label: t("kb.dlg.col_document"), render: function (r) { return "<strong>" + esc(r.doc) + "</strong>"; } },
          { label: t("kb.dlg.col_theme"), render: function (r) { return esc(r.theme) + (r.routed ? ' <span class="claire-hint">' + esc(t("kb.routed." + r.routed)) + (r.score != null ? " " + esc(Number(r.score).toFixed(2)) : "") + "</span>" : ""); } },
          { label: t("kb.dlg.col_kb"), render: function (r) {
            if (r.remote) return remoteKbHtml(r.kbLabel, r.remote.url, r.remote.server) + (r.remote.with_grant ? ' <span class="claire-tag ok">' + esc(t("console.js.kb.subs_with_grant")) + "</span>" : "");
            return r.kb ? '<a href="' + esc(kbUrl(r.kb)) + '">' + esc(r.kbLabel) + "</a>" : "—";
          } },
          { label: t("kb.dlg.col_state"), render: function (r) {
            if (!r.state) return "—";
            var delivery = r.remote && r.remote.delivery && r.remote.delivery !== "delivered" ? ' <span class="claire-hint">' + esc(t("console.js.kb.subs_delivery." + r.remote.delivery)) + "</span>" : "";
            return stateTag(r.state) + (r.reason ? " " + esc(ui().errorText({ error: r.reason })) : "") + delivery;
          } },
          { label: t("kb.pub.col_actions"), actions: true, render: function (r) { return r.contribution && canWithdraw(r) ? withdrawBtn(r.kb, r.contribution) : "—"; } }
        ],
        rows: rows
      });
      h += "</section>";

      // GET /api/contributions: each contribution with the credit of the account, in all shared knowledge bases, the newest first (design Section 10.3).
      h += '<section class="console-subcard claire-card"><h2>' + ui().icon("doc") + " " + esc(t("console.js.kb.mine_card")) + "</h2>";
      h += '<p class="hint claire-hint">' + esc(t("console.js.kb.mine_hint")) + "</p>";
      h += ui().renderTable({
        caption: t("console.js.kb.mine_card"),
        columns: [
          { label: t("kb.dlg.col_document"), render: function (c) { return "<strong>" + esc(c.title || c.document || "—") + '</strong> <span class="claire-hint">' + esc(t("kb.origin." + c.origin)) + "</span>"; } },
          { label: t("kb.dlg.col_kb"), render: kbLink },
          { label: t("kb.dlg.col_state"), render: function (c) { return stateTag(c.state) + (c.approved ? ' <span class="claire-tag ok">' + esc(t("console.js.kb.mine_approved")) + "</span>" : "") + contribReason(c); } },
          { label: t("console.js.kb.mine_col_date"), render: function (c) { return esc(dateText(c.contributed_at)); } },
          { label: t("kb.pub.col_actions"), actions: true, render: function (c) { return c.knowledge_base && canWithdraw(c) ? withdrawBtn(c.knowledge_base, c.number) : "—"; } }
        ],
        rows: state.mine
      });
      h += "</section>";
      return h;
    }

    function buildRuleTab() {
      var active = !!state.ruleActive;
      var h = "";
      h += '<section class="console-subcard claire-card no-split" id="kb-rule-control-card"><div class="console-card-head claire-card-head"><h2>' + ui().icon("bolt") + " " + esc(t("console.js.kb.rule_card")) + ' <span id="kb-rule-state-badge" class="pref-pill" data-tone="' + (active ? "ok" : "warn") + '">' + esc(t(active ? "console.js.kb.rule_active_badge" : "console.js.kb.rule_paused_badge")) + "</span></h2>" +
        '<div class="console-actions claire-actions"><button type="button" class="pref-btn pref-btn-accent pref-btn-sm" id="kb-rule-save">' + esc(t("console.js.kb.rule_save")) + "</button></div></div>";
      h += '<p class="hint claire-hint">' + esc(t("console.js.kb.rule_hint")) + "</p>";
      h += '<div class="pref-row"><div class="pref-row-label"><label for="rule-active"><strong>' + esc(t("console.js.kb.rule_seed_enable")) + "</strong></label><span>" + esc(t("console.js.kb.rule_seed_enable_desc")) + '</span></div><input id="rule-active" type="checkbox" switch' + (active ? " checked" : "") + "/></div>";
      h += '<div class="pref-row"><div class="pref-row-label"><label for="rule-uploads"><strong>' + esc(t("console.js.kb.rule_include_uploads")) + "</strong></label><span>" + esc(t("console.js.kb.rule_include_uploads_desc")) + '</span></div><input id="rule-uploads" type="checkbox" switch' + (state.draftIncludeUploads ? " checked" : "") + "/></div>";
      h += '<div id="kb-rule-seeds-picker"></div>';
      h += '<p class="result" id="kb-rule-preview-status" role="status" aria-live="polite"></p></section>';

      h += '<section class="console-subcard claire-card no-split" id="kb-rule-graph-card"><h2>' + ui().icon("merge") + " " + esc(t("console.js.kb.match_graph_card")) + "</h2>";
      h += '<div id="kb-rule-match-graph"></div>';
      h += '<div id="kb-rule-matched-kbs"></div></section>';

      h += '<section class="console-subcard claire-card no-split" id="kb-rule-candidates-card"><h2>' + ui().icon("doc") + " " + esc(t("console.js.kb.candidates_summary")) + "</h2>";
      h += '<div id="kb-rule-candidates-host"></div></section>';

      h += '<section class="console-subcard claire-card no-split" id="kb-rule-history-card"><h2>' + ui().icon("list") + " " + esc(t("console.js.kb.auto_card")) + "</h2>";
      h += '<p class="hint claire-hint">' + esc(t("console.js.kb.auto_remote_hint")) + "</p>";
      h += '<div id="kb-rule-history-host"></div></section>';

      h += '<section class="console-subcard claire-card no-split" id="kb-rule-blocks-card"><h2>' + ui().icon("block") + " " + esc(t("console.js.kb.blocks_card")) + "</h2>";
      h += '<p class="hint claire-hint">' + esc(t("console.js.kb.blocks_hint")) + "</p>";
      h += '<div id="kb-rule-blocks-host"></div></section>';
      return h;
    }

    function buildRepTab() {
      var rep = state.rep;
      if (!rep) return '<section class="console-subcard claire-card"><p class="hint claire-hint">' + esc(t("kb.ui.empty_list")) + "</p></section>";
      var h = '<section class="console-subcard claire-card"><h2>' + ui().icon("chart") + " " + esc(t("console.js.kb.rep_card")) + " " + levelTag(rep.level) + "</h2>";
      h += '<p class="hint claire-hint">' + esc(t("console.js.kb.rep_level_" + rep.level)) + "</p>";
      h += '<div class="pref-stat-row claire-kpis">' +
        '<div class="pref-stat claire-kpi"><strong>' + esc(percent(rep.approval_rate)) + "</strong><span>" + esc(t("console.js.kb.rep_approval_180")) + "</span></div>" +
        '<div class="pref-stat claire-kpi"><strong>' + esc(rep.decisions || 0) + "</strong><span>" + esc(t("console.js.kb.rep_decisions")) + "</span></div>" +
        "</div>";
      // "limits" of GET /api/reputation: "pending" is the number of pending contributions in one shared knowledge base; "auto_documents" is the number of documents of one run of the automatic contribution (null: no limit; 0: paused).
      var limits = rep.limits || null;
      if (limits) {
        var autoLimit = limits.auto_documents;
        h += '<div class="pref-row"><div class="pref-row-label"><strong>' + esc(t("console.js.kb.rep_limit_pending")) + "</strong><span>" + esc(t("console.js.kb.rep_limit_pending_hint")) + '</span></div><span class="claire-tag">' + esc(limits.pending == null ? t("console.js.kb.rep_limit_none") : limits.pending) + "</span></div>";
        h += '<div class="pref-row"><div class="pref-row-label"><strong>' + esc(t("console.js.kb.rep_limit_auto")) + "</strong><span>" + esc(t("console.js.kb.rep_limit_auto_hint")) + '</span></div><span class="claire-tag' + (Number(autoLimit) === 0 && autoLimit != null ? " danger" : "") + '">' + esc(autoLimit == null ? t("console.js.kb.rep_limit_none") : (Number(autoLimit) === 0 ? t("console.js.kb.rep_limit_auto_paused") : autoLimit)) + "</span></div>";
      }
      h += "</section>";
      return h;
    }

    function buildMemTab() {
      var h = '<section class="console-subcard claire-card"><h2>' + ui().icon("globe") + " " + esc(t("console.js.kb.mem_card")) + "</h2>";
      h += ui().renderTable({
        caption: t("console.js.kb.mem_card"),
        columns: [
          { label: t("kb.dlg.col_kb"), render: function (r) { return '<a href="' + esc(kbUrl(r.number)) + '">' + esc(r.label) + "</a> " + dlgs().knowledgeTypeTag(r.knowledge_type); } },
          { label: t("kb.pub.col_role"), render: function (r) {
            if (r.membership_state === "active") return esc(roleLabel(r.role));
            return '<span class="claire-tag ' + (r.membership_state === "banned" ? "danger" : "warn") + '">' + esc(t("kb.member_state." + r.membership_state)) + "</span>";
          } },
          { label: t("kb.pub.col_actions"), actions: true, render: function (r) {
            // A banned account cannot leave and cannot join again (design Section 10.2).
            if (r.membership_state === "banned") return "—";
            return '<button type="button" class="pref-btn pref-btn-sm claire-btn claire-btn-sm" data-leave-kb="' + esc(r.number) + '">' + esc(t(r.membership_state === "pending" ? "kb.pub.kb_withdraw_join" : "kb.pub.kb_leave")) + "</button>";
          } }
        ],
        rows: state.memberships
      });
      h += "</section>";

      // The role collaborator in shared knowledge bases of other servers (federation design Section 12.2). The other server decides each use; this list shows the state that this server knows.
      if (state.grants.length) {
        h += '<section class="console-subcard claire-card"><h2>' + ui().icon("globe") + " " + esc(t("console.js.kb.grants_card")) + "</h2>";
        h += '<p class="hint claire-hint">' + esc(t("console.js.kb.grants_hint")) + "</p>";
        h += ui().renderTable({
          caption: t("console.js.kb.grants_card"),
          columns: [
            { label: t("kb.dlg.col_kb"), render: function (g) { return remoteKbHtml(g.label || g.knowledge_base, g.url, g.server); } },
            { label: t("kb.dlg.col_state"), render: function (g) { return grantStateTag(g.state); } },
            { label: t("console.js.kb.grants_col_end"), render: function (g) { return esc(dateText(g.state === "revoked" ? g.revoked_at : g.end_time)); } }
          ],
          rows: state.grants
        });
        h += "</section>";
      }

      h += '<section class="console-subcard claire-card"><h2>' + ui().icon("users") + " " + esc(t("console.js.kb.mutual_card")) + "</h2>";
      h += '<p class="hint claire-hint">' + esc(t("console.js.kb.mutual_hint", { number: account.public_id || "" })) + "</p>";
      h += '<form id="kb-mutual-form" class="console-form-row">' +
        '<label class="console-field claire-field" for="kb-mutual-acc" style="flex:1;min-width:220px">' + esc(t("console.js.kb.mutual_request_label")) + '<input id="kb-mutual-acc" class="pref-input claire-input" inputmode="numeric" pattern="[0-9]+" required/></label>' +
        '<button type="submit" class="pref-btn pref-btn-accent claire-btn pri">' + esc(t("console.js.kb.mutual_request_btn")) + "</button></form>";
      h += ui().renderTable({
        caption: t("console.js.kb.mutual_card"),
        columns: [
          { label: t("kb.dlg.col_account"), render: function (m) { return esc(m.display_name || m.account) + ' <span class="claire-hint">' + esc(m.account) + "</span>"; } },
          { label: t("kb.dlg.col_state"), render: function (m) { return '<span class="claire-tag ' + (m.state === "active" ? "ok" : "warn") + '">' + esc(t(m.state === "active" ? "console.js.kb.mutual_active" : (m.requested_by_me ? "console.js.kb.mutual_sent" : "console.js.kb.mutual_received"))) + "</span>"; } },
          { label: t("kb.pub.col_actions"), actions: true, render: function (m) {
            var btns = "";
            if (m.state === "pending" && !m.requested_by_me) btns += '<button type="button" class="pref-btn pref-btn-accent pref-btn-sm claire-btn pri claire-btn-sm" data-mut-accept="' + esc(m.account) + '">' + esc(t("console.js.kb.mutual_accept")) + "</button> ";
            btns += '<button type="button" class="pref-btn pref-btn-sm claire-btn claire-btn-sm" data-mut-end="' + esc(m.account) + '">' + esc(t(m.state === "active" ? "console.js.kb.mutual_end" : "console.js.kb.mutual_remove")) + "</button>";
            return btns;
          } }
        ],
        rows: state.mutual
      });
      h += "</section>";
      return h;
    }

    function collectRule() {
      var seeds = ruleSeedPicker ? ruleSeedPicker.getItems() : state.draftSeeds;
      var excluded = Object.keys(state.excludedKbs).filter(function (k) { return !!state.excludedKbs[k]; });
      return {
        state: state.ruleActive ? "active" : "paused",
        include_uploads: !!state.draftIncludeUploads,
        seed_entities: seeds.map(function (s) { return { type: s.type, name: s.name }; }),
        excluded_kbs: excluded
      };
    }

    function saveRule(body) {
      return ui().request("/api/auto-rule", { method: "PUT", body: body }).then(function (r) {
        if (!r.ok) { fail(r); return; }
        ui().toast(t("console.js.kb.rule_saved", { count: (r.data && r.data.contributions) || 0 }), "ok");
        loadAll();
      });
    }

    function filterCandidates(candidates, edges, filter) {
      if (!filter) return candidates;
      if (filter.kind === "kb") {
        return candidates.filter(function (c) { return String(c.kb_number) === String(filter.number); });
      }
      if (filter.kind === "seed") {
        var matchingKbSeeds = {};
        (edges || []).forEach(function (edge) {
          if (edge.user_type === filter.type && edge.user_norm_name === filter.norm_name) {
            matchingKbSeeds[String(edge.kb_number) + "::" + String(edge.kb_seed_type) + "::" + String(edge.kb_seed_norm_name)] = true;
          }
        });
        return candidates.filter(function (c) {
          return (c.matched_seeds || []).some(function (ms) {
            if (ms.type === filter.type && (ms.norm_name === filter.norm_name || ms.name === filter.name)) return true;
            return !!matchingKbSeeds[String(c.kb_number) + "::" + String(ms.type) + "::" + String(ms.norm_name)];
          });
        });
      }
      return candidates;
    }

    function syncRuleBadge() {
      var badge = host.querySelector("#kb-rule-state-badge");
      if (!badge) return;
      badge.setAttribute("data-tone", state.ruleActive ? "ok" : "warn");
      badge.textContent = t(state.ruleActive ? "console.js.kb.rule_active_badge" : "console.js.kb.rule_paused_badge");
    }

    function renderBlocksList() {
      var blocksHost = host.querySelector("#kb-rule-blocks-host");
      if (!blocksHost) return;
      var cui = root.ClaireConsoleUI;
      function makeBlocksTable(rows) {
        return ui().renderTable({
          caption: t("console.js.kb.blocks_card"),
          columns: [
            { label: t("kb.dlg.col_document"), render: function (id) { return '<a href="' + esc(docReadHref(homeHref, id)) + '"><code class="pref-mono">' + esc(id) + "</code></a>"; } },
            { label: t("kb.pub.col_actions"), actions: true, render: function (id) { return '<button type="button" class="pref-btn pref-btn-sm" data-unblock-doc="' + esc(id) + '">' + esc(t("ws.kb.allow_contribute")) + "</button>"; } }
          ],
          rows: rows
        });
      }
      if (state.blocks.length > 5 && cui && typeof cui.renderPagedDisclosure === "function") {
        if (blocksDisclosureCtrl && blocksHost.querySelector("#kb-rule-blocks-disclosure")) {
          blocksDisclosureCtrl.update({ count: state.blocks.length, items: state.blocks });
        } else {
          blocksDisclosureCtrl = cui.renderPagedDisclosure(blocksHost, {
            id: "kb-rule-blocks-disclosure",
            summary: t("console.js.kb.blocks_summary"),
            count: state.blocks.length,
            open: false,
            pageSize: 5,
            items: state.blocks,
            renderItems: makeBlocksTable,
            emptyHtml: '<p class="hint claire-hint">' + esc(t("kb.ui.empty_list")) + "</p>",
            moreLabel: function (remaining, step) { return t("console.js.kb.paged_more", { remaining: remaining, step: step }); }
          });
        }
      } else {
        blocksDisclosureCtrl = null;
        blocksHost.innerHTML = makeBlocksTable(state.blocks);
        ui().enhance(blocksHost);
      }
    }

    function renderAutoHistory() {
      var histHost = host.querySelector("#kb-rule-history-host");
      if (!histHost) return;
      var cui = root.ClaireConsoleUI;
      function makeAutoTable(rows) {
        return ui().renderTable({
          caption: t("console.js.kb.auto_card"),
          columns: [
            { label: t("kb.dlg.col_document"), render: function (c) { return esc(c.title || c.document || "—"); } },
            { label: t("kb.dlg.col_kb"), render: kbLink },
            { label: t("kb.dlg.col_state"), render: function (c) { return stateTag(c.state) + contribReason(c); } },
            // A target on another server has no withdrawal: the vocabulary has no Undo of an Offer. The flag "never contribute" keeps the document from the next runs.
            { label: t("kb.pub.col_actions"), actions: true, render: function (c) { return c.knowledge_base && canWithdraw(c) ? withdrawBtn(c.knowledge_base, c.number) : "—"; } }
          ],
          rows: rows
        });
      }
      if (cui && typeof cui.renderPagedDisclosure === "function") {
        if (histDisclosureCtrl && histHost.querySelector("#kb-rule-history-disclosure")) {
          histDisclosureCtrl.update({ count: state.autos.length, items: state.autos });
        } else {
          histDisclosureCtrl = cui.renderPagedDisclosure(histHost, {
            id: "kb-rule-history-disclosure",
            summary: t("console.js.kb.auto_history_summary"),
            count: state.autos.length,
            open: false,
            pageSize: 5,
            items: state.autos,
            renderItems: makeAutoTable,
            emptyHtml: '<p class="hint claire-hint">' + esc(t("console.js.kb.auto_history_empty")) + "</p>",
            moreLabel: function (remaining, step) { return t("console.js.kb.paged_more", { remaining: remaining, step: step }); }
          });
        }
      } else {
        histDisclosureCtrl = null;
        histHost.innerHTML = makeAutoTable(state.autos);
        ui().enhance(histHost);
      }
    }

    function renderRuleLiveViews() {
      var cui = root.ClaireConsoleUI;
      var matches = state.matches || { edges: [], matched_kbs: [], candidates: [] };
      var edges = matches.edges || [];
      var matchedKbs = matches.matched_kbs || [];
      var candidates = matches.candidates || [];
      var currentSeeds = ruleSeedPicker ? ruleSeedPicker.getItems() : state.draftSeeds;

      var graphHost = host.querySelector("#kb-rule-match-graph");
      if (graphHost && cui && typeof cui.renderMatchGraph === "function") {
        cui.renderMatchGraph(graphHost, {
          userSeeds: currentSeeds,
          edges: edges,
          matchedKbs: matchedKbs,
          selectedFilter: state.selectedFilter,
          onSelectFilter: function (nextFilter) {
            state.selectedFilter = nextFilter || null;
            renderRuleLiveViews();
          },
          labels: {
            title: t("console.js.kb.match_graph_card"),
            desc: t("console.js.kb.match_graph_desc"),
            leftTitle: t("console.js.kb.match_graph_left"),
            rightTitle: t("console.js.kb.match_graph_right"),
            exactLegend: t("console.js.kb.match_graph_exact"),
            aliasLegend: t("console.js.kb.match_graph_alias"),
            emptySeeds: t("console.js.kb.match_graph_empty_seeds"),
            emptyMatches: t("console.js.kb.match_graph_empty_matches"),
            filterActive: function (f) {
              var lbl = f && (f.label || f.name || f.number) ? (f.label || f.name || f.number) : "";
              return t("console.js.kb.match_graph_filter_active", { label: lbl });
            },
            clearFilter: t("console.js.kb.match_graph_clear_filter")
          }
        });
      }

      var kbsHost = host.querySelector("#kb-rule-matched-kbs");
      if (kbsHost) {
        if (!matchedKbs.length) {
          kbsHost.replaceChildren();
        } else {
          kbsHost.innerHTML = '<div class="console-field"><span class="claire-field-label">' + esc(t("console.js.kb.excluded_kbs_heading")) + "</span></div>" + matchedKbs.map(function (kb) {
            var num = String(kb.number);
            var isExcluded = Object.prototype.hasOwnProperty.call(state.excludedKbs, num) ? !!state.excludedKbs[num] : !!kb.excluded;
            var modeText = kb.mode ? t("kb.dlg.mode_" + kb.mode) : "";
            var meta = t("console.js.kb.excluded_kb_meta", { mode: modeText, count: Number(kb.candidate_count) || 0 });
            return '<div class="pref-row"><div class="pref-row-label"><label for="rule-kb-include-' + esc(num) + '"><strong>' + esc(kb.label || num) + "</strong> " + dlgs().knowledgeTypeTag(kb.knowledge_type) +
              (isExcluded ? ' <span class="pref-pill" data-tone="warn">' + esc(t("console.js.kb.excluded_kb_excluded")) + "</span>" : "") +
              "</label><span>" + esc(meta) + '</span></div><input id="rule-kb-include-' + esc(num) + '" type="checkbox" switch data-rule-kb-include="' + esc(num) + '"' + (isExcluded ? "" : " checked") + "/></div>";
          }).join("");
        }
      }

      var candHost = host.querySelector("#kb-rule-candidates-host");
      if (candHost) {
        var filtered = filterCandidates(candidates, edges, state.selectedFilter);
        var makeCandTable = function (rows) {
          return ui().renderTable({
            caption: t("console.js.kb.candidates_summary"),
            columns: [
              { label: t("kb.dlg.col_document"), render: function (c) { return "<strong>" + esc(c.title || c.document || "—") + "</strong>"; } },
              { label: t("kb.dlg.col_kb"), render: function (c) {
                return '<a href="' + esc(kbUrl(c.kb_number)) + '">' + esc(c.kb_label || c.kb_number) + "</a> " + dlgs().knowledgeTypeTag(c.knowledge_type) +
                  (c.mode ? ' <span class="pref-pill">' + esc(t("kb.dlg.mode_" + c.mode)) + "</span>" : "");
              } },
              { label: t("console.js.kb.candidate_seeds_col"), render: function (c) {
                return (c.matched_seeds || []).map(function (s) {
                  return '<span class="pref-pill" data-tone="' + (s.match_kind === "alias" ? "accent" : "ok") + '">' + esc(s.type) + ": " + esc(s.name) + "</span>";
                }).join(" ");
              } },
              { label: t("kb.dlg.col_state"), render: function (c) {
                return c.kept_statements != null ? '<span class="claire-hint">' + esc(t("kb.dlg.preview_kept_dropped", { kept: Number(c.kept_statements) || 0, dropped: Number(c.dropped_statements) || 0 })) + "</span>" : "—";
              } },
              { label: t("kb.pub.col_actions"), actions: true, render: function (c) {
                return '<button type="button" class="pref-btn pref-btn-sm" data-block-candidate="' + esc(c.document) + '">' + esc(t("console.js.kb.candidate_block_btn")) + "</button>";
              } }
            ],
            rows: rows
          });
        };
        if (cui && typeof cui.renderPagedDisclosure === "function") {
          if (candDisclosureCtrl && candHost.querySelector("#kb-rule-candidates-disclosure")) {
            candDisclosureCtrl.update({ count: filtered.length, items: filtered });
          } else {
            candDisclosureCtrl = cui.renderPagedDisclosure(candHost, {
              id: "kb-rule-candidates-disclosure",
              summary: t("console.js.kb.candidates_summary"),
              count: filtered.length,
              open: false,
              pageSize: 5,
              items: filtered,
              renderItems: makeCandTable,
              emptyHtml: '<p class="hint claire-hint">' + esc(t("console.js.kb.candidates_empty")) + "</p>",
              moreLabel: function (remaining, step) { return t("console.js.kb.paged_more", { remaining: remaining, step: step }); }
            });
          }
        } else {
          candDisclosureCtrl = null;
          candHost.innerHTML = filtered.length ? makeCandTable(filtered) : '<p class="hint claire-hint">' + esc(t("console.js.kb.candidates_empty")) + "</p>";
          ui().enhance(candHost);
        }
      }
    }

    function refreshDryRun() {
      var seq = ++dryRunSeq;
      var statusEl = host.querySelector("#kb-rule-preview-status");
      if (statusEl) {
        statusEl.textContent = t("console.js.kb.rule_preview_loading");
        statusEl.setAttribute("data-state", "busy");
      }
      return ui().request("/api/auto-rule/dry-run", { method: "POST", body: collectRule() }).then(function (res) {
        if (seq !== dryRunSeq) return;
        if (!res.ok || !res.data) {
          if (statusEl) {
            statusEl.textContent = ui().errorText(res);
            statusEl.setAttribute("data-state", "error");
          }
          return;
        }
        if (statusEl) {
          statusEl.textContent = "";
          statusEl.removeAttribute("data-state");
        }
        state.matches = res.data.matches || { edges: [], matched_kbs: [], candidates: [] };
        renderRuleLiveViews();
      });
    }

    function on(selector, eventName, handler) {
      host.querySelectorAll(selector).forEach(function (el) { el.addEventListener(eventName, function (ev) { handler(el, ev); }); });
    }

    function draw(loadError) {
      parkAliasPanel(ALIAS_PERSONAL);
      parkDmPanel(DM_PERSONAL);
      parkLayersPanel(LAYERS_PERSONAL);
      candDisclosureCtrl = null;
      histDisclosureCtrl = null;
      blocksDisclosureCtrl = null;
      host.innerHTML = ui().renderTabs({
        id: "settings-kb-tabs",
        ariaLabel: t("console.js.kb.title"),
        active: activeTab,
        tabs: [
          { id: "personal", label: t("console.js.kb.tab_personal"), icon: "folder", html: buildPersonalTabWithAlias(loadError) },
          { id: "subs", label: t("console.js.kb.tab_subs"), icon: "merge", html: buildSubsTab() },
          { id: "rule", label: t("console.js.kb.tab_rule"), icon: "bolt", html: buildRuleTab() },
          { id: "rep", label: t("console.js.kb.tab_rep"), icon: "chart", html: buildRepTab() },
          { id: "mem", label: t("console.js.kb.tab_mem"), icon: "users", html: buildMemTab() },
          { id: "layers", label: t("console.js.kb.tab_layers"), icon: "layers", html: layersSlot(LAYERS_PERSONAL) }
        ]
      });
      ui().enhance(host);
      placeAliasPanel(host, ALIAS_PERSONAL);
      placeDmPanel(host, DM_PERSONAL);
      placeLayersPanel(host, LAYERS_PERSONAL);
      on("#settings-kb-tabs", "claire:tabchange", function (_el, ev) { activeTab = ev.detail.tab; });
      if (!hashBound) {
        hashBound = true;
        root.addEventListener("hashchange", function () { syncHashTab(host, "settings-kb-tabs", personalTabs); });
      }

      on("#kb-create-btn", "click", function () { dlgs().openCreateKbDialog({ onCreated: function () { loadAll(); } }); });
      on("#kb-submit-btn", "click", function () { dlgs().openContribPreview({ homeHref: homeHref, onSubmitted: function () { loadAll(); } }); });
      // POST /api/v1/kbs/personal/worldview-judgement: the run is a job of the job view; the answer has the result of each document.
      on("#kb-judge-all-btn", "click", function (btn) {
        var msg = host.querySelector("#kb-judge-all-msg");
        btn.disabled = true;
        btn.setAttribute("aria-busy", "true");
        if (msg) msg.textContent = t("worldview.judge.running");
        ui().request("/api/v1/kbs/personal/worldview-judgement", { method: "POST" }).then(function (res) {
          btn.disabled = false;
          btn.removeAttribute("aria-busy");
          var text = ui().judgementText(res);
          if (msg) msg.textContent = text;
          ui().toast(text, res.ok && !(res.data && (res.data.stopped_reason || res.data.cancelled)) ? "ok" : "warn");
        });
      });

      on("[data-personal-public]", "change", function (toggle) {
        var next = toggle.checked;
        var apply = function () {
          // PATCH on the path of the personal knowledge base: the path selects the knowledge base, no body field does.
          ui().request(homeHref, { method: "PATCH", body: { is_public: next } }).then(function (res) {
            if (!res.ok) { toggle.checked = !next; fail(res); return; }
            ui().toast(t("console.js.kb.saved"), "ok");
            loadAll();
          });
        };
        if (!next) { apply(); return; }
        ui().openDialog({
          title: t("console.js.kb.public_confirm_title"),
          icon: "globe",
          bodyHtml: "<p>" + esc(t("console.js.kb.public_confirm_body")) + "</p>",
          onSubmit: function () { apply(); return true; }
        }).then(function (rv) { if (rv !== "confirm") toggle.checked = false; });
      });

      on('[data-tabpanel="subs"] [data-withdraw-kb]', "click", function (btn) {
        btn.disabled = true;
        ui().request(kbUrl(btn.getAttribute("data-withdraw-kb"), "contributions/" + encodeURIComponent(btn.getAttribute("data-withdraw-c"))), { method: "DELETE" }).then(function (res) {
          if (!res.ok) { btn.disabled = false; fail(res); return; }
          ui().toast(t("console.js.kb.withdraw_done"), "ok");
          loadAll();
        });
      });

      var cui = root.ClaireConsoleUI;
      var seedsHost = host.querySelector("#kb-rule-seeds-picker");
      ruleSeedPicker = null;
      if (seedsHost && cui && typeof cui.mountEntityPicker === "function") {
        ruleSeedPicker = cui.mountEntityPicker(seedsHost, {
          idPrefix: "rule-seeds",
          label: t("kb.dlg.field_seeds"),
          hint: t("console.js.kb.seed_picker_personal_hint"),
          placeholder: t("kb.dlg.seed_picker_placeholder"),
          maxItems: 20,
          initialItems: state.draftSeeds,
          fetchOptions: function (q) {
            return ui().request("/api/seed-entities/search?scope=personal&q=" + encodeURIComponent(String(q || "").trim()) + "&limit=25").then(function (res) {
              return (res.ok && res.data && Array.isArray(res.data.entities)) ? res.data.entities : [];
            });
          },
          formatOptionBadge: function (item) {
            return item && item.matching_kb_count != null ? t("console.js.kb.seed_matching_kbs_badge", { count: item.matching_kb_count }) : "";
          },
          formatChipMeta: function (item) {
            return item && item.matching_kb_count != null ? t("console.js.kb.seed_matching_kbs_badge", { count: item.matching_kb_count }) : "";
          },
          onChange: function (items) {
            state.draftSeeds = items.slice();
            state.selectedFilter = null;
            refreshDryRun();
          },
          labels: seedPickerLabels()
        });
      }
      renderRuleLiveViews();
      renderAutoHistory();
      renderBlocksList();

      on("#rule-active", "change", function (el) {
        state.ruleActive = !!el.checked;
        syncRuleBadge();
        refreshDryRun();
      });
      on("#rule-uploads", "change", function (el) {
        state.draftIncludeUploads = !!el.checked;
        refreshDryRun();
      });
      on("#kb-rule-save", "click", function () { saveRule(collectRule()); });

      var matchedKbsHost = host.querySelector("#kb-rule-matched-kbs");
      if (matchedKbsHost) {
        matchedKbsHost.addEventListener("change", function (ev) {
          var toggle = ev.target && ev.target.closest ? ev.target.closest("[data-rule-kb-include]") : null;
          if (!toggle) return;
          var num = toggle.getAttribute("data-rule-kb-include");
          if (toggle.checked) delete state.excludedKbs[num];
          else state.excludedKbs[num] = true;
          refreshDryRun();
        });
      }

      var candHost = host.querySelector("#kb-rule-candidates-host");
      if (candHost) {
        candHost.addEventListener("click", function (ev) {
          var btn = ev.target && ev.target.closest ? ev.target.closest("[data-block-candidate]") : null;
          if (!btn) return;
          var docId = btn.getAttribute("data-block-candidate");
          btn.disabled = true;
          ui().request("/api/contribution-blocks/" + encodeURIComponent(docId), { method: "PUT", body: {} }).then(function (res) {
            if (!res.ok) { btn.disabled = false; fail(res); return; }
            ui().toast(t("console.js.kb.candidate_block_done"), "ok");
            if (state.blocks.indexOf(docId) === -1) state.blocks = state.blocks.concat([docId]);
            renderBlocksList();
            refreshDryRun();
          });
        });
      }

      var histHost = host.querySelector("#kb-rule-history-host");
      if (histHost) {
        histHost.addEventListener("click", function (ev) {
          var btn = ev.target && ev.target.closest ? ev.target.closest("[data-withdraw-kb]") : null;
          if (!btn) return;
          btn.disabled = true;
          ui().request(kbUrl(btn.getAttribute("data-withdraw-kb"), "contributions/" + encodeURIComponent(btn.getAttribute("data-withdraw-c"))), { method: "DELETE" }).then(function (res) {
            if (!res.ok) { btn.disabled = false; fail(res); return; }
            ui().toast(t("console.js.kb.withdraw_done"), "ok");
            loadAll();
          });
        });
      }

      var blocksHost = host.querySelector("#kb-rule-blocks-host");
      if (blocksHost) {
        blocksHost.addEventListener("click", function (ev) {
          var btn = ev.target && ev.target.closest ? ev.target.closest("[data-unblock-doc]") : null;
          if (!btn) return;
          var docId = btn.getAttribute("data-unblock-doc");
          btn.disabled = true;
          ui().request("/api/contribution-blocks/" + encodeURIComponent(docId), { method: "DELETE" }).then(function (res) {
            if (!res.ok) { btn.disabled = false; fail(res); return; }
            state.blocks = state.blocks.filter(function (id) { return String(id) !== String(docId); });
            renderBlocksList();
            refreshDryRun();
          });
        });
      }

      on("[data-leave-kb]", "click", function (btn) {
        ui().request(kbUrl(btn.getAttribute("data-leave-kb"), "membership"), { method: "DELETE" }).then(function (res) {
          if (!res.ok) { fail(res); return; }
          loadAll();
        });
      });

      on("#kb-mutual-form", "submit", function (_form, ev) {
        ev.preventDefault();
        var val = host.querySelector("#kb-mutual-acc").value.trim();
        if (!val) return;
        // POST with the public number of the account. The request needs a recent sign-in: the request helper opens the re-authentication dialog.
        ui().request("/api/mutual-collaborations", { method: "POST", body: { account: val } }).then(function (res) {
          if (!res.ok) { fail(res); return; }
          loadAll();
        });
      });
      on("[data-mut-accept]", "click", function (btn) {
        ui().request("/api/mutual-collaborations/" + encodeURIComponent(btn.getAttribute("data-mut-accept")), { method: "PUT" }).then(function (r) {
          if (!r.ok) { fail(r); return; }
          loadAll();
        });
      });
      on("[data-mut-end]", "click", function (btn) {
        ui().request("/api/mutual-collaborations/" + encodeURIComponent(btn.getAttribute("data-mut-end")), { method: "DELETE" }).then(function (r) {
          if (!r.ok) { fail(r); return; }
          loadAll();
        });
      });
    }

    loadAll();
  }

  function defaultManageTab() {
    try {
      var q = new URLSearchParams(root.location.search);
      if (q.has("proposal") || q.has("merge")) return "merge";
    } catch (_) {
      return "queue";
    }
    return "queue";
  }

  function normalizeManageTab(wanted) {
    var w = String(wanted || "").trim();
    if (w === "contributions") return "queue";
    if (w === "curation") return "curate";
    return w;
  }

  function resolveInitialManageTab(manageTabs, bs) {
    var fromBs = normalizeManageTab(bs && bs.subtab);
    if (fromBs && manageTabs.indexOf(fromBs) !== -1) return fromBs;
    try {
      var q = new URLSearchParams(root.location.search);
      var fromSubtab = normalizeManageTab(q.get("subtab"));
      if (fromSubtab && manageTabs.indexOf(fromSubtab) !== -1) return fromSubtab;
      if (!(bs && bs.embedded_in_syndication)) {
        var fromTab = normalizeManageTab(q.get("tab"));
        if (fromTab && manageTabs.indexOf(fromTab) !== -1) return fromTab;
      }
    } catch (_) {}
    if (root.location.hash) {
      var fromHash = normalizeManageTab(String(root.location.hash).replace(/^#/, ""));
      if (fromHash && manageTabs.indexOf(fromHash) !== -1) return fromHash;
    }
    return defaultManageTab();
  }

  function renderSettingsKbManage(host, bs) {
    if (!host) return;
    if (host._kbManageCtrl && typeof host._kbManageCtrl.update === "function") {
      host._kbManageCtrl.update(bs || {});
      return;
    }
    var embedded = !!(bs && bs.embedded_in_syndication);
    var currentNum = String((bs && bs.kb_number) || "");
    var isAdmin = !!(bs && bs.is_admin);
    var manageTabs = ["queue", "cases", "content", "curate", "layers", "merge", "people", "settings", "log"];
    var activeTab = resolveInitialManageTab(manageTabs, bs);
    var selectedPending = null;
    var selectedSource = "";
    var bound = false;
    var hashBound = false;
    var view = null;
    var loading = false;
    var managedList = null;
    var msetSeedPicker = null;

    function canReview(k) { return isAdmin || k.role === "moderator" || k.role === "collaborator"; }

    function showNone(res) {
      parkAliasPanel(ALIAS_SHARED);
      parkDmPanel(DM_SHARED);
      parkLayersPanel(LAYERS_SHARED);
      host.innerHTML = '<section class="console-subcard claire-card"><p class="hint claire-hint">' + esc(!res || res.ok ? t("console.js.kb.no_managed_kbs") : ui().errorText(res)) + "</p>" +
        '<div class="console-actions claire-actions"><a class="pref-btn claire-btn" href="/themes">' + esc(t("kb.pub.nav_themes")) + '</a><a class="pref-btn claire-btn sec" href="/settings/kb">' + esc(t("kb.pub.nav_settings")) + "</a></div></section>";
    }

    // The list of the selector, read one time: the admin is a reviewer of each shared knowledge base; each other account reviews where it is a collaborator or a moderator.
    function loadManaged() {
      if (managedList) return Promise.resolve({ ok: true });
      return ui().request(isAdmin ? "/kb" : "/kb?joined=true").then(function (res) {
        if (res.ok) managedList = ((res.data && res.data.knowledge_bases) || []).filter(canReview);
        return res;
      });
    }

    function load() {
      loading = true;
      loadManaged().then(function (listRes) {
        var managed = managedList || [];
        if (!currentNum && managed.length) currentNum = String(managed[0].number);
        if (!currentNum) { loading = false; showNone(listRes); return; }
        // GET /kb/{number}/ with "Accept: application/json" gives {"knowledge_base": {...}}: the item of this knowledge base with "role" and "membership_state" of the requester.
        Promise.all([
          ui().request(kbUrl(currentNum)),
          ui().request(kbUrl(currentNum, "contributions")),
          ui().request(kbUrl(currentNum, "members")),
          ui().request("/themes")
        ]).then(function (sub) {
          loading = false;
          var kb = sub[0].ok && sub[0].data ? sub[0].data.knowledge_base : null;
          if (!kb || kb.is_personal || !canReview(kb)) { showNone(sub[0]); return; }
          // The selector shows the current data of the knowledge base of the page, also when the list does not have it.
          if (managed.some(function (k) { return String(k.number) === String(kb.number); })) managed = managed.map(function (k) { return String(k.number) === String(kb.number) ? kb : k; });
          else managed = managed.concat([kb]);
          managedList = managed;
          view = {
            managed: managed,
            kb: kb,
            contributions: (sub[1].ok && sub[1].data && sub[1].data.contributions) || [],
            members: (sub[2].ok && sub[2].data && sub[2].data.members) || [],
            themes: ((sub[3].ok && sub[3].data && sub[3].data.themes) || []).filter(function (th) { return th.state === "active"; }),
            sources: null,
            log: null,
            autoDenials: null,
            webhooks: null
          };
          draw();
          loadSources();
          if (isAdmin || kb.role === "moderator") { loadLog(); loadRemoteGrants(); loadAutoDenials(); loadWebhooks(); }
        });
      });
    }

    // GET /kb/{number}/moderation-log (a moderator or the admin): the entries are in "log", the newest first.
    function loadLog() {
      var current = view;
      ui().request(kbUrl(currentNum, "moderation-log")).then(function (res) {
        if (view !== current) return;
        view.log = res.ok ? ((res.data && res.data.log) || []) : res;
        drawLog();
      });
    }

    function logActionLabel(action) {
      var key = "console.js.kb.log_action." + action;
      var text = t(key);
      return text === key ? String(action || "") : text;
    }

    function drawLog() {
      var box = host.querySelector("#kb-log-host");
      if (!box || view.log == null) return;
      if (!Array.isArray(view.log)) {
        box.innerHTML = "<h2>" + ui().icon("doc") + " " + esc(t("console.js.kb.tab_log")) + '</h2><div class="claire-note warn"><span>' + esc(ui().errorText(view.log)) + "</span></div>";
        return;
      }
      box.innerHTML = "<h2>" + ui().icon("doc") + " " + esc(t("console.js.kb.tab_log")) + '</h2><p class="hint claire-hint">' + esc(t("console.js.kb.log_hint")) + "</p>" + ui().renderTable({
        caption: t("console.js.kb.tab_log"),
        columns: [
          { label: t("console.js.kb.log_col_time"), render: function (e) { return esc(dateText(e.created_at)); } },
          { label: t("console.js.kb.log_col_actor"), render: function (e) { return e.actor ? esc(e.actor.display_name || e.actor.account) + ' <span class="claire-hint">' + esc(e.actor.account) + "</span>" : esc(t("console.js.kb.log_actor_none")); } },
          { label: t("console.js.kb.log_col_action"), render: function (e) { return '<span class="claire-tag">' + esc(logActionLabel(e.action)) + "</span>"; } },
          { label: t("console.js.kb.log_col_target"), render: function (e) { return e.target ? '<code class="pref-mono">' + esc(e.target) + "</code>" : "—"; } },
          { label: t("kb.dlg.remove_reason"), render: function (e) { return e.reason ? esc(reasonText(e.reason)) : "—"; } }
        ],
        rows: view.log
      });
      ui().enhance(box);
    }

    // Curation takes documents of another knowledge base of one theme of K (design Section 9.7). GET /themes/{number}/ gives the knowledge bases of each theme.
    function loadSources() {
      var current = view;
      Promise.all(current.themes.map(function (th) { return ui().request("/themes/" + encodeURIComponent(th.number) + "/"); })).then(function (pages) {
        var sources = {};
        pages.forEach(function (page) {
          var members = (page.ok && page.data && page.data.knowledge_bases) || [];
          if (!members.some(function (k) { return String(k.number) === currentNum; })) return;
          members.forEach(function (k) { if (k.number && String(k.number) !== currentNum) sources[String(k.number)] = k; });
        });
        if (view !== current) return;
        view.sources = Object.keys(sources).map(function (number) { return sources[number]; });
        if (!selectedSource && view.sources.length) selectedSource = String(view.sources[0].number);
        drawCuration();
      });
      loadRemoteSources();
    }

    // Curation across servers (federation design Section 11). GET /kb/{number}/remote-sources gives the shared knowledge bases of other servers in the themes of K ("sources", each with the follow state of this server) and the newest requests to copy ("curations").
    function loadRemoteSources() {
      var current = view;
      ui().request(kbUrl(currentNum, "remote-sources")).then(function (res) {
        if (view !== current) return;
        view.remoteSources = (res.ok && res.data && res.data.sources) || [];
        view.remoteCurations = (res.ok && res.data && res.data.curations) || [];
        if (view.sources) drawCuration();
      });
    }

    // The key of a source in the list: the number of a knowledge base of this server, or "remote:<id>" for the record of a knowledge base of another server.
    function remoteSourceId(key) { return key && key.indexOf("remote:") === 0 ? Number(key.slice(7)) : null; }

    function drawRemoteDocuments(docsBox, key) {
      var remoteId = remoteSourceId(key);
      var requests = (view.remoteCurations || []);
      var requestsHtml = requests.length ? '<div style="margin-top:14px"><strong style="font-size:12.5px">' + esc(t("console.js.kb.curate_remote_requests")) + "</strong>" + ui().renderTable({
        caption: t("console.js.kb.curate_remote_requests"),
        columns: [
          { label: t("kb.dlg.col_document"), render: function (c) { return esc(c.title || c.document); } },
          { label: t("kb.dlg.col_state"), render: function (c) { return '<span class="claire-tag ' + (c.state === "done" ? "ok" : c.state === "failed" ? "warn" : "") + '">' + esc(t("console.js.kb.curate_remote_state." + c.state)) + "</span>" + (c.error ? " " + esc(ui().errorText({ error: c.error })) : ""); } }
        ],
        rows: requests
      }) + "</div>" : "";
      ui().request(kbUrl(currentNum, "remote-sources") + "?source=" + encodeURIComponent(remoteId)).then(function (r) {
        if (key !== selectedSource || !docsBox.isConnected) return;
        if (!r.ok) { docsBox.innerHTML = '<div class="claire-note warn">' + esc(ui().errorText(r)) + "</div>"; return; }
        var sel = (r.data && r.data.selected) || { state: "none", documents: [] };
        var docs = sel.documents || [];
        var reload = '<div class="console-actions claire-actions"><button type="button" class="pref-btn pref-btn-sm claire-btn claire-btn-sm" id="kb-curate-reload">' + esc(t("console.js.kb.curate_remote_reload")) + "</button></div>";
        var note = sel.state === "failed" ? '<div class="claire-note warn"><span>' + esc(t("console.js.kb.curate_remote_failed", { code: ui().errorText({ error: sel.error || "" }) })) + "</span></div>" :
          sel.state !== "ready" ? '<p class="hint claire-hint">' + esc(t("console.js.kb.curate_remote_reading")) + "</p>" : "";
        if (!docs.length) {
          docsBox.innerHTML = note + (sel.state === "ready" ? '<p class="hint claire-hint">' + esc(t("kb.ui.empty_list")) + "</p>" : "") + reload + requestsHtml;
        } else {
          docsBox.innerHTML = note + '<form id="kb-curate-form" class="claire-panel-inner">' + docs.map(function (d) {
            // A document that this knowledge base has (or removed) is not selected again.
            return '<label class="pref-row claire-srow" style="justify-content:flex-start"><input type="checkbox" name="doc" value="' + esc(d.iri) + '"' + (d.curated ? " disabled" : "") + '/><span class="pref-row-label claire-srow-info"><strong>' + esc(d.title || d.iri) + "</strong>" +
              (d.curated ? ' <span class="claire-tag">' + esc(t("console.js.kb.curate_remote_held")) + "</span>" : "") + "</span></label>";
          }).join("") + '<div id="kb-curate-result"></div><div class="console-actions claire-actions"><button type="submit" class="pref-btn pref-btn-accent claire-btn pri">' + esc(t("console.js.kb.curate_submit")) + "</button>" +
            '<button type="button" class="pref-btn claire-btn" id="kb-curate-reload">' + esc(t("console.js.kb.curate_remote_reload")) + "</button></div></form>" + requestsHtml;
          docsBox.querySelector("#kb-curate-form").addEventListener("submit", function (ev) {
            ev.preventDefault();
            var checked = Array.prototype.slice.call(docsBox.querySelectorAll('input[name="doc"]:checked')).map(function (x) { return x.value; });
            if (!checked.length) return;
            ui().request(kbUrl(currentNum, "curations"), { method: "POST", body: { remote_source: remoteId, documents: checked } }).then(function (cr) {
              if (!cr.ok) { ui().toast(ui().errorText(cr) + (cr.data && cr.data.limit ? " (" + cr.data.limit + ")" : ""), "danger"); return; }
              // Each document has its own result: a request that the server sends to the other server, or an error code.
              var results = (cr.data && cr.data.curations) || [];
              var errors = results.filter(function (x) { return x.error; });
              ui().toast(t("console.js.kb.curate_remote_queued", { count: results.length - errors.length }) + (errors.length ? " " + errors.map(function (x) { return ui().errorText({ error: x.error }); }).join(", ") : ""), errors.length ? "warn" : "ok");
              loadRemoteSources();
            });
          });
        }
        ui().enhance(docsBox);
        var reloadBtn = docsBox.querySelector("#kb-curate-reload");
        // The server reads the list from the other server; a new request shows the result, and the contributions that the requests made.
        if (reloadBtn) reloadBtn.addEventListener("click", function () { load(); });
      });
    }

    function docTitle(c) { return c.title || String(c.document || "—"); }
    // The contributor: an account of this server, or the actor of an account of another server (the credit of a copy, federation design Section 10.1). An account that is gone is "deleted account".
    function contributorName(c) {
      if (c.contributor) return c.contributor.display_name || c.contributor.account;
      return (c.remote && c.remote.credit) || t("kb.pub.contributor_gone");
    }

    function draw() {
      var kb = view.kb;
      var isMod = isAdmin || kb.role === "moderator";
      var archived = kb.state === "archived";
      // GET /kb/{number}/contributions gives the queue order to a reviewer only with "?state=pending"; here the order is the same: the level good first, low last, then the oldest first (design Section 8.6).
      var rank = { good: 0, limited: 1, low: 2 };
      var pending = view.contributions.filter(function (c) { return c.state === "pending"; }).sort(function (a, b) {
        var ra = rank[(a.contributor_reputation || {}).level], rb = rank[(b.contributor_reputation || {}).level];
        ra = ra == null ? 1 : ra; rb = rb == null ? 1 : rb;
        return ra !== rb ? ra - rb : Number(a.contributed_at || 0) - Number(b.contributed_at || 0);
      });
      // A copy whose origin removed the document (federation design Section 10.3): it is hidden and waits here for the decision of a reviewer.
      function originWaits(c) { return !!(c.origin_removed && c.origin_removed.waiting); }
      function projectionTag(c) {
        var proj = c && c.worldview_projection;
        if (!proj || !proj.projected) return "";
        return ' <span class="claire-tag warn" data-projection-warning="1">' + esc(t("console.js.kb.queue_projection_badge", { kept: Number(proj.kept_statements) || 0, dropped: Number(proj.dropped_statements) || 0 })) + "</span>";
      }
      function worldviewRejectionsTag(rep) {
        var cnt = rep && Number(rep.worldview_rejections) || 0;
        if (cnt <= 0) return "";
        return ' <span class="claire-tag danger" data-worldview-rejections="' + esc(cnt) + '">' + esc(t("console.js.kb.queue_worldview_rejections_badge", { count: cnt })) + "</span>";
      }
      var originQueue = view.contributions.filter(originWaits);
      pending = pending.concat(originQueue);
      var others = view.contributions.filter(function (c) { return c.state !== "pending"; });
      var sel = pending.find(function (c) { return String(c.number) === String(selectedPending); }) || pending[0] || null;
      selectedPending = sel ? String(sel.number) : null;

      var head = '<section class="console-subcard claire-card"><div class="console-card-head claire-card-head">' +
        '<div class="console-actions">' +
        '<label for="rkb" style="font-weight:600;font-size:0.8125rem">' + esc(t("console.js.kb.switch_kb")) + "</label>" +
        '<select id="rkb" class="pref-select claire-select" style="width:auto;min-width:220px">' +
        view.managed.map(function (k) { return '<option value="' + esc(k.number) + '"' + (String(k.number) === currentNum ? " selected" : "") + ">" + esc(k.label) + "</option>"; }).join("") + "</select>" +
        '<span class="claire-tag ' + (isMod ? "ok" : "acc") + '">' + esc(kb.role ? roleLabel(kb.role) : t("kb.role.admin")) + "</span>" + (archived ? " " + stateTag("archived") : "") +
        '</div><a class="pref-btn pref-btn-sm claire-btn claire-btn-sm" href="' + esc(kbUrl(currentNum)) + '" target="_blank" rel="noopener noreferrer">' + esc(t("console.js.kb.open_kb")) + " ↗</a></div>" +
        (archived ? '<div class="claire-note warn"><span>' + esc(t("kb.err.kb_archived")) + "</span></div>" : "") + "</section>";

      var queue = '<div class="claire-split"><div class="claire-list-col">' +
        (pending.length ? pending.map(function (c) {
          var level = (c.contributor_reputation || {}).level;
          return '<button type="button" class="claire-list-item' + (sel && String(c.number) === String(sel.number) ? " active" : "") + '" data-pick-pending="' + esc(c.number) + '">' +
            '<div class="claire-list-item-row"><strong>' + esc(docTitle(c)) + "</strong>" + (level ? levelTag(level) : "") + projectionTag(c) + worldviewRejectionsTag(c.contributor_reputation) + (originWaits(c) ? '<span class="claire-tag warn">' + esc(t("console.js.kb.queue_origin_removed")) + "</span>" : "") + "</div>" +
            '<div class="claire-list-item-sub"><span>' + esc(contributorName(c)) + "</span>" + (c.offer ? "<span>" + esc(t("console.js.kb.curate_remote_tag", { server: c.offer.server })) + "</span>" : "") + "<span>" + esc(t("kb.origin." + c.origin)) + "</span></div></button>";
        }).join("") : '<div class="console-subcard claire-card"><p class="hint claire-hint">' + esc(t("kb.ui.empty_list")) + "</p></div>") +
        '</div><div class="claire-detail-col">';
      if (sel && originWaits(sel)) {
        // The two decisions: show the copy again, or remove it (a moderator or the admin). A removal here never changes the origin.
        queue += '<div class="console-subcard claire-card"><div class="console-card-head claire-card-head"><h3>' + esc(docTitle(sel)) + "</h3>" +
          '<div class="console-actions claire-actions"><a class="pref-btn pref-btn-sm claire-btn claire-btn-sm" href="' + esc(docReadHref(kbUrl(currentNum), sel.document)) + '">' + esc(t("console.js.kb.queue_open_doc")) + "</a>" +
          // An archived knowledge base is read-only: the server refuses the two decisions with 403 kb_archived, so the page does not show their controls.
          (archived ? "" : '<button type="button" class="pref-btn pref-btn-accent pref-btn-sm claire-btn pri claire-btn-sm" data-q-origin-keep="' + esc(sel.number) + '">' + esc(t("console.js.kb.queue_origin_keep")) + "</button>") +
          (isMod && !archived ? '<button type="button" class="pref-btn pref-btn-danger pref-btn-sm claire-btn danger claire-btn-sm" data-q-origin-remove="' + esc(sel.number) + '">' + esc(t("console.js.kb.content_remove")) + "</button>" : "") + "</div></div>" +
          '<div class="claire-note warn"><span>' + esc(t("console.js.kb.queue_origin_hint")) + "</span></div>" +
          '<dl class="console-kv claire-kv">' +
          "<dt>" + esc(t("console.js.kb.queue_origin_reason")) + "</dt><dd>" + esc(reasonText(sel.origin_removed.reason)) + "</dd>" +
          (sel.remote ? "<dt>" + esc(t("console.js.kb.queue_origin_source")) + '</dt><dd><code class="pref-mono">' + esc(sel.remote.document) + "</code></dd>" : "") +
          "</dl></div>";
      } else if (sel) {
        var help = sel.review_help || null;
        var rep = sel.contributor_reputation || null;
        var proj = sel.worldview_projection || null;
        var docHref = sel.document ? docReadHref(kbUrl(currentNum), sel.document) : kbUrl(currentNum);
        queue += '<div class="console-subcard claire-card"><div class="console-card-head claire-card-head"><h3>' + esc(docTitle(sel)) + projectionTag(sel) + "</h3>" +
          '<div class="console-actions claire-actions"><a class="pref-btn pref-btn-sm claire-btn claire-btn-sm" data-q-inspect-units="1" href="' + esc(docHref) + '">' + esc(t("console.js.kb.queue_open_doc")) + "</a>" +
          // An archived knowledge base is read-only (design Section 10.1): the server refuses review, curation, and removal with 403 kb_archived, so the page does not show their controls.
          (archived ? "" : '<button type="button" class="pref-btn pref-btn-accent pref-btn-sm claire-btn pri claire-btn-sm" data-q-approve="' + esc(sel.number) + '">' + esc(t("console.js.kb.queue_approve")) + "</button>" +
          '<button type="button" class="pref-btn pref-btn-danger pref-btn-sm claire-btn danger claire-btn-sm" data-q-reject-worldview="' + esc(sel.number) + '">' + esc(t("console.js.kb.queue_reject_wrong_worldview")) + "</button>" +
          '<button type="button" class="pref-btn pref-btn-danger pref-btn-sm claire-btn danger claire-btn-sm" data-q-reject="' + esc(sel.number) + '">' + esc(t("console.js.kb.queue_reject")) + "</button>" +
          (isMod && sel.origin === "auto" && sel.contributor && sel.contributor.account ? '<button type="button" class="pref-btn pref-btn-danger pref-btn-sm" data-q-auto-deny="' + esc(sel.contributor.account) + '">' + esc(t("console.js.kb.auto_deny_btn")) + "</button>" : "")) + "</div></div>";
        if (proj && proj.projected) {
          queue += '<div class="claire-note warn" data-queue-projection-notice="1"><span>' + esc(t("console.js.kb.queue_projection_hint", { kept: Number(proj.kept_statements) || 0, dropped: Number(proj.dropped_statements) || 0 })) + '</span><a class="pref-btn pref-btn-sm claire-btn claire-btn-sm" href="' + esc(docHref) + '">' + esc(t("console.js.kb.queue_inspect_units")) + "</a></div>";
        }
        queue += '<dl class="console-kv claire-kv">' +
          "<dt>" + esc(t("kb.dlg.col_contributor")) + "</dt><dd>" + esc(contributorName(sel)) + "</dd>" +
          // An offer of an account of another server (federation design Sections 12.1 and 12.2): its server, and if its grant of the role collaborator was in effect when the offer came.
          (sel.offer ? "<dt>" + esc(t("console.js.kb.queue_remote_server")) + "</dt><dd>" + esc(sel.offer.server) + "</dd>" +
            "<dt>" + esc(t("console.js.kb.queue_grant")) + "</dt><dd>" + '<span class="claire-tag ' + (sel.offer.grant_valid ? "ok" : (sel.offer.with_grant ? "warn" : "")) + '">' +
            esc(t(sel.offer.grant_valid ? "console.js.kb.queue_grant_valid" : (sel.offer.with_grant ? "console.js.kb.queue_grant_invalid" : "console.js.kb.queue_grant_none"))) + "</span>" +
            // A moderator can give the role collaborator to this account from here (capability "people"); the grant goes to the next offers of the account.
            (isMod && sel.offer.actor ? ' <button type="button" class="pref-btn pref-btn-sm claire-btn claire-btn-sm" data-q-remote-grant="' + esc(sel.offer.actor) + '">' + esc(t("console.js.kb.remote_collab_give")) + "</button>" : "") + "</dd>" : "") +
          (rep ? "<dt>" + esc(t("console.js.kb.queue_reputation")) + "</dt><dd>" + levelTag(rep.level) + " " + esc(t("console.js.kb.queue_approval_rate", { rate: percent(rep.approval_rate) })) + worldviewRejectionsTag(rep) + "</dd>" : "") +
          (help ? "<dt>" + esc(t("console.js.kb.queue_route")) + "</dt><dd>" + esc(help.routed_by ? t("kb.routed." + help.routed_by) : "—") + "</dd>" +
            "<dt>" + esc(t("console.js.kb.queue_theme_score")) + "</dt><dd>" + esc(help.theme_score != null ? Number(help.theme_score).toFixed(2) : "—") + "</dd>" +
            "<dt>" + esc(t("console.js.kb.queue_kb_score")) + "</dt><dd>" + esc(help.kb_score != null ? Number(help.kb_score).toFixed(2) : "—") + "</dd>" : "") +
          "</dl>";
        if (help && (help.other_decisions || []).length) {
          queue += '<div><strong style="font-size:0.78125rem">' + esc(t("console.js.kb.queue_other_decisions")) + "</strong>" +
            ui().renderTable({
              caption: t("console.js.kb.queue_other_decisions"),
              columns: [
                { label: t("kb.dlg.col_kb"), render: function (d) { return esc(d.label || d.knowledge_base); } },
                { label: t("console.js.kb.queue_decision"), render: function (d) { return '<span class="claire-tag">' + esc(t("kb.decision." + d.decision)) + "</span>"; } },
                { label: t("kb.dlg.remove_reason"), render: function (d) { return d.reason ? esc(ui().errorText({ error: d.reason })) : "—"; } }
              ],
              rows: help.other_decisions
            }) + "</div>";
        }
        queue += "</div>";
      } else {
        queue += '<div class="console-subcard claire-card"><p class="hint claire-hint">' + esc(t("kb.ui.empty_list")) + "</p></div>";
      }
      queue += "</div></div>";

      var content = '<section class="console-subcard claire-card"><h2>' + ui().icon("doc") + " " + esc(t("console.js.kb.tab_content")) + "</h2>" + ui().renderTable({
        caption: t("console.js.kb.tab_content"),
        columns: [
          { label: t("kb.dlg.col_document"), render: function (c) { return "<strong>" + esc(docTitle(c)) + "</strong> <span class=\"claire-hint\">" + esc(t("kb.origin." + c.origin)) + "</span>"; } },
          { label: t("kb.dlg.col_contributor"), render: function (c) { return esc(contributorName(c)); } },
          { label: t("kb.dlg.col_state"), render: function (c) { return stateTag(c.state) + (c.reason ? " " + esc(ui().errorText({ error: c.reason })) : "") + (c.updates_stopped ? ' <span class="claire-tag warn">' + esc(t("console.js.kb.content_frozen")) + "</span>" : ""); } },
          { label: t("kb.pub.col_actions"), actions: true, render: function (c) {
            var items = [];
            if (archived) return "—";
            if (c.state === "visible") items.push({ action: "hide", value: c.number, label: t("console.js.kb.content_hide"), icon: "eye" });
            if (c.state === "hidden") items.push({ action: "unhide", value: c.number, label: t("console.js.kb.content_unhide"), icon: "eye" });
            if (c.state === "visible" || c.state === "hidden") items.push({ action: c.updates_stopped ? "restart_updates" : "stop_updates", value: c.number, label: t(c.updates_stopped ? "console.js.kb.content_unfreeze" : "console.js.kb.content_freeze"), icon: "lock" });
            if (c.state === "failed") items.push({ action: "retry", value: c.number, label: t("console.js.kb.content_retry"), icon: "restore" });
            // Remove needs the capability "remove": a moderator or the admin (design Section 6.2).
            if (isMod && (c.state === "visible" || c.state === "hidden" || c.state === "failed")) {
              if (items.length) items.push({ sep: true });
              items.push({ action: "remove", value: c.number, label: t("console.js.kb.content_remove"), icon: "trash", danger: true });
            }
            return items.length ? ui().renderRowMenu(items, docTitle(c)) : "—";
          } }
        ],
        rows: others
      }) + "</section>";

      var tabs = [
        { id: "queue", label: t("console.js.kb.tab_queue"), badge: pending.length, icon: "inbox", html: queue },
        { id: "cases", label: t("console.js.kb.tab_cases"), icon: "briefcase", html: '<div id="kb-cases-scribe-host" class="console-host"><p class="hint claire-hint">' + esc(t("kb.ui.loading")) + "</p></div>" },
        { id: "content", label: t("console.js.kb.tab_content"), icon: "doc", html: content }
      ];
      if (!archived) tabs.push({ id: "curate", label: t("console.js.kb.tab_curate"), icon: "puzzle", html: '<div id="kb-curate-host" class="console-host"><p class="hint claire-hint">' + esc(t("kb.ui.loading")) + "</p></div>" });
      tabs.push({ id: "layers", label: t("console.js.kb.tab_layers"), icon: "layers", html: layersSlot(LAYERS_SHARED) });

      if (isMod) {
        var people = '<section class="console-subcard claire-card"><h2>' + ui().icon("users") + " " + esc(t("console.js.kb.tab_people")) + "</h2>" + ui().renderTable({
          caption: t("console.js.kb.tab_people"),
          columns: [
            { label: t("kb.dlg.col_account"), render: function (m) { return "<strong>" + esc(m.display_name || m.account) + "</strong>" + (m.username ? ' <span class="claire-hint">@' + esc(m.username) + "</span>" : "") + ' <span class="claire-hint">' + esc(m.account) + "</span>"; } },
            { label: t("kb.pub.col_role"), render: function (m) { return '<span class="claire-tag acc">' + esc(roleLabel(m.role)) + "</span>"; } },
            { label: t("kb.dlg.col_state"), render: function (m) { return esc(t("kb.member_state." + m.state)); } },
            { label: t("kb.pub.col_actions"), actions: true, render: function (m) {
              var items = [];
              if (m.state === "pending") items.push({ action: "mem_approve", value: m.account, label: t("console.js.kb.people_approve"), icon: "check" });
              if (m.state === "active" && m.role === "member") items.push({ action: "mem_collab", value: m.account, label: t("console.js.kb.people_grant_collab"), icon: "user" });
              if (m.state === "active" && m.role === "collaborator") items.push({ action: "mem_member", value: m.account, label: t("console.js.kb.people_revoke_collab"), icon: "user" });
              // Only the admin gives and removes the role "moderator" (design Section 10.2).
              if (isAdmin && m.state === "active" && m.role !== "moderator") items.push({ action: "mem_mod_give", value: m.account, label: t("console.js.kb.people_give_mod"), icon: "user" });
              if (isAdmin && m.role === "moderator") items.push({ action: "mem_mod_remove", value: m.account, label: t("console.js.kb.people_remove_mod"), icon: "user" });
              if (m.role !== "moderator" || isAdmin) {
                if (items.length) items.push({ sep: true });
                items.push({ action: "mem_remove", value: m.account, label: t(m.state === "banned" ? "console.js.kb.people_unban" : "console.js.kb.people_remove"), icon: "trash" });
                if (m.state !== "banned") items.push({ action: "mem_ban", value: m.account, label: t("console.js.kb.people_ban"), icon: "block", danger: true });
              }
              return items.length ? ui().renderRowMenu(items, m.display_name || m.account) : "—";
            } }
          ],
          rows: view.members
        }) + "</section>";

        var settings = '<form class="console-subcard claire-card no-split" id="kb-manage-settings-form">' +
          "<h2>" + ui().icon("settings") + " " + esc(t("console.js.kb.tab_settings")) + "</h2>" +
          '<label class="console-field claire-field" for="mset-label">' + esc(t("kb.dlg.field_name")) + '<input id="mset-label" class="pref-input claire-input" maxlength="80" value="' + esc(kb.label || "") + '" required/></label>' +
          '<label class="console-field claire-field" for="mset-desc">' + esc(t("kb.dlg.field_desc")) + '<textarea id="mset-desc" class="console-textarea claire-textarea">' + esc(kb.description || "") + "</textarea></label>" +
          '<div class="console-field claire-field"><span class="claire-field-label">' + esc(t("kb.knowledge_type.label")) + '</span><div class="console-actions claire-actions">' + dlgs().knowledgeTypeTag(kb.knowledge_type) +
          ' <button type="button" class="pref-btn claire-btn sec" id="kb-type-btn">' + esc(t("kb.knowledge_type.change_apply")) + "</button></div></div>" +
          '<div id="mset-seeds-host"></div>' +
          '<label class="console-field claire-field" for="mset-policy">' + esc(t("kb.pub.col_policy")) + '<select id="mset-policy" class="pref-select claire-select">' +
          '<option value="open"' + (kb.join_policy === "open" ? " selected" : "") + ">" + esc(t("console.js.kb.settings_join_open")) + "</option>" +
          '<option value="approval"' + (kb.join_policy === "approval" ? " selected" : "") + ">" + esc(t("console.js.kb.settings_join_approval")) + "</option></select></label>" +
          '<div class="console-actions claire-actions"><button type="submit" class="pref-btn pref-btn-accent claire-btn pri">' + esc(t("console.js.kb.settings_save")) + "</button>" +
          '<button type="button" class="pref-btn claire-btn sec" id="kb-archive-btn">' + esc(t(archived ? "console.js.kb.settings_unarchive" : "console.js.kb.settings_archive")) + "</button>" +
          (isAdmin ? '<button type="button" class="pref-btn pref-btn-danger claire-btn danger" id="kb-delete-btn">' + esc(t("console.js.kb.settings_delete")) + "</button>" : "") +
          "</div></form>";
        var scribeState = kb.scribe_federation_state || "disabled";
        var scribeTone = scribeState === "active" ? "ok" : (scribeState === "terminated" ? "danger" : "neutral");
        var scribeStateText = t("console.js.kb.scribe_state_" + scribeState);
        settings += '<section class="console-subcard claire-card no-split" id="kb-scribe-settings-card">' +
          '<div class="console-card-head claire-card-head"><h2>' + ui().icon("globe") + " " + esc(t("console.js.kb.scribe_status_title")) + "</h2>" +
          '<span class="pref-pill" data-tone="' + scribeTone + '" id="kb-scribe-state-pill">' + esc(scribeStateText) + "</span></div>" +
          '<dl class="console-kv claire-kv">' +
          "<dt>" + esc(t("kb.dlg.scribe_vis_label")) + "</dt><dd>" + esc(kb.scribe_note_visibility || "—") + "</dd>" +
          "<dt>" + esc(t("kb.dlg.scribe_scope_label")) + "</dt><dd>" + esc(kb.scribe_federation_scope || "local_only") + "</dd>" +
          "</dl>" +
          (scribeState === "active"
            ? '<div class="scribe-danger-band">' +
              '<span>' + esc(t("kb.dlg.scribe_warn")) + "</span>" +
              '<button type="button" class="pref-btn pref-btn-danger claire-btn danger" id="kb-scribe-terminate-btn">' + ui().icon("archive") + " " + esc(t("console.js.kb.scribe_terminate_btn")) + "</button>" +
              "</div>"
            : (scribeState === "terminated" ? '<div class="claire-note danger"><span>' + esc(t("scribe.terminated_banner")) + "</span></div>" : "")) +
          "</section>";
        var cui = root.ClaireConsoleUI;
        var webhookAddBtn = cui && typeof cui.btn === "function"
          ? cui.btn(t("console.js.kb.webhooks_add_btn"), { id: "kb-webhook-add-btn", variant: "accent", sm: true, icon: "plus", disabled: archived })
          : '<button type="button" class="pref-btn pref-btn-accent pref-btn-sm claire-btn pri claire-btn-sm" id="kb-webhook-add-btn"' + (archived ? " disabled" : "") + ">" + ui().icon("plus") + " " + esc(t("console.js.kb.webhooks_add_btn")) + "</button>";
        if (cui && typeof cui.card === "function") {
          settings += cui.card({
            id: "kb-scribe-webhooks-card",
            split: false,
            extraClass: "claire-card",
            icon: "broadcast",
            title: t("console.js.kb.webhooks_card"),
            actionsHtml: webhookAddBtn,
            hint: t("console.js.kb.webhooks_hint"),
            bodyHtml: '<div id="kb-scribe-webhooks-list"><p class="hint claire-hint">' + esc(t("kb.ui.loading")) + "</p></div>"
          });
        } else {
          settings += '<section class="console-subcard claire-card no-split" id="kb-scribe-webhooks-card">' +
            '<div class="console-card-head claire-card-head"><h2>' + ui().icon("broadcast") + " " + esc(t("console.js.kb.webhooks_card")) + "</h2>" + webhookAddBtn + "</div>" +
            '<p class="hint claire-hint">' + esc(t("console.js.kb.webhooks_hint")) + "</p>" +
            '<div id="kb-scribe-webhooks-list"><p class="hint claire-hint">' + esc(t("kb.ui.loading")) + "</p></div></section>";
        }
        settings += '<section class="console-subcard claire-card no-split" id="kb-auto-denials-card"><div class="console-card-head claire-card-head"><h2>' + ui().icon("users") + " " + esc(t("console.js.kb.auto_denials_card")) + "</h2></div>" +
          '<p class="hint claire-hint">' + esc(t("console.js.kb.auto_denials_hint")) + "</p>" +
          '<div id="kb-auto-denials-list"><p class="hint claire-hint">' + esc(t("kb.ui.loading")) + "</p></div></section>";
        // The data bundle of the knowledge base (design Section 13.2) is for its moderators and the admin: POST /kb/{number}/support/graph-bundle (capability "settings"). The bundle has the visible documents, their graph, and the contributions with the public number of the account with the credit. The link has a token and is valid for 24 hours.
        settings += '<section class="console-subcard claire-card" id="kb-bundle-card"><div class="console-card-head claire-card-head"><h3>' + ui().icon("download") + " " + esc(t("console.js.kb.bundle_card")) + "</h3></div>" +
          '<p class="hint claire-hint">' + esc(t("console.js.kb.bundle_hint")) + "</p>" +
          '<div class="console-actions claire-actions"><button type="button" class="pref-btn claire-btn" id="kb-bundle-btn">' + esc(t("console.js.kb.bundle_make")) + "</button></div>" +
          '<div id="kb-bundle-result" role="status" aria-live="polite"></div></section>';
        // The alias correction cases of this knowledge base (design Section 11.1): in this tab, with the data bundle.
        settings += aliasSlot(ALIAS_SHARED);

        if (!archived) {
          people += '<section class="console-subcard claire-card no-split" id="kb-bulk-add-card">' +
            '<div class="console-card-head claire-card-head"><h2>' + ui().icon("user-plus") + " " + esc(t("console.js.kb.bulk_add_title")) + "</h2></div>" +
            '<p class="hint claire-hint">' + esc(t("console.js.kb.bulk_add_hint")) + "</p>" +
            '<div id="kb-bulk-contrib-picker"></div>' +
            '<div class="console-actions claire-actions"><button type="button" class="pref-btn pref-btn-accent claire-btn pri" id="kb-bulk-add-submit">' + esc(t("console.js.kb.bulk_add_submit")) + "</button></div>" +
            '<p class="result" id="kb-bulk-add-result" role="status" aria-live="polite"></p>' +
            "</section>";
        }
        // Collaborators of other servers (federation design Section 12.2): GET /kb/{number}/remote-collaborators; a grant has a term of 6 months, and Revoke ends it at once. The changes need a recent sign-in.
        people += '<section class="console-subcard claire-card no-split" id="kb-remote-collab-host"><h2>' + ui().icon("globe") + " " + esc(t("console.js.kb.remote_collab_card")) + "</h2>" +
          '<p class="hint claire-hint">' + esc(t("console.js.kb.remote_collab_hint")) + "</p>" +
          '<form id="kb-remote-collab-form" class="console-form-row">' +
            '<label class="console-field claire-field" for="kb-remote-collab-actor" style="flex:1;min-width:260px">' + esc(t("console.js.kb.remote_collab_actor")) + '<input id="kb-remote-collab-actor" class="pref-input claire-input" type="url" maxlength="2048" placeholder="https://example.org/ap/actors/…" required/></label>' +
            '<button type="submit" class="pref-btn pref-btn-accent claire-btn pri">' + esc(t("console.js.kb.remote_collab_give")) + "</button></form>" +
          '<div id="kb-remote-collab-list"><p class="hint claire-hint">' + esc(t("kb.ui.loading")) + "</p></div></section>";
        if (!archived) tabs.push({ id: "merge", label: t("console.js.kb.tab_merge"), icon: "merge", html: dmSlot(DM_SHARED) });
        tabs.push({ id: "people", label: t("console.js.kb.tab_people"), icon: "users", html: people });
        tabs.push({ id: "settings", label: t("console.js.kb.tab_settings"), icon: "settings", html: settings });
        tabs.push({ id: "log", label: t("console.js.kb.tab_log"), icon: "doc", html: '<section class="console-subcard claire-card no-split" id="kb-log-host"><p class="hint claire-hint">' + esc(t("kb.ui.loading")) + "</p></section>" });
      }

      parkAliasPanel(ALIAS_SHARED);
      parkDmPanel(DM_SHARED);
      parkLayersPanel(LAYERS_SHARED);
      var shownTab = tabs.some(function (tb) { return tb.id === activeTab; }) ? activeTab : tabs[0].id;
      host.innerHTML = head + ui().renderTabs({ id: "kb-manage-tabs", ariaLabel: kb.label || currentNum, active: shownTab, tabs: tabs });
      ui().enhance(host);
      placeAliasPanel(host, ALIAS_SHARED);
      placeDmPanel(host, DM_SHARED);
      placeLayersPanel(host, LAYERS_SHARED);
      if (!hashBound) {
        hashBound = true;
        root.addEventListener("hashchange", function () { syncHashTab(host, "kb-manage-tabs", manageTabs); });
      }
      // The selector can change the knowledge base of the page: the panels follow it.
      document.dispatchEvent(new CustomEvent("claire:alias-correction-kb", { detail: { kb: String(currentNum) } }));
      document.dispatchEvent(new CustomEvent("claire:layers-kb", { detail: { kb: String(currentNum), archived: archived } }));
      if (isMod && !archived) document.dispatchEvent(new CustomEvent("claire:document-merge-kb", { detail: { kb: String(currentNum) } }));
      if (view.sources) drawCuration();
      drawLog();
      drawRemoteGrants();
      drawAutoDenials();
      drawWebhooks();
      bind();
    }

    var WEBHOOK_EVENT_TYPES = [
      "case.created",
      "case.updated",
      "case.item_added",
      "timeline.posted",
      "timeline.reacted",
      "research.recorded",
      "synthesis.submitted",
      "synthesis.handoff",
      "synthesis.converged",
      "guardrails.updated",
      "guardrails.paused",
      "guardrails.resumed",
      "guardrails.budget_exhausted"
    ];

    function loadWebhooks() {
      var current = view;
      ui().request(kbApiUrl(currentNum, "kb.webhooks")).then(function (res) {
        if (view !== current) return;
        view.webhooks = res.ok ? ((res.data && res.data.items) || []) : res;
        drawWebhooks();
      });
    }

    function openWebhookSecretDialog(secret, webhook) {
      var box = document.createElement("div");
      box.className = "claire-panel-inner";
      var fp = (webhook && webhook.secret_fingerprint) || "";
      box.innerHTML =
        '<div class="claire-note warn"><span>' + esc(t("console.js.kb.webhooks_secret_once")) + "</span></div>" +
        (fp ? '<p class="hint claire-hint">' + esc(t("console.js.kb.webhooks_fingerprint", { fp: fp })) + "</p>" : "") +
        '<div class="console-form-row">' +
        '  <input id="kb-webhook-secret-val" type="text" class="pref-input claire-input pref-mono" readonly style="flex:1"/>' +
        '  <button type="button" class="pref-btn pref-btn-accent claire-btn pri" id="kb-webhook-secret-copy">' + ui().icon("copy") + " " + esc(t("console.js.kb.webhooks_copy_secret")) + "</button>" +
        "</div>";
      var inp = box.querySelector("#kb-webhook-secret-val");
      if (inp) inp.value = String(secret || "");
      var copyBtn = box.querySelector("#kb-webhook-secret-copy");
      if (copyBtn) {
        copyBtn.addEventListener("click", function () {
          if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
            navigator.clipboard.writeText(String(secret || "")).then(function () {
              ui().toast(t("console.js.kb.webhooks_secret_copied"), "ok");
            }).catch(function () {
              if (inp) { inp.select(); }
            });
          } else if (inp) {
            inp.select();
          }
        });
      }
      return ui().openDialog({
        title: t("console.js.kb.webhooks_secret_title"),
        icon: "key",
        bodyEl: box,
        submitLabel: null,
        cancelLabel: t("common.action.close")
      });
    }

    function openWebhookFormDialog(existing) {
      var isEdit = Boolean(existing);
      var cui = root.ClaireConsoleUI;
      var curEvents = (existing && Array.isArray(existing.events) && existing.events.length) ? existing.events : ["*"];
      var isAll = curEvents.indexOf("*") !== -1;
      var isActive = existing ? Boolean(existing.active) : true;

      var allToggleHtml = cui && typeof cui.toggleRow === "function"
        ? cui.toggleRow({
            id: "kb-wh-all-events",
            label: t("console.js.kb.webhooks_events_all"),
            desc: t("console.js.kb.webhooks_events_all_desc"),
            checked: isAll
          })
        : '<div class="pref-row"><div class="pref-row-label"><label for="kb-wh-all-events"><strong>' + esc(t("console.js.kb.webhooks_events_all")) + "</strong></label><span>" + esc(t("console.js.kb.webhooks_events_all_desc")) + '</span></div><input id="kb-wh-all-events" type="checkbox" switch' + (isAll ? " checked" : "") + "/></div>";

      var activeToggleHtml = cui && typeof cui.toggleRow === "function"
        ? cui.toggleRow({
            id: "kb-wh-active",
            label: t("console.js.kb.webhooks_active_label"),
            desc: t("console.js.kb.webhooks_active_desc"),
            checked: isActive
          })
        : '<div class="pref-row"><div class="pref-row-label"><label for="kb-wh-active"><strong>' + esc(t("console.js.kb.webhooks_active_label")) + "</strong></label><span>" + esc(t("console.js.kb.webhooks_active_desc")) + '</span></div><input id="kb-wh-active" type="checkbox" switch' + (isActive ? " checked" : "") + "/></div>";

      var eventChecksHtml = WEBHOOK_EVENT_TYPES.map(function (evName) {
        var checked = !isAll && curEvents.indexOf(evName) !== -1;
        return '<label class="console-actions" style="font-size:0.8125rem"><input type="checkbox" data-wh-event="' + esc(evName) + '"' + (checked ? " checked" : "") + "/> <code>" + esc(evName) + "</code></label>";
      }).join("");

      var box = document.createElement("form");
      box.className = "claire-panel-inner";
      box.innerHTML =
        '<div class="claire-field">' +
        '  <label class="claire-field-label" for="kb-wh-url">' + esc(t("console.js.kb.webhooks_url_label")) + "</label>" +
        '  <input id="kb-wh-url" type="url" class="pref-input claire-input" required maxlength="2048" value="' + esc((existing && existing.url) || "") + '" placeholder="https://example.org/hooks/claire"/>' +
        "</div>" +
        '<div class="claire-field">' +
        '  <label class="claire-field-label" for="kb-wh-desc">' + esc(t("console.js.kb.webhooks_desc_label")) + "</label>" +
        '  <input id="kb-wh-desc" type="text" class="pref-input claire-input" maxlength="500" value="' + esc((existing && existing.description) || "") + '"/>' +
        "</div>" +
        allToggleHtml +
        '<div id="kb-wh-specific-events" class="claire-field"' + (isAll ? " hidden" : "") + ">" +
        '  <span class="claire-field-label">' + esc(t("console.js.kb.webhooks_events_select")) + "</span>" +
        '  <div class="console-form-grid">' + eventChecksHtml + "</div>" +
        "</div>" +
        activeToggleHtml +
        '<div id="kb-wh-form-err" class="claire-note warn" hidden></div>';

      var allSwitch = box.querySelector("#kb-wh-all-events");
      var specificWrap = box.querySelector("#kb-wh-specific-events");
      var errEl = box.querySelector("#kb-wh-form-err");

      return ui().openDialog({
        title: t(isEdit ? "console.js.kb.webhooks_edit_title" : "console.js.kb.webhooks_add_title"),
        icon: "broadcast",
        bodyEl: box,
        submitLabel: t(isEdit ? "common.action.save" : "console.js.kb.webhooks_add_btn"),
        onOpen: function (_d, _b, submitBtn) {
          if (allSwitch && specificWrap) {
            allSwitch.addEventListener("change", function () {
              specificWrap.hidden = Boolean(allSwitch.checked);
            });
          }
          box.addEventListener("submit", function (ev) {
            ev.preventDefault();
            if (submitBtn && !submitBtn.disabled) submitBtn.click();
          });
          var urlInp = box.querySelector("#kb-wh-url");
          if (urlInp) urlInp.focus();
        },
        onSubmit: function (_d, _b, submitBtn) {
          errEl.hidden = true;
          if (!box.reportValidity()) return false;
          var eventsList = ["*"];
          if (!allSwitch || !allSwitch.checked) {
            eventsList = Array.prototype.slice.call(box.querySelectorAll("[data-wh-event]:checked")).map(function (cb) {
              return cb.getAttribute("data-wh-event");
            }).filter(Boolean);
            if (!eventsList.length) {
              errEl.textContent = t("console.js.kb.webhooks_events_required");
              errEl.hidden = false;
              return false;
            }
          }
          if (submitBtn) submitBtn.disabled = true;
          var payload = {
            url: box.querySelector("#kb-wh-url").value.trim(),
            description: box.querySelector("#kb-wh-desc").value.trim(),
            events: eventsList,
            active: Boolean(box.querySelector("#kb-wh-active").checked)
          };
          var endpoint = isEdit
            ? kbApiUrl(currentNum, "kb.webhook", { webhook_id: existing.webhook_id })
            : kbApiUrl(currentNum, "kb.webhooks");
          return ui().request(endpoint, { method: isEdit ? "PATCH" : "POST", body: payload }).then(function (res) {
            if (!res.ok || !res.data) {
              if (submitBtn) submitBtn.disabled = false;
              errEl.textContent = ui().errorText(res);
              errEl.hidden = false;
              return false;
            }
            ui().toast(t(isEdit ? "console.js.kb.webhooks_updated" : "console.js.kb.webhooks_created"), "ok");
            loadWebhooks();
            if (!isEdit && res.data.secret) {
              setTimeout(function () {
                openWebhookSecretDialog(res.data.secret, res.data.webhook);
              }, 0);
            }
            return true;
          });
        }
      });
    }

    function openWebhookDeliveriesDialog(webhookId) {
      var box = document.createElement("div");
      box.className = "claire-panel-inner";
      box.innerHTML = '<p class="hint claire-hint">' + esc(t("kb.ui.loading")) + "</p>";
      ui().request(kbApiUrl(currentNum, "kb.webhookDeliveries", { webhook_id: webhookId }, { limit: 50 })).then(function (res) {
        if (!box.isConnected) return;
        if (!res.ok) {
          box.innerHTML = '<div class="claire-note warn"><span>' + esc(ui().errorText(res)) + "</span></div>";
          return;
        }
        var items = (res.data && res.data.items) || [];
        if (!items.length) {
          box.innerHTML = '<p class="hint claire-hint">' + esc(t("console.js.kb.webhooks_deliveries_empty")) + "</p>";
          return;
        }
        box.innerHTML = ui().renderTable({
          caption: t("console.js.kb.webhooks_deliveries_title"),
          columns: [
            { label: t("console.js.kb.webhooks_col_event"), render: function (d) { return '<code class="pref-mono">' + esc(d.event_type) + "</code>"; } },
            { label: t("kb.dlg.col_state"), render: function (d) {
              var tone = d.status === "delivered" ? "ok" : (d.status === "failed" || d.status === "ssrf_blocked" ? "danger" : "warn");
              return '<span class="claire-tag ' + tone + '">' + esc(d.status) + "</span>";
            } },
            { label: t("console.js.kb.webhooks_col_attempts"), render: function (d) { return esc(String(d.attempt_count || 0) + " / " + String(d.max_attempts || 5)); } },
            { label: t("console.js.kb.webhooks_col_http"), render: function (d) { return esc(d.http_status != null ? String(d.http_status) : (d.error_code || "—")); } },
            { label: t("console.js.kb.log_col_time"), render: function (d) { return esc(dateText(d.delivered_at || d.created_at)); } }
          ],
          rows: items
        });
        ui().enhance(box);
      });
      return ui().openDialog({
        title: t("console.js.kb.webhooks_deliveries_title"),
        icon: "list",
        width: "720px",
        bodyEl: box,
        submitLabel: null,
        cancelLabel: t("common.action.close")
      });
    }

    function drawWebhooks() {
      var box = host.querySelector("#kb-scribe-webhooks-list");
      if (!box || view.webhooks == null) return;
      if (!Array.isArray(view.webhooks)) {
        box.innerHTML = '<div class="claire-note warn"><span>' + esc(ui().errorText(view.webhooks)) + "</span></div>";
        return;
      }
      var archived = view.kb && view.kb.state === "archived";
      if (!view.webhooks.length) {
        box.innerHTML = '<p class="hint claire-hint">' + esc(t("console.js.kb.webhooks_empty")) + "</p>";
        return;
      }
      box.innerHTML = ui().renderTable({
        caption: t("console.js.kb.webhooks_card"),
        columns: [
          { label: t("console.js.kb.webhooks_col_endpoint"), render: function (w) {
            return '<code class="pref-mono">' + esc(w.url) + "</code>" +
              (w.description ? '<br/><span class="claire-hint">' + esc(w.description) + "</span>" : "") +
              (w.secret_fingerprint ? '<br/><span class="claire-tag">' + esc(t("console.js.kb.webhooks_fp_short", { fp: w.secret_fingerprint })) + "</span>" : "");
          } },
          { label: t("console.js.kb.webhooks_col_events"), render: function (w) {
            return (w.events || []).map(function (ev) { return '<span class="claire-tag">' + esc(ev) + "</span>"; }).join(" ");
          } },
          { label: t("console.js.kb.webhooks_col_active"), render: function (w) {
            return '<input type="checkbox" switch data-webhook-toggle="' + esc(w.webhook_id) + '" aria-label="' + esc(w.url) + '"' + (w.active ? " checked" : "") + (archived ? " disabled" : "") + "/>";
          } },
          { label: t("console.js.kb.webhooks_col_health"), render: function (w) {
            var fails = Number(w.consecutive_failures) || 0;
            var tone = fails > 0 ? "warn" : "ok";
            var statusTxt = w.last_status_code != null ? ("HTTP " + w.last_status_code) : (w.last_error || "—");
            return '<span class="pref-pill" data-tone="' + tone + '">' + esc(t("console.js.kb.webhooks_failures", { count: fails })) + "</span>" +
              '<br/><span class="claire-hint">' + esc(statusTxt) + "</span>";
          } },
          { label: t("kb.pub.col_actions"), actions: true, render: function (w) {
            var btns = '<button type="button" class="pref-btn pref-btn-sm" data-webhook-deliveries="' + esc(w.webhook_id) + '">' + esc(t("console.js.kb.webhooks_deliveries_btn")) + "</button> ";
            if (!archived) {
              btns += '<button type="button" class="pref-btn pref-btn-sm" data-webhook-rotate="' + esc(w.webhook_id) + '">' + esc(t("console.js.kb.webhooks_rotate_btn")) + "</button> ";
              btns += '<button type="button" class="pref-btn pref-btn-sm" data-webhook-edit="' + esc(w.webhook_id) + '">' + esc(t("console.js.kb.webhooks_edit_btn")) + "</button> ";
              btns += '<button type="button" class="pref-btn pref-btn-danger pref-btn-sm" data-webhook-delete="' + esc(w.webhook_id) + '">' + esc(t("common.action.delete")) + "</button>";
            }
            return btns;
          } }
        ],
        rows: view.webhooks
      });
      ui().enhance(box);

      box.querySelectorAll("[data-webhook-toggle]").forEach(function (toggle) {
        toggle.addEventListener("change", function () {
          var whId = toggle.getAttribute("data-webhook-toggle");
          var next = Boolean(toggle.checked);
          ui().request(kbApiUrl(currentNum, "kb.webhook", { webhook_id: whId }), {
            method: "PATCH",
            body: { active: next }
          }).then(function (res) {
            if (!res.ok) { toggle.checked = !next; fail(res); return; }
            ui().toast(t("console.js.kb.webhooks_updated"), "ok");
            loadWebhooks();
          });
        });
      });

      box.querySelectorAll("[data-webhook-deliveries]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          openWebhookDeliveriesDialog(btn.getAttribute("data-webhook-deliveries"));
        });
      });

      box.querySelectorAll("[data-webhook-rotate]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          var whId = btn.getAttribute("data-webhook-rotate");
          btn.disabled = true;
          ui().request(kbApiUrl(currentNum, "kb.webhookRotateSecret", { webhook_id: whId }), {
            method: "POST",
            body: {}
          }).then(function (res) {
            btn.disabled = false;
            if (!res.ok || !res.data) { fail(res); return; }
            ui().toast(t("console.js.kb.webhooks_rotated"), "ok");
            loadWebhooks();
            if (res.data.secret) openWebhookSecretDialog(res.data.secret, res.data.webhook);
          });
        });
      });

      box.querySelectorAll("[data-webhook-edit]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          var whId = btn.getAttribute("data-webhook-edit");
          var found = (view.webhooks || []).find(function (x) { return String(x.webhook_id) === String(whId); });
          if (found) openWebhookFormDialog(found);
        });
      });

      box.querySelectorAll("[data-webhook-delete]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          var whId = btn.getAttribute("data-webhook-delete");
          var confirmBox = document.createElement("div");
          confirmBox.innerHTML = '<p class="claire-hint">' + esc(t("console.js.kb.webhooks_delete_confirm")) + "</p>";
          ui().openDialog({
            title: t("console.js.kb.webhooks_delete_title"),
            icon: "trash",
            danger: true,
            bodyEl: confirmBox,
            submitLabel: t("common.action.delete"),
            onSubmit: function (_d, _b, submitBtn) {
              if (submitBtn) submitBtn.disabled = true;
              return ui().request(kbApiUrl(currentNum, "kb.webhook", { webhook_id: whId }), { method: "DELETE" }).then(function (res) {
                if (!res.ok) {
                  if (submitBtn) submitBtn.disabled = false;
                  fail(res);
                  return false;
                }
                ui().toast(t("console.js.kb.webhooks_deleted"), "ok");
                loadWebhooks();
                return true;
              });
            }
          });
        });
      });
    }

    function loadAutoDenials() {
      var current = view;
      ui().request(kbUrl(currentNum, "auto-denials")).then(function (res) {
        if (view !== current) return;
        view.autoDenials = res.ok ? (res.data || { denials: [], contributors: [] }) : res;
        drawAutoDenials();
      });
    }

    function setAutoDenial(account, deny, btn) {
      if (btn) btn.disabled = true;
      return ui().request(kbUrl(currentNum, "auto-denials/" + encodeURIComponent(account)), { method: deny ? "PUT" : "DELETE" }).then(function (res) {
        if (!res.ok) { if (btn) btn.disabled = false; fail(res); return; }
        ui().toast(t(deny ? "console.js.kb.auto_denied_toast" : "console.js.kb.auto_allowed_toast"), "ok");
        loadAutoDenials();
        loadLog();
      });
    }

    function drawAutoDenials() {
      var box = host.querySelector("#kb-auto-denials-list");
      if (!box || view.autoDenials == null) return;
      if (view.autoDenials && view.autoDenials.ok === false) {
        box.innerHTML = '<div class="claire-note warn"><span>' + esc(ui().errorText(view.autoDenials)) + "</span></div>";
        return;
      }
      var contributors = Array.isArray(view.autoDenials.contributors) ? view.autoDenials.contributors.slice() : [];
      var seen = {};
      contributors.forEach(function (c) { seen[String(c.account)] = true; });
      (Array.isArray(view.autoDenials.denials) ? view.autoDenials.denials : []).forEach(function (d) {
        if (seen[String(d.account)]) return;
        seen[String(d.account)] = true;
        contributors.push({ account: d.account, username: d.username || null, display_name: d.display_name || d.account, role: null, auto_count: 0, last_auto_at: null, denied: true });
      });
      if (!contributors.length) {
        box.innerHTML = '<p class="hint claire-hint">' + esc(t("console.js.kb.auto_denials_empty")) + "</p>";
        return;
      }
      box.innerHTML = ui().renderTable({
        caption: t("console.js.kb.auto_denials_card"),
        columns: [
          { label: t("kb.dlg.col_account"), render: function (c) {
            return "<strong>" + esc(c.display_name || c.account) + "</strong>" + (c.username ? ' <span class="claire-hint">@' + esc(c.username) + "</span>" : "") + ' <span class="claire-hint">' + esc(c.account) + "</span>";
          } },
          { label: t("console.js.kb.auto_denials_col_count"), render: function (c) { return esc(Number(c.auto_count) || 0); } },
          { label: t("console.js.kb.auto_denials_col_last"), render: function (c) { return esc(dateText(c.last_auto_at)); } },
          { label: t("kb.dlg.col_state"), render: function (c) {
            return '<span class="pref-pill" data-tone="' + (c.denied ? "danger" : "ok") + '">' + esc(t(c.denied ? "console.js.kb.auto_denials_status_denied" : "console.js.kb.auto_denials_status_allowed")) + "</span>";
          } },
          { label: t("kb.pub.col_actions"), actions: true, render: function (c) {
            return c.denied
              ? '<button type="button" class="pref-btn pref-btn-sm" data-auto-allow="' + esc(c.account) + '">' + esc(t("console.js.kb.auto_allow_btn")) + "</button>"
              : '<button type="button" class="pref-btn pref-btn-danger pref-btn-sm" data-auto-deny="' + esc(c.account) + '">' + esc(t("console.js.kb.auto_deny_btn")) + "</button>";
          } }
        ],
        rows: contributors
      });
      ui().enhance(box);
      box.querySelectorAll("[data-auto-deny]").forEach(function (btn) {
        btn.addEventListener("click", function () { setAutoDenial(btn.getAttribute("data-auto-deny"), true, btn); });
      });
      box.querySelectorAll("[data-auto-allow]").forEach(function (btn) {
        btn.addEventListener("click", function () { setAutoDenial(btn.getAttribute("data-auto-allow"), false, btn); });
      });
    }

    // GET /kb/{number}/remote-collaborators (a moderator or the admin): the grants of this knowledge base, the newest first.
    function loadRemoteGrants() {
      var current = view;
      ui().request(kbUrl(currentNum, "remote-collaborators")).then(function (res) {
        if (view !== current) return;
        view.remoteGrants = res.ok ? ((res.data && res.data.grants) || []) : res;
        drawRemoteGrants();
      });
    }

    function drawRemoteGrants() {
      var box = host.querySelector("#kb-remote-collab-list");
      if (!box || view.remoteGrants == null) return;
      if (!Array.isArray(view.remoteGrants)) {
        box.innerHTML = '<div class="claire-note warn"><span>' + esc(ui().errorText(view.remoteGrants)) + "</span></div>";
        return;
      }
      box.innerHTML = ui().renderTable({
        caption: t("console.js.kb.remote_collab_card"),
        columns: [
          { label: t("kb.dlg.col_account"), render: function (g) { return '<code class="pref-mono">' + esc(g.actor) + "</code>"; } },
          { label: t("console.js.kb.queue_remote_server"), render: function (g) { return esc(g.server); } },
          { label: t("kb.dlg.col_state"), render: function (g) { return grantStateTag(g.state); } },
          { label: t("console.js.kb.grants_col_end"), render: function (g) { return esc(dateText(g.state === "revoked" ? g.revoked_at : g.end_time)); } },
          { label: t("kb.pub.col_actions"), actions: true, render: function (g) {
            // A renewal is a new grant of 6 months; the server revokes the grant that is in effect.
            var btns = '<button type="button" class="pref-btn pref-btn-sm claire-btn claire-btn-sm" data-remote-grant-renew="' + esc(g.actor) + '">' + esc(t(g.state === "active" ? "console.js.kb.remote_collab_renew" : "console.js.kb.remote_collab_give")) + "</button>";
            if (g.state === "active") btns += ' <button type="button" class="pref-btn pref-btn-danger pref-btn-sm claire-btn danger claire-btn-sm" data-remote-grant-revoke="' + esc(g.id) + '">' + esc(t("console.js.kb.remote_collab_revoke")) + "</button>";
            return btns;
          } }
        ],
        rows: view.remoteGrants
      });
      ui().enhance(box);
      box.querySelectorAll("[data-remote-grant-renew]").forEach(function (btn) {
        btn.addEventListener("click", function () { btn.disabled = true; giveRemoteGrant(btn.getAttribute("data-remote-grant-renew")); });
      });
      box.querySelectorAll("[data-remote-grant-revoke]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          btn.disabled = true;
          // A change of a role needs a recent sign-in: the request helper opens the re-authentication dialog for 401 "reauth_required".
          ui().request(kbUrl(currentNum, "remote-collaborators/" + encodeURIComponent(btn.getAttribute("data-remote-grant-revoke"))), { method: "DELETE" }).then(function (r) {
            if (!r.ok) { btn.disabled = false; fail(r); return; }
            ui().toast(t("console.js.kb.remote_collab_revoked"), "ok");
            loadRemoteGrants();
          });
        });
      });
    }

    function giveRemoteGrant(actor) {
      return ui().request(kbUrl(currentNum, "remote-collaborators"), { method: "POST", body: { actor: actor } }).then(function (r) {
        if (!r.ok) { fail(r); drawRemoteGrants(); return false; }
        ui().toast(t("console.js.kb.remote_collab_given"), "ok");
        loadRemoteGrants();
        return true;
      });
    }

    function drawCuration() {
      var box = host.querySelector("#kb-curate-host");
      if (!box) return;
      var sources = view.sources || [];
      var remoteSources = view.remoteSources || [];
      if (!sources.length && !remoteSources.length) {
        box.innerHTML = '<section class="console-subcard claire-card"><p class="hint claire-hint">' + esc(t("console.js.kb.curate_no_source")) + "</p></section>";
        return;
      }
      if (!selectedSource) selectedSource = sources.length ? String(sources[0].number) : "remote:" + remoteSources[0].id;
      box.innerHTML = '<div class="claire-split"><div class="claire-list-col"><strong class="hint" style="font-size:0.8125rem">' + esc(t("console.js.kb.curate_source")) + "</strong>" +
        sources.map(function (source) {
          return '<button type="button" class="claire-list-item' + (String(source.number) === selectedSource ? " active" : "") + '" data-curate-src="' + esc(source.number) + '">' +
            "<strong>" + esc(source.label) + '</strong><span class="claire-list-item-sub">' + esc(t(source.is_personal ? "themes.kb_personal" : "themes.kb_shared")) + "</span></button>";
        }).join("") +
        // The shared knowledge bases of other servers in the themes of K, with the follow state of this server for each one.
        remoteSources.map(function (source) {
          var key = "remote:" + source.id;
          return '<button type="button" class="claire-list-item' + (key === selectedSource ? " active" : "") + '" data-curate-src="' + esc(key) + '">' +
            "<strong>" + esc(source.label) + '</strong><span class="claire-list-item-sub"><span>' + esc(t("console.js.kb.curate_remote_tag", { server: source.server })) + "</span>" +
            (source.follow ? "<span>" + esc(t("console.js.kb.curate_follow." + source.follow)) + "</span>" : "") + "</span></button>";
        }).join("") + '</div><div class="claire-detail-col"><section class="console-subcard claire-card no-split" id="kb-curate-docs"><p class="hint claire-hint">' + esc(t("kb.ui.loading")) + "</p></section></div></div>";
      box.querySelectorAll("[data-curate-src]").forEach(function (btn) {
        btn.addEventListener("click", function () { selectedSource = btn.getAttribute("data-curate-src"); drawCuration(); });
      });
      var docsBox = box.querySelector("#kb-curate-docs");
      var source = selectedSource;
      if (remoteSourceId(source) !== null) { drawRemoteDocuments(docsBox, source); return; }
      // The visible documents of the source. For a personal knowledge base the server sends 308 from "/kb/<number>/documents" to the path of its account.
      ui().request(kbUrl(source, "documents")).then(function (r) {
        if (source !== selectedSource || !docsBox.isConnected) return;
        var docs = ((r.ok && r.data && r.data.documents) || []).filter(function (d) { return d.hidden !== 1 && d.hidden !== true; });
        if (!r.ok) { docsBox.innerHTML = '<div class="claire-note warn">' + esc(ui().errorText(r)) + "</div>"; return; }
        if (!docs.length) { docsBox.innerHTML = '<p class="hint claire-hint">' + esc(t("kb.ui.empty_list")) + "</p>"; return; }
        docsBox.innerHTML = '<form id="kb-curate-form" class="claire-panel-inner">' + docs.map(function (d) {
          return '<label class="pref-row claire-srow" style="justify-content:flex-start"><input type="checkbox" name="doc" value="' + esc(d.id) + '"/><span class="pref-row-label claire-srow-info"><strong>' + esc(d.title || d.id) + "</strong></span></label>";
        }).join("") + '<div id="kb-curate-result"></div><div class="console-actions claire-actions"><button type="submit" class="pref-btn pref-btn-accent claire-btn pri">' + esc(t("console.js.kb.curate_submit")) + "</button></div></form>";
        docsBox.querySelector("#kb-curate-form").addEventListener("submit", function (ev) {
          ev.preventDefault();
          var checked = Array.prototype.slice.call(docsBox.querySelectorAll('input[name="doc"]:checked')).map(function (x) { return x.value; });
          if (!checked.length) return;
          ui().request(kbUrl(currentNum, "curations"), { method: "POST", body: { source: source, documents: checked } }).then(function (cr) {
            if (!cr.ok) { ui().toast(ui().errorText(cr) + (cr.data && cr.data.limit ? " (" + cr.data.limit + ")" : ""), "danger"); return; }
            // Each document has its own result: a contribution, or an error code.
            var results = (cr.data && cr.data.curations) || [];
            var errors = results.filter(function (x) { return x.error; });
            var resultBox = docsBox.querySelector("#kb-curate-result");
            if (resultBox) resultBox.innerHTML = errors.length ? '<div class="claire-note warn"><span>' + errors.map(function (x) { return esc(x.document) + ": " + esc(ui().errorText({ error: x.error })); }).join("<br>") + "</span></div>" : "";
            ui().toast(t("console.js.kb.curate_done", { count: results.length - errors.length }), errors.length ? "warn" : "ok");
            if (!errors.length) load();
          });
        });
      });
    }

    function review(number, body) {
      return ui().request(kbUrl(currentNum, "contributions/" + encodeURIComponent(number)), { method: "PATCH", body: body }).then(function (r) {
        if (!r.ok) { fail(r); return; }
        load();
      });
    }

    function memberChange(accountNumber, body) {
      // A role change needs a recent sign-in: the request helper opens the re-authentication dialog for 401 "reauth_required".
      return ui().request(kbUrl(currentNum, "members/" + encodeURIComponent(accountNumber)), { method: "PATCH", body: body }).then(function (r) {
        if (!r.ok) { fail(r); return; }
        load();
      });
    }

    function bind() {
      var tabRoot = host.querySelector("#kb-manage-tabs");
      if (tabRoot) tabRoot.addEventListener("claire:tabchange", function (ev) {
        activeTab = ev.detail.tab;
        if (embedded && window.history && window.history.replaceState) {
          var tabUrl = new URL(root.location.href);
          if (activeTab && activeTab !== "queue") tabUrl.searchParams.set("subtab", activeTab);
          else tabUrl.searchParams.delete("subtab");
          window.history.replaceState(null, "", tabUrl);
        }
      });
      var switcher = host.querySelector("#rkb");
      if (switcher) switcher.addEventListener("change", function () {
        currentNum = switcher.value;
        selectedPending = null;
        selectedSource = "";
        if (window.history && window.history.pushState) {
          var nextUrl = embedded ? new URL(root.location.href) : new URL("/syndication", root.location.origin);
          if (!embedded) {
            nextUrl.searchParams.set("stage", "contribute");
            nextUrl.searchParams.set("tab", "kb_manage");
          }
          if (currentNum) nextUrl.searchParams.set("kb", currentNum);
          else nextUrl.searchParams.delete("kb");
          if (activeTab && activeTab !== "queue") nextUrl.searchParams.set("subtab", activeTab);
          else nextUrl.searchParams.delete("subtab");
          window.history.pushState(null, "", nextUrl);
        }
        load();
      });
      host.querySelectorAll("[data-pick-pending]").forEach(function (btn) {
        btn.addEventListener("click", function () { selectedPending = btn.getAttribute("data-pick-pending"); draw(); });
      });
      host.querySelectorAll("[data-q-approve]").forEach(function (btn) {
        btn.addEventListener("click", function () { btn.disabled = true; review(btn.getAttribute("data-q-approve"), { action: "approve" }); });
      });
      host.querySelectorAll("[data-q-origin-keep]").forEach(function (btn) {
        btn.addEventListener("click", function () { btn.disabled = true; review(btn.getAttribute("data-q-origin-keep"), { action: "unhide" }); });
      });
      host.querySelectorAll("[data-q-origin-remove]").forEach(function (btn) {
        btn.addEventListener("click", function () { dlgs().openRemoveContributionDialog({ kbNumber: currentNum, contribNumber: btn.getAttribute("data-q-origin-remove"), onRemoved: function () { load(); } }); });
      });
      host.querySelectorAll("[data-q-remote-grant]").forEach(function (btn) {
        btn.addEventListener("click", function () { btn.disabled = true; giveRemoteGrant(btn.getAttribute("data-q-remote-grant")).then(function () { btn.disabled = false; }); });
      });
      host.querySelectorAll("[data-q-reject-worldview]").forEach(function (btn) {
        btn.addEventListener("click", function () { btn.disabled = true; review(btn.getAttribute("data-q-reject-worldview"), { action: "reject", reason: "wrong_knowledge_type" }); });
      });
      host.querySelectorAll("[data-q-reject]").forEach(function (btn) {
        btn.addEventListener("click", function () { dlgs().openRejectContributionDialog({ kbNumber: currentNum, contribNumber: btn.getAttribute("data-q-reject"), onRejected: function () { load(); } }); });
      });
      host.querySelectorAll("[data-q-auto-deny]").forEach(function (btn) {
        btn.addEventListener("click", function () { setAutoDenial(btn.getAttribute("data-q-auto-deny"), true, btn); });
      });

      var grantForm = host.querySelector("#kb-remote-collab-form");
      if (grantForm) grantForm.addEventListener("submit", function (ev) {
        ev.preventDefault();
        var input = host.querySelector("#kb-remote-collab-actor");
        if (!grantForm.reportValidity()) return;
        giveRemoteGrant(input.value.trim()).then(function (ok) { if (ok) input.value = ""; });
      });

      var msetSeedsHost = host.querySelector("#mset-seeds-host");
      var initialMsetSeeds = Array.isArray(view.kb && view.kb.seed_entities)
        ? view.kb.seed_entities.filter(function (s) { return s && typeof s === "object" && s.type && s.name; })
        : [];
      msetSeedPicker = null;
      if (msetSeedsHost && root.ClaireConsoleUI && typeof root.ClaireConsoleUI.mountEntityPicker === "function") {
        msetSeedPicker = root.ClaireConsoleUI.mountEntityPicker(msetSeedsHost, {
          idPrefix: "mset-seeds",
          label: t("kb.dlg.field_seeds"),
          hint: t("kb.dlg.seed_picker_hint"),
          placeholder: t("kb.dlg.seed_picker_placeholder"),
          maxItems: 20,
          initialItems: initialMsetSeeds,
          fetchOptions: function (q) {
            return ui().request("/api/seed-entities/search?scope=shared&kb=" + encodeURIComponent(currentNum) + "&q=" + encodeURIComponent(String(q || "").trim()) + "&limit=25").then(function (res) {
              return (res.ok && res.data && Array.isArray(res.data.entities)) ? res.data.entities : [];
            });
          },
          formatOptionBadge: function (item) {
            return item && item.source ? t("kb.dlg.seed_source." + item.source) : "";
          },
          formatChipMeta: function (item) {
            return item && Array.isArray(item.aliases) && item.aliases.length ? t("kb.dlg.seed_aliases_meta", { aliases: item.aliases.slice(0, 3).join(", ") }) : "";
          },
          labels: seedPickerLabels()
        });
      }

      var form = host.querySelector("#kb-manage-settings-form");
      if (form) form.addEventListener("submit", function (ev) {
        ev.preventDefault();
        if (!form.reportValidity()) return;
        var picked = msetSeedPicker ? msetSeedPicker.getItems() : initialMsetSeeds;
        var seeds = picked.map(function (x) { return { type: x.type, name: x.name }; });
        if (seeds.length > 20) return;
        var body = { label: host.querySelector("#mset-label").value.trim(), description: host.querySelector("#mset-desc").value.trim(), seed_entities: seeds, join_policy: host.querySelector("#mset-policy").value };
        ui().request(kbUrl(currentNum), { method: "PATCH", body: body }).then(function (r) {
          if (!r.ok) { fail(r); return; }
          ui().toast(t("console.js.kb.saved"), "ok");
          load();
        });
      });
      // The knowledge type has its own dialog: a change takes the knowledge base out of its themes (design Section 8.1).
      var typeBtn = host.querySelector("#kb-type-btn");
      if (typeBtn) typeBtn.addEventListener("click", function () {
        dlgs().openKnowledgeTypeDialog({ kbNumber: currentNum, kbLabel: view.kb.label, current: view.kb.effective_knowledge_type || view.kb.knowledge_type, isAdmin: isAdmin, onChanged: function () { load(); } });
      });
      var archiveBtn = host.querySelector("#kb-archive-btn");
      if (archiveBtn) archiveBtn.addEventListener("click", function () {
        ui().request(kbUrl(currentNum), { method: "PATCH", body: { state: view.kb.state === "archived" ? "active" : "archived" } }).then(function (r) {
          if (!r.ok) { fail(r); return; }
          load();
        });
      });
      var deleteBtn = host.querySelector("#kb-delete-btn");
      if (deleteBtn) deleteBtn.addEventListener("click", function () {
        dlgs().openDeleteKbDialog({
          kbNumber: currentNum,
          kbLabel: view.kb.label,
          onDeleted: function () {
            if (embedded && isAdmin && root.ClaireSyndicationMediation && typeof root.ClaireSyndicationMediation.openOversight === "function") {
              root.ClaireSyndicationMediation.openOversight();
            } else {
              window.location.assign(isAdmin ? "/syndication?stage=contribute&tab=oversight" : "/settings/kb");
            }
          }
        });
      });
      var scribeTermBtn = host.querySelector("#kb-scribe-terminate-btn");
      if (scribeTermBtn && root.ClaireScribeTimeline && typeof root.ClaireScribeTimeline.openTerminateScribeDialog === "function") {
        scribeTermBtn.addEventListener("click", function () {
          root.ClaireScribeTimeline.openTerminateScribeDialog({
            kbNumber: currentNum,
            kbLabel: view.kb.label,
            onTerminated: function () { load(); }
          });
        });
      }
      var webhookAddBtn = host.querySelector("#kb-webhook-add-btn");
      if (webhookAddBtn) {
        webhookAddBtn.addEventListener("click", function () {
          openWebhookFormDialog(null);
        });
      }
      var bulkHost = host.querySelector("#kb-bulk-contrib-picker");
      var bulkCtrl = null;
      if (bulkHost && dlgs() && typeof dlgs().mountContributorPicker === "function") {
        bulkCtrl = dlgs().mountContributorPicker(bulkHost, { idPrefix: "kb-bulk-contrib", excludeKbNumber: currentNum });
      }
      var bulkBtn = host.querySelector("#kb-bulk-add-submit");
      if (bulkBtn && bulkCtrl) {
        bulkBtn.addEventListener("click", function () {
          var accounts = bulkCtrl.getContributorAccounts();
          var copyKbs = bulkCtrl.getCopyKbNumbers();
          if (!accounts.length && !copyKbs.length) return;
          bulkBtn.disabled = true;
          ui().request(kbUrl(currentNum, "members/bulk"), {
            method: "POST",
            body: { contributor_accounts: accounts, copy_members_from_kbs: copyKbs, role: bulkCtrl.getRole() }
          }).then(function (r) {
            bulkBtn.disabled = false;
            if (!r.ok) { fail(r); return; }
            var d = r.data || {};
            ui().toast(t("console.js.kb.bulk_add_done", {
              added: (d.added || []).length,
              updated: (d.updated || []).length,
              skipped: (d.skipped || []).length
            }), "ok");
            load();
          });
        });
      }
      var casesScribeHost = host.querySelector("#kb-cases-scribe-host");
      if (casesScribeHost && root.ClaireScribeTimeline && typeof root.ClaireScribeTimeline.mount === "function") {
        root.ClaireScribeTimeline.mount(casesScribeHost, {
          kbNumber: currentNum,
          kb: view.kb,
          wrapCard: true,
          isModerator: Boolean(isAdmin || (view && view.kb && view.kb.role === "moderator")),
          onStateChanged: function () { load(); }
        });
      }
      var bundleBtn = host.querySelector("#kb-bundle-btn");
      if (bundleBtn) bundleBtn.addEventListener("click", function () {
        var box = host.querySelector("#kb-bundle-result");
        bundleBtn.disabled = true;
        box.innerHTML = '<p class="hint claire-hint">' + esc(t("console.js.kb.bundle_making")) + "</p>";
        ui().request(kbUrl(currentNum, "support/graph-bundle"), { method: "POST", body: {} }).then(function (r) {
          bundleBtn.disabled = false;
          if (!r.ok || !r.data || !r.data.token) { box.innerHTML = '<div class="claire-note warn"><span>' + esc(ui().errorText(r)) + "</span></div>"; return; }
          var b = r.data;
          // The download address of the token is at the root of the server; it needs no sign-in.
          box.innerHTML = '<p class="hint claire-hint" data-kb-bundle-counts>' + esc(t("console.js.kb.bundle_made", { documents: b.documents_count, entities: b.entities_count, relations: b.relations_count, contributions: b.contributions_count, expires: dateText(Date.parse(b.expires_at) / 1000) })) + "</p>" +
            '<div class="console-actions claire-actions"><a class="pref-btn pref-btn-accent claire-btn pri" id="kb-bundle-download" href="/support/graph-bundle/' + encodeURIComponent(b.token) + '" download>' + ui().icon("download") + " " + esc(t("console.js.kb.bundle_download")) + "</a></div>";
        });
      });

      if (bound) return;
      bound = true;
      host.addEventListener("click", function (ev) {
        var item = ev.target && ev.target.closest ? ev.target.closest("[data-menu-action]") : null;
        if (!item) return;
        var action = item.getAttribute("data-menu-action");
        var value = item.getAttribute("data-menu-value");
        if (action === "remove") dlgs().openRemoveContributionDialog({ kbNumber: currentNum, contribNumber: value, onRemoved: function () { load(); } });
        else if (action === "hide" || action === "unhide" || action === "stop_updates" || action === "restart_updates") review(value, { action: action });
        else if (action === "retry") {
          ui().request(kbUrl(currentNum, "contributions/" + encodeURIComponent(value) + "/retry"), { method: "POST", body: {} }).then(function (r) {
            if (!r.ok) { fail(r); return; }
            load();
          });
        }
        else if (action === "mem_approve") memberChange(value, { action: "approve" });
        else if (action === "mem_ban") memberChange(value, { action: "ban" });
        else if (action === "mem_remove") memberChange(value, { action: "remove" });
        else if (action === "mem_collab") memberChange(value, { role: "collaborator" });
        else if (action === "mem_member") memberChange(value, { role: "member" });
        else if (action === "mem_mod_give" || action === "mem_mod_remove") {
          ui().request("/api/admin/kb/" + encodeURIComponent(currentNum) + "/moderators/" + encodeURIComponent(value), { method: action === "mem_mod_give" ? "PUT" : "DELETE" }).then(function (r) {
            if (!r.ok) { fail(r); return; }
            load();
          });
        }
      });
    }

    host._kbManageCtrl = {
      update: function (nextBs) {
        embedded = !!(nextBs && nextBs.embedded_in_syndication);
        isAdmin = !!(nextBs && nextBs.is_admin);
        var nextNum = String((nextBs && nextBs.kb_number) || "");
        var nextTab = resolveInitialManageTab(manageTabs, nextBs);
        var tabChanged = nextTab && nextTab !== activeTab;
        if (tabChanged) activeTab = nextTab;
        if ((nextNum && nextNum !== currentNum) || (!view && !loading)) {
          if (nextNum) currentNum = nextNum;
          selectedPending = null;
          selectedSource = "";
          load();
          return;
        }
        if (tabChanged) {
          var tabBtn = host.querySelector('#kb-manage-tabs [role="tab"][data-tab="' + activeTab + '"]');
          if (tabBtn && tabBtn.getAttribute("aria-selected") !== "true") tabBtn.click();
          else draw();
        }
      }
    };

    load();
  }

  root.ClaireConsoleKb = {
    mountManage: renderSettingsKbManage
  };

  function parseBootstrap() {
    var el = document.getElementById("console-bootstrap");
    if (!el || !el.textContent) return {};
    try { return JSON.parse(el.textContent); } catch (_) { return {}; }
  }

  function boot() {
    var bs = parseBootstrap();
    var kbHost = document.getElementById("settings-kb-host");
    if (kbHost && bs.section === "kb" && bs.area === "settings") renderSettingsKb(kbHost, bs);
    var manageHost = document.getElementById("settings-kb-manage-host");
    if (manageHost && bs.section === "kb_manage") renderSettingsKbManage(manageHost, bs);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
  else boot();
})(window);

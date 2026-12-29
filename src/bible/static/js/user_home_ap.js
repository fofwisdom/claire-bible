/* User Home ActivityPub Profile, Summary, and Conditional Proposal B Controller */
(function () {
  "use strict";

  var tr = function (key, params) {
    if (window.ClaireI18n && typeof window.ClaireI18n.t === "function") {
      return window.ClaireI18n.t(key, params);
    }
    return typeof window.tr === "function" ? window.tr(key, params) : key;
  };

  var esc = function (s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  };

  var icon = function (name) {
    return window.ClaireIcons && typeof window.ClaireIcons.svg === "function" ? window.ClaireIcons.svg(name) : "";
  };

  var LANG_RE = /^[A-Za-z]{2,3}(-[A-Za-z0-9]{1,8})*$/;
  var MAX_THREAD_POLLS = 10;
  var MAX_PROFILE_FIELDS = 4;
  var FIELD_URL_RE = /https?:\/\/[^\s<>"']+/g;
  var FOLLOW_POLL_DELAYS = [400, 1000, 2500, 5000, 10000, 20000, 30000];
  var HYDRATE_POLL_DELAYS = [2500, 6000];

  var state = {
    mode: "workspace",
    username: "",
    actor: null,
    kbSummary: null,
    // The answer of the server: account tells if the viewer has an account of this server (Section 5.4 of the design). null: not known.
    viewer: null,
    items: [],
    total: 0,
    nextMaxId: null,
    kind: "all",
    loading: false,
    mobileTab: "timeline",
    loadedKey: "",
    // The key of the workspace home load that is in flight ("" when there is none), and the number of the newest load.
    loadingKey: "",
    loadSeq: 0,
    threadPostId: null,
    threadOriginPostId: null,
    threadData: null,
    threadLoading: false,
    threadError: false,
    threadTimer: null,
    threadPolls: 0,
    threadOpenFrames: {},
    threadRequestSeq: 0,
    blocks: null,
    blocksLoaded: false,
    // The author edits or deletes the own note of the open thread (the plain text comes in actions.note of the thread).
    noteEditing: false,
    noteDeleteArmed: false,
    noteBusy: false,
    connectionsTab: null,
    connectionsOriginStat: null,
    connectionsSearch: "",
    connectionsSel: -1,
    connectionsArmed: null,
    connectionsBusy: {},
    connectionsStatus: null,
    connectionsLists: { followers: null, following: null },
    followPollTimer: null,
    followPollStep: 0,
    pendingFollowIris: {},
    optimisticFollowIris: {},
    hydratePollTimer: null,
    hydratePollStep: 0,
    // ActivityPub Sidebar, Custom Lists, Saved Views, Conversations, Activity, Quotes, Blocks, and Inline Lookup state
    activeView: "own-posts",
    activeListId: null,
    activeSavedId: null,
    activeTag: "",
    activeAuthor: "",
    activeAuthorName: "",
    unreadOnly: false,
    visibilityFilter: "",
    excludeReplies: false,
    saveViewOpen: false,
    typesExpanded: false,
    mediumRightOpen: false,
    followingState: "accepted",
    sidebarCounts: null,
    lists: [],
    savedViews: [],
    quickFollowing: [],
    sidebarLoadedKey: "",
    conversations: [],
    conversationsNextMaxId: null,
    conversationsConfirmDeleteId: null,
    activityItems: [],
    activityNextMaxId: null,
    activityFilter: "all",
    quotesData: { requests: [], authorizations: [], counts: { pending: 0, approved: 0 } },
    quotesFilter: "all",
    quotesConfirmRevokeId: null,
    listMembersCache: {},
    blocksList: { items: [], total: 0, nextMaxId: null, loaded: false },
    lookupOpen: false,
    lookupTarget: "",
    lookupData: null,
    fedThreadItemId: null,
    fedThreadData: null,
    fedThreadLoading: false,
    dmThreadConvId: null,
    dmThreadConv: null,
    quickReplyBusy: false,
    toastText: "",
    toastTimer: null,
    drawer: null,
    itemIndex: {},
    timelineReqSeq: 0
  };

  function apiBaseUrl(path) {
    if (typeof window.apiUrl === "function") return window.apiUrl(path);
    var meta = document.querySelector('meta[name="claire-api-base"]');
    var base = (meta && meta.getAttribute("content")) || "";
    if (!base || base === "__CLAIRE_API_BASE__") base = "";
    return base.replace(/\/$/, "") + "/" + path.replace(/^\//, "");
  }

  function webUrl(value) {
    var text = String(value || "");
    return /^https?:\/\//i.test(text) ? text : null;
  }

  function safeFrameUrl(value) {
    var text = String(value || "");
    return /^(\/|https?:\/\/)/i.test(text) ? text : null;
  }

  function safeMediaUrl(value) {
    var text = String(value || "").trim();
    return /^(\/|https?:\/\/)/i.test(text) ? text : null;
  }

  function actorAvatarUrl(actor) {
    if (!actor) return null;
    return safeMediaUrl(actor.avatar && typeof actor.avatar === "object" ? actor.avatar.url : actor.avatar_url);
  }

  function actorHeaderUrl(actor) {
    if (!actor) return null;
    return safeMediaUrl(actor.header && typeof actor.header === "object" ? actor.header.url : actor.header_url);
  }

  function avatarHtml(opts) {
    var o = opts || {};
    var tag = o.tag === "span" ? "span" : "div";
    var cls = esc(o.className || "uh-avatar");
    var initial = esc(o.initial || "C");
    var url = safeMediaUrl(o.url);
    if (url) {
      return "<" + tag + ' class="' + cls + ' has-img" aria-hidden="true">'
        + '<img src="' + esc(url) + '" alt="" loading="lazy" decoding="async" data-uh-avatar-img/>'
        + '<span class="uh-avatar-fallback" hidden>' + initial + "</span>"
        + "</" + tag + ">";
    }
    return "<" + tag + ' class="' + cls + '" aria-hidden="true">' + initial + "</" + tag + ">";
  }

  function handleMediaError(img) {
    if (!img || img.tagName !== "IMG") return;
    if (img.hasAttribute("data-uh-avatar-img")) {
      var box = img.parentElement;
      img.remove();
      if (box) {
        box.classList.remove("has-img");
        var fallback = box.querySelector(".uh-avatar-fallback");
        if (fallback) fallback.hidden = false;
      }
    } else if (img.hasAttribute("data-uh-banner-img")) {
      var banner = img.closest(".uh-profile-banner");
      var card = img.closest(".uh-profile-card");
      if (banner) banner.remove();
      if (card) card.classList.remove("has-banner");
    }
  }

  function formatFieldValueHtml(value) {
    var text = String(value == null ? "" : value);
    var out = "";
    var cursor = 0;
    FIELD_URL_RE.lastIndex = 0;
    var match;
    while ((match = FIELD_URL_RE.exec(text)) !== null) {
      var index = match.index;
      var raw = match[0];
      var trailing = "";
      while (raw.length > 0 && /[.,;:!?)]$/.test(raw)) {
        if (raw.charAt(raw.length - 1) === ")" && ((raw.match(/\(/g) || []).length >= (raw.match(/\)/g) || []).length)) {
          break;
        }
        trailing = raw.slice(-1) + trailing;
        raw = raw.slice(0, -1);
      }
      out += esc(text.slice(cursor, index));
      var linked = false;
      try {
        var parsed = new URL(raw);
        if (parsed.protocol === "http:" || parsed.protocol === "https:") {
          out += '<a href="' + esc(parsed.href) + '" target="_blank" rel="nofollow noopener noreferrer me" translate="no">' + esc(raw) + "</a>" + esc(trailing);
          linked = true;
        }
      } catch (_) {}
      if (!linked) {
        out += esc(match[0]);
      }
      cursor = index + match[0].length;
    }
    return out + esc(text.slice(cursor));
  }

  function profileFieldsHtml(actor) {
    var raw = actor && Array.isArray(actor.fields) ? actor.fields.slice(0, MAX_PROFILE_FIELDS) : [];
    var rows = raw.filter(function (f) {
      return f && typeof f.name === "string" && f.name.trim();
    }).map(function (f) {
      return '<div class="uh-pf-row">'
        + '<dt class="uh-pf-name">' + esc(f.name.trim()) + "</dt>"
        + '<dd class="uh-pf-val">' + formatFieldValueHtml(f.value || "") + "</dd>"
        + "</div>";
    }).join("");
    if (!rows) return "";
    return '<dl class="uh-profile-fields" aria-label="' + esc(tr("home.profile.links_label")) + '">' + rows + "</dl>";
  }

  function nameInitial(person) {
    var src = ((person && (person.name || person.display_name || person.handle || person.username)) || "C").trim();
    return src ? src.slice(0, 2) : "C";
  }

  function segmentsPlainText(segments) {
    if (typeof segments === "string") return segments;
    if (!Array.isArray(segments)) return "";
    return segments.map(function (para) {
      if (!Array.isArray(para)) return "";
      return para.map(function (seg) {
        var text = seg && seg.text ? String(seg.text) : "";
        return text === "\n" ? " " : text;
      }).join("");
    }).filter(Boolean).join(" ");
  }

  function langAttrValue(tag) {
    var clean = tag && LANG_RE.test(String(tag)) ? String(tag) : "";
    return ' lang="' + esc(clean) + '"';
  }

  function isBareUrlText(text) {
    var t = String(text || "").trim();
    if (!t || /\s/.test(t)) return false;
    return /^(?:https?:\/\/|www\.|[a-z0-9-]+(?:\.[a-z0-9-]+)+\/)/i.test(t);
  }

  function markBareUrlLinks(rootEl) {
    if (!rootEl || typeof rootEl.querySelectorAll !== "function") return;
    rootEl.querySelectorAll("a[href]").forEach(function (a) {
      if (a.classList.contains("mention") || a.classList.contains("hashtag") || a.classList.contains("xref")) return;
      if (isBareUrlText(a.textContent)) a.classList.add("cb-prose-url");
    });
  }

  function markBareUrlHtml(safeHtml) {
    if (!safeHtml || String(safeHtml).toLowerCase().indexOf("<a") === -1) return safeHtml;
    var holder = document.createElement("template");
    holder.innerHTML = String(safeHtml);
    markBareUrlLinks(holder.content);
    return holder.innerHTML;
  }

  function segmentsHtml(entry) {
    var langAttr = langAttrValue(entry && entry.language);
    var paras = Array.isArray(entry.text) ? entry.text : [];
    var html = paras.map(function (para) {
      if (!Array.isArray(para)) return "";
      var inner = para.map(function (seg) {
        var text = String((seg && seg.text) || "");
        var href = seg && seg.href ? webUrl(seg.href) : null;
        if (href) {
          var cls = isBareUrlText(text) ? ' class="cb-prose-url"' : "";
          return '<a href="' + esc(href) + '"' + cls + ' target="_blank" rel="nofollow noopener noreferrer">' + esc(text) + "</a>";
        }
        if (text === "\n") return "<br>";
        return esc(text);
      }).join("");
      return "<p>" + inner + "</p>";
    }).join("");
    return '<div class="uh-post-body cb-prose"' + langAttr + ">" + html + "</div>";
  }

  function leadMentionsRowHtml(entry) {
    var MF = window.ClaireMentionField;
    if (!MF || !Array.isArray(entry.lead_mentions) || !entry.lead_mentions.length) return "";
    return MF.rowHtml(entry.lead_mentions, tr);
  }

  function formatDate(ts) {
    if (typeof ts !== "number" || !isFinite(ts)) return tr("home.kb_summary.none");
    return window.ClaireTime.date(ts);
  }

  function formatTimeHtml(ts, kind) {
    if (typeof ts !== "number" || !isFinite(ts)) return "";
    if (window.ClaireTime && typeof window.ClaireTime.html === "function") {
      return window.ClaireTime.html(ts, kind || "dateTime");
    }
    return "<time>" + esc(formatDate(ts)) + "</time>";
  }

  // The server cleans post HTML with nh3; DOMPurify is the second wall. Without DOMPurify it fails closed: the HTML is parsed in an inert document (DOMParser runs no script and loads nothing) and only its text is shown.
  function sanitizeHtml(raw) {
    var htmlStr = String(raw || "");
    if (window.DOMPurify && typeof window.DOMPurify.sanitize === "function") {
      return window.DOMPurify.sanitize(htmlStr);
    }
    return "<p>" + esc(new DOMParser().parseFromString(htmlStr, "text/html").body.textContent || "") + "</p>";
  }

  // A post whose first paragraph starts with mentions shows them as a row of chips above the text (mention_field.js, owner request 2026-12-02). The HTML is sanitized before. Gives {row, body}: the caller puts the row above a content warning too (owner decision 2026-12-02).
  function postBodyHtml(safeHtml, lang) {
    var attr = langAttrValue(lang);
    var MF = window.ClaireMentionField;
    if (!MF) return { row: "", body: '<div class="uh-post-body cb-prose"' + attr + ">" + markBareUrlHtml(safeHtml) + "</div>" };
    var holder = document.createElement("template");
    holder.innerHTML = safeHtml;
    var lead = MF.splitHtml(holder.content);
    markBareUrlLinks(holder.content);
    return { row: lead.length ? MF.rowHtml(lead, tr) : "", body: '<div class="uh-post-body cb-prose"' + attr + ">" + holder.innerHTML + "</div>" };
  }

  // --- Translation of a post (static/js/translation.js) ---
  // The control of a post and the text that a translation changes are in slots (elements without a box). A change of one translation makes only the slots of that post again: the reply panel, the edit form, and an open frame of the post stay.

  // The translated fields of a post while its translation shows, else null.
  function translatedFields(object) {
    var api = window.ClaireTranslation;
    return api && object ? api.fieldsFor(object, "post") : null;
  }

  // The lang attribute of a translated text: the language that the translation has.
  function translatedLangAttr(fields) {
    var tag = fields && fields.target_language ? String(fields.target_language) : "";
    return LANG_RE.test(tag) ? ' lang="' + esc(tag) + '"' : "";
  }

  // The slot of the control of a post. It has the address and the language of the post, thus fillTranslationControl() makes the control again without the data of the post.
  function translationControlSlotHtml(object, language) {
    var api = window.ClaireTranslation;
    if (!api || !object) return "";
    var lang = language && LANG_RE.test(String(language)) ? String(language) : "";
    return '<span class="tr-slot" data-tr-slot="control" data-tr-for="' + esc(object) + '" data-tr-lang="' + esc(lang) + '">' + api.controlHtml({ object: object, part: "post", language: lang || null }) + "</span>";
  }

  // The slot of the text of a post. view: "card" (a post of the timeline), "focus" (the selected post of the thread), or "node" (a parent or a reply of the thread).
  function translationBodySlotHtml(view, object, html) {
    if (!window.ClaireTranslation || !object) return html;
    return '<div class="tr-slot" data-tr-slot="body" data-tr-view="' + view + '" data-tr-for="' + esc(object) + '">' + html + "</div>";
  }

  function translationSlots() {
    var list = [];
    ["home-ap-timeline", "home-ap-thread"].forEach(function (id) {
      var host = document.getElementById(id);
      if (host) Array.prototype.push.apply(list, host.querySelectorAll("[data-tr-slot]"));
    });
    return list;
  }

  // The control slot that had the focus when its button went away (a request runs): the button that comes back gets the focus again.
  var translationFocusSlot = null;

  function fillTranslationControl(slot) {
    var api = window.ClaireTranslation;
    if (!api) return;
    var hadFocus = slot.contains(document.activeElement);
    slot.innerHTML = api.controlHtml({ object: slot.getAttribute("data-tr-for"), part: "post", language: slot.getAttribute("data-tr-lang") || null });
    var button = slot.querySelector("button");
    var focusIsFree = !document.activeElement || document.activeElement === document.body;
    if (button && (hadFocus || (translationFocusSlot === slot && focusIsFree))) button.focus({ preventScroll: true });
    if (button || !hadFocus) {
      if (translationFocusSlot === slot) translationFocusSlot = null;
    } else {
      translationFocusSlot = slot;
    }
  }

  // The post of a text slot: the data that made it.
  function translationSource(view, object) {
    if (view === "card") return state.items.find(function (item) { return item.object_url === object; }) || null;
    var data = state.threadData;
    if (!data) return null;
    if (view === "focus") return data.post && data.post.object_url === object ? data.post : null;
    var entries = (Array.isArray(data.ancestors) ? data.ancestors : []).concat(Array.isArray(data.replies) ? data.replies : []);
    return entries.find(function (entry) { return entry && entry.iri === object; }) || null;
  }

  // The post whose translation control has the focus in a container (its address), or null. A new draw of the container gives the focus back with focusTranslationControl().
  function focusedTranslationObject(container) {
    var active = document.activeElement;
    var slot = active && active.closest && container.contains(active) ? active.closest('[data-tr-slot="control"]') : null;
    return slot ? slot.getAttribute("data-tr-for") : null;
  }

  function focusTranslationControl(container, object) {
    if (!object) return;
    Array.prototype.some.call(container.querySelectorAll('[data-tr-slot="control"]'), function (slot) {
      var button = slot.getAttribute("data-tr-for") === object ? slot.querySelector("button") : null;
      if (button) button.focus({ preventScroll: true });
      return Boolean(button);
    });
  }

  function observeTranslations(root) {
    if (window.ClaireTranslation && root) window.ClaireTranslation.observe(root);
  }

  // The translation module calls this for each change of the translation of a post (a request starts or ends, or the reader changes between the original and the translation).
  function refreshTranslatedPost(object) {
    translationSlots().forEach(function (slot) {
      if (slot.getAttribute("data-tr-for") !== object) return;
      if (slot.getAttribute("data-tr-slot") === "control") {
        fillTranslationControl(slot);
        return;
      }
      var view = slot.getAttribute("data-tr-view");
      var source = translationSource(view, object);
      if (!source) return;
      // An open content warning stays open.
      var warning = slot.querySelector("details.uh-cw");
      var wasOpen = Boolean(warning && warning.open);
      slot.innerHTML = view === "node" ? threadNodeBodyHtml(source) : postBodySectionHtml(source);
      warning = slot.querySelector("details.uh-cw");
      if (warning && wasOpen) warning.open = true;
    });
    // The poll of the thread compares the parents with the HTML of the last draw: that HTML has the new text now.
    var ancEl = document.querySelector("#home-ap-thread .uh-th-ancestors");
    if (ancEl && ancEl.hasAttribute("data-uh-rendered") && state.threadData) ancEl.setAttribute("data-uh-rendered", threadAncestorsHtml(state.threadData.ancestors));
    observeTranslations(document.getElementById("home-ap-timeline"));
    observeTranslations(document.getElementById("home-ap-thread"));
  }

  // The state of the reader arrived: each post gets its control.
  function refreshTranslationControls() {
    translationSlots().forEach(function (slot) {
      if (slot.getAttribute("data-tr-slot") === "control") fillTranslationControl(slot);
    });
    observeTranslations(document.getElementById("home-ap-timeline"));
    observeTranslations(document.getElementById("home-ap-thread"));
  }

  // One request for the state of the reader, when the page knows that the viewer has an account of this server. A visitor gets no control, and no request goes out.
  var translationStarted = false;
  function startTranslation() {
    var api = window.ClaireTranslation;
    if (!api || translationStarted || !isSignedInViewer()) return;
    translationStarted = true;
    api.configure({ onChange: function (object, part) { if (!part || part === "post") refreshTranslatedPost(object); } });
    api.load().then(refreshTranslationControls);
  }

  function panelControls(id) {
    return Array.prototype.slice.call(document.querySelectorAll('[aria-controls="' + id + '"]'));
  }

  function closeInlinePanel(id, restoreFocus) {
    var panel = document.getElementById(id);
    if (!panel || panel.hidden) return false;
    panel.hidden = true;
    var openers = panelControls(id);
    openers.forEach(function (btn) { btn.setAttribute("aria-expanded", "false"); });
    if (restoreFocus && openers[0] && typeof openers[0].focus === "function") openers[0].focus();
    return true;
  }

  function openInlinePanel(id, focusId) {
    var panel = document.getElementById(id);
    if (!panel) return;
    if (!panel.hidden) {
      closeInlinePanel(id, true);
      return;
    }
    closeInlinePanel(id === "uh-inline-note-panel" ? "uh-inline-follow-panel" : "uh-inline-note-panel", false);
    panel.hidden = false;
    panelControls(id).forEach(function (btn) { btn.setAttribute("aria-expanded", "true"); });
    var focusEl = focusId ? document.getElementById(focusId) : null;
    if (focusEl && typeof focusEl.focus === "function") focusEl.focus();
  }

  // The language options of the new-note form. The first option ("Automatic") is in the page and sends no language. The other options are the preferred languages of the signed-in account: `languages` of GET /api/me is the list that applies (the own list, else the server default language). The page has no other source of this list, thus the form asks one time, when it opens first.
  var noteLanguagesLoaded = false;

  function languageOptionLabel(tag) {
    var name = "";
    try {
      name = new Intl.DisplayNames([document.documentElement.lang || "en"], { type: "language", fallback: "none" }).of(tag) || "";
    } catch (e) {
      name = "";
    }
    return name ? name + " (" + tag + ")" : tag;
  }

  function loadNoteLanguages() {
    var select = document.getElementById("uh-note-lang");
    if (!select || noteLanguagesLoaded) return;
    noteLanguagesLoaded = true;
    fetch("/api/me", { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (r) { return r.ok ? r.json() : Promise.reject(new Error("me " + r.status)); })
      .then(function (me) {
        (Array.isArray(me && me.languages) ? me.languages : []).forEach(function (tag) {
          if (typeof tag !== "string" || !LANG_RE.test(tag)) return;
          var option = document.createElement("option");
          option.value = tag;
          option.textContent = languageOptionLabel(tag);
          select.appendChild(option);
        });
      })
      // The next opening of the form asks again.
      .catch(function () { noteLanguagesLoaded = false; });
  }

  function avatarInitial(actor) {
    var src = (actor.display_name || actor.username || "C").trim();
    return src ? src.slice(0, 2) : "C";
  }

  function currentAuthScope() {
    if (window.ClaireApp && typeof window.ClaireApp.authScope === "string") return window.ClaireApp.authScope;
    if (document.body && document.body.dataset && document.body.dataset.authScope) return document.body.dataset.authScope;
    return typeof window.AUTH_SCOPE === "string" ? window.AUTH_SCOPE : "";
  }

  function isSignedInViewer() {
    return Boolean((state.viewer && state.viewer.account === true) || (state.mode === "workspace" && currentAuthScope() === "owner"));
  }

  function findUserBlock(actorIri, handle) {
    return (state.blocks || []).find(function (b) {
      return (actorIri && (b.actor_iri === actorIri || b.request === actorIri)) || (handle && b.request === handle);
    }) || null;
  }

  function loadUserBlocks() {
    if (!isSignedInViewer() || state.blocksLoaded) return Promise.resolve();
    state.blocksLoaded = true;
    return fetch("/api/account/federation/blocks?limit=80", { credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (data) {
        if (data && Array.isArray(data.items)) {
          state.blocks = data.items;
          if (state.threadData) renderThreadBody(state.threadData, true);
        } else if (state.blocks === null) {
          state.blocks = [];
        }
      })
      .catch(function () {
        if (state.blocks === null) state.blocks = [];
      });
  }

  function notifyUserMod(message, tone) {
    if (window.ClaireUi && typeof window.ClaireUi.toast === "function") {
      window.ClaireUi.toast(message, tone || "ok");
      return;
    }
    var slot = document.querySelector("#home-ap-thread .uh-th-status-slot");
    if (slot) slot.innerHTML = '<div class="uh-th-note" role="status">' + esc(message) + "</div>";
  }

  function openUserReportDialog(targetIri, objectIri, label) {
    if (!isSignedInViewer() || !targetIri) return;
    var dlg = document.getElementById("uh-report-dialog");
    if (!dlg) {
      dlg = document.createElement("dialog");
      dlg.id = "uh-report-dialog";
      dlg.className = "uh-dialog";
      dlg.setAttribute("closedby", "any");
      dlg.setAttribute("aria-labelledby", "uh-report-dialog-title");
      dlg.innerHTML =
        '<form id="uh-report-form" class="uh-dialog-form">'
        + '<div class="uh-dialog-head">'
        + '<h2 id="uh-report-dialog-title">' + esc(tr("synd.report.title")) + "</h2>"
        + '<button type="button" data-uh-report-close class="uh-btn sm" aria-label="' + esc(tr("common.action.cancel")) + '">' + icon("close") + "</button>"
        + "</div>"
        + '<p id="uh-report-target-label" class="uh-th-origin"></p>'
        + '<p class="uh-th-origin">' + esc(tr("synd.report.note")) + "</p>"
        + '<label class="uh-dialog-label" for="uh-report-content">' + esc(tr("synd.report.content_label")) + "</label>"
        + '<textarea id="uh-report-content" class="uh-dialog-textarea" rows="4" maxlength="1000" placeholder="' + esc(tr("synd.report.content_placeholder")) + '"></textarea>'
        + '<p id="uh-report-msg" class="uh-th-origin" role="status"></p>'
        + '<div class="uh-dialog-foot">'
        + '<button type="button" data-uh-report-close class="uh-btn sm">' + esc(tr("common.action.cancel")) + "</button>"
        + '<button type="submit" id="uh-report-submit" class="uh-btn sm pri">' + esc(tr("synd.report.submit")) + "</button>"
        + "</div>"
        + "</form>";
      document.body.appendChild(dlg);
      dlg.addEventListener("click", function (ev) {
        if (ev.target.closest("[data-uh-report-close]")) dlg.close("cancel");
      });
      dlg.querySelector("#uh-report-form").addEventListener("submit", function (ev) {
        ev.preventDefault();
        var target = dlg.dataset.activeReportTarget || "";
        var obj = dlg.dataset.activeReportObject || "";
        var contentEl = document.getElementById("uh-report-content");
        var msgEl = document.getElementById("uh-report-msg");
        var submitBtn = document.getElementById("uh-report-submit");
        var content = contentEl ? contentEl.value.trim() : "";
        if (!target) return;
        if (submitBtn) submitBtn.disabled = true;
        if (msgEl) msgEl.textContent = tr("synd.report.sending");
        fetch("/api/federation/reports", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify({ target: target, object_iris: obj ? [obj] : [], content: content || null })
        }).then(function (r) {
          return r.json().catch(function () { return {}; }).then(function (body) { return { ok: r.ok, status: r.status, body: body || {} }; });
        }).then(function (res) {
          if (submitBtn) submitBtn.disabled = false;
          if (!res.ok) {
            var code = res.body && res.body.error;
            if (msgEl) msgEl.textContent = ["own_domain", "blocked_domain", "invalid_target", "invalid_content"].indexOf(code) >= 0 ? tr("synd.report.error." + code) : tr("synd.error.request", { error: String(code || ("HTTP " + res.status)) });
            return;
          }
          dlg.close("confirm");
          notifyUserMod(tr("synd.report.sent"), "ok");
        }).catch(function () {
          if (submitBtn) submitBtn.disabled = false;
          if (msgEl) msgEl.textContent = tr("synd.error.request", { error: "network_error" });
        });
      });
    }
    dlg.dataset.activeReportTarget = targetIri;
    dlg.dataset.activeReportObject = objectIri || "";
    var targetLabelEl = document.getElementById("uh-report-target-label");
    var contentEl = document.getElementById("uh-report-content");
    var msgEl = document.getElementById("uh-report-msg");
    var submitBtn = document.getElementById("uh-report-submit");
    if (targetLabelEl) targetLabelEl.textContent = tr("synd.report.target_label", { target: label || targetIri });
    if (contentEl) contentEl.value = "";
    if (msgEl) msgEl.textContent = "";
    if (submitBtn) submitBtn.disabled = false;
    dlg.showModal();
    if (contentEl) contentEl.focus();
  }

  function isOwnerHome() {
    return state.mode === "workspace" && currentAuthScope() === "owner";
  }

  function canViewCollections() {
    return isOwnerHome() || !Boolean(state.actor && state.actor.hide_collections);
  }

  function statCounterHtml(key, count) {
    var i18nKey = key === "posts" ? "home.profile.posts" : (key === "following" ? "home.profile.following" : "home.profile.followers");
    var marker = "\u0000";
    var parts = esc(tr(i18nKey, { count: marker })).split(marker);
    var before = (parts[0] || "").trim();
    var after = (parts[1] || "").trim();
    var inner = (before ? '<span class="uh-stat-label">' + before + "</span>" : "")
      + "<strong>" + esc(String(count)) + "</strong>"
      + (after ? '<span class="uh-stat-label">' + after + "</span>" : "");
    if (key !== "posts" && !canViewCollections()) {
      return '<span class="uh-stat is-static" data-uh-stat-static="' + key + '">' + inner + '<span class="uh-stat-lock" aria-hidden="true">' + icon("lock") + '</span><span class="sr-only">' + esc(tr("home.connections.private_list")) + "</span></span>";
    }
    var expanded = state.connectionsTab === key ? "true" : "false";
    return '<button type="button" class="uh-stat" data-uh-stat="' + key + '" aria-expanded="' + expanded + '" aria-controls="home-ap-connections">' + inner + "</button>";
  }

  function statsRowInnerHtml(actor) {
    var joinedText = actor && actor.activated_at ? tr("home.profile.joined", { date: formatDate(actor.activated_at) }) : "";
    return statCounterHtml("posts", (actor && actor.outbox_count) || 0)
      + statCounterHtml("following", (actor && actor.following_count) || 0)
      + statCounterHtml("followers", (actor && actor.followers_count) || 0)
      + (joinedText ? '<span class="uh-joined">' + esc(joinedText) + "</span>" : "");
  }

  function syncProfileCounters() {
    var el = document.querySelector("#home-ap-profile .uh-stats-inline");
    if (el && state.actor) {
      el.innerHTML = statsRowInnerHtml(state.actor);
    }
    renderSidebarNav();
  }

  function showToast(message) {
    state.toastText = String(message || "");
    if (state.toastTimer) {
      window.clearTimeout(state.toastTimer);
      state.toastTimer = null;
    }
    var toastEl = document.getElementById("uh-status-toast");
    if (toastEl) {
      toastEl.textContent = state.toastText;
      toastEl.hidden = !state.toastText;
    }
    if (state.toastText) {
      state.toastTimer = window.setTimeout(function () {
        state.toastText = "";
        var el = document.getElementById("uh-status-toast");
        if (el) { el.textContent = ""; el.hidden = true; }
      }, 3200);
    }
  }

  function isReadingStreamView(view) {
    if (!isOwnerHome()) return false;
    return view !== "own-posts" && view !== "following" && view !== "followers" && view !== "posts-stats";
  }

  function activeViewTitle() {
    var v = state.activeView || "own-posts";
    if (v === "fed-home") return tr("home.sidebar.fed_home");
    if (v === "own-posts") {
      if (!isOwnerHome() && state.kind && state.kind !== "all") {
        var vk = { note: "home.sidebar.type_note", article: "home.sidebar.type_article", pinned: "home.sidebar.type_pinned", media: "home.sidebar.type_media", poll: "home.sidebar.type_poll" }[state.kind];
        if (vk) return tr(vk);
      }
      return isOwnerHome() ? tr("home.sidebar.own_posts") : tr("home.timeline.title");
    }
    if (v === "mentions") return tr("home.sidebar.mentions");
    if (v === "conversations") return tr("home.conversations.title");
    if (v === "bookmarks") return tr("home.sidebar.bookmarks");
    if (v === "activity") return tr("home.activity.title");
    if (v === "facet-note") return tr("home.sidebar.type_note");
    if (v === "facet-article") return tr("home.sidebar.type_article");
    if (v === "facet-pinned") return tr("home.sidebar.type_pinned");
    if (v === "facet-media") return tr("home.sidebar.type_media");
    if (v === "facet-poll") return tr("home.sidebar.type_poll");
    if (v === "facet-boost") return tr("home.sidebar.type_boost");
    if (v === "facet-fav") return tr("home.sidebar.type_fav");
    if (v === "list") {
      var lst = state.lists.find(function (l) { return String(l.id) === String(state.activeListId); });
      return lst ? lst.title : tr("home.sidebar.group_lists");
    }
    if (v === "saved") {
      var sv = state.savedViews.find(function (s) { return String(s.id) === String(state.activeSavedId); });
      return sv ? sv.title : tr("home.sidebar.group_views");
    }
    if (v === "tag") return state.activeTag ? ("#" + state.activeTag) : tr("home.sidebar.group_tags");
    if (v === "actor") return tr("home.filters.active_actor", { name: state.activeAuthorName || state.activeAuthor || "" });
    if (v === "quotes") return tr("home.quotes.title");
    if (v === "blocks") return tr("home.blocks.title");
    if (v === "following") return tr("home.sidebar.following");
    if (v === "followers") return tr("home.sidebar.followers");
    if (v === "posts-stats") return tr("home.sidebar.posts_stats");
    return tr("home.timeline.title");
  }

  function activeViewIcon() {
    var map = {
      "fed-home": "home",
      "own-posts": "user",
      "mentions": "comment",
      "conversations": "mail",
      "bookmarks": "bookmark",
      "activity": "bell",
      "facet-note": "edit",
      "facet-article": "doc",
      "facet-pinned": "pin",
      "facet-media": "image",
      "facet-poll": "chart",
      "facet-boost": "repeat",
      "facet-fav": "heart",
      "list": "list",
      "saved": "layers",
      "tag": "tag",
      "actor": "user",
      "quotes": "quote",
      "blocks": "block"
    };
    return map[state.activeView] || "rss";
  }

  function getHomeStage() {
    return document.getElementById("home-stage") || document.querySelector(".home-stage");
  }

  function updateStickyGeometry() {
    var stage = getHomeStage();
    if (!stage) return;
    var stageH = stage.clientHeight || Math.max(400, (window.innerHeight || 900) - 52);
    stage.style.setProperty("--uh-stage-h", Math.round(stageH) + "px");
    var kb = stage.querySelector(".home-b-kb");
    if (kb) {
      var kbH = kb.offsetHeight || 0;
      if (kbH > 0) {
        var topOffset = Math.min(16, Math.round(stageH - kbH - 20));
        kb.style.setProperty("--uh-kb-sticky-top", topOffset + "px");
      } else {
        kb.style.setProperty("--uh-kb-sticky-top", "16px");
      }
    }
  }

  function scheduleStickyGeometry() {
    window.requestAnimationFrame(updateStickyGeometry);
  }

  function buildSidebarCtx() {
    var scope = document.querySelector(".home-b-scope");
    var sb = window.ClaireUserHomeSidebar;
    var actor = state.actor || {};
    var isOwner = isOwnerHome();
    var isRail = sb && typeof sb.syncRailState === "function" ? sb.syncRailState(scope) : false;
    return {
      isOwner: isOwner,
      isRail: isRail,
      actor: actor,
      stats: {
        posts: actor.outbox_count || 0,
        following: actor.following_count,
        followers: actor.followers_count
      },
      kbPublic: Boolean(state.kbSummary && state.kbSummary.is_public),
      activeView: state.activeView,
      activeOwnKind: state.kind || "all",
      activeListId: state.activeListId,
      activeSavedId: state.activeSavedId,
      activeTag: state.activeTag,
      activeAuthor: state.activeAuthor,
      counts: state.sidebarCounts || {},
      lists: state.lists,
      savedViews: state.savedViews,
      quickFollowing: state.quickFollowing,
      typesExpanded: state.typesExpanded
    };
  }

  function renderSidebarNav() {
    var el = document.getElementById("uh-ap-sidebar");
    var sb = window.ClaireUserHomeSidebar;
    if (!el || !sb || !state.actor) return;
    sb.renderSidebar(el, buildSidebarCtx());
    var narrowLabel = document.getElementById("uh-narrow-view-label");
    if (narrowLabel) narrowLabel.textContent = activeViewTitle();
  }

  function loadOwnerSidebarMeta(force) {
    if (!isOwnerHome() || !state.actor) return;
    var key = String(state.actor.username || state.actor.actor_url || "owner");
    if (!force && state.sidebarLoadedKey === key) return;
    state.sidebarLoadedKey = key;
    var getJson = function (url) {
      return fetch(url, { cache: "no-store", credentials: "same-origin", headers: { Accept: "application/json" } })
        .then(function (r) { return r.ok ? r.json() : null; })
        .catch(function () { return null; });
    };
    Promise.all([
      getJson("/api/federation/timeline?limit=1"),
      getJson("/api/federation/lists"),
      getJson("/api/federation/saved-views"),
      getJson("/api/federation/following?state=accepted&limit=10")
    ]).then(function (results) {
      if (!isOwnerHome()) return;
      if (results[0] && results[0].counts) state.sidebarCounts = results[0].counts;
      if (results[1] && Array.isArray(results[1].lists)) state.lists = results[1].lists;
      if (results[2] && Array.isArray(results[2].views)) state.savedViews = results[2].views;
      if (results[3] && Array.isArray(results[3].items)) state.quickFollowing = results[3].items;
      renderSidebarNav();
      if (state.activeView === "list" || state.activeView === "saved") renderTimeline();
    });
  }

  function composeHooks() {
    return {
      ownActor: function () { return state.actor; },
      ticker: function (msg) { showToast(msg); },
      refresh: function () {
        state.loadedKey = "";
        loadOwnerSidebarMeta(true);
        fetchWorkspaceHome(true);
        if (state.activeView !== "own-posts") fetchActiveView(false);
      },
      renderClient: function () { renderTimeline(); },
      applyItem: function () { fetchActiveView(false); },
      removed: function () {
        loadOwnerSidebarMeta(true);
        fetchActiveView(false);
      }
    };
  }

  function openCompose(options) {
    var sb = window.ClaireUserHomeSidebar;
    if (!sb || !isOwnerHome()) return false;
    return sb.openComposeModal(options || { mode: "new" }, composeHooks());
  }

  function toggleSidebarRail() {
    var sb = window.ClaireUserHomeSidebar;
    var scope = document.querySelector(".home-b-scope");
    if (!sb || !scope) return;
    if (typeof sb.closeRailFlyout === "function") sb.closeRailFlyout();
    var nextRail = !sb.isEffectiveRail(scope);
    sb.writeRailPref(nextRail ? "1" : "0");
    sb.syncRailState(scope);
    renderSidebarNav();
    scheduleStickyGeometry();
    if (typeof window.drawHomeMiniMap === "function") {
      window.requestAnimationFrame(function () {
        window.setTimeout(function () { window.drawHomeMiniMap(); }, 180);
      });
    }
  }

  function setMediumRight(open) {
    state.mediumRightOpen = Boolean(open);
    renderSidebarNav();
  }

  function renderProfileCard() {
    var host = document.getElementById("home-ap-profile");
    if (!host) return;
    var actor = state.actor;
    var kb = state.kbSummary;
    if (!actor) {
      host.hidden = true;
      host.replaceChildren();
      return;
    }
    host.hidden = false;
    var isOwner = isOwnerHome();

    // Owner reading streams collapse profile header to a slim identity strip (no duplicate counters or duplicate compose button).
    if (isOwner && isReadingStreamView(state.activeView)) {
      var avaUrl = actorAvatarUrl(actor);
      var slimAva = avaUrl
        ? '<span class="uh-slim-ava"><img src="' + esc(avaUrl) + '" alt=""/></span>'
        : '<span class="uh-slim-ava" aria-hidden="true">' + esc(avatarInitial(actor)) + "</span>";
      host.innerHTML =
        '<div class="uh-slim-strip">'
        + '<button type="button" class="uh-slim-main" data-uh-nav-view="own-posts">'
        + slimAva
        + '<span class="uh-slim-text">'
        + '<span class="uh-slim-name">' + esc(actor.display_name || "") + "</span>"
        + '<span class="uh-slim-handle">' + esc(actor.handle || "") + "</span>"
        + "</span>"
        + "</button>"
        + '<div class="uh-slim-actions">'
        + '<button type="button" class="uh-btn sm" data-uh-nav-view="own-posts">' + icon("user") + "<span>" + esc(tr("home.sidebar.back_to_profile")) + "</span></button>"
        + "</div>"
        + "</div>";
      return;
    }

    var discoverChip = actor.discoverable
      ? '<span class="uh-chip kb">' + icon("globe") + esc(tr("home.profile.discoverable")) + "</span>"
      : '<span class="uh-chip warn">' + icon("lock") + esc(tr("home.profile.private_discovery")) + "</span>";
    var kbChip = kb
      ? (kb.is_public
          ? '<span class="uh-chip kb">' + icon("book") + esc(tr("home.profile.kb_public")) + "</span>"
          : '<span class="uh-chip warn">' + icon("lock") + esc(tr("home.profile.kb_private")) + "</span>")
      : "";
    // Owner Compose CTA lives once in the Left Sidebar (#uh-new-note-btn); no duplicate CTA in the profile card.
    var actions = isOwner
      ? '<a class="uh-btn" href="/account/profile">' + icon("settings") + esc(tr("home.profile.edit")) + "</a>"
      : '<button type="button" class="uh-btn ap" id="uh-follow-btn" aria-expanded="false" aria-controls="uh-inline-follow-panel">' + icon("user-plus") + esc(tr("home.profile.follow")) + "</button>";
    var bioHtml = actor.summary
      ? '<p class="uh-bio">' + esc(actor.summary) + "</p>"
      : (isOwner ? '<p class="uh-bio-empty">' + esc(tr("home.profile.bio_empty")) + "</p>" : "");

    var bannerUrl = actorHeaderUrl(actor);
    var bannerHtml = bannerUrl
      ? '<div class="uh-profile-banner"><img src="' + esc(bannerUrl) + '" alt="" loading="lazy" decoding="async" data-uh-banner-img/></div>'
      : "";
    var fieldsHtml = profileFieldsHtml(actor);
    var cardClass = "uh-profile-card" + (bannerHtml ? " has-banner" : "");

    host.innerHTML =
      '<div class="' + cardClass + '">'
      + bannerHtml
      + '<div class="uh-profile-body">'
      + '<div class="uh-profile-top">'
      + '<div class="uh-identity">'
      + avatarHtml({ tag: "div", className: "uh-avatar", url: actorAvatarUrl(actor), initial: avatarInitial(actor) })
      + '<div class="uh-id-main">'
      + '<div class="uh-name-row">'
      + '<h1 class="uh-display-name">' + esc(actor.display_name) + "</h1>"
      + '<span class="uh-chip ap">' + icon("share") + "ActivityPub</span>"
      + discoverChip
      + kbChip
      + "</div>"
      + '<div class="uh-handle-row">'
      + '<code class="uh-handle-code profile-handle">' + esc(actor.handle) + "</code>"
      + '<button type="button" class="uh-btn sm" id="uh-copy-handle-btn" data-uh-copy="' + esc(actor.handle) + '">' + icon("copy") + "<span>" + esc(tr("home.profile.copy_handle")) + "</span></button>"
      + "</div>"
      + "</div>"
      + "</div>"
      + '<div class="uh-profile-actions">' + actions + "</div>"
      + "</div>"
      + bioHtml
      + fieldsHtml
      + '<div class="uh-profile-meta">'
      + '<div class="uh-stats-inline">'
      + statsRowInnerHtml(actor)
      + "</div>"
      + "</div>"
      + "</div>"
      + "</div>";
  }

  function renderKbSummaryCard() {
    if (state.mode !== "standalone") return;
    var el = document.getElementById("uh-private-kb-summary");
    var kb = state.kbSummary;
    if (!el || !kb) return;
    var badge = kb.is_public
      ? '<span class="uh-chip kb">' + esc(tr("home.kb_summary.public")) + "</span>"
      : '<span class="uh-chip warn">' + esc(tr("home.kb_summary.private")) + "</span>";
    var stats = [
      tr("home.kb_summary.documents", { count: kb.documents || 0 }),
      tr("home.kb_summary.entities", { count: kb.entities || 0 }),
      tr("home.kb_summary.relations", { count: kb.relations || 0 }),
      tr("home.kb_summary.last_ingest", { time: formatDate(kb.last_ingest_at) })
    ].join(" · ");
    var labelEl = el.querySelector("[data-uh-kb-label]");
    var badgeEl = el.querySelector("[data-uh-kb-badge]");
    var statsEl = el.querySelector("[data-uh-kb-stats]");
    if (labelEl) labelEl.textContent = kb.label || tr("home.kb_summary.title");
    if (badgeEl) badgeEl.innerHTML = badge;
    if (statsEl) statsEl.textContent = stats;
  }

  // Each post (a note or a document) has the same two actions with its permalink: open, and copy link (PERMALINK_UNIFICATION_DESIGN.md U10).
  function postLinksHtml(item) {
    if (!item.share_url) return "";
    return '<span class="uh-post-links">'
      + '<a class="uh-btn sm" data-uh-open-post href="' + esc(item.share_url) + '">' + icon("external") + esc(tr("home.timeline.open")) + "</a>"
      + '<button type="button" class="uh-btn sm" data-uh-copy-link="' + esc(item.share_url) + '">' + icon("link") + esc(tr("home.timeline.copy_link")) + "</button>"
      + "</span>";
  }

  // The controls of a post (Section 5 of the design): the shared module draws them. Without the module the post shows its counters only.
  function interactionsHtml(item, actor, isFed) {
    var api = window.ClaireApInteractions;
    var replyCount = typeof item.replies === "number" ? item.replies : 0;
    // The handle of the author is the first mention chip of a reply. The owner does not mention the own account, but does mention remote federated authors.
    var ownActorIri = state.actor && state.actor.actor_url ? String(state.actor.actor_url) : "";
    var isOwnAuthor = isFed
      ? Boolean(ownActorIri && actor && actor.iri && String(actor.iri) === ownActorIri)
      : (state.mode === "workspace" && currentAuthScope() === "owner");
    if (api) return api.barHtml({ object_iri: item.object_url, replies: replyCount, likes: item.likes || 0, announces: item.announces || 0, quotes: item.quotes || 0, quote_policy: item.quote_policy, author: actor.display_name || actor.handle || "", author_handle: isOwnAuthor ? "" : (actor.handle || "") });
    return '<div class="uh-post-stats">'
      + '<span class="uh-post-stat">' + icon("comment") + esc(tr("home.timeline.replies", { count: replyCount })) + "</span>"
      + '<span class="uh-post-stat">' + icon("heart") + esc(tr("home.timeline.likes", { count: item.likes || 0 })) + "</span>"
      + '<span class="uh-post-stat">' + icon("repeat") + esc(tr("home.timeline.boosts", { count: item.announces || 0 })) + "</span>"
      + '<span class="uh-post-stat">' + icon("quote") + esc(tr("home.timeline.quotes", { count: item.quotes || 0 })) + "</span>"
      + "</div>";
  }

  // The state of the viewer for the posts of the page: one request for the posts that have no state yet.
  function loadInteractionStates(items) {
    var api = window.ClaireApInteractions;
    if (!api) return;
    var objects = (items || []).map(function (item) { return item.object_url; }).filter(Boolean);
    if (objects.length) api.load(objects, state.viewer);
  }

  function postBodySectionHtml(item) {
    // The translation of the post, while it shows: its fields replace the original ones.
    var shown = translatedFields(item.object_url);
    var langAttr = translatedLangAttr(shown);
    var itemLangAttr = langAttrValue(item.language);
    if (item.kind === "Article") {
      var title = shown && shown.name ? shown.name : item.title;
      var summaryText = shown && shown.plain_text ? shown.plain_text : item.summary_text;
      var summaryLang = summaryText !== item.summary_text && shown ? langAttrValue(shown.target_language) : itemLangAttr;
      return (
        '<div class="uh-article-card">'
        + '<h3 class="uh-article-title"' + (title !== item.title ? langAttr : "") + ">" + esc(title || "") + "</h3>"
        + (summaryText ? '<p class="uh-article-summary cb-prose cb-prose-clamp"' + summaryLang + ">" + esc(summaryText) + "</p>" : "")
        + '<div class="uh-article-links">'
        + (item.source_type ? '<span class="uh-chip">' + esc(item.source_type) + "</span>" : "")
        + "</div>"
        + "</div>"
      );
    }
    var safeContent = postBodyHtml(sanitizeHtml(item.content_html), item.language);
    // The translated text comes without the mentions at its start: the mention row of the original stays, and the translated text gets no second split.
    var body = shown && shown.content_html ? '<div class="uh-post-body cb-prose"' + langAttrValue(shown.target_language) + ">" + markBareUrlHtml(sanitizeHtml(shown.content_html)) + "</div>" : safeContent.body;
    if (item.sensitive) {
      var warning = shown && shown.summary ? shown.summary : item.cw_summary;
      return (
        safeContent.row
        + '<details class="uh-cw"><summary>'
        + esc(tr("home.timeline.cw_prefix", { summary: warning || "" }))
        + "</summary>" + body + "</details>"
      );
    }
    return safeContent.row + body;
  }

  function replyContextHtml(item) {
    var replyTo = item.reply_to;
    if (!replyTo) return "";
    if (replyTo.own === true) {
      return '<div class="uh-rp-context"><span class="uh-rp-context-line uh-self-mark">↳ ' + esc(tr("home.timeline.continues")) + "</span></div>";
    }
    if (replyTo.state === "available") {
      var author = replyTo.author || {};
      var handle = author.handle || author.name || replyTo.iri || "";
      var marker = "\u0000";
      var linkHtml = '<a href="?post=' + esc(encodeURIComponent(String(item.id))) + '" data-uh-open-thread="' + esc(item.id) + '">' + esc(handle) + "</a>";
      var labelHtml = esc(tr("home.timeline.reply_to", { handle: marker })).split(marker).join(linkHtml);
      var excerpt = replyTo.text ? '<div class="uh-rp-parent cb-prose cb-prose-clamp"' + langAttrValue(replyTo.language) + ">" + esc(replyTo.text) + "</div>" : "";
      return '<div class="uh-rp-context"><span class="uh-rp-context-line">↩ ' + labelHtml + "</span>" + excerpt + "</div>";
    }
    return '<div class="uh-rp-context"><span class="uh-rp-context-line">↩ ' + esc(tr("home.timeline.reply_plain")) + '</span><div class="uh-rp-parent is-gone">' + esc(tr("home.timeline.parent_unavailable")) + "</div></div>";
  }

  function replyPreviewHtml(item) {
    var list = Array.isArray(item.reply_preview) ? item.reply_preview : [];
    if (!list.length) return "";
    var minis = list.slice(0, 2).map(function (r) {
      var author = r.author || {};
      var authorAvatar = safeMediaUrl(author.avatar_url) || (state.actor && author.iri === state.actor.actor_url ? actorAvatarUrl(state.actor) : null);
      var timeHtml = formatTimeHtml(r.published, "relative");
      var previewText = r.sensitive ? (r.summary ? tr("home.timeline.cw_prefix", { summary: r.summary }) : tr("home.timeline.cw_prefix", { summary: "" })) : segmentsPlainText(r.text);
      return (
        '<div class="uh-rp-mini">'
        + avatarHtml({ tag: "span", className: "uh-ava sm", url: authorAvatar, initial: nameInitial(author) })
        + '<div class="uh-rp-mini-body">'
        + "<b>" + esc(author.name || author.handle || "") + "</b>"
        + (author.handle || timeHtml ? " <span>" + esc(author.handle || "") + (author.handle && timeHtml ? " · " : "") + timeHtml + "</span>" : "")
        + (r.sensitive ? "<p>" : '<p class="cb-prose cb-prose-clamp"' + langAttrValue(r.language) + ">") + esc(previewText) + "</p>"
        + "</div>"
        + "</div>"
      );
    }).join("");
    var total = typeof item.replies === "number" ? item.replies : list.length;
    return (
      '<div class="uh-rp-preview">'
      + minis
      + '<button type="button" class="uh-rp-more" data-uh-open-thread="' + esc(item.id) + '">' + esc(tr("home.timeline.replies_all", { count: total })) + "</button>"
      + "</div>"
    );
  }

  function mediaGalleryHtml(mediaList, sensitive) {
    if (!Array.isArray(mediaList) || !mediaList.length) return "";
    var tiles = mediaList.map(function (m) {
      if (!m) return "";
      var kind = String(m.kind || (String(m.media_type || "").split("/")[0]) || "image").toLowerCase();
      var src = safeMediaUrl(m.url);
      var poster = safeMediaUrl(m.poster_url);
      var alt = String(m.alt_text || m.name || "");
      var inner = "";
      if (!src) {
        inner = '<div class="uh-tl-empty">' + esc(tr("home.post.media_unavailable")) + "</div>";
      } else if (kind === "video") {
        inner = '<video controls preload="metadata"' + (poster ? ' poster="' + esc(poster) + '"' : "") + '><source src="' + esc(src) + '"' + (m.media_type ? ' type="' + esc(m.media_type) + '"' : "") + "/></video>";
      } else if (kind === "audio") {
        inner = '<audio controls preload="metadata"><source src="' + esc(src) + '"' + (m.media_type ? ' type="' + esc(m.media_type) + '"' : "") + "/></audio>";
      } else {
        inner = '<img src="' + esc(src) + '" alt="' + esc(alt) + '" loading="lazy" decoding="async"/>';
      }
      var altBadge = (alt && kind === "image")
        ? '<span class="uh-media-alt-badge" title="' + esc(alt) + '">ALT</span>'
        : "";
      var cover = sensitive && kind !== "audio"
        ? '<button type="button" class="uh-media-cover" data-uh-media-reveal="1">' + esc(tr("home.post.media_sensitive")) + "</button>"
        : "";
      return '<div class="uh-media-tile' + (sensitive && kind !== "audio" ? " is-sensitive" : "") + '">' + inner + altBadge + cover + "</div>";
    }).filter(Boolean).join("");
    if (!tiles) return "";
    return '<div class="uh-media-grid' + (mediaList.length > 1 ? " is-multi" : "") + '">' + tiles + "</div>";
  }

  function pollTimeLeftText(poll) {
    if (!poll) return "";
    if (poll.expired || poll.closed) return tr("home.post.poll_closed");
    var end = poll.expires_at ? Date.parse(poll.expires_at) : (typeof poll.end_time === "number" ? poll.end_time * 1000 : NaN);
    if (!isFinite(end)) return tr("home.post.poll_open");
    var diffSec = Math.max(0, Math.round((end - Date.now()) / 1000));
    if (diffSec <= 0) return tr("home.post.poll_closed");
    if (diffSec >= 86400) return tr("home.post.poll_left_days", { count: Math.ceil(diffSec / 86400) });
    if (diffSec >= 3600) return tr("home.post.poll_left_hours", { count: Math.ceil(diffSec / 3600) });
    return tr("home.post.poll_left_minutes", { count: Math.max(1, Math.ceil(diffSec / 60)) });
  }

  function pollHtml(poll, item, isFed) {
    if (!poll || !Array.isArray(poll.options) || !poll.options.length) return "";
    var ownVotes = Array.isArray(poll.own_votes) ? poll.own_votes : [];
    var expired = Boolean(poll.expired || poll.closed);
    var canVote = Boolean(isOwnerHome() && isFed && item.id && !expired && !ownVotes.length);
    var totalVotes = typeof poll.votes_count === "number" ? poll.votes_count : poll.options.reduce(function (s, o) { return s + (Number(o.votes_count || o.votes || 0)); }, 0);
    var multiple = Boolean(poll.multiple);
    var body = "";

    if (canVote) {
      var inputType = multiple ? "checkbox" : "radio";
      var groupName = "uh-poll-" + esc(String(item.id));
      body = '<div class="uh-poll-opts">'
        + poll.options.map(function (opt, idx) {
          var label = (opt && (opt.title || opt.name)) || "";
          return '<label class="uh-poll-opt-label"><input type="' + inputType + '" name="' + groupName + '" value="' + idx + '"/><span>' + esc(label) + "</span></label>";
        }).join("")
        + "</div>";
    } else {
      body = '<div class="uh-poll-opts">'
        + poll.options.map(function (opt, idx) {
          var label = (opt && (opt.title || opt.name)) || "";
          var votes = Number((opt && (opt.votes_count != null ? opt.votes_count : opt.votes)) || 0);
          var pct = totalVotes > 0 ? Math.round((votes / totalVotes) * 100) : 0;
          var isOwn = ownVotes.indexOf(idx) >= 0;
          return '<div class="uh-poll-res' + (isOwn ? " is-own" : "") + '">'
            + '<span class="uh-poll-bar" style="width:' + pct + '%"></span>'
            + "<span>" + (isOwn ? icon("check") + " " : "") + esc(label) + "</span>"
            + '<span class="uh-poll-pct">' + pct + "%</span>"
            + "</div>";
        }).join("")
        + "</div>";
    }

    var metaParts = [tr("home.post.poll_votes", { count: totalVotes })];
    if (typeof poll.voters_count === "number") metaParts.push(tr("home.post.poll_voters", { count: poll.voters_count }));
    metaParts.push(pollTimeLeftText(poll));

    return '<div class="uh-poll" data-uh-poll-item="' + esc(String(item.id || "")) + '">'
      + body
      + '<div class="uh-poll-foot">'
      + "<span>" + esc(metaParts.join(" · ")) + "</span>"
      + (canVote ? '<button type="button" class="uh-btn sm pri" data-uh-poll-vote="' + esc(String(item.id)) + '">' + esc(tr("home.post.poll_vote")) + "</button>" : "")
      + "</div>"
      + "</div>";
  }

  function hashtagsRowHtml(tags) {
    if (!Array.isArray(tags) || !tags.length) return "";
    return '<div class="uh-tag-row">'
      + tags.slice(0, 8).map(function (tag) {
        var name = String(typeof tag === "string" ? tag : (tag && tag.name) || "").replace(/^#/, "").trim();
        if (!name) return "";
        return '<button type="button" class="uh-tag-chip" data-uh-nav-tag="' + esc(name) + '">#' + esc(name) + "</button>";
      }).filter(Boolean).join("")
      + "</div>";
  }

  function quoteStateLabel(rawState) {
    var st = String(rawState || "pending").toLowerCase();
    var keyMap = {
      pending: "home.quotes.state_pending",
      approved: "home.quotes.state_approved",
      refused: "home.quotes.state_refused",
      rejected: "home.quotes.state_refused",
      revoked: "home.quotes.state_revoked"
    };
    return keyMap[st] ? tr(keyMap[st]) : st;
  }

  function visibilityChipHtml(vis) {
    if (!vis || vis === "public") return "";
    var key = "home.post.vis_" + vis;
    var label = tr(key);
    if (label === key) return "";
    var cls = vis === "direct" ? " warn" : (vis === "followers" ? " ap" : "");
    return '<span class="uh-chip' + cls + '">' + esc(label) + "</span>";
  }

  function postItemHtml(item) {
    var isFed = Boolean(item && item._source === "fed");
    var actor = isFed ? (item.author || {}) : (state.actor || {});
    var displayName = isFed ? (actor.name || actor.handle || actor.iri || "") : (actor.display_name || "");
    var handle = actor.handle || "";
    var avaUrl = isFed ? safeMediaUrl(actor.avatar_url || actor.icon) : actorAvatarUrl(actor);
    var avaInitial = isFed ? nameInitial(actor) : avatarInitial(actor);
    var objIri = item.object_url || item.object_iri || "";
    var itemKey = (isFed ? "fed:" : "own:") + String(item.id);
    state.itemIndex[itemKey] = item;

    var isArticle = (item.kind === "Article" || item.type === "Article");
    var kindChip = isArticle
      ? '<span class="uh-chip kb">' + icon("book") + esc(tr("home.timeline.kind_article")) + "</span>"
      : '<span class="uh-chip ap">' + icon("comment") + esc(tr("home.timeline.kind_note")) + "</span>";
    var pinnedChip = (item.pinned || item.pinned_at != null || (item.note && (item.note.pinned || item.note.pinned_at != null)))
      ? '<span class="uh-chip kb">' + icon("pin") + esc(tr("home.post.pinned")) + "</span>"
      : "";
    var visChip = visibilityChipHtml(item.visibility || (item.note && item.note.visibility));
    var langChip = item.language ? '<span class="uh-chip">' + esc(item.language) + "</span>" : "";
    var editedChip = item.edited_at ? '<span class="uh-chip">' + esc(tr("home.timeline.edited")) + "</span>" : "";
    var translateHtml = objIri ? translationControlSlotHtml(objIri, item.language) : "";

    var bodyInner = "";
    if (isFed) {
      var leadRow = leadMentionsRowHtml(item);
      var itemLang = langAttrValue(item.language);
      var fedBodyBlock = "";
      if (Array.isArray(item.segments) && item.segments.length) {
        fedBodyBlock = segmentsHtml({ text: item.segments, language: item.language });
      } else {
        var fedHtml = item.content_html
          ? sanitizeHtml(item.content_html)
          : (item.text ? String(item.text).split(/\n{2,}/).filter(Boolean).map(function (para) { return "<p>" + esc(para).replace(/\n/g, "<br/>") + "</p>"; }).join("") : "");
        if (fedHtml) fedBodyBlock = '<div class="uh-post-body cb-prose"' + itemLang + ">" + markBareUrlHtml(fedHtml) + "</div>";
      }
      if (isArticle && item.name) {
        bodyInner = '<div class="uh-article-card"><h3 class="uh-article-title">' + esc(item.name) + "</h3>"
          + (item.summary ? '<p class="uh-article-summary cb-prose cb-prose-clamp"' + itemLang + ">" + esc(item.summary) + "</p>" : "")
          + fedBodyBlock
          + "</div>";
      } else if (item.sensitive || (item.summary && !isArticle)) {
        bodyInner = leadRow + '<details class="uh-cw"><summary>' + esc(tr("home.timeline.cw_prefix", { summary: item.summary || "" })) + "</summary>" + (fedBodyBlock || ('<div class="uh-post-body cb-prose"' + itemLang + "></div>")) + "</details>";
      } else {
        bodyInner = leadRow + (fedBodyBlock || ('<div class="uh-post-body cb-prose"' + itemLang + "></div>"));
      }
      if (objIri) bodyInner = translationBodySlotHtml("card", objIri, bodyInner);
    } else {
      bodyInner = translationBodySlotHtml("card", objIri, postBodySectionHtml(item));
    }

    var mediaHtml = mediaGalleryHtml(item.media, Boolean(item.sensitive));
    var pollBlock = pollHtml(item.poll, item, isFed);
    var tagsHtml = hashtagsRowHtml(item.tags);
    var replyHtml = isFed ? "" : replyContextHtml(item);
    var previewHtml = isFed ? "" : replyPreviewHtml(item);
    var quoteHtml = item.quote && item.quote.iri
      ? '<div class="uh-quote-box' + (item.quote.state === "pending" ? " pending" : "") + '">'
        + esc(tr("home.timeline.quote_label", { state: quoteStateLabel(item.quote.state || "pending") }))
        + ": <code>" + esc(item.quote.iri) + "</code></div>"
      : "";

    var boostBanner = "";
    if (isFed && item.announced_by) {
      var booster = typeof item.announced_by === "string" ? item.announced_by : (item.announced_by.name || item.announced_by.handle || item.announced_by.iri || "");
      if (booster) {
        boostBanner = '<div class="uh-boost-banner">' + icon("repeat") + "<span>" + esc(tr("home.post.boosted_by", { actor: booster })) + "</span></div>";
      }
    }

    var unreadToggle = "";
    if (isFed && isOwnerHome()) {
      var isUnread = Boolean(item.unread);
      unreadToggle = '<button type="button" class="uh-unread-btn" data-uh-toggle-unread="' + esc(String(item.id)) + '" data-uh-unread-val="' + (isUnread ? "1" : "0") + '" title="' + esc(tr(isUnread ? "home.filters.toggle_read" : "home.filters.toggle_unread")) + '" aria-label="' + esc(tr(isUnread ? "home.filters.toggle_read" : "home.filters.toggle_unread")) + '"><span class="uh-unread-dot' + (isUnread ? "" : " is-read") + '"></span></button>';
    }

    var moreBtn = '<button type="button" class="uh-btn sm" data-uh-post-menu="' + esc(itemKey) + '" aria-haspopup="menu" title="' + esc(tr("home.menu.more")) + '" aria-label="' + esc(tr("home.menu.more")) + '">' + icon("more") + "</button>";

    var interactionItem = isFed
      ? {
          object_url: objIri,
          replies: typeof item.replies_count === "number" ? item.replies_count : (item.replies || 0),
          likes: typeof item.favourites_count === "number" ? item.favourites_count : (item.likes || 0),
          announces: typeof item.boosts_count === "number" ? item.boosts_count : (item.announces || 0),
          quotes: item.quotes || 0,
          quote_policy: item.quote_policy || "public"
        }
      : item;
    var interactionActor = isFed ? { iri: actor.iri || "", display_name: displayName, handle: handle } : actor;
    var isCurrent = (!isFed && state.threadPostId !== null && String(item.id) === String(state.threadPostId))
      || (isFed && state.fedThreadItemId !== null && String(item.id) === String(state.fedThreadItemId));
    var dataAttr = isFed
      ? ' data-uh-fed-id="' + esc(String(item.id)) + '"'
      : ' data-uh-post-id="' + esc(String(item.id)) + '"';
    var timeTs = item.published_at || item.received_at || item.created_at;

    return (
      '<article class="uh-post is-clickable' + (isCurrent ? " is-current" : "") + (isFed && item.unread ? " is-unread" : "") + '"' + dataAttr + ' tabindex="0"' + (isCurrent ? ' aria-current="true"' : "") + ">"
      + boostBanner
      + '<div class="uh-post-meta">'
      + avatarHtml({ tag: "span", className: "uh-ava xs", url: avaUrl, initial: avaInitial })
      + (isFed && isOwnerHome() && actor.iri
          ? '<button type="button" class="uh-post-author" style="background:none;border:0;padding:0;cursor:pointer;font:inherit;color:inherit" data-uh-nav-author="' + esc(actor.iri) + '" data-uh-author-name="' + esc(displayName) + '">' + esc(displayName) + "</button>"
          : '<span class="uh-post-author">' + esc(displayName) + "</span>")
      + (handle ? "<span>" + esc(handle) + "</span>" : "")
      + "<span>·</span>"
      + "<time>" + esc(formatDate(timeTs)) + "</time>"
      + pinnedChip
      + visChip
      + editedChip
      + kindChip
      + langChip
      + translateHtml
      + unreadToggle
      + "</div>"
      + replyHtml
      + bodyInner
      + mediaHtml
      + pollBlock
      + tagsHtml
      + previewHtml
      + quoteHtml
      + '<div class="uh-post-foot">'
      + (objIri ? interactionsHtml(interactionItem, interactionActor, isFed) : "")
      + (!isFed ? '<span class="uh-chip">' + esc(tr("home.timeline.quote_policy", { policy: item.quote_policy || "public" })) + "</span>" : "")
      + (!isFed ? postLinksHtml(item) : "")
      + moreBtn
      + "</div>"
      + "</article>"
    );
  }

  function renderConversationsCard() {
    var rows = state.conversations.length
      ? state.conversations.map(function (c) {
          var cid = String(c.id || "");
          var accs = Array.isArray(c.accounts) ? c.accounts : [];
          var names = accs.map(function (a) { return a.name || a.handle || a.iri || ""; }).filter(Boolean).join(", ") || tr("home.conversations.title");
          var last = c.last_item || {};
          var excerpt = last.summary ? tr("home.timeline.cw_prefix", { summary: last.summary }) : (last.text || "");
          var delConfirm = state.conversationsConfirmDeleteId === cid;
          var isCurrentDm = state.dmThreadConvId !== null && String(state.dmThreadConvId) === cid;
          var actions = '<button type="button" class="uh-btn sm pri" data-uh-dm-reply="' + esc(cid) + '">' + icon("comment") + "<span>" + esc(tr("home.conversations.reply")) + "</span></button>"
            + (c.unread ? '<button type="button" class="uh-btn sm" data-uh-dm-read="' + esc(cid) + '">' + icon("check") + "<span>" + esc(tr("home.conversations.mark_read")) + "</span></button>" : "")
            + (delConfirm
                ? '<button type="button" class="uh-btn sm danger" data-uh-dm-del-confirm="' + esc(cid) + '">' + esc(tr("home.post.confirm")) + "</button>"
                  + '<button type="button" class="uh-btn sm" data-uh-dm-del-cancel="1">' + esc(tr("home.post.cancel")) + "</button>"
                : '<button type="button" class="uh-btn sm danger" data-uh-dm-del="' + esc(cid) + '">' + icon("trash") + "<span>" + esc(tr("home.conversations.delete")) + "</span></button>");
          return '<div class="uh-dm-row is-clickable' + (c.unread ? " is-unread" : "") + (isCurrentDm ? " is-current" : "") + '" data-uh-dm-id="' + esc(cid) + '" tabindex="0"' + (isCurrentDm ? ' aria-current="true"' : "") + ">"
            + '<div class="uh-row-head">'
            + '<div class="uh-row-who">'
            + (accs[0] ? avatarHtml({ tag: "span", className: "uh-ava xs", url: safeMediaUrl(accs[0].avatar_url), initial: nameInitial(accs[0]) }) : "")
            + "<strong>" + esc(names) + "</strong>"
            + '<span class="uh-chip">' + esc(tr("home.conversations.messages_count", { count: c.message_count || 1 })) + "</span>"
            + (c.unread_count > 0 ? '<span class="uh-chip ap">' + esc(tr("home.conversations.unread_badge", { count: c.unread_count })) + "</span>" : "")
            + "</div>"
            + "<time>" + esc(formatDate(last.published_at || last.received_at)) + "</time>"
            + "</div>"
            + (excerpt ? '<p class="uh-row-excerpt">' + esc(excerpt) + "</p>" : "")
            + '<div class="uh-row-actions">' + actions + "</div>"
            + "</div>";
        }).join("")
      : '<div class="uh-tl-empty">' + esc(state.loading ? tr("home.timeline.loading") : tr("home.conversations.empty")) + "</div>";
    var foot = state.conversationsNextMaxId
      ? '<div class="uh-tl-foot"><button type="button" class="uh-btn sm" id="uh-load-more-btn"' + (state.loading ? " disabled" : "") + ">" + esc(tr("home.timeline.load_more")) + "</button></div>"
      : "";
    return '<section class="uh-tl-card" aria-label="' + esc(tr("home.conversations.title")) + '">'
      + '<div class="uh-tl-head">'
      + '<div class="uh-tl-title-wrap"><h2 class="uh-tl-title">' + icon("mail") + esc(tr("home.conversations.title")) + "</h2></div>"
      + '<button type="button" class="uh-btn sm pri" data-uh-action="new-dm">' + icon("edit") + "<span>" + esc(tr("home.conversations.new_dm")) + "</span></button>"
      + "</div>"
      + '<div id="uh-status-toast" class="uh-status-toast" role="status" aria-live="polite"' + (state.toastText ? "" : " hidden") + ">" + esc(state.toastText) + "</div>"
      + '<div class="uh-tl-feed">' + rows + "</div>"
      + foot
      + "</section>";
  }

  function renderActivityCard() {
    var filters = ["all", "mention", "favourite", "reblog", "follow"];
    var toolbar = '<div class="uh-tl-toolbar" role="group" aria-label="' + esc(tr("home.filters.aria")) + '">'
      + filters.map(function (f) {
        return '<button type="button" class="uh-filter-chip" data-uh-act-filter="' + f + '" aria-pressed="' + (state.activityFilter === f ? "true" : "false") + '">' + esc(tr("home.activity.filter_" + f)) + "</button>";
      }).join("")
      + "</div>";
    var rows = state.activityItems.length
      ? state.activityItems.map(function (ev) {
          var acc = ev.account || {};
          var who = acc.name || acc.handle || acc.iri || "";
          var kindKey = "home.activity.kind_" + (ev.type || "mention");
          var label = tr(kindKey, { actor: who });
          var item = ev.item || null;
          var excerpt = item ? (item.summary || item.text || "") : "";
          var evIcon = ev.type === "favourite" ? "heart" : (ev.type === "reblog" ? "repeat" : (ev.type === "follow" ? "user-plus" : "comment"));
          var rowAttr = item && item.id ? ' data-uh-act-thread="' + esc(String(item.id)) + '" tabindex="0"' : "";
          return '<div class="uh-act-row' + (item && item.id ? " is-clickable" : "") + '"' + rowAttr + ">"
            + '<div class="uh-row-head">'
            + '<div class="uh-row-who">' + icon(evIcon) + avatarHtml({ tag: "span", className: "uh-ava xs", url: safeMediaUrl(acc.avatar_url), initial: nameInitial(acc) }) + "<strong>" + esc(label) + "</strong></div>"
            + "<time>" + esc(formatDate(ev.created_at)) + "</time>"
            + "</div>"
            + (excerpt ? '<p class="uh-row-excerpt">' + esc(excerpt) + "</p>" : "")
            + (item && item.id ? '<div class="uh-row-actions"><button type="button" class="uh-btn sm" data-uh-open-fed-thread="' + esc(String(item.id)) + '">' + icon("comment") + "<span>" + esc(tr("home.thread.title")) + "</span></button></div>" : "")
            + "</div>";
        }).join("")
      : '<div class="uh-tl-empty">' + esc(state.loading ? tr("home.timeline.loading") : tr("home.activity.empty")) + "</div>";
    var foot = state.activityNextMaxId
      ? '<div class="uh-tl-foot"><button type="button" class="uh-btn sm" id="uh-load-more-btn"' + (state.loading ? " disabled" : "") + ">" + esc(tr("home.timeline.load_more")) + "</button></div>"
      : "";
    return '<section class="uh-tl-card" aria-label="' + esc(tr("home.activity.title")) + '">'
      + '<div class="uh-tl-head"><div class="uh-tl-title-wrap"><h2 class="uh-tl-title">' + icon("bell") + esc(tr("home.activity.title")) + "</h2></div></div>"
      + toolbar
      + '<div id="uh-status-toast" class="uh-status-toast" role="status" aria-live="polite"' + (state.toastText ? "" : " hidden") + ">" + esc(state.toastText) + "</div>"
      + '<div class="uh-tl-feed">' + rows + "</div>"
      + foot
      + "</section>";
  }

  function renderQuotesCard() {
    var reqs = Array.isArray(state.quotesData.requests) ? state.quotesData.requests : [];
    var auths = Array.isArray(state.quotesData.authorizations) ? state.quotesData.authorizations : [];
    var qFilter = state.quotesFilter || "all";
    var filterBar = '<div class="uh-tl-toolbar" role="group" aria-label="' + esc(tr("home.filters.aria")) + '">'
      + [
          { id: "all", label: tr("home.quotes.filter_all"), cnt: reqs.length + auths.length },
          { id: "pending", label: tr("home.quotes.filter_pending"), cnt: reqs.length },
          { id: "approved", label: tr("home.quotes.filter_approved"), cnt: auths.length }
        ].map(function (tab) {
          return '<button type="button" class="uh-filter-chip" data-uh-quote-filter="' + tab.id + '" aria-pressed="' + (qFilter === tab.id ? "true" : "false") + '">' + esc(tab.label) + " (" + tab.cnt + ")</button>";
        }).join("")
      + "</div>";
    var rowHtml = function (q, approved) {
      var obj = q.object || {};
      var txt = obj.kind === "gone" ? tr("home.quotes.object_gone") : (obj.text || "");
      var msg = tr(approved ? "home.quotes.approved_text" : "home.quotes.request_text", { actor: q.quoting_actor || "", text: txt });
      var stRaw = String(q.state || (approved ? "approved" : "pending")).toLowerCase();
      var stChipCls = stRaw === "approved" ? "kb" : (stRaw === "pending" ? "warn" : "");
      var stChip = '<span class="uh-chip ' + stChipCls + '">' + esc(quoteStateLabel(stRaw)) + "</span>";
      var href = safeFrameUrl(q.quoting_object);
      var link = href ? '<a class="uh-btn sm" href="' + esc(href) + '" target="_blank" rel="noopener noreferrer">' + icon("external") + "<span>" + esc(tr("home.quotes.quoting_link")) + "</span></a>" : "";
      var btns = "";
      if (obj.kind !== "document") {
        if (approved) {
          btns = state.quotesConfirmRevokeId === String(q.id)
            ? '<span class="uh-row-excerpt">' + esc(tr("home.quotes.revoke_confirm")) + '</span><button type="button" class="uh-btn sm danger" data-uh-quote-decide="' + esc(String(q.id)) + '" data-uh-quote-state="revoked" data-uh-quote-confirmed="1">' + esc(tr("home.post.confirm")) + '</button><button type="button" class="uh-btn sm" data-uh-quote-cancel="1">' + esc(tr("home.post.cancel")) + "</button>"
            : '<button type="button" class="uh-btn sm danger" data-uh-quote-decide="' + esc(String(q.id)) + '" data-uh-quote-state="revoked">' + icon("block") + "<span>" + esc(tr("home.quotes.revoke")) + "</span></button>";
        } else {
          btns = '<button type="button" class="uh-btn sm pri" data-uh-quote-decide="' + esc(String(q.id)) + '" data-uh-quote-state="approved">' + icon("check-circle") + "<span>" + esc(tr("home.quotes.approve")) + "</span></button>"
            + '<button type="button" class="uh-btn sm danger" data-uh-quote-decide="' + esc(String(q.id)) + '" data-uh-quote-state="refused">' + icon("close") + "<span>" + esc(tr("home.quotes.refuse")) + "</span></button>";
        }
      }
      return '<div class="uh-quote-row" data-uh-quote-id="' + esc(String(q.id)) + '">'
        + '<div class="uh-row-head"><p class="uh-row-excerpt">' + esc(msg) + "</p>" + stChip + "</div>"
        + '<div class="uh-row-actions">' + btns + link + "</div>"
        + "</div>";
    };
    var showReqs = qFilter === "all" || qFilter === "pending";
    var showAuths = qFilter === "all" || qFilter === "approved";
    var body = "";
    if ((!showReqs || !reqs.length) && (!showAuths || !auths.length)) {
      body = '<div class="uh-tl-empty">' + esc(state.loading ? tr("home.timeline.loading") : tr("home.quotes.empty")) + "</div>";
    } else {
      if (showReqs && reqs.length) body += '<div class="uh-section-subhead">' + esc(tr("home.quotes.pending_heading", { count: reqs.length })) + "</div>" + reqs.map(function (q) { return rowHtml(q, false); }).join("");
      if (showAuths && auths.length) body += '<div class="uh-section-subhead">' + esc(tr("home.quotes.approved_heading", { count: auths.length })) + "</div>" + auths.map(function (q) { return rowHtml(q, true); }).join("");
    }
    return '<section class="uh-tl-card" aria-label="' + esc(tr("home.quotes.title")) + '">'
      + '<div class="uh-tl-head"><div class="uh-tl-title-wrap"><h2 class="uh-tl-title">' + icon("quote") + esc(tr("home.quotes.title")) + '</h2>' + (reqs.length ? '<span class="uh-chip ap">' + esc(tr("home.quotes.filter_pending")) + " " + reqs.length + "</span>" : "") + "</div></div>"
      + filterBar
      + '<div id="uh-status-toast" class="uh-status-toast" role="status" aria-live="polite"' + (state.toastText ? "" : " hidden") + ">" + esc(state.toastText) + "</div>"
      + '<div class="uh-tl-feed">' + body + "</div>"
      + "</section>";
  }

  function renderBlocksCard() {
    var items = Array.isArray(state.blocksList.items) ? state.blocksList.items : [];
    var rows = items.length
      ? items.map(function (b) {
          var label = b.display_name || b.request || b.actor_iri || "";
          return '<div class="uh-block-row" data-uh-block-id="' + esc(String(b.id)) + '">'
            + '<div class="uh-row-head">'
            + '<div class="uh-row-who"><strong>' + esc(label) + "</strong>" + (b.actor_iri ? '<code class="uh-handle-code">' + esc(b.actor_iri) + "</code>" : "") + "</div>"
            + '<button type="button" class="uh-btn sm" data-uh-unblock-id="' + esc(String(b.id)) + '">' + esc(tr("home.blocks.unblock")) + "</button>"
            + "</div>"
            + (b.created_at ? '<span class="uh-slim-handle">' + esc(tr("home.blocks.since", { date: formatDate(b.created_at) })) + "</span>" : "")
            + "</div>";
        }).join("")
      : '<div class="uh-tl-empty">' + esc(state.loading ? tr("home.timeline.loading") : tr("home.blocks.empty")) + "</div>";
    return '<section class="uh-tl-card" aria-label="' + esc(tr("home.blocks.title")) + '">'
      + '<div class="uh-tl-head"><div class="uh-tl-title-wrap"><h2 class="uh-tl-title">' + icon("block") + esc(tr("home.blocks.title")) + '</h2><span class="uh-chip">' + esc(String(state.blocksList.total || items.length)) + "</span></div></div>"
      + '<form id="uh-block-add-form" class="uh-block-add-form">'
      + '<label class="sr-only" for="uh-block-target-input">' + esc(tr("home.blocks.add_label")) + "</label>"
      + '<input id="uh-block-target-input" type="text" required placeholder="' + esc(tr("home.blocks.add_placeholder")) + '"/>'
      + '<button type="submit" class="uh-btn sm danger">' + icon("block") + "<span>" + esc(tr("home.blocks.add_btn")) + "</span></button>"
      + "</form>"
      + '<div id="uh-status-toast" class="uh-status-toast" role="status" aria-live="polite"' + (state.toastText ? "" : " hidden") + ">" + esc(state.toastText) + "</div>"
      + '<div class="uh-tl-feed">' + rows + "</div>"
      + "</section>";
  }

  function renderTimeline() {
    var host = document.getElementById("home-ap-timeline");
    if (!host) return;
    if (!state.actor) {
      host.hidden = true;
      host.replaceChildren();
      return;
    }
    host.hidden = false;
    state.itemIndex = {};
    var isOwner = isOwnerHome();
    var view = state.activeView || "own-posts";

    if (isOwner && view === "conversations") {
      host.innerHTML = renderConversationsCard();
      return;
    }
    if (isOwner && view === "activity") {
      host.innerHTML = renderActivityCard();
      return;
    }
    if (isOwner && view === "quotes") {
      host.innerHTML = renderQuotesCard();
      return;
    }
    if (isOwner && view === "blocks") {
      host.innerHTML = renderBlocksCard();
      return;
    }

    // Center Toolbar: strictly orthogonal controls ONLY (ZERO repeated post-type pills!)
    var headActionsHtml = "";
    var listBannerHtml = "";
    var toolbarHtml = "";

    if (isOwner && view === "list") {
      var curList = state.lists.find(function (l) { return String(l.id) === String(state.activeListId); });
      if (curList) {
        var polKey = "home.lists.replies_" + (curList.replies_policy || "list");
        var cachedMembers = state.listMembersCache[String(curList.id)] || [];
        var avaStackHtml = cachedMembers.length
          ? '<span class="uh-ava-stack" aria-hidden="true">' + cachedMembers.slice(0, 4).map(function (m) {
              var mUrl = safeMediaUrl(m.avatar_url || m.icon);
              var mInit = String((m.display_name || m.name || m.handle || "?").replace(/^@/, "").trim().charAt(0) || "?").toUpperCase();
              return mUrl
                ? '<span class="uh-sb-actor-ava"><img src="' + esc(mUrl) + '" alt="" loading="lazy"/></span>'
                : '<span class="uh-sb-actor-ava">' + esc(mInit) + "</span>";
            }).join("") + "</span>"
          : "";
        listBannerHtml = '<div class="uh-list-banner">'
          + '<div class="uh-list-banner-info">'
          + avaStackHtml
          + '<span class="uh-chip">' + esc(tr("home.lists.members_count", { count: curList.member_count || 0 })) + "</span>"
          + '<span class="uh-chip">' + esc(tr(polKey)) + "</span>"
          + (curList.exclusive ? '<span class="uh-chip warn">' + esc(tr("home.lists.exclusive_badge")) + "</span>" : "")
          + "</div>"
          + '<button type="button" class="uh-btn sm" data-uh-edit-list="' + esc(String(curList.id)) + '">' + icon("settings") + "<span>" + esc(tr("home.lists.edit_btn")) + "</span></button>"
          + "</div>";
      }
    }

    if (view === "tag" && state.activeTag) {
      headActionsHtml = (isOwner ? '<button type="button" class="uh-btn sm" data-uh-action="pin-tag">' + icon("pin") + "<span>" + esc(tr("home.filters.pin_tag")) + "</span></button>" : "")
        + '<button type="button" class="uh-btn sm" data-uh-nav-view="own-posts">' + icon("close") + "<span>" + esc(tr("home.filters.clear_tag")) + "</span></button>";
    } else if (isOwner && view === "actor" && state.activeAuthor) {
      headActionsHtml = '<button type="button" class="uh-btn sm" data-uh-action="pin-actor">' + icon("pin") + "<span>" + esc(tr("home.filters.pin_actor")) + "</span></button>";
    }

    if (isOwner) {
      if (view === "own-posts") {
        toolbarHtml = '<div class="uh-tl-toolbar" role="group" aria-label="' + esc(tr("home.filters.aria")) + '">'
          + '<button type="button" class="uh-filter-chip" data-uh-toggle-ex-replies="1" aria-pressed="' + (state.excludeReplies ? "true" : "false") + '">' + esc(tr("home.filters.exclude_replies")) + "</button>"
          + "</div>";
      } else if (view !== "facet-pinned") {
        var visOptions = [
          { val: "", label: tr("home.filters.vis_all") },
          { val: "public", label: tr("home.filters.vis_public") },
          { val: "unlisted", label: tr("home.filters.vis_unlisted") },
          { val: "followers", label: tr("home.filters.vis_followers") },
          { val: "direct", label: tr("home.filters.vis_direct") }
        ];
        var visChips = '<div class="uh-vis-group">'
          + visOptions.map(function (opt) {
            return '<button type="button" class="uh-filter-chip" data-uh-vis="' + opt.val + '" aria-pressed="' + (state.visibilityFilter === opt.val ? "true" : "false") + '">' + esc(opt.label) + "</button>";
          }).join("")
          + "</div>";
        var saveBtn = view !== "saved"
          ? '<button type="button" class="uh-btn sm" data-uh-action="toggle-save-view">' + icon("plus") + "<span>" + esc(tr("home.filters.save_view")) + "</span></button>"
          : "";
        toolbarHtml = '<div class="uh-tl-toolbar" role="group" aria-label="' + esc(tr("home.filters.aria")) + '">'
          + '<button type="button" class="uh-filter-chip" data-uh-toggle-unread-only="1" aria-pressed="' + (state.unreadOnly ? "true" : "false") + '">' + esc(tr("home.filters.unread_only")) + "</button>"
          + visChips
          + '<div class="uh-tl-toolbar-end">' + saveBtn + "</div>"
          + "</div>";
      }
    }

    var saveFormHtml = isOwner && state.saveViewOpen
      ? '<form id="uh-save-view-form" class="uh-save-view-row">'
        + '<label class="sr-only" for="uh-save-view-title">' + esc(tr("home.filters.save_prompt_title")) + "</label>"
        + '<input id="uh-save-view-title" type="text" maxlength="80" required placeholder="' + esc(tr("home.filters.save_placeholder")) + '" value="' + esc(activeViewTitle()) + '"/>'
        + '<button type="submit" class="uh-btn sm pri">' + esc(tr("home.filters.save_submit")) + "</button>"
        + '<button type="button" class="uh-btn sm" data-uh-action="toggle-save-view">' + esc(tr("home.post.cancel")) + "</button>"
        + "</form>"
      : "";

    var emptyKey = view === "list" ? "home.lists.empty_stream" : "home.timeline.empty";
    var feedHtml = state.items.length
      ? state.items.map(postItemHtml).join("")
      : '<div class="uh-tl-empty">' + esc(state.loading ? tr("home.timeline.loading") : tr(emptyKey)) + "</div>";

    var footHtml = state.nextMaxId
      ? '<div class="uh-tl-foot"><button type="button" class="uh-btn sm" id="uh-load-more-btn"' + (state.loading ? " disabled" : "") + ">" + esc(state.loading ? tr("home.timeline.loading") : tr("home.timeline.load_more")) + "</button></div>"
      : "";

    host.innerHTML =
      '<section class="uh-tl-card" aria-label="' + esc(activeViewTitle()) + '">'
      + '<div class="uh-tl-head">'
      + '<div class="uh-tl-title-wrap">'
      + '<h2 class="uh-tl-title">' + icon(activeViewIcon()) + esc(activeViewTitle()) + "</h2>"
      + '<span class="uh-chip">' + esc(String(state.total != null ? state.total : state.items.length)) + "</span>"
      + "</div>"
      + (headActionsHtml ? '<div class="uh-row-actions">' + headActionsHtml + "</div>" : "")
      + "</div>"
      + listBannerHtml
      + toolbarHtml
      + saveFormHtml
      + '<div id="uh-status-toast" class="uh-status-toast" role="status" aria-live="polite"' + (state.toastText ? "" : " hidden") + ">" + esc(state.toastText) + "</div>"
      + '<div class="uh-tl-feed">' + feedHtml + "</div>"
      + footHtml
      + "</section>";
    // A new draw makes new bars: they get the known state of the viewer again.
    if (window.ClaireApInteractions) window.ClaireApInteractions.refresh(host);
    observeTranslations(host);
    scheduleStickyGeometry();
  }

  function expandIntentTemplate(template, values) {
    return String(template).replace(/\{([?&]?)([^{}]*)\}/g, function (_all, operator, names) {
      var list = names.split(",").map(function (name) { return name.trim().replace(/[*]$|:\d+$/, ""); });
      if (!operator) return list.map(function (name) { return encodeURIComponent(values[name] == null ? "" : values[name]); }).join(",");
      var pairs = list.filter(function (name) { return values[name] != null; }).map(function (name) { return encodeURIComponent(name) + "=" + encodeURIComponent(values[name]); });
      return pairs.length ? operator + pairs.join("&") : "";
    });
  }

  function resolveRemoteFollowUrl(rawInput, actor) {
    var raw = String(rawInput || "").trim();
    if (!raw || !actor) return Promise.resolve(null);
    var account = raw.indexOf("@") !== -1 ? (raw.charAt(0) === "@" ? raw : "@" + raw) : null;
    if (!account) return Promise.resolve(null);
    return fetch("/api/federation/intents?account=" + encodeURIComponent(account), { headers: { Accept: "application/json" } })
      .then(function (r) { return r.ok ? r.json() : null; })
      .then(function (data) {
        if (!data || typeof data !== "object") return null;
        var intents = data.intents || {};
        var candidate = null;
        if (intents.Follow) candidate = expandIntentTemplate(intents.Follow, { object: actor.actor_url, "on-success": "(close)", "on-cancel": "(close)" });
        else if (intents.Object) candidate = expandIntentTemplate(intents.Object, { object: actor.actor_url });
        else if (data.subscribe) candidate = expandIntentTemplate(data.subscribe, { uri: actor.actor_url });
        if (!candidate) return null;
        try {
          var parsed = new URL(candidate);
          return parsed.protocol === "https:" ? parsed.href : null;
        } catch (_) {
          return null;
        }
      })
      .catch(function () { return null; });
  }

  function syncFollowDialog() {
    var actor = state.actor;
    if (!actor) return;
    var handleEl = document.getElementById("uh-follow-handle-val");
    var iriEl = document.getElementById("uh-follow-iri-val");
    var domainInput = document.getElementById("uh-remote-domain");
    var previewEl = document.getElementById("uh-remote-follow-url");
    if (handleEl) handleEl.textContent = actor.handle;
    if (iriEl) iriEl.textContent = actor.actor_url;
    if (domainInput && previewEl) {
      var raw = (domainInput.value || "").trim();
      previewEl.textContent = raw.indexOf("@") !== -1 ? ("/api/federation/intents?account=" + raw) : actor.handle;
    }
  }

  function setMobileTab(tabName, moveFocus) {
    state.mobileTab = tabName === "kb" ? "kb" : "timeline";
    var scope = document.querySelector(".home-b-scope");
    if (scope) scope.setAttribute("data-mobile-tab", state.mobileTab);
    var tabTL = document.getElementById("home-tab-timeline");
    var tabKB = document.getElementById("home-tab-kb");
    [tabTL, tabKB].forEach(function (tab) {
      if (!tab) return;
      var active = (tab === tabTL && state.mobileTab === "timeline") || (tab === tabKB && state.mobileTab === "kb");
      tab.setAttribute("aria-selected", active ? "true" : "false");
      tab.toggleAttribute("focusgroupstart", active);
      if (active) {
        if (moveFocus) tab.focus();
      }
    });
    if (state.mobileTab === "kb" && typeof window.drawHomeMiniMap === "function") {
      requestAnimationFrame(window.drawHomeMiniMap);
    }
  }

  function bindMobileTabs() {
    var tablist = document.querySelector("#home-mobile-tabs .uh-tablist");
    var scope = document.querySelector(".home-b-scope");
    if (!tablist || !scope || tablist.dataset.uhBound === "1") return;
    tablist.dataset.uhBound = "1";
    var tabs = Array.prototype.slice.call(tablist.querySelectorAll(".uh-tab"));
    tabs.forEach(function (tab) {
      tab.addEventListener("click", function () {
        setMobileTab(tab.id === "home-tab-kb" ? "kb" : "timeline", false);
      });
    });
    if (!Object.hasOwn(HTMLElement.prototype, "focusGroup")) {
      tablist.addEventListener("keydown", function (e) {
        var idx = tabs.indexOf(document.activeElement);
        if (idx === -1) return;
        var next = -1;
        if (e.key === "ArrowRight") next = (idx + 1) % tabs.length;
        else if (e.key === "ArrowLeft") next = (idx - 1 + tabs.length) % tabs.length;
        else if (e.key === "Home") next = 0;
        else if (e.key === "End") next = tabs.length - 1;
        if (next !== -1) {
          e.preventDefault();
          setMobileTab(tabs[next].id === "home-tab-kb" ? "kb" : "timeline", true);
        }
      });
    }
    scope.addEventListener("beforematch", function (e) {
      if (e.target.closest(".home-b-kb")) setMobileTab("kb", false);
      else if (e.target.closest(".home-b-timeline")) setMobileTab("timeline", false);
    });
    // In the two-column layout the tabs are not visible. The tab follows the panel that the person used last, so when the container becomes narrow (for example, when the context panel opens after a selection in the knowledge map), that panel stays visible.
    ["focusin", "click"].forEach(function (type) {
      scope.addEventListener(type, function (e) {
        if (!(e.target instanceof Element) || e.target.closest("#home-mobile-tabs")) return;
        var pane = e.target.closest(".home-b-kb, .home-b-timeline");
        if (!pane) return;
        var name = pane.classList.contains("home-b-kb") ? "kb" : "timeline";
        if (state.mobileTab !== name) setMobileTab(name, false);
      });
    });
    if (!CSS.supports("animation-timeline", "scroll()")) {
      var first = tablist.firstElementChild;
      var last = tablist.lastElementChild;
      if (first && last && window.IntersectionObserver) {
        var obs = new IntersectionObserver(function (entries) {
          entries.forEach(function (ent) {
            tablist.classList.toggle(ent.target === first ? "more-start" : "more-end", ent.intersectionRatio < 1);
          });
        }, { root: tablist, threshold: 1, rootMargin: "1px" });
        obs.observe(first);
        obs.observe(last);
      }
    }
  }

  function fetchTimeline(append) {
    return fetchActiveView(append);
  }

  function fetchActiveView(append) {
    var seq = ++state.timelineReqSeq;
    state.loading = true;
    if (!append) {
      state.nextMaxId = null;
      if (state.activeView === "conversations") state.conversationsNextMaxId = null;
      if (state.activeView === "activity") state.activityNextMaxId = null;
    }
    renderTimeline();

    var isOwner = isOwnerHome();
    var view = state.activeView || "own-posts";
    var fetchJson = function (url) {
      return fetch(url, { cache: "no-store", credentials: "same-origin", headers: { Accept: "application/json" } })
        .then(function (r) { return r.ok ? r.json() : null; })
        .catch(function () { return null; });
    };

    if (isOwner && view === "conversations") {
      var cp = new URLSearchParams({ limit: "30" });
      if (append && state.conversationsNextMaxId) cp.set("max_id", state.conversationsNextMaxId);
      fetchJson("/api/federation/conversations?" + cp.toString()).then(function (data) {
        if (seq !== state.timelineReqSeq) return;
        state.loading = false;
        if (data && Array.isArray(data.conversations)) {
          state.conversations = append ? state.conversations.concat(data.conversations) : data.conversations;
          state.conversationsNextMaxId = data.next_max_id || null;
        }
        renderTimeline();
      });
      return;
    }

    if (isOwner && view === "activity") {
      var ap = new URLSearchParams({ limit: "30" });
      if (state.activityFilter && state.activityFilter !== "all") ap.set("types", state.activityFilter);
      if (append && state.activityNextMaxId) ap.set("max_id", state.activityNextMaxId);
      fetchJson("/api/federation/activity?" + ap.toString()).then(function (data) {
        if (seq !== state.timelineReqSeq) return;
        state.loading = false;
        if (data && Array.isArray(data.items)) {
          state.activityItems = append ? state.activityItems.concat(data.items) : data.items;
          state.activityNextMaxId = data.next_max_id || null;
        }
        renderTimeline();
      });
      return;
    }

    if (isOwner && view === "quotes") {
      fetchJson("/api/federation/quotes").then(function (data) {
        if (seq !== state.timelineReqSeq) return;
        state.loading = false;
        if (data) state.quotesData = data;
        renderTimeline();
      });
      return;
    }

    if (isOwner && view === "blocks") {
      fetchJson("/api/account/federation/blocks?limit=100").then(function (data) {
        if (seq !== state.timelineReqSeq) return;
        state.loading = false;
        if (data && Array.isArray(data.items)) {
          state.blocksList = { items: data.items, total: typeof data.total === "number" ? data.total : data.items.length, nextMaxId: data.next_max_id || null, loaded: true };
        }
        renderTimeline();
      });
      return;
    }

    // Own public profile timeline (default landing, Visitor views, and Owner pinned facet)
    var useOwnHomeApi = !isOwner || view === "own-posts" || view === "facet-pinned" || (!isOwner && view === "tag");
    if (useOwnHomeApi) {
      var params = new URLSearchParams();
      params.set("limit", "20");
      var k = view === "facet-pinned" ? "pinned" : state.kind;
      if (k && k !== "all") params.set("kind", k);
      if (isOwner && view === "own-posts" && state.excludeReplies) params.set("exclude_replies", "1");
      if (view === "tag" && state.activeTag) params.set("tag", state.activeTag);
      if (append && state.nextMaxId) params.set("max_id", state.nextMaxId);
      fetchJson(apiBaseUrl("home-timeline?" + params.toString())).then(function (data) {
        if (seq !== state.timelineReqSeq) return;
        state.loading = false;
        if (!data) {
          renderTimeline();
          return;
        }
        var incoming = (data.items || []).map(function (it) { return Object.assign({ _source: "own" }, it); });
        state.items = append ? state.items.concat(incoming) : incoming;
        state.total = typeof data.total === "number" ? data.total : state.items.length;
        state.nextMaxId = data.next_max_id || null;
        if (isOwner && view === "own-posts" && !state.excludeReplies && (!k || k === "all") && state.actor && typeof data.total === "number") {
          state.actor.outbox_count = data.total;
          renderSidebarNav();
        }
        renderTimeline();
        loadInteractionStates(incoming);
      });
      return;
    }

    // Owner federated reading stream (/api/federation/timeline)
    var fp = new URLSearchParams({ limit: "25" });
    if (view === "fed-home") fp.set("include_exclusive", "0");
    else if (view === "mentions") fp.set("mention", "1");
    else if (view === "bookmarks") fp.set("starred", "1");
    else if (view === "facet-note") fp.set("kind", "note");
    else if (view === "facet-article") fp.set("kind", "article");
    else if (view === "facet-media") fp.set("kind", "media");
    else if (view === "facet-poll") fp.set("kind", "poll");
    else if (view === "facet-boost") fp.set("boosted", "1");
    else if (view === "facet-fav") fp.set("favourited", "1");
    else if (view === "list" && state.activeListId) {
      fp.set("list_id", String(state.activeListId));
      var lidStr = String(state.activeListId);
      if (!append) {
        fetchJson("/api/federation/lists/" + encodeURIComponent(lidStr) + "/members?limit=5").then(function (mData) {
          if (mData && Array.isArray(mData.items)) {
            state.listMembersCache[lidStr] = mData.items;
            if (state.activeView === "list" && String(state.activeListId) === lidStr) renderTimeline();
          }
        });
      }
    }
    else if (view === "tag" && state.activeTag) fp.set("tag", state.activeTag);
    else if (view === "actor" && state.activeAuthor) fp.set("author", state.activeAuthor);
    else if (view === "saved" && state.activeSavedId) {
      var sv = state.savedViews.find(function (s) { return String(s.id) === String(state.activeSavedId); });
      var cfg = (sv && sv.config) || {};
      if (cfg.kind) fp.set("kind", String(cfg.kind));
      if (cfg.tag) fp.set("tag", String(cfg.tag));
      var savedAuthor = cfg.actor_iri || cfg.author;
      if (savedAuthor) fp.set("author", String(savedAuthor));
      if (cfg.visibility) fp.set("visibility", String(cfg.visibility));
      if (cfg.unread) fp.set("unread", "1");
      if (cfg.starred) fp.set("starred", "1");
      if (cfg.mention) fp.set("mention", "1");
      if (cfg.favourited) fp.set("favourited", "1");
      if (cfg.boosted) fp.set("boosted", "1");
      if (cfg.list_id) fp.set("list_id", String(cfg.list_id));
    }

    if (state.unreadOnly) fp.set("unread", "1");
    if (state.visibilityFilter) fp.set("visibility", state.visibilityFilter);
    if (append && state.nextMaxId) fp.set("max_id", state.nextMaxId);

    fetchJson("/api/federation/timeline?" + fp.toString()).then(function (data) {
      if (seq !== state.timelineReqSeq) return;
      state.loading = false;
      if (!data) {
        renderTimeline();
        return;
      }
      if (data.counts) {
        state.sidebarCounts = data.counts;
        renderSidebarNav();
      }
      var incoming = (data.items || []).map(function (it) {
        return Object.assign({ _source: "fed", object_url: it.object_iri || it.url || "" }, it);
      });
      state.items = append ? state.items.concat(incoming) : incoming;
      state.total = (data.counts && view === "fed-home" && !state.unreadOnly && !state.visibilityFilter && typeof data.counts.total === "number")
        ? data.counts.total
        : state.items.length;
      state.nextMaxId = data.next_max_id || null;
      renderTimeline();
      loadInteractionStates(incoming);
    });
  }

  function applyViewTransition(fn) {
    var reduced = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (!reduced && document.visibilityState === "visible" && typeof document.startViewTransition === "function") {
      try {
        var vt = document.startViewTransition(fn);
        if (vt) {
          if (vt.ready && typeof vt.ready.catch === "function") vt.ready.catch(function () {});
          if (vt.updateCallbackDone && typeof vt.updateCallbackDone.catch === "function") vt.updateCallbackDone.catch(function () {});
          if (vt.finished && typeof vt.finished.catch === "function") vt.finished.catch(function () {});
        }
        return;
      } catch (_) {}
    }
    fn();
  }

  function selectView(viewName, opts) {
    if (!state.actor) return;
    var o = opts || {};
    var isOwner = isOwnerHome();
    var drawerWasOpen = Boolean(state.drawer && typeof state.drawer.isOpen === "function" && state.drawer.isOpen());
    if (state.drawer && typeof state.drawer.close === "function") state.drawer.close(false);
    if (window.ClaireUserHomeSidebar && typeof window.ClaireUserHomeSidebar.closeRailFlyout === "function") {
      window.ClaireUserHomeSidebar.closeRailFlyout();
    }
    if (state.mediumRightOpen) setMediumRight(false);

    if (viewName === "following" || viewName === "followers" || viewName === "posts-stats") {
      var tab = viewName === "posts-stats" ? "posts" : viewName;
      state.activeView = viewName;
      openConnections(tab, { history: o.history || "push", focusTitle: o.focusTitle !== false, originStat: tab });
      return;
    }

    // Restrict Owner-only views in Visitor mode
    var visitorAllowed = ["own-posts", "tag"];
    var targetView = (!isOwner && visitorAllowed.indexOf(viewName) === -1) ? "own-posts" : viewName;

    var doSwitch = function () {
      if (state.connectionsTab) closeConnections({ history: "none", restoreFocus: false });
      if (state.threadPostId || state.fedThreadItemId) closeThread({ history: "none", restoreFocus: false });
      if (state.lookupOpen) closeLookup(false);
      state.activeView = targetView;
      state.saveViewOpen = false;
      if (o.ownKind !== undefined) state.kind = o.ownKind || "all";
      else if (targetView === "own-posts" && isOwner) state.kind = "all";
      if (o.listId !== undefined) state.activeListId = o.listId ? String(o.listId) : null;
      if (o.savedId !== undefined) state.activeSavedId = o.savedId ? String(o.savedId) : null;
      if (o.tag !== undefined) state.activeTag = String(o.tag || "").replace(/^#/, "").trim();
      if (o.author !== undefined) {
        state.activeAuthor = String(o.author || "");
        state.activeAuthorName = String(o.authorName || o.author || "");
      }
      if (!o.keepFilters) {
        state.unreadOnly = false;
        state.visibilityFilter = "";
      }
      if (state.mobileTab !== "timeline") setMobileTab("timeline", false);
      renderProfileCard();
      renderSidebarNav();
      if (o.history !== "none") {
        syncUserHomeUrl({
          post: state.threadPostId,
          connections: null,
          view: targetView === "own-posts" ? null : targetView,
          listId: targetView === "list" ? state.activeListId : null,
          tag: targetView === "tag" ? state.activeTag : null,
          author: targetView === "actor" ? state.activeAuthor : null
        }, o.history || "push");
      }
      var stage = getHomeStage();
      if (stage) stage.scrollTop = 0;
      fetchActiveView(false);
    };

    if (o.noTransition || drawerWasOpen) doSwitch();
    else applyViewTransition(doSwitch);
  }

  function closeLookup(restoreFocus) {
    var stage = getHomeStage();
    var prevScroll = stage ? stage.scrollTop : 0;
    state.lookupOpen = false;
    state.lookupTarget = "";
    state.lookupData = null;
    var scope = document.querySelector(".home-b-scope");
    var host = document.getElementById("home-ap-lookup");
    if (scope) scope.setAttribute("data-lookup-open", "0");
    if (host) {
      host.hidden = true;
      host.replaceChildren();
    }
    if (stage && stage.scrollTop !== prevScroll) stage.scrollTop = prevScroll;
    scheduleStickyGeometry();
    if (restoreFocus) {
      var trig = document.getElementById("palettetrigger");
      if (trig) trig.focus({ preventScroll: true });
    }
  }

  function openLookupResult(target, data) {
    if (!state.actor || !data) return false;
    var host = document.getElementById("home-ap-lookup");
    var scope = document.querySelector(".home-b-scope");
    var sb = window.ClaireUserHomeSidebar;
    if (!host || !scope || !sb) return false;
    var stage = getHomeStage();
    var prevScroll = stage ? stage.scrollTop : 0;
    if (state.threadPostId || state.fedThreadItemId || state.dmThreadConvId) closeThread({ history: "none", restoreFocus: false });
    if (state.mediumRightOpen) setMediumRight(false);
    state.lookupOpen = true;
    state.lookupTarget = String(target || "");
    state.lookupData = data;
    scope.setAttribute("data-lookup-open", "1");
    host.hidden = false;
    sb.renderLookupPanel(host, target, data, {
      onClose: function () { closeLookup(true); },
      onFollowChanged: function () {
        loadOwnerSidebarMeta(true);
        state.connectionsLists.following = null;
      },
      onViewAuthor: function (iri, name) {
        closeLookup(false);
        selectView("actor", { author: iri, authorName: name });
      },
      onOpenFedThread: function (itemId) {
        closeLookup(false);
        openFedThread(itemId);
      }
    });
    if (stage && stage.scrollTop !== prevScroll) stage.scrollTop = prevScroll;
    var lkTitle = host.querySelector("[data-uh-lookup-title]");
    if (lkTitle) lkTitle.focus({ preventScroll: true });
    scheduleStickyGeometry();
    return true;
  }

  function renderThreadQuickReply(opts) {
    var slot = document.querySelector("#home-ap-thread .uh-th-quickreply-slot");
    if (!slot) return;
    if (!isOwnerHome() || !opts) {
      slot.replaceChildren();
      return;
    }
    var isDm = opts.kind === "dm";
    var placeholder = isDm
      ? tr("home.thread.quick_reply_dm_placeholder")
      : tr("home.thread.quick_reply_placeholder", { target: opts.target || (state.actor && state.actor.handle) || "" });
    var sendLabel = tr(isDm ? "home.thread.quick_reply_dm_send" : "home.thread.quick_reply_send");
    slot.innerHTML =
      '<form id="uh-th-quickreply-form" class="uh-th-quickreply" data-uh-qr-kind="' + esc(opts.kind || "own") + '">'
      + '<label class="sr-only" for="uh-th-quickreply-input">' + esc(placeholder) + "</label>"
      + '<input id="uh-th-quickreply-input" type="text" required autocomplete="off" placeholder="' + esc(placeholder) + '"/>'
      + '<button type="submit" id="uh-th-quickreply-submit" class="uh-btn sm pri">' + icon("send") + "<span>" + esc(sendLabel) + "</span></button>"
      + "</form>"
      + '<p id="uh-th-quickreply-err" class="uh-th-quickreply-err" role="alert"></p>';
  }

  function collectDirectRecipientsForItem(item, conv) {
    var ownIri = state.actor && state.actor.actor_url ? String(state.actor.actor_url) : "";
    var ownHandle = state.actor && state.actor.handle ? String(state.actor.handle).toLowerCase() : "";
    var out = [];
    var pushVal = function (val) {
      var s = String(val || "").trim();
      if (!s) return;
      if (ownIri && s === ownIri) return;
      if (ownHandle && s.toLowerCase() === ownHandle) return;
      if (out.indexOf(s) === -1) out.push(s);
    };
    if (conv && Array.isArray(conv.accounts)) {
      conv.accounts.forEach(function (a) { pushVal((a && (a.iri || a.handle)) || ""); });
    }
    if (item) {
      if (item.author) pushVal(item.author.iri || item.author.handle);
      if (Array.isArray(item.direct_recipients)) item.direct_recipients.forEach(pushVal);
    }
    return out;
  }

  function submitThreadQuickReply() {
    if (!isOwnerHome() || state.quickReplyBusy) return;
    var input = document.getElementById("uh-th-quickreply-input");
    var submitBtn = document.getElementById("uh-th-quickreply-submit");
    var errEl = document.getElementById("uh-th-quickreply-err");
    var form = document.getElementById("uh-th-quickreply-form");
    if (!input || !form) return;
    var content = String(input.value || "").trim();
    if (!content) return;
    var kind = form.getAttribute("data-uh-qr-kind") || "own";
    var payload = { content: content };

    if (kind === "own") {
      var post = state.threadData && state.threadData.post;
      if (!post || !post.object_url) return;
      payload.in_reply_to_object = post.object_url;
      if (post.visibility === "unlisted" || post.visibility === "followers") payload.visibility = post.visibility;
    } else if (kind === "dm") {
      var conv = state.dmThreadConv;
      var dmItem = (state.fedThreadData && state.fedThreadData.item) || (conv && conv.last_item) || null;
      var recips = collectDirectRecipientsForItem(dmItem, conv);
      if (!recips.length) {
        if (errEl) errEl.textContent = tr("synd.compose.error.direct_recipients_required");
        return;
      }
      payload.visibility = "direct";
      payload.direct_recipients = recips;
      if (dmItem && dmItem.id) payload.in_reply_to = String(dmItem.id);
    } else {
      var fItem = state.fedThreadData && state.fedThreadData.item;
      if (!fItem || !fItem.id) return;
      payload.in_reply_to = String(fItem.id);
      if (fItem.visibility === "direct") {
        var directRecips = collectDirectRecipientsForItem(fItem, state.dmThreadConv);
        if (!directRecips.length) {
          if (errEl) errEl.textContent = tr("synd.compose.error.direct_recipients_required");
          return;
        }
        payload.visibility = "direct";
        payload.direct_recipients = directRecips;
      } else if (fItem.visibility === "unlisted" || fItem.visibility === "followers") {
        payload.visibility = fItem.visibility;
      }
    }

    state.quickReplyBusy = true;
    if (submitBtn) submitBtn.disabled = true;
    if (errEl) errEl.textContent = "";

    fetch("/api/federation/notes", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(payload)
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (body) { return { ok: r.ok, status: r.status, body: body || {} }; });
    }).then(function (res) {
      state.quickReplyBusy = false;
      if (submitBtn) submitBtn.disabled = false;
      if (!res.ok) {
        if (errEl) errEl.textContent = (res.body && res.body.error) ? noteErrorText(res.body) : tr("home.connections.action_failed");
        return;
      }
      input.value = "";
      showToast(tr(kind === "dm" ? "home.thread.quick_reply_dm_sent" : "home.thread.quick_reply_sent"));
      loadOwnerSidebarMeta(true);
      if (kind === "own" && state.threadPostId) {
        loadThread(state.threadPostId, true);
      } else if (kind === "dm" && state.dmThreadConvId) {
        var noteBody = res.body && res.body.note;
        if (noteBody) {
          var newEntry = {
            id: String(noteBody.id || ("local-" + Date.now())),
            object_iri: noteBody.url || "",
            type: "Note",
            author: { iri: state.actor && state.actor.actor_url, name: state.actor && state.actor.display_name, handle: state.actor && state.actor.handle, avatar_url: actorAvatarUrl(state.actor) },
            text: noteBody.content || content,
            visibility: "direct",
            published_at: noteBody.published_at || Math.floor(Date.now() / 1000)
          };
          if (state.dmThreadConv) {
            state.dmThreadConv.last_item = newEntry;
            state.dmThreadConv.message_count = (state.dmThreadConv.message_count || 1) + 1;
          }
          var repHost = document.querySelector("#home-ap-thread .uh-th-replies");
          if (repHost) {
            var emptyNode = repHost.querySelector(".uh-th-empty");
            if (emptyNode) emptyNode.remove();
            repHost.insertAdjacentHTML("beforeend", postItemHtml(Object.assign({ _source: "fed", object_url: newEntry.object_iri || "" }, newEntry)));
          }
          var thScroll = document.querySelector("#home-ap-thread .uh-th-body");
          if (thScroll) thScroll.scrollTop = thScroll.scrollHeight;
        }
        if (state.activeView === "conversations") fetchActiveView(false);
      } else if (state.fedThreadItemId) {
        var postedNote = res.body && res.body.note;
        var repliesEl = document.querySelector("#home-ap-thread .uh-th-replies");
        if (postedNote && repliesEl) {
          var emptyReply = repliesEl.querySelector(".uh-th-empty");
          if (emptyReply) emptyReply.remove();
          repliesEl.insertAdjacentHTML("beforeend", postItemHtml({
            _source: "fed",
            id: String(postedNote.id || ("local-" + Date.now())),
            object_url: postedNote.url || "",
            type: "Note",
            author: { iri: state.actor && state.actor.actor_url, name: state.actor && state.actor.display_name, handle: state.actor && state.actor.handle, avatar_url: actorAvatarUrl(state.actor) },
            text: postedNote.content || content,
            visibility: postedNote.visibility || "public",
            published_at: postedNote.published_at || Math.floor(Date.now() / 1000)
          }));
          var bodyBox = document.querySelector("#home-ap-thread .uh-th-body");
          if (bodyBox) bodyBox.scrollTop = bodyBox.scrollHeight;
        }
        openFedThread(state.fedThreadItemId, { isRefresh: true });
      }
    }).catch(function () {
      state.quickReplyBusy = false;
      if (submitBtn) submitBtn.disabled = false;
      if (errEl) errEl.textContent = tr("home.connections.action_failed");
    });
  }

  function openDmThread(convId, opts) {
    if (!convId || !state.actor || !isOwnerHome()) return;
    var o = opts || {};
    var conv = state.conversations.find(function (c) { return String(c.id) === String(convId); }) || state.dmThreadConv;
    if (!conv) return;
    var host = document.getElementById("home-ap-thread");
    var scope = document.querySelector(".home-b-scope");
    if (!host || !scope) return;
    var stage = getHomeStage();
    var prevScroll = stage ? stage.scrollTop : 0;
    closeLookup(false);
    clearThreadTimer();
    state.threadPostId = null;
    state.dmThreadConvId = String(conv.id);
    state.dmThreadConv = conv;
    var lastItem = conv.last_item || null;
    state.fedThreadItemId = lastItem && lastItem.id ? String(lastItem.id) : null;
    state.fedThreadLoading = Boolean(state.fedThreadItemId);
    scope.setAttribute("data-thread-open", "1");
    host.hidden = false;
    syncTimelineCurrent();
    var shell = ensureThreadShell();
    var titleEl = document.getElementById("uh-thread-title");
    var accs = Array.isArray(conv.accounts) ? conv.accounts : [];
    var names = accs.map(function (a) { return a.name || a.handle || a.iri || ""; }).filter(Boolean).join(", ") || tr("home.conversations.title");
    if (titleEl) titleEl.textContent = tr("home.thread.dm_title", { names: names });
    var linkEl = shell && shell.querySelector("[data-uh-th-permalink]");
    if (linkEl) linkEl.hidden = true;
    renderThreadQuickReply({ kind: "dm", target: names });

    var markConvRead = Boolean(conv.unread);
    if (markConvRead) {
      conv.unread = false;
      conv.unread_count = 0;
      state.conversations.forEach(function (c) {
        if (String(c.id) === String(conv.id)) {
          c.unread = false;
          c.unread_count = 0;
        }
      });
      if (state.activeView === "conversations") renderTimeline();
      fetch("/api/federation/conversations/" + encodeURIComponent(String(conv.id)) + "/read", {
        method: "POST",
        credentials: "same-origin",
        headers: { Accept: "application/json" }
      }).then(function () { loadOwnerSidebarMeta(true); }).catch(function () {});
    }

    var paintMessages = function (entries) {
      var sh = ensureThreadShell();
      if (!sh) return;
      var statusEl = sh.querySelector(".uh-th-status-slot");
      var ancEl = sh.querySelector(".uh-th-ancestors");
      var focusEl = sh.querySelector(".uh-th-focus-slot");
      var headEl = sh.querySelector(".uh-th-replies-head");
      var repliesEl = sh.querySelector(".uh-th-replies");
      if (statusEl) statusEl.replaceChildren();
      if (ancEl) ancEl.replaceChildren();
      if (focusEl) focusEl.replaceChildren();
      if (headEl) headEl.innerHTML = '<span>' + esc(tr("home.conversations.messages_count", { count: entries.length })) + '</span><span class="uh-chip ap">' + esc(tr("home.post.vis_direct")) + "</span>";
      if (repliesEl) {
        repliesEl.innerHTML = entries.length
          ? entries.map(function (entry) {
              var norm = Object.assign({ _source: "fed", object_url: entry.object_iri || entry.url || "" }, entry);
              if (markConvRead) norm.unread = false;
              return postItemHtml(norm);
            }).join("")
          : '<div class="uh-th-empty">' + esc(tr("home.conversations.empty")) + "</div>";
      }
      var bodyBox = sh.querySelector(".uh-th-body");
      if (bodyBox) bodyBox.scrollTop = bodyBox.scrollHeight;
      if (stage && stage.scrollTop !== prevScroll) stage.scrollTop = prevScroll;
      scheduleStickyGeometry();
    };

    var fallbackList = lastItem ? [lastItem] : [];
    paintMessages(fallbackList);
    if (o.focusInput) {
      var qrIn = document.getElementById("uh-th-quickreply-input");
      if (qrIn) qrIn.focus({ preventScroll: true });
    } else if (titleEl && !o.isRefresh) {
      titleEl.focus({ preventScroll: true });
    }

    if (state.fedThreadItemId) {
      var reqSeq = ++state.threadRequestSeq;
      fetch("/api/federation/timeline/" + encodeURIComponent(state.fedThreadItemId), { cache: "no-store", credentials: "same-origin", headers: { Accept: "application/json" } })
        .then(function (r) { return r.ok ? r.json() : null; })
        .catch(function () { return null; })
        .then(function (data) {
          if (reqSeq !== state.threadRequestSeq || state.dmThreadConvId !== String(conv.id)) return;
          state.fedThreadLoading = false;
          if (data && data.item) {
            state.fedThreadData = data;
            var list = Array.isArray(data.thread) && data.thread.length ? data.thread : [data.item];
            paintMessages(list);
          }
        });
    }
  }

  function syncFedItemUnreadState(itemId, isUnread) {
    var idStr = String(itemId);
    var next = Boolean(isUnread);
    state.items.forEach(function (it) {
      if (it && it._source === "fed" && String(it.id) === idStr) {
        it.unread = next;
      }
    });
    if (state.itemIndex["fed:" + idStr]) {
      state.itemIndex["fed:" + idStr].unread = next;
    }
    if (state.fedThreadData) {
      if (state.fedThreadData.item && String(state.fedThreadData.item.id) === idStr) {
        state.fedThreadData.item.unread = next;
      }
      if (Array.isArray(state.fedThreadData.thread)) {
        state.fedThreadData.thread.forEach(function (entry) {
          if (entry && String(entry.id) === idStr) entry.unread = next;
        });
      }
    }
    var tip = tr(next ? "home.filters.toggle_read" : "home.filters.toggle_unread");
    var cards = document.querySelectorAll("#home-ap-timeline .uh-post[data-uh-fed-id], #home-ap-thread .uh-post[data-uh-fed-id]");
    cards.forEach(function (card) {
      if (card.getAttribute("data-uh-fed-id") !== idStr) return;
      card.classList.toggle("is-unread", next);
      var btn = card.querySelector("[data-uh-toggle-unread]");
      if (btn && btn.getAttribute("data-uh-toggle-unread") === idStr) {
        btn.setAttribute("data-uh-unread-val", next ? "1" : "0");
        btn.setAttribute("title", tip);
        btn.setAttribute("aria-label", tip);
        var dot = btn.querySelector(".uh-unread-dot");
        if (dot) dot.classList.toggle("is-read", !next);
      }
    });
    if (state.unreadOnly) {
      var remainingUnread = state.items.filter(function (it) { return it && it._source === "fed" && it.unread; }).length;
      state.total = remainingUnread;
      var chipEl = document.querySelector("#home-ap-timeline .uh-tl-title-wrap .uh-chip");
      if (chipEl) chipEl.textContent = String(remainingUnread);
    }
  }

  function openFedThread(itemId, opts) {
    if (!itemId || !state.actor || !isOwnerHome()) return;
    var o = opts || {};
    var host = document.getElementById("home-ap-thread");
    var scope = document.querySelector(".home-b-scope");
    if (!host || !scope) return;
    var stage = getHomeStage();
    var prevScroll = stage ? stage.scrollTop : 0;
    closeLookup(false);
    clearThreadTimer();
    state.threadPostId = null;
    state.dmThreadConvId = null;
    state.dmThreadConv = null;
    state.fedThreadItemId = String(itemId);
    state.fedThreadLoading = true;
    scope.setAttribute("data-thread-open", "1");
    host.hidden = false;
    syncTimelineCurrent();
    if (!o.isRefresh) {
      renderThreadLoading();
      var titleInit = document.getElementById("uh-thread-title");
      if (titleInit) titleInit.textContent = tr("home.thread.title");
    }
    if (stage && stage.scrollTop !== prevScroll) stage.scrollTop = prevScroll;
    scheduleStickyGeometry();
    var reqSeq = ++state.threadRequestSeq;

    var fetchItem = function () {
      return fetch("/api/federation/timeline/" + encodeURIComponent(String(itemId)), { cache: "no-store", credentials: "same-origin", headers: { Accept: "application/json" } })
        .then(function (r) { return r.ok ? r.json() : null; })
        .catch(function () { return null; });
    };
    fetchItem().then(function (data) {
      if (reqSeq !== state.threadRequestSeq) return;
      state.fedThreadLoading = false;
      var shell = ensureThreadShell();
      if (!shell) return;
      var linkEl = shell.querySelector("[data-uh-th-permalink]");
      var statusEl = shell.querySelector(".uh-th-status-slot");
      var ancEl = shell.querySelector(".uh-th-ancestors");
      var focusEl = shell.querySelector(".uh-th-focus-slot");
      var headEl = shell.querySelector(".uh-th-replies-head");
      var repliesEl = shell.querySelector(".uh-th-replies");
      if (statusEl) statusEl.replaceChildren();
      if (!data || !data.item) {
        if (linkEl) linkEl.hidden = true;
        if (ancEl) ancEl.replaceChildren();
        if (focusEl) focusEl.innerHTML = '<div class="uh-th-empty">' + esc(tr("home.thread.empty")) + "</div>";
        if (headEl) headEl.replaceChildren();
        if (repliesEl) repliesEl.replaceChildren();
        renderThreadQuickReply(null);
        return;
      }
      state.fedThreadData = data;
      var item = Object.assign({ _source: "fed", object_url: data.item.object_iri || data.item.url || "" }, data.item);
      var wasUnread = Boolean(item.unread);
      var hadStaleUnread = state.items.some(function (it) { return it && it._source === "fed" && String(it.id) === String(item.id) && it.unread; });
      if (wasUnread) {
        item.unread = false;
        data.item.unread = false;
      }
      if (linkEl) {
        var permUrl = safeFrameUrl(item.url || item.object_iri);
        if (permUrl) {
          linkEl.href = permUrl;
          linkEl.target = "_blank";
          linkEl.rel = "noopener noreferrer";
          linkEl.hidden = false;
        } else {
          linkEl.hidden = true;
        }
      }
      var threadList = Array.isArray(data.thread) ? data.thread : [];
      var ancestors = [];
      var replies = [];
      var seenFocus = false;
      threadList.forEach(function (entry) {
        if (!entry) return;
        var isFocus = String(entry.id) === String(item.id) || (entry.object_iri && item.object_iri && entry.object_iri === item.object_iri);
        if (isFocus) { seenFocus = true; return; }
        if (!seenFocus) ancestors.push(entry);
        else replies.push(entry);
      });
      var renderMini = function (entry) {
        var norm = Object.assign({ _source: "fed", object_url: entry.object_iri || entry.url || "" }, entry);
        return postItemHtml(norm);
      };
      if (ancEl) ancEl.innerHTML = ancestors.map(renderMini).join("");
      if (focusEl) focusEl.innerHTML = '<div class="uh-th-focus">' + postItemHtml(item) + "</div>";
      if (headEl) {
        headEl.innerHTML = '<span>' + esc(tr("home.thread.replies", { count: replies.length })) + "</span>"
          + '<button type="button" class="uh-btn sm pri" data-uh-fed-reply="' + esc(String(item.id)) + '">' + icon("comment") + "<span>" + esc(tr("home.post.reply")) + "</span></button>";
      }
      if (repliesEl) {
        repliesEl.innerHTML = replies.length
          ? replies.map(renderMini).join("")
          : '<div class="uh-th-empty">' + esc(tr("home.thread.empty")) + "</div>";
      }
      var targetLabel = (item.author && (item.author.handle || item.author.name)) || "";
      renderThreadQuickReply({ kind: item.visibility === "direct" ? "dm" : "fed", target: targetLabel });
      if (window.ClaireApInteractions) window.ClaireApInteractions.refresh(shell);
      loadInteractionStates([item].concat(ancestors, replies).map(function (e) { return { object_url: e.object_iri || e.url || "" }; }));
      observeTranslations(shell);
      if (stage && stage.scrollTop !== prevScroll) stage.scrollTop = prevScroll;
      if (!o.isRefresh) {
        var titleEl = document.getElementById("uh-thread-title");
        if (titleEl) titleEl.focus({ preventScroll: true });
      }
      scheduleStickyGeometry();
      syncFedItemUnreadState(item.id, Boolean(item.unread));
      if (wasUnread) {
        fetch("/api/federation/timeline/" + encodeURIComponent(String(item.id)), {
          method: "PATCH",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify({ unread: false })
        }).then(function (r) {
          return r.ok ? r.json().catch(function () { return null; }) : null;
        }).then(function (patchData) {
          if (patchData && patchData.counts) {
            state.sidebarCounts = patchData.counts;
            renderSidebarNav();
          }
          loadOwnerSidebarMeta(true);
        }).catch(function () {});
      } else if (hadStaleUnread) {
        loadOwnerSidebarMeta(true);
      }
      if (!o.isRefresh) {
        fetch("/api/federation/timeline/" + encodeURIComponent(String(item.id)) + "/context", {
          method: "POST",
          credentials: "same-origin",
          headers: { Accept: "application/json" }
        }).catch(function () {});
      }
    });
  }

  function getPaletteCommands() {
    if (!state.actor) return [];
    var cmds = [];
    if (isOwnerHome()) {
      cmds.push(
        { id: "uh-compose", iconName: "edit", label: tr("home.palette.new_note"), keywords: "note post write compose 노트 작성 글쓰기", run: function () { openCompose({ mode: "new" }); } },
        { id: "uh-fed-home", iconName: "home", label: tr("home.palette.fed_home"), keywords: "federated home stream timeline 연합 홈", run: function () { selectView("fed-home"); } },
        { id: "uh-own-posts", iconName: "user", label: tr("home.palette.own_posts"), keywords: "my posts profile 내 게시물 프로필", run: function () { selectView("own-posts"); } },
        { id: "uh-mentions", iconName: "comment", label: tr("home.palette.mentions"), keywords: "mentions replies 멘션 답글", run: function () { selectView("mentions"); } },
        { id: "uh-conversations", iconName: "mail", label: tr("home.palette.conversations"), keywords: "dm direct messages conversations 대화", run: function () { selectView("conversations"); } },
        { id: "uh-bookmarks", iconName: "bookmark", label: tr("home.palette.bookmarks"), keywords: "bookmarks starred 북마크", run: function () { selectView("bookmarks"); } },
        { id: "uh-activity", iconName: "bell", label: tr("home.palette.activity"), keywords: "activity notifications likes boosts 알림 활동", run: function () { selectView("activity"); } },
        { id: "uh-quotes", iconName: "quote", label: tr("home.palette.quotes"), keywords: "quotes requests 인용 요청", run: function () { selectView("quotes"); } },
        { id: "uh-blocks", iconName: "block", label: tr("home.palette.blocks"), keywords: "blocks muted blocked 차단 목록", run: function () { selectView("blocks"); } },
        { id: "uh-new-list", iconName: "plus", label: tr("home.palette.new_list"), keywords: "create new list 새 리스트 만들기", run: function () { openListEditor(null); } }
      );
      state.lists.forEach(function (lst) {
        cmds.push({
          id: "uh-list-" + lst.id,
          iconName: "list",
          label: tr("home.palette.open_list", { title: lst.title }),
          keywords: "list 리스트 " + (lst.title || ""),
          run: function () { selectView("list", { listId: String(lst.id) }); }
        });
      });
      state.savedViews.forEach(function (sv) {
        cmds.push({
          id: "uh-saved-" + sv.id,
          iconName: sv.view_kind === "tag" ? "tag" : "layers",
          label: tr("home.palette.open_view", { title: sv.title }),
          keywords: "saved view tag 저장된 뷰 " + (sv.title || ""),
          run: function () { selectView("saved", { savedId: String(sv.id) }); }
        });
      });
    } else {
      cmds.push(
        { id: "uh-pub-all", iconName: "home", label: tr("home.sidebar.type_all"), keywords: "posts all 전체", run: function () { selectView("own-posts", { ownKind: "all" }); } },
        { id: "uh-pub-note", iconName: "edit", label: tr("home.sidebar.type_note"), keywords: "notes 노트", run: function () { selectView("own-posts", { ownKind: "note" }); } },
        { id: "uh-pub-media", iconName: "image", label: tr("home.sidebar.type_media"), keywords: "media 미디어", run: function () { selectView("own-posts", { ownKind: "media" }); } },
        { id: "uh-pub-poll", iconName: "chart", label: tr("home.sidebar.type_poll"), keywords: "polls 투표", run: function () { selectView("own-posts", { ownKind: "poll" }); } }
      );
    }
    return cmds;
  }

  function openListEditor(existingList) {
    var sb = window.ClaireUserHomeSidebar;
    if (!sb || !isOwnerHome()) return;
    sb.openListDialog(existingList, {
      onSaved: function (savedList, created) {
        showToast(tr("home.lists.saved"));
        loadOwnerSidebarMeta(true);
        if (created && savedList && savedList.id) {
          if (!state.lists.some(function (l) { return String(l.id) === String(savedList.id); })) {
            state.lists.push(savedList);
          }
          selectView("list", { listId: String(savedList.id) });
        } else if (state.activeView === "list" && savedList && String(state.activeListId) === String(savedList.id)) {
          state.lists = state.lists.map(function (l) { return String(l.id) === String(savedList.id) ? savedList : l; });
          renderSidebarNav();
          fetchActiveView(false);
        }
      },
      onDeleted: function (deletedId) {
        showToast(tr("home.lists.deleted"));
        state.lists = state.lists.filter(function (l) { return String(l.id) !== String(deletedId); });
        loadOwnerSidebarMeta(true);
        if (state.activeView === "list" && String(state.activeListId) === String(deletedId)) {
          selectView("fed-home");
        } else {
          renderSidebarNav();
        }
      }
    });
  }

  function clearThreadTimer() {
    if (state.threadTimer !== null) {
      window.clearTimeout(state.threadTimer);
      state.threadTimer = null;
    }
  }

  function profileBasePath() {
    var meta = document.querySelector('meta[name="claire-api-base"]');
    var base = (meta && meta.getAttribute("content")) || "";
    if (base && base !== "__CLAIRE_API_BASE__" && base !== "/") {
      return base.replace(/\/+$/, "") + "/";
    }
    if (state.actor && state.actor.username) {
      return "/@" + encodeURIComponent(String(state.actor.username)) + "/";
    }
    return "";
  }

  function urlConnectionsView() {
    var base = profileBasePath();
    if (!base) return null;
    var path = window.location.pathname || "/";
    if (path === base + "followers" || path === base + "followers/") return "followers";
    if (path === base + "following" || path === base + "following/") return "following";
    return null;
  }

  function urlPostId() {
    try {
      var val = new URLSearchParams(window.location.search).get("post");
      return val && val.trim() ? val.trim() : null;
    } catch (_) {
      return null;
    }
  }

  function isWorkspaceSubroutePath() {
    var base = profileBasePath();
    var path = window.location.pathname || "/";
    if (!base || !path.startsWith(base)) return false;
    var rel = path.slice(base.length).replace(/\/+$/, "");
    return rel === "documents" || rel.startsWith("documents/") || rel === "entities" || rel.startsWith("entities/");
  }

  function syncUserHomeUrl(opts, mode) {
    if (!window.history || mode === "none") return;
    if (isWorkspaceSubroutePath()) return;
    if (document.body && document.body.dataset && document.body.dataset.centerView && document.body.dataset.centerView !== "home") return;
    try {
      var u = new URL(window.location.href);
      var base = profileBasePath();
      var conn = opts && (opts.connections === "followers" || opts.connections === "following") ? opts.connections : null;
      var postId = opts && opts.post ? String(opts.post) : null;
      if (base) u.pathname = conn ? (base + conn) : base;
      if (postId) u.searchParams.set("post", postId);
      else u.searchParams.delete("post");
      if (opts && opts.view) u.searchParams.set("view", String(opts.view));
      else if (opts && Object.prototype.hasOwnProperty.call(opts, "view")) u.searchParams.delete("view");
      if (opts && opts.listId) u.searchParams.set("list_id", String(opts.listId));
      else if (opts && Object.prototype.hasOwnProperty.call(opts, "listId")) u.searchParams.delete("list_id");
      if (opts && opts.tag) u.searchParams.set("tag", String(opts.tag));
      else if (opts && Object.prototype.hasOwnProperty.call(opts, "tag")) u.searchParams.delete("tag");
      if (opts && opts.author) u.searchParams.set("author", String(opts.author));
      else if (opts && Object.prototype.hasOwnProperty.call(opts, "author")) u.searchParams.delete("author");
      var next = u.pathname + u.search + u.hash;
      var current = window.location.pathname + window.location.search + window.location.hash;
      if (next === current) return;
      var historyState = { uhPost: postId || null, uhConn: conn || null };
      if (mode === "replace") window.history.replaceState(historyState, "", next);
      else window.history.pushState(historyState, "", next);
    } catch (_) {}
  }

  function findTimelinePostEl(postId) {
    if (!postId) return null;
    var feed = document.getElementById("home-ap-timeline");
    if (!feed) return null;
    var nodes = feed.querySelectorAll(".uh-post[data-uh-post-id]");
    for (var i = 0; i < nodes.length; i++) {
      if (nodes[i].getAttribute("data-uh-post-id") === String(postId)) return nodes[i];
    }
    return null;
  }

  function syncTimelineCurrent() {
    var feed = document.getElementById("home-ap-timeline");
    if (!feed) return;
    feed.querySelectorAll(".uh-post[data-uh-post-id]").forEach(function (el) {
      var active = state.threadPostId !== null && el.getAttribute("data-uh-post-id") === String(state.threadPostId);
      el.classList.toggle("is-current", active);
      if (active) el.setAttribute("aria-current", "true");
      else el.removeAttribute("aria-current");
    });
    feed.querySelectorAll(".uh-post[data-uh-fed-id]").forEach(function (el) {
      var active = state.fedThreadItemId !== null && state.dmThreadConvId === null && el.getAttribute("data-uh-fed-id") === String(state.fedThreadItemId);
      el.classList.toggle("is-current", active);
      if (active) el.setAttribute("aria-current", "true");
      else el.removeAttribute("aria-current");
    });
    feed.querySelectorAll(".uh-dm-row[data-uh-dm-id]").forEach(function (el) {
      var active = state.dmThreadConvId !== null && el.getAttribute("data-uh-dm-id") === String(state.dmThreadConvId);
      el.classList.toggle("is-current", active);
      if (active) el.setAttribute("aria-current", "true");
      else el.removeAttribute("aria-current");
    });
  }

  function threadStatusHtml(refresh) {
    if (!refresh || refresh.status !== "running") return "";
    return '<div class="uh-th-note" role="status"><span class="uh-th-spin" aria-hidden="true"></span><span>' + esc(tr("home.thread.fetching")) + "</span></div>";
  }

  function threadOriginLabelHtml(entry) {
    if (!entry || entry.local) return "";
    if (entry.origin_kind === "claire") return '<span class="uh-th-origin">' + esc(tr("home.thread.origin_claire")) + "</span>";
    if (entry.origin_kind === "remote") return '<span class="uh-th-origin">' + esc(tr("home.thread.origin_remote")) + "</span>";
    return "";
  }

  // The text part of a thread entry: the mention row, the content warning, and the paragraphs. While the translation of the entry shows, its paragraphs and the text of its warning replace the original ones.
  function threadNodeBodyHtml(entry) {
    var shown = translatedFields(entry.iri);
    var view = entry;
    if (shown) {
      view = Object.assign({}, entry);
      if (Array.isArray(shown.segments) && shown.segments.length) {
        view.text = shown.segments;
        if (shown.target_language) view.language = shown.target_language;
      }
      if (shown.summary) view.summary = shown.summary;
    }
    var mentionsHtml = leadMentionsRowHtml(entry);
    var bodyContent = segmentsHtml(view);
    if (view.summary || entry.sensitive) {
      var cwText = view.summary ? tr("home.timeline.cw_prefix", { summary: view.summary }) : tr("home.timeline.cw_prefix", { summary: "" });
      bodyContent = mentionsHtml + '<details class="uh-cw"><summary>' + esc(cwText) + "</summary>" + bodyContent + "</details>";
    } else {
      bodyContent = mentionsHtml + bodyContent;
    }
    if (entry.own_continuation) {
      bodyContent = '<p class="uh-self-mark">↳ ' + esc(tr("home.timeline.continues")) + "</p>" + bodyContent;
    }
    return bodyContent;
  }

  function threadNodeHtml(entry, opts) {
    var o = opts || {};
    var author = entry.author || {};
    var authorLabel = author.name || author.handle || author.iri || "";
    var authorHref = webUrl(author.iri);
    var authorEl = authorHref
      ? '<a class="uh-post-author" href="' + esc(authorHref) + '" target="_blank" rel="nofollow noopener noreferrer">' + esc(authorLabel) + "</a>"
      : '<span class="uh-post-author">' + esc(authorLabel) + "</span>";
    var timeHtml = formatTimeHtml(entry.published, "relative");
    var timeHref = webUrl(entry.url || entry.iri);
    var timeEl = timeHtml ? (timeHref ? '<a href="' + esc(timeHref) + '" target="_blank" rel="nofollow noopener noreferrer">' + timeHtml + "</a>" : timeHtml) : "";
    // An entry with an address and a text gets the translation control, at the end of its meta line.
    var hasText = Boolean(entry.summary || segmentsPlainText(entry.text).trim());
    var translateHtml = entry.iri && hasText ? translationControlSlotHtml(entry.iri, entry.language) : "";
    var bodyContent = entry.iri && hasText ? translationBodySlotHtml("node", entry.iri, threadNodeBodyHtml(entry)) : threadNodeBodyHtml(entry);
    var hiddenBadge = entry.hidden ? '<span class="uh-chip">' + esc(tr("home.thread.hidden_badge")) + "</span>" : "";
    var frameUrl = safeFrameUrl(entry.frame_url);
    var isFrameOpen = Boolean(entry.iri && state.threadOpenFrames[entry.iri] && frameUrl);
    var frameBtn = frameUrl
      ? '<button type="button" class="uh-btn sm uh-th-body-btn" data-uh-th-frame="' + esc(entry.iri || "") + '" data-uh-th-frame-url="' + esc(frameUrl) + '" data-uh-th-frame-author="' + esc(authorLabel) + '" aria-expanded="' + (isFrameOpen ? "true" : "false") + '">' + esc(tr(isFrameOpen ? "home.thread.hide_body" : "home.thread.show_body")) + "</button>"
      : "";
    var modBtn = o.moderationUrl && entry.hideable
      ? '<button type="button" class="uh-th-mod" data-uh-th-hide="' + esc(entry.iri || "") + '" data-uh-th-hidden="' + (entry.hidden ? "1" : "0") + '">' + esc(tr(entry.hidden ? "home.thread.unhide" : "home.thread.hide")) + "</button>"
      : "";
    var remoteModBtns = "";
    if (isSignedInViewer() && !entry.local && author.iri) {
      var block = findUserBlock(author.iri, author.handle);
      var blockBtn = block
        ? '<button type="button" class="uh-th-mod" data-uh-unblock-actor="' + esc(block.id) + '" data-uh-block-iri="' + esc(author.iri) + '" data-uh-block-label="' + esc(authorLabel) + '">' + esc(tr("synd.client.action.unblock_actor")) + "</button>"
        : '<button type="button" class="uh-th-mod" data-uh-block-actor="' + esc(author.iri) + '" data-uh-block-handle="' + esc(author.handle || "") + '" data-uh-block-label="' + esc(authorLabel) + '">' + esc(tr("synd.client.action.block_actor")) + "</button>";
      var reportBtn = '<button type="button" class="uh-th-mod" data-uh-report-target="' + esc(author.iri) + '" data-uh-report-object="' + esc(entry.iri || entry.url || "") + '" data-uh-report-label="' + esc(authorLabel) + '">' + esc(tr("synd.client.action.report")) + "</button>";
      remoteModBtns = blockBtn + reportBtn;
    }
    var rightFoot = modBtn + remoteModBtns;
    var iframeHtml = isFrameOpen
      ? '<iframe class="uh-th-frame" sandbox="" referrerpolicy="no-referrer" title="' + esc(tr("home.thread.frame_title", { author: authorLabel })) + '" src="' + esc(frameUrl) + '"></iframe>'
      : "";
    var footItems = frameBtn || rightFoot ? '<div class="uh-post-foot"><span>' + frameBtn + '</span><span class="uh-th-mod-group">' + rightFoot + "</span></div>" : "";

    var authorAvatar = safeMediaUrl(author.avatar_url) || (state.actor && author.iri === state.actor.actor_url ? actorAvatarUrl(state.actor) : null);
    return (
      '<div class="uh-th-node' + (o.line ? " has-line" : "") + '">'
      + avatarHtml({ tag: "span", className: "uh-ava sm", url: authorAvatar, initial: nameInitial(author) })
      + '<div class="uh-post-meta">'
      + authorEl
      + (author.handle ? "<span>" + esc(author.handle) + "</span>" : "")
      + (timeEl ? "<span>·</span>" + timeEl : "")
      + threadOriginLabelHtml(entry)
      + hiddenBadge
      + translateHtml
      + "</div>"
      + '<div class="uh-th-node-content">'
      + bodyContent
      + footItems
      + iframeHtml
      + "</div>"
      + "</div>"
    );
  }

  function threadAncestorsHtml(ancestors) {
    if (!Array.isArray(ancestors) || !ancestors.length) return "";
    return ancestors.map(function (anc) {
      if (!anc || anc.state === "unavailable") {
        return '<div class="uh-th-empty">' + esc(tr("home.timeline.parent_unavailable")) + "</div>";
      }
      return threadNodeHtml(anc, { line: true });
    }).join("");
  }

  // The own note of the open thread, for its author: { id, content, summary, language }, or null.
  function ownThreadNote(data, post) {
    var note = data && data.actions && data.actions.note;
    return note && post && String(note.id) === String(post.id) ? note : null;
  }

  function ownNoteControlsHtml(note) {
    if (!note) return "";
    if (state.noteDeleteArmed) {
      return '<span class="uh-th-own" role="group"><span class="uh-th-own-msg">' + esc(tr("synd.compose.delete_confirm")) + "</span>"
        + '<button type="button" class="uh-btn sm danger" data-uh-note-delete-confirm' + (state.noteBusy ? " disabled" : "") + ">" + esc(tr("common.action.confirm")) + "</button>"
        + '<button type="button" class="uh-btn sm" data-uh-note-delete-cancel>' + esc(tr("common.action.cancel")) + "</button></span>";
    }
    return '<span class="uh-th-own"><button type="button" class="uh-th-mod" data-uh-note-edit aria-expanded="' + (state.noteEditing ? "true" : "false") + '">' + icon("edit") + esc(tr("synd.compose.action.edit")) + "</button>"
      + '<button type="button" class="uh-th-mod danger" data-uh-note-delete>' + icon("trash") + esc(tr("synd.compose.action.delete")) + "</button></span>";
  }

  // The edit form of the own note: the mention field, the text, and the content warning. The language and the quote policy stay as they are.
  function ownNoteEditHtml(note) {
    if (!note || !state.noteEditing) return "";
    return '<form class="uh-inline-panel-body uh-th-edit" id="uh-th-edit-form" aria-labelledby="uh-th-edit-title">'
      + '<div class="uh-inline-panel-head"><h3 id="uh-th-edit-title">' + esc(tr("synd.compose.title.edit")) + "</h3></div>"
      + '<div class="ingest-field"><label class="ingest-label" for="uh-th-edit-cw">' + esc(tr("home.note_dlg.cw_label")) + '</label><input id="uh-th-edit-cw" type="text" maxlength="500" autocomplete="off"/></div>'
      + '<div id="uh-th-edit-mentions" class="ingest-field"></div>'
      + '<div class="ingest-field"><label class="ingest-label" for="uh-th-edit-text">' + esc(tr("home.note_dlg.content_label")) + '</label><textarea id="uh-th-edit-text" rows="5" required></textarea></div>'
      + '<p id="uh-th-edit-msg" class="claire-dialog-msg" role="status" aria-live="polite"></p>'
      + '<div class="uh-inline-panel-foot"><button type="button" class="uh-btn" data-uh-note-edit-cancel>' + esc(tr("common.action.cancel")) + '</button><button type="submit" class="uh-btn pri" id="uh-th-edit-submit">' + esc(tr("synd.compose.submit_edit")) + "</button></div>"
      + "</form>";
  }

  function threadFocusHtml(post, data) {
    var actor = state.actor || {};
    var ownNote = ownThreadNote(data, post);
    var isArticle = post.kind === "Article";
    var kindChip = isArticle
      ? '<span class="uh-chip kb">' + icon("book") + esc(tr("home.timeline.kind_article")) + "</span>"
      : '<span class="uh-chip ap">' + icon("comment") + esc(tr("home.timeline.kind_note")) + "</span>";
    var editedChip = post.edited_at ? '<span class="uh-chip">' + esc(tr("home.timeline.edited")) + "</span>" : "";
    var langChip = post.language ? '<span class="uh-chip">' + esc(post.language) + "</span>" : "";
    var timeHtml = formatTimeHtml(post.published_at, "dateTime");
    var actionType = tr("home.thread.published");
    var quoteHtml = post.quote && post.quote.iri
      ? '<div class="uh-quote-box' + (post.quote.state === "pending" ? " pending" : "") + '">'
        + esc(tr("home.timeline.quote_label", { state: quoteStateLabel(post.quote.state || "pending") }))
        + ": <code>" + esc(post.quote.iri) + "</code></div>"
      : "";

    return (
      '<div class="uh-th-focus">'
      + '<div class="uh-th-focus-meta">'
      + avatarHtml({ tag: "span", className: "uh-ava", url: actorAvatarUrl(actor), initial: avatarInitial(actor) })
      + '<div><div class="uh-post-author">' + esc(actor.display_name || "") + '</div><div class="uh-th-focus-sub">' + esc(actor.handle || "") + "</div></div>"
      + kindChip + editedChip + langChip
      + "</div>"
      // The meta row of the selected post does not wrap: the translation control has its own line below the row.
      + translationControlSlotHtml(post.object_url, post.language)
      + translationBodySlotHtml("focus", post.object_url, postBodySectionHtml(post))
      + quoteHtml
      + '<div class="uh-th-focus-time">' + timeHtml + (timeHtml ? " · " : "") + esc(actionType) + "</div>"
      + '<div class="uh-post-foot">'
      + interactionsHtml(post, actor)
      + '<span class="uh-chip">' + esc(tr("home.timeline.quote_policy", { policy: post.quote_policy || "public" })) + "</span>"
      + postLinksHtml(post)
      + ownNoteControlsHtml(ownNote)
      + "</div>"
      + ownNoteEditHtml(ownNote)
      + "</div>"
    );
  }

  // The mention field of the edit form, and the values of the note.
  var editMentionField = null;
  function fillOwnNoteEdit(note) {
    var textEl = document.getElementById("uh-th-edit-text");
    if (!textEl || !note) return;
    var MF = window.ClaireMentionField;
    var host = document.getElementById("uh-th-edit-mentions");
    var split = MF ? MF.splitText(note.content || "") : null;
    editMentionField = MF && host ? MF.create({ host: host, t: tr }) : null;
    if (editMentionField) editMentionField.set(split ? split.handles : []);
    textEl.value = editMentionField && split ? split.text : (note.content || "");
    var cwEl = document.getElementById("uh-th-edit-cw");
    if (cwEl) cwEl.value = note.summary || "";
    textEl.focus();
    textEl.setSelectionRange(textEl.value.length, textEl.value.length);
  }

  function rerenderThreadFocus() {
    var host = document.getElementById("home-ap-thread");
    var focusEl = host && host.querySelector(".uh-th-focus-slot");
    if (!focusEl || !state.threadData || !state.threadData.post) return;
    focusEl.innerHTML = threadFocusHtml(state.threadData.post, state.threadData);
    if (window.ClaireApInteractions) window.ClaireApInteractions.refresh(focusEl);
    observeTranslations(focusEl);
  }

  function noteErrorText(body) {
    var code = body && body.error;
    if (code === "content_too_long" || code === "summary_too_long") return tr("synd.compose.error." + code, { limit: body.limit || "" });
    return tr("home.note_dlg.error");
  }

  function submitOwnNoteEdit() {
    var note = ownThreadNote(state.threadData, state.threadData && state.threadData.post);
    var textEl = document.getElementById("uh-th-edit-text");
    if (!note || !textEl || state.noteBusy) return;
    if (editMentionField && !editMentionField.commit()) return;
    var MF = window.ClaireMentionField;
    var cwEl = document.getElementById("uh-th-edit-cw");
    var msgEl = document.getElementById("uh-th-edit-msg");
    var submitBtn = document.getElementById("uh-th-edit-submit");
    var payload = { content: editMentionField && MF ? MF.composeContent(editMentionField.handles(), textEl.value) : textEl.value, summary: cwEl && cwEl.value.trim() ? cwEl.value.trim() : null };
    state.noteBusy = true;
    if (submitBtn) submitBtn.disabled = true;
    if (msgEl) msgEl.textContent = "";
    var postId = state.threadPostId;
    fetch("/api/federation/notes/" + encodeURIComponent(note.id), {
      method: "PATCH",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify(payload)
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (body) { return { ok: r.ok, body: body || {} }; });
    }).then(function (res) {
      state.noteBusy = false;
      if (submitBtn) submitBtn.disabled = false;
      if (!res.ok) { if (msgEl) msgEl.textContent = noteErrorText(res.body); return; }
      state.noteEditing = false;
      editMentionField = null;
      notifyUserMod(tr("synd.compose.edited_done"), "ok");
      if (state.threadPostId === postId) loadThread(postId, false);
      fetchTimeline(false);
    }).catch(function () {
      state.noteBusy = false;
      if (submitBtn) submitBtn.disabled = false;
      if (msgEl) msgEl.textContent = tr("home.note_dlg.error");
    });
  }

  function deleteOwnNote() {
    var note = ownThreadNote(state.threadData, state.threadData && state.threadData.post);
    if (!note || state.noteBusy) return;
    state.noteBusy = true;
    rerenderThreadFocus();
    fetch("/api/federation/notes/" + encodeURIComponent(note.id), {
      method: "DELETE",
      credentials: "same-origin",
      headers: { Accept: "application/json" }
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (body) { return { ok: r.ok, body: body || {} }; });
    }).then(function (res) {
      state.noteBusy = false;
      if (!res.ok) { state.noteDeleteArmed = false; rerenderThreadFocus(); notifyUserMod(tr("synd.error.request", { error: String((res.body && res.body.error) || "") }), "danger"); return; }
      state.items = state.items.filter(function (item) { return String(item.id) !== String(note.id); });
      closeThread({ history: "replace", restoreFocus: false });
      notifyUserMod(tr("synd.compose.deleted"), "ok");
      fetchTimeline(false);
    }).catch(function () {
      state.noteBusy = false;
      state.noteDeleteArmed = false;
      rerenderThreadFocus();
    });
  }

  function threadRepliesCount(data, replies) {
    if (data && data.counts && typeof data.counts.replies === "number") return data.counts.replies;
    return replies.filter(function (r) { return !r.hidden; }).length;
  }

  function threadRepliesHeadHtml(data, replies) {
    var count = threadRepliesCount(data, replies);
    var hintKey = data && data.moderation ? "home.thread.hidden_dim" : "home.thread.public_only";
    return "<span>" + esc(tr("home.thread.replies", { count: count })) + "</span><span>" + esc(tr(hintKey)) + "</span>";
  }

  function threadRepliesHtml(data, replies) {
    if (!replies.length) {
      return '<div class="uh-th-empty">' + esc(tr("home.thread.empty")) + "</div>";
    }
    var moderationUrl = data && data.moderation && data.moderation.url ? String(data.moderation.url) : "";
    return replies.map(function (r) {
      var depth = Math.max(0, Number(r.depth) || 0);
      var cls = "uh-th-reply" + (r.hidden ? " is-hidden" : "");
      return '<div class="' + cls + '" style="--depth:' + esc(String(depth)) + '">' + threadNodeHtml(r, { moderationUrl: moderationUrl }) + "</div>";
    }).join("");
  }

  function ensureThreadShell() {
    var host = document.getElementById("home-ap-thread");
    if (!host) return null;
    if (!host.querySelector(".uh-th-card")) {
      host.innerHTML =
        '<section class="uh-th-card" aria-labelledby="uh-thread-title">'
        + '<div class="uh-th-head">'
        + '<button type="button" class="uh-btn sm uh-th-back" data-uh-thread-close>← ' + esc(tr("home.thread.back")) + "</button>"
        + '<h2 id="uh-thread-title" class="uh-th-title" tabindex="-1">' + esc(tr("home.thread.title")) + "</h2>"
        + '<span class="uh-th-spacer"></span>'
        + '<a class="uh-btn sm uh-th-link" data-uh-th-permalink href="#" hidden>' + esc(tr("home.thread.open_permalink")) + " ↗</a>"
        + "</div>"
        + '<div class="uh-th-body">'
        + '<div class="uh-th-status-slot"></div>'
        + '<div class="uh-th-ancestors"></div>'
        + '<div class="uh-th-focus-slot"></div>'
        + '<div class="uh-th-replies-head"></div>'
        + '<div class="uh-th-replies"></div>'
        + "</div>"
        + '<div class="uh-th-quickreply-slot"></div>'
        + "</section>";
    }
    return host;
  }

  function renderThreadLoading() {
    var host = ensureThreadShell();
    if (!host) return;
    var linkEl = host.querySelector("[data-uh-th-permalink]");
    if (linkEl) linkEl.hidden = true;
    var statusSlot = host.querySelector(".uh-th-status-slot");
    var ancEl = host.querySelector(".uh-th-ancestors");
    var focusEl = host.querySelector(".uh-th-focus-slot");
    var headEl = host.querySelector(".uh-th-replies-head");
    var repliesEl = host.querySelector(".uh-th-replies");
    if (statusSlot) statusSlot.replaceChildren();
    if (ancEl) ancEl.replaceChildren();
    if (focusEl) focusEl.innerHTML = '<div class="uh-th-empty">' + esc(tr("home.timeline.loading")) + "</div>";
    if (headEl) headEl.replaceChildren();
    if (repliesEl) repliesEl.replaceChildren();
  }

  function focusMatchingThreadControl(container, selectorAttr, iri) {
    if (!container || !iri) return;
    var list = container.querySelectorAll("[" + selectorAttr + "]");
    for (var i = 0; i < list.length; i++) {
      if (list[i].getAttribute(selectorAttr) === iri) {
        list[i].focus();
        return;
      }
    }
  }

  function renderThreadBody(data, isPoll) {
    var host = ensureThreadShell();
    if (!host || !data || !data.post) return;
    var post = data.post;
    var replies = Array.isArray(data.replies) ? data.replies : [];
    var ancestors = Array.isArray(data.ancestors) ? data.ancestors : [];

    var linkEl = host.querySelector("[data-uh-th-permalink]");
    if (linkEl) {
      if (post.share_url) {
        linkEl.href = post.share_url;
        linkEl.hidden = false;
      } else {
        linkEl.hidden = true;
      }
    }

    var statusSlot = host.querySelector(".uh-th-status-slot");
    if (statusSlot) {
      var nextStatusHtml = threadStatusHtml(data.refresh);
      if (statusSlot.innerHTML !== nextStatusHtml) statusSlot.innerHTML = nextStatusHtml;
    }

    // A fetch of the thread can find parents: they show also during the poll. When the reader is not at the top, the selected post keeps its place on the screen.
    var ancEl = host.querySelector(".uh-th-ancestors");
    var focusEl = host.querySelector(".uh-th-focus-slot");
    if (ancEl) {
      var nextAncHtml = threadAncestorsHtml(ancestors);
      if (!isPoll || ancEl.getAttribute("data-uh-rendered") !== nextAncHtml) {
        var scroller = isPoll && focusEl ? scrollerOf(focusEl) : null;
        var anchorTop = scroller && scroller.scrollTop > 0 ? focusEl.getBoundingClientRect().top : null;
        var ancTranslation = focusedTranslationObject(ancEl);
        ancEl.innerHTML = nextAncHtml;
        ancEl.setAttribute("data-uh-rendered", nextAncHtml);
        focusTranslationControl(ancEl, ancTranslation);
        observeTranslations(ancEl);
        if (anchorTop !== null) scroller.scrollTop += focusEl.getBoundingClientRect().top - anchorTop;
      }
    }

    if (focusEl && !isPoll) {
      state.noteEditing = false;
      state.noteDeleteArmed = false;
      editMentionField = null;
      focusEl.innerHTML = threadFocusHtml(post, data);
      if (window.ClaireApInteractions) window.ClaireApInteractions.refresh(focusEl);
      observeTranslations(focusEl);
      loadInteractionStates([post]);
      renderThreadQuickReply(isOwnerHome() ? { kind: "own", target: (state.actor && state.actor.handle) || "" } : null);
    }

    var headEl = host.querySelector(".uh-th-replies-head");
    if (headEl) {
      var nextHeadHtml = threadRepliesHeadHtml(data, replies);
      if (headEl.innerHTML !== nextHeadHtml) headEl.innerHTML = nextHeadHtml;
    }

    var repliesEl = host.querySelector(".uh-th-replies");
    if (repliesEl) {
      var nextRepliesHtml = threadRepliesHtml(data, replies);
      if (repliesEl.innerHTML !== nextRepliesHtml) {
        var focusedAttr = null;
        var focusedIri = null;
        if (document.activeElement && repliesEl.contains(document.activeElement)) {
          if (document.activeElement.hasAttribute("data-uh-th-hide")) {
            focusedAttr = "data-uh-th-hide";
            focusedIri = document.activeElement.getAttribute("data-uh-th-hide");
          } else if (document.activeElement.hasAttribute("data-uh-th-frame")) {
            focusedAttr = "data-uh-th-frame";
            focusedIri = document.activeElement.getAttribute("data-uh-th-frame");
          }
        }
        var repliesTranslation = focusedTranslationObject(repliesEl);
        repliesEl.innerHTML = nextRepliesHtml;
        if (focusedAttr && focusedIri) focusMatchingThreadControl(repliesEl, focusedAttr, focusedIri);
        focusTranslationControl(repliesEl, repliesTranslation);
        observeTranslations(repliesEl);
      }
    }
  }

  // The element that scrolls the thread: a pane of the workspace, or the page.
  function scrollerOf(el) {
    for (var node = el && el.parentElement; node && node !== document.body; node = node.parentElement) {
      var overflow = window.getComputedStyle(node).overflowY;
      if ((overflow === "auto" || overflow === "scroll") && node.scrollHeight > node.clientHeight) return node;
    }
    return document.scrollingElement || document.documentElement;
  }

  // Scroll only the nearest scroll container, and only as much as necessary to show the element. The outer panes of the workspace do not move.
  function revealNearest(el) {
    var box = scrollerOf(el);
    var page = box === document.scrollingElement || box === document.documentElement;
    var top = page ? 0 : box.getBoundingClientRect().top;
    var bottom = page ? window.innerHeight : box.getBoundingClientRect().bottom;
    var rect = el.getBoundingClientRect();
    if (rect.top < top) box.scrollTop -= top - rect.top;
    else if (rect.bottom > bottom) box.scrollTop += Math.min(rect.bottom - bottom, rect.top - top);
  }

  function scheduleThreadPoll(postId, refresh) {
    clearThreadTimer();
    if (!refresh || refresh.status !== "running") return;
    if (state.threadPolls >= MAX_THREAD_POLLS) return;
    var retrySec = typeof refresh.retry === "number" && isFinite(refresh.retry) && refresh.retry > 0 ? refresh.retry : 3;
    state.threadPolls += 1;
    state.threadTimer = window.setTimeout(function () {
      if (state.threadPostId === String(postId)) {
        loadThread(postId, true, state.threadRequestSeq);
      }
    }, Math.max(50, retrySec * 1000));
  }

  function loadThread(postId, isPoll, seq) {
    var reqSeq = typeof seq === "number" ? seq : ++state.threadRequestSeq;
    fetch(apiBaseUrl("posts/" + encodeURIComponent(String(postId)) + "/thread"), { cache: "no-store", credentials: "same-origin" })
      .then(function (r) {
        if (r.status === 404) return { notFound: true };
        return r.ok ? r.json().then(function (data) { return { ok: true, data: data }; }) : { failed: true };
      })
      .then(function (res) {
        if (reqSeq !== state.threadRequestSeq || state.threadPostId !== String(postId)) return;
        state.threadLoading = false;
        if (res.notFound) {
          closeThread({ history: "replace", restoreFocus: true });
          return;
        }
        if (!res.ok || !res.data || !res.data.post) {
          state.threadError = true;
          return;
        }
        state.threadError = false;
        state.threadData = res.data;
        renderThreadBody(res.data, isPoll);
        scheduleThreadPoll(postId, res.data.refresh);
      })
      .catch(function () {
        if (reqSeq !== state.threadRequestSeq || state.threadPostId !== String(postId)) return;
        state.threadLoading = false;
        state.threadError = true;
      });
  }

  function openThread(postId, opts) {
    if (!postId || !state.actor) return;
    var o = opts || {};
    var id = String(postId);
    var host = document.getElementById("home-ap-thread");
    var scope = document.querySelector(".home-b-scope");
    if (!host || !scope) return;
    var stage = getHomeStage();
    var prevScroll = stage ? stage.scrollTop : 0;
    if (state.connectionsTab) {
      closeConnections({ history: "none", restoreFocus: false });
    }
    if (state.lookupOpen) closeLookup(false);
    state.fedThreadItemId = null;
    state.fedThreadData = null;
    state.dmThreadConvId = null;
    state.dmThreadConv = null;
    clearThreadTimer();
    if (state.threadPostId !== id) {
      state.threadOpenFrames = {};
      state.threadPolls = 0;
      state.threadData = null;
      state.noteEditing = false;
      state.noteDeleteArmed = false;
    }
    state.threadPostId = id;
    state.threadOriginPostId = o.originId ? String(o.originId) : (state.threadOriginPostId || id);
    state.threadLoading = true;
    state.threadError = false;
    var reqSeq = ++state.threadRequestSeq;

    scope.setAttribute("data-thread-open", "1");
    host.hidden = false;
    if (state.mode === "workspace" && typeof window.setCenterView === "function" && (!document.body.dataset || document.body.dataset.centerView !== "home")) {
      window.setCenterView("home");
    }
    syncTimelineCurrent();
    renderThreadLoading();
    var titleInit = document.getElementById("uh-thread-title");
    if (titleInit) titleInit.textContent = tr("home.thread.title");
    renderThreadQuickReply(null);
    if (stage && stage.scrollTop !== prevScroll) stage.scrollTop = prevScroll;
    if (o.history !== "none") syncUserHomeUrl({ post: id, connections: null }, o.history || "push");
    if (o.focusTitle !== false) {
      var titleEl = document.getElementById("uh-thread-title");
      if (titleEl) titleEl.focus({ preventScroll: true });
    }
    scheduleStickyGeometry();
    loadUserBlocks();
    loadThread(id, false, reqSeq);
  }

  function closeThread(opts) {
    var o = opts || {};
    var stage = getHomeStage();
    var prevScroll = stage ? stage.scrollTop : 0;
    clearThreadTimer();
    state.threadRequestSeq += 1;
    var originId = state.threadOriginPostId || state.threadPostId;
    state.threadPostId = null;
    state.threadOriginPostId = null;
    state.threadData = null;
    state.fedThreadItemId = null;
    state.fedThreadData = null;
    state.fedThreadLoading = false;
    state.dmThreadConvId = null;
    state.dmThreadConv = null;
    state.threadLoading = false;
    state.threadError = false;
    state.threadPolls = 0;
    state.threadOpenFrames = {};

    var host = document.getElementById("home-ap-thread");
    var scope = document.querySelector(".home-b-scope");
    if (scope) scope.setAttribute("data-thread-open", "0");
    if (host) {
      host.hidden = true;
      host.replaceChildren();
    }
    syncTimelineCurrent();
    if (stage && stage.scrollTop !== prevScroll) stage.scrollTop = prevScroll;
    scheduleStickyGeometry();
    if (o.history !== "none") syncUserHomeUrl({ post: null, connections: state.connectionsTab }, o.history || "push");
    if (o.restoreFocus !== false && originId) {
      if (state.mobileTab !== "timeline") setMobileTab("timeline", false);
      var postEl = findTimelinePostEl(originId);
      if (postEl) postEl.focus({ preventScroll: true });
    }
  }

  // --- Option C Connections & Posts Summary Panel ---

  var CONNECTION_TABS = ["posts", "following", "followers"];

  function ensureConnectionList(tab) {
    if (!state.connectionsLists[tab]) {
      state.connectionsLists[tab] = {
        items: [],
        total: null,
        nextMaxId: null,
        loading: false,
        error: false,
        loaded: false,
        hidden: false,
        reqSeq: 0
      };
    }
    return state.connectionsLists[tab];
  }

  function connectionTabLabel(tab) {
    if (tab === "posts") return tr("home.connections.tab_posts");
    if (tab === "following") return tr("home.connections.tab_following");
    return tr("home.connections.tab_followers");
  }

  function connectionTitleText(tab) {
    var actor = state.actor || {};
    if (tab === "posts") {
      return tr("home.connections.posts_title", { count: typeof actor.outbox_count === "number" ? actor.outbox_count : (state.total || 0) });
    }
    var list = state.connectionsLists[tab];
    var count = list && typeof list.total === "number" ? list.total : (tab === "followers" ? (actor.followers_count || 0) : (actor.following_count || 0));
    if (tab === "followers") return tr("home.connections.followers_title", { count: count });
    return tr("home.connections.following_title", { count: count });
  }

  function handleShortName(handle) {
    var clean = String(handle || "").trim().replace(/^@+/, "");
    var atIdx = clean.indexOf("@");
    return atIdx > 0 ? ("@" + clean.slice(0, atIdx)) : "";
  }

  function connectionDisplayInfo(item) {
    var rawName = item && (item.name || item.display_name);
    var handle = item && item.handle ? String(item.handle) : "";
    var host = item && item.host ? String(item.host) : "";
    var iri = item && item.actor_iri ? String(item.actor_iri) : "";
    var shortHandle = handleShortName(handle);
    var name = rawName ? String(rawName) : (shortHandle || tr("home.connections.unknown_account"));
    var initialSrc = (rawName || handle || "").replace(/^@+/, "").trim();
    var initial = initialSrc ? initialSrc.slice(0, 1).toUpperCase() : "?";
    return { name: name, handle: handle, host: host, iri: iri, initial: initial };
  }

  function actorTypeChipHtml(item) {
    var raw = String((item && (item.type || item.actor_type)) || "").trim();
    if (!raw || raw === "Person") return "";
    var key = raw.toLowerCase();
    if (["group", "service", "application", "organization"].indexOf(key) === -1) return "";
    return '<span class="uh-chip">' + esc(tr("home.connections.type." + key)) + "</span>";
  }

  function filteredConnectionItems(tab) {
    var list = ensureConnectionList(tab);
    var q = (state.connectionsSearch || "").trim().toLowerCase();
    if (!q) return list.items.slice();
    return list.items.filter(function (item) {
      var fields = [item.name, item.display_name, item.handle, item.host, item.actor_iri, item.software];
      return fields.some(function (val) { return val && String(val).toLowerCase().indexOf(q) !== -1; });
    });
  }

  function connectionRowKey(tab, item) {
    return tab === "followers" ? String(item.actor_iri || "") : String(item.id || "");
  }

  function connectionStatusHtml() {
    if (!state.connectionsStatus || !state.connectionsStatus.message) return "";
    var tone = state.connectionsStatus.tone ? ' data-tone="' + esc(state.connectionsStatus.tone) + '"' : "";
    return '<div class="uh-cx-status-msg"' + tone + ">" + esc(state.connectionsStatus.message) + "</div>";
  }

  function syncConnectionsStatus() {
    var slot = document.querySelector("#home-ap-connections .uh-cx-status-slot");
    if (slot) slot.innerHTML = connectionStatusHtml();
  }

  function postsSummaryHtml() {
    var actor = state.actor || {};
    var showArticle = Boolean(state.kbSummary && state.kbSummary.is_public);
    var outboxCount = typeof actor.outbox_count === "number" ? actor.outbox_count : (state.total || 0);
    var notesCount = typeof actor.notes_count === "number" ? actor.notes_count : 0;
    var articlesCount = typeof actor.articles_count === "number" ? actor.articles_count : 0;
    var cells = [
      { kind: "all", count: outboxCount, key: "home.connections.posts_all" },
      { kind: "note", count: notesCount, key: "home.connections.posts_notes" }
    ];
    if (showArticle) cells.push({ kind: "article", count: articlesCount, key: "home.connections.posts_articles" });
    var cellsHtml = '<div class="uh-px-cells' + (showArticle ? "" : " two-col") + '">'
      + cells.map(function (c) {
        return '<button type="button" class="px-cell" data-uh-px-kind="' + c.kind + '" aria-pressed="' + (state.kind === c.kind ? "true" : "false") + '">'
          + "<strong>" + esc(String(c.count)) + "</strong>"
          + "<span>" + esc(tr(c.key)) + "</span>"
          + "</button>";
      }).join("")
      + "</div>";

    var months = Array.isArray(actor.monthly_posts) ? actor.monthly_posts : [];
    var chartHtml = "";
    if (months.length) {
      var maxCount = months.reduce(function (m, row) {
        var c = Number(row && row.count) || 0;
        return c > m ? c : m;
      }, 1);
      var barsHtml = months.map(function (row) {
        var ym = String((row && row.month) || "");
        var cnt = Number(row && row.count) || 0;
        var pct = Math.round((cnt / maxCount) * 100);
        var label = tr("home.connections.monthly_item", { month: ym, count: cnt });
        return '<li class="uh-px-bar-item" title="' + esc(label) + '">'
          + '<span class="uh-px-bar" style="--pct:' + pct + '%" aria-hidden="true"></span>'
          + '<span class="sr-only">' + esc(label) + "</span>"
          + "</li>";
      }).join("");
      var firstMonth = String((months[0] && months[0].month) || "");
      var lastMonth = String((months[months.length - 1] && months[months.length - 1].month) || "");
      chartHtml = '<figure class="uh-px-chart">'
        + '<div class="uh-px-chart-head"><figcaption>' + esc(tr("home.connections.monthly_title")) + "</figcaption><span>" + esc(tr("home.connections.monthly_max", { max: maxCount })) + "</span></div>"
        + '<ol class="uh-px-bars" role="list">' + barsHtml + "</ol>"
        + '<div class="uh-px-axis"><span>' + esc(firstMonth) + "</span><span>" + esc(lastMonth) + "</span></div>"
        + "</figure>";
    }

    var lastPostHtml = "";
    if (typeof actor.last_post_at === "number" && isFinite(actor.last_post_at)) {
      var marker = "\u0000";
      var timeEl = formatTimeHtml(actor.last_post_at, "dateTime");
      lastPostHtml = '<p class="uh-px-last">' + esc(tr("home.connections.last_post", { time: marker })).split(marker).join(timeEl) + "</p>";
    } else {
      lastPostHtml = '<p class="uh-px-last">' + esc(tr("home.connections.no_posts_yet")) + "</p>";
    }

    return '<div class="uh-px">' + cellsHtml + chartHtml + lastPostHtml + "</div>";
  }

  function isFollowerMutualVisual(item) {
    return Boolean(item && (item.mutual || (item.following_state === "pending" && !item.locked)));
  }

  function connectionRowActionsHtml(tab, item, displayName, isOwner) {
    var rowKey = connectionRowKey(tab, item);
    var isBusy = Boolean(state.connectionsBusy[tab + ":" + rowKey]);
    var profileHtml = "";
    if (isOwner) {
      var target = item.handle || item.actor_iri || "";
      if (target) {
        profileHtml = '<a class="uh-btn sm" href="/syndication?stage=collect&amp;lookup=' + esc(encodeURIComponent(target)) + '" aria-label="' + esc(tr("home.connections.profile_aria", { name: displayName })) + '">' + icon("external") + esc(tr("home.connections.profile")) + "</a>";
      }
    } else if (item.url || item.actor_iri) {
      var safeHref = safeFrameUrl(item.url || item.actor_iri);
      if (safeHref) {
        var extAttrs = /^https?:\/\//i.test(safeHref) ? ' target="_blank" rel="noopener noreferrer nofollow"' : "";
        profileHtml = '<a class="uh-btn sm" href="' + esc(safeHref) + '"' + extAttrs + ' aria-label="' + esc(tr("home.connections.profile_aria", { name: displayName })) + '">' + icon("external") + esc(tr("home.connections.profile")) + "</a>";
      }
    }
    if (!isOwner) return profileHtml;

    var followBackHtml = "";
    if (tab === "followers" && !isFollowerMutualVisual(item)) {
      if (item.following_state === "pending" && item.locked) {
        followBackHtml = '<span class="uh-chip">' + esc(tr("home.connections.follow_requested")) + "</span>";
      } else {
        followBackHtml = '<button type="button" class="uh-btn sm ap" data-uh-cx-follow="' + esc(item.actor_iri) + '"' + (isBusy ? " disabled" : "") + ">" + icon("user-plus") + esc(tr("home.connections.follow_back")) + "</button>";
      }
    }

    var isArmed = Boolean(state.connectionsArmed && state.connectionsArmed.tab === tab && state.connectionsArmed.key === rowKey);
    var removeHtml;
    if (isArmed) {
      var confirmPrompt = tab === "followers" ? tr("home.connections.confirm_remove") : tr("home.connections.confirm_unfollow");
      removeHtml = '<span class="cx-confirm" role="group">'
        + '<span class="cx-confirm-label">' + esc(confirmPrompt) + "</span>"
        + '<button type="button" class="uh-btn sm danger" data-uh-cx-confirm="' + esc(rowKey) + '"' + (isBusy ? " disabled" : "") + ">" + esc(tr("home.connections.confirm_action")) + "</button>"
        + '<button type="button" class="uh-btn sm" data-uh-cx-cancel' + (isBusy ? " disabled" : "") + ">" + esc(tr("home.connections.cancel_action")) + "</button>"
        + "</span>";
    } else {
      var removeLabel = tab === "followers" ? tr("home.connections.remove_follower") : tr("home.connections.unfollow");
      removeHtml = '<button type="button" class="uh-btn sm danger" data-uh-cx-arm="' + esc(rowKey) + '"' + (isBusy ? " disabled" : "") + ">" + esc(removeLabel) + "</button>";
    }

    var followingExtrasHtml = "";
    if (isOwner && tab === "following" && item.state === "accepted" && item.actor_iri) {
      followingExtrasHtml = '<button type="button" class="uh-btn sm" data-uh-nav-author="' + esc(item.actor_iri) + '" data-uh-author-name="' + esc(displayName) + '">' + esc(tr("home.connections.view_posts")) + "</button>"
        + '<button type="button" class="uh-btn sm" data-uh-cx-list-assign="' + esc(item.actor_iri) + '" data-uh-cx-list-name="' + esc(displayName) + '" data-uh-cx-list-handle="' + esc(item.handle || "") + '">' + icon("list") + "<span>" + esc(tr("home.lists.assign_btn")) + "</span></button>";
    }

    return followBackHtml + followingExtrasHtml + profileHtml + removeHtml;
  }

  function connectionsListRegionHtml(tab) {
    var list = ensureConnectionList(tab);
    var isOwner = isOwnerHome();
    if (!canViewCollections() || list.hidden) {
      return '<div class="cx-private"><span aria-hidden="true">' + icon("lock") + "</span><div><strong>" + esc(tr("home.connections.private_title")) + "</strong><p style=\"margin:0.25rem 0 0\">" + esc(tr("home.connections.private_list")) + "</p></div></div>";
    }
    if (list.loading && !list.loaded) {
      return '<div class="cx-empty" role="status">' + esc(tr("home.timeline.loading")) + "</div>";
    }
    if (list.error && !list.loaded) {
      return '<div class="cx-error"><p style="margin:0">' + esc(tr("home.connections.load_failed")) + '</p><button type="button" class="uh-btn sm" data-uh-cx-retry>' + esc(tr("home.connections.retry")) + "</button></div>";
    }

    var filtered = filteredConnectionItems(tab);
    var bodyHtml = "";
    if (!list.items.length) {
      bodyHtml = '<div class="cx-empty">' + esc(tr(tab === "followers" ? "home.connections.followers_empty" : "home.connections.following_empty")) + "</div>";
    } else if (!filtered.length) {
      bodyHtml = '<div class="cx-empty">' + esc(tr("home.connections.search_empty")) + "</div>";
    } else {
      var rowsHtml = filtered.map(function (item, idx) {
        var info = connectionDisplayInfo(item);
        var rowKey = connectionRowKey(tab, item);
        var isCurrent = idx === state.connectionsSel;
        var stateChip = (isOwner && tab === "following" && item.state === "pending")
          ? '<span class="uh-chip warn">' + esc(tr("home.connections.pending_badge")) + "</span>"
          : (isOwner && tab === "following" && item.state === "rejected")
            ? '<span class="uh-chip warn">' + esc(tr("home.connections.rejected_badge")) + "</span>"
            : "";
        var chips = actorTypeChipHtml(item) + stateChip + (isOwner && (tab === "followers" ? isFollowerMutualVisual(item) : item.mutual) ? '<span class="uh-chip ok">' + esc(tr("home.connections.mutual")) + "</span>" : "");
        var subParts = [];
        if (info.handle) subParts.push('<code class="uh-handle-code">' + esc(info.handle) + "</code>");
        else if (info.host) subParts.push("<span>" + esc(info.host) + "</span>");
        if (item.software) subParts.push("<span>" + esc(item.software) + "</span>");
        if (isOwner && typeof item.created_at === "number" && isFinite(item.created_at)) {
          var marker = "\u0000";
          var sinceKey = tab === "followers" ? "home.connections.since_follower" : "home.connections.since_following";
          subParts.push("<span>" + esc(tr(sinceKey, { date: marker })).split(marker).join(formatTimeHtml(item.created_at, "date")) + "</span>");
        }
        var actionsHtml = connectionRowActionsHtml(tab, item, info.name, isOwner);
        return '<li class="cx-row" tabindex="-1" data-uh-cx-key="' + esc(rowKey) + '"' + (isCurrent ? ' aria-current="true"' : "") + ">"
          + avatarHtml({ tag: "div", className: "uh-avatar sm", url: item && item.avatar_url, initial: info.initial })
          + '<div class="cx-main"><div class="cx-name">' + esc(info.name) + chips + "</div>"
          + '<div class="cx-sub">' + subParts.join("") + "</div></div>"
          + (actionsHtml ? '<div class="cx-actions">' + actionsHtml + "</div>" : "")
          + "</li>";
      }).join("");
      bodyHtml = '<ul class="cx-list" aria-label="' + esc(connectionTabLabel(tab)) + '" role="list">' + rowsHtml + "</ul>";
    }

    var moreHtml = list.nextMaxId
      ? '<div class="cx-more"><button type="button" class="uh-btn sm" data-uh-cx-more' + (list.loading ? " disabled" : "") + ">" + esc(list.loading ? tr("home.timeline.loading") : tr("home.connections.more")) + "</button></div>"
      : "";
    var errMoreHtml = list.error && list.loaded
      ? '<div class="cx-error"><p style="margin:0">' + esc(tr("home.connections.load_failed")) + '</p><button type="button" class="uh-btn sm" data-uh-cx-retry>' + esc(tr("home.connections.retry")) + "</button></div>"
      : "";
    var footerHtml = "";
    if (isOwner) {
      var isHidden = Boolean(state.actor && state.actor.hide_collections);
      var footIcon = icon(isHidden ? "lock" : "globe");
      var footText = tr(isHidden ? "home.connections.owner_only_footer" : "home.connections.public_footer");
      footerHtml = '<div class="cx-foot"><span aria-hidden="true">' + footIcon + "</span><span>" + esc(footText) + '</span><a href="/account/federation#pref-federation-hide-collections">' + esc(tr("home.connections.visibility_settings")) + "</a></div>";
    }
    return bodyHtml + errMoreHtml + moreHtml + footerHtml;
  }

  function connectionCountHintText(tab) {
    var list = ensureConnectionList(tab);
    if (!list.loaded || list.hidden) return "";
    var q = (state.connectionsSearch || "").trim();
    var filtered = filteredConnectionItems(tab);
    var loadedCount = list.items.length;
    var totalCount = typeof list.total === "number" ? list.total : loadedCount;
    if (q && loadedCount < totalCount) {
      return tr("home.connections.search_partial", { shown: filtered.length, loaded: loadedCount, total: totalCount });
    }
    if (loadedCount < totalCount) {
      return tr("home.connections.loaded_count", { loaded: loadedCount, total: totalCount });
    }
    return "";
  }

  function syncConnectionsCountHint() {
    var hintEl = document.querySelector("#home-ap-connections .uh-cx-count-hint");
    if (hintEl && state.connectionsTab) hintEl.textContent = connectionCountHintText(state.connectionsTab);
  }

  function captureConnectionsFocus(host) {
    var active = document.activeElement;
    if (!host || !active || !host.contains(active)) return null;
    if (active.id === "uh-cx-search") {
      return {
        kind: "search",
        start: typeof active.selectionStart === "number" ? active.selectionStart : null,
        end: typeof active.selectionEnd === "number" ? active.selectionEnd : null
      };
    }
    var row = active.closest(".cx-row[data-uh-cx-key]");
    if (row) {
      var key = row.getAttribute("data-uh-cx-key");
      var attr = null;
      if (active === row) attr = "row";
      else if (active.hasAttribute("data-uh-cx-follow")) attr = "follow";
      else if (active.hasAttribute("data-uh-cx-arm")) attr = "arm";
      else if (active.hasAttribute("data-uh-cx-confirm")) attr = "confirm";
      else if (active.hasAttribute("data-uh-cx-cancel")) attr = "cancel";
      else if (active.matches("a[href]")) attr = "profile";
      return { kind: "row", key: key, target: attr };
    }
    return null;
  }

  function restoreConnectionsFocus(host, snap) {
    if (!host || !snap) return;
    if (snap.kind === "search") {
      var input = document.getElementById("uh-cx-search");
      if (input) {
        if (document.activeElement !== input) input.focus({ preventScroll: true });
        if (typeof snap.start === "number" && typeof snap.end === "number") {
          try { input.setSelectionRange(snap.start, snap.end); } catch (_) {}
        }
      }
      return;
    }
    if (snap.kind === "row" && snap.key) {
      var rows = host.querySelectorAll(".cx-row[data-uh-cx-key]");
      var matchedRow = null;
      for (var i = 0; i < rows.length; i++) {
        if (rows[i].getAttribute("data-uh-cx-key") === snap.key) {
          matchedRow = rows[i];
          break;
        }
      }
      if (!matchedRow) return;
      var targetEl = matchedRow;
      if (snap.target === "follow") targetEl = matchedRow.querySelector("[data-uh-cx-follow]") || matchedRow;
      else if (snap.target === "arm") targetEl = matchedRow.querySelector("[data-uh-cx-arm]") || matchedRow;
      else if (snap.target === "confirm") targetEl = matchedRow.querySelector("[data-uh-cx-confirm]") || matchedRow;
      else if (snap.target === "cancel") targetEl = matchedRow.querySelector("[data-uh-cx-cancel]") || matchedRow;
      else if (snap.target === "profile") targetEl = matchedRow.querySelector("a[href]") || matchedRow;
      if (targetEl && typeof targetEl.focus === "function") targetEl.focus({ preventScroll: true });
    }
  }

  function syncConnectionsListRegion(preserveFocus) {
    var tab = state.connectionsTab;
    if (!tab || tab === "posts") return;
    var host = document.getElementById("home-ap-connections");
    var region = host && host.querySelector(".uh-cx-list-region");
    if (!region) {
      renderConnectionsPanel();
      return;
    }
    var focusSnap = preserveFocus ? captureConnectionsFocus(host) : null;
    region.innerHTML = connectionsListRegionHtml(tab);
    syncConnectionsCountHint();
    var titleEl = document.getElementById("uh-cx-title");
    if (titleEl) titleEl.textContent = connectionTitleText(tab);
    if (focusSnap) restoreConnectionsFocus(host, focusSnap);
  }

  function dispatchFollowingCount(count) {
    if (typeof count !== "number") return;
    document.dispatchEvent(new CustomEvent("claire:following-count-changed", { detail: { count: count } }));
  }

  function clearFollowPoll() {
    if (state.followPollTimer !== null) {
      window.clearTimeout(state.followPollTimer);
      state.followPollTimer = null;
    }
    state.followPollStep = 0;
  }

  function clearHydratePoll() {
    if (state.hydratePollTimer !== null) {
      window.clearTimeout(state.hydratePollTimer);
      state.hydratePollTimer = null;
    }
    state.hydratePollStep = 0;
  }

  function hasPendingFollowBack(items) {
    return Array.isArray(items) && items.some(function (it) {
      return it && it.following_state === "pending" && !it.mutual;
    });
  }

  function mergeConnectionItems(tab, list, incomingItems) {
    if (!list || !Array.isArray(incomingItems)) return;
    if (list.items.length <= 40 && !list.nextMaxId) {
      list.items = incomingItems.slice();
      return;
    }
    var byKey = {};
    incomingItems.forEach(function (it) {
      var k = connectionRowKey(tab, it);
      if (k) byKey[k] = it;
    });
    list.items = list.items.map(function (it) {
      var k = connectionRowKey(tab, it);
      return (k && byKey[k]) ? Object.assign({}, it, byKey[k]) : it;
    });
  }

  function scheduleFollowPoll() {
    if (state.followPollTimer !== null) {
      window.clearTimeout(state.followPollTimer);
      state.followPollTimer = null;
    }
    if (!isOwnerHome() || state.connectionsTab !== "followers") {
      clearFollowPoll();
      return;
    }
    if (state.followPollStep >= FOLLOW_POLL_DELAYS.length) {
      clearFollowPoll();
      return;
    }
    var delay = FOLLOW_POLL_DELAYS[state.followPollStep++];
    state.followPollTimer = window.setTimeout(function () {
      state.followPollTimer = null;
      pollFollowersForFollowBack();
    }, delay);
  }

  function pollFollowersForFollowBack() {
    if (!isOwnerHome() || state.connectionsTab !== "followers") {
      clearFollowPoll();
      return;
    }
    if (document.hidden) {
      if (state.followPollTimer !== null) {
        window.clearTimeout(state.followPollTimer);
        state.followPollTimer = null;
      }
      return;
    }
    var list = ensureConnectionList("followers");
    var limit = Math.min(80, Math.max(40, list.items.length || 40));
    var prevPending = {};
    list.items.forEach(function (it) {
      if (it && it.actor_iri && it.following_state === "pending" && !it.mutual) {
        prevPending[it.actor_iri] = true;
      }
    });
    fetch("/api/federation/followers?limit=" + limit, { cache: "no-store", credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (r) {
        return r.json().catch(function () { return null; }).then(function (body) {
          return { ok: r.ok, status: r.status, body: body };
        });
      })
      .then(function (res) {
        if (!isOwnerHome() || state.connectionsTab !== "followers") {
          clearFollowPoll();
          return;
        }
        if (!res.ok || !res.body || !Array.isArray(res.body.items)) {
          if (hasPendingFollowBack(list.items)) scheduleFollowPoll();
          else clearFollowPoll();
          return;
        }
        mergeConnectionItems("followers", list, res.body.items);
        if (typeof res.body.total === "number") {
          list.total = res.body.total;
          if (state.actor) state.actor.followers_count = res.body.total;
        }
        var newlyAccepted = 0;
        var newlyRejected = 0;
        var acceptedAny = false;
        list.items.forEach(function (it) {
          if (!it || !it.actor_iri) return;
          var wasPending = Boolean(prevPending[it.actor_iri] || state.pendingFollowIris[it.actor_iri]);
          var wasOptimistic = Boolean(state.optimisticFollowIris[it.actor_iri]);
          if (it.mutual === true || it.following_state === "accepted") {
            if (wasOptimistic) {
              acceptedAny = true;
              delete state.optimisticFollowIris[it.actor_iri];
              delete state.pendingFollowIris[it.actor_iri];
            } else if (wasPending) {
              newlyAccepted += 1;
              acceptedAny = true;
              delete state.pendingFollowIris[it.actor_iri];
            }
          } else if (it.following_state === "rejected") {
            if (wasOptimistic) {
              newlyRejected += 1;
              delete state.optimisticFollowIris[it.actor_iri];
            }
            if (state.pendingFollowIris[it.actor_iri]) delete state.pendingFollowIris[it.actor_iri];
          } else if (it.following_state !== "pending") {
            if (wasOptimistic) delete state.optimisticFollowIris[it.actor_iri];
            if (state.pendingFollowIris[it.actor_iri]) delete state.pendingFollowIris[it.actor_iri];
          }
        });
        if (acceptedAny) {
          state.connectionsLists.following = null;
        }
        if (newlyAccepted > 0) {
          if (state.actor) {
            state.actor.following_count = (state.actor.following_count || 0) + newlyAccepted;
            dispatchFollowingCount(state.actor.following_count);
          }
          syncProfileCounters();
          state.connectionsStatus = { message: tr("home.connections.follow_accepted"), tone: "ok" };
          syncConnectionsStatus();
        } else if (newlyRejected > 0) {
          if (state.actor) {
            state.actor.following_count = Math.max(0, (state.actor.following_count || 0) - newlyRejected);
            dispatchFollowingCount(state.actor.following_count);
          }
          syncProfileCounters();
          state.connectionsLists.following = null;
          state.connectionsStatus = { message: tr("home.connections.follow_rejected"), tone: "danger" };
          syncConnectionsStatus();
        }
        syncConnectionsListRegion(true);
        if (hasPendingFollowBack(list.items)) scheduleFollowPoll();
        else clearFollowPoll();
      })
      .catch(function () {
        if (hasPendingFollowBack(list.items)) scheduleFollowPoll();
        else clearFollowPoll();
      });
  }

  function scheduleHydratePoll(tab) {
    if (state.hydratePollTimer !== null) {
      window.clearTimeout(state.hydratePollTimer);
      state.hydratePollTimer = null;
    }
    if (state.connectionsTab !== tab || (tab !== "followers" && tab !== "following")) {
      clearHydratePoll();
      return;
    }
    if (state.hydratePollStep >= HYDRATE_POLL_DELAYS.length) {
      clearHydratePoll();
      return;
    }
    var delay = HYDRATE_POLL_DELAYS[state.hydratePollStep++];
    state.hydratePollTimer = window.setTimeout(function () {
      state.hydratePollTimer = null;
      refreshConnectionsInBackground(tab);
    }, delay);
  }

  function refreshConnectionsInBackground(tab) {
    if (state.connectionsTab !== tab || (tab !== "followers" && tab !== "following") || !canViewCollections()) {
      clearHydratePoll();
      return;
    }
    var list = ensureConnectionList(tab);
    if (list.loading) return;
    var isOwner = isOwnerHome();
    var limit = Math.min(80, Math.max(40, list.items.length || 40));
    var params = new URLSearchParams();
    params.set("limit", String(limit));
    if (isOwner && tab === "following" && state.followingState !== "all") params.set("state", state.followingState);
    var url = isOwner ? ("/api/federation/" + tab + "?" + params.toString()) : apiBaseUrl("home-" + tab + "?" + params.toString());
    var reqSeq = list.reqSeq;

    fetch(url, { cache: "no-store", credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (r) {
        return r.json().catch(function () { return null; }).then(function (body) {
          return { ok: r.ok, status: r.status, body: body };
        });
      })
      .then(function (res) {
        if (state.connectionsTab !== tab || reqSeq !== list.reqSeq) return;
        if (!res.ok || !res.body || !Array.isArray(res.body.items)) {
          clearHydratePoll();
          return;
        }
        mergeConnectionItems(tab, list, res.body.items);
        if (typeof res.body.total === "number") list.total = res.body.total;
        syncConnectionsListRegion(true);
        if (res.body.hydrating === true) scheduleHydratePoll(tab);
        else clearHydratePoll();
      })
      .catch(function () {
        clearHydratePoll();
      });
  }

  function renderConnectionsPanel() {
    var host = document.getElementById("home-ap-connections");
    var tab = state.connectionsTab;
    if (!host || !tab || !state.actor) return;
    var showTabs = canViewCollections();
    var titleText = connectionTitleText(tab);
    var backBtn = '<button type="button" class="uh-btn sm uh-cx-back" data-uh-cx-close>← <span class="uh-cx-back-kb">' + esc(tr("home.connections.back_kb")) + '</span><span class="uh-cx-back-tl">' + esc(tr("home.connections.back_timeline")) + "</span></button>";
    var tabsHtml = "";
    if (showTabs) {
      tabsHtml = '<div class="uh-cx-tablist" role="tablist" focusgroup="tablist nomemory" aria-label="' + esc(tr("home.connections.tabs_aria")) + '">'
        + CONNECTION_TABS.map(function (k) {
          var isSel = tab === k;
          return '<button type="button" role="tab" class="uh-cx-tab" id="uh-cx-tab-' + k + '" data-uh-cx-tab="' + k + '" aria-selected="' + (isSel ? "true" : "false") + '" tabindex="' + (isSel ? "0" : "-1") + '"' + (isSel ? " focusgroupstart" : "") + ">" + esc(connectionTabLabel(k)) + "</button>";
        }).join("")
        + "</div>";
    }

    var bodyHtml;
    if (tab === "posts") {
      bodyHtml = postsSummaryHtml();
    } else {
      var list = ensureConnectionList(tab);
      var showSearch = canViewCollections() && !list.hidden;
      var stateTabsHtml = "";
      if (isOwnerHome() && tab === "following") {
        var states = ["all", "accepted", "pending", "rejected"];
        stateTabsHtml = '<div class="uh-cx-state-tabs" role="group">'
          + states.map(function (st) {
            return '<button type="button" class="uh-filter-chip" data-uh-following-state="' + st + '" aria-pressed="' + (state.followingState === st ? "true" : "false") + '">' + esc(tr("home.connections.state_" + st)) + "</button>";
          }).join("")
          + "</div>";
      }
      var toolsHtml = showSearch
        ? '<div class="uh-cx-tools">'
          + '<div class="uh-cx-search-wrap"><label class="sr-only" for="uh-cx-search">' + esc(tr("home.connections.search_label")) + '</label><input id="uh-cx-search" class="cx-search" type="search" value="' + esc(state.connectionsSearch) + '" placeholder="' + esc(tr("home.connections.search")) + '" autocomplete="off"/></div>'
          + '<span class="uh-cx-count-hint">' + esc(connectionCountHintText(tab)) + "</span>"
          + "</div>"
        : "";
      bodyHtml = stateTabsHtml
        + toolsHtml
        + '<div class="uh-cx-status-slot" role="status" aria-live="polite">' + connectionStatusHtml() + "</div>"
        + '<div class="uh-cx-list-region">' + connectionsListRegionHtml(tab) + "</div>";
    }

    var panelOpen = showTabs
      ? '<div class="uh-cx-tabpanel" role="tabpanel" id="uh-cx-panel" aria-labelledby="uh-cx-tab-' + esc(tab) + '">'
      : '<div class="uh-cx-tabpanel" id="uh-cx-panel">';

    host.innerHTML =
      '<section class="uh-cx-card" aria-labelledby="uh-cx-title">'
      + '<div class="uh-cx-head">'
      + '<div class="uh-cx-head-left">' + backBtn + '<h2 id="uh-cx-title" class="uh-cx-title" tabindex="-1">' + esc(titleText) + "</h2></div>"
      + tabsHtml
      + "</div>"
      + panelOpen
      + bodyHtml
      + "</div>"
      + "</section>";
  }

  function fetchConnectionsList(tab, append) {
    if (tab !== "followers" && tab !== "following") return;
    if (!canViewCollections()) {
      var blockedList = ensureConnectionList(tab);
      blockedList.hidden = true;
      blockedList.loaded = true;
      blockedList.loading = false;
      syncConnectionsListRegion();
      return;
    }
    var list = ensureConnectionList(tab);
    if (list.loading) return;
    if (append && !list.nextMaxId) return;
    list.loading = true;
    list.error = false;
    var reqSeq = ++list.reqSeq;
    syncConnectionsListRegion();

    var isOwner = isOwnerHome();
    var params = new URLSearchParams();
    params.set("limit", "40");
    if (isOwner && tab === "following" && state.followingState !== "all") params.set("state", state.followingState);
    if (append && list.nextMaxId) params.set("max_id", list.nextMaxId);
    var url = isOwner
      ? ("/api/federation/" + tab + "?" + params.toString())
      : apiBaseUrl("home-" + tab + "?" + params.toString());

    fetch(url, { cache: "no-store", credentials: "same-origin", headers: { Accept: "application/json" } })
      .then(function (r) {
        return r.json().catch(function () { return null; }).then(function (body) {
          return { ok: r.ok, status: r.status, body: body };
        });
      })
      .then(function (res) {
        if (reqSeq !== list.reqSeq) return;
        list.loading = false;
        if (res.status === 403 && res.body && res.body.error === "collections_hidden") {
          list.hidden = true;
          list.loaded = true;
          list.items = [];
          list.nextMaxId = null;
          if (state.actor) state.actor.hide_collections = true;
          syncProfileCounters();
          if (state.connectionsTab === tab) renderConnectionsPanel();
          return;
        }
        if (!res.ok || !res.body || !Array.isArray(res.body.items)) {
          list.error = true;
          if (state.connectionsTab === tab) syncConnectionsListRegion();
          return;
        }
        list.hidden = false;
        list.loaded = true;
        list.error = false;
        list.items = append ? list.items.concat(res.body.items) : res.body.items.slice();
        list.total = typeof res.body.total === "number" ? res.body.total : list.items.length;
        list.nextMaxId = typeof res.body.next_max_id === "string" && res.body.next_max_id ? res.body.next_max_id : null;
        if (isOwner && !append && state.actor && typeof res.body.total === "number") {
          if (tab === "followers") state.actor.followers_count = res.body.total;
          else {
            state.optimisticFollowIris = {};
            state.actor.following_count = res.body.total;
            dispatchFollowingCount(res.body.total);
          }
          syncProfileCounters();
        }
        if (state.connectionsTab === tab) {
          syncConnectionsListRegion(true);
          if (res.body.hydrating === true) {
            clearHydratePoll();
            scheduleHydratePoll(tab);
          } else {
            clearHydratePoll();
          }
          if (isOwner && tab === "followers" && hasPendingFollowBack(list.items)) {
            clearFollowPoll();
            scheduleFollowPoll();
          }
        }
      })
      .catch(function () {
        if (reqSeq !== list.reqSeq) return;
        list.loading = false;
        list.error = true;
        if (state.connectionsTab === tab) syncConnectionsListRegion();
      });
  }

  function openConnections(tab, opts) {
    if (!state.actor) return;
    var targetTab = CONNECTION_TABS.indexOf(tab) >= 0 ? tab : "posts";
    var o = opts || {};
    var host = document.getElementById("home-ap-connections");
    var scope = document.querySelector(".home-b-scope");
    if (!host || !scope) return;
    if (state.threadPostId !== null) {
      closeThread({ history: "none", restoreFocus: false });
    }
    var tabChanged = state.connectionsTab !== targetTab;
    state.connectionsTab = targetTab;
    state.activeView = targetTab === "posts" ? "posts-stats" : targetTab;
    state.connectionsOriginStat = o.originStat || state.connectionsOriginStat || targetTab;
    if (tabChanged) {
      clearFollowPoll();
      clearHydratePoll();
      state.connectionsSearch = "";
      state.connectionsSel = -1;
      state.connectionsArmed = null;
      state.connectionsStatus = null;
    }

    scope.setAttribute("data-connections-open", "1");
    host.hidden = false;
    if (state.mode === "workspace" && typeof window.setCenterView === "function") {
      window.setCenterView("home");
    }
    renderProfileCard();
    syncProfileCounters();
    renderConnectionsPanel();
    if (o.history !== "none") {
      syncUserHomeUrl({ post: null, connections: targetTab }, o.history || "push");
    }
    if (o.focusTab) {
      var tabEl = document.getElementById("uh-cx-tab-" + targetTab);
      if (tabEl) tabEl.focus({ preventScroll: true });
    } else if (o.focusTitle !== false) {
      var titleEl = document.getElementById("uh-cx-title");
      if (titleEl) titleEl.focus({ preventScroll: true });
    }
    if (targetTab === "followers" || targetTab === "following") {
      var list = ensureConnectionList(targetTab);
      if (!canViewCollections()) {
        list.hidden = true;
        list.loaded = true;
        renderConnectionsPanel();
      } else if (!list.loaded && !list.loading) {
        fetchConnectionsList(targetTab, false);
      }
    }
  }

  function closeConnections(opts) {
    var o = opts || {};
    var originStat = state.connectionsOriginStat || state.connectionsTab;
    clearFollowPoll();
    clearHydratePoll();
    state.pendingFollowIris = {};
    state.connectionsTab = null;
    state.connectionsOriginStat = null;
    state.connectionsSearch = "";
    state.connectionsSel = -1;
    state.connectionsArmed = null;
    state.connectionsStatus = null;

    var host = document.getElementById("home-ap-connections");
    var scope = document.querySelector(".home-b-scope");
    if (scope) scope.setAttribute("data-connections-open", "0");
    if (host) {
      host.hidden = true;
      host.replaceChildren();
    }
    if (state.activeView === "following" || state.activeView === "followers" || state.activeView === "posts-stats") {
      state.activeView = "own-posts";
    }
    renderProfileCard();
    syncProfileCounters();
    if (o.history !== "none") {
      syncUserHomeUrl({ post: state.threadPostId, connections: null }, o.history || "push");
    }
    if (o.restoreFocus !== false && originStat) {
      var btn = document.querySelector('#home-ap-profile [data-uh-stat="' + originStat + '"]') || document.querySelector('#home-ap-profile [data-uh-stat="posts"]');
      if (btn) btn.focus();
    }
  }

  function followBackActor(actorIri) {
    if (!actorIri || !isOwnerHome()) return;
    var busyKey = "followers:" + actorIri;
    if (state.connectionsBusy[busyKey]) return;
    var list = ensureConnectionList("followers");
    var matched = list.items.find(function (it) { return it && it.actor_iri === actorIri; });
    var target = (matched && matched.handle) || actorIri;
    state.connectionsBusy[busyKey] = true;
    state.connectionsStatus = null;
    syncConnectionsListRegion(true);
    syncConnectionsStatus();

    fetch("/api/federation/following", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", Accept: "application/json" },
      body: JSON.stringify({ target: target })
    })
      .then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (body) { return { ok: r.ok, status: r.status, body: body || {} }; });
      })
      .then(function (res) {
        delete state.connectionsBusy[busyKey];
        if (!res.ok) {
          var code = res.body && res.body.error;
          var errMsg = ["not_actor", "blocked_domain", "following_limit", "invalid_target"].indexOf(code) >= 0
            ? tr("home.connections.follow_error." + code)
            : tr("home.connections.action_failed");
          state.connectionsStatus = { message: errMsg, tone: "danger" };
          if (state.connectionsTab === "followers") {
            syncConnectionsListRegion(true);
            syncConnectionsStatus();
          }
          return;
        }
        var followPayload = (res.body && res.body.following) || {};
        var followState = followPayload.state || "pending";
        var isLocked = typeof followPayload.locked === "boolean" ? followPayload.locked : Boolean(matched && matched.locked);
        var showImmediateMutual = followState === "accepted" || (followState === "pending" && !isLocked);
        var followersList = ensureConnectionList("followers");
        followersList.items.forEach(function (item) {
          if (item.actor_iri === actorIri) {
            item.following_state = followState;
            item.locked = isLocked;
            if (followState === "accepted") item.mutual = true;
          }
        });
        if (showImmediateMutual && state.actor && res.body.created && !state.optimisticFollowIris[actorIri]) {
          state.actor.following_count = (state.actor.following_count || 0) + 1;
          dispatchFollowingCount(state.actor.following_count);
          syncProfileCounters();
          if (followState === "pending") state.optimisticFollowIris[actorIri] = true;
        }
        state.connectionsLists.following = null;
        state.connectionsStatus = {
          message: tr(showImmediateMutual ? "home.connections.follow_accepted" : "home.connections.follow_sent"),
          tone: "ok"
        };
        if (state.connectionsTab === "followers") {
          syncConnectionsListRegion(true);
          syncConnectionsStatus();
        }
        if (followState === "pending") {
          state.pendingFollowIris[actorIri] = true;
          clearFollowPoll();
          scheduleFollowPoll();
        }
      })
      .catch(function () {
        delete state.connectionsBusy[busyKey];
        state.connectionsStatus = { message: tr("home.connections.action_failed"), tone: "danger" };
        if (state.connectionsTab === "followers") {
          syncConnectionsListRegion(true);
          syncConnectionsStatus();
        }
      });
  }

  function focusConnectionRowAfterRemoval(tab, removedIndex) {
    var rows = Array.prototype.slice.call(document.querySelectorAll("#home-ap-connections .cx-row"));
    if (rows.length) {
      var targetIdx = Math.min(removedIndex, rows.length - 1);
      state.connectionsSel = targetIdx;
      rows.forEach(function (r, idx) {
        if (idx === targetIdx) r.setAttribute("aria-current", "true");
        else r.removeAttribute("aria-current");
      });
      rows[targetIdx].focus({ preventScroll: true });
      revealNearest(rows[targetIdx]);
      return;
    }
    state.connectionsSel = -1;
    var titleEl = document.getElementById("uh-cx-title");
    if (titleEl) titleEl.focus({ preventScroll: true });
  }

  function confirmConnectionRemoval(tab, rowKey) {
    if (!isOwnerHome() || !rowKey) return;
    var busyKey = tab + ":" + rowKey;
    if (state.connectionsBusy[busyKey]) return;
    state.connectionsBusy[busyKey] = true;
    state.connectionsStatus = null;
    var prevRows = Array.prototype.slice.call(document.querySelectorAll("#home-ap-connections .cx-row"));
    var removedIndex = prevRows.findIndex(function (el) { return el.getAttribute("data-uh-cx-key") === rowKey; });
    syncConnectionsListRegion();
    syncConnectionsStatus();

    var url = tab === "followers" ? "/api/federation/followers" : ("/api/federation/following/" + encodeURIComponent(rowKey));
    var fetchOpts = tab === "followers"
      ? { method: "DELETE", credentials: "same-origin", headers: { "Content-Type": "application/json", Accept: "application/json" }, body: JSON.stringify({ actor_iri: rowKey }) }
      : { method: "DELETE", credentials: "same-origin", headers: { Accept: "application/json" } };

    fetch(url, fetchOpts)
      .then(function (r) {
        return r.json().catch(function () { return {}; }).then(function (body) { return { ok: r.ok, status: r.status, body: body || {} }; });
      })
      .then(function (res) {
        delete state.connectionsBusy[busyKey];
        var notFound = res.status === 404 && res.body && (res.body.error === "follower_not_found" || res.body.error === "following_not_found");
        if (!res.ok && !notFound) {
          state.connectionsStatus = { message: tr("home.connections.action_failed"), tone: "danger" };
          if (state.connectionsTab === tab) {
            syncConnectionsListRegion();
            syncConnectionsStatus();
          }
          return;
        }
        state.connectionsArmed = null;
        var list = ensureConnectionList(tab);
        var beforeLen = list.items.length;
        list.items = list.items.filter(function (item) { return connectionRowKey(tab, item) !== rowKey; });
        var removedCount = beforeLen - list.items.length;
        if (tab === "followers") {
          var nextTotal = res.body && res.body.followers && typeof res.body.followers.total === "number"
            ? res.body.followers.total
            : Math.max(0, (typeof list.total === "number" ? list.total : beforeLen) - removedCount);
          list.total = nextTotal;
          if (state.actor) state.actor.followers_count = nextTotal;
          state.connectionsLists.following = null;
          state.connectionsStatus = { message: tr("home.connections.removed_follower"), tone: "ok" };
        } else {
          var nextFollowingTotal = Math.max(0, (typeof list.total === "number" ? list.total : beforeLen) - removedCount);
          list.total = nextFollowingTotal;
          if (state.actor) {
            state.actor.following_count = Math.max(0, (state.actor.following_count || 0) - removedCount);
            dispatchFollowingCount(state.actor.following_count);
          }
          state.connectionsLists.followers = null;
          state.connectionsStatus = { message: tr("home.connections.unfollowed"), tone: "ok" };
        }
        syncProfileCounters();
        if (state.connectionsTab === tab) {
          syncConnectionsListRegion();
          syncConnectionsStatus();
          focusConnectionRowAfterRemoval(tab, Math.max(0, removedIndex));
        }
      })
      .catch(function () {
        delete state.connectionsBusy[busyKey];
        state.connectionsStatus = { message: tr("home.connections.action_failed"), tone: "danger" };
        if (state.connectionsTab === tab) {
          syncConnectionsListRegion();
          syncConnectionsStatus();
        }
      });
  }

  function moveInConnections(step, e) {
    var target = e && e.target;
    if (target && (target.isContentEditable || (target.matches && target.matches("input, textarea, select")))) return false;
    if (document.querySelector("dialog[open]") || state.noteEditing || !state.actor) return false;
    if (window.ClaireApInteractions && typeof window.ClaireApInteractions.hasOpenPanel === "function" && window.ClaireApInteractions.hasOpenPanel()) return false;
    if (state.connectionsTab !== "followers" && state.connectionsTab !== "following") return false;
    var host = document.getElementById("home-ap-connections");
    if (!host || host.hidden || !host.getClientRects().length) return false;
    var rows = Array.prototype.slice.call(host.querySelectorAll(".cx-row"));
    if (!rows.length) return false;
    var idx = state.connectionsSel;
    if (document.activeElement && rows.indexOf(document.activeElement.closest(".cx-row")) >= 0) {
      idx = rows.indexOf(document.activeElement.closest(".cx-row"));
    }
    var nextIdx = idx < 0 ? 0 : Math.max(0, Math.min(rows.length - 1, idx + step));
    state.connectionsSel = nextIdx;
    rows.forEach(function (row, i) {
      if (i === nextIdx) row.setAttribute("aria-current", "true");
      else row.removeAttribute("aria-current");
    });
    rows[nextIdx].focus({ preventScroll: true });
    revealNearest(rows[nextIdx]);
    return true;
  }

  // j and k: the next or the previous post of the timeline opens in the thread view (as in stage 1 of /syndication). The history gets no new entry, and a key has no animation.
  function moveInTimeline(step, e) {
    var target = e && e.target;
    if (target && (target.isContentEditable || (target.matches && target.matches("input, textarea, select")))) return false;
    if (document.querySelector("dialog[open]") || state.noteEditing || !state.actor) return false;
    if (window.ClaireApInteractions && typeof window.ClaireApInteractions.hasOpenPanel === "function" && window.ClaireApInteractions.hasOpenPanel()) return false;
    var scope = document.querySelector(".home-b-scope");
    var feed = document.getElementById("home-ap-timeline");
    if (!feed || feed.hidden || (scope && scope.getAttribute("data-user-home") === "0") || !feed.getClientRects().length && state.threadPostId === null) return false;
    if (scope && !scope.getClientRects().length) return false;
    var rows = Array.prototype.slice.call(feed.querySelectorAll(".uh-post.is-clickable[data-uh-post-id]"));
    if (!rows.length) return false;
    var current = state.threadPostId !== null ? state.threadPostId : (document.activeElement && rows.indexOf(document.activeElement) >= 0 ? document.activeElement.getAttribute("data-uh-post-id") : null);
    var index = -1;
    rows.forEach(function (row, i) { if (row.getAttribute("data-uh-post-id") === String(current)) index = i; });
    var next = rows[index < 0 ? 0 : Math.max(0, Math.min(rows.length - 1, index + step))];
    var id = next.getAttribute("data-uh-post-id");
    if (id !== state.threadPostId) openThread(id, { history: "replace", focusTitle: false, originId: id });
    if (next.getClientRects().length) {
      next.focus({ preventScroll: true });
      revealNearest(next);
    } else {
      var title = document.getElementById("uh-thread-title");
      if (title) title.focus();
    }
    return true;
  }

  function bindGlobalEvents() {
    if (document.body.dataset.uhEventsBound === "1") return;
    document.body.dataset.uhEventsBound = "1";

    document.addEventListener("error", function (e) {
      handleMediaError(e && e.target);
    }, true);
    document.querySelectorAll("[data-uh-avatar-img], [data-uh-banner-img]").forEach(function (img) {
      if (img.complete && img.naturalWidth === 0) handleMediaError(img);
    });
    window.addEventListener("pagehide", function () {
      clearFollowPoll();
      clearHydratePoll();
    });
    document.addEventListener("visibilitychange", function () {
      if (!document.hidden && isOwnerHome() && state.connectionsTab === "followers" && hasPendingFollowBack(ensureConnectionList("followers").items)) {
        pollFollowersForFollowBack();
      }
    });

    document.addEventListener("click", function (e) {
      // A click on a translation control does not open the thread of its post.
      if (window.ClaireTranslation && window.ClaireTranslation.handleClick(e)) return;
      if (window.ClaireApInteractions && window.ClaireApInteractions.handleClick(e)) return;
      if (e.target.closest("[data-uh-thread-close]")) {
        closeThread({ history: "push", restoreFocus: true });
        return;
      }

      if (e.target.closest("[data-uh-cx-close]")) {
        closeConnections({ history: "push", restoreFocus: true });
        return;
      }

      var statBtn = e.target.closest("#home-ap-profile [data-uh-stat]");
      if (statBtn) {
        var statKey = statBtn.getAttribute("data-uh-stat");
        if (state.connectionsTab === statKey) {
          closeConnections({ history: "push", restoreFocus: true });
        } else {
          openConnections(statKey, { history: "push", focusTitle: true, originStat: statKey });
        }
        return;
      }

      var cxTabBtn = e.target.closest("#home-ap-connections [data-uh-cx-tab]");
      if (cxTabBtn) {
        var cxKey = cxTabBtn.getAttribute("data-uh-cx-tab");
        if (cxKey && cxKey !== state.connectionsTab) {
          openConnections(cxKey, { history: "push", focusTab: true });
        }
        return;
      }

      var pxKindBtn = e.target.closest("#home-ap-connections [data-uh-px-kind]");
      if (pxKindBtn) {
        var nextPxKind = pxKindBtn.getAttribute("data-uh-px-kind") || "all";
        selectView("own-posts", { ownKind: nextPxKind });
        return;
      }

      if (e.target.closest("#home-ap-connections [data-uh-cx-more]")) {
        if (state.connectionsTab === "followers" || state.connectionsTab === "following") {
          fetchConnectionsList(state.connectionsTab, true);
        }
        return;
      }

      if (e.target.closest("#home-ap-connections [data-uh-cx-retry]")) {
        if (state.connectionsTab === "followers" || state.connectionsTab === "following") {
          var retryList = ensureConnectionList(state.connectionsTab);
          fetchConnectionsList(state.connectionsTab, retryList.loaded);
        }
        return;
      }

      var followBackBtn = e.target.closest("#home-ap-connections [data-uh-cx-follow]");
      if (followBackBtn) {
        followBackActor(followBackBtn.getAttribute("data-uh-cx-follow"));
        return;
      }

      var armRemoveBtn = e.target.closest("#home-ap-connections [data-uh-cx-arm]");
      if (armRemoveBtn) {
        var armKey = armRemoveBtn.getAttribute("data-uh-cx-arm");
        if (state.connectionsTab === "followers" || state.connectionsTab === "following") {
          state.connectionsArmed = { tab: state.connectionsTab, key: armKey };
          syncConnectionsListRegion();
          var confBtn = document.querySelector("#home-ap-connections [data-uh-cx-confirm]");
          if (confBtn) confBtn.focus({ preventScroll: true });
        }
        return;
      }

      if (e.target.closest("#home-ap-connections [data-uh-cx-cancel]")) {
        var prevArmedKey = state.connectionsArmed && state.connectionsArmed.key;
        state.connectionsArmed = null;
        syncConnectionsListRegion();
        if (prevArmedKey) {
          var arms = document.querySelectorAll("#home-ap-connections [data-uh-cx-arm]");
          for (var ai = 0; ai < arms.length; ai++) {
            if (arms[ai].getAttribute("data-uh-cx-arm") === prevArmedKey) {
              arms[ai].focus({ preventScroll: true });
              break;
            }
          }
        }
        return;
      }

      var confirmRemoveBtn = e.target.closest("#home-ap-connections [data-uh-cx-confirm]");
      if (confirmRemoveBtn) {
        if (state.connectionsTab === "followers" || state.connectionsTab === "following") {
          confirmConnectionRemoval(state.connectionsTab, confirmRemoveBtn.getAttribute("data-uh-cx-confirm"));
        }
        return;
      }

      var modBtn = e.target.closest("[data-uh-th-hide]");
      if (modBtn && state.threadData && state.threadData.moderation && state.threadData.moderation.url) {
        var opinionIri = modBtn.getAttribute("data-uh-th-hide");
        var nextHidden = modBtn.getAttribute("data-uh-th-hidden") !== "1";
        var postObj = state.threadData.post;
        modBtn.disabled = true;
        fetch(state.threadData.moderation.url, {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json", "Accept": "application/json" },
          body: JSON.stringify({ object: postObj.object_url, opinion: opinionIri, hidden: nextHidden })
        })
          .then(function (r) { return r.ok ? r.json() : Promise.reject(new Error(String(r.status))); })
          .then(function (ans) {
            var hiddenState = Boolean(ans && ans.hidden);
            var replies = Array.isArray(state.threadData.replies) ? state.threadData.replies : [];
            replies.forEach(function (r) {
              if (r.iri === opinionIri) r.hidden = hiddenState;
            });
            if (state.threadData.counts) {
              state.threadData.counts.replies = replies.filter(function (r) { return !r.hidden; }).length;
            }
            renderThreadBody(state.threadData, true);
          })
          .catch(function () {
            modBtn.disabled = false;
          });
        return;
      }

      if (e.target.closest("[data-uh-note-edit]")) {
        state.noteEditing = !state.noteEditing;
        state.noteDeleteArmed = false;
        rerenderThreadFocus();
        if (state.noteEditing) fillOwnNoteEdit(ownThreadNote(state.threadData, state.threadData && state.threadData.post));
        else { var editBtn = document.querySelector("#home-ap-thread [data-uh-note-edit]"); if (editBtn) editBtn.focus(); }
        return;
      }
      if (e.target.closest("[data-uh-note-edit-cancel]")) {
        state.noteEditing = false;
        editMentionField = null;
        rerenderThreadFocus();
        var editAgain = document.querySelector("#home-ap-thread [data-uh-note-edit]");
        if (editAgain) editAgain.focus();
        return;
      }
      if (e.target.closest("[data-uh-note-delete]")) {
        state.noteDeleteArmed = true;
        state.noteEditing = false;
        rerenderThreadFocus();
        var confirmBtn = document.querySelector("#home-ap-thread [data-uh-note-delete-confirm]");
        if (confirmBtn) confirmBtn.focus();
        return;
      }
      if (e.target.closest("[data-uh-note-delete-cancel]")) {
        state.noteDeleteArmed = false;
        rerenderThreadFocus();
        var delBtn = document.querySelector("#home-ap-thread [data-uh-note-delete]");
        if (delBtn) delBtn.focus();
        return;
      }
      if (e.target.closest("[data-uh-note-delete-confirm]")) {
        deleteOwnNote();
        return;
      }

      var blockBtn = e.target.closest("[data-uh-block-actor]");
      if (blockBtn) {
        var bIri = blockBtn.getAttribute("data-uh-block-actor");
        var bHandle = blockBtn.getAttribute("data-uh-block-handle") || "";
        var bLabel = blockBtn.getAttribute("data-uh-block-label") || bHandle || bIri;
        blockBtn.disabled = true;
        fetch("/api/account/federation/blocks", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify({ target: bIri || bHandle })
        }).then(function (r) {
          return r.json().catch(function () { return {}; }).then(function (body) { return { ok: r.ok, status: r.status, body: body || {} }; });
        }).then(function (res) {
          if (!res.ok) {
            blockBtn.disabled = false;
            var code = res.body && res.body.error;
            notifyUserMod(["self_block", "blocked_domain", "invalid_target"].indexOf(code) >= 0 ? tr("synd.client.block_error." + code) : tr("synd.error.request", { error: String(code || ("HTTP " + res.status)) }), "danger");
            return;
          }
          if (res.body && res.body.block) {
            state.blocks = (state.blocks || []).filter(function (b) { return String(b.id) !== String(res.body.block.id); }).concat([res.body.block]);
          }
          notifyUserMod(tr("synd.client.block_done", { target: bLabel }), "ok");
          if (state.threadData) renderThreadBody(state.threadData, true);
        }).catch(function () {
          blockBtn.disabled = false;
        });
        return;
      }

      var unblockBtn = e.target.closest("[data-uh-unblock-actor]");
      if (unblockBtn) {
        var uId = unblockBtn.getAttribute("data-uh-unblock-actor");
        var uIri = unblockBtn.getAttribute("data-uh-block-iri") || "";
        var uLabel = unblockBtn.getAttribute("data-uh-block-label") || uIri || uId;
        unblockBtn.disabled = true;
        fetch("/api/account/federation/blocks/" + encodeURIComponent(uId), {
          method: "DELETE",
          credentials: "same-origin",
          headers: { Accept: "application/json" }
        }).then(function (r) {
          return r.json().catch(function () { return {}; }).then(function (body) { return { ok: r.ok, status: r.status, body: body || {} }; });
        }).then(function (res) {
          if (!res.ok && !(res.body && res.body.error === "block_not_found")) {
            unblockBtn.disabled = false;
            return;
          }
          state.blocks = (state.blocks || []).filter(function (b) { return String(b.id) !== String(uId); });
          notifyUserMod(tr("synd.client.unblock_done", { target: uLabel }), "ok");
          if (state.threadData) renderThreadBody(state.threadData, true);
        }).catch(function () {
          unblockBtn.disabled = false;
        });
        return;
      }

      var reportBtn = e.target.closest("button[data-uh-report-target]");
      if (reportBtn) {
        openUserReportDialog(reportBtn.getAttribute("data-uh-report-target"), reportBtn.getAttribute("data-uh-report-object") || "", reportBtn.getAttribute("data-uh-report-label") || "");
        return;
      }

      var frameBtn = e.target.closest("[data-uh-th-frame]");
      if (frameBtn) {
        var iri = frameBtn.getAttribute("data-uh-th-frame");
        var frameUrl = safeFrameUrl(frameBtn.getAttribute("data-uh-th-frame-url"));
        var authorName = frameBtn.getAttribute("data-uh-th-frame-author") || "";
        var node = frameBtn.closest(".uh-th-node");
        if (!iri || !frameUrl || !node) return;
        var existing = node.querySelector("iframe.uh-th-frame");
        if (existing) {
          delete state.threadOpenFrames[iri];
          existing.remove();
          frameBtn.setAttribute("aria-expanded", "false");
          frameBtn.textContent = tr("home.thread.show_body");
        } else {
          state.threadOpenFrames[iri] = true;
          var iframe = document.createElement("iframe");
          iframe.className = "uh-th-frame";
          iframe.setAttribute("sandbox", "");
          iframe.setAttribute("referrerpolicy", "no-referrer");
          iframe.title = tr("home.thread.frame_title", { author: authorName });
          iframe.src = frameUrl;
          var contentCol = node.querySelector(".uh-th-node-content") || node;
          contentCol.appendChild(iframe);
          frameBtn.setAttribute("aria-expanded", "true");
          frameBtn.textContent = tr("home.thread.hide_body");
        }
        return;
      }

      var openTrigger = e.target.closest("[data-uh-open-thread]");
      if (openTrigger) {
        e.preventDefault();
        var triggerId = openTrigger.getAttribute("data-uh-open-thread");
        var parentPost = openTrigger.closest(".uh-post[data-uh-post-id]");
        openThread(triggerId, { history: "push", focusTitle: true, originId: parentPost ? parentPost.getAttribute("data-uh-post-id") : triggerId });
        return;
      }

      var copyBtn = e.target.closest("[data-uh-copy]");
      if (copyBtn) {
        var val = copyBtn.getAttribute("data-uh-copy");
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(val).catch(function () {});
        }
        var labelSpan = copyBtn.querySelector("span");
        if (labelSpan) {
          var prev = labelSpan.textContent;
          labelSpan.textContent = tr("home.profile.copied");
          setTimeout(function () { labelSpan.textContent = prev; }, 1600);
        }
        return;
      }

      var kindBtn = e.target.closest("[data-uh-kind]");
      if (kindBtn) {
        var nextKind = kindBtn.getAttribute("data-uh-kind") || "all";
        state.kind = nextKind;
        state.nextMaxId = null;
        if (state.connectionsTab === "posts") {
          fetchTimeline(false);
          renderConnectionsPanel();
        } else {
          selectView("own-posts", { ownKind: nextKind });
        }
        return;
      }

      var railFlyoutBtn = e.target.closest("[data-uh-rail-flyout]");
      if (railFlyoutBtn && window.ClaireUserHomeSidebar && typeof window.ClaireUserHomeSidebar.openRailFlyout === "function") {
        window.ClaireUserHomeSidebar.openRailFlyout(railFlyoutBtn.getAttribute("data-uh-rail-flyout"), railFlyoutBtn, buildSidebarCtx());
        return;
      }

      var navViewBtn = e.target.closest("[data-uh-nav-view]");
      if (navViewBtn) {
        selectView(navViewBtn.getAttribute("data-uh-nav-view") || "own-posts");
        return;
      }

      var visitorKindBtn = e.target.closest("[data-uh-visitor-kind]");
      if (visitorKindBtn) {
        selectView("own-posts", { ownKind: visitorKindBtn.getAttribute("data-uh-visitor-kind") || "all" });
        return;
      }

      var navListBtn = e.target.closest("[data-uh-nav-list]");
      if (navListBtn) {
        selectView("list", { listId: navListBtn.getAttribute("data-uh-nav-list") });
        return;
      }

      var editListBtn = e.target.closest("[data-uh-edit-list]");
      if (editListBtn) {
        var editId = editListBtn.getAttribute("data-uh-edit-list");
        var foundList = state.lists.find(function (l) { return String(l.id) === String(editId); });
        if (foundList) openListEditor(foundList);
        return;
      }

      var navSavedBtn = e.target.closest("[data-uh-nav-saved]");
      if (navSavedBtn) {
        selectView("saved", { savedId: navSavedBtn.getAttribute("data-uh-nav-saved") });
        return;
      }

      var delSavedBtn = e.target.closest("[data-uh-del-saved]");
      if (delSavedBtn && isOwnerHome()) {
        var delId = delSavedBtn.getAttribute("data-uh-del-saved");
        if (window.ClaireUserHomeSidebar && typeof window.ClaireUserHomeSidebar.closeRailFlyout === "function") {
          window.ClaireUserHomeSidebar.closeRailFlyout();
        }
        fetch("/api/federation/saved-views/" + encodeURIComponent(String(delId)), { method: "DELETE", credentials: "same-origin", headers: { Accept: "application/json" } })
          .then(function (r) {
            if (!r.ok) return;
            state.savedViews = state.savedViews.filter(function (s) { return String(s.id) !== String(delId); });
            if (state.activeView === "saved" && String(state.activeSavedId) === String(delId)) {
              selectView("fed-home");
            } else {
              renderSidebarNav();
            }
          }).catch(function () {});
        return;
      }

      var navTagBtn = e.target.closest("[data-uh-nav-tag]");
      if (navTagBtn) {
        selectView("tag", { tag: navTagBtn.getAttribute("data-uh-nav-tag") || "" });
        return;
      }

      var navAuthorBtn = e.target.closest("[data-uh-nav-author]");
      if (navAuthorBtn && isOwnerHome()) {
        selectView("actor", {
          author: navAuthorBtn.getAttribute("data-uh-nav-author") || "",
          authorName: navAuthorBtn.getAttribute("data-uh-author-name") || ""
        });
        return;
      }

      var actionBtn = e.target.closest("[data-uh-action]");
      if (actionBtn) {
        var act = actionBtn.getAttribute("data-uh-action");
        if (act === "compose") {
          if (state.drawer && typeof state.drawer.close === "function") state.drawer.close(false);
          openCompose({ mode: "new", opener: actionBtn });
          return;
        }
        if (act === "new-dm") {
          openCompose({ mode: "new", visibility: "direct", opener: actionBtn });
          return;
        }
        if (act === "toggle-rail") {
          toggleSidebarRail();
          return;
        }
        if (act === "toggle-medium-kb") {
          setMediumRight(!state.mediumRightOpen);
          return;
        }
        if (act === "toggle-types") {
          state.typesExpanded = !state.typesExpanded;
          renderSidebarNav();
          return;
        }
        if (act === "new-list") {
          if (state.drawer && typeof state.drawer.close === "function") state.drawer.close(false);
          if (window.ClaireUserHomeSidebar && typeof window.ClaireUserHomeSidebar.closeRailFlyout === "function") {
            window.ClaireUserHomeSidebar.closeRailFlyout();
          }
          openListEditor(null);
          return;
        }
        if (act === "toggle-save-view") {
          state.saveViewOpen = !state.saveViewOpen;
          renderTimeline();
          if (state.saveViewOpen) {
            var svInput = document.getElementById("uh-save-view-title");
            if (svInput) { svInput.focus(); svInput.select(); }
          }
          return;
        }
        if (act === "pin-tag" && state.activeTag && isOwnerHome()) {
          fetch("/api/federation/saved-views", {
            method: "POST",
            credentials: "same-origin",
            headers: { "Content-Type": "application/json", Accept: "application/json" },
            body: JSON.stringify({ title: "#" + state.activeTag, view_kind: "tag", config: { tag: state.activeTag } })
          }).then(function (r) { return r.ok ? r.json() : null; }).then(function (d) {
            if (d && d.view) {
              state.savedViews.push(d.view);
              renderSidebarNav();
              showToast(tr("home.filters.tag_pinned"));
            }
          }).catch(function () {});
          return;
        }
        if (act === "pin-actor" && state.activeAuthor && isOwnerHome()) {
          var actorCfg = { actor_iri: state.activeAuthor };
          if (state.activeAuthorName && state.activeAuthorName !== state.activeAuthor) actorCfg.label = state.activeAuthorName;
          fetch("/api/federation/saved-views", {
            method: "POST",
            credentials: "same-origin",
            headers: { "Content-Type": "application/json", Accept: "application/json" },
            body: JSON.stringify({ title: state.activeAuthorName || state.activeAuthor, view_kind: "actor", config: actorCfg })
          }).then(function (r) { return r.json().catch(function () { return {}; }).then(function (d) { return { ok: r.ok, data: d }; }); }).then(function (res) {
            if (res.ok && res.data && res.data.view) {
              state.savedViews.push(res.data.view);
              renderSidebarNav();
              showToast(tr("home.filters.actor_pinned"));
            } else {
              showToast((res.data && res.data.error) || tr("home.connections.action_failed"));
            }
          }).catch(function () {});
          return;
        }
      }

      if (e.target.closest("[data-uh-toggle-ex-replies]")) {
        state.excludeReplies = !state.excludeReplies;
        fetchActiveView(false);
        return;
      }

      if (e.target.closest("[data-uh-toggle-unread-only]")) {
        state.unreadOnly = !state.unreadOnly;
        fetchActiveView(false);
        return;
      }

      var visBtn = e.target.closest("[data-uh-vis]");
      if (visBtn) {
        state.visibilityFilter = visBtn.getAttribute("data-uh-vis") || "";
        fetchActiveView(false);
        return;
      }

      var unreadBtn = e.target.closest("[data-uh-toggle-unread]");
      if (unreadBtn && isOwnerHome()) {
        var uId = unreadBtn.getAttribute("data-uh-toggle-unread");
        var nextUnread = unreadBtn.getAttribute("data-uh-unread-val") !== "1";
        fetch("/api/federation/timeline/" + encodeURIComponent(String(uId)), {
          method: "PATCH",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify({ unread: nextUnread })
        }).then(function (r) {
          if (!r.ok) return null;
          return r.json().catch(function () { return {}; });
        }).then(function (patchData) {
          if (!patchData) return;
          syncFedItemUnreadState(uId, nextUnread);
          if (patchData.counts) {
            state.sidebarCounts = patchData.counts;
            renderSidebarNav();
          }
          loadOwnerSidebarMeta(true);
        }).catch(function () {});
        return;
      }

      var revealBtn = e.target.closest("[data-uh-media-reveal]");
      if (revealBtn) {
        var tile = revealBtn.closest(".uh-media-tile");
        if (tile) tile.classList.remove("is-sensitive");
        revealBtn.remove();
        return;
      }

      var voteBtn = e.target.closest("[data-uh-poll-vote]");
      if (voteBtn && isOwnerHome()) {
        var pollItemId = voteBtn.getAttribute("data-uh-poll-vote");
        var pollBox = voteBtn.closest(".uh-poll");
        if (!pollBox) return;
        var checked = Array.prototype.slice.call(pollBox.querySelectorAll("input:checked")).map(function (inp) { return Number(inp.value); }).filter(function (n) { return Number.isInteger(n); });
        if (!checked.length) return;
        voteBtn.disabled = true;
        voteBtn.textContent = tr("home.post.poll_voting");
        fetch("/api/federation/timeline/" + encodeURIComponent(String(pollItemId)) + "/vote", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify({ choices: checked })
        }).then(function (r) { return r.ok ? r.json() : null; }).then(function (d) {
          if (d && d.poll) {
            state.items.forEach(function (it) { if (String(it.id) === String(pollItemId)) it.poll = d.poll; });
            renderTimeline();
          } else {
            voteBtn.disabled = false;
            voteBtn.textContent = tr("home.post.poll_vote");
          }
        }).catch(function () {
          voteBtn.disabled = false;
          voteBtn.textContent = tr("home.post.poll_vote");
        });
        return;
      }

      var postMenuBtn = e.target.closest("[data-uh-post-menu]");
      if (postMenuBtn && window.ClaireUserHomeSidebar) {
        var key = postMenuBtn.getAttribute("data-uh-post-menu");
        var menuItem = state.itemIndex[key];
        if (menuItem) {
          window.ClaireUserHomeSidebar.openPostPopover(postMenuBtn, menuItem, {
            isOwner: isOwnerHome(),
            ownActorIri: state.actor && state.actor.actor_url,
            lists: state.lists,
            toast: showToast,
            onListsChanged: function () { loadOwnerSidebarMeta(true); },
            onNewList: function () { openListEditor(null); },
            onEdit: function (it) {
              var editObj = it.note ? it : { id: it.id, author: state.actor, note: { id: it.id, content: it.content_text || "", summary: it.cw_summary || "", language: it.language || "", quote_policy: it.quote_policy || "public", visibility: it.visibility || "public", sensitive: Boolean(it.sensitive), media: it.media || [] } };
              openCompose({ mode: "edit", item: editObj, opener: postMenuBtn });
            },
            onMutated: function () {
              state.loadedKey = "";
              loadOwnerSidebarMeta(true);
              fetchWorkspaceHome(true);
              if (state.activeView !== "own-posts") fetchActiveView(false);
            },
            onViewAuthor: function (iri, name) {
              selectView("actor", { author: iri, authorName: name });
            }
          });
        }
        return;
      }

      var cxListAssignBtn = e.target.closest("[data-uh-cx-list-assign]");
      if (cxListAssignBtn && isOwnerHome() && window.ClaireUserHomeSidebar) {
        var assignIri = cxListAssignBtn.getAttribute("data-uh-cx-list-assign") || "";
        var assignName = cxListAssignBtn.getAttribute("data-uh-cx-list-name") || assignIri;
        var assignHandle = cxListAssignBtn.getAttribute("data-uh-cx-list-handle") || "";
        window.ClaireUserHomeSidebar.openPostPopover(cxListAssignBtn, {
          _source: "fed",
          author: { iri: assignIri, name: assignName, handle: assignHandle }
        }, {
          isOwner: true,
          ownActorIri: state.actor && state.actor.actor_url,
          lists: state.lists,
          toast: showToast,
          onListsChanged: function () { loadOwnerSidebarMeta(true); },
          onNewList: function () { openListEditor(null); },
          onMutated: function () { loadOwnerSidebarMeta(true); },
          onViewAuthor: function (iri, name) { selectView("actor", { author: iri, authorName: name }); }
        });
        return;
      }

      var dmReplyBtn = e.target.closest("[data-uh-dm-reply]");
      if (dmReplyBtn && isOwnerHome()) {
        var dmId = dmReplyBtn.getAttribute("data-uh-dm-reply");
        openDmThread(dmId, { focusInput: true });
        return;
      }

      var dmReadBtn = e.target.closest("[data-uh-dm-read]");
      if (dmReadBtn && isOwnerHome()) {
        var dmReadId = dmReadBtn.getAttribute("data-uh-dm-read");
        fetch("/api/federation/conversations/" + encodeURIComponent(String(dmReadId)) + "/read", { method: "POST", credentials: "same-origin", headers: { Accept: "application/json" } })
          .then(function (r) {
            if (!r.ok) return;
            state.conversations.forEach(function (c) { if (String(c.id) === String(dmReadId)) { c.unread = false; c.unread_count = 0; } });
            renderTimeline();
            loadOwnerSidebarMeta(true);
          }).catch(function () {});
        return;
      }

      var dmDelBtn = e.target.closest("[data-uh-dm-del]");
      if (dmDelBtn) {
        state.conversationsConfirmDeleteId = dmDelBtn.getAttribute("data-uh-dm-del");
        renderTimeline();
        return;
      }

      if (e.target.closest("[data-uh-dm-del-cancel]")) {
        state.conversationsConfirmDeleteId = null;
        renderTimeline();
        return;
      }

      var dmDelConf = e.target.closest("[data-uh-dm-del-confirm]");
      if (dmDelConf && isOwnerHome()) {
        var delConvId = dmDelConf.getAttribute("data-uh-dm-del-confirm");
        state.conversationsConfirmDeleteId = null;
        fetch("/api/federation/conversations/" + encodeURIComponent(String(delConvId)), { method: "DELETE", credentials: "same-origin", headers: { Accept: "application/json" } })
          .then(function (r) {
            if (!r.ok) return;
            state.conversations = state.conversations.filter(function (c) { return String(c.id) !== String(delConvId); });
            renderTimeline();
            loadOwnerSidebarMeta(true);
          }).catch(function () {});
        return;
      }

      var actFilterBtn = e.target.closest("[data-uh-act-filter]");
      if (actFilterBtn) {
        state.activityFilter = actFilterBtn.getAttribute("data-uh-act-filter") || "all";
        fetchActiveView(false);
        return;
      }

      var fedThreadBtn = e.target.closest("[data-uh-open-fed-thread]");
      if (fedThreadBtn) {
        openFedThread(fedThreadBtn.getAttribute("data-uh-open-fed-thread"));
        return;
      }

      var fedReplyBtn = e.target.closest("[data-uh-fed-reply]");
      if (fedReplyBtn && state.fedThreadData && state.fedThreadData.item) {
        openCompose({ mode: "reply", item: state.fedThreadData.item, opener: fedReplyBtn });
        return;
      }

      var quoteFilterBtn = e.target.closest("[data-uh-quote-filter]");
      if (quoteFilterBtn) {
        state.quotesFilter = quoteFilterBtn.getAttribute("data-uh-quote-filter") || "all";
        renderTimeline();
        return;
      }

      if (e.target.closest("[data-uh-quote-cancel]")) {
        state.quotesConfirmRevokeId = null;
        renderTimeline();
        return;
      }

      var quoteDecideBtn = e.target.closest("[data-uh-quote-decide]");
      if (quoteDecideBtn && isOwnerHome()) {
        var qid = quoteDecideBtn.getAttribute("data-uh-quote-decide");
        var qstate = quoteDecideBtn.getAttribute("data-uh-quote-state");
        var qconf = quoteDecideBtn.getAttribute("data-uh-quote-confirmed") === "1";
        if (qstate === "revoked" && !qconf) {
          state.quotesConfirmRevokeId = String(qid);
          renderTimeline();
          return;
        }
        state.quotesConfirmRevokeId = null;
        quoteDecideBtn.disabled = true;
        fetch("/api/federation/quotes/" + encodeURIComponent(String(qid)), {
          method: "PATCH",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify({ state: qstate })
        }).then(function (r) {
          if (r.ok) {
            showToast(tr("home.quotes.done_" + qstate));
            fetchActiveView(false);
            loadOwnerSidebarMeta(true);
          } else {
            quoteDecideBtn.disabled = false;
            showToast(tr("home.connections.action_failed"));
          }
        }).catch(function () { quoteDecideBtn.disabled = false; });
        return;
      }

      var unblockBtn = e.target.closest("[data-uh-unblock-id]");
      if (unblockBtn && isOwnerHome()) {
        var bid = unblockBtn.getAttribute("data-uh-unblock-id");
        unblockBtn.disabled = true;
        fetch("/api/account/federation/blocks/" + encodeURIComponent(String(bid)), { method: "DELETE", credentials: "same-origin", headers: { Accept: "application/json" } })
          .then(function (r) {
            if (r.ok) {
              state.blocksList.items = state.blocksList.items.filter(function (b) { return String(b.id) !== String(bid); });
              state.blocksList.total = Math.max(0, (state.blocksList.total || 1) - 1);
              showToast(tr("home.blocks.unblocked"));
              renderTimeline();
            } else {
              unblockBtn.disabled = false;
            }
          }).catch(function () { unblockBtn.disabled = false; });
        return;
      }

      var folStateBtn = e.target.closest("[data-uh-following-state]");
      if (folStateBtn && isOwnerHome()) {
        var nextSt = folStateBtn.getAttribute("data-uh-following-state") || "accepted";
        if (state.followingState !== nextSt) {
          state.followingState = nextSt;
          state.connectionsLists.following = null;
          renderConnectionsPanel();
          fetchConnectionsList("following", false);
        }
        return;
      }

      if (e.target.closest("#uh-load-more-btn")) {
        fetchTimeline(true);
        return;
      }

      var docBtn = e.target.closest("[data-uh-open-doc]");
      if (docBtn && typeof window.selectDoc === "function") {
        window.selectDoc(docBtn.getAttribute("data-uh-open-doc"));
        return;
      }

      if (e.target.closest("#uh-new-note-btn")) {
        if (state.drawer && typeof state.drawer.close === "function") state.drawer.close(false);
        openCompose({ mode: "new", opener: e.target.closest("#uh-new-note-btn") });
        return;
      }

      if (e.target.closest("#uh-follow-btn")) {
        syncFollowDialog();
        openInlinePanel("uh-inline-follow-panel", "uh-remote-domain");
        return;
      }

      var closePanelBtn = e.target.closest("[data-uh-close-panel]");
      if (closePanelBtn) {
        closeInlinePanel(closePanelBtn.getAttribute("data-uh-close-panel"), true);
        return;
      }

      var copyLinkBtn = e.target.closest("[data-uh-copy-link]");
      if (copyLinkBtn) {
        var link = copyLinkBtn.getAttribute("data-uh-copy-link");
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(link).then(function () {
            var old = copyLinkBtn.innerHTML;
            copyLinkBtn.textContent = tr("home.timeline.link_copied");
            setTimeout(function () { copyLinkBtn.innerHTML = old; }, 1500);
          }).catch(function () {});
        }
        return;
      }

      if (e.target.closest("#uh-follow-copy-handle") && state.actor && navigator.clipboard) {
        navigator.clipboard.writeText(state.actor.handle).catch(function () {});
        return;
      }

      if (e.target.closest("#uh-follow-copy-iri") && state.actor && navigator.clipboard) {
        navigator.clipboard.writeText(state.actor.actor_url).catch(function () {});
        return;
      }

      if (e.target.closest("#uh-follow-open-remote")) {
        var domainInput = document.getElementById("uh-remote-domain");
        var previewEl = document.getElementById("uh-remote-follow-url");
        resolveRemoteFollowUrl(domainInput ? domainInput.value : "", state.actor).then(function (resolved) {
          if (resolved) {
            if (previewEl) previewEl.textContent = resolved;
            window.open(resolved, "_blank", "noopener,noreferrer");
          }
        });
        return;
      }

      var postCard = e.target.closest("#home-ap-timeline .uh-post.is-clickable[data-uh-post-id]");
      if (postCard) {
        if (e.target.closest("a, button, summary, details, input, textarea, label")) return;
        var sel = window.getSelection ? window.getSelection().toString().trim() : "";
        if (sel) return;
        var pid = postCard.getAttribute("data-uh-post-id");
        openThread(pid, { history: "push", focusTitle: true, originId: pid });
        return;
      }

      var fedCard = e.target.closest("#home-ap-timeline .uh-post.is-clickable[data-uh-fed-id]");
      if (fedCard) {
        if (e.target.closest("a, button, summary, details, input, textarea, label")) return;
        var sel2 = window.getSelection ? window.getSelection().toString().trim() : "";
        if (sel2) return;
        openFedThread(fedCard.getAttribute("data-uh-fed-id"));
        return;
      }

      var dmRow = e.target.closest("#home-ap-timeline .uh-dm-row.is-clickable[data-uh-dm-id]");
      if (dmRow && isOwnerHome()) {
        if (e.target.closest("a, button, summary, details, input, textarea, label")) return;
        openDmThread(dmRow.getAttribute("data-uh-dm-id"));
        return;
      }

      var actRow = e.target.closest("#home-ap-timeline .uh-act-row.is-clickable[data-uh-act-thread]");
      if (actRow && isOwnerHome()) {
        if (e.target.closest("a, button, summary, details, input, textarea, label")) return;
        openFedThread(actRow.getAttribute("data-uh-act-thread"));
      }
    });

    document.addEventListener("keydown", function (e) {
      if (e.target && e.target.matches && e.target.matches("#home-ap-connections .uh-cx-tab[role='tab']")) {
        var tablist = e.target.closest(".uh-cx-tablist");
        if (tablist && !Object.hasOwn(HTMLElement.prototype, "focusGroup")) {
          var cxTabs = Array.prototype.slice.call(tablist.querySelectorAll(".uh-cx-tab[role='tab']"));
          var curIdx = cxTabs.indexOf(e.target);
          var nextIdx = -1;
          if (e.key === "ArrowRight") nextIdx = (curIdx + 1) % cxTabs.length;
          else if (e.key === "ArrowLeft") nextIdx = (curIdx - 1 + cxTabs.length) % cxTabs.length;
          else if (e.key === "Home") nextIdx = 0;
          else if (e.key === "End") nextIdx = cxTabs.length - 1;
          if (nextIdx !== -1 && cxTabs[nextIdx]) {
            e.preventDefault();
            cxTabs.forEach(function (t, i) { t.tabIndex = i === nextIdx ? 0 : -1; });
            cxTabs[nextIdx].focus();
            return;
          }
        }
      }
      if (e.key === "Enter" && e.target && e.target.matches && e.target.matches("#home-ap-timeline .uh-post.is-clickable[data-uh-post-id]")) {
        e.preventDefault();
        var pid = e.target.getAttribute("data-uh-post-id");
        openThread(pid, { history: "push", focusTitle: true, originId: pid });
        return;
      }
      if ((e.key === "j" || e.key === "k") && !e.ctrlKey && !e.metaKey && !e.altKey && !e.defaultPrevented) {
        var step = e.key === "j" ? 1 : -1;
        var inTimeline = Boolean(document.activeElement && document.activeElement.closest && document.activeElement.closest("#home-ap-timeline"));
        if (!inTimeline && (state.connectionsTab === "followers" || state.connectionsTab === "following")) {
          if (moveInConnections(step, e)) {
            e.preventDefault();
            return;
          }
        }
        if (moveInTimeline(step, e)) e.preventDefault();
        return;
      }
      if (e.key === "Escape") {
        if (window.ClaireApInteractions && typeof window.ClaireApInteractions.hasOpenPanel === "function" && window.ClaireApInteractions.hasOpenPanel()) return;
        if (document.querySelector("dialog[open]")) return;
        if (state.noteEditing) {
          e.preventDefault();
          state.noteEditing = false;
          editMentionField = null;
          rerenderThreadFocus();
          var editBack = document.querySelector("#home-ap-thread [data-uh-note-edit]");
          if (editBack) editBack.focus();
          return;
        }
        if (closeInlinePanel("uh-inline-follow-panel", true)) {
          e.preventDefault();
          return;
        }
        if (state.lookupOpen) {
          e.preventDefault();
          closeLookup(true);
          return;
        }
        if (state.connectionsArmed) {
          e.preventDefault();
          var armedKey = state.connectionsArmed.key;
          state.connectionsArmed = null;
          syncConnectionsListRegion();
          var armedBtns = document.querySelectorAll("#home-ap-connections [data-uh-cx-arm]");
          for (var bi = 0; bi < armedBtns.length; bi++) {
            if (armedBtns[bi].getAttribute("data-uh-cx-arm") === armedKey) {
              armedBtns[bi].focus({ preventScroll: true });
              break;
            }
          }
          return;
        }
        var searchInput = document.getElementById("uh-cx-search");
        if (searchInput && document.activeElement === searchInput && searchInput.value) {
          e.preventDefault();
          searchInput.value = "";
          state.connectionsSearch = "";
          state.connectionsSel = -1;
          syncConnectionsListRegion();
          return;
        }
        if (state.connectionsTab) {
          e.preventDefault();
          closeConnections({ history: "push", restoreFocus: true });
          return;
        }
        if (state.threadPostId || state.fedThreadItemId) {
          e.preventDefault();
          closeThread({ history: "push", restoreFocus: true });
        }
      }
    });

    window.addEventListener("popstate", function () {
      if (!state.actor) return;
      if (isWorkspaceSubroutePath() || (document.body && document.body.dataset && document.body.dataset.centerView && document.body.dataset.centerView !== "home")) {
        if (state.threadPostId) closeThread({ history: "none", restoreFocus: false });
        if (state.connectionsTab) closeConnections({ history: "none", restoreFocus: false });
        return;
      }
      var pid = urlPostId();
      var conn = urlConnectionsView();
      if (pid) {
        if (state.connectionsTab) closeConnections({ history: "none", restoreFocus: false });
        if (state.threadPostId !== pid) openThread(pid, { history: "none", focusTitle: true, originId: pid });
      } else if (conn) {
        if (state.threadPostId) closeThread({ history: "none", restoreFocus: false });
        if (state.connectionsTab !== conn) openConnections(conn, { history: "none", focusTitle: true, originStat: conn });
      } else {
        if (state.threadPostId) closeThread({ history: "none", restoreFocus: true });
        if (state.connectionsTab) closeConnections({ history: "none", restoreFocus: true });
      }
    });

    // A favourite or a boost of the viewer changes the counter of the post, so that the next draw keeps the number.
    document.addEventListener("claire:post-interaction", function (e) {
      var detail = e.detail || {};
      if (detail.action === "reply" && state.threadPostId) {
        loadThread(state.threadPostId, true);
        return;
      }
      var key = detail.action === "favourite" ? "likes" : (detail.action === "boost" ? "announces" : null);
      var flag = detail.action === "favourite" ? "favourited" : "boosted";
      if (!key || !detail.state) return;
      state.items.forEach(function (item) {
        if (item.object_url === detail.object) item[key] = Math.max(0, (item[key] || 0) + (detail.state[flag] ? 1 : -1));
      });
    });

    document.addEventListener("input", function (e) {
      if (e.target && e.target.id === "uh-remote-domain") syncFollowDialog();
      if (e.target && e.target.id === "uh-cx-search") {
        state.connectionsSearch = e.target.value || "";
        state.connectionsSel = -1;
        state.connectionsArmed = null;
        syncConnectionsListRegion();
      }
    });

    document.addEventListener("submit", function (e) {
      if (!e.target) return;
      if (e.target.id === "uh-th-quickreply-form") {
        e.preventDefault();
        submitThreadQuickReply();
        return;
      }
      if (e.target.id === "uh-th-edit-form") {
        e.preventDefault();
        submitOwnNoteEdit();
        return;
      }
      if (e.target.id === "uh-save-view-form" && isOwnerHome()) {
        e.preventDefault();
        var titleInput = document.getElementById("uh-save-view-title");
        var title = String((titleInput && titleInput.value) || "").trim();
        if (!title) return;
        var hasExtraFilters = Boolean(state.unreadOnly || state.visibilityFilter);
        var cfg = {};
        var viewKind = "filter";
        if (state.activeView === "tag" && state.activeTag && !hasExtraFilters) {
          viewKind = "tag";
          cfg = { tag: state.activeTag };
        } else if (state.activeView === "actor" && state.activeAuthor && !hasExtraFilters) {
          viewKind = "actor";
          cfg = { actor_iri: state.activeAuthor };
          if (state.activeAuthorName && state.activeAuthorName !== state.activeAuthor) cfg.label = state.activeAuthorName;
        } else {
          if (state.activeView === "tag" && state.activeTag) cfg.tag = state.activeTag;
          else if (state.activeView === "actor" && state.activeAuthor) cfg.author = state.activeAuthor;
          else if (state.activeView === "mentions") cfg.mention = true;
          else if (state.activeView === "bookmarks") cfg.starred = true;
          else if (state.activeView === "facet-note") cfg.kind = "note";
          else if (state.activeView === "facet-article") cfg.kind = "article";
          else if (state.activeView === "facet-media") cfg.kind = "media";
          else if (state.activeView === "facet-poll") cfg.kind = "poll";
          else if (state.activeView === "facet-boost") cfg.boosted = true;
          else if (state.activeView === "facet-fav") cfg.favourited = true;
          else if (state.activeView === "list" && state.activeListId) cfg.list_id = String(state.activeListId);
          if (state.unreadOnly) cfg.unread = true;
          if (state.visibilityFilter) cfg.visibility = state.visibilityFilter;
          if (!Object.keys(cfg).length) cfg.kind = "all";
        }
        fetch("/api/federation/saved-views", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify({ title: title, view_kind: viewKind, config: cfg })
        }).then(function (r) { return r.json().catch(function () { return {}; }).then(function (d) { return { ok: r.ok, data: d }; }); }).then(function (res) {
          state.saveViewOpen = false;
          if (res.ok && res.data && res.data.view) {
            state.savedViews.push(res.data.view);
            renderSidebarNav();
            showToast(tr("home.filters.saved_done"));
          } else {
            showToast((res.data && res.data.error) || tr("home.connections.action_failed"));
          }
          renderTimeline();
        }).catch(function () {});
        return;
      }
      if (e.target.id === "uh-block-add-form" && isOwnerHome()) {
        e.preventDefault();
        var inp = document.getElementById("uh-block-target-input");
        var target = String((inp && inp.value) || "").trim();
        if (!target) return;
        fetch("/api/account/federation/blocks", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify({ target: target })
        }).then(function (r) { return r.json().catch(function () { return {}; }).then(function (d) { return { ok: r.ok, data: d }; }); })
          .then(function (res) {
            if (!res.ok) {
              showToast((res.data && res.data.error) || tr("home.connections.action_failed"));
              return;
            }
            if (inp) inp.value = "";
            showToast(tr("home.menu.blocked_done"));
            fetchActiveView(false);
          }).catch(function () {});
      }
    });
  }

  function isUserHomeWorkspace(theme) {
    if (theme && theme.is_personal === false) return false;
    var path = window.location.pathname || "/";
    if (/^\/kb\//.test(path)) return false;
    return true;
  }

  function setUserHomeActive(active) {
    var scope = document.querySelector(".home-b-scope");
    var tabsWrap = document.getElementById("home-mobile-tabs");
    var sbSlot = document.getElementById("uh-sidebar-desktop-slot");
    var narrowBar = document.getElementById("uh-narrow-bar");
    if (scope) scope.setAttribute("data-user-home", active ? "1" : "0");
    if (tabsWrap) tabsWrap.hidden = !active;
    if (sbSlot) sbSlot.hidden = !active;
    if (narrowBar) narrowBar.hidden = !active;
    if (active && !state.drawer && window.ClaireUserHomeSidebar) {
      state.drawer = window.ClaireUserHomeSidebar.createDrawerController({
        onLayoutChange: function () {
          renderSidebarNav();
          if (typeof window.drawHomeMiniMap === "function") {
            window.requestAnimationFrame(function () { window.drawHomeMiniMap(); });
          }
        }
      });
      if (scope && typeof window.ResizeObserver === "function" && !scope._uhShellObserved) {
        scope._uhShellObserved = true;
        new window.ResizeObserver(function () {
          if (state.drawer && typeof state.drawer.syncMount === "function") state.drawer.syncMount();
          updateStickyGeometry();
        }).observe(scope);
      }
      var stageEl = getHomeStage();
      var kbEl = stageEl && stageEl.querySelector(".home-b-kb");
      if (stageEl && typeof window.ResizeObserver === "function" && !stageEl._uhStickyObserved) {
        stageEl._uhStickyObserved = true;
        var stickyRo = new window.ResizeObserver(function () { updateStickyGeometry(); });
        stickyRo.observe(stageEl);
        if (kbEl) stickyRo.observe(kbEl);
      }
      scheduleStickyGeometry();
    }
    if (active && state.drawer && typeof state.drawer.syncMount === "function") {
      state.drawer.syncMount();
    }
    if (!active && scope) {
      scope.removeAttribute("data-sidebar-rail");
    }
    if (!active) {
      if (window.ClaireApInteractions && typeof window.ClaireApInteractions.closePanel === "function") window.ClaireApInteractions.closePanel(false);
      if (window.ClaireUserHomeSidebar) window.ClaireUserHomeSidebar.closePostPopover();
      if (state.drawer && typeof state.drawer.close === "function") state.drawer.close(false);
      closeThread({ history: "none", restoreFocus: false });
      closeLookup(false);
      closeConnections({ history: "none", restoreFocus: false });
      state.connectionsLists = { followers: null, following: null };
      state.optimisticFollowIris = {};
      var p = document.getElementById("home-ap-profile");
      var t = document.getElementById("home-ap-timeline");
      var c = document.getElementById("home-ap-connections");
      var s = document.getElementById("uh-ap-sidebar");
      if (p) { p.hidden = true; p.replaceChildren(); }
      if (t) { t.hidden = true; t.replaceChildren(); }
      if (c) { c.hidden = true; c.replaceChildren(); }
      if (s) s.replaceChildren();
    }
  }

  function applyInitialUrlView() {
    try {
      var sp = new URLSearchParams(window.location.search);
      var v = sp.get("view");
      if (!v) return false;
      var listId = sp.get("list_id");
      var tag = sp.get("tag");
      var author = sp.get("author");
      selectView(v, { history: "none", noTransition: true, listId: listId || undefined, tag: tag || undefined, author: author || undefined });
      return true;
    } catch (_) {
      return false;
    }
  }

  function fetchWorkspaceHome(force, theme) {
    var themeId = (theme && theme.id != null) ? theme.id : (window.activeThemeId || "0");
    var scope = currentAuthScope();
    // The workspace did not decide the scope of the session yet (setAccessScope() of app.js writes it to the body). It draws the home view again when it has the scope, and that call loads the data. Thus one page view sends one load, not one for each scope value.
    if (!force && !scope) return;
    var key = String(themeId) + ":" + scope;
    // The workspace draws the home view again for each part of its data that arrives. A load of the same key that is in flight serves each of these calls. A forced load (after a write) always sends new requests.
    if (!force && state.loadingKey === key) return;
    if (!force && state.loadedKey === key && state.actor) {
      var timelineEl = document.getElementById("home-ap-timeline");
      if (!timelineEl || !timelineEl.querySelector(".uh-tl-card")) {
        renderProfileCard();
        renderSidebarNav();
        renderTimeline();
      }
      return;
    }
    state.loadedKey = key;
    state.loadingKey = key;
    var seq = ++state.loadSeq;
    Promise.all([
      fetch(apiBaseUrl("home-profile"), { cache: "no-store", credentials: "same-origin" }).then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; }),
      fetch(apiBaseUrl("home-timeline?limit=20"), { cache: "no-store", credentials: "same-origin" }).then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; })
    ]).then(function (results) {
      // A newer load started (another key, or a forced load after a write): its response draws the page, not this one.
      if (seq !== state.loadSeq) return;
      state.loadingKey = "";
      var prof = results[0];
      var tl = results[1];
      if (!prof || !prof.actor) {
        state.actor = null;
        setUserHomeActive(false);
        return;
      }
      state.actor = prof.actor;
      state.kbSummary = prof.kb_summary || null;
      state.viewer = prof.viewer || null;
      startTranslation();
      state.items = ((tl && tl.items) || []).map(function (it) { return Object.assign({ _source: "own" }, it); });
      state.total = (tl && typeof tl.total === "number") ? tl.total : state.items.length;
      state.nextMaxId = (tl && tl.next_max_id) || null;
      setUserHomeActive(true);
      setMobileTab(state.mobileTab, false);
      renderProfileCard();
      renderSidebarNav();
      if (isOwnerHome()) loadOwnerSidebarMeta(false);
      var hadUrlView = applyInitialUrlView();
      if (!hadUrlView) {
        renderTimeline();
        loadInteractionStates(state.items);
      }
      if (state.connectionsTab === "posts") renderConnectionsPanel();
      syncFollowDialog();
      var initialPost = urlPostId();
      var initialConn = urlConnectionsView();
      if (initialPost && state.threadPostId !== initialPost) {
        openThread(initialPost, { history: "none", focusTitle: true, originId: initialPost });
      } else if (initialConn && state.connectionsTab !== initialConn) {
        openConnections(initialConn, { history: "none", focusTitle: true, originStat: initialConn });
      }
    });
  }

  function refreshWorkspaceHome(theme) {
    state.mode = "workspace";
    bindMobileTabs();
    bindGlobalEvents();
    if (!isUserHomeWorkspace(theme)) {
      state.actor = null;
      setUserHomeActive(false);
      return;
    }
    setUserHomeActive(true);
    fetchWorkspaceHome(false, theme);
  }

  function bootStandalone() {
    var el = document.getElementById("uh-bootstrap");
    if (!el || !el.textContent) return;
    try {
      var data = JSON.parse(el.textContent);
      state.mode = "standalone";
      state.actor = data.actor || null;
      state.kbSummary = data.kb_summary || null;
      state.viewer = data.viewer || null;
      state.items = ((data.timeline && data.timeline.items) || []).map(function (it) { return Object.assign({ _source: "own" }, it); });
      state.total = (data.timeline && typeof data.timeline.total === "number") ? data.timeline.total : state.items.length;
      state.nextMaxId = (data.timeline && data.timeline.next_max_id) || null;
      bindMobileTabs();
      bindGlobalEvents();
      startTranslation();
      setUserHomeActive(Boolean(state.actor));
      setMobileTab("timeline", false);
      renderProfileCard();
      renderSidebarNav();
      renderKbSummaryCard();
      var hadUrlView = applyInitialUrlView();
      if (!hadUrlView) {
        renderTimeline();
        loadInteractionStates(state.items);
      }
      syncFollowDialog();
      if (window.ClaireCommandPalette && document.getElementById("cmdpalette")) {
        window.ClaireCommandPalette.init({
          dialogId: "cmdpalette",
          viewerAccount: Boolean(state.viewer && state.viewer.account),
          getCommands: getPaletteCommands,
          onLookupResult: openLookupResult
        });
      }
      var initialPost = urlPostId();
      var initialConn = urlConnectionsView();
      if (initialPost && state.actor && state.threadPostId !== initialPost) {
        openThread(initialPost, { history: "none", focusTitle: true, originId: initialPost });
      } else if (initialConn && state.actor && state.connectionsTab !== initialConn) {
        openConnections(initialConn, { history: "none", focusTitle: true, originStat: initialConn });
      }
    } catch (_) {}
  }

  window.ClaireUserHome = {
    refreshWorkspaceHome: refreshWorkspaceHome,
    bootStandalone: bootStandalone,
    setMobileTab: setMobileTab,
    openThread: openThread,
    closeThread: closeThread,
    openConnections: openConnections,
    closeConnections: closeConnections,
    selectView: selectView,
    openCompose: openCompose,
    getPaletteCommands: getPaletteCommands,
    openLookupResult: openLookupResult,
    closeLookup: closeLookup
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () {
      if (document.getElementById("uh-bootstrap")) bootStandalone();
    });
  } else if (document.getElementById("uh-bootstrap")) {
    bootStandalone();
  }
})();

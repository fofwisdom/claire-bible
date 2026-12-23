/* Claire Bible — User Home ActivityPub sidebar, mobile drawer, custom lists, overflow popover, inline lookup, and full compose modal bridge. */
(function (root) {
  "use strict";

  const ic = (name) => (root.ClaireIcons ? root.ClaireIcons.svg(name) : "");
  const t = (key, params) => {
    if (root.ClaireI18n && typeof root.ClaireI18n.t === "function") return root.ClaireI18n.t(key, params);
    return key;
  };
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const safeUrl = (u) => {
    const s = String(u || "").trim();
    if (!s) return "";
    if (s.startsWith("/") && !s.startsWith("//")) return s;
    return /^https?:\/\//i.test(s) ? s : "";
  };

  async function apiJson(method, path, body) {
    const opts = { method, headers: { Accept: "application/json" }, credentials: "same-origin" };
    if (body !== undefined) {
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const resp = await fetch(path, opts);
    const data = await resp.json().catch(() => ({}));
    return { ok: resp.ok, status: resp.status, data };
  }

  function initialOf(name, handle) {
    const raw = String(name || handle || "?").replace(/^@/, "").trim();
    return raw ? raw.charAt(0).toUpperCase() : "?";
  }

  function avatarMiniHtml(avatarUrl, name, handle) {
    const src = safeUrl(avatarUrl);
    if (src) return `<span class="uh-sb-actor-ava"><img src="${esc(src)}" alt="" loading="lazy"/></span>`;
    return `<span class="uh-sb-actor-ava" aria-hidden="true">${esc(initialOf(name, handle))}</span>`;
  }

  const RAIL_STORAGE_KEY = "claireHomeSidebarRail";

  function readRailPref() {
    try {
      const v = root.localStorage ? root.localStorage.getItem(RAIL_STORAGE_KEY) : null;
      if (v === "1" || v === "0") return v;
    } catch (_) {}
    return "auto";
  }

  function writeRailPref(val) {
    try {
      if (!root.localStorage) return;
      if (val === "1" || val === "0") root.localStorage.setItem(RAIL_STORAGE_KEY, val);
      else root.localStorage.removeItem(RAIL_STORAGE_KEY);
    } catch (_) {}
  }

  function isEffectiveRail(scope) {
    const w = (scope && scope.clientWidth > 0) ? scope.clientWidth : (root.innerWidth || 1440);
    if (w < 960) return false;
    const pref = readRailPref();
    if (pref === "1") return true;
    if (pref === "0") return false;
    return w <= 1280;
  }

  function syncRailState(scope) {
    if (!scope) return false;
    const rail = isEffectiveRail(scope);
    scope.setAttribute("data-sidebar-rail", rail ? "1" : "0");
    return rail;
  }

  /* --- 1. Sidebar Renderer (Owner vs Visitor strict RD11/FNU6 isolation) --- */

  function navBtn(opts) {
    const cur = opts.active ? ' aria-current="page"' : "";
    const attrs = Object.keys(opts.attrs || {}).map((k) => ` ${k}="${esc(opts.attrs[k])}"`).join("");
    const badgeCls = opts.badgeTone ? ` ${opts.badgeTone}` : "";
    const hasBadge = opts.badge != null && opts.badge !== "" && opts.badge !== 0;
    const badge = hasBadge
      ? `<span class="uh-sb-badge${badgeCls}">${esc(opts.badge)}</span>`
      : opts.dot
        ? `<span class="uh-sb-dot" aria-hidden="true"></span>`
        : "";
    const railDot = (hasBadge || opts.dot) ? `<span class="uh-sb-rail-dot" aria-hidden="true"></span>` : "";
    const lead = opts.leadHtml || (opts.icon ? ic(opts.icon) : "");
    return `<button type="button" class="uh-sb-btn" title="${esc(opts.label)}" aria-label="${esc(opts.label)}"${cur}${attrs}>${lead}<span class="uh-sb-label">${esc(opts.label)}</span>${badge}${railDot}</button>`;
  }

  let lastSidebarCtx = null;

  function renderSidebar(el, ctx) {
    if (!el || !ctx) return;
    lastSidebarCtx = ctx;
    const isOwner = Boolean(ctx.isOwner);
    const isRail = Boolean(ctx.isRail);
    const actor = ctx.actor || {};
    const stats = ctx.stats || {};
    const counts = ctx.counts || {};
    const lists = Array.isArray(ctx.lists) ? ctx.lists : [];
    const savedViews = Array.isArray(ctx.savedViews) ? ctx.savedViews : [];
    const quickFollowing = Array.isArray(ctx.quickFollowing) ? ctx.quickFollowing : [];
    const featuredTags = Array.isArray(actor.featured_tags) ? actor.featured_tags : [];
    const activeView = ctx.activeView || "own-posts";
    const activeOwnKind = ctx.activeOwnKind || "all";
    const activeListId = ctx.activeListId ? String(ctx.activeListId) : "";
    const activeSavedId = ctx.activeSavedId ? String(ctx.activeSavedId) : "";
    const activeTag = ctx.activeTag ? String(ctx.activeTag).toLowerCase() : "";
    const activeAuthor = ctx.activeAuthor ? String(ctx.activeAuthor) : "";
    const railTitle = t(isRail ? "home.sidebar.expand_rail" : "home.sidebar.collapse_rail");
    const railToggleBtn = `<button type="button" id="uh-rail-toggle-btn" class="uh-rail-toggle" data-uh-action="toggle-rail" aria-expanded="${isRail ? "false" : "true"}" title="${esc(railTitle)}" aria-label="${esc(railTitle)}">${ic(isRail ? "next" : "prev")}</button>`;

    const parts = [];

    if (isOwner) {
      parts.push(
        `<div class="uh-sb-top">` +
          `<button type="button" id="uh-new-note-btn" class="uh-btn pri" data-uh-action="compose" title="${esc(t("home.sidebar.compose"))}" aria-label="${esc(t("home.sidebar.compose"))}">${ic("edit")} <span class="uh-sb-cta-label">${esc(t("home.sidebar.compose"))}</span></button>` +
          railToggleBtn +
        `</div>`
      );

      // Group 1: Core Timelines
      parts.push(
        `<nav class="uh-sb-group" aria-label="${esc(t("home.sidebar.group_timelines"))}">` +
          `<div class="uh-sb-head"><span class="uh-sb-head-label">${esc(t("home.sidebar.group_timelines"))}</span></div>` +
          `<div class="uh-sb-list">` +
            navBtn({ icon: "home", label: t("home.sidebar.fed_home"), active: activeView === "fed-home", badge: Number(counts.unread) > 0 ? counts.unread : "", badgeTone: "is-unread", attrs: { "data-uh-nav-view": "fed-home" } }) +
            navBtn({ icon: "user", label: t("home.sidebar.own_posts"), active: activeView === "own-posts", badge: stats.posts > 0 ? stats.posts : "", attrs: { "data-uh-nav-view": "own-posts" } }) +
            navBtn({ icon: "comment", label: t("home.sidebar.mentions"), active: activeView === "mentions", badge: Number(counts.unread_mentions) > 0 ? counts.unread_mentions : "", badgeTone: "is-remote", attrs: { "data-uh-nav-view": "mentions" } }) +
            navBtn({ icon: "mail", label: t("home.sidebar.conversations"), active: activeView === "conversations", badge: Number(counts.direct_unread) > 0 ? counts.direct_unread : "", badgeTone: "is-unread", attrs: { "data-uh-nav-view": "conversations" } }) +
            navBtn({ icon: "bookmark", label: t("home.sidebar.bookmarks"), active: activeView === "bookmarks", badge: Number(counts.starred) > 0 ? counts.starred : "", attrs: { "data-uh-nav-view": "bookmarks" } }) +
            navBtn({ icon: "bell", label: t("home.sidebar.activity"), active: activeView === "activity", attrs: { "data-uh-nav-view": "activity" } }) +
          `</div>` +
        `</nav>`
      );

      // Compact 56px Rail Anchored Flyout Triggers (visible only in desktop rail mode; zero omitted features)
      const facetViews = ["facet-note", "facet-article", "facet-pinned", "facet-media", "facet-poll", "facet-boost", "facet-fav"];
      const facetActive = facetViews.includes(activeView);
      const viewsActive = activeView === "saved" || activeView === "tag";
      const railFlyouts = [
        `<button type="button" class="uh-sb-btn uh-rail-flyout-btn${facetActive ? " is-group-active" : ""}" data-uh-rail-flyout="types" aria-haspopup="menu" title="${esc(t("home.sidebar.rail_types_title"))}" aria-label="${esc(t("home.sidebar.group_types"))}">${ic("filter")}<span class="uh-rail-caret" aria-hidden="true"></span></button>`,
        `<button type="button" class="uh-sb-btn uh-rail-flyout-btn${activeView === "list" ? " is-group-active" : ""}" data-uh-rail-flyout="lists" aria-haspopup="menu" title="${esc(t("home.sidebar.rail_lists_title"))}" aria-label="${esc(t("home.sidebar.group_lists"))}">${ic("list")}${lists.length ? '<span class="uh-sb-rail-dot" aria-hidden="true"></span>' : ""}<span class="uh-rail-caret" aria-hidden="true"></span></button>`,
        `<button type="button" class="uh-sb-btn uh-rail-flyout-btn${viewsActive ? " is-group-active" : ""}" data-uh-rail-flyout="views" aria-haspopup="menu" title="${esc(t("home.sidebar.rail_views_title"))}" aria-label="${esc(t("home.sidebar.group_views"))}">${ic("tag")}<span class="uh-rail-caret" aria-hidden="true"></span></button>`
      ];
      if (quickFollowing.length) {
        railFlyouts.push(
          `<button type="button" class="uh-sb-btn uh-rail-flyout-btn${activeView === "actor" ? " is-group-active" : ""}" data-uh-rail-flyout="actors" aria-haspopup="menu" title="${esc(t("home.sidebar.rail_actors_title"))}" aria-label="${esc(t("home.sidebar.group_following_quick"))}">${ic("users")}<span class="uh-rail-caret" aria-hidden="true"></span></button>`
        );
      }
      parts.push(`<div class="uh-rail-flyout-triggers" role="group" aria-label="${esc(t("home.sidebar.rail_flyout_aria"))}">${railFlyouts.join("")}</div>`);

      // Group 2: Post Types (collapsible, auto-open if active)
      const typesOpen = Boolean(ctx.typesExpanded || facetActive);
      const pinnedCount = Number(actor.pinned_count || 0);
      parts.push(
        `<div class="uh-sb-group uh-sb-group-types">` +
          `<button type="button" class="uh-sb-collapse-btn" data-uh-action="toggle-types" aria-expanded="${typesOpen ? "true" : "false"}" aria-controls="uh-sb-types-list">` +
            `<span>${esc(t("home.sidebar.group_types"))}</span>` +
            `<span aria-hidden="true">${typesOpen ? "−" : "+"}</span>` +
          `</button>` +
          `<div id="uh-sb-types-list" class="uh-sb-list"${typesOpen ? "" : " hidden"}>` +
            navBtn({ icon: "edit", label: t("home.sidebar.type_note"), active: activeView === "facet-note", attrs: { "data-uh-nav-view": "facet-note" } }) +
            navBtn({ icon: "doc", label: t("home.sidebar.type_article"), active: activeView === "facet-article", badge: Number(counts.articles) > 0 ? counts.articles : "", attrs: { "data-uh-nav-view": "facet-article" } }) +
            navBtn({ icon: "pin", label: t("home.sidebar.type_pinned"), active: activeView === "facet-pinned", badge: pinnedCount > 0 ? pinnedCount : "", attrs: { "data-uh-nav-view": "facet-pinned" } }) +
            navBtn({ icon: "image", label: t("home.sidebar.type_media"), active: activeView === "facet-media", badge: Number(counts.media) > 0 ? counts.media : "", attrs: { "data-uh-nav-view": "facet-media" } }) +
            navBtn({ icon: "chart", label: t("home.sidebar.type_poll"), active: activeView === "facet-poll", badge: Number(counts.polls) > 0 ? counts.polls : "", attrs: { "data-uh-nav-view": "facet-poll" } }) +
            navBtn({ icon: "repeat", label: t("home.sidebar.type_boost"), active: activeView === "facet-boost", attrs: { "data-uh-nav-view": "facet-boost" } }) +
            navBtn({ icon: "heart", label: t("home.sidebar.type_fav"), active: activeView === "facet-fav", badge: Number(counts.favourited) > 0 ? counts.favourited : "", attrs: { "data-uh-nav-view": "facet-fav" } }) +
          `</div>` +
        `</div>`
      );

      // Group 3: Custom Lists
      const listRows = lists.length
        ? lists.map((lst) => {
            const lid = String(lst.id);
            const isAct = activeView === "list" && activeListId === lid;
            const unread = Number(lst.unread_count || 0);
            const badge = unread > 0 ? unread : (Number(lst.member_count || 0) > 0 ? lst.member_count : "");
            return `<div class="uh-sb-row">${navBtn({ icon: "list", label: lst.title, active: isAct, badge, badgeTone: unread > 0 ? "is-unread" : "", dot: Boolean(lst.exclusive && !badge), attrs: { "data-uh-nav-list": lid } })}</div>`;
          }).join("")
        : `<p class="uh-sb-empty">${esc(t("home.sidebar.lists_empty"))}</p>`;

      parts.push(
        `<div class="uh-sb-group uh-sb-group-lists">` +
          `<div class="uh-sb-head">` +
            `<span class="uh-sb-head-label">${esc(t("home.sidebar.group_lists"))}</span>` +
            `<button type="button" id="uh-new-list-btn" class="uh-sb-head-action" data-uh-action="new-list" title="${esc(t("home.sidebar.new_list"))}" aria-label="${esc(t("home.sidebar.new_list"))}">${ic("plus")}</button>` +
          `</div>` +
          `<div class="uh-sb-list" id="uh-sb-lists">${listRows}</div>` +
        `</div>`
      );

      // Group 4: Saved Views & Hashtags
      const savedTagSet = new Set();
      const viewRows = savedViews.map((sv) => {
        const sid = String(sv.id);
        const cfg = sv.config || {};
        if (sv.view_kind === "tag" && cfg.tag) savedTagSet.add(String(cfg.tag).toLowerCase());
        const icon = sv.view_kind === "tag" ? "tag" : sv.view_kind === "actor" ? "user" : "layers";
        const isAct = activeView === "saved" && activeSavedId === sid;
        return `<div class="uh-sb-row">` +
          navBtn({ icon, label: sv.title, active: isAct, attrs: { "data-uh-nav-saved": sid } }) +
          `<button type="button" class="uh-sb-del-btn" data-uh-del-saved="${esc(sid)}" title="${esc(t("home.filters.delete_view"))}" aria-label="${esc(t("home.filters.delete_view"))}">${ic("close")}</button>` +
        `</div>`;
      });
      featuredTags.slice(0, 6).forEach((ft) => {
        const name = String((ft && ft.name) || "").trim();
        if (!name || savedTagSet.has(name.toLowerCase())) return;
        const isAct = activeView === "tag" && activeTag === name.toLowerCase();
        viewRows.push(
          `<div class="uh-sb-row">${navBtn({ icon: "tag", label: `#${name}`, active: isAct, badge: ft.count || "", attrs: { "data-uh-nav-tag": name } })}</div>`
        );
      });
      parts.push(
        `<div class="uh-sb-group uh-sb-group-views">` +
          `<div class="uh-sb-head"><span class="uh-sb-head-label">${esc(t("home.sidebar.group_views"))}</span></div>` +
          `<div class="uh-sb-list" id="uh-sb-views">${viewRows.length ? viewRows.join("") : `<p class="uh-sb-empty">${esc(t("home.sidebar.views_empty"))}</p>`}</div>` +
        `</div>`
      );

      // Group 5: Following Accounts quick slice
      if (quickFollowing.length) {
        const actorRows = quickFollowing.slice(0, 5).map((acc) => {
          const iri = String(acc.actor_iri || acc.iri || "");
          if (!iri) return "";
          const label = acc.display_name || acc.name || acc.handle || iri;
          const isAct = activeView === "actor" && activeAuthor === iri;
          return navBtn({
            leadHtml: avatarMiniHtml(acc.avatar_url || acc.icon, label, acc.handle),
            label,
            active: isAct,
            attrs: { "data-uh-nav-author": iri, "data-uh-author-name": label }
          });
        }).filter(Boolean).join("");
        if (actorRows) {
          parts.push(
            `<div class="uh-sb-group uh-sb-group-actors">` +
              `<div class="uh-sb-head"><span class="uh-sb-head-label">${esc(t("home.sidebar.group_following_quick"))}</span></div>` +
              `<div class="uh-sb-list">${actorRows}</div>` +
            `</div>`
          );
        }
      }

      // Group 6: Social & Safety
      const pendingQuotes = Number(counts.pending_quotes || 0);
      parts.push(
        `<div class="uh-sb-group">` +
          `<div class="uh-sb-head"><span class="uh-sb-head-label">${esc(t("home.sidebar.group_social"))}</span></div>` +
          `<div class="uh-sb-list">` +
            navBtn({ icon: "users", label: t("home.sidebar.following"), active: activeView === "following", badge: stats.following != null ? stats.following : "", attrs: { "data-uh-nav-view": "following" } }) +
            navBtn({ icon: "users", label: t("home.sidebar.followers"), active: activeView === "followers", badge: stats.followers != null ? stats.followers : "", attrs: { "data-uh-nav-view": "followers" } }) +
            navBtn({ icon: "quote", label: t("home.sidebar.quotes"), active: activeView === "quotes", badge: pendingQuotes > 0 ? pendingQuotes : "", badgeTone: "is-remote", attrs: { "data-uh-nav-view": "quotes" } }) +
            navBtn({ icon: "block", label: t("home.sidebar.blocks"), active: activeView === "blocks", attrs: { "data-uh-nav-view": "blocks" } }) +
            navBtn({ icon: "chart", label: t("home.sidebar.posts_stats"), active: activeView === "posts-stats", attrs: { "data-uh-nav-view": "posts-stats" } }) +
          `</div>` +
        `</div>`
      );
    } else {
      // Visitor Mode: RD11 / FNU6 strict public-only sidebar, ZERO duplicate profile buttons
      parts.push(`<div class="uh-sb-top"><span class="uh-sb-visitor-head-title">${esc(t("home.sidebar.group_public"))}</span>${railToggleBtn}</div>`);

      const kbPublic = Boolean(ctx.kbPublic);
      const pinnedCount = Number(actor.pinned_count || 0);
      const pubBtns = [
        navBtn({ icon: "home", label: t("home.sidebar.type_all"), active: activeView === "own-posts" && activeOwnKind === "all", badge: stats.posts > 0 ? stats.posts : "", attrs: { "data-uh-visitor-kind": "all" } }),
        navBtn({ icon: "edit", label: t("home.sidebar.type_note"), active: activeView === "own-posts" && activeOwnKind === "note", attrs: { "data-uh-visitor-kind": "note" } })
      ];
      if (kbPublic) {
        pubBtns.push(navBtn({ icon: "doc", label: t("home.sidebar.type_article"), active: activeView === "own-posts" && activeOwnKind === "article", attrs: { "data-uh-visitor-kind": "article" } }));
      }
      if (pinnedCount > 0) {
        pubBtns.push(navBtn({ icon: "pin", label: t("home.sidebar.type_pinned"), active: activeView === "own-posts" && activeOwnKind === "pinned", badge: pinnedCount, attrs: { "data-uh-visitor-kind": "pinned" } }));
      }
      pubBtns.push(
        navBtn({ icon: "image", label: t("home.sidebar.type_media"), active: activeView === "own-posts" && activeOwnKind === "media", attrs: { "data-uh-visitor-kind": "media" } }),
        navBtn({ icon: "chart", label: t("home.sidebar.type_poll"), active: activeView === "own-posts" && activeOwnKind === "poll", attrs: { "data-uh-visitor-kind": "poll" } })
      );

      parts.push(
        `<nav class="uh-sb-group" aria-label="${esc(t("home.sidebar.group_public"))}">` +
          `<div class="uh-sb-list">${pubBtns.join("")}</div>` +
        `</nav>`
      );

      if (featuredTags.length) {
        const tagBtns = featuredTags.slice(0, 8).map((ft) => {
          const name = String((ft && ft.name) || "").trim();
          if (!name) return "";
          const isAct = activeView === "tag" && activeTag === name.toLowerCase();
          return navBtn({ icon: "tag", label: `#${name}`, active: isAct, badge: ft.count || "", attrs: { "data-uh-nav-tag": name } });
        }).filter(Boolean).join("");
        if (tagBtns) {
          parts.push(
            `<div class="uh-rail-flyout-triggers" role="group" aria-label="${esc(t("home.sidebar.rail_flyout_aria"))}">` +
              `<button type="button" class="uh-sb-btn uh-rail-flyout-btn${activeView === "tag" ? " is-group-active" : ""}" data-uh-rail-flyout="v-tags" aria-haspopup="menu" title="${esc(t("home.sidebar.rail_tags_title"))}" aria-label="${esc(t("home.sidebar.group_tags"))}">${ic("tag")}<span class="uh-rail-caret" aria-hidden="true"></span></button>` +
            `</div>` +
            `<div class="uh-sb-group uh-sb-group-views">` +
              `<div class="uh-sb-head"><span class="uh-sb-head-label">${esc(t("home.sidebar.group_tags"))}</span></div>` +
              `<div class="uh-sb-list">${tagBtns}</div>` +
            `</div>`
          );
        }
      }

      const socialBtns = [];
      if (!actor.hide_collections && stats.following != null) {
        socialBtns.push(navBtn({ icon: "users", label: t("home.sidebar.following"), active: activeView === "following", badge: stats.following, attrs: { "data-uh-nav-view": "following" } }));
      }
      if (!actor.hide_collections && stats.followers != null) {
        socialBtns.push(navBtn({ icon: "users", label: t("home.sidebar.followers"), active: activeView === "followers", badge: stats.followers, attrs: { "data-uh-nav-view": "followers" } }));
      }
      socialBtns.push(navBtn({ icon: "chart", label: t("home.sidebar.posts_stats"), active: activeView === "posts-stats", attrs: { "data-uh-nav-view": "posts-stats" } }));

      parts.push(
        `<div class="uh-sb-group">` +
          `<div class="uh-sb-head"><span class="uh-sb-head-label">${esc(t("home.sidebar.group_social"))}</span></div>` +
          `<div class="uh-sb-list">${socialBtns.join("")}</div>` +
        `</div>`
      );
    }

    el.innerHTML = parts.join("");
  }

  /* --- 1b. Compact 56px Rail Anchored Flyout Popovers --- */

  function ensureRailFlyoutEl() {
    let pop = document.getElementById("uh-rail-flyout");
    if (!pop) {
      pop = document.createElement("div");
      pop.id = "uh-rail-flyout";
      pop.className = "uh-rail-flyout";
      pop.setAttribute("popover", "auto");
      pop.setAttribute("role", "menu");
      document.body.appendChild(pop);
    }
    return pop;
  }

  function closeRailFlyout() {
    const pop = document.getElementById("uh-rail-flyout");
    if (!pop) return;
    if (typeof pop.hidePopover === "function") {
      try { if (pop.matches(":popover-open")) pop.hidePopover(); } catch (_) {}
    } else {
      pop.style.display = "none";
    }
  }

  function openRailFlyout(kind, anchorBtn, givenCtx) {
    const pop = ensureRailFlyoutEl();
    const ctx = givenCtx || lastSidebarCtx;
    if (!pop || !anchorBtn || !ctx) return;
    const isCurrentlyOpen = typeof pop.matches === "function" && pop.matches(":popover-open");
    if (isCurrentlyOpen && pop.getAttribute("data-flyout-kind") === kind) {
      closeRailFlyout();
      return;
    }

    const actor = ctx.actor || {};
    const counts = ctx.counts || {};
    const lists = Array.isArray(ctx.lists) ? ctx.lists : [];
    const savedViews = Array.isArray(ctx.savedViews) ? ctx.savedViews : [];
    const quickFollowing = Array.isArray(ctx.quickFollowing) ? ctx.quickFollowing : [];
    const featuredTags = Array.isArray(actor.featured_tags) ? actor.featured_tags : [];
    const activeView = ctx.activeView || "own-posts";
    const activeListId = ctx.activeListId ? String(ctx.activeListId) : "";
    const activeSavedId = ctx.activeSavedId ? String(ctx.activeSavedId) : "";
    const activeTag = ctx.activeTag ? String(ctx.activeTag).toLowerCase() : "";
    const activeAuthor = ctx.activeAuthor ? String(ctx.activeAuthor) : "";
    const pinnedCount = Number(actor.pinned_count || 0);

    let title = "";
    let headExtra = "";
    let bodyHtml = "";

    if (kind === "types") {
      title = t("home.sidebar.rail_types_title");
      bodyHtml = [
        navBtn({ icon: "edit", label: t("home.sidebar.type_note"), active: activeView === "facet-note", attrs: { "data-uh-nav-view": "facet-note" } }),
        navBtn({ icon: "doc", label: t("home.sidebar.type_article"), active: activeView === "facet-article", badge: Number(counts.articles) > 0 ? counts.articles : "", attrs: { "data-uh-nav-view": "facet-article" } }),
        navBtn({ icon: "pin", label: t("home.sidebar.type_pinned"), active: activeView === "facet-pinned", badge: pinnedCount > 0 ? pinnedCount : "", attrs: { "data-uh-nav-view": "facet-pinned" } }),
        navBtn({ icon: "image", label: t("home.sidebar.type_media"), active: activeView === "facet-media", badge: Number(counts.media) > 0 ? counts.media : "", attrs: { "data-uh-nav-view": "facet-media" } }),
        navBtn({ icon: "chart", label: t("home.sidebar.type_poll"), active: activeView === "facet-poll", badge: Number(counts.polls) > 0 ? counts.polls : "", attrs: { "data-uh-nav-view": "facet-poll" } }),
        navBtn({ icon: "repeat", label: t("home.sidebar.type_boost"), active: activeView === "facet-boost", attrs: { "data-uh-nav-view": "facet-boost" } }),
        navBtn({ icon: "heart", label: t("home.sidebar.type_fav"), active: activeView === "facet-fav", badge: Number(counts.favourited) > 0 ? counts.favourited : "", attrs: { "data-uh-nav-view": "facet-fav" } })
      ].join("");
    } else if (kind === "lists") {
      title = t("home.sidebar.rail_lists_title");
      headExtra = `<button type="button" class="uh-btn sm" data-uh-action="new-list">${ic("plus")} <span>${esc(t("home.sidebar.new_list"))}</span></button>`;
      bodyHtml = lists.length
        ? lists.map((lst) => {
            const lid = String(lst.id);
            const isAct = activeView === "list" && activeListId === lid;
            const unread = Number(lst.unread_count || 0);
            const badge = unread > 0 ? unread : (Number(lst.member_count || 0) > 0 ? lst.member_count : "");
            const exclChip = lst.exclusive ? `<span class="uh-chip warn">${esc(t("home.lists.exclusive_short"))}</span>` : "";
            return `<button type="button" class="uh-sb-btn" title="${esc(lst.title)}"${isAct ? ' aria-current="page"' : ""} data-uh-nav-list="${esc(lid)}">${ic("list")}<span class="uh-sb-label">${esc(lst.title)}</span>${exclChip}${badge !== "" ? `<span class="uh-sb-badge${unread > 0 ? " is-unread" : ""}">${esc(badge)}</span>` : ""}</button>`;
          }).join("")
        : `<p class="uh-sb-empty">${esc(t("home.sidebar.lists_empty"))}</p>`;
    } else if (kind === "views") {
      title = t("home.sidebar.rail_views_title");
      const savedTagSet = new Set();
      const svHtml = savedViews.map((sv) => {
        const sid = String(sv.id);
        const cfg = sv.config || {};
        if (sv.view_kind === "tag" && cfg.tag) savedTagSet.add(String(cfg.tag).toLowerCase());
        const icName = sv.view_kind === "tag" ? "tag" : sv.view_kind === "actor" ? "user" : "layers";
        const isAct = activeView === "saved" && activeSavedId === sid;
        return `<div class="uh-sb-row">${navBtn({ icon: icName, label: sv.title, active: isAct, attrs: { "data-uh-nav-saved": sid } })}<button type="button" class="uh-sb-del-btn" data-uh-del-saved="${esc(sid)}" title="${esc(t("home.filters.delete_view"))}" aria-label="${esc(t("home.filters.delete_view"))}">${ic("close")}</button></div>`;
      }).join("");
      const tagHtml = featuredTags.slice(0, 8).map((ft) => {
        const name = String((ft && ft.name) || "").trim();
        if (!name || savedTagSet.has(name.toLowerCase())) return "";
        const isAct = activeView === "tag" && activeTag === name.toLowerCase();
        return navBtn({ icon: "tag", label: `#${name}`, active: isAct, badge: ft.count || "", attrs: { "data-uh-nav-tag": name } });
      }).filter(Boolean).join("");
      bodyHtml = (svHtml || tagHtml)
        ? (svHtml + (svHtml && tagHtml ? `<hr class="uh-pop-sep"/>` : "") + tagHtml)
        : `<p class="uh-sb-empty">${esc(t("home.sidebar.views_empty"))}</p>`;
    } else if (kind === "actors") {
      title = t("home.sidebar.rail_actors_title");
      bodyHtml = quickFollowing.length
        ? quickFollowing.slice(0, 8).map((acc) => {
            const iri = String(acc.actor_iri || acc.iri || "");
            if (!iri) return "";
            const label = acc.display_name || acc.name || acc.handle || iri;
            const isAct = activeView === "actor" && activeAuthor === iri;
            return navBtn({ leadHtml: avatarMiniHtml(acc.avatar_url || acc.icon, label, acc.handle), label, active: isAct, attrs: { "data-uh-nav-author": iri, "data-uh-author-name": label } });
          }).filter(Boolean).join("")
        : `<p class="uh-sb-empty">${esc(t("home.connections.following_empty"))}</p>`;
    } else if (kind === "v-tags") {
      title = t("home.sidebar.rail_tags_title");
      bodyHtml = featuredTags.slice(0, 8).map((ft) => {
        const name = String((ft && ft.name) || "").trim();
        if (!name) return "";
        const isAct = activeView === "tag" && activeTag === name.toLowerCase();
        return navBtn({ icon: "tag", label: `#${name}`, active: isAct, badge: ft.count || "", attrs: { "data-uh-nav-tag": name } });
      }).filter(Boolean).join("");
    }

    pop.setAttribute("data-flyout-kind", kind);
    pop.innerHTML = `<div class="uh-flyout-head"><span>${esc(title)}</span>${headExtra}</div><div class="uh-flyout-body">${bodyHtml}</div>`;
    if (typeof pop.showPopover === "function") {
      try { if (!pop.matches(":popover-open")) pop.showPopover(); } catch (_) {}
    } else {
      pop.style.display = "flex";
    }
    const r = anchorBtn.getBoundingClientRect();
    const sbSlot = document.getElementById("uh-sidebar-desktop-slot");
    const anchorRight = sbSlot ? Math.max(sbSlot.getBoundingClientRect().right, r.right) : r.right;
    const vw = root.innerWidth || 1024;
    const vh = root.innerHeight || 768;
    const popW = pop.offsetWidth || 256;
    const popH = pop.offsetHeight || 240;
    const left = Math.max(8, Math.min(anchorRight + 8, vw - popW - 8));
    const top = Math.max(8, Math.min(r.top, vh - popH - 12));
    pop.style.left = `${Math.round(left)}px`;
    pop.style.top = `${Math.round(top)}px`;
  }

  /* --- 2. Mobile Off-Canvas Navigation Drawer (Single-DOM Reparenting) --- */

  function createDrawerController(opts) {
    const onLayoutChange = opts && typeof opts.onLayoutChange === "function" ? opts.onLayoutChange : null;
    const drawer = document.getElementById("uh-ap-drawer");
    const drawerBody = document.getElementById("uh-drawer-body");
    const desktopSlot = document.getElementById("uh-sidebar-desktop-slot");
    const sidebar = document.getElementById("uh-ap-sidebar");
    const openBtn = document.getElementById("uh-drawer-open-btn");
    const closeBtn = document.getElementById("uh-drawer-close-btn");
    const backdrop = drawer ? drawer.querySelector(".uh-drawer-backdrop") : null;
    const sheet = drawer ? drawer.querySelector(".uh-drawer-sheet") : null;
    const mql = root.matchMedia ? root.matchMedia("(max-width: 959px)") : null;
    let isOpen = false;
    let settledOpen = false;
    let drawerGuardTimer = null;
    let lastRail = null;

    if (!drawer || !drawerBody || !desktopSlot || !sidebar) {
      return { open: () => {}, close: () => {}, syncMount: () => {} };
    }

    const supportsPopover = typeof drawer.showPopover === "function";

    function pageInertTarget() {
      return document.getElementById("homewrap") || document.querySelector(".uh-private-shell") || document.querySelector(".uh-private-main");
    }

    function setInert(on) {
      const target = pageInertTarget();
      if (target && "inert" in target) target.inert = Boolean(on);
    }

    function isNarrow() {
      const scope = document.querySelector(".home-b-scope");
      if (scope && scope.clientWidth > 0) return scope.clientWidth < 960;
      return mql ? mql.matches : root.innerWidth < 960;
    }

    function syncMount() {
      const scope = document.querySelector(".home-b-scope");
      if (isNarrow()) {
        if (sidebar.parentElement !== drawerBody) drawerBody.appendChild(sidebar);
      } else {
        if (isOpen) finishClose(false);
        if (sidebar.parentElement !== desktopSlot) desktopSlot.appendChild(sidebar);
      }
      if (scope && scope.getAttribute("data-user-home") === "1") {
        const rail = syncRailState(scope);
        if (rail !== lastRail) {
          lastRail = rail;
          if (onLayoutChange) onLayoutChange(rail);
        }
      }
    }

    function finishClose(restoreFocus) {
      if (!isOpen) return;
      isOpen = false;
      settledOpen = false;
      if (drawerGuardTimer) { clearTimeout(drawerGuardTimer); drawerGuardTimer = null; }
      if (supportsPopover) {
        try { if (drawer.matches(":popover-open")) drawer.hidePopover(); } catch (_) {}
      } else {
        drawer.style.display = "none";
      }
      setInert(false);
      drawer.style.removeProperty("--uh-drawer-backdrop");
      if (openBtn) {
        openBtn.setAttribute("aria-expanded", "false");
        if (restoreFocus && openBtn.isConnected && typeof openBtn.focus === "function") openBtn.focus();
      }
    }

    function open() {
      if (isOpen) return;
      if (sidebar.parentElement !== drawerBody) drawerBody.appendChild(sidebar);
      isOpen = true;
      settledOpen = false;
      if (supportsPopover) {
        try { if (!drawer.matches(":popover-open")) drawer.showPopover(); } catch (_) {}
      } else {
        drawer.style.display = "block";
      }
      setInert(true);
      if (openBtn) openBtn.setAttribute("aria-expanded", "true");
      const sheetW = (sheet && sheet.offsetWidth) || 290;
      drawer.style.scrollBehavior = "auto";
      drawer.scrollLeft = sheetW;
      drawer.style.setProperty("--uh-drawer-backdrop", "1");
      root.requestAnimationFrame(() => {
        root.requestAnimationFrame(() => {
          drawer.style.scrollBehavior = "smooth";
          drawer.scrollLeft = 0;
          if (closeBtn) closeBtn.focus();
        });
      });
      drawerGuardTimer = setTimeout(() => { settledOpen = true; }, 320);
    }

    function close(restoreFocus) {
      if (!isOpen) return;
      const reduced = root.matchMedia && root.matchMedia("(prefers-reduced-motion: reduce)").matches;
      if (reduced || !sheet) {
        finishClose(restoreFocus !== false);
        return;
      }
      drawer.style.scrollBehavior = "smooth";
      drawer.scrollLeft = sheet.offsetWidth || 290;
      setTimeout(() => finishClose(restoreFocus !== false), 220);
    }

    if (openBtn) openBtn.addEventListener("click", () => open());
    if (closeBtn) closeBtn.addEventListener("click", () => close(true));
    if (backdrop) backdrop.addEventListener("click", () => close(true));
    drawer.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && isOpen) {
        e.preventDefault();
        close(true);
      }
    });

    if (sheet && typeof IntersectionObserver === "function") {
      const io = new IntersectionObserver((entries) => {
        if (!isOpen) return;
        entries.forEach((entry) => {
          if (entry.intersectionRatio >= 0.85) settledOpen = true;
          else if (settledOpen && entry.intersectionRatio < 0.05) finishClose(true);
        });
      }, { root: drawer, threshold: [0, 0.05, 0.85] });
      io.observe(sheet);
    }

    const supportsScrollTimeline = typeof CSS !== "undefined" && typeof CSS.supports === "function" && CSS.supports("animation-timeline: scroll()");
    if (!supportsScrollTimeline && sheet) {
      drawer.addEventListener("scroll", () => {
        if (!isOpen) return;
        const w = sheet.offsetWidth || 290;
        const alpha = Math.max(0, Math.min(1, 1 - (drawer.scrollLeft / w)));
        drawer.style.setProperty("--uh-drawer-backdrop", alpha.toFixed(3));
      }, { passive: true });
    }

    if (mql) {
      if (typeof mql.addEventListener === "function") mql.addEventListener("change", syncMount);
      else if (typeof mql.addListener === "function") mql.addListener(syncMount);
    }
    root.addEventListener("resize", syncMount, { passive: true });
    syncMount();

    return { open, close, syncMount, isOpen: () => isOpen };
  }

  /* --- 3. Custom Lists CRUD Modal --- */

  async function openListDialog(existingList, callbacks) {
    const dlg = document.getElementById("uh-list-dialog");
    if (!dlg) return;
    const isEdit = Boolean(existingList && existingList.id);
    const titleVal = isEdit ? String(existingList.title || "") : "";
    const repliesVal = isEdit ? String(existingList.replies_policy || "list") : "list";
    const exclusiveVal = isEdit ? Boolean(existingList.exclusive) : false;

    dlg.innerHTML =
      `<form id="uh-list-form" class="uh-dialog-form">` +
        `<div class="uh-dialog-head">` +
          `<h2 id="uh-list-dialog-title">${esc(t(isEdit ? "home.lists.edit_title" : "home.lists.create_title"))}</h2>` +
          `<button type="button" class="claire-dialog-close" data-list-close="1" aria-label="${esc(t("home.post.close"))}">${ic("close")}</button>` +
        `</div>` +
        `<div class="uh-dialog-field">` +
          `<label class="uh-dialog-label" for="uh-list-title-input">${esc(t("home.lists.title_label"))}</label>` +
          `<input id="uh-list-title-input" type="text" maxlength="100" required value="${esc(titleVal)}" placeholder="${esc(t("home.lists.title_placeholder"))}"/>` +
        `</div>` +
        `<div class="uh-dialog-field">` +
          `<label class="uh-dialog-label" for="uh-list-replies-select">${esc(t("home.lists.replies_label"))}</label>` +
          `<select id="uh-list-replies-select">` +
            `<option value="followed"${repliesVal === "followed" ? " selected" : ""}>${esc(t("home.lists.replies_followed"))}</option>` +
            `<option value="list"${repliesVal === "list" ? " selected" : ""}>${esc(t("home.lists.replies_list"))}</option>` +
            `<option value="none"${repliesVal === "none" ? " selected" : ""}>${esc(t("home.lists.replies_none"))}</option>` +
          `</select>` +
          `<p id="uh-list-replies-help" class="uh-list-replies-help">${esc(t(`home.lists.replies_help_${repliesVal}`))}</p>` +
        `</div>` +
        `<label class="uh-list-switch-row" for="uh-list-exclusive-input">` +
          `<span class="uh-list-switch-text"><span>${esc(t("home.lists.exclusive_label"))}</span><span class="uh-list-switch-desc">${esc(t("home.lists.exclusive_desc"))}</span></span>` +
          `<input id="uh-list-exclusive-input" type="checkbox" switch${exclusiveVal ? " checked" : ""}/>` +
        `</label>` +
        `<div class="uh-dialog-field">` +
          `<div class="uh-list-member-head"><label class="uh-dialog-label" for="uh-list-member-search">${esc(t("home.lists.members_label"))}</label><span id="uh-list-member-count" class="uh-list-member-count">${esc(t("home.lists.members_selected", { count: 0 }))}</span></div>` +
          `<input id="uh-list-member-search" type="search" autocomplete="off" placeholder="${esc(t("home.lists.members_search"))}"/>` +
          `<div id="uh-list-members-box" class="uh-list-members-box"><p class="uh-sb-empty">${esc(t("home.timeline.loading"))}</p></div>` +
        `</div>` +
        `<p id="uh-list-dialog-msg" class="claire-dialog-msg" role="status" aria-live="polite"></p>` +
        `<div class="uh-dialog-foot">` +
          (isEdit ? `<button type="button" id="uh-list-delete-btn" class="uh-btn danger" style="margin-inline-end:auto">${ic("trash")} <span>${esc(t("home.lists.delete"))}</span></button>` : "") +
          `<button type="button" class="uh-btn" data-list-close="1">${esc(t("home.post.cancel"))}</button>` +
          `<button type="submit" id="uh-list-save-btn" class="uh-btn pri">${esc(t(isEdit ? "home.lists.save" : "home.lists.create"))}</button>` +
        `</div>` +
      `</form>`;

    const close = () => { if (dlg.open) dlg.close(); };
    dlg.querySelectorAll("[data-list-close]").forEach((b) => b.addEventListener("click", close));
    if (dlg.dataset.backdropBound !== "1") {
      dlg.dataset.backdropBound = "1";
      dlg.addEventListener("click", (e) => {
        if (e.target !== dlg) return;
        const r = dlg.getBoundingClientRect();
        if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) close();
      });
    }

    if (!dlg.open && typeof dlg.showModal === "function") dlg.showModal();
    const titleInput = document.getElementById("uh-list-title-input");
    if (titleInput) titleInput.focus();

    // Load followed accounts (paginated within FOLLOWING_PAGE_MAX = 80) and existing list members (limit=0 returns all up to 500) in parallel.
    const initialMemberSet = new Set();
    const selectedSet = new Set();
    let followingItems = [];

    async function fetchAllAcceptedFollowing() {
      const collected = [];
      let maxId = "";
      for (let pageIdx = 0; pageIdx < 10; pageIdx += 1) {
        const qs = maxId ? `?state=accepted&limit=80&max_id=${encodeURIComponent(maxId)}` : "?state=accepted&limit=80";
        const res = await apiJson("GET", `/api/federation/following${qs}`);
        if (!res || !res.ok || !Array.isArray(res.data.items)) break;
        res.data.items.forEach((x) => { if (x && x.actor_iri) collected.push(x); });
        if (!res.data.next_max_id) break;
        maxId = String(res.data.next_max_id);
      }
      return collected;
    }

    const reqs = [fetchAllAcceptedFollowing()];
    if (isEdit) reqs.push(apiJson("GET", `/api/federation/lists/${encodeURIComponent(existingList.id)}/members?limit=0`));
    const [folItems, memRes] = await Promise.all(reqs);
    if (Array.isArray(folItems)) followingItems = folItems;
    if (memRes && memRes.ok && Array.isArray(memRes.data.items)) {
      memRes.data.items.forEach((m) => {
        if (m && m.actor_iri) {
          initialMemberSet.add(m.actor_iri);
          selectedSet.add(m.actor_iri);
          if (!followingItems.some((f) => f.actor_iri === m.actor_iri)) {
            followingItems.push(m);
          }
        }
      });
    }

    const box = document.getElementById("uh-list-members-box");
    const searchEl = document.getElementById("uh-list-member-search");
    const countEl = document.getElementById("uh-list-member-count");
    const repliesSel = document.getElementById("uh-list-replies-select");
    const repliesHelp = document.getElementById("uh-list-replies-help");
    if (repliesSel && repliesHelp) {
      repliesSel.addEventListener("change", () => {
        const key = `home.lists.replies_help_${repliesSel.value}`;
        repliesHelp.textContent = t(key);
      });
    }
    function syncMemberCount() {
      if (countEl) countEl.textContent = t("home.lists.members_selected", { count: selectedSet.size });
    }
    function paintMembers() {
      syncMemberCount();
      if (!box) return;
      const q = String((searchEl && searchEl.value) || "").trim().toLowerCase();
      const filtered = q
        ? followingItems.filter((item) => [item.display_name, item.handle, item.actor_iri].filter(Boolean).join(" ").toLowerCase().includes(q))
        : followingItems;
      if (!filtered.length) {
        box.innerHTML = `<p class="uh-sb-empty">${esc(t("home.lists.members_empty"))}</p>`;
        return;
      }
      box.innerHTML = filtered.map((item) => {
        const iri = String(item.actor_iri);
        const checked = selectedSet.has(iri) ? " checked" : "";
        const label = item.display_name || item.handle || iri;
        return `<label class="uh-list-member-opt">` +
          `<input type="checkbox" data-member-iri="${esc(iri)}"${checked}/>` +
          avatarMiniHtml(item.avatar_url, label, item.handle) +
          `<span class="uh-sb-label"><strong>${esc(label)}</strong>${item.handle ? ` <span class="uh-slim-handle">${esc(item.handle)}</span>` : ""}</span>` +
        `</label>`;
      }).join("");
    }
    paintMembers();
    if (searchEl) searchEl.addEventListener("input", paintMembers);
    if (box) {
      box.addEventListener("change", (e) => {
        const cb = e.target.closest("input[data-member-iri]");
        if (!cb) return;
        const iri = cb.getAttribute("data-member-iri");
        if (cb.checked) selectedSet.add(iri);
        else selectedSet.delete(iri);
        syncMemberCount();
      });
    }

    let confirmDelete = false;
    const delBtn = document.getElementById("uh-list-delete-btn");
    const msgEl = document.getElementById("uh-list-dialog-msg");
    if (delBtn && isEdit) {
      delBtn.addEventListener("click", async () => {
        if (!confirmDelete) {
          confirmDelete = true;
          if (msgEl) msgEl.textContent = t("home.lists.delete_confirm", { title: existingList.title || "" });
          delBtn.innerHTML = `${ic("trash")} <span>${esc(t("home.post.confirm"))}</span>`;
          return;
        }
        delBtn.disabled = true;
        const res = await apiJson("DELETE", `/api/federation/lists/${encodeURIComponent(existingList.id)}`);
        if (!res.ok) {
          delBtn.disabled = false;
          if (msgEl) msgEl.textContent = t("home.lists.error_request");
          return;
        }
        close();
        if (callbacks && typeof callbacks.onDeleted === "function") callbacks.onDeleted(String(existingList.id));
      });
    }

    const form = document.getElementById("uh-list-form");
    if (form) {
      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        const title = String((titleInput && titleInput.value) || "").trim();
        if (!title) {
          if (msgEl) msgEl.textContent = t("home.lists.error_title_required");
          if (titleInput) titleInput.focus();
          return;
        }
        const replies_policy = (document.getElementById("uh-list-replies-select") || {}).value || "list";
        const exclusive = Boolean((document.getElementById("uh-list-exclusive-input") || {}).checked);
        const saveBtn = document.getElementById("uh-list-save-btn");
        if (saveBtn) saveBtn.disabled = true;
        if (msgEl) msgEl.textContent = "";

        const res = isEdit
          ? await apiJson("PATCH", `/api/federation/lists/${encodeURIComponent(existingList.id)}`, { title, replies_policy, exclusive })
          : await apiJson("POST", "/api/federation/lists", { title, replies_policy, exclusive });

        if (!res.ok || !res.data || !res.data.list) {
          if (saveBtn) saveBtn.disabled = false;
          const err = res.data && res.data.error;
          if (msgEl) msgEl.textContent = (err === "max_lists_reached" || err === "list_limit_reached") ? t("home.lists.error_limit") : t("home.lists.error_request");
          return;
        }
        const savedList = res.data.list;
        const added = Array.from(selectedSet).filter((iri) => !initialMemberSet.has(iri));
        const removed = Array.from(initialMemberSet).filter((iri) => !selectedSet.has(iri));
        if (added.length) {
          const addRes = await apiJson("POST", `/api/federation/lists/${encodeURIComponent(savedList.id)}/members`, { actor_iris: added });
          if (addRes.ok && addRes.data && typeof addRes.data.member_count === "number") savedList.member_count = addRes.data.member_count;
        }
        if (removed.length) {
          const rmRes = await apiJson("DELETE", `/api/federation/lists/${encodeURIComponent(savedList.id)}/members`, { actor_iris: removed });
          if (rmRes.ok && rmRes.data && typeof rmRes.data.member_count === "number") savedList.member_count = rmRes.data.member_count;
        }
        close();
        if (callbacks && typeof callbacks.onSaved === "function") callbacks.onSaved(savedList, !isEdit);
      });
    }
  }

  /* --- 4. Report Dialog --- */

  function openReportDialog(target, objectIris, onDone) {
    const dlg = document.getElementById("uh-report-dialog");
    if (!dlg || !target) return;
    dlg.innerHTML =
      `<form id="uh-report-form" class="uh-dialog-form">` +
        `<div class="uh-dialog-head">` +
          `<h2 id="uh-report-dialog-title">${esc(t("home.menu.report_title"))}</h2>` +
          `<button type="button" class="claire-dialog-close" data-report-close="1" aria-label="${esc(t("home.post.close"))}">${ic("close")}</button>` +
        `</div>` +
        `<p class="claire-dialog-sub"><code>${esc(target)}</code></p>` +
        `<div class="uh-dialog-field">` +
          `<label class="uh-dialog-label" for="uh-report-content">${esc(t("home.menu.report_reason_label"))}</label>` +
          `<textarea id="uh-report-content" class="uh-dialog-textarea" rows="3" maxlength="1000" placeholder="${esc(t("home.menu.report_reason_placeholder"))}"></textarea>` +
        `</div>` +
        `<p id="uh-report-msg" class="claire-dialog-msg" role="status" aria-live="polite"></p>` +
        `<div class="uh-dialog-foot">` +
          `<button type="button" class="uh-btn" data-report-close="1">${esc(t("home.post.cancel"))}</button>` +
          `<button type="submit" id="uh-report-submit" class="uh-btn danger">${esc(t("home.menu.report_submit"))}</button>` +
        `</div>` +
      `</form>`;
    const close = () => { if (dlg.open) dlg.close(); };
    dlg.querySelectorAll("[data-report-close]").forEach((b) => b.addEventListener("click", close));
    if (!dlg.open && typeof dlg.showModal === "function") dlg.showModal();
    const form = document.getElementById("uh-report-form");
    if (form) {
      form.addEventListener("submit", async (e) => {
        e.preventDefault();
        const btn = document.getElementById("uh-report-submit");
        const msg = document.getElementById("uh-report-msg");
        const content = String((document.getElementById("uh-report-content") || {}).value || "").trim();
        if (btn) btn.disabled = true;
        const body = { target, object_iris: Array.isArray(objectIris) ? objectIris.filter((u) => /^https?:\/\//i.test(String(u || ""))) : [] };
        if (content) body.content = content;
        const res = await apiJson("POST", "/api/federation/reports", body);
        if (!res.ok) {
          if (btn) btn.disabled = false;
          if (msg) msg.textContent = (res.data && res.data.error) || t("home.connections.action_failed");
          return;
        }
        close();
        if (typeof onDone === "function") onDone();
      });
    }
  }

  /* --- 5. Post Overflow Popover Menu --- */

  function positionPopover(pop, anchor) {
    if (!pop || !anchor) return;
    const r = anchor.getBoundingClientRect();
    const vw = root.innerWidth || 1024;
    const vh = root.innerHeight || 768;
    const w = pop.offsetWidth || 240;
    const h = pop.offsetHeight || 220;
    let left = r.right - w;
    if (left < 8) left = Math.min(r.left, vw - w - 8);
    if (left < 8) left = 8;
    let top = r.bottom + 6;
    if (top + h > vh - 8 && r.top - h - 6 > 8) top = r.top - h - 6;
    pop.style.position = "fixed";
    pop.style.left = `${Math.round(left)}px`;
    pop.style.top = `${Math.round(top)}px`;
  }

  function closePostPopover() {
    const pop = document.getElementById("uh-post-popover");
    if (!pop) return;
    if (typeof pop.hidePopover === "function") {
      try { if (pop.matches(":popover-open")) pop.hidePopover(); } catch (_) {}
    } else {
      pop.style.display = "none";
    }
  }

  async function openPostPopover(anchorBtn, item, ctx) {
    const pop = document.getElementById("uh-post-popover");
    if (!pop || !item) return;
    const isOwner = Boolean(ctx && ctx.isOwner);
    const lists = Array.isArray(ctx && ctx.lists) ? ctx.lists : [];
    const author = item.author || {};
    const authorIri = String(author.iri || "");
    const authorHandle = String(author.handle || author.name || authorIri);
    const ownNote = item.note || null;
    const isOwn = Boolean(ownNote || (ctx && ctx.ownActorIri && authorIri && authorIri === ctx.ownActorIri) || (item._source === "own" && isOwner));
    const linkUrl = safeUrl(item.url || item.object_iri || "");
    const noteId = ownNote ? String(ownNote.id) : (item._source === "own" && item.kind === "note" ? String(item.id) : "");
    const pinned = Boolean((ownNote && (ownNote.pinned || ownNote.pinned_at != null)) || item.pinned || item.pinned_at != null);
    const vis = (ownNote && ownNote.visibility) || item.visibility || "public";
    const canPin = isOwner && isOwn && noteId && (vis === "public" || vis === "unlisted");

    let memberListIds = new Set();
    let listsChecked = false;
    let confirmAction = "";

    function renderPop() {
      const blocks = [];

      if (isOwner && !isOwn && authorIri) {
        const listBtns = lists.length
          ? lists.map((lst) => {
              const lid = String(lst.id);
              const inList = memberListIds.has(lid);
              return `<button type="button" class="uh-pop-item" role="menuitemcheckbox" aria-checked="${inList ? "true" : "false"}" data-pop-list="${esc(lid)}">${ic(inList ? "check" : "list")} <span class="uh-sb-label">${esc(lst.title)}</span></button>`;
            }).join("")
          : `<div class="uh-sb-empty">${esc(t("home.menu.no_lists"))}</div>`;
        blocks.push(
          `<div class="uh-pop-sec-title">${esc(t("home.menu.lists_heading"))}</div>` +
          listBtns +
          `<button type="button" class="uh-pop-item" role="menuitem" data-pop-act="create-list">${ic("plus")} <span>${esc(t("home.menu.create_list"))}</span></button>` +
          `<hr class="uh-pop-sep"/>`
        );
      }

      if (isOwner && isOwn && noteId) {
        if (canPin) {
          blocks.push(`<button type="button" class="uh-pop-item" role="menuitem" data-pop-act="pin">${ic("pin")} <span>${esc(t(pinned ? "home.menu.unpin" : "home.menu.pin"))}</span></button>`);
        }
        blocks.push(`<button type="button" class="uh-pop-item" role="menuitem" data-pop-act="edit">${ic("edit")} <span>${esc(t("home.menu.edit"))}</span></button>`);
        if (confirmAction === "delete") {
          blocks.push(
            `<div class="uh-pop-confirm"><span>${esc(t("home.menu.delete_confirm"))}</span>` +
            `<div class="uh-pop-confirm-actions">` +
              `<button type="button" class="uh-btn sm" data-pop-act="cancel-confirm">${esc(t("home.post.cancel"))}</button>` +
              `<button type="button" class="uh-btn sm danger" data-pop-act="delete-confirm">${esc(t("home.post.confirm"))}</button>` +
            `</div></div>`
          );
        } else {
          blocks.push(`<button type="button" class="uh-pop-item is-danger" role="menuitem" data-pop-act="delete">${ic("trash")} <span>${esc(t("home.menu.delete"))}</span></button>`);
        }
        blocks.push(`<hr class="uh-pop-sep"/>`);
      }

      if (isOwner && !isOwn && authorIri) {
        blocks.push(`<button type="button" class="uh-pop-item" role="menuitem" data-pop-act="view-author">${ic("user")} <span>${esc(t("home.menu.view_author"))}</span></button>`);
      }
      if (linkUrl) {
        blocks.push(`<button type="button" class="uh-pop-item" role="menuitem" data-pop-act="copy-link">${ic("copy")} <span>${esc(t("home.menu.copy_link"))}</span></button>`);
        blocks.push(`<a class="uh-pop-item" role="menuitem" href="${esc(linkUrl)}" target="_blank" rel="noopener noreferrer">${ic("external")} <span>${esc(t("home.menu.open_original"))}</span></a>`);
      }

      if (isOwner && !isOwn && authorIri) {
        blocks.push(`<hr class="uh-pop-sep"/>`);
        if (confirmAction === "block") {
          blocks.push(
            `<div class="uh-pop-confirm"><span>${esc(t("home.menu.block_confirm", { handle: authorHandle }))}</span>` +
            `<div class="uh-pop-confirm-actions">` +
              `<button type="button" class="uh-btn sm" data-pop-act="cancel-confirm">${esc(t("home.post.cancel"))}</button>` +
              `<button type="button" class="uh-btn sm danger" data-pop-act="block-confirm">${esc(t("home.post.confirm"))}</button>` +
            `</div></div>`
          );
        } else {
          blocks.push(`<button type="button" class="uh-pop-item is-danger" role="menuitem" data-pop-act="block">${ic("block")} <span>${esc(t("home.menu.block_actor", { handle: authorHandle }))}</span></button>`);
        }
        blocks.push(`<button type="button" class="uh-pop-item is-danger" role="menuitem" data-pop-act="report">${ic("flag")} <span>${esc(t("home.menu.report_actor", { handle: authorHandle }))}</span></button>`);
      }

      pop.innerHTML = blocks.join("");
      positionPopover(pop, anchorBtn);
    }

    renderPop();
    if (typeof pop.showPopover === "function") {
      try { if (!pop.matches(":popover-open")) pop.showPopover(); } catch (_) {}
    } else {
      pop.style.display = "block";
    }
    positionPopover(pop, anchorBtn);

    if (isOwner && !isOwn && authorIri && lists.length && !listsChecked) {
      listsChecked = true;
      apiJson("GET", `/api/federation/lists?member=${encodeURIComponent(authorIri)}`).then((res) => {
        if (res.ok && res.data && Array.isArray(res.data.lists)) {
          memberListIds = new Set(res.data.lists.map((l) => String(l.id)));
          renderPop();
        }
      }).catch(() => {});
    }

    pop.onclick = async (e) => {
      const listBtn = e.target.closest("[data-pop-list]");
      if (listBtn && authorIri) {
        const lid = listBtn.getAttribute("data-pop-list");
        const lst = lists.find((l) => String(l.id) === lid);
        const inList = memberListIds.has(lid);
        const method = inList ? "DELETE" : "POST";
        const res = await apiJson(method, `/api/federation/lists/${encodeURIComponent(lid)}/members`, { actor_iris: [authorIri] });
        if (!res.ok) {
          const err = res.data && res.data.error;
          if (ctx && ctx.toast) ctx.toast(err === "actor_not_followed" ? t("home.lists.error_not_followed") : t("home.lists.error_request"));
          return;
        }
        if (inList) memberListIds.delete(lid);
        else memberListIds.add(lid);
        renderPop();
        if (ctx && ctx.toast) ctx.toast(t(inList ? "home.menu.removed_from_list" : "home.menu.added_to_list", { title: (lst && lst.title) || "" }));
        if (ctx && ctx.onListsChanged) ctx.onListsChanged();
        return;
      }

      const actEl = e.target.closest("[data-pop-act]");
      if (!actEl) return;
      const act = actEl.getAttribute("data-pop-act");
      if (act === "cancel-confirm") { confirmAction = ""; renderPop(); return; }
      if (act === "create-list") {
        closePostPopover();
        if (ctx && ctx.onNewList) ctx.onNewList();
        return;
      }
      if (act === "pin" && noteId) {
        closePostPopover();
        const res = await apiJson(pinned ? "DELETE" : "POST", `/api/federation/notes/${encodeURIComponent(noteId)}/pin`);
        if (res.ok) {
          if (ctx && ctx.toast) ctx.toast(t(pinned ? "home.menu.unpinned_done" : "home.menu.pinned_done"));
          if (ctx && ctx.onMutated) ctx.onMutated();
        } else if (ctx && ctx.toast) {
          ctx.toast(t("home.connections.action_failed"));
        }
        return;
      }
      if (act === "edit" && noteId) {
        closePostPopover();
        if (ctx && ctx.onEdit) ctx.onEdit(item);
        return;
      }
      if (act === "delete") { confirmAction = "delete"; renderPop(); return; }
      if (act === "delete-confirm" && noteId) {
        closePostPopover();
        const res = await apiJson("DELETE", `/api/federation/notes/${encodeURIComponent(noteId)}`);
        if (res.ok) {
          if (ctx && ctx.toast) ctx.toast(t("home.menu.deleted_done"));
          if (ctx && ctx.onMutated) ctx.onMutated();
        } else if (ctx && ctx.toast) {
          ctx.toast(t("home.connections.action_failed"));
        }
        return;
      }
      if (act === "view-author" && authorIri) {
        closePostPopover();
        if (ctx && ctx.onViewAuthor) ctx.onViewAuthor(authorIri, author.name || author.handle || authorIri);
        return;
      }
      if (act === "copy-link" && linkUrl) {
        closePostPopover();
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(linkUrl).catch(() => {});
        }
        if (ctx && ctx.toast) ctx.toast(t("home.timeline.link_copied"));
        return;
      }
      if (act === "block") { confirmAction = "block"; renderPop(); return; }
      if (act === "block-confirm" && authorIri) {
        closePostPopover();
        const res = await apiJson("POST", "/api/account/federation/blocks", { target: authorIri });
        if (res.ok) {
          if (ctx && ctx.toast) ctx.toast(t("home.menu.blocked_done"));
          if (ctx && ctx.onMutated) ctx.onMutated();
        } else if (ctx && ctx.toast) {
          ctx.toast(t("home.connections.action_failed"));
        }
        return;
      }
      if (act === "report" && authorIri) {
        closePostPopover();
        const objIris = item.object_iri ? [item.object_iri] : (linkUrl ? [linkUrl] : []);
        openReportDialog(authorIri, objIris, () => {
          if (ctx && ctx.toast) ctx.toast(t("home.menu.report_done"));
        });
      }
    };
  }

  /* --- 6. Full Note Composer Modal Bridge (Lazy Owner-Only Mount) --- */

  function ensureComposeDialog() {
    let dlg = document.getElementById("panel-note-compose");
    if (dlg) return dlg;
    dlg = document.createElement("dialog");
    dlg.id = "panel-note-compose";
    dlg.className = "uh-dialog uh-compose-dialog";
    dlg.setAttribute("closedby", "any");
    dlg.setAttribute("aria-labelledby", "panel-note-compose-title");
    dlg.hidden = true;
    dlg.innerHTML =
      `<form id="form-note-compose" class="synd-inline-compose-form">` +
        `<div class="synd-dialog-head">` +
          `<h2 id="panel-note-compose-title">${esc(t("synd.compose.title.new"))}</h2>` +
          `<button type="button" data-close-compose="1" class="tt-btn" aria-label="${esc(t("common.action.cancel"))}">${ic("close")}</button>` +
        `</div>` +
        `<p id="note-compose-context" class="synd-note" hidden></p>` +
        `<div class="uh-compose-grid-2">` +
          `<div id="note-compose-visibility-wrap">` +
            `<label for="note-compose-visibility">${esc(t("synd.compose.visibility_label"))}</label>` +
            `<select id="note-compose-visibility" class="tt-search">` +
              `<option value="public">${esc(t("synd.compose.visibility.public"))}</option>` +
              `<option value="unlisted">${esc(t("synd.compose.visibility.unlisted"))}</option>` +
              `<option value="followers">${esc(t("synd.compose.visibility.followers"))}</option>` +
              `<option value="direct">${esc(t("synd.compose.visibility.direct"))}</option>` +
              `<option value="kb">${esc(t("synd.compose.visibility.kb"))}</option>` +
            `</select>` +
            `<p id="note-compose-ceiling-hint" class="synd-note synd-compose-ceiling-hint" hidden></p>` +
          `</div>` +
          `<div id="note-compose-quote-policy-wrap">` +
            `<label for="note-compose-quote-policy">${esc(t("synd.quote.policy_label"))}</label>` +
            `<select id="note-compose-quote-policy" class="tt-search">` +
              `<option value="public">${esc(t("synd.quote.policy.public"))}</option>` +
              `<option value="followers">${esc(t("synd.quote.policy.followers"))}</option>` +
              `<option value="manual">${esc(t("synd.quote.policy.manual"))}</option>` +
              `<option value="nobody">${esc(t("synd.quote.policy.nobody"))}</option>` +
            `</select>` +
          `</div>` +
        `</div>` +
        `<p id="note-compose-audience-note" class="uh-audience-hint">${esc(t("synd.compose.note.public"))}</p>` +
        `<div id="note-compose-direct-wrap" hidden><div id="note-compose-direct-mentions"></div></div>` +
        `<div id="note-compose-kb-wrap" hidden>` +
          `<label for="note-compose-kb">${esc(t("synd.compose.kb_target_label"))}</label>` +
          `<select id="note-compose-kb" class="tt-search"></select>` +
          `<div id="note-compose-kb-meta" class="synd-compose-kb-meta"></div>` +
        `</div>` +
        `<div id="note-compose-mentions"></div>` +
        `<div class="uh-compose-grid-2">` +
          `<div>` +
            `<label for="note-compose-summary">${esc(t("synd.compose.summary_label"))}</label>` +
            `<input id="note-compose-summary" type="text" class="tt-search" maxlength="500" autocomplete="off" placeholder="${esc(t("synd.compose.summary_placeholder"))}"/>` +
          `</div>` +
          `<div>` +
            `<label for="note-compose-language">${esc(t("synd.compose.language_label"))}</label>` +
            `<input id="note-compose-language" type="text" class="tt-search" maxlength="35" autocomplete="off" spellcheck="false" placeholder="${esc(t("synd.compose.language_placeholder"))}"/>` +
          `</div>` +
        `</div>` +
        `<div>` +
          `<label for="note-compose-text">${esc(t("synd.compose.text_label"))}</label>` +
          `<textarea id="note-compose-text" class="synd-compose-text" rows="5" required placeholder="${esc(t("synd.compose.text_placeholder"))}"></textarea>` +
          `<div id="note-compose-count" class="synd-note" aria-live="polite"></div>` +
        `</div>` +
        `<div id="note-compose-msg" class="synd-note" role="status"></div>` +
        `<div class="synd-dialog-foot">` +
          `<button type="button" data-close-compose="1" class="tt-btn">${esc(t("common.action.cancel"))}</button>` +
          `<button type="submit" id="btn-note-compose" class="tt-btn tt-btn-pri">${esc(t("synd.compose.submit"))}</button>` +
        `</div>` +
      `</form>`;
    document.body.appendChild(dlg);
    return dlg;
  }

  function openComposeModal(options, hooks) {
    if (!root.ClaireSyndicationCompose || !root.ClaireSyndicationCompose.available) return false;
    ensureComposeDialog();
    root.ClaireSyndicationCompose.init(hooks || {});
    return root.ClaireSyndicationCompose.open(options || { mode: "new" });
  }

  /* --- 7. Inline Fediverse Lookup Panel (Column 3) --- */

  function renderLookupPanel(el, target, data, callbacks) {
    if (!el || !data) return;
    const isActor = data.kind === "actor";
    const head =
      `<div class="uh-lookup-head">` +
        `<h2 data-uh-lookup-title="1" tabindex="-1">${ic("search")} <span>${esc(t("home.lookup.title"))}</span></h2>` +
        `<button type="button" class="uh-btn sm" data-uh-lookup-close="1">${ic("close")} <span>${esc(t("home.lookup.back"))}</span></button>` +
      `</div>`;

    if (isActor) {
      const actor = data.actor || {};
      const name = actor.name || actor.handle || actor.iri || target;
      const handle = actor.handle || "";
      const following = data.following || null;
      const isSelf = Boolean(data.self);
      const avatarSrc = safeUrl(actor.icon);
      const ava = avatarSrc
        ? `<div class="uh-avatar has-img"><img src="${esc(avatarSrc)}" alt=""/></div>`
        : `<div class="uh-avatar">${esc(initialOf(name, handle))}</div>`;
      const counts = [];
      if (typeof actor.posts === "number") counts.push(t("home.lookup.posts_count", { count: actor.posts }));
      if (typeof actor.followers === "number") counts.push(t("home.lookup.followers_count", { count: actor.followers }));
      if (typeof actor.following === "number") counts.push(t("home.lookup.following_count", { count: actor.following }));
      const fieldsHtml = Array.isArray(actor.fields) && actor.fields.length
        ? `<dl class="uh-profile-fields" style="margin:0">${actor.fields.map((f) => {
            const u = safeUrl(f.url);
            const val = u ? `<a href="${esc(u)}" target="_blank" rel="noopener noreferrer">${esc(f.value || u)}</a>` : esc(f.value || "");
            return `<div class="uh-pf-row"><dt class="uh-pf-name">${esc(f.name || "")}</dt><dd class="uh-pf-val">${val}</dd></div>`;
          }).join("")}</dl>`
        : "";

      let followBtn = "";
      if (!isSelf && actor.iri) {
        if (following && following.id) {
          const lbl = following.state === "pending" ? t("home.lookup.pending") : t("home.lookup.unfollow");
          followBtn = `<button type="button" class="uh-btn sm" data-uh-lookup-unfollow="${esc(following.id)}">${esc(lbl)}</button>`;
        } else {
          followBtn = `<button type="button" class="uh-btn sm ap" data-uh-lookup-follow="${esc(actor.iri || actor.handle)}">${ic("user-plus")} <span>${esc(t("home.lookup.follow"))}</span></button>`;
        }
      }
      const remoteUrl = safeUrl(actor.url || actor.iri);

      el.innerHTML =
        `<section class="uh-lookup-card" aria-label="${esc(t("home.lookup.title"))}">` +
          head +
          `<div class="uh-lookup-body">` +
            `<div class="uh-identity">${ava}<div class="uh-id-main">` +
              `<div class="uh-name-row"><strong>${esc(name)}</strong>${actor.locked ? `<span class="uh-chip">${ic("lock")} ${esc(t("home.lookup.locked"))}</span>` : ""}</div>` +
              (handle ? `<div class="uh-handle-row"><code class="uh-handle-code">${esc(handle)}</code></div>` : "") +
              (counts.length ? `<div class="uh-handle-row">${esc(counts.join(" · "))}</div>` : "") +
            `</div></div>` +
            (actor.summary ? `<p class="uh-bio">${esc(actor.summary)}</p>` : "") +
            fieldsHtml +
            `<div class="uh-row-actions">` +
              followBtn +
              (!isSelf && actor.iri ? `<button type="button" class="uh-btn sm" data-uh-lookup-posts="${esc(actor.iri)}" data-uh-lookup-name="${esc(name)}">${ic("list")} <span>${esc(t("home.lookup.view_timeline"))}</span></button>` : "") +
              (remoteUrl ? `<a class="uh-btn sm" href="${esc(remoteUrl)}" target="_blank" rel="noopener noreferrer">${ic("external")} <span>${esc(t("home.lookup.open_remote"))}</span></a>` : "") +
              (!isSelf && actor.iri ? `<button type="button" class="uh-btn sm danger" data-uh-lookup-block="${esc(actor.iri)}">${ic("block")} <span>${esc(t("home.lookup.block"))}</span></button>` : "") +
              (!isSelf && actor.iri ? `<button type="button" class="uh-btn sm danger" data-uh-lookup-report="${esc(actor.iri)}">${ic("flag")} <span>${esc(t("home.lookup.report"))}</span></button>` : "") +
            `</div>` +
            `<p id="uh-lookup-msg" class="claire-dialog-msg" role="status" aria-live="polite"></p>` +
          `</div>` +
        `</section>`;
    } else {
      const author = data.author || {};
      const authorName = author.name || author.handle || author.iri || "";
      const linkUrl = safeUrl(data.url || data.object_iri);
      el.innerHTML =
        `<section class="uh-lookup-card" aria-label="${esc(t("home.lookup.title"))}">` +
          head +
          `<div class="uh-lookup-body">` +
            `<div class="uh-name-row"><strong>${esc(authorName)}</strong>${author.handle ? `<code class="uh-handle-code">${esc(author.handle)}</code>` : ""}</div>` +
            (data.summary ? `<div class="uh-cw-box"><span>${esc(data.summary)}</span></div>` : "") +
            (data.name ? `<h3 style="margin:0;font-size:0.9375rem">${esc(data.name)}</h3>` : "") +
            (data.text ? `<p class="uh-bio">${esc(data.text)}</p>` : "") +
            `<div class="uh-row-actions">` +
              (data.item_id ? `<button type="button" class="uh-btn sm pri" data-uh-lookup-open-thread="${esc(data.item_id)}">${ic("comment")} <span>${esc(t("home.thread.title"))}</span></button>` : "") +
              (linkUrl ? `<a class="uh-btn sm" href="${esc(linkUrl)}" target="_blank" rel="noopener noreferrer">${ic("external")} <span>${esc(t("home.lookup.open_post"))}</span></a>` : "") +
            `</div>` +
          `</div>` +
        `</section>`;
    }

    el.onclick = async (e) => {
      if (e.target.closest("[data-uh-lookup-close]")) {
        if (callbacks && callbacks.onClose) callbacks.onClose();
        return;
      }
      const msgEl = document.getElementById("uh-lookup-msg");
      const folBtn = e.target.closest("[data-uh-lookup-follow]");
      if (folBtn) {
        const tgt = folBtn.getAttribute("data-uh-lookup-follow");
        folBtn.disabled = true;
        const res = await apiJson("POST", "/api/federation/following", { target: tgt });
        if (res.ok && res.data && res.data.following) {
          data.following = { id: String(res.data.following.id), state: res.data.following.state || "pending" };
          renderLookupPanel(el, target, data, callbacks);
          if (callbacks && callbacks.onFollowChanged) callbacks.onFollowChanged();
        } else {
          folBtn.disabled = false;
          if (msgEl) msgEl.textContent = (res.data && res.data.error) || t("home.connections.action_failed");
        }
        return;
      }
      const unfolBtn = e.target.closest("[data-uh-lookup-unfollow]");
      if (unfolBtn) {
        const fid = unfolBtn.getAttribute("data-uh-lookup-unfollow");
        unfolBtn.disabled = true;
        const res = await apiJson("DELETE", `/api/federation/following/${encodeURIComponent(fid)}`);
        if (res.ok) {
          data.following = null;
          renderLookupPanel(el, target, data, callbacks);
          if (callbacks && callbacks.onFollowChanged) callbacks.onFollowChanged();
        } else {
          unfolBtn.disabled = false;
          if (msgEl) msgEl.textContent = t("home.connections.action_failed");
        }
        return;
      }
      const postsBtn = e.target.closest("[data-uh-lookup-posts]");
      if (postsBtn) {
        const iri = postsBtn.getAttribute("data-uh-lookup-posts");
        const name = postsBtn.getAttribute("data-uh-lookup-name") || iri;
        if (callbacks && callbacks.onViewAuthor) callbacks.onViewAuthor(iri, name);
        return;
      }
      const blockBtn = e.target.closest("[data-uh-lookup-block]");
      if (blockBtn) {
        if (blockBtn.getAttribute("data-confirmed") !== "1") {
          blockBtn.setAttribute("data-confirmed", "1");
          blockBtn.innerHTML = `${ic("block")} <span>${esc(t("home.lookup.block_confirm"))}</span>`;
          return;
        }
        const iri = blockBtn.getAttribute("data-uh-lookup-block");
        blockBtn.disabled = true;
        const res = await apiJson("POST", "/api/account/federation/blocks", { target: iri });
        if (res.ok) {
          blockBtn.removeAttribute("data-confirmed");
          blockBtn.innerHTML = `${ic("block")} <span>${esc(t("home.lookup.blocked_btn"))}</span>`;
          if (msgEl) msgEl.textContent = t("home.menu.blocked_done");
          if (callbacks && callbacks.onFollowChanged) callbacks.onFollowChanged();
        } else {
          blockBtn.disabled = false;
          blockBtn.removeAttribute("data-confirmed");
          blockBtn.innerHTML = `${ic("block")} <span>${esc(t("home.lookup.block"))}</span>`;
          if (msgEl) msgEl.textContent = t("home.connections.action_failed");
        }
        return;
      }
      const reportBtn = e.target.closest("[data-uh-lookup-report]");
      if (reportBtn) {
        const iri = reportBtn.getAttribute("data-uh-lookup-report");
        openReportDialog(iri, [], () => {
          if (msgEl) msgEl.textContent = t("home.menu.report_done");
        });
        return;
      }
      const threadBtn = e.target.closest("[data-uh-lookup-open-thread]");
      if (threadBtn) {
        const itemId = threadBtn.getAttribute("data-uh-lookup-open-thread");
        if (callbacks && callbacks.onOpenFedThread) callbacks.onOpenFedThread(itemId);
      }
    };
  }

  root.ClaireUserHomeSidebar = {
    renderSidebar,
    openRailFlyout,
    closeRailFlyout,
    createDrawerController,
    readRailPref,
    writeRailPref,
    isEffectiveRail,
    syncRailState,
    openListDialog,
    openReportDialog,
    openPostPopover,
    closePostPopover,
    openComposeModal,
    renderLookupPanel
  };
})(window);

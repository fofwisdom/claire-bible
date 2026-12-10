/* Claire Bible — stage bar and federation client view of /syndication (FEDERATION_REMOTE_READING_DESIGN.md Sections 1.3, 4.4, 5.3, and 8, unit FP4-5).
 *
 * Rules of this file:
 * - The client and the knowledge base are two views of this page. The stage bar selects the view: stage 1 is the client, stages 2 and 3 are the knowledge base (syndication_live.js).
 * - The timeline list has plain text only. The body of a post is a sandbox iframe from the render URL that the server gives (the usercontent origin). This file never puts remote HTML into the page.
 * - Each text of this view is a catalog key (ClaireI18n). Each value from the server goes through esc().
 * - Live update is periodic polling while the tab is visible, and once when the tab becomes visible again (RD18).
 */
(function () {
  "use strict";

  // Line icon as inline SVG (static/js/icons.js).
  const ic = (name) => (window.ClaireIcons ? window.ClaireIcons.svg(name) : "");
  const hasApiProvider = () => (bridge && typeof bridge.isApiProviderAvailable === "function") ? bridge.isApiProviderAvailable() : (!(window.ClaireIngestDialogs && typeof window.ClaireIngestDialogs.isApiProviderAvailable === "function") || window.ClaireIngestDialogs.isApiProviderAvailable());
  const ingestDisabledAttr = () => (hasApiProvider() ? "" : ` disabled aria-disabled="true" data-api-disabled="1" title="${esc(tr("nav.ingest_disabled_no_api"))}"`);

  const bridge = window.ClaireSyndication;
  // Feed view (syndication_feeds.js, FP4-F3). While Feeds.active, the list pane and the reader pane show feed items.
  const Feeds = window.ClaireSyndicationFeeds;
  const Mediation = window.ClaireSyndicationMediation;
  // Compose controls (syndication_compose.js, FP4-9): reply, new note, edit, delete, favourite, and boost.
  const Compose = window.ClaireSyndicationCompose;
  const cfg = window.__CLAIRE_CONFIG || {};
  const I18n = window.ClaireI18n;
  if (!bridge || !I18n) return;
  const tr = (key, params) => I18n.t(key, params);
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const $ = (id) => document.getElementById(id);

  const IS_OWNER = cfg.authScope === "owner";
  const STAGES = ["collect", "ingest", "mediate"];
  const STREAMS = [
    { key: "home", icon: ic("home"), label: "synd.client.stream.home", filter: "" },
    { key: "unread", icon: ic("dot"), label: "synd.client.stream.unread", filter: "unread=1" },
    { key: "mentions", icon: "＠", label: "synd.client.stream.mentions", filter: "mention=1" },
    { key: "starred", icon: "★", label: "synd.client.stream.starred", filter: "starred=1" }
  ];
  const POLL_MS = 30000;
  const PAGE = 40;

  const C = {
    stage: "ingest",
    stream: "home",
    items: [],
    nextMaxId: null,
    counts: null,
    loaded: false,
    loading: false,
    error: "",
    selectedId: null,
    detail: null,
    openWarnings: new Set(),
    openMedia: new Set(),
    pollResultsOpen: new Set(),
    pollBusy: new Set(),
    pollErrors: new Map(),
    pollDraftChoices: new Map(),
    threadFetchId: null,
    following: null,
    blocks: null,
    // The followed actor whose posts the list shows (stream "actor"), with the posts of the fill after the follow (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.13 rule 6).
    actorView: null,
    // The Fediverse lookup that runs now (FEDERATION.md Section 30): the target, or null.
    lookupTarget: null,
    lookupError: "",
    actor: null,
    publishedLoaded: false,
    ingestItemId: null,
    seq: 0
  };

  I18n.applyDom(document);

  async function api(method, path, body) {
    const init = { method, headers: { Accept: "application/json" }, credentials: "same-origin" };
    if (body !== undefined) {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body);
    }
    const resp = await fetch(path, init);
    const data = await resp.json().catch(() => ({}));
    return { ok: resp.ok, status: resp.status, data };
  }

  function errorText(result) {
    return String((result.data && (result.data.detail || result.data.error)) || `HTTP ${result.status}`);
  }

  function timeAgo(seconds) {
    if (!seconds) return "";
    return window.ClaireTime.relative(seconds);
  }

  function authorName(actor) {
    if (!actor) return "";
    return actor.name || actor.handle || actor.iri || "";
  }

  // --- Stage bar -----------------------------------------------------------

  function setStage(stage, options) {
    let wantPublished = Boolean(options && options.published);
    if (stage === "publish") {
      stage = "ingest";
      wantPublished = true;
    }
    if (!STAGES.includes(stage)) stage = "ingest";
    // A change of the stage closes the publish view (PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV1).
    if (stage !== C.stage && bridge.state.publishView) bridge.closePublishView({ replace: true });
    C.stage = stage;
    document.body.setAttribute("data-stage", stage);
    const client = stage === "collect";
    const mediate = stage === "mediate";
    $("panel-client").hidden = !client;
    $("panel-kb").hidden = client || mediate;
    if ($("panel-mediate")) $("panel-mediate").hidden = !mediate;
    document.querySelectorAll("[data-stage-btn]").forEach((btn) => {
      const on = btn.getAttribute("data-stage-btn") === stage;
      btn.classList.toggle("is-active", on);
      if (on) btn.setAttribute("aria-current", "page"); else btn.removeAttribute("aria-current");
    });
    if (!(options && options.keepUrl)) {
      const url = new URL(window.location.href);
      url.searchParams.set("stage", stage);
      window.history.replaceState(null, "", url);
    }
    if (stage === "ingest" && wantPublished) {
      if (typeof bridge.selectPublishedStream === "function") bridge.selectPublishedStream();
      else bridge.setPublishFilter("published");
      loadPublished();
    } else if (stage === "ingest" && bridge.state.pubFilter !== "all") {
      if (typeof bridge.selectAllStream === "function") bridge.selectAllStream();
      else bridge.setPublishFilter("all");
    }
    if (client) {
      renderClient();
      if (Feeds) Feeds.open();
      if (!C.loaded) loadTimeline(true);
      if (C.following === null) loadFollowing();
    }
    if (mediate && Mediation) Mediation.open();
    renderStageBar();
  }

  function renderStageBar() {
    const bar = $("stagebar");
    if (!bar) return;
    bar.hidden = !IS_OWNER;
    if (!IS_OWNER) return;
    const set = (id, parts) => { const el = $(id); if (el) el.textContent = parts.filter(Boolean).join(" · "); };
    const counts = C.counts;
    set("stage-collect-counts", [counts ? tr("home.flow.unread", { count: counts.unread }) : "", counts ? tr("synd.stage.mentions", { count: counts.unread_mentions }) : ""]);
    const theme = bridge.curTheme();
    const docs = (theme && theme.documents) || [];
    const pubCount = (C.publishedLoaded && theme && theme.loaded) ? docs.filter((d) => bridge.state.publishedKeys.has(`${theme.id}:${d.id}`)).length : (counts ? counts.published : null);
    set("stage-ingest-counts", [theme && theme.loaded ? tr("home.flow.documents", { count: docs.length }) : "", pubCount != null ? tr("synd.stage.published", { count: pubCount }) : "", counts && counts.ingested ? tr("synd.stage.from_posts", { count: counts.ingested }) : ""]);
    if (Feeds) Feeds.decorateStageBar();
  }

  // The published documents of the account, as "themeId:documentId" keys for the list of stage 3 and the badges of stage 2.
  async function loadPublished() {
    if (!IS_OWNER) { C.publishedLoaded = true; bridge.state.publishedLoaded = true; return; }
    const keys = new Set();
    // The counters of each published document (FP4-8), as a text for the knowledge base view.
    const reactions = {};
    // The object number and the quote policy of each published document (FP4-9Q).
    const objects = {};
    let maxId = null;
    for (let page = 0; page < 10; page++) {
      const result = await api("GET", `/api/federation/objects?limit=80${maxId ? `&max_id=${encodeURIComponent(maxId)}` : ""}`);
      if (!result.ok || !Array.isArray(result.data.items)) break;
      result.data.items.forEach((item) => {
        keys.add(`${item.kb_id}:${item.document_id}`);
        const base = `${tr("synd.kb.reactions", { likes: item.likes || 0, boosts: item.announces || 0 })} · ${tr("synd.quote.count", { count: item.quotes || 0 })}`;
        if (Array.isArray(item.renditions) && item.renditions.length) {
          const rendLabels = item.renditions.map((r) => {
            const label = tr(`rendition.template.${r.template}.label`);
            return Number(r.score) > 0 ? tr("synd.kb.rendition_plus", { label, score: Number(r.score) }) : label;
          }).join(", ");
          const opinions = tr("synd.kb.opinions_count", { count: Number(item.opinions) || 0 });
          const renditions = tr("synd.kb.renditions", { list: rendLabels });
          reactions[`${item.kb_id}:${item.document_id}`] = `${base} · ${opinions} · ${renditions}`;
        } else {
          // Keep fallback formatting for mocks that send only plus_ones without renditions.
          const marked = (Array.isArray(item.plus_ones) ? item.plus_ones : []).filter((r) => Number(r.score) > 0);
          const plus = marked.length ? tr("synd.kb.plus_ones", { list: marked.map((r) => `${tr(`rendition.template.${r.template}.label`)} ${Number(r.score)}`).join(", ") }) : tr("synd.kb.plus_ones", { list: "0" });
          const opinions = item.opinions != null ? ` · ${tr("synd.kb.opinions_count", { count: Number(item.opinions) || 0 })}` : "";
          reactions[`${item.kb_id}:${item.document_id}`] = `${base}${opinions} · ${plus}`;
        }
        objects[`${item.kb_id}:${item.document_id}`] = { id: item.id };
      });
      maxId = result.data.next_max_id;
      if (!maxId) break;
    }
    bridge.state.publishedKeys = keys;
    C.publishedObjects = objects;
    C.publishedLoaded = true;
    bridge.state.publishedLoaded = true;
    bridge.state.reactionLabels = reactions;
    bridge.setPublishFilter(bridge.state.pubFilter);
  }

  // --- Timeline ------------------------------------------------------------

  function streamOf(key) {
    return STREAMS.find((s) => s.key === key) || STREAMS[0];
  }

  async function loadTimeline(reset) {
    if (!IS_OWNER) return;
    const seq = ++C.seq;
    C.loading = true;
    if (reset) { C.items = []; C.nextMaxId = null; }
    renderList();
    const filter = C.stream === "actor" && C.actorView ? `author=${encodeURIComponent(C.actorView.iri)}` : streamOf(C.stream).filter;
    const cursor = !reset && C.nextMaxId ? `&max_id=${encodeURIComponent(C.nextMaxId)}` : "";
    const result = await api("GET", `/api/federation/timeline?limit=${PAGE}${filter ? `&${filter}` : ""}${cursor}`);
    if (seq !== C.seq) return;
    C.loading = false;
    C.loaded = true;
    if (!result.ok) {
      C.error = errorText(result);
    } else {
      C.error = "";
      C.items = reset ? result.data.items : C.items.concat(result.data.items);
      C.nextMaxId = result.data.next_max_id;
      C.counts = result.data.counts;
    }
    renderClient();
    renderStageBar();
  }

  // New items come first. A poll reads the first page and puts the items that the list does not have before the others.
  async function pollTimeline() {
    if (!IS_OWNER || document.hidden || C.loading || C.stream === "actor") return;
    const filter = streamOf(C.stream).filter;
    const seq = C.seq;
    const result = await api("GET", `/api/federation/timeline?limit=${PAGE}${filter ? `&${filter}` : ""}`);
    if (seq !== C.seq || !result.ok) return;
    C.counts = result.data.counts;
    // The quote requests of remote actors (FP4-9Q) come with the same poll.
    if (Compose) Compose.loadQuotes();
    if (C.stage === "collect" && C.loaded) {
      const known = new Set(C.items.map((item) => item.id));
      const fresh = result.data.items.filter((item) => !known.has(item.id));
      if (fresh.length) C.items = fresh.concat(C.items);
      renderClient();
    }
    renderStageBar();
  }

  function renderStreams() {
    const el = $("client-streams");
    if (!el) return;
    const counts = C.counts || {};
    const badge = { home: counts.total, unread: counts.unread, mentions: counts.unread_mentions, starred: counts.starred };
    el.innerHTML = STREAMS.map((s) => {
      const n = badge[s.key];
      const fresh = (s.key === "unread" || s.key === "mentions") && n > 0;
      return `<button type="button" class="tt-tree-item ${C.stream === s.key && !(Feeds && Feeds.active) ? "active" : ""}" data-client-stream="${s.key}"><span>${s.icon} ${esc(tr(s.label))}</span><span class="tt-count-pill ${fresh ? "fresh" : ""}">${n ? esc(n) : ""}</span></button>`;
    }).join("") + (counts.private_messages ? `<p class="synd-note" id="client-private-note">${esc(tr("synd.client.private_messages", { count: counts.private_messages }))}</p>` : "");
    const title = $("client-stream-title");
    if (title && !(Feeds && Feeds.active)) title.textContent = C.stream === "actor" && C.actorView ? tr("synd.client.stream.actor", { name: C.actorView.name }) : tr(streamOf(C.stream).label);
  }

  function itemBadges(item) {
    const badges = [];
    if (item.mention) badges.push(`<span class="tt-link-dot cl-inbox">${esc(tr("synd.client.badge.mention"))}</span>`);
    if (item.quote) badges.push(`<span class="tt-link-dot unlinked">${ic("quote")} ${esc(tr("synd.quote.badge"))}</span>`);
    if (item.in_reply_to) badges.push(`<span class="tt-link-dot unlinked">↩ ${esc(tr("synd.client.badge.reply"))}</span>`);
    if (item.filled) badges.push(`<span class="tt-link-dot unlinked synd-badge-filled">${esc(tr("synd.client.badge.filled"))}</span>`);
    if (item.linked) badges.push(`<span class="tt-link-dot linked">${ic("book")} ${esc(tr("synd.client.badge.ingested"))}</span>`);
    if (item.poll) badges.push(`<span class="tt-link-dot unlinked" data-poll-badge>${ic("chart")} ${esc(tr("synd.poll.badge"))}</span>`);
    if (item.attachments) badges.push(`<span class="tt-link-dot unlinked">${ic("paperclip")} ${esc(item.attachments)}</span>`);
    return badges.join("");
  }

  // The summary of a post is its content warning, except for an Article: there it is the abstract (PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV4).
  function warningText(post) {
    return post && post.type !== "Article" ? post.summary || "" : "";
  }

  // The mentions at the start of the first paragraph of a post: the server gives them as lead_mentions, and text starts after them. They show as a row of chips above the text (mention_field.js, owner request 2026-12-02), and above a closed content warning too (owner decision 2026-12-02). In the list a chip is text, not a link: a click on a row selects the post. With links, the chips of the reader are links.
  function leadMentionsHtml(item, links) {
    const MF = window.ClaireMentionField;
    return MF && Array.isArray(item.lead_mentions) && item.lead_mentions.length ? MF.rowHtml(item.lead_mentions.map((mention) => ({ label: mention && mention.label, href: links ? mention && mention.href : null })), tr) : "";
  }

  function renderList() {
    const el = $("client-list");
    const notice = $("client-notice");
    if (!el) return;
    if (Feeds && Feeds.active) return;
    const notActor = C.actor && !C.actor.is_actor;
    const lookupNote = C.lookupTarget ? tr("synd.lookup.loading", { target: C.lookupTarget }) : C.lookupError;
    notice.hidden = !(notActor || C.error || lookupNote);
    notice.textContent = lookupNote || (C.error ? tr("synd.error.request", { error: C.error }) : notActor ? tr("synd.client.not_actor") : "");
    const actorBar = C.stream === "actor" && C.actorView
      ? (C.actorView.profile ? profileHtml(C.actorView.profile) : `<div class="synd-actor-bar"><div class="synd-actor-bar-info"><b class="synd-actor-bar-name">${esc(tr("synd.client.stream.actor", { name: C.actorView.name }))}</b><span class="synd-actor-bar-note">${esc(tr("synd.client.actor_fill_note"))}</span></div><button type="button" class="tt-btn synd-mini" data-actor-home="home">${esc(tr("synd.client.back_to_home"))}</button></div>`)
      : "";
    if (!C.loaded && C.loading) {
      el.innerHTML = `${actorBar}<div class="synd-empty">${esc(tr("synd.client.loading"))}</div>`;
      return;
    }
    if (!C.items.length) {
      el.innerHTML = `${actorBar}<div class="synd-empty">${esc(tr(C.stream === "home" ? "synd.client.empty_home" : C.stream === "actor" ? (C.actorView && C.actorView.profile ? "synd.profile.empty" : "synd.client.empty_actor") : "synd.client.empty"))}</div>`;
      return;
    }
    const rows = C.items.map((item) => {
      const author = item.author || {};
      const boosted = item.announced_by ? `<div class="synd-post-boost">${ic("repeat")} ${esc(tr("synd.client.boosted_by", { name: authorName(item.announced_by) }))}</div>` : "";
      const body = warningText(item)
        ? `${leadMentionsHtml(item)}<div class="synd-post-text synd-post-cw">${ic("warning")} ${esc(warningText(item))}</div>`
        : `${item.name ? `<div class="synd-post-title">${esc(item.name)}</div>` : ""}${leadMentionsHtml(item)}<div class="synd-post-text">${esc(item.text)}</div>`;
      return `<article class="synd-post ${item.unread ? "is-unread" : ""} ${String(C.selectedId) === String(item.id) ? "is-selected" : ""}" data-item-id="${esc(item.id)}" tabindex="0">
        ${boosted}
        <div class="synd-post-meta"><span class="synd-post-author">${esc(authorName(author))}</span><span class="synd-post-handle">${esc(author.handle || "")}</span><span class="synd-post-time">${esc(timeAgo(item.published_at || item.received_at))}</span>${itemBadges(item)}</div>
        ${body}
        ${mediaThumbsHtml(item)}
        <div class="synd-post-actions">
          <button type="button" class="tt-icon-btn ${item.starred ? "starred" : ""}" data-item-star="${esc(item.id)}" title="${esc(tr(item.starred ? "synd.client.action.unstar" : "synd.client.action.star"))}" aria-label="${esc(tr(item.starred ? "synd.client.action.unstar" : "synd.client.action.star"))}" aria-pressed="${item.starred ? "true" : "false"}">${item.starred ? "★" : "☆"}</button>
          <button type="button" class="tt-btn synd-mini" data-item-read="${esc(item.id)}">${esc(tr(item.unread ? "synd.client.action.mark_read" : "synd.client.action.mark_unread"))}</button>
          ${item.linked
            ? `<button type="button" class="tt-btn synd-mini" data-item-doc="${esc(item.id)}">${ic("book")} ${esc(tr("synd.client.action.open_document"))}</button>`
            : `<button type="button" class="tt-btn synd-mini" data-item-ingest="${esc(item.id)}"${ingestDisabledAttr()}>${ic("book")} ${esc(tr("synd.client.action.ingest"))}</button>`}
          ${Compose ? Compose.actionsHtml(item, true) : ""}
          ${remotePostActionsHtml(item, true)}
        </div>
      </article>`;
    }).join("");
    const more = C.nextMaxId ? `<div class="synd-more"><button type="button" class="tt-btn" id="client-load-more" ${C.loading ? "disabled" : ""}>${esc(tr("synd.client.load_more"))}</button></div>` : "";
    el.innerHTML = actorBar + rows + more;
  }

  // --- Media attachments and BlurHash rendering (FN7a / FNU2c-1) -----------

  const BH_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz#$%*+,-.:;=?@[]^_{|}~";
  const blurhashCache = new Map();

  function safeMediaUrl(value) {
    return /^(\/|https?:\/\/)/i.test(String(value || "")) ? String(value) : "";
  }

  function decode83(str) {
    let val = 0;
    for (let i = 0; i < str.length; i += 1) {
      const idx = BH_CHARS.indexOf(str[i]);
      if (idx < 0) return -1;
      val = val * 83 + idx;
    }
    return val;
  }

  function srgbToLinear(val) {
    const v = val / 255;
    return v <= 0.04045 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
  }

  function linearToSrgb(val) {
    const v = Math.max(0, Math.min(1, val));
    return v <= 0.0031308 ? Math.round(v * 12.92 * 255 + 0.5) : Math.round((1.055 * Math.pow(v, 1 / 2.4) - 0.055) * 255 + 0.5);
  }

  function signPow(val, exp) {
    return (val < 0 ? -1 : 1) * Math.pow(Math.abs(val), exp);
  }

  function blurhashDataUrl(hash) {
    if (!hash || typeof hash !== "string" || hash.length < 6) return "";
    if (blurhashCache.has(hash)) return blurhashCache.get(hash);
    const sizeFlag = decode83(hash[0]);
    if (sizeFlag < 0) return "";
    const numY = Math.floor(sizeFlag / 9) + 1;
    const numX = (sizeFlag % 9) + 1;
    if (hash.length !== 4 + 2 * numX * numY) return "";
    const quantMax = decode83(hash[1]);
    const maxVal = (quantMax + 1) / 166;
    const colors = [];
    const dc = decode83(hash.slice(2, 6));
    if (dc < 0) return "";
    colors.push([srgbToLinear(dc >> 16), srgbToLinear((dc >> 8) & 255), srgbToLinear(dc & 255)]);
    for (let i = 1; i < numX * numY; i += 1) {
      const v = decode83(hash.slice(4 + i * 2, 6 + i * 2));
      if (v < 0) return "";
      colors.push([signPow((Math.floor(v / 361) - 9) / 9, 2) * maxVal, signPow((Math.floor(v / 19) % 19 - 9) / 9, 2) * maxVal, signPow((v % 19 - 9) / 9, 2) * maxVal]);
    }
    const canvas = document.createElement("canvas");
    const w = 32;
    const h = 32;
    canvas.width = w;
    canvas.height = h;
    const ctx = canvas.getContext && canvas.getContext("2d");
    if (!ctx) return "";
    const img = ctx.createImageData(w, h);
    for (let y = 0; y < h; y += 1) {
      for (let x = 0; x < w; x += 1) {
        let r = 0; let g = 0; let b = 0;
        for (let j = 0; j < numY; j += 1) {
          const cy = Math.cos((Math.PI * y * j) / h);
          for (let i = 0; i < numX; i += 1) {
            const basis = Math.cos((Math.PI * x * i) / w) * cy;
            const c = colors[i + j * numX];
            r += c[0] * basis; g += c[1] * basis; b += c[2] * basis;
          }
        }
        const off = 4 * (x + y * w);
        img.data[off] = linearToSrgb(r);
        img.data[off + 1] = linearToSrgb(g);
        img.data[off + 2] = linearToSrgb(b);
        img.data[off + 3] = 255;
      }
    }
    ctx.putImageData(img, 0, 0);
    const url = canvas.toDataURL();
    blurhashCache.set(hash, url);
    return url;
  }

  function inferMediaKind(m) {
    if (m && (m.kind === "video" || m.kind === "audio" || m.kind === "image")) return m.kind;
    const mt = String((m && m.media_type) || "").toLowerCase();
    if (mt.startsWith("video/")) return "video";
    if (mt.startsWith("audio/")) return "audio";
    return "image";
  }

  function fmtDuration(seconds) {
    if (typeof seconds !== "number" || !Number.isFinite(seconds) || seconds <= 0) return "";
    const total = Math.round(seconds);
    const h = Math.floor(total / 3600);
    const m = Math.floor((total % 3600) / 60);
    const s = total % 60;
    return h > 0 ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}` : `${m}:${String(s).padStart(2, "0")}`;
  }

  function mediaThumbsHtml(item) {
    const list = Array.isArray(item && item.media) ? item.media : [];
    if (!list.length) return "";
    const hidden = Boolean(item.sensitive);
    const tiles = list.slice(0, 4).map((m) => {
      const kind = inferMediaKind(m);
      const bh = m && m.blurhash ? blurhashDataUrl(m.blurhash) : "";
      const style = bh ? ` style="background-image:url('${esc(bh)}');background-size:cover"` : "";
      const alt = String((m && (m.alt_text || m.name)) || "");
      if (kind === "video") {
        const poster = safeMediaUrl(m && m.poster_url);
        return poster
          ? `<span class="synd-media-thumb-wrap${hidden ? " is-hidden" : ""}"${style}><img class="synd-media-thumb" src="${esc(poster)}" alt="${esc(alt)}" loading="lazy" referrerpolicy="no-referrer"/></span>`
          : `<span class="cl-media-img is-thumb"${style}>${ic("film")}</span>`;
      }
      if (kind === "audio") {
        return `<span class="cl-media-img is-thumb"${style}>${ic("mic")}</span>`;
      }
      const url = safeMediaUrl(m && m.url);
      return url
        ? `<span class="synd-media-thumb-wrap${hidden ? " is-hidden" : ""}"${style}><img class="synd-media-thumb" src="${esc(url)}" alt="${esc(alt)}" loading="lazy" referrerpolicy="no-referrer"/></span>`
        : `<span class="cl-media-img is-thumb"${style}>${ic("image")}</span>`;
    }).join("");
    return `<div class="synd-media-thumbs">${tiles}</div>`;
  }

  function mediaGalleryHtml(entry) {
    const list = Array.isArray(entry && entry.media) ? entry.media : [];
    if (!list.length) return "";
    const items = list.slice(0, 4);
    const sensitive = Boolean(entry.sensitive);
    const opened = !sensitive || C.openMedia.has(String(entry.id));
    const tiles = items.map((m) => {
      const kind = inferMediaKind(m);
      const url = safeMediaUrl(m && m.url);
      const poster = safeMediaUrl(m && m.poster_url);
      const bh = m && m.blurhash ? blurhashDataUrl(m.blurhash) : "";
      const alt = String((m && (m.alt_text || m.name)) || "");
      const dur = fmtDuration(m && m.duration);
      const durBadge = dur ? `<span class="synd-media-duration">${esc(dur)}</span>` : "";
      const style = bh && kind !== "audio" ? ` style="background-image:url('${esc(bh)}');background-size:cover"` : "";
      const dim = m && m.width && m.height ? ` width="${esc(m.width)}" height="${esc(m.height)}"` : "";
      let bodyHtml;
      if (kind === "video") {
        bodyHtml = url
          ? `<video class="synd-media-video" controls playsinline preload="metadata" src="${esc(url)}"${poster ? ` poster="${esc(poster)}"` : ""}${dim} aria-label="${esc(alt)}"></video>`
          : `<div class="cl-media-img">${ic("film")}<span>${esc(tr("synd.media.video_unavailable"))}</span></div>`;
      } else if (kind === "audio") {
        bodyHtml = url
          ? `<div class="synd-media-audio-card">${ic("mic")}<audio class="synd-media-audio" controls preload="metadata" src="${esc(url)}" aria-label="${esc(alt)}"></audio></div>`
          : `<div class="cl-media-img">${ic("mic")}<span>${esc(tr("synd.media.audio_unavailable"))}</span></div>`;
      } else {
        bodyHtml = url
          ? `<img class="synd-media-img" src="${esc(url)}" alt="${esc(alt)}" loading="lazy" referrerpolicy="no-referrer"${dim}/>`
          : `<div class="cl-media-img">${ic("image")}<span>${esc(tr("synd.media.unavailable"))}</span></div>`;
      }
      const altCaption = durBadge || alt
        ? `<figcaption class="synd-media-alt-badge"${alt ? ` title="${esc(alt)}"` : ""}>${durBadge}${alt ? `<span class="synd-media-alt-tag">ALT</span> ${esc(alt)}` : ""}</figcaption>`
        : "";
      return `<figure class="cl-media-tile" data-media-kind="${esc(kind)}"${style}>${bodyHtml}${altCaption}</figure>`;
    }).join("");
    const toggle = sensitive
      ? (!opened
          ? `<button type="button" class="cl-media-cover" data-reveal-media="${esc(entry.id)}">${esc(tr("synd.media.sensitive_cover"))}</button>`
          : `<button type="button" class="cl-media-hide" data-hide-media="${esc(entry.id)}">${esc(tr("synd.media.sensitive_hide"))}</button>`)
      : "";
    return `<div class="cl-media count-${items.length}${opened ? "" : " is-hidden"}" data-media-gallery="${esc(entry.id)}">${tiles}${toggle}</div>`;
  }

  // --- Polls (Question, FNU2d) ------------------------------------------------

  const POLL_ERRORS = ["not_actor", "item_not_found", "not_a_poll", "blocked_domain", "blocked_actor", "poll_closed", "already_voted", "invalid_choices"];

  function fmtPollRemaining(closedAt, isClosed) {
    if (isClosed) return tr("synd.poll.closed");
    if (typeof closedAt !== "number" || !Number.isFinite(closedAt)) return tr("synd.poll.open");
    const diff = Math.round(closedAt - Date.now() / 1000);
    if (diff <= 0) return tr("synd.poll.closed");
    if (diff >= 86400) return tr("synd.poll.left_days", { count: Math.max(1, Math.round(diff / 86400)) });
    if (diff >= 3600) return tr("synd.poll.left_hours", { count: Math.max(1, Math.round(diff / 3600)) });
    return tr("synd.poll.left_minutes", { count: Math.max(1, Math.round(diff / 60)) });
  }

  function pollHtml(entry) {
    const poll = entry && entry.poll;
    if (!poll || !Array.isArray(poll.options) || !poll.options.length) return "";
    const id = String(entry.id);
    const ownVotes = Array.isArray(poll.own_votes) ? poll.own_votes : [];
    const hasVoted = ownVotes.length > 0;
    const closed = Boolean(poll.closed) || (typeof poll.closed_at === "number" && poll.closed_at <= Date.now() / 1000);
    const showResults = closed || hasVoted || !IS_OWNER || C.pollResultsOpen.has(id);
    const busy = C.pollBusy.has(id);
    const errMsg = C.pollErrors.get(id) || "";
    const sumVotes = poll.options.reduce((acc, opt) => acc + Math.max(0, Number(opt && opt.votes_count) || 0), 0);
    const denom = typeof poll.voters_count === "number" && poll.voters_count > 0 ? poll.voters_count : sumVotes;
    let body;
    if (showResults) {
      body = poll.options.map((opt, idx) => {
        const votes = Math.max(0, Number(opt && opt.votes_count) || 0);
        const pct = denom > 0 ? Math.min(100, Math.round((votes / denom) * 100)) : 0;
        const mine = ownVotes.includes(idx);
        return `<div class="cl-poll-result${mine ? " mine" : ""}" data-poll-option-idx="${idx}"><div class="cl-poll-bar" style="width:${pct}%"></div><span class="cl-poll-label">${mine ? `${ic("check")} ` : ""}${esc((opt && opt.title) || "")}</span><b>${esc(pct)}% (${esc(votes)})</b></div>`;
      }).join("");
    } else {
      const inputType = poll.multiple ? "checkbox" : "radio";
      const draft = C.pollDraftChoices.get(id);
      body = poll.options.map((opt, idx) => `<label class="cl-poll-opt"><input type="${inputType}" name="poll-choice-${esc(id)}" data-poll-choice="${esc(id)}" value="${idx}"${draft && draft.has(idx) ? " checked" : ""}${busy ? " disabled" : ""}/><span>${esc((opt && opt.title) || "")}</span></label>`).join("");
    }
    const actions = !showResults
      ? `<div class="cl-poll-actions"><button type="button" class="tt-btn tt-btn-pri synd-mini" data-poll-vote="${esc(id)}" ${busy ? "disabled" : ""}>${esc(tr(busy ? "synd.poll.voting" : "synd.poll.vote"))}</button><button type="button" class="tt-btn synd-mini" data-poll-results="${esc(id)}">${esc(tr("synd.poll.show_results"))}</button></div>`
      : (IS_OWNER && !closed && !hasVoted
          ? `<div class="cl-poll-actions"><button type="button" class="tt-btn synd-mini" data-poll-back="${esc(id)}">${esc(tr("synd.poll.back_to_vote"))}</button></div>`
          : "");
    const countLabel = typeof poll.voters_count === "number" ? tr("synd.poll.voters", { count: poll.voters_count }) : tr("synd.poll.votes", { count: sumVotes });
    const statusLabel = fmtPollRemaining(poll.closed_at, closed);
    return `<div class="synd-poll-wrap"><div class="cl-poll" data-poll="${esc(id)}">${body}${actions}<div class="cl-poll-foot"><span>${esc(countLabel)}</span><span>·</span><span>${esc(statusLabel)}</span></div>${errMsg ? `<div class="synd-note" data-poll-msg="${esc(id)}" role="status">${esc(errMsg)}</div>` : ""}</div></div>`;
  }

  function applyPollUpdate(itemId, poll) {
    const key = String(itemId);
    C.items = C.items.map((x) => (String(x.id) === key ? Object.assign({}, x, { poll }) : x));
    if (C.detail) {
      if (C.detail.item && String(C.detail.item.id) === key) C.detail.item = Object.assign({}, C.detail.item, { poll });
      if (Array.isArray(C.detail.thread)) C.detail.thread = C.detail.thread.map((x) => (String(x.id) === key ? Object.assign({}, x, { poll }) : x));
    }
  }

  async function submitVote(itemId) {
    const id = String(itemId);
    const reader = $("client-reader");
    if (!IS_OWNER || !reader || C.pollBusy.has(id)) return;
    const domChoices = Array.from(reader.querySelectorAll("input[data-poll-choice]:checked"))
      .filter((el) => el.getAttribute("data-poll-choice") === id)
      .map((el) => Number(el.value))
      .filter((n) => Number.isInteger(n) && n >= 0);
    const draftSet = C.pollDraftChoices.get(id);
    const choices = domChoices.length
      ? domChoices
      : (draftSet ? Array.from(draftSet).filter((n) => Number.isInteger(n) && n >= 0).sort((a, b) => a - b) : []);
    if (!choices.length) {
      C.pollErrors.set(id, tr("synd.poll.error.invalid_choices"));
      renderReader();
      return;
    }
    C.pollBusy.add(id);
    C.pollErrors.delete(id);
    renderReader();
    const result = await api("POST", `/api/federation/timeline/${encodeURIComponent(id)}/vote`, { choices });
    C.pollBusy.delete(id);
    if (!result.ok || !result.data || !result.data.poll) {
      const code = result.data && result.data.error;
      const msg = POLL_ERRORS.includes(code) ? tr(`synd.poll.error.${code}`) : errorText(result);
      C.pollErrors.set(id, msg);
      renderReader();
      return;
    }
    C.pollDraftChoices.delete(id);
    C.pollResultsOpen.delete(id);
    applyPollUpdate(id, result.data.poll);
    renderClient();
    renderReader();
  }

  // --- Reader and thread ---------------------------------------------------

  function frameHtml(entry) {
    // The frame has no script permission and an opaque origin. The server sends the same policy in the Content-Security-Policy header of the page.
    return `<iframe class="synd-frame" sandbox="allow-popups allow-popups-to-escape-sandbox" referrerpolicy="no-referrer" loading="lazy" title="${esc(tr("synd.client.frame_title", { name: authorName(entry.author) }))}" src="${esc(entry.render_url)}"></iframe>`;
  }

  function entryHtml(entry, main) {
    const author = entry.author || {};
    const warned = entry.sensitive || Boolean(warningText(entry));
    const open = !warned || C.openWarnings.has(String(entry.id));
    // Section 8 rule 4: an item with a content warning shows the summary first. The body loads after a click. The mention row stays above the closed warning (owner decision 2026-12-02); the open frame shows the row itself.
    const body = open
      ? frameHtml(entry)
      : `${leadMentionsHtml(entry, true)}<div class="synd-cw"><span>${ic("warning")} ${esc(warningText(entry) || tr("synd.client.sensitive"))}</span><button type="button" class="tt-btn" data-open-warning="${esc(entry.id)}">${esc(tr("synd.client.action.show_content"))}</button></div>`;
    const link = entry.url || entry.object_iri;
    const linkChips = window.ClaireSyndicationLinks ? window.ClaireSyndicationLinks.renderLinkChipsHtml(entry) : "";
    const composeActions = Compose ? Compose.actionsHtml(entry, false) : "";
    const modActions = remotePostActionsHtml(entry, false);
    const entryActionsHtml = composeActions || modActions ? `<div class="synd-entry-actions">${composeActions}${modActions}</div>` : "";
    return `<section class="synd-entry ${main ? "is-main" : ""}" data-entry-id="${esc(entry.id)}">
      <header class="synd-entry-head">
        <div><b>${esc(authorName(author))}</b> <span class="synd-post-handle">${esc(author.handle || "")}</span>${entry.announced_by ? ` <span class="synd-post-boost">${ic("repeat")} ${esc(tr("synd.client.boosted_by", { name: authorName(entry.announced_by) }))}</span>` : ""}</div>
        <div class="synd-entry-tools"><span class="synd-post-time">${esc(timeAgo(entry.published_at || entry.received_at))}</span><a class="tt-ext-link" href="${esc(link)}" target="_blank" rel="noopener noreferrer nofollow">${esc(tr("synd.client.action.open_original"))} ↗</a></div>
      </header>
      ${entry.name ? `<h3 class="synd-entry-title">${esc(entry.name)}</h3>` : ""}
      ${entryActionsHtml}${Compose ? Compose.quoteHtml(entry) : ""}
      ${linkChips}
      ${warned && open ? `<div class="synd-cw is-open">${ic("warning")} ${esc(warningText(entry) || tr("synd.client.sensitive"))}</div>` : ""}
      ${body}
      ${open ? pollHtml(entry) : ""}
      ${mediaGalleryHtml(entry)}
    </section>`;
  }

  function renderReader() {
    const el = $("client-reader");
    if (!el) return;
    if (Feeds && Feeds.active) return;
    const detail = C.detail;
    if (!detail || String(detail.item.id) !== String(C.selectedId)) {
      el.innerHTML = `<div class="synd-empty">${esc(tr(C.selectedId ? "synd.client.loading" : "synd.client.select_prompt"))}</div>`;
      return;
    }
    const item = detail.item;
    const itemLinks = window.ClaireSyndicationLinks ? window.ClaireSyndicationLinks.extractSafeLinks(item) : [];
    const primaryLink = itemLinks.length ? itemLinks[0].url : "";
    const actions = `<div class="synd-reader-actions">
      <button type="button" class="tt-btn" data-item-star="${esc(item.id)}" aria-pressed="${item.starred ? "true" : "false"}">${item.starred ? "★" : "☆"} ${esc(tr(item.starred ? "synd.client.action.unstar" : "synd.client.action.star"))}</button>
      ${primaryLink ? `<button type="button" class="tt-btn" data-send-url-stage2="${esc(primaryLink)}"${ingestDisabledAttr()}>${ic("plus")} ${esc(tr("synd.link.ingest_btn"))}</button>` : ""}
      ${item.linked
        ? `<button type="button" class="tt-btn" data-item-doc="${esc(item.id)}">${ic("book")} ${esc(tr("synd.client.action.open_document"))}</button><button type="button" class="tt-btn tt-btn-pri" data-item-publish="${esc(item.id)}">${ic("megaphone")} ${esc(tr("synd.client.action.publish"))}</button>`
        : `<button type="button" class="tt-btn tt-btn-pri" data-item-ingest="${esc(item.id)}"${ingestDisabledAttr()}>${ic("book")} ${esc(tr("synd.client.action.ingest"))}</button>`}
    </div>`;
    const thread = detail.thread.length > 1
      ? `<h2 class="synd-thread-title">${esc(tr("synd.client.thread_title", { count: detail.thread.length }))}</h2>${detail.thread.map((entry) => entryHtml(entry, String(entry.id) === String(item.id))).join("")}`
      : entryHtml(item, true);
    // Thread fetch (FP4-6): a note while the server fetches the thread. fetchThread() shows and hides it.
    const fetchNote = `<div class="synd-thread-fetch" id="client-thread-fetch" role="status" ${String(C.threadFetchId) === String(item.id) ? "" : "hidden"}>${esc(tr("synd.client.thread_fetching"))}</div>`;
    el.innerHTML = `<div class="synd-reader">${actions}${fetchNote}${thread}</div>`;
    const main = el.querySelector(".synd-entry.is-main");
    if (main && detail.thread.length > 1) main.scrollIntoView({ block: "nearest" });
  }

  async function selectItem(id) {
    if (String(C.selectedId) !== String(id)) {
      C.pollDraftChoices.clear();
      C.pollErrors.clear();
    }
    C.selectedId = id;
    C.detail = null;
    C.threadFetchId = null;
    renderList();
    renderReader();
    const result = await api("GET", `/api/federation/timeline/${encodeURIComponent(id)}`);
    if (String(C.selectedId) !== String(id)) return;
    if (!result.ok) {
      $("client-reader").innerHTML = `<div class="synd-empty">${esc(tr("synd.error.request", { error: errorText(result) }))}</div>`;
      return;
    }
    C.detail = result.data;
    renderReader();
    // On a narrow screen the reader is below the list.
    if (window.matchMedia("(max-width: 720px)").matches) $("client-reader-pane").scrollIntoView({ block: "start" });
    const listed = C.items.find((item) => String(item.id) === String(id));
    if (listed && listed.unread) patchItem(id, { unread: false });
    fetchThread(id);
  }

  // --- Thread fetch (FEDERATION_REMOTE_READING_DESIGN.md Section 6.5 rule 4, unit FP4-6) ---
  // When the owner opens an item, the server makes a fetch task for its thread (one at most in the refetch time of the server). While a task waits for the sidecar, the reader shows a note and this code asks again. After the task has a result, or after the last attempt, the thread loads again.
  const THREAD_POLL_MS = 3000;
  const THREAD_POLL_MAX = 10;

  function showThreadFetch(id) {
    C.threadFetchId = id;
    const note = $("client-thread-fetch");
    if (note) note.hidden = id === null;
  }

  async function fetchThread(id) {
    const selected = () => String(C.selectedId) === String(id);
    for (let attempt = 0; attempt <= THREAD_POLL_MAX; attempt += 1) {
      const result = await api("POST", `/api/federation/timeline/${encodeURIComponent(id)}/context`);
      if (!selected()) return;
      if (!(result.ok && result.data.pending) || attempt === THREAD_POLL_MAX) {
        showThreadFetch(null);
        // Without a wait, the thread that the reader has is the current one.
        if (attempt > 0) await reloadThread(id);
        return;
      }
      showThreadFetch(id);
      await new Promise((resolve) => setTimeout(resolve, THREAD_POLL_MS));
      if (!selected()) return;
    }
  }

  async function reloadThread(id) {
    const result = await api("GET", `/api/federation/timeline/${encodeURIComponent(id)}`);
    if (!result.ok || String(C.selectedId) !== String(id) || !C.detail) return;
    const ids = (thread) => thread.map((entry) => String(entry.id)).join(",");
    // The frames load again when the reader is made again: only a thread with other items replaces the view.
    if (ids(result.data.thread) === ids(C.detail.thread)) return;
    C.detail = result.data;
    renderReader();
  }

  async function patchItem(id, change) {
    const result = await api("PATCH", `/api/federation/timeline/${encodeURIComponent(id)}`, change);
    if (!result.ok) { bridge.ticker(tr("synd.error.request", { error: errorText(result) })); return; }
    applyItem(result.data.item);
    C.counts = Object.assign({}, C.counts || {}, result.data.counts);
    renderClient();
    renderStageBar();
  }

  function applyItem(item) {
    const index = C.items.findIndex((x) => String(x.id) === String(item.id));
    if (index >= 0) C.items[index] = Object.assign({}, C.items[index], item);
    if (C.detail) {
      if (String(C.detail.item.id) === String(item.id)) C.detail.item = Object.assign({}, C.detail.item, item);
      C.detail.thread = C.detail.thread.map((entry) => String(entry.id) === String(item.id) ? Object.assign({}, entry, item) : entry);
    }
  }

  function findItem(id) {
    const fromList = C.items.find((x) => String(x.id) === String(id));
    if (fromList) return fromList;
    if (C.detail) return [C.detail.item].concat(C.detail.thread).find((x) => String(x.id) === String(id)) || null;
    return null;
  }

  function renderClient() {
    renderStreams();
    renderFollowing();
    renderList();
    renderReader();
  }

  // --- Fediverse lookup (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md unit FNU1a, FEDERATION.md Section 30) ---
  // A handle or an address from the command palette or from the address of the page. An actor opens as a profile above the posts of that actor that this server has; a post opens in the reader as each other item. The server gives plain text only.

  const LOOKUP_ERRORS = ["invalid_target", "blocked_domain", "blocked_actor", "not_found", "not_public", "unsupported_type", "too_large", "limited_domain", "not_actor", "server_unavailable", "rate_limited", "lookup_unavailable"];

  function findBlock(actorIri, handle) {
    return (C.blocks || []).find((b) => (actorIri && (b.actor_iri === actorIri || b.request === actorIri)) || (handle && b.request === handle)) || null;
  }

  function isRemoteAuthor(author, note) {
    if (note || !author || !author.iri) return false;
    return !C.actor || !C.actor.actor_id || author.iri !== C.actor.actor_id;
  }

  function remotePostActionsHtml(entry, mini) {
    const author = entry && entry.author;
    if (!IS_OWNER || !isRemoteAuthor(author, entry && entry.note)) return "";
    const label = authorName(author);
    const block = findBlock(author.iri, author.handle);
    const blockLabel = tr(block ? "synd.client.action.unblock_actor" : "synd.client.action.block_actor");
    const blockBtn = block
      ? `<button type="button" class="${mini ? "tt-icon-btn" : "tt-btn"} synd-act is-on" data-actor-unblock="${esc(block.id)}" data-block-actor="${esc(author.iri)}" data-block-label="${esc(label)}" title="${esc(blockLabel)}" aria-label="${esc(blockLabel)}" aria-pressed="true">${ic("block")}${mini ? "" : ` ${esc(blockLabel)}`}</button>`
      : `<button type="button" class="${mini ? "tt-icon-btn" : "tt-btn"} synd-act" data-actor-block="${esc(author.iri)}" data-block-handle="${esc(author.handle || "")}" data-block-label="${esc(label)}" title="${esc(blockLabel)}" aria-label="${esc(blockLabel)}" aria-pressed="false">${ic("block")}${mini ? "" : ` ${esc(blockLabel)}`}</button>`;
    const reportLabel = tr("synd.client.action.report");
    const objectIri = entry.object_iri || entry.url || "";
    const reportBtn = `<button type="button" class="${mini ? "tt-icon-btn" : "tt-btn"} synd-act" data-report-target="${esc(author.iri)}" data-report-object="${esc(objectIri)}" data-report-label="${esc(label)}" title="${esc(reportLabel)}" aria-label="${esc(reportLabel)}">${ic("flag")}${mini ? "" : ` ${esc(reportLabel)}`}</button>`;
    return blockBtn + reportBtn;
  }

  function profileHtml(profile) {
    const actor = profile.actor || {};
    const name = actor.name || actor.handle || actor.iri;
    const counts = [["posts", actor.posts], ["following", actor.following], ["followers", actor.followers]].filter((pair) => pair[1] !== null && pair[1] !== undefined).map((pair) => `<span>${esc(tr(`synd.profile.count.${pair[0]}`, { count: pair[1] }))}</span>`).join("");
    const state = profile.following ? profile.following.state : "";
    const block = !profile.self && actor.iri ? findBlock(actor.iri, actor.handle) : null;
    let action = "";
    if (profile.self) action = `<span class="synd-actor-bar-note">${esc(tr("synd.profile.self"))}</span>`;
    else if (state === "accepted") action = `<button type="button" class="tt-btn synd-mini" data-profile-unfollow="${esc(profile.following.id)}">${esc(tr("synd.client.unfollow"))}</button>`;
    else if (state === "pending") action = `<span class="tt-link-dot unlinked">${esc(tr("synd.profile.requested"))}</span><button type="button" class="tt-btn synd-mini" data-profile-unfollow="${esc(profile.following.id)}">${esc(tr("synd.profile.cancel_request"))}</button>`;
    else action = `<button type="button" class="tt-btn tt-btn-pri synd-mini" data-profile-follow="1">${esc(tr("synd.client.follow_button"))}</button>`;
    const modActions = !profile.self && actor.iri
      ? (block
          ? `<button type="button" class="tt-btn synd-mini" data-profile-unblock="${esc(block.id)}" data-block-actor="${esc(actor.iri)}" data-block-label="${esc(name)}">${ic("block")} ${esc(tr("synd.client.action.unblock_actor"))}</button>`
          : `<button type="button" class="tt-btn synd-mini" data-profile-block="${esc(actor.iri)}" data-block-handle="${esc(actor.handle || "")}" data-block-label="${esc(name)}">${ic("block")} ${esc(tr("synd.client.action.block_actor"))}</button>`)
        + `<button type="button" class="tt-btn synd-mini" data-report-target="${esc(actor.iri)}" data-report-label="${esc(name)}">${ic("flag")} ${esc(tr("synd.client.action.report"))}</button>`
      : "";
    const original = /^https?:\/\//i.test(actor.url || actor.iri || "") ? `<a class="tt-ext-link" href="${esc(actor.url || actor.iri)}" target="_blank" rel="noopener noreferrer nofollow">${esc(tr("synd.profile.open_original"))} ↗</a>` : "";
    const bannerUrl = safeMediaUrl(actor.image);
    const avatarUrl = safeMediaUrl(actor.icon);
    const fields = Array.isArray(actor.fields) ? actor.fields.slice(0, 4) : [];
    const fieldsHtml = fields.length
      ? `<dl class="synd-profile-fields">${fields.map((f) => {
          const fUrl = safeMediaUrl(f && f.url);
          const valHtml = fUrl && /^https?:\/\//i.test(fUrl)
            ? `<a class="tt-ext-link" href="${esc(fUrl)}" target="_blank" rel="noopener noreferrer nofollow">${esc(f.value || fUrl)} ↗</a>`
            : esc((f && f.value) || "");
          return `<dt>${esc((f && f.name) || "")}</dt><dd>${valHtml}</dd>`;
        }).join("")}</dl>`
      : "";
    return `<div class="synd-actor-bar synd-profile" id="client-profile" data-profile-iri="${esc(actor.iri)}">
      <div class="synd-actor-bar-info">
        ${bannerUrl ? `<div class="synd-profile-banner"><img src="${esc(bannerUrl)}" alt="" loading="lazy" referrerpolicy="no-referrer"/></div>` : ""}
        <div class="synd-profile-head">${avatarUrl ? `<img class="synd-profile-avatar" src="${esc(avatarUrl)}" alt="" loading="lazy" referrerpolicy="no-referrer"/>` : ""}<b class="synd-actor-bar-name">${avatarUrl ? "" : `${actor.type === "Group" ? ic("users") : ic("user")} `}${esc(name)}</b><span class="synd-post-handle">${esc(actor.handle || "")}</span>${actor.type && actor.type !== "Person" ? `<span class="tt-link-dot unlinked">${esc(tr(`synd.profile.type.${String(actor.type).toLowerCase()}`))}</span>` : ""}${actor.locked ? `<span class="tt-link-dot unlinked">${esc(tr("synd.profile.locked"))}</span>` : ""}${actor.indexable === false ? `<span class="tt-link-dot unlinked" data-profile-noindex>${esc(tr("synd.profile.not_indexed"))}</span>` : ""}${block ? `<span class="tt-link-dot unlinked" data-profile-blocked-badge>${esc(tr("synd.profile.blocked_badge"))}</span>` : ""}</div>
        ${actor.summary ? `<p class="synd-profile-summary">${esc(actor.summary)}</p>` : ""}
        ${fieldsHtml}
        ${counts ? `<div class="synd-profile-counts">${counts}</div>` : ""}
        <span class="synd-actor-bar-note">${esc(tr("synd.profile.note"))}</span>
        <div class="synd-note" id="client-profile-msg" role="status">${esc(profile.msg || "")}</div>
      </div>
      <div class="synd-profile-actions">${action}${modActions}${original}<button type="button" class="tt-btn synd-mini" data-actor-home="home">${esc(tr("synd.client.back_to_home"))}</button></div>
    </div>`;
  }

  async function openLookup(target) {
    if (!IS_OWNER || !target) return;
    if (C.stage !== "collect") setStage("collect");
    if (Feeds) Feeds.deactivate();
    C.lookupTarget = target;
    C.lookupError = "";
    renderList();
    const result = await api("POST", "/api/federation/lookup", { target });
    if (C.lookupTarget !== target) return;
    C.lookupTarget = null;
    if (!result.ok || (result.data.kind !== "actor" && result.data.kind !== "post")) {
      const code = result.data && result.data.error;
      C.lookupError = tr(`nav.palette.lookup_error.${LOOKUP_ERRORS.includes(code) ? code : "lookup_unavailable"}`);
      renderList();
      return;
    }
    if (result.data.kind === "post") {
      renderList();
      selectItem(result.data.item_id);
      return;
    }
    const actor = result.data.actor;
    C.stream = "actor";
    C.actorView = { iri: actor.iri, name: actor.name || actor.handle || actor.iri, profile: result.data };
    C.selectedId = null;
    C.detail = null;
    loadTimeline(true);
  }

  // The follow of the profile that shows. The routes are those of the follow list.
  async function followProfile() {
    const view = C.actorView;
    if (!view || !view.profile) return;
    const result = await api("POST", "/api/federation/following", { target: view.iri });
    if (C.actorView !== view) return;
    if (!result.ok) {
      const code = result.data && result.data.error;
      view.profile.msg = ["not_actor", "blocked_domain", "invalid_target", "following_limit"].includes(code) ? tr(`synd.client.follow_error.${code}`) : tr("synd.error.request", { error: errorText(result) });
    } else {
      view.profile.following = { id: result.data.following.id, state: result.data.following.state };
      view.profile.msg = tr("synd.client.follow_sent");
      // The other server answers after the sidecar sent the follow: read the state again a short time later.
      setTimeout(loadFollowing, 4000);
    }
    await loadFollowing();
  }

  async function unfollowProfile(id) {
    const view = C.actorView;
    if (!view || !view.profile) return;
    const result = await api("DELETE", `/api/federation/following/${encodeURIComponent(id)}`);
    if (C.actorView !== view) return;
    if (result.ok) { view.profile.following = null; view.profile.msg = ""; } else view.profile.msg = tr("synd.error.request", { error: errorText(result) });
    await loadFollowing();
  }

  // The follow state of the profile comes from the follow list after each read of that list.
  function syncProfileFollow() {
    const profile = C.actorView && C.actorView.profile;
    if (!profile || !profile.following || !C.following) return;
    const row = (C.following.items || []).find((f) => String(f.id) === String(profile.following.id));
    if (row) profile.following = { id: String(row.id), state: row.state };
  }

  async function blockActor(actorIri, handle, label) {
    if (!actorIri && !handle) return;
    const result = await api("POST", "/api/account/federation/blocks", { target: actorIri || handle });
    const targetName = label || handle || actorIri;
    if (!result.ok) {
      const code = result.data && result.data.error;
      const msg = ["self_block", "blocked_domain", "invalid_target"].includes(code) ? tr(`synd.client.block_error.${code}`) : tr("synd.error.request", { error: errorText(result) });
      bridge.ticker(msg);
      if (C.actorView && C.actorView.profile && C.actorView.iri === actorIri) C.actorView.profile.msg = msg;
      renderClient();
      return;
    }
    const blk = result.data && result.data.block;
    if (blk) {
      C.blocks = (C.blocks || []).filter((b) => String(b.id) !== String(blk.id)).concat([blk]);
    }
    const msg = tr("synd.client.block_done", { target: targetName });
    bridge.ticker(msg);
    if (C.actorView && C.actorView.profile && C.actorView.iri === actorIri) C.actorView.profile.msg = msg;
    renderClient();
  }

  async function unblockActor(blockId, actorIri, label) {
    if (!blockId) return;
    const result = await api("DELETE", `/api/account/federation/blocks/${encodeURIComponent(blockId)}`);
    const targetName = label || actorIri || blockId;
    if (!result.ok && !(result.data && result.data.error === "block_not_found")) {
      const msg = tr("synd.error.request", { error: errorText(result) });
      bridge.ticker(msg);
      if (C.actorView && C.actorView.profile && C.actorView.iri === actorIri) C.actorView.profile.msg = msg;
      renderClient();
      return;
    }
    C.blocks = (C.blocks || []).filter((b) => String(b.id) !== String(blockId));
    const msg = tr("synd.client.unblock_done", { target: targetName });
    bridge.ticker(msg);
    if (C.actorView && C.actorView.profile && C.actorView.iri === actorIri) C.actorView.profile.msg = msg;
    renderClient();
  }

  function openReportDialog(targetIri, objectIri, label) {
    if (!IS_OWNER || !targetIri) return;
    let dlg = $("modal-federation-report");
    if (!dlg) {
      dlg = document.createElement("dialog");
      dlg.id = "modal-federation-report";
      dlg.className = "synd-dialog";
      dlg.setAttribute("closedby", "any");
      dlg.setAttribute("aria-labelledby", "modal-federation-report-title");
      dlg.innerHTML = `<form id="form-federation-report" class="synd-dialog-form">
        <div class="synd-dialog-head">
          <h2 id="modal-federation-report-title">${esc(tr("synd.report.title"))}</h2>
          <button type="button" data-report-close class="tt-btn" aria-label="${esc(tr("common.action.cancel"))}">${ic("close")}</button>
        </div>
        <p id="report-dialog-target" class="synd-note"></p>
        <p class="synd-note">${esc(tr("synd.report.note"))}</p>
        <div>
          <label for="report-dialog-content">${esc(tr("synd.report.content_label"))}</label>
          <textarea id="report-dialog-content" class="synd-compose-text" rows="4" maxlength="1000" placeholder="${esc(tr("synd.report.content_placeholder"))}"></textarea>
        </div>
        <div id="report-dialog-msg" class="synd-note" role="status"></div>
        <div class="synd-dialog-foot">
          <button type="button" data-report-close class="tt-btn">${esc(tr("common.action.cancel"))}</button>
          <button type="submit" id="btn-report-submit" class="tt-btn tt-btn-pri">${esc(tr("synd.report.submit"))}</button>
        </div>
      </form>`;
      document.body.appendChild(dlg);
      dlg.addEventListener("click", (ev) => {
        if (ev.target.closest("[data-report-close]")) dlg.close("cancel");
      });
      dlg.querySelector("#form-federation-report").addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const target = dlg.dataset.activeReportTarget || "";
        const obj = dlg.dataset.activeReportObject || "";
        const content = $("report-dialog-content").value.trim();
        const msgEl = $("report-dialog-msg");
        const submitBtn = $("btn-report-submit");
        if (!target) return;
        submitBtn.disabled = true;
        msgEl.textContent = tr("synd.report.sending");
        const res = await api("POST", "/api/federation/reports", { target, object_iris: obj ? [obj] : [], content: content || null });
        submitBtn.disabled = false;
        if (!res.ok) {
          const code = res.data && res.data.error;
          msgEl.textContent = ["own_domain", "blocked_domain", "invalid_target", "invalid_content"].includes(code) ? tr(`synd.report.error.${code}`) : tr("synd.error.request", { error: errorText(res) });
          return;
        }
        dlg.close("confirm");
        bridge.ticker(tr("synd.report.sent"));
      });
    }
    dlg.dataset.activeReportTarget = targetIri;
    dlg.dataset.activeReportObject = objectIri || "";
    $("report-dialog-target").textContent = tr("synd.report.target_label", { target: label || targetIri });
    $("report-dialog-content").value = "";
    $("report-dialog-msg").textContent = "";
    $("btn-report-submit").disabled = false;
    dlg.showModal();
    $("report-dialog-content").focus();
  }

  // --- Follows -------------------------------------------------------------

  async function loadFollowing() {
    if (!IS_OWNER) return;
    const [following, status, blocks] = await Promise.all([
      api("GET", "/api/federation/following?limit=80"),
      api("GET", "/api/federation/status"),
      api("GET", "/api/account/federation/blocks?limit=80").catch(() => ({ ok: false }))
    ]);
    C.following = following.ok ? following.data : { items: [], total: 0 };
    C.actor = status.ok ? status.data : null;
    if (blocks.ok && blocks.data && Array.isArray(blocks.data.items)) C.blocks = blocks.data.items;
    else if (C.blocks === null) C.blocks = [];
    syncProfileFollow();
    renderClient();
  }

  function renderFollowing() {
    const el = $("client-following");
    const folder = $("client-following-folder");
    if (!el || !folder) return;
    folder.hidden = false;
    if (C.following === null) { el.replaceChildren(); return; }
    const items = C.following.items || [];
    el.innerHTML = items.length
      ? items.map((f) => {
        const active = C.stream === "actor" && C.actorView && C.actorView.iri === f.actor_iri;
        return `<div class="synd-follow-row ${active ? "is-active" : ""}">${f.state === "accepted" && f.actor_iri ? `<button type="button" class="synd-follow-name synd-follow-open" data-follow-view="${esc(f.id)}" title="${esc(tr("synd.client.follow_open", { name: f.display_name || f.request }))}">${f.actor_type === "Group" ? ic("users") : ic("user")} ${esc(f.display_name || f.request)}</button>` : `<span class="synd-follow-name" title="${esc(f.actor_iri || f.request)}">${f.actor_type === "Group" ? ic("users") : ic("user")} ${esc(f.display_name || f.request)}</span>`}<span class="tt-count-pill ${f.state === "accepted" ? "fresh" : ""}">${esc(tr(`synd.client.follow_state.${f.state}`))}</span><button type="button" class="tt-icon-btn" data-unfollow="${esc(f.id)}" title="${esc(tr("synd.client.unfollow"))}" aria-label="${esc(tr("synd.client.unfollow_name", { name: f.display_name || f.request }))}">✕</button></div>`;
      }).join("")
      : `<div class="synd-note">${esc(tr("synd.client.following_empty"))}</div>`;
  }

  async function follow(target) {
    const msg = $("client-follow-msg");
    const result = await api("POST", "/api/federation/following", { target });
    if (!result.ok) {
      const code = result.data && result.data.error;
      const known = ["not_actor", "blocked_domain", "invalid_target", "following_limit"].includes(code);
      msg.textContent = known ? tr(`synd.client.follow_error.${code}`) : tr("synd.error.request", { error: errorText(result) });
      return;
    }
    msg.textContent = tr("synd.client.follow_sent");
    $("client-follow-target").value = "";
    await loadFollowing();
  }

  async function unfollow(id) {
    const result = await api("DELETE", `/api/federation/following/${encodeURIComponent(id)}`);
    if (!result.ok) { $("client-follow-msg").textContent = tr("synd.error.request", { error: errorText(result) }); return; }
    await loadFollowing();
  }

  // --- Ingest of one item (Section 4.4) ------------------------------------

  function openIngestDialog(id) {
    if (!hasApiProvider()) return;
    const item = findItem(id);
    const dialog = $("modal-item-ingest");
    if (!item || !dialog) return;
    C.ingestItemId = id;
    $("item-ingest-msg").textContent = "";
    $("item-ingest-source").textContent = `${authorName(item.author)} — ${item.url || item.object_iri}`;
    $("btn-item-ingest").disabled = false;
    // The extraction choice (AED4-rev): the API first and checked when the account has one, then the agent client queue.
    if (window.ClaireIngestDialogs && typeof window.ClaireIngestDialogs.resetExtractionGrid === "function") {
      window.ClaireIngestDialogs.resetExtractionGrid("item-ingest-extraction-grid");
      window.ClaireIngestDialogs.refreshExtractionModes();
    }
    dialog.showModal();
  }

  async function submitIngest() {
    if (!hasApiProvider()) return;
    const id = C.ingestItemId;
    const msg = $("item-ingest-msg");
    const button = $("btn-item-ingest");
    button.disabled = true;
    msg.textContent = tr("synd.ingest.running");
    const result = await api("POST", `/api/federation/timeline/${encodeURIComponent(id)}/ingest`, { extraction_mode: window.ClaireIngestDialogs ? window.ClaireIngestDialogs.selectedExtractionMode("item-ingest-extraction") : "" });
    button.disabled = false;
    if (!result.ok || result.data.error || !result.data.linked) {
      msg.textContent = tr("synd.ingest.failed", { error: errorText(result) });
      return;
    }
    $("modal-item-ingest").close();
    bridge.ticker(tr(result.data.staged ? "synd.ingest.staged" : "synd.ingest.done", { id: result.data.linked.document_id }));
    const item = findItem(id);
    if (item) applyItem(Object.assign({}, item, { linked: result.data.linked }));
    if (C.counts) C.counts.ingested = (C.counts.ingested || 0) + 1;
    renderClient();
    renderStageBar();
    // The new document is in the personal knowledge base of the account (design Section 5.2 rule 3). Read the list again when stage 2 shows that knowledge base.
    if (String(result.data.linked.kb_id) === String(bridge.state.themeId)) bridge.reload();
  }

  // The knowledge base view with the document of an item (the link between a post and its document).
  function openDocument(id, thenPublish) {
    const item = findItem(id);
    if (!item || !item.linked) return;
    // Stage 2 has the document also when it is not published yet. The publish view opens in place of its list.
    setStage("ingest");
    bridge.showDocument(item.linked.kb_id, item.linked.document_id).then(() => {
      // The publish view of the knowledge base (PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV1), reached from the client.
      if (thenPublish) bridge.openPublishView(item.linked.document_id);
    });
  }

  // The view of a published document asks for a fetch of its opinions (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.11 B1), one time for each document and page load; the server applies the conditions of rule B2.
  const opinionAsked = new Set();
  bridge.onOpenDocument = (kbId, documentId) => {
    const object = C.publishedObjects && C.publishedObjects[`${kbId}:${documentId}`];
    if (!IS_OWNER || !object || opinionAsked.has(object.id)) return;
    opinionAsked.add(object.id);
    api("POST", `/api/federation/objects/${encodeURIComponent(object.id)}/opinions`);
  };

  // --- Events --------------------------------------------------------------

  document.querySelectorAll("[data-stage-btn]").forEach((btn) => btn.addEventListener("click", () => setStage(btn.getAttribute("data-stage-btn"))));

  $("panel-client").addEventListener("click", (e) => {
    const pick = (name) => { const el = e.target.closest(`[${name}]`); return el ? el.getAttribute(name) : null; };
    if (Compose && Compose.handleClick(e)) return;
    const stream = pick("data-client-stream") || pick("data-actor-home");
    if (stream) { if (Feeds) Feeds.deactivate(); C.stream = stream; C.lookupTarget = null; C.lookupError = ""; C.selectedId = null; C.detail = null; C.pollDraftChoices.clear(); loadTimeline(true); return; }
    if (pick("data-profile-follow")) { followProfile(); return; }
    const profileUnfollow = pick("data-profile-unfollow");
    if (profileUnfollow) { unfollowProfile(profileUnfollow); return; }
    const profileBlockEl = e.target.closest("[data-profile-block], [data-actor-block]");
    if (profileBlockEl) {
      const iri = profileBlockEl.getAttribute("data-profile-block") || profileBlockEl.getAttribute("data-actor-block");
      blockActor(iri, profileBlockEl.getAttribute("data-block-handle") || "", profileBlockEl.getAttribute("data-block-label") || "");
      return;
    }
    const profileUnblockEl = e.target.closest("[data-profile-unblock], [data-actor-unblock]");
    if (profileUnblockEl) {
      const blockId = profileUnblockEl.getAttribute("data-profile-unblock") || profileUnblockEl.getAttribute("data-actor-unblock");
      unblockActor(blockId, profileUnblockEl.getAttribute("data-block-actor") || "", profileUnblockEl.getAttribute("data-block-label") || "");
      return;
    }
    const reportEl = e.target.closest("button[data-report-target]");
    if (reportEl) {
      openReportDialog(reportEl.getAttribute("data-report-target"), reportEl.getAttribute("data-report-object") || "", reportEl.getAttribute("data-report-label") || "");
      return;
    }
    const star = pick("data-item-star");
    if (star) { const item = findItem(star); if (item) patchItem(star, { starred: !item.starred }); return; }
    const read = pick("data-item-read");
    if (read) { const item = findItem(read); if (item) patchItem(read, { unread: !item.unread }); return; }
    const ingest = pick("data-item-ingest");
    if (ingest) { openIngestDialog(ingest); return; }
    const doc = pick("data-item-doc");
    if (doc) { openDocument(doc, false); return; }
    const publish = pick("data-item-publish");
    if (publish) { openDocument(publish, true); return; }
    const warning = pick("data-open-warning");
    if (warning) { C.openWarnings.add(String(warning)); renderReader(); return; }
    const revealMedia = pick("data-reveal-media");
    if (revealMedia) { C.openMedia.add(String(revealMedia)); renderReader(); return; }
    const hideMedia = pick("data-hide-media");
    if (hideMedia) { C.openMedia.delete(String(hideMedia)); renderReader(); return; }
    const pollVote = pick("data-poll-vote");
    if (pollVote) { submitVote(pollVote); return; }
    const pollResults = pick("data-poll-results");
    if (pollResults) { C.pollResultsOpen.add(String(pollResults)); renderReader(); return; }
    const pollBack = pick("data-poll-back");
    if (pollBack) { C.pollResultsOpen.delete(String(pollBack)); renderReader(); return; }
    const viewId = pick("data-follow-view");
    if (viewId) {
      const f = ((C.following && C.following.items) || []).find((x) => String(x.id) === viewId);
      if (f && f.actor_iri) { if (Feeds) Feeds.deactivate(); C.stream = "actor"; C.actorView = { iri: f.actor_iri, name: f.display_name || f.request }; C.selectedId = null; C.detail = null; loadTimeline(true); }
      return;
    }
    const unfollowId = pick("data-unfollow");
    if (unfollowId) { unfollow(unfollowId); return; }
    if (e.target.closest("#client-load-more")) { loadTimeline(false); return; }
    if (e.target.closest("a, button, input")) return;
    const row = pick("data-item-id");
    if (row) selectItem(row);
  });

  $("panel-client").addEventListener("change", (e) => {
    const input = e.target.closest("input[data-poll-choice]");
    if (!input) return;
    const id = String(input.getAttribute("data-poll-choice") || "");
    const idx = Number(input.value);
    if (!id || !Number.isInteger(idx) || idx < 0) return;
    let set = C.pollDraftChoices.get(id);
    if (!set) {
      set = new Set();
      C.pollDraftChoices.set(id, set);
    }
    if (input.type === "radio") {
      set.clear();
      if (input.checked) set.add(idx);
    } else {
      if (input.checked) set.add(idx);
      else set.delete(idx);
    }
  });

  $("client-list").addEventListener("keydown", (e) => {
    if (e.key !== "Enter" && e.key !== " ") return;
    const row = e.target.closest("[data-item-id]");
    if (!row || e.target !== row) return;
    e.preventDefault();
    selectItem(row.getAttribute("data-item-id"));
  });

  $("client-follow-form").addEventListener("submit", (e) => {
    e.preventDefault();
    const target = $("client-follow-target").value.trim();
    if (target) follow(target);
  });

  $("form-item-ingest").addEventListener("submit", (e) => { e.preventDefault(); submitIngest(); });
  $("btn-client-refresh").addEventListener("click", () => { loadTimeline(true); loadFollowing(); });

  // Keys of the client view: j and k move in the list, s is the star.
  document.addEventListener("keydown", (e) => {
    if (C.stage !== "collect" || (Feeds && Feeds.active) || e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.target.matches("input, textarea, select") || document.querySelector("dialog[open]")) return;
    if (!C.items.length) return;
    const index = C.items.findIndex((item) => String(item.id) === String(C.selectedId));
    if (e.key === "j" || e.key === "k") {
      const next = C.items[e.key === "j" ? Math.min(C.items.length - 1, index + 1) : Math.max(0, index - 1)];
      if (next) selectItem(next.id);
    } else if (e.key === "s" && index >= 0) {
      patchItem(C.items[index].id, { starred: !C.items[index].starred });
    }
  });

  // Context menu (right click) of one document of the knowledge base view. The commands are those of the article menu in syndication_live.js.
  // The popover is "manual": the pointer release of the same right click would close an "auto" popover at once. This file closes it on a press outside, on Escape, and after a command.
  const contextMenu = $("pop-doc-context");
  const closeContextMenu = () => { if (contextMenu && contextMenu.matches(":popover-open")) contextMenu.hidePopover(); };
  $("headlines-container").addEventListener("contextmenu", (e) => {
    const row = e.target.closest("[data-row-id], [data-card-id]");
    if (!row || !contextMenu || typeof contextMenu.showPopover !== "function") return;
    e.preventDefault();
    bridge.state.activeArticleMenuDocId = row.getAttribute("data-row-id") || row.getAttribute("data-card-id");
    closeContextMenu();
    contextMenu.showPopover();
    const box = contextMenu.getBoundingClientRect();
    contextMenu.style.left = `${Math.max(4, Math.min(e.clientX, window.innerWidth - box.width - 4))}px`;
    contextMenu.style.top = `${Math.max(4, Math.min(e.clientY, window.innerHeight - box.height - 4))}px`;
    const first = contextMenu.querySelector("[role=menuitem]");
    if (first) first.focus();
  });
  if (contextMenu) {
    document.addEventListener("pointerdown", (e) => { if (!contextMenu.contains(e.target)) closeContextMenu(); });
    window.addEventListener("blur", closeContextMenu);
    contextMenu.addEventListener("click", (e) => {
      if (e.target.closest("[data-art-cmd]")) closeContextMenu();
    });
    contextMenu.addEventListener("keydown", (e) => {
      if (e.key === "Escape") { e.preventDefault(); closeContextMenu(); return; }
      if (e.key !== "ArrowDown" && e.key !== "ArrowUp") return;
      e.preventDefault();
      const items = [...contextMenu.querySelectorAll("[role=menuitem]")];
      const next = items[(items.indexOf(document.activeElement) + (e.key === "ArrowDown" ? 1 : items.length - 1)) % items.length];
      if (next) next.focus();
    });
  }

  // Command palette (HW-7): the module of the workspace, with the commands of this page.
  if (window.ClaireCommandPalette) {
    window.ClaireCommandPalette.init({
      getCommands: () => {
        const commands = [{ iconName: "graph", label: tr("nav.palette.cmd_graph"), run: () => { window.location.href = "/"; } }];
        if (IS_OWNER) {
          commands.unshift(
            { icon: "1", label: tr("synd.palette.stage_collect"), keywords: "collect timeline client", run: () => setStage("collect") },
            { icon: "2", label: tr("synd.palette.stage_ingest"), keywords: "ingest publish knowledge base", run: () => setStage("ingest") },
            { icon: "3", label: tr("synd.palette.stage_mediate"), keywords: "mediate review bridge worldview", run: () => setStage("mediate") }
          );
        }
        const apiAvail = hasApiProvider();
        commands.push({ icon: "+", label: tr("nav.palette.cmd_ingest"), meta: apiAvail ? "" : tr("nav.ingest_disabled_short"), title: apiAvail ? "" : tr("nav.ingest_disabled_no_api"), disabled: !apiAvail, run: () => { setStage("ingest"); if (bridge.openIngestModal) bridge.openIngestModal(); } });
        return commands;
      },
      getCachedDocuments: (query) => {
        const q = String(query || "").trim().toLowerCase();
        return ((bridge.curTheme() || {}).documents || []).filter((d) => !q || String(d.title || "").toLowerCase().includes(q)).slice(0, 10).map((d) => ({ id: d.id, title: d.title, source_type: d.sourceType }));
      },
      onSelectDocument: (d) => { setStage("ingest"); bridge.showDocument(bridge.state.themeId, d.id); },
      // The result of a Fediverse lookup opens in the client view of this page. The server has the answer in its memory.
      viewerAccount: IS_OWNER,
      onLookupResult: (target) => openLookup(target)
    });
    const paletteBtn = $("palettetrigger");
    if (paletteBtn && paletteBtn.dataset.paletteInit !== "1") {
      paletteBtn.dataset.paletteInit = "1";
      paletteBtn.addEventListener("click", () => window.ClaireCommandPalette.open());
    }
  }

  if (Compose) {
    Compose.init({
      findItem,
      applyItem,
      renderClient,
      ticker: bridge.ticker,
      // The quoted post of a post, when the account has it as an item.
      selectItem: (id) => selectItem(id),
      // A new note or an edit: the list and the open thread read again.
      refresh: () => { loadTimeline(true); if (C.selectedId) selectItem(C.selectedId); },
      // A deleted own note: its item is gone.
      removed: (id) => {
        const wasOpen = String(C.selectedId) === String(id);
        if (wasOpen) { C.selectedId = null; C.detail = null; }
        loadTimeline(true);
        if (!wasOpen && C.selectedId) selectItem(C.selectedId);
      }
    });
  }
  if (Feeds) Feeds.init({ setStage, renderStageBar, renderClient, stage: () => C.stage, selectTimelineItem: (id) => { renderClient(); selectItem(id); } });
  if (Mediation) Mediation.init({ onLoaded: (data) => { if (bridge.syncRoutableKbs && data && Array.isArray(data.routable_kbs)) bridge.syncRoutableKbs(data.routable_kbs); renderStageBar(); } });
  document.addEventListener("claire:api-provider-change", () => { if (C.loaded) { renderList(); renderReader(); } });
  bridge.onRender = renderStageBar;
  bridge.requestStage = (stage, opts) => setStage(stage, opts);
  bridge.onPublished = () => loadPublished().then(renderStageBar);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) pollTimeline(); });
  setInterval(pollTimeline, POLL_MS);

  const pageParams = new URLSearchParams(window.location.search);
  const requested = pageParams.get("stage");
  // A target of the Fediverse lookup in the address: `lookup` (the command palette of another page), or the names of the Activity Intents and of the subscribe template that the WebFinger document of this server gives (`object`, `uri`, `inReplyTo`; actors.ts). Each one opens the profile or the post, and the account does the action there.
  const lookupParam = ["lookup", "object", "uri", "inReplyTo"].map((name) => pageParams.get(name)).find((value) => value) || "";
  setStage(IS_OWNER && lookupParam ? "collect" : IS_OWNER && (STAGES.includes(requested) || requested === "publish") ? requested : "ingest", { keepUrl: true });
  if (IS_OWNER && lookupParam) {
    // The target leaves the address: a reload of the page does not look up again.
    const url = new URL(window.location.href);
    ["lookup", "object", "uri", "inReplyTo", "intent"].forEach((name) => url.searchParams.delete(name));
    url.searchParams.set("stage", "collect");
    window.history.replaceState(null, "", url);
    openLookup(lookupParam.trim());
  }
  if (IS_OWNER) {
    // The counts of the stage bar. The lists load when their stage opens.
    pollTimeline();
    loadPublished().then(renderStageBar);
  }
})();

/* Claire Bible — compose controls of the federation client in /syndication (FEDERATION_REMOTE_READING_DESIGN.md Sections 5.3 and 5.4, unit FP4-9).
 *
 * Rules of this file:
 * - The owner writes plain text. The server makes the HTML of the note and sanitizes it. This file never puts note HTML into the page: the body of a note shows in the sandbox frame of the reader, as each other post.
 * - The controls of an item are reply, quote, favourite, and boost. An own note has edit and delete too, and shows its counters.
 * - Each text is a catalog key (ClaireI18n). Each value from the server goes through esc().
 * - Quotes (FEP-044f, design Sections 5.4 rules 5 and 6 and 6.6 rule 5, unit FP4-9Q): an item has the control "Quote"; a post that quotes shows a link to the quoted post (the item of the timeline, or the address on its server), and an own note shows the state of its quote; the tree shows the quote requests of remote actors with approve, refuse, and revoke; the dialog sets the quote policy of a note. This file shows addresses of remote servers as text and as links only, never content of them.
 * - Mentions (owner request 2026-12-02): the dialog has the mention field of mention_field.js above the text. The content of the note is the mention line, two line breaks, and the text; an edit shows the mentions of the first paragraph as chips again. A reply starts with the author of the parent as a chip.
 * - syndication_client.js gives the item actions a place (actionsHtml), sends the clicks of the client panel here (handleClick), and gives its list functions (init).
 */
(function () {
  "use strict";

  const cfg = window.__CLAIRE_CONFIG || {};
  const I18n = window.ClaireI18n;
  if (!I18n) return;
  const ic = (name) => (window.ClaireIcons ? window.ClaireIcons.svg(name) : "");
  const tr = (key, params) => I18n.t(key, params);
  const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const $ = (id) => document.getElementById(id);
  const MF = window.ClaireMentionField || null;
  // The mention field of the dialog (made in init), and the DM recipient field.
  let mentionField = null;
  let directField = null;

  function isAvailable() {
    const c = window.__CLAIRE_CONFIG || cfg || {};
    if (c.authScope === "owner") return true;
    return Boolean(document.body && document.body.dataset && document.body.dataset.authScope === "owner");
  }
  const MAX_MEDIA = 4;
  const KNOWN_ERRORS = ["not_actor", "account_moved", "empty_content", "content_too_long", "summary_too_long", "too_many_mentions", "too_many_tags", "invalid_language", "invalid_mention", "blocked_domain", "item_not_found", "note_not_found", "invalid_quote_policy", "invalid_visibility", "invalid_kb_target", "kb_access_denied", "visibility_ceiling", "non_member_mention", "direct_recipients_required", "invalid_recipient", "quote_not_public", "boost_not_public", "max_pinned_reached", "pin_not_public", "unsupported_media_type", "invalid_image", "invalid_media_file", "file_too_large", "invalid_alt_text", "too_many_attachments", "mixed_media_kinds", "media_not_ready", "media_not_found", "media_processor_unavailable", "transcode_failed", "media_processing_timeout", "media_processing_failed", "poll_with_media", "invalid_poll", "invalid_poll_options", "invalid_poll_expiry"];
  const QUOTE_ERRORS = ["quote_not_found", "invalid_state", "object_not_found", "quote_always_permitted"];
  const QUOTE_STATES = ["pending", "approved", "refused", "revoked"];
  const VISIBILITIES = ["public", "unlisted", "followers", "direct", "kb"];
  // mode: "new", "reply", "quote", or "edit". item: the item of a reply, of a quote, or of an edit.
  const S = { mode: "new", item: null, busy: false, uploading: false, media: [], pollTimer: null, pollGen: 0, pollActive: false, pollOptions: ["", ""], pollExpiry: 86400, pollMultiple: false, opener: null, confirmDeleteId: null, kbTargets: [], kbLoaded: false, kbLoading: false, lockedKbIri: null, lockedKbLabel: null };
  // The quote requests of remote actors: requests wait for the owner, authorizations are approved.
  const Q = { requests: [], authorizations: [], pending: 0, busy: false, confirmRevokeId: null };
  let hooks = { findItem: () => null, applyItem: () => {}, renderClient: () => {}, refresh: () => {}, removed: () => {}, ticker: () => {}, selectItem: () => {}, ownActor: () => null, accountMoved: () => {} };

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
    const code = result.data && result.data.error;
    if (QUOTE_ERRORS.includes(code)) return tr(`synd.quote.error.${code}`);
    if (KNOWN_ERRORS.includes(code)) {
      return tr(`synd.compose.error.${code}`, {
        limit: (result.data && result.data.limit) || "",
        handle: (result.data && result.data.handle) || "",
        recipient: (result.data && result.data.recipient) || ""
      });
    }
    return tr("synd.error.request", { error: String(code || `HTTP ${result.status}`) });
  }

  function iriHost(iri) {
    return String(iri || "").replace(/^https?:\/\//i, "").replace(/[/?#].*$/, "");
  }

  function isOwnActorHandle(handle) {
    const actor = hooks.ownActor && hooks.ownActor();
    if (!actor || !actor.handle || !handle) return false;
    return String(actor.handle).toLowerCase() === String(handle).toLowerCase();
  }

  function worldviewLabel(kind) {
    if (kind === "real") return tr("synd.compose.kb_worldview_real");
    if (kind === "fictional") return tr("synd.compose.kb_worldview_fictional");
    return "";
  }

  function renderKbTargets() {
    const select = $("note-compose-kb");
    const meta = $("note-compose-kb-meta");
    if (!select) return;
    if (S.kbLoading) {
      select.innerHTML = `<option value="" disabled selected>${esc(tr("synd.compose.kb_loading"))}</option>`;
      select.disabled = true;
      if (meta) meta.replaceChildren();
      return;
    }
    const items = Array.isArray(S.kbTargets) ? S.kbTargets.slice() : [];
    if (S.lockedKbIri && !items.some((t) => String(t.iri) === String(S.lockedKbIri))) {
      items.unshift({
        iri: S.lockedKbIri,
        label: S.lockedKbLabel || iriHost(S.lockedKbIri) || S.lockedKbIri,
        domain: iriHost(S.lockedKbIri),
        is_local: iriHost(S.lockedKbIri) === window.location.host,
        knowledge_type: null
      });
    }
    if (!items.length) {
      select.innerHTML = `<option value="" disabled selected>${esc(tr("synd.compose.kb_empty"))}</option>`;
      select.disabled = true;
      if (meta) meta.innerHTML = `<span class="synd-note">${esc(tr("synd.compose.kb_empty"))}</span>`;
      return;
    }
    const prev = S.lockedKbIri || select.value;
    select.innerHTML = items.map((t) => {
      const scope = t.is_local ? tr("synd.compose.kb_scope_local") : tr("synd.compose.kb_scope_remote");
      const wv = worldviewLabel(t.knowledge_type);
      const suffix = [scope, t.domain || "", wv].filter(Boolean).join(" · ");
      return `<option value="${esc(t.iri)}">${esc(t.label)}${suffix ? ` (${esc(suffix)})` : ""}</option>`;
    }).join("");
    if (prev && items.some((t) => String(t.iri) === String(prev))) {
      select.value = prev;
    }
    select.disabled = S.mode === "edit" || Boolean(S.lockedKbIri);
    renderSelectedKbMeta();
  }

  function renderSelectedKbMeta() {
    const select = $("note-compose-kb");
    const meta = $("note-compose-kb-meta");
    if (!select || !meta) return;
    const chosen = (S.kbTargets || []).find((t) => String(t.iri) === String(select.value))
      || (S.lockedKbIri && String(select.value) === String(S.lockedKbIri)
        ? { iri: S.lockedKbIri, domain: iriHost(S.lockedKbIri), is_local: iriHost(S.lockedKbIri) === window.location.host, knowledge_type: null }
        : null);
    if (!chosen) { meta.replaceChildren(); return; }
    const scope = chosen.is_local ? tr("synd.compose.kb_scope_local") : tr("synd.compose.kb_scope_remote");
    const wv = worldviewLabel(chosen.knowledge_type);
    const domainPart = chosen.domain ? `${scope} · ${chosen.domain}` : scope;
    meta.innerHTML = `<span class="tt-link-dot ${chosen.is_local ? "linked" : "unlinked"}">${esc(domainPart)}</span>`
      + (wv ? `<span class="tt-link-dot unlinked">${esc(wv)}</span>` : "");
  }

  async function loadKbTargets(force) {
    if (!isAvailable() || S.kbLoading || (S.kbLoaded && !force)) return;
    S.kbLoading = true;
    renderKbTargets();
    const result = await api("GET", "/api/federation/kb-targets").catch(() => ({ ok: false, data: {} }));
    S.kbLoading = false;
    if (result.ok && result.data && Array.isArray(result.data.targets)) {
      S.kbTargets = result.data.targets;
      S.kbLoaded = true;
    }
    renderKbTargets();
  }

  function syncVisibilityUi() {
    const visSelect = $("note-compose-visibility");
    const vis = VISIBILITIES.includes(visSelect && visSelect.value) ? visSelect.value : "public";
    const directWrap = $("note-compose-direct-wrap");
    const kbWrap = $("note-compose-kb-wrap");
    const qpWrap = $("note-compose-quote-policy-wrap");
    const qpSelect = $("note-compose-quote-policy");
    const audienceNote = $("note-compose-audience-note");
    const allowQuotePolicy = vis === "public" || vis === "unlisted";
    if (directWrap) directWrap.hidden = vis !== "direct" || S.mode === "edit";
    if (kbWrap) kbWrap.hidden = vis !== "kb";
    if (qpWrap) qpWrap.hidden = !allowQuotePolicy;
    if (qpSelect) qpSelect.disabled = !allowQuotePolicy;
    if (audienceNote) audienceNote.textContent = tr(`synd.compose.note.${vis}`);
    if (vis === "kb") {
      if (!S.kbLoaded && !S.kbLoading) loadKbTargets(false);
      else renderKbTargets();
    }
  }

  function applyAudienceDefaults(mode, item, note) {
    const visSelect = $("note-compose-visibility");
    const ceilingHint = $("note-compose-ceiling-hint");
    S.lockedKbIri = null;
    S.lockedKbLabel = null;
    if (directField) directField.clear();
    if (!visSelect) return;
    Array.from(visSelect.options).forEach((opt) => { opt.disabled = false; });
    visSelect.disabled = false;
    if (ceilingHint) { ceilingHint.hidden = true; ceilingHint.textContent = ""; }
    if (mode === "edit" && note) {
      const vis = VISIBILITIES.includes(note.visibility) ? note.visibility : "public";
      visSelect.value = vis;
      visSelect.disabled = true;
      if (vis === "kb") {
        S.lockedKbIri = note.target_kb_iri || null;
        S.lockedKbLabel = note.target_kb_label || null;
      }
      if (vis !== "public" && ceilingHint) {
        ceilingHint.textContent = tr("synd.compose.ceiling.edit");
        ceilingHint.hidden = false;
      }
    } else if (mode === "reply" && item) {
      const parentVis = VISIBILITIES.includes(item.visibility) ? item.visibility : "public";
      if (parentVis === "direct") {
        visSelect.value = "direct";
        Array.from(visSelect.options).forEach((opt) => { opt.disabled = opt.value !== "direct"; });
        visSelect.disabled = true;
        if (ceilingHint) {
          ceilingHint.textContent = tr("synd.compose.ceiling.direct");
          ceilingHint.hidden = false;
        }
        if (directField) {
          if (item.author && item.author.handle && !isOwnActorHandle(item.author.handle)) directField.add(item.author.handle);
          if (item.note && Array.isArray(item.note.mentions)) {
            item.note.mentions.forEach((h) => { if (h && !isOwnActorHandle(h)) directField.add(h); });
          }
          if (Array.isArray(item.lead_mentions)) {
            item.lead_mentions.forEach((m) => { if (m && m.label && !isOwnActorHandle(m.label)) directField.add(m.label); });
          }
        }
      } else if (parentVis === "kb") {
        visSelect.value = "kb";
        Array.from(visSelect.options).forEach((opt) => { opt.disabled = opt.value !== "kb"; });
        visSelect.disabled = true;
        S.lockedKbIri = item.target_kb_iri || (item.note && item.note.target_kb_iri) || null;
        S.lockedKbLabel = item.target_kb_label || (item.note && item.note.target_kb_label) || null;
        if (ceilingHint) {
          ceilingHint.textContent = tr("synd.compose.ceiling.kb", { kb: S.lockedKbLabel || iriHost(S.lockedKbIri) || "" });
          ceilingHint.hidden = false;
        }
        loadKbTargets(true);
      } else if (parentVis === "followers") {
        visSelect.value = "followers";
        Array.from(visSelect.options).forEach((opt) => { opt.disabled = opt.value !== "followers" && opt.value !== "direct"; });
        if (ceilingHint) {
          ceilingHint.textContent = tr("synd.compose.ceiling.followers");
          ceilingHint.hidden = false;
        }
      } else if (parentVis === "unlisted") {
        visSelect.value = "unlisted";
        Array.from(visSelect.options).forEach((opt) => { opt.disabled = opt.value !== "unlisted" && opt.value !== "followers" && opt.value !== "direct"; });
        if (ceilingHint) {
          ceilingHint.textContent = tr("synd.compose.ceiling.unlisted");
          ceilingHint.hidden = false;
        }
      } else {
        visSelect.value = "public";
      }
    } else {
      visSelect.value = "public";
    }
    syncVisibilityUi();
  }

  // --- Controls of one own note ---------------------------------------------
  // The reply, the quote, the like, the boost, and the bookmark are in the interaction bar (ap_interactions.js). An own note has edit and delete too; the delete asks again in place.
  function ownControlsHtml(item) {
    if (!isAvailable() || !item || !item.note) return "";
    const button = (attr, icon, key, extra) => `<button type="button" class="synd-th-mod${extra || ""}" ${attr}="${esc(item.id)}">${ic(icon)} ${esc(tr(key))}</button>`;
    if (S.confirmDeleteId === String(item.id)) {
      return `<span class="synd-inline-confirm" role="group"><span class="synd-note">${esc(tr("synd.compose.delete_confirm"))}</span><button type="button" class="tt-btn synd-mini tt-btn-pri" data-note-delete-confirm="${esc(item.id)}">${esc(tr("common.action.confirm"))}</button><button type="button" class="tt-btn synd-mini" data-note-delete-cancel="${esc(item.id)}">${esc(tr("common.action.cancel"))}</button></span>`;
    }
    const vis = (item.note && item.note.visibility) || item.visibility || "public";
    const canPin = vis === "public" || vis === "unlisted";
    const pinned = Boolean(item.note.pinned || item.note.pinned_at != null || item.pinned);
    const pinBtn = canPin
      ? `<button type="button" class="synd-th-mod${pinned ? " is-pinned" : ""}" data-note-pin="${esc(item.id)}" data-note-pinned="${pinned ? "1" : "0"}" aria-pressed="${pinned ? "true" : "false"}">${ic("pin")} ${esc(tr(pinned ? "synd.compose.action.unpin" : "synd.compose.action.pin"))}</button>`
      : "";
    return pinBtn + button("data-note-edit", "edit", "synd.compose.action.edit") + button("data-note-delete", "trash", "synd.compose.action.delete", " is-danger");
  }

  // --- Quote of a post (unit FP4-9Q) -----------------------------------------

  // Only an HTTP address of a remote server becomes a link.
  function safeUrl(value) {
    return /^https?:\/\//i.test(String(value || "")) ? String(value) : "";
  }

  function externalLink(url, label) {
    const href = safeUrl(url);
    return href ? `<a class="tt-ext-link synd-quote-link" href="${esc(href)}" target="_blank" rel="noopener noreferrer nofollow">${esc(label || href)} ↗</a>` : `<span class="synd-quote-link">${esc(label || url)}</span>`;
  }

  // The quote of a post in the reader: a link to the quoted post, and for an own note the state of the quote. No content of the quoted post is in the page.
  function quoteHtml(item) {
    const quote = item && item.quote;
    if (!quote || !quote.iri) return "";
    const state = QUOTE_STATES.includes(quote.state) ? quote.state : "";
    const target = quote.item_id
      ? `<button type="button" class="tt-btn synd-mini" data-quote-open="${esc(quote.item_id)}">${ic("quote")} ${esc(tr("synd.quote.open_item"))}</button>`
      : externalLink(quote.iri);
    return `<div class="synd-quote" data-quote-of="${esc(item.id)}"${state ? ` data-quote-state="${esc(state)}"` : ""}><span>${ic("quote")} ${esc(tr("synd.quote.label"))}</span>${target}${state ? `<span class="synd-quote-state">${esc(tr(`synd.quote.state.${state}`))}</span>` : ""}</div>`;
  }

  // --- Quote requests of remote actors (design Section 6.6 rule 5) ------------

  function requestHtml(entry, approved) {
    const object = entry.object || {};
    const text = object.kind === "gone" ? tr("synd.quote.object_gone") : object.text || "";
    // A quote of a published document cannot be refused or revoked (always quotable).
    const buttons = object.kind === "document"
      ? ""
      : approved && Q.confirmRevokeId === String(entry.id)
      ? `<span class="synd-inline-confirm"><span class="synd-note">${esc(tr("synd.quote.revoke_confirm"))}</span><button type="button" class="tt-btn synd-mini tt-btn-pri" data-quote-revoke-confirm="${esc(entry.id)}">${esc(tr("common.action.confirm"))}</button><button type="button" class="tt-btn synd-mini" data-quote-revoke-cancel="${esc(entry.id)}">${esc(tr("common.action.cancel"))}</button></span>`
      : approved
      ? `<button type="button" class="tt-btn synd-mini" data-quote-decide="${esc(entry.id)}" data-quote-decision="revoked">${ic("block")} ${esc(tr("synd.quote.action.revoke"))}</button>`
      : `<button type="button" class="tt-btn synd-mini tt-btn-pri" data-quote-decide="${esc(entry.id)}" data-quote-decision="approved">${ic("check-circle")} ${esc(tr("synd.quote.action.approve"))}</button><button type="button" class="tt-btn synd-mini" data-quote-decide="${esc(entry.id)}" data-quote-decision="refused">${ic("close")} ${esc(tr("synd.quote.action.refuse"))}</button>`;
    return `<div class="synd-quote-request" data-quote-request="${esc(entry.id)}" data-quote-state="${esc(entry.state)}">
      <span>${esc(tr(approved ? "synd.quote.approved_text" : "synd.quote.request_text", { actor: entry.quoting_actor || "", text }))}</span>
      ${externalLink(entry.quoting_object, tr("synd.quote.quoting_link"))}
      <div class="synd-quote-request-actions">${buttons}</div>
    </div>`;
  }

  function renderQuotes() {
    const folder = $("client-quotes-folder");
    const list = $("client-quotes");
    if (!folder || !list) return;
    folder.hidden = !isAvailable() || (!Q.requests.length && !Q.authorizations.length);
    const count = $("client-quotes-count");
    if (count) count.textContent = Q.pending ? String(Q.pending) : "";
    list.innerHTML = Q.requests.map((entry) => requestHtml(entry, false)).join("") + Q.authorizations.map((entry) => requestHtml(entry, true)).join("");
  }

  async function loadQuotes() {
    if (!isAvailable() || Q.busy) return;
    Q.busy = true;
    const result = await api("GET", "/api/federation/quotes");
    Q.busy = false;
    if (!result.ok) return;
    Q.requests = Array.isArray(result.data.requests) ? result.data.requests : [];
    Q.authorizations = Array.isArray(result.data.authorizations) ? result.data.authorizations : [];
    Q.pending = (result.data.counts && result.data.counts.pending) || 0;
    renderQuotes();
  }

  async function decideQuote(id, state, confirmed) {
    if (!QUOTE_STATES.includes(state)) return;
    if (state === "revoked" && !confirmed) {
      Q.confirmRevokeId = String(id);
      renderQuotes();
      return;
    }
    Q.confirmRevokeId = null;
    const result = await api("PATCH", `/api/federation/quotes/${encodeURIComponent(id)}`, { state });
    hooks.ticker(result.ok ? tr(`synd.quote.done.${state}`) : errorText(result));
    await loadQuotes();
    if (result.ok) hooks.refresh();
  }

  // --- Inline Compose Panel -------------------------------------------------

  function stopMediaPolling() {
    S.pollGen += 1;
    if (S.pollTimer) {
      clearTimeout(S.pollTimer);
      S.pollTimer = null;
    }
  }

  function mediaKindOf(m) {
    if (m && (m.kind === "video" || m.kind === "audio" || m.kind === "image")) return m.kind;
    const mt = String((m && m.media_type) || "").toLowerCase();
    if (mt.startsWith("video/")) return "video";
    if (mt.startsWith("audio/")) return "audio";
    return "image";
  }

  function fileKindOf(file) {
    const mt = String((file && file.type) || "").toLowerCase();
    if (mt.startsWith("video/")) return "video";
    if (mt.startsWith("audio/")) return "audio";
    const name = String((file && file.name) || "").toLowerCase();
    if (/\.(mp4|webm|mov|m4v)$/.test(name)) return "video";
    if (/\.(mp3|ogg|wav|flac|opus|aac|m4a|3gp)$/.test(name)) return "audio";
    return "image";
  }

  function mediaSlotsRemaining() {
    if (S.media.some((m) => { const k = mediaKindOf(m); return k === "video" || k === "audio"; })) return 0;
    return Math.max(0, MAX_MEDIA - S.media.length);
  }

  function hasPendingMedia() {
    return S.media.some((m) => m.status === "queued" || m.status === "processing");
  }

  function hasFailedMedia() {
    return S.media.some((m) => m.status === "failed");
  }

  function fmtMediaDuration(seconds) {
    if (typeof seconds !== "number" || !Number.isFinite(seconds) || seconds <= 0) return "";
    const total = Math.round(seconds);
    const m = Math.floor(total / 60);
    const s = total % 60;
    return `${m}:${String(s).padStart(2, "0")}`;
  }

  function closePanel(restoreFocus) {
    stopMediaPolling();
    const panel = $("panel-note-compose");
    if (!panel) return;
    const isDialog = panel.tagName === "DIALOG";
    if (isDialog) {
      if (panel.open) panel.close();
      panel.hidden = true;
    } else {
      if (panel.hidden) return;
      panel.hidden = true;
    }
    const opener = S.opener;
    S.opener = null;
    if (restoreFocus && opener && opener.isConnected && typeof opener.focus === "function") opener.focus();
  }

  // The content that the route gets: the mention line and the text.
  function composedContent() {
    const text = $("note-compose-text").value;
    return mentionField ? MF.composeContent(mentionField.handles(), text) : text;
  }

  function updateCount() {
    const count = $("note-compose-count");
    if (count) count.textContent = tr("synd.compose.count", { count: composedContent().length });
  }

  // options: { mode, item, text, opener, visibility, directRecipients }. A reply starts with the author of the parent as a mention chip (or as the handle at the start of the text without the mention field), as a remote server shows a mention.
  function open(options) {
    const panel = $("panel-note-compose");
    if (!isAvailable() || !panel) return false;
    const mode = (options && options.mode) || "new";
    const item = (options && options.item) || null;
    S.mode = mode;
    S.item = item;
    S.opener = (options && options.opener) || document.activeElement;
    const note = mode === "edit" && item ? item.note : null;
    $("panel-note-compose-title").textContent = tr(`synd.compose.title.${mode}`);
    $("btn-note-compose").textContent = tr(mode === "edit" ? "synd.compose.submit_edit" : "synd.compose.submit");
    const context = $("note-compose-context");
    const author = item && item.author ? (item.author.name || item.author.handle || item.author.iri || "") : "";
    context.textContent = mode === "reply" ? tr("synd.compose.reply_to", { name: author }) : mode === "quote" ? tr("synd.compose.quote_of", { name: author }) : "";
    context.hidden = mode !== "reply" && mode !== "quote";
    let text = (options && options.text) || "";
    const parentHandle = mode === "reply" && item && item.author && item.author.handle && !item.note ? item.author.handle : "";
    if (mentionField) {
      const split = note ? MF.splitText(note.content || "") : null;
      if (split) text = split.text;
      mentionField.set(split ? split.handles : parentHandle ? [parentHandle] : []);
    } else if (note) text = note.content || "";
    else if (parentHandle) text = `${parentHandle} `;
    $("note-compose-text").value = text;
    $("note-compose-summary").value = note ? note.summary || "" : "";
    $("note-compose-language").value = note ? note.language || "" : "";
    // The quote policy of the note (design Section 5.4 rule 6): the default of a note is "public".
    const policy = $("note-compose-quote-policy");
    if (policy) policy.value = note && note.quote_policy ? note.quote_policy : "public";
    applyAudienceDefaults(mode, item, note);
    if (mode === "new" && options && options.visibility && VISIBILITIES.includes(options.visibility)) {
      const visSelect = $("note-compose-visibility");
      if (visSelect && !visSelect.disabled) {
        visSelect.value = options.visibility;
        syncVisibilityUi();
      }
      if (options.visibility === "direct" && directField && Array.isArray(options.directRecipients)) {
        options.directRecipients.forEach((h) => { if (h && !isOwnActorHandle(h)) directField.add(h); });
      }
    }
    const sens = $("note-compose-sensitive");
    if (sens) sens.checked = Boolean(note && note.sensitive);
    stopMediaPolling();
    S.media = mode === "edit" && note && Array.isArray(note.media)
      ? note.media.slice(0, MAX_MEDIA).map((m) => ({
          id: String(m.id || ""),
          kind: mediaKindOf(m),
          status: "ready",
          url: m.url || "",
          poster_url: m.poster_url || "",
          media_type: m.media_type || "",
          width: m.width || null,
          height: m.height || null,
          duration: typeof m.duration === "number" ? m.duration : null,
          blurhash: m.blurhash || null,
          alt_text: String(m.alt_text || m.name || "")
        })).filter((m) => m.id)
      : [];
    S.uploading = false;
    resetComposePoll();
    renderComposeMedia();
    renderComposePoll();
    $("note-compose-msg").textContent = "";
    syncComposeSubmitState();
    updateCount();
    panel.hidden = false;
    if (panel.tagName === "DIALOG") {
      if (!panel.open && typeof panel.showModal === "function") panel.showModal();
    }
    const readerPane = $("client-reader-pane");
    if (readerPane && typeof readerPane.scrollTo === "function") readerPane.scrollTo({ top: 0 });
    const area = $("note-compose-text");
    area.focus();
    area.setSelectionRange(area.value.length, area.value.length);
    return true;
  }

  function syncComposeSubmitState() {
    const submitBtn = $("btn-note-compose");
    if (submitBtn) submitBtn.disabled = S.busy || S.uploading || hasPendingMedia() || hasFailedMedia();
  }

  function mediaErrorMessage(code) {
    if (code && KNOWN_ERRORS.includes(code)) return tr(`synd.compose.error.${code}`, { limit: "" });
    return tr("synd.compose.error.media_processing_failed");
  }

  function resetComposePoll() {
    S.pollActive = false;
    S.pollOptions = ["", ""];
    S.pollExpiry = 86400;
    S.pollMultiple = false;
  }

  function renderComposePoll() {
    const section = $("note-compose-poll-section");
    const toggleBtn = $("btn-note-compose-poll");
    const box = $("note-compose-poll-box");
    const list = $("note-compose-poll-options");
    const addOptBtn = $("btn-note-compose-poll-add");
    const expiryEl = $("note-compose-poll-expiry");
    const multEl = $("note-compose-poll-multiple");
    const addMediaBtn = $("btn-note-compose-media");
    if (addMediaBtn) addMediaBtn.disabled = S.uploading || S.pollActive || mediaSlotsRemaining() <= 0;
    if (!section) return;
    const isEdit = S.mode === "edit";
    section.hidden = isEdit;
    if (toggleBtn) {
      toggleBtn.disabled = isEdit || S.uploading || S.media.length > 0;
      toggleBtn.setAttribute("aria-pressed", S.pollActive ? "true" : "false");
      toggleBtn.textContent = tr(S.pollActive ? "synd.compose.poll_remove" : "synd.compose.poll_add");
    }
    if (box) box.hidden = isEdit || !S.pollActive;
    if (!isEdit && S.pollActive && list) {
      list.innerHTML = S.pollOptions.map((opt, idx) => {
        const rm = S.pollOptions.length > 2
          ? `<button type="button" class="tt-btn synd-mini" data-compose-poll-remove="${idx}" aria-label="${esc(tr("synd.compose.poll_option_remove"))}">${ic("close")}</button>`
          : "";
        return `<div class="synd-compose-poll-row"><input type="text" class="tt-search" maxlength="50" data-compose-poll-option="${idx}" value="${esc(opt)}" placeholder="${esc(tr("synd.compose.poll_option_placeholder", { n: idx + 1 }))}"/>${rm}</div>`;
      }).join("");
    } else if (list && !S.pollActive) {
      list.replaceChildren();
    }
    if (addOptBtn) addOptBtn.disabled = S.pollOptions.length >= 4;
    if (expiryEl) expiryEl.value = String(S.pollExpiry);
    if (multEl) multEl.checked = Boolean(S.pollMultiple);
  }

  function renderComposeMedia() {
    const list = $("note-compose-media-list");
    const addBtn = $("btn-note-compose-media");
    if (addBtn) addBtn.disabled = S.uploading || S.pollActive || mediaSlotsRemaining() <= 0;
    const pollToggle = $("btn-note-compose-poll");
    if (pollToggle) pollToggle.disabled = S.mode === "edit" || S.uploading || S.media.length > 0;
    syncComposeSubmitState();
    if (!list) return;
    if (!S.media.length) { list.replaceChildren(); return; }
    list.innerHTML = S.media.map((m) => {
      const kind = mediaKindOf(m);
      const previewUrl = kind === "video" ? m.poster_url : m.url;
      const safeUrl = /^(\/|https?:\/\/)/i.test(String(previewUrl || "")) ? previewUrl : "";
      const thumb = kind === "image"
        ? (safeUrl ? `<img class="synd-compose-media-thumb" src="${esc(safeUrl)}" alt=""/>` : `<div class="synd-compose-media-thumb-icon">${ic("image")}</div>`)
        : kind === "video"
          ? (safeUrl ? `<img class="synd-compose-media-thumb" src="${esc(safeUrl)}" alt=""/>` : `<div class="synd-compose-media-thumb-icon">${ic("film")}</div>`)
          : `<div class="synd-compose-media-thumb-icon">${ic("mic")}</div>`;
      const dur = fmtMediaDuration(m.duration);
      const meta = [m.width && m.height ? `${m.width}×${m.height}` : "", dur, m.media_type || ""].filter(Boolean).join(" · ");
      const statusText = m.status === "queued" || m.status === "processing"
        ? `<small class="synd-compose-media-status">${esc(tr("synd.compose.media_processing"))}</small>`
        : m.status === "failed"
          ? `<small class="synd-compose-media-status">${esc(mediaErrorMessage(m.error))}</small>`
          : "";
      return `<div class="cl-compose-media-item" data-compose-media-item="${esc(m.id)}" data-media-status="${esc(m.status || "ready")}">
        ${thumb}
        <label><span>${esc(tr("synd.compose.media_alt_label"))}${meta ? ` <small class="synd-note">(${esc(meta)})</small>` : ""}</span><input type="text" class="tt-search" maxlength="1500" data-compose-media-alt="${esc(m.id)}" value="${esc(m.alt_text || "")}" placeholder="${esc(tr("synd.compose.media_alt_placeholder"))}"/>${statusText}</label>
        <button type="button" class="tt-btn synd-mini" data-compose-media-remove="${esc(m.id)}" aria-label="${esc(tr("synd.compose.media_remove"))}">${ic("close")}</button>
      </div>`;
    }).join("");
  }

  function scheduleMediaPolling() {
    if (S.pollTimer || !hasPendingMedia()) return;
    const gen = S.pollGen;
    S.pollTimer = setTimeout(async () => {
      S.pollTimer = null;
      const panel = $("panel-note-compose");
      if (S.pollGen !== gen || !panel || panel.hidden) return;
      const pending = S.media.filter((m) => m.status === "queued" || m.status === "processing");
      for (const item of pending) {
        if (S.pollGen !== gen) return;
        const result = await api("GET", `/api/federation/media/${encodeURIComponent(item.id)}`);
        if (S.pollGen !== gen) return;
        if (result.ok && result.data && result.data.media) {
          const idx = S.media.findIndex((m) => String(m.id) === String(item.id));
          if (idx >= 0) {
            const alt = S.media[idx].alt_text;
            S.media[idx] = Object.assign({}, S.media[idx], result.data.media, { alt_text: alt });
            if (S.media[idx].status === "failed") {
              const msg = $("note-compose-msg");
              if (msg) msg.textContent = mediaErrorMessage(S.media[idx].error);
            }
          }
        }
      }
      renderComposeMedia();
      if (hasPendingMedia()) scheduleMediaPolling();
    }, 900);
  }

  async function uploadComposeFiles(files) {
    const msg = $("note-compose-msg");
    if (S.pollActive) {
      if (msg) msg.textContent = tr("synd.compose.error.poll_with_media");
      return;
    }
    const picked = Array.from(files || []);
    if (!picked.length) return;
    if (mediaSlotsRemaining() <= 0) {
      if (msg) msg.textContent = tr("synd.compose.error.too_many_attachments");
      return;
    }
    const existingHasImage = S.media.some((m) => mediaKindOf(m) === "image");
    const firstKind = fileKindOf(picked[0]);
    if (existingHasImage && firstKind !== "image") {
      if (msg) msg.textContent = tr("synd.compose.error.mixed_media_kinds");
      return;
    }
    let batch;
    if (firstKind === "video" || firstKind === "audio") {
      if (S.media.length > 0) {
        if (msg) msg.textContent = tr("synd.compose.error.mixed_media_kinds");
        return;
      }
      if (picked.length > 1) {
        if (msg) msg.textContent = tr("synd.compose.error.too_many_attachments");
        return;
      }
      batch = picked.slice(0, 1);
    } else {
      if (picked.some((f) => fileKindOf(f) !== "image")) {
        if (msg) msg.textContent = tr("synd.compose.error.mixed_media_kinds");
        return;
      }
      batch = picked.slice(0, mediaSlotsRemaining());
    }
    S.uploading = true;
    renderComposeMedia();
    if (msg) msg.textContent = tr("synd.compose.media_uploading");
    for (const file of batch) {
      if (mediaSlotsRemaining() <= 0) break;
      const fd = new FormData();
      fd.append("file", file);
      const resp = await fetch("/api/federation/media", { method: "POST", credentials: "same-origin", headers: { Accept: "application/json" }, body: fd }).catch(() => null);
      if (!resp) {
        if (msg) msg.textContent = tr("synd.error.request", { error: "network_error" });
        continue;
      }
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok || !data || !data.media) {
        const text = errorText({ ok: false, status: resp.status, data });
        if (msg) msg.textContent = text;
        if (data && data.error === "account_moved") { hooks.accountMoved(text); hooks.ticker(text); }
        continue;
      }
      S.media.push(Object.assign({ alt_text: "", status: "ready" }, data.media));
      if (msg) msg.textContent = data.media.status === "queued" || data.media.status === "processing" ? tr("synd.compose.media_processing") : "";
    }
    S.uploading = false;
    renderComposeMedia();
    if (hasPendingMedia()) scheduleMediaPolling();
  }

  function ensureComposeMediaControls() {
    const form = $("form-note-compose");
    const msg = $("note-compose-msg");
    if (!form || !msg || $("note-compose-media-section")) return;
    const mediaSection = document.createElement("div");
    mediaSection.id = "note-compose-media-section";
    mediaSection.className = "cl-compose-media";
    mediaSection.innerHTML = `<div class="synd-compose-media-bar">
        <button type="button" id="btn-note-compose-media" class="tt-btn synd-mini">${ic("image")} ${esc(tr("synd.compose.media_add"))}</button>
        <span class="synd-note">${esc(tr("synd.compose.media_hint"))}</span>
        <input id="note-compose-media-file" type="file" accept="image/png,image/jpeg,image/webp,image/gif,image/avif,image/heic,image/heif,.avif,.heic,.heif,video/mp4,video/webm,video/quicktime,video/x-m4v,.m4v,audio/mpeg,audio/ogg,audio/wav,audio/x-wav,audio/flac,audio/opus,audio/aac,audio/mp4,audio/3gpp,.mp3,.m4a" multiple hidden/>
      </div>
      <div id="note-compose-media-list" class="cl-compose-media"></div>
      <label class="synd-layer-check-row" for="note-compose-sensitive"><input id="note-compose-sensitive" type="checkbox"/> <span>${esc(tr("synd.compose.sensitive_label"))}</span></label>`;
    form.insertBefore(mediaSection, msg);
    const pollSection = document.createElement("div");
    pollSection.id = "note-compose-poll-section";
    pollSection.className = "synd-compose-poll";
    pollSection.innerHTML = `<div class="synd-compose-media-bar">
        <button type="button" id="btn-note-compose-poll" class="tt-btn synd-mini" aria-pressed="false">${esc(tr("synd.compose.poll_add"))}</button>
      </div>
      <div id="note-compose-poll-box" class="synd-compose-poll-box" hidden>
        <div id="note-compose-poll-options" class="synd-compose-poll-options"></div>
        <div class="synd-compose-poll-settings">
          <button type="button" id="btn-note-compose-poll-add" class="tt-btn synd-mini">${ic("plus")} ${esc(tr("synd.compose.poll_option_add"))}</button>
          <label class="synd-compose-poll-expiry" for="note-compose-poll-expiry"><span>${esc(tr("synd.compose.poll_expiry_label"))}</span><select id="note-compose-poll-expiry" class="tt-search"><option value="300">${esc(tr("synd.compose.poll_expiry.300"))}</option><option value="1800">${esc(tr("synd.compose.poll_expiry.1800"))}</option><option value="3600">${esc(tr("synd.compose.poll_expiry.3600"))}</option><option value="21600">${esc(tr("synd.compose.poll_expiry.21600"))}</option><option value="86400">${esc(tr("synd.compose.poll_expiry.86400"))}</option><option value="259200">${esc(tr("synd.compose.poll_expiry.259200"))}</option><option value="604800">${esc(tr("synd.compose.poll_expiry.604800"))}</option></select></label>
          <label class="synd-layer-check-row" for="note-compose-poll-multiple"><input id="note-compose-poll-multiple" type="checkbox"/> <span>${esc(tr("synd.compose.poll_multiple_label"))}</span></label>
        </div>
      </div>`;
    form.insertBefore(pollSection, msg);
    const pollToggle = $("btn-note-compose-poll");
    if (pollToggle) {
      pollToggle.addEventListener("click", () => {
        if (S.mode === "edit" || S.uploading) return;
        if (S.media.length > 0) {
          msg.textContent = tr("synd.compose.error.poll_with_media");
          return;
        }
        S.pollActive = !S.pollActive;
        if (S.pollActive && (!S.pollOptions.length || S.pollOptions.length < 2)) S.pollOptions = ["", ""];
        msg.textContent = "";
        renderComposePoll();
      });
    }
    const pollAddOpt = $("btn-note-compose-poll-add");
    if (pollAddOpt) {
      pollAddOpt.addEventListener("click", () => {
        if (S.pollOptions.length >= 4) return;
        S.pollOptions.push("");
        renderComposePoll();
      });
    }
    const pollOpts = $("note-compose-poll-options");
    if (pollOpts) {
      pollOpts.addEventListener("input", (ev) => {
        const optEl = ev.target.closest("[data-compose-poll-option]");
        if (!optEl) return;
        const idx = Number(optEl.getAttribute("data-compose-poll-option"));
        if (Number.isInteger(idx) && idx >= 0 && idx < S.pollOptions.length) S.pollOptions[idx] = optEl.value;
      });
      pollOpts.addEventListener("click", (ev) => {
        const rm = ev.target.closest("[data-compose-poll-remove]");
        if (!rm || S.pollOptions.length <= 2) return;
        const idx = Number(rm.getAttribute("data-compose-poll-remove"));
        if (Number.isInteger(idx) && idx >= 0 && idx < S.pollOptions.length) {
          S.pollOptions.splice(idx, 1);
          renderComposePoll();
        }
      });
    }
    const pollExpiryEl = $("note-compose-poll-expiry");
    if (pollExpiryEl) pollExpiryEl.addEventListener("change", () => { S.pollExpiry = Number(pollExpiryEl.value) || 86400; });
    const pollMultEl = $("note-compose-poll-multiple");
    if (pollMultEl) pollMultEl.addEventListener("change", () => { S.pollMultiple = Boolean(pollMultEl.checked); });
    const fileInput = $("note-compose-media-file");
    const addBtn = $("btn-note-compose-media");
    if (addBtn && fileInput) {
      addBtn.addEventListener("click", () => { if (!S.uploading && !S.pollActive && mediaSlotsRemaining() > 0) fileInput.click(); });
      fileInput.addEventListener("change", () => {
        const picked = fileInput.files;
        if (picked && picked.length) uploadComposeFiles(picked).then(() => { fileInput.value = ""; });
      });
    }
    const list = $("note-compose-media-list");
    if (list) {
      list.addEventListener("input", (ev) => {
        const altInput = ev.target.closest("[data-compose-media-alt]");
        if (!altInput) return;
        const id = altInput.getAttribute("data-compose-media-alt");
        const entry = S.media.find((m) => String(m.id) === String(id));
        if (entry) entry.alt_text = altInput.value;
      });
      list.addEventListener("click", (ev) => {
        const rm = ev.target.closest("[data-compose-media-remove]");
        if (!rm) return;
        const id = rm.getAttribute("data-compose-media-remove");
        S.media = S.media.filter((m) => String(m.id) !== String(id));
        if (!hasPendingMedia()) stopMediaPolling();
        renderComposeMedia();
      });
    }
  }

  async function submit() {
    if (S.busy || S.uploading) return;
    if (hasPendingMedia()) {
      const msgEl = $("note-compose-msg");
      if (msgEl) msgEl.textContent = tr("synd.compose.error.media_not_ready");
      return;
    }
    if (hasFailedMedia()) {
      const msgEl = $("note-compose-msg");
      if (msgEl) msgEl.textContent = tr("synd.compose.error.media_processing_failed");
      return;
    }
    if (mentionField && !mentionField.commit()) return;
    const visSelect = $("note-compose-visibility");
    const vis = VISIBILITIES.includes(visSelect && visSelect.value) ? visSelect.value : "public";
    let directRecipients = [];
    let targetKbIri = "";
    if (S.mode !== "edit") {
      if (vis === "direct") {
        if (directField && !directField.commit()) return;
        directRecipients = directField ? directField.handles() : [];
        if (!directRecipients.length) {
          const msgEl = $("note-compose-msg");
          if (msgEl) msgEl.textContent = tr("synd.compose.error.direct_recipients_required");
          if (directField) directField.focus();
          return;
        }
      } else if (vis === "kb") {
        targetKbIri = ($("note-compose-kb") && $("note-compose-kb").value) || S.lockedKbIri || "";
        if (!targetKbIri) {
          const msgEl = $("note-compose-msg");
          if (msgEl) msgEl.textContent = tr("synd.compose.error.invalid_kb_target");
          return;
        }
      }
    }
    const content = composedContent();
    const summary = $("note-compose-summary").value.trim();
    const language = $("note-compose-language").value.trim();
    const policy = $("note-compose-quote-policy") ? $("note-compose-quote-policy").value : "";
    const sensitive = $("note-compose-sensitive") ? Boolean($("note-compose-sensitive").checked) : false;
    const msg = $("note-compose-msg");
    const button = $("btn-note-compose");
    S.busy = true;
    button.disabled = true;
    msg.textContent = tr("synd.compose.sending");
    const mediaIds = S.media.map((m) => m.id);
    const mediaAlts = {};
    let hasAlt = false;
    S.media.forEach((m) => {
      const alt = String(m.alt_text || "").trim();
      if (alt) { mediaAlts[m.id] = alt; hasAlt = true; }
    });
    let result;
    if (S.mode === "edit" && S.item && S.item.note) {
      const note = S.item.note;
      const body = { content, summary: summary || null };
      if (language) body.language = language;
      if (policy && (!note.visibility || note.visibility === "public" || note.visibility === "unlisted")) body.quote_policy = policy;
      if (sensitive || note.sensitive) body.sensitive = sensitive;
      if (mediaIds.length || (Array.isArray(note.media) && note.media.length)) {
        body.media_ids = mediaIds;
        if (hasAlt) body.media_alts = mediaAlts;
      }
      result = await api("PATCH", `/api/federation/notes/${encodeURIComponent(S.item.note.id)}`, body);
    } else {
      const body = { content };
      if (summary) body.summary = summary;
      if (language) body.language = language;
      if (policy && (vis === "public" || vis === "unlisted")) body.quote_policy = policy;
      if (vis !== "public") body.visibility = vis;
      if (vis === "direct") body.direct_recipients = directRecipients;
      if (vis === "kb") body.target_kb_iri = targetKbIri;
      if (sensitive) body.sensitive = true;
      if (mediaIds.length) {
        body.media_ids = mediaIds;
        if (hasAlt) body.media_alts = mediaAlts;
      }
      if (S.pollActive) {
        if (mediaIds.length) {
          S.busy = false;
          button.disabled = false;
          msg.textContent = tr("synd.compose.error.poll_with_media");
          return;
        }
        const pollOpts = S.pollOptions.map((o) => String(o || "").trim()).filter(Boolean);
        if (pollOpts.length < 2 || pollOpts.length > 4 || pollOpts.some((o) => o.length > 50) || new Set(pollOpts).size !== pollOpts.length) {
          S.busy = false;
          button.disabled = false;
          msg.textContent = tr("synd.compose.error.invalid_poll_options");
          return;
        }
        body.poll = { options: pollOpts, expires_in: Number(S.pollExpiry) || 86400, multiple: Boolean(S.pollMultiple) };
      }
      if (S.mode === "reply" && S.item) body.in_reply_to = String(S.item.id);
      // A quote: the server sends the request to the author of the quoted post, and the quote waits for the approval.
      if (S.mode === "quote" && S.item) body.quote_of = String(S.item.id);
      result = await api("POST", "/api/federation/notes", body);
    }
    S.busy = false;
    button.disabled = false;
    if (!result.ok) {
      const text = errorText(result);
      msg.textContent = text;
      if (result.data && result.data.error === "account_moved") {
        hooks.accountMoved(text);
        hooks.ticker(text);
      }
      return;
    }
    closePanel(false);
    hooks.ticker(tr(S.mode === "edit" ? "synd.compose.edited_done" : "synd.compose.sent"));
    hooks.refresh();
  }

  async function togglePin(item) {
    if (!item || !item.note || S.busy) return;
    const vis = item.note.visibility || item.visibility || "public";
    if (vis !== "public" && vis !== "unlisted") return;
    const currentlyPinned = Boolean(item.note.pinned || item.note.pinned_at != null || item.pinned);
    const method = currentlyPinned ? "DELETE" : "POST";
    const result = await api(method, `/api/federation/notes/${encodeURIComponent(item.note.id)}/pin`);
    if (!result.ok) {
      const text = errorText(result);
      if (result.data && result.data.error === "account_moved") hooks.accountMoved(text);
      hooks.ticker(text);
      hooks.renderClient();
      return;
    }
    const nextNote = result.data && result.data.note
      ? Object.assign({}, item.note, result.data.note)
      : Object.assign({}, item.note, {
          pinned: !currentlyPinned,
          pinned_at: currentlyPinned ? null : (result.data && result.data.pinned_at != null ? result.data.pinned_at : Date.now() / 1000)
        });
    hooks.applyItem(Object.assign({}, item, { note: nextNote, pinned: Boolean(nextNote.pinned || nextNote.pinned_at != null) }));
    hooks.renderClient();
    hooks.ticker(tr(currentlyPinned ? "synd.compose.unpinned_done" : "synd.compose.pinned_done"));
    hooks.refresh();
  }

  async function removeNote(item) {
    if (!item || !item.note) return;
    S.confirmDeleteId = null;
    const result = await api("DELETE", `/api/federation/notes/${encodeURIComponent(item.note.id)}`);
    if (!result.ok) {
      const text = errorText(result);
      if (result.data && result.data.error === "account_moved") hooks.accountMoved(text);
      hooks.ticker(text);
      hooks.renderClient();
      return;
    }
    hooks.ticker(tr("synd.compose.deleted"));
    hooks.removed(item.id);
  }

  // A click in the client panel. Returns true when the click was a control of this file.
  function handleClick(e) {
    if (!isAvailable()) return false;
    const pick = (name) => { const el = e.target.closest(`[${name}]`); return el ? el.getAttribute(name) : null; };
    const quoted = pick("data-quote-open");
    if (quoted) { hooks.selectItem(quoted); return true; }
    const decide = e.target.closest("[data-quote-decide]");
    if (decide) { decideQuote(decide.getAttribute("data-quote-decide"), decide.getAttribute("data-quote-decision"), false); return true; }
    const revokeConfirm = pick("data-quote-revoke-confirm");
    if (revokeConfirm) { decideQuote(revokeConfirm, "revoked", true); return true; }
    if (pick("data-quote-revoke-cancel")) { Q.confirmRevokeId = null; renderQuotes(); return true; }
    const pinId = pick("data-note-pin");
    if (pinId) { togglePin(hooks.findItem(pinId)); return true; }
    const edit = pick("data-note-edit");
    if (edit) { open({ mode: "edit", item: hooks.findItem(edit), opener: e.target.closest("button") }); return true; }
    const del = pick("data-note-delete");
    if (del) { S.confirmDeleteId = String(del); hooks.renderClient(); return true; }
    const delConfirm = pick("data-note-delete-confirm");
    if (delConfirm) { removeNote(hooks.findItem(delConfirm)); return true; }
    if (pick("data-note-delete-cancel")) { S.confirmDeleteId = null; hooks.renderClient(); return true; }
    return false;
  }

  function init(given) {
    hooks = Object.assign(hooks, given || {});
    ensureComposeMediaControls();
    const avail = isAvailable();
    const mentionHost = $("note-compose-mentions");
    if (MF && mentionHost && avail && (!mentionField || !mentionHost.contains(mentionField.element))) {
      mentionField = MF.create({ host: mentionHost, t: tr, onChange: () => { updateCount(); const m = $("note-compose-msg"); if (m) m.textContent = ""; } });
    }
    const directHost = $("note-compose-direct-mentions");
    if (MF && directHost && avail && (!directField || !directHost.contains(directField.element))) {
      directField = MF.create({ host: directHost, t: tr, onChange: () => { const m = $("note-compose-msg"); if (m) m.textContent = ""; } });
      directField.element.className = "synd-direct-field";
      const labelEl = directField.element.querySelector(".mention-field-label");
      if (labelEl) labelEl.textContent = tr("synd.compose.direct_recipients_label");
      directField.input.placeholder = tr("synd.compose.direct_recipients_placeholder");
    }
    const panel = $("panel-note-compose");
    if (panel && panel.dataset.composeBound !== "1") {
      panel.dataset.composeBound = "1";
      const visSelect = $("note-compose-visibility");
      if (visSelect) visSelect.addEventListener("change", () => { const m = $("note-compose-msg"); if (m) m.textContent = ""; syncVisibilityUi(); });
      const kbSelect = $("note-compose-kb");
      if (kbSelect) kbSelect.addEventListener("change", () => { const m = $("note-compose-msg"); if (m) m.textContent = ""; renderSelectedKbMeta(); });
      panel.querySelectorAll("[data-close-compose]").forEach((el) => el.addEventListener("click", () => closePanel(true)));
      if (panel.tagName === "DIALOG") {
        panel.addEventListener("close", () => {
          stopMediaPolling();
          panel.hidden = true;
          const opener = S.opener;
          S.opener = null;
          if (opener && opener.isConnected && typeof opener.focus === "function") opener.focus();
        });
        // Fallback backdrop dismiss for browsers without native closedby="any".
        panel.addEventListener("click", (e) => {
          if (e.target !== panel) return;
          const r = panel.getBoundingClientRect();
          const inside = e.clientX >= r.left && e.clientX <= r.right && e.clientY >= r.top && e.clientY <= r.bottom;
          if (!inside) closePanel(true);
        });
      } else {
        panel.addEventListener("keydown", (e) => {
          if (e.key === "Escape") {
            e.preventDefault();
            closePanel(true);
          }
        });
      }
      const form = $("form-note-compose");
      if (form) form.addEventListener("submit", (e) => { e.preventDefault(); submit(); });
      const area = $("note-compose-text");
      // A change of the text removes the message of the last attempt.
      if (area) area.addEventListener("input", () => { updateCount(); const m = $("note-compose-msg"); if (m) m.textContent = ""; });
    }
    const button = $("btn-note-new");
    if (button) {
      button.hidden = !avail;
      if (button.dataset.composeNewBound !== "1") {
        button.dataset.composeNewBound = "1";
        button.addEventListener("click", () => open({ mode: "new", opener: button }));
      }
    }
    if ($("client-quotes-folder")) loadQuotes();
  }

  window.ClaireSyndicationCompose = {
    get available() { return isAvailable(); },
    init,
    ownControlsHtml,
    handleClick,
    open,
    close: closePanel,
    quoteHtml,
    loadQuotes
  };
})();

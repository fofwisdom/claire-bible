/* --- Claire Bible: the 의견 tab of the Silvercord page (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.11 D, phase E7b) --- */
// The tab asks for the opinions only when the reader opens it (rule D7). The text of a remote post comes as data: paragraphs of text segments and http/https links. This file makes text nodes and links from them and never puts the markup of a remote server into the page (rule D2).
(function () {
  "use strict";

  // Levels of the reply tree on the page; a deeper level gets a link to the post on its server (rule D1).
  var MAX_DEPTH = 4;
  // The page asks again at most this number of times while a fetch runs (rule B6).
  var MAX_POLLS = 10;
  var LINK_REL = "nofollow noopener noreferrer";
  var LANG_RE = /^[A-Za-z]{2,3}(-[A-Za-z0-9]{1,8})*$/;

  function make(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = String(text);
    return node;
  }

  function webUrl(value) {
    var text = String(value || "");
    return /^https?:\/\//i.test(text) ? text : null;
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

  function link(href, cls, text) {
    var url = webUrl(href);
    if (url === null) return make("span", cls, text);
    var a = make("a", cls, text);
    a.href = url;
    a.rel = LINK_REL;
    return a;
  }

  // lead_mentions: the mentions at the start of the first paragraph of the post (federation/lead_mentions.py). They show as a row of chips above the text (mention_field.js, owner request 2026-12-02), and above a closed content warning too (owner decision 2026-12-02). Null when the post has no row.
  function mentionRowNode(opinion, rtr) {
    return Array.isArray(opinion.lead_mentions) && opinion.lead_mentions.length && window.ClaireMentionField ? window.ClaireMentionField.rowNode(opinion.lead_mentions, rtr) : null;
  }

  // The paragraphs of one post: each segment is {text} or {text, href}; a segment "\n" is a line break.
  function bodyNode(opinion) {
    var body = make("div", "op-post-body cb-prose");
    body.setAttribute("lang", opinion.language && LANG_RE.test(String(opinion.language)) ? String(opinion.language) : "");
    (Array.isArray(opinion.text) ? opinion.text : []).forEach(function (paragraph) {
      var p = make("p");
      (Array.isArray(paragraph) ? paragraph : []).forEach(function (segment) {
        var text = String((segment && segment.text) || "");
        if (segment && segment.href) p.appendChild(link(segment.href, isBareUrlText(text) ? "cb-prose-url" : "", text));
        else if (text === "\n") p.appendChild(document.createElement("br"));
        else p.appendChild(document.createTextNode(text));
      });
      body.appendChild(p);
    });
    return body;
  }

  // The nodes of HTML that the code of this server made, or that the server cleaned. The markup of a post of another server never comes here (rule D2).
  function htmlNodes(html) {
    var holder = document.createElement("template");
    holder.innerHTML = String(html || "");
    return holder.content;
  }

  // The translation controls of a page (translation.js, FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md unit FNU4). A Silvercord page has more than one part with a control: the document or the note of the page, and each opinion. ClaireTranslation has one onChange function and gets the clicks of the page. This object connects them one time and tells each change to all parts.
  var translation = (function () {
    var listeners = [];
    var ready = null;
    return {
      // listener(object, part) runs at each change of a translation. The answer resolves to ClaireTranslation when the translation state of the reader is known, or to null on a page without the module.
      connect: function (listener) {
        var api = window.ClaireTranslation;
        // Only a viewer with an account gets a translation: the server puts this mark into the page for such a viewer. A visitor sends no request for the translation state.
        if (!api || !document.querySelector('meta[name="claire-viewer-account"]')) return Promise.resolve(null);
        listeners.push(listener);
        if (ready === null) {
          api.configure({ onChange: function (object, part) { listeners.forEach(function (fn) { fn(object, part); }); } });
          document.addEventListener("click", function (event) { api.handleClick(event); });
          ready = api.load().then(function () { return api; });
        }
        return ready;
      },
      // Puts the HTML of a control (ClaireTranslation.controlHtml) into its host element; an empty text hides the host. Each change makes new nodes. Thus, when the focus was in the host, it goes to the button of the new control. While a request runs, the control has no button, and the host holds the focus.
      show: function (host, html) {
        var focused = host.contains(document.activeElement);
        host.tabIndex = -1;
        host.replaceChildren(htmlNodes(html));
        host.hidden = !html;
        if (focused && html) (host.querySelector(".tr-btn") || host).focus({ preventScroll: true });
      }
    };
  })();

  function create(opts) {
    var root = opts.root;
    var url = opts.url;
    var rtr = opts.rtr;
    var live = opts.live;
    var reduceMotion = window.matchMedia ? window.matchMedia("(prefers-reduced-motion: reduce)") : null;
    var state = { started: false, phase: "loading", data: null, known: null, fresh: {}, polls: 0, timer: null, running: false, items: {} };
    var composeState = null;
    var frameState = null;
    // ClaireTranslation after the translation state of the reader is known. Null before that time, and on a page without the module.
    var tr = null;

    function announce(text) {
      if (!live) return;
      live.textContent = "";
      // A new text node after an empty one makes each screen reader read the message.
      window.setTimeout(function () { live.textContent = text; }, 50);
    }

    function postNode(opinion) {
      var article = make("article", "op-post");
      article.dataset.iri = String(opinion.iri || "");
      if (state.fresh[opinion.iri]) article.classList.add("is-new");
      var meta = make("header", "op-post-meta");
      var author = opinion.author || {};
      meta.appendChild(link(author.iri, "op-post-author", author.name || author.handle || author.iri || ""));
      if (author.handle) meta.appendChild(make("span", "op-post-handle", author.handle));
      var originKind = opinion.origin_kind || (opinion.local ? "local" : "");
      if (originKind === "local") meta.appendChild(make("span", "chip-pill", rtr("share.sc.op_local_badge")));
      else if (originKind === "claire") meta.appendChild(make("span", "chip-pill", rtr("share.sc.op_origin_claire")));
      else if (originKind === "remote") meta.appendChild(make("span", "chip-pill", rtr("share.sc.op_origin_remote")));
      if (state.fresh[opinion.iri]) meta.appendChild(make("span", "op-new-mark", rtr("share.sc.op_new_mark")));
      var timeEl = typeof opinion.published === "number" && window.ClaireTime ? window.ClaireTime.element(opinion.published, "dateTime") : null;
      if (timeEl !== null) {
        var timeLink = link(opinion.url || opinion.iri, "op-post-time", "");
        timeLink.appendChild(timeEl);
        meta.appendChild(timeLink);
      }
      if (opinion.hidden) {
        article.classList.add("is-hidden");
        meta.appendChild(make("span", "chip-pill", rtr("share.sc.op_hidden_badge")));
      }
      article.appendChild(meta);
      article.appendChild(textNode(opinion, false));
      var actions = make("div", "op-post-actions");
      // RD30: an opinion of an account of this server has the same controls as an opinion of another server.
      if (!opinion.hidden && state.data && state.data.actions) clientButtons(opinion, article).forEach(function (btn) { actions.appendChild(btn); });
      if (opinion.frame_url && /^(\/|https?:\/\/)/i.test(String(opinion.frame_url))) actions.appendChild(frameButton(opinion, article));
      if (state.data && state.data.moderation && opinion.hideable) actions.appendChild(moderationButton(opinion));
      if (actions.childElementCount > 0) article.appendChild(actions);
      return article;
    }

    // The text part of one opinion: the mention row, the content warning, the body, and the translation control. While a translation shows, the body has the translated paragraphs and the content warning has the translated text; the mention row does not change. `open`: the content warning is open.
    function textNode(opinion, open) {
      var box = make("div", "op-post-text");
      var fields = tr ? tr.fieldsFor(String(opinion.iri || ""), "post") : null;
      var body = bodyNode(fields ? { text: fields.segments, language: fields.target_language } : opinion);
      var row = mentionRowNode(opinion, rtr);
      if (row) box.appendChild(row);
      if (opinion.summary || opinion.sensitive) {
        // A content warning stays closed until the reader opens it (rule D3).
        var details = make("details", "op-cw");
        details.open = Boolean(open);
        details.appendChild(make("summary", "", (fields && fields.summary) || opinion.summary || rtr("share.sc.op_cw_default")));
        details.appendChild(body);
        box.appendChild(details);
      } else {
        box.appendChild(body);
      }
      var control = translationNode(opinion);
      if (control) box.appendChild(control);
      return box;
    }

    // The translation control of an opinion with text, or null. A hidden opinion has no control: the server translates only a post that all readers of the page get.
    function translationNode(opinion) {
      var hasText = (Array.isArray(opinion.text) && opinion.text.length > 0) || Boolean(opinion.summary);
      if (!tr || opinion.hidden || !opinion.iri || !hasText) return null;
      var language = opinion.language && LANG_RE.test(String(opinion.language)) ? String(opinion.language) : null;
      var html = tr.controlHtml({ object: String(opinion.iri), part: "post", language: language });
      if (!html) return null;
      var holder = make("div", "op-translate");
      translation.show(holder, html);
      return holder;
    }

    // Makes the text part of one opinion again, in its place. A compose panel or a frame that is open in the same opinion stays, and an open content warning stays open.
    function refreshText(article) {
      var opinions = state.data && Array.isArray(state.data.opinions) ? state.data.opinions : [];
      var opinion = opinions.find(function (o) { return String(o.iri || "") === article.dataset.iri; });
      var old = article.querySelector(":scope > .op-post-text");
      if (!opinion || !old) return;
      var warning = old.querySelector(":scope > details.op-cw");
      var control = old.querySelector(":scope > .op-translate");
      var focused = Boolean(control && control.contains(document.activeElement));
      var next = textNode(opinion, Boolean(warning && warning.open));
      old.replaceWith(next);
      control = next.querySelector(":scope > .op-translate");
      // The focus of the reader stays on the control (translation.show has the rule).
      if (focused && control) (control.querySelector(".tr-btn") || control).focus({ preventScroll: true });
      if (tr) tr.observe(next);
    }

    function postJson(reqUrl, method, body) {
      return fetch(reqUrl, { method: method, credentials: "same-origin", headers: { "Content-Type": "application/json", Accept: "application/json" }, body: body === null ? undefined : JSON.stringify(body) })
        .then(function (resp) {
          return resp.json().catch(function () { return {}; }).then(function (answer) {
            if (!resp.ok) throw new Error(String((answer && answer.error) || resp.status));
            return answer;
          });
        });
    }

    // The opinion or page object as an item of the timeline of the account (phase E7d): the functions of the federation client work on the item.
    function ensureItem(targetObj) {
      var known = state.items[targetObj.iri];
      if (known && known.item_id) return Promise.resolve(known);
      return postJson(state.data.actions.item_url, "POST", { object: state.data.object, opinion: targetObj.iri }).then(function (answer) {
        state.items[targetObj.iri] = answer;
        return answer;
      });
    }

    function failed(error) {
      announce(rtr("share.sc.op_action_failed", { error: String((error && error.message) || error) }));
    }

    // Reply, like, boost, quote, and bookmark of one opinion (rule D4).
    function clientButtons(opinion, article) {
      var itemState = state.items[opinion.iri] || {};
      var reply = make("button", "sc-btn op-act-reply", rtr("share.sc.op_reply"));
      reply.type = "button";
      reply.setAttribute("aria-expanded", "false");
      reply.addEventListener("click", function () { openCompose({ kind: "reply", opinion: opinion, anchor: article, trigger: reply }); });
      var quote = make("button", "sc-btn op-act-quote", rtr("share.sc.op_quote"));
      quote.type = "button";
      quote.setAttribute("aria-expanded", "false");
      quote.addEventListener("click", function () { openCompose({ kind: "quote", opinion: opinion, anchor: article, trigger: quote }); });
      var toggles = [["favourited", "favourite", "share.sc.op_like", "op-act-like"], ["boosted", "boost", "share.sc.op_boost", "op-act-boost"]].map(function (spec) {
        var btn = make("button", "sc-btn " + spec[3], rtr(spec[2]));
        btn.type = "button";
        btn.setAttribute("aria-pressed", itemState[spec[0]] ? "true" : "false");
        btn.addEventListener("click", function () {
          btn.disabled = true;
          ensureItem(opinion)
            .then(function (item) { return postJson("/api/federation/timeline/" + encodeURIComponent(item.item_id) + "/" + spec[1], item[spec[0]] ? "DELETE" : "POST", null); })
            .then(function (answer) {
              var item = state.items[opinion.iri];
              item.favourited = Boolean(answer.favourited);
              item.boosted = Boolean(answer.boosted);
              btn.setAttribute("aria-pressed", item[spec[0]] ? "true" : "false");
            })
            .catch(failed)
            .then(function () { btn.disabled = false; });
        });
        return btn;
      });
      var bookmark = make("button", "sc-btn op-act-bookmark", rtr("share.sc.op_bookmark"));
      bookmark.type = "button";
      bookmark.setAttribute("aria-pressed", itemState.starred ? "true" : "false");
      bookmark.addEventListener("click", function () {
        bookmark.disabled = true;
        ensureItem(opinion)
          .then(function (item) { return postJson("/api/federation/timeline/" + encodeURIComponent(item.item_id), "PATCH", { starred: !Boolean(item.starred) }); })
          .then(function (answer) {
            var item = state.items[opinion.iri];
            item.starred = Boolean(answer.item && answer.item.starred);
            bookmark.setAttribute("aria-pressed", item.starred ? "true" : "false");
          })
          .catch(failed)
          .then(function () { bookmark.disabled = false; });
      });
      return [reply, toggles[0], toggles[1], quote, bookmark];
    }

    // Object-level ActivityPub controls for the document, rendition, or note itself.
    function objectActionsNode(data, topNode) {
      var bar = make("div", "op-object-actions");
      var post = { iri: data.object };
      var replyBtn = make("button", "sc-btn op-reply-object", rtr("share.sc.op_reply_object"));
      replyBtn.type = "button";
      replyBtn.setAttribute("aria-expanded", "false");
      replyBtn.addEventListener("click", function () { openCompose({ kind: "object", opinion: null, anchor: topNode, trigger: replyBtn }); });
      bar.appendChild(replyBtn);

      if (data.actions.post) {
        var likeBtn = make("button", "sc-btn op-like-post", rtr("share.sc.op_like_post"));
        likeBtn.type = "button";
        likeBtn.setAttribute("aria-pressed", data.actions.liked ? "true" : "false");
        likeBtn.addEventListener("click", function () {
          likeBtn.disabled = true;
          ensureItem(post)
            .then(function (item) { return postJson("/api/federation/timeline/" + encodeURIComponent(item.item_id) + "/favourite", data.actions.liked ? "DELETE" : "POST", null); })
            .then(function (answer) {
              var liked = Boolean(answer.favourited);
              if (data.counts && liked !== data.actions.liked) data.counts.likes = Math.max(0, Number(data.counts.likes || 0) + (liked ? 1 : -1));
              data.actions.liked = liked;
              render();
            })
            .catch(function (error) {
              likeBtn.disabled = false;
              failed(error);
            });
        });
        bar.appendChild(likeBtn);

        var boostBtn = make("button", "sc-btn op-boost-post", rtr("share.sc.op_boost_post"));
        boostBtn.type = "button";
        boostBtn.setAttribute("aria-pressed", data.actions.boosted ? "true" : "false");
        boostBtn.addEventListener("click", function () {
          boostBtn.disabled = true;
          ensureItem(post)
            .then(function (item) { return postJson("/api/federation/timeline/" + encodeURIComponent(item.item_id) + "/boost", data.actions.boosted ? "DELETE" : "POST", null); })
            .then(function (answer) {
              var boosted = Boolean(answer.boosted);
              if (data.counts && boosted !== data.actions.boosted) data.counts.shares = Math.max(0, Number(data.counts.shares || 0) + (boosted ? 1 : -1));
              data.actions.boosted = boosted;
              render();
            })
            .catch(function (error) {
              boostBtn.disabled = false;
              failed(error);
            });
        });
        bar.appendChild(boostBtn);

        var quoteBtn = make("button", "sc-btn op-quote-post", rtr("share.sc.op_quote_post"));
        quoteBtn.type = "button";
        quoteBtn.setAttribute("aria-expanded", "false");
        quoteBtn.addEventListener("click", function () { openCompose({ kind: "object_quote", opinion: null, anchor: topNode, trigger: quoteBtn }); });
        bar.appendChild(quoteBtn);
      }

      var bookmarkBtn = make("button", "sc-btn op-bookmark-post", rtr("share.sc.op_bookmark_post"));
      bookmarkBtn.type = "button";
      bookmarkBtn.setAttribute("aria-pressed", data.actions.starred ? "true" : "false");
      bookmarkBtn.addEventListener("click", function () {
        bookmarkBtn.disabled = true;
        ensureItem(post)
          .then(function (item) { return postJson("/api/federation/timeline/" + encodeURIComponent(item.item_id), "PATCH", { starred: !Boolean(data.actions.starred) }); })
          .then(function (answer) {
            data.actions.starred = Boolean(answer.item && answer.item.starred);
            bookmarkBtn.setAttribute("aria-pressed", data.actions.starred ? "true" : "false");
          })
          .catch(failed)
          .then(function () { bookmarkBtn.disabled = false; });
      });
      bar.appendChild(bookmarkBtn);
      return bar;
    }

    // Inline compose panel replacing modal dialog: mounts inside the target opinion card or directly below .op-top.
    function closeCompose(restoreFocus) {
      if (!composeState) return;
      var active = composeState;
      composeState = null;
      if (active.trigger) active.trigger.setAttribute("aria-expanded", "false");
      if (active.panel && active.panel.parentNode) active.panel.parentNode.removeChild(active.panel);
      if (restoreFocus && active.trigger && active.trigger.isConnected && typeof active.trigger.focus === "function") active.trigger.focus();
    }

    function openCompose(target) {
      var targetIri = target.opinion ? String(target.opinion.iri || "") : "";
      if (composeState && composeState.target.kind === target.kind && composeState.iri === targetIri && composeState.panel.isConnected) {
        closeCompose(true);
        return;
      }
      closeCompose(false);
      var panel = make("section", "op-compose-panel");
      panel.id = "op-compose-panel";
      panel.setAttribute("role", "region");
      var form = make("form", "op-compose-form");
      var title = make("h3", "op-frame-title");
      title.id = "op-compose-title";
      panel.setAttribute("aria-labelledby", title.id);
      var author = (target.opinion && target.opinion.author) || {};
      var name = author.name || author.handle || "";
      if (target.kind === "object") title.textContent = rtr("share.sc.op_reply_object");
      else if (target.kind === "object_quote") title.textContent = rtr("share.sc.op_quote_post");
      else title.textContent = rtr(target.kind === "quote" ? "share.sc.op_compose_quote_title" : "share.sc.op_compose_reply_title", { name: name });
      var mentionHost = make("div", "op-compose-field");
      var mentionField = window.ClaireMentionField ? window.ClaireMentionField.create({ host: mentionHost, t: rtr }) : null;
      var textLabel = make("label", "op-compose-field");
      textLabel.appendChild(make("span", "", rtr("share.sc.op_compose_text")));
      var text = make("textarea", "op-compose-text");
      text.name = "content";
      text.required = true;
      text.rows = 4;
      textLabel.appendChild(text);
      var replyHandle = target.kind === "reply" ? author.handle : target.kind === "object" ? (state.data.actions && state.data.actions.author_handle) : "";
      if (mentionField) {
        mentionField.set(replyHandle ? [replyHandle] : []);
        text.value = "";
      } else {
        text.value = replyHandle ? replyHandle + " " : "";
      }
      var cwLabel = make("label", "op-compose-field");
      cwLabel.appendChild(make("span", "", rtr("share.sc.op_compose_cw")));
      var cw = make("input", "op-compose-cw");
      cw.type = "text";
      cw.name = "summary";
      cw.maxLength = 500;
      cwLabel.appendChild(cw);
      var error = make("p", "op-alert op-compose-error");
      error.setAttribute("role", "alert");
      error.hidden = true;
      var row = make("div", "op-compose-buttons");
      var cancel = make("button", "sc-btn", rtr("share.sc.op_cancel"));
      cancel.type = "button";
      cancel.addEventListener("click", function () { closeCompose(true); });
      var send = make("button", "sc-btn op-compose-send", rtr("share.sc.op_send"));
      send.type = "submit";
      row.appendChild(cancel);
      row.appendChild(send);
      [title, mentionHost, textLabel, cwLabel, error, row].forEach(function (node) { form.appendChild(node); });
      panel.appendChild(form);
      panel.addEventListener("keydown", function (event) {
        if (event.key === "Escape") {
          event.preventDefault();
          event.stopPropagation();
          closeCompose(true);
        }
      });
      form.addEventListener("submit", function (event) {
        event.preventDefault();
        if (!text.value.trim()) return;
        if (mentionField && !mentionField.commit()) return;
        send.disabled = true;
        error.hidden = true;
        var body = { content: mentionField ? window.ClaireMentionField.composeContent(mentionField.handles(), text.value) : text.value };
        if (cw.value.trim()) {
          body.summary = cw.value.trim();
          body.sensitive = true;
        }
        var isRemoteObject = Boolean(state.data.actions && state.data.actions.remote_object);
        var ready = (target.kind === "object" && !isRemoteObject) ? Promise.resolve(null) : ensureItem(target.kind === "object" || target.kind === "object_quote" ? { iri: state.data.object } : target.opinion);
        ready
          .then(function (item) {
            if (target.kind === "object" && !isRemoteObject) body.in_reply_to_object = state.data.object;
            else if (target.kind === "quote" || target.kind === "object_quote") body.quote_of = item.item_id;
            else body.in_reply_to = item.item_id;
            return postJson(state.data.actions.notes_url, "POST", body);
          })
          .then(function () {
            closeCompose(false);
            announce(rtr(target.kind === "quote" || target.kind === "object_quote" ? "share.sc.op_sent_quote" : "share.sc.op_sent_reply"));
            state.polls = 0;
            load();
          })
          .catch(function (err) {
            error.textContent = rtr("share.sc.op_action_failed", { error: String((err && err.message) || err) });
            error.hidden = false;
          })
          .then(function () { send.disabled = false; });
      });
      if (target.kind === "object" || target.kind === "object_quote") {
        target.anchor.insertAdjacentElement("afterend", panel);
      } else {
        target.anchor.appendChild(panel);
      }
      if (target.trigger) target.trigger.setAttribute("aria-expanded", "true");
      composeState = { target: target, iri: targetIri, panel: panel, trigger: target.trigger };
      text.focus();
    }

    // Inline expandable sandbox frame for formatted opinion body and attachments (replaces modal dialog).
    function closeFrame(restoreFocus) {
      if (!frameState) return;
      var active = frameState;
      frameState = null;
      if (active.trigger) {
        active.trigger.setAttribute("aria-expanded", "false");
        active.trigger.textContent = rtr("share.sc.op_formatted");
      }
      if (active.iframe) active.iframe.removeAttribute("src");
      if (active.panel && active.panel.parentNode) active.panel.parentNode.removeChild(active.panel);
      if (restoreFocus && active.trigger && active.trigger.isConnected && typeof active.trigger.focus === "function") active.trigger.focus();
    }

    function frameButton(opinion, article) {
      var btn = make("button", "sc-btn op-frame-open", rtr("share.sc.op_formatted"));
      btn.type = "button";
      btn.setAttribute("aria-expanded", "false");
      btn.addEventListener("click", function () {
        if (frameState && frameState.trigger === btn && frameState.panel.isConnected) {
          closeFrame(true);
          return;
        }
        closeFrame(false);
        var panel = make("div", "op-frame-panel");
        panel.id = "op-frame-panel";
        var author = opinion.author || {};
        var label = rtr("share.sc.op_frame_title", { name: author.name || author.handle || "" });
        var head = make("div", "op-frame-head");
        var title = make("h3", "op-frame-title", label);
        var close = make("button", "sc-btn", rtr("share.sc.op_close"));
        close.type = "button";
        close.addEventListener("click", function () { closeFrame(true); });
        head.appendChild(title);
        head.appendChild(close);
        var iframe = make("iframe", "op-frame");
        iframe.setAttribute("sandbox", "allow-popups allow-popups-to-escape-sandbox");
        iframe.setAttribute("referrerpolicy", "no-referrer");
        iframe.title = label;
        iframe.src = String(opinion.frame_url);
        panel.appendChild(head);
        panel.appendChild(iframe);
        panel.addEventListener("keydown", function (event) {
          if (event.key === "Escape") {
            event.preventDefault();
            event.stopPropagation();
            closeFrame(true);
          }
        });
        article.appendChild(panel);
        btn.setAttribute("aria-expanded", "true");
        btn.textContent = rtr("share.sc.op_hide_formatted");
        frameState = { trigger: btn, panel: panel, iframe: iframe };
      });
      return btn;
    }

    document.addEventListener("keydown", function (event) {
      if (event.key !== "Escape") return;
      if (composeState && composeState.panel && composeState.panel.isConnected) {
        event.preventDefault();
        event.stopPropagation();
        closeCompose(true);
      } else if (frameState && frameState.panel && frameState.panel.isConnected) {
        event.preventDefault();
        event.stopPropagation();
        closeFrame(true);
      }
    });

    // The author of the object and a server admin hide an opinion from the page, or show it again (rule D5).
    function moderationButton(opinion) {
      var btn = make("button", "sc-btn op-hide", rtr(opinion.hidden ? "share.sc.op_show" : "share.sc.op_hide"));
      btn.type = "button";
      btn.addEventListener("click", function () {
        var hidden = !opinion.hidden;
        btn.disabled = true;
        fetch(state.data.moderation.url, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", Accept: "application/json" }, body: JSON.stringify({ object: state.data.object, opinion: opinion.iri, hidden: hidden }) })
          .then(function (resp) { return resp.ok ? resp.json() : Promise.reject(new Error(String(resp.status))); })
          .then(function (answer) {
            opinion.hidden = Boolean(answer.hidden);
            announce(rtr(opinion.hidden ? "share.sc.op_hidden_done" : "share.sc.op_shown_done"));
            render();
          })
          .catch(function () {
            btn.disabled = false;
            announce(rtr("share.sc.op_hide_failed"));
          });
      });
      return btn;
    }

    function countUnder(children, iri) {
      var list = children[iri] || [];
      return list.reduce(function (sum, child) { return sum + 1 + countUnder(children, child.iri); }, 0);
    }

    function treeNode(list, children, depth) {
      var ol = make("ol", depth === 1 ? "op-tree" : "op-tree op-children");
      list.forEach(function (opinion) {
        var li = make("li", "op-item");
        li.appendChild(postNode(opinion));
        var under = children[opinion.iri] || [];
        if (under.length > 0 && depth < MAX_DEPTH) {
          li.appendChild(treeNode(under, children, depth + 1));
        } else if (under.length > 0) {
          li.appendChild(link(opinion.url || opinion.iri, "op-continue", rtr("share.sc.op_continue", { count: countUnder(children, opinion.iri) })));
        }
        ol.appendChild(li);
      });
      return ol;
    }

    function countsNode(counts) {
      var ul = make("ul", "op-counts");
      ul.setAttribute("aria-label", rtr("share.sc.op_counts_aria"));
      [["replies", "share.sc.op_count_replies"], ["quotes", "share.sc.op_count_quotes"], ["likes", "share.sc.op_count_likes"], ["shares", "share.sc.op_count_shares"]].forEach(function (pair) {
        // A rendition of another server has no likes and boosts here (null): its origin counts them.
        if (counts && counts[pair[0]] === null) return;
        ul.appendChild(make("li", "", rtr(pair[1], { count: Number((counts && counts[pair[0]]) || 0) })));
      });
      return ul;
    }

    function retryButton() {
      var btn = make("button", "sc-btn op-retry", rtr("share.sc.op_retry"));
      btn.type = "button";
      btn.addEventListener("click", function () {
        state.polls = 0;
        state.phase = "loading";
        update();
        load();
      });
      return btn;
    }

    // The state of a request or of a fetch (rule D8): a waiting state is a <progress> with a text, not a live region; a failure is an alert with the opinions that the server has and "다시 시도".
    function statusNode() {
      var box = make("div", "op-status");
      if (state.phase === "loading" || state.phase === "running") {
        var progress = make("progress", "op-progress");
        var labelId = "op-progress-label";
        progress.setAttribute("aria-labelledby", labelId);
        box.appendChild(progress);
        var label = make("span", "", rtr(state.phase === "loading" ? "share.sc.op_loading" : "share.sc.op_fetching"));
        label.id = labelId;
        box.appendChild(label);
        return box;
      }
      if (state.phase === "failed" || state.phase === "load_failed") {
        var alert = make("p", "op-alert", rtr(state.phase === "failed" ? "share.sc.op_fetch_failed" : "share.sc.op_load_failed"));
        alert.setAttribute("role", "alert");
        box.appendChild(alert);
        box.appendChild(retryButton());
        return box;
      }
      if (state.phase === "stalled") {
        box.appendChild(make("p", "op-note", rtr("share.sc.op_still_running")));
        box.appendChild(retryButton());
        return box;
      }
      return null;
    }

    function hintNode() {
      if (state.data && state.data.actions) return null;
      var box = make("div", "op-reply-hint");
      box.appendChild(make("p", "", rtr("share.sc.op_reply_hint")));
      var row = make("div", "op-address-row");
      var address = (state.data && state.data.origin_url) || (window.location.origin + window.location.pathname);
      row.appendChild(make("code", "op-address", address));
      if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
        var copy = make("button", "sc-btn", rtr("share.sc.op_copy_address"));
        copy.type = "button";
        copy.addEventListener("click", function () {
          navigator.clipboard.writeText(address).then(function () { announce(rtr("share.sc.op_copied")); }, function () {});
        });
        row.appendChild(copy);
      }
      box.appendChild(row);
      return box;
    }

    function render() {
      closeCompose(false);
      closeFrame(false);
      var data = state.data;
      var box = make("div", "op-root");
      // The posts of other people are not indexed under this server (rule D7).
      box.setAttribute("data-nosnippet", "");
      if (data && data.published === false) {
        var notice = make("div", "op-private-box");
        notice.id = "op-not-published";
        notice.appendChild(make("strong", "", rtr("share.sc.op_not_published_title")));
        notice.appendChild(make("span", "", rtr("share.sc.op_not_published_desc")));
        box.appendChild(notice);
        root.replaceChildren(box);
        return;
      }
      if (data) {
        var top = make("div", "op-top");
        top.appendChild(countsNode(data.counts));
        if (data.actions) top.appendChild(objectActionsNode(data, top));
        box.appendChild(top);
      }
      var status = statusNode();
      if (status) box.appendChild(status);
      if (data) {
        var objectIri = String(data.object || "");
        var opinions = Array.isArray(data.opinions) ? data.opinions : [];
        var byIri = {};
        opinions.forEach(function (o) { byIri[o.iri] = o; });
        var children = {};
        var roots = [];
        var quotes = [];
        opinions.forEach(function (o) {
          if (o.kind === "quote") {
            quotes.push(o);
            return;
          }
          var parent = byIri[o.parent];
          if (o.parent !== objectIri && parent && parent.kind === "reply") (children[o.parent] = children[o.parent] || []).push(o);
          else roots.push(o);
        });
        if (roots.length > 0) {
          var thread = make("section", "op-thread");
          thread.setAttribute("aria-label", rtr("share.sc.op_replies_title"));
          thread.appendChild(treeNode(roots, children, 1));
          box.appendChild(thread);
        }
        if (quotes.length > 0) {
          var group = make("section", "op-quotes");
          var heading = make("h3", "op-group-title", rtr("share.sc.op_quotes_title"));
          heading.id = "op-quotes-title";
          group.setAttribute("aria-labelledby", heading.id);
          group.appendChild(heading);
          group.appendChild(treeNode(quotes, {}, 1));
          box.appendChild(group);
        }
        if (opinions.length === 0 && state.phase !== "loading" && state.phase !== "running") box.appendChild(make("p", "op-empty", rtr("share.sc.op_empty")));
        var hint = hintNode();
        if (hint) box.appendChild(hint);
      }
      root.replaceChildren(box);
      deferThreads(box);
      // An opinion in another language starts its automatic translation when it comes into view.
      if (tr) tr.observe(box);
    }

    // Long opinion trees (Section 5.10 rule 6): each top-level thread that starts below the first screen gets content-visibility: auto (silvercord.css); never a thread on the first screen.
    function deferThreads(box) {
      var firstScreen = window.innerHeight || 800;
      box.querySelectorAll(".op-thread > .op-tree > .op-item, .op-quotes > .op-tree > .op-item").forEach(function (item) {
        if (item.getBoundingClientRect().top > firstScreen) item.classList.add("is-deferred");
      });
    }

    // The new opinions come with the element-scoped view transition of the body area (Section 5.10 rule 4) where the browser has it and the reader permits motion.
    function update(animate) {
      if (animate && root.childElementCount > 0 && "startViewTransition" in Element.prototype && !(reduceMotion && reduceMotion.matches)) {
        var transition = root.startViewTransition(render);
        transition.ready.catch(function () {});
      } else {
        render();
      }
    }

    function onData(data) {
      var iris = (Array.isArray(data.opinions) ? data.opinions : []).map(function (o) { return o.iri; });
      if (state.known === null) {
        state.known = {};
        iris.forEach(function (iri) { state.known[iri] = true; });
      }
      var fresh = {};
      var freshCount = 0;
      iris.forEach(function (iri) {
        if (!state.known[iri]) {
          fresh[iri] = true;
          freshCount += 1;
        }
      });
      state.fresh = fresh;
      var states = data.actions && data.actions.states ? data.actions.states : {};
      Object.keys(states).forEach(function (iri) {
        var known = state.items[iri] || {};
        known.favourited = Boolean(states[iri].favourited);
        known.boosted = Boolean(states[iri].boosted);
        known.starred = Boolean(states[iri].starred);
        state.items[iri] = known;
      });
      // The first answer replaces the loading text at once; a later answer with new opinions comes with the transition.
      var animate = state.data !== null && freshCount > 0;
      state.data = data;
      var refresh = data.refresh;
      if (data.published !== false && refresh && refresh.status === "running") {
        if (state.polls < MAX_POLLS) {
          state.phase = "running";
          state.polls += 1;
          state.timer = window.setTimeout(load, Math.max(1, Number(refresh.retry) || 3) * 1000);
        } else {
          state.phase = "stalled";
        }
      } else if (data.published !== false && refresh && refresh.status === "failed") {
        state.phase = "failed";
      } else {
        state.phase = "finished";
      }
      // One message when a fetch that the reader waited for ends (rule D8).
      if (state.running && state.phase === "finished") announce(freshCount > 0 ? rtr("share.sc.op_fetch_done", { count: freshCount }) : rtr("share.sc.op_fetch_done_none"));
      state.running = state.phase === "running";
      update(animate);
    }

    function load() {
      state.timer = null;
      fetch(url, { headers: { Accept: "application/json" }, credentials: "same-origin" })
        .then(function (resp) { return resp.ok ? resp.json() : Promise.reject(new Error(String(resp.status))); })
        .then(onData)
        .catch(function () {
          state.phase = "load_failed";
          state.running = false;
          update();
        });
    }

    // A change of the translation of one opinion makes only the text part of that opinion again. When the translation state of the reader comes, each opinion on the page gets its control.
    translation.connect(function (object, part) {
      if (part !== "post") return;
      root.querySelectorAll("article.op-post").forEach(function (article) {
        if (article.dataset.iri === String(object)) refreshText(article);
      });
    }).then(function (api) {
      tr = api;
      if (api) root.querySelectorAll("article.op-post").forEach(refreshText);
    });

    return {
      // Called each time the tab opens; the first call starts the request.
      open: function () {
        if (state.started) return;
        state.started = true;
        render();
        load();
      },
      // The page shows another rendition (a rendition of another server, Section 5.11 C2, or the rendition of the page again): the tab gets the opinions of that object. A tab that was open asks at once; else it asks at its next open.
      setUrl: function (next) {
        if (!next || next === url) return;
        url = next;
        if (state.timer !== null) window.clearTimeout(state.timer);
        var wasStarted = state.started;
        state = { started: false, phase: "loading", data: null, known: null, fresh: {}, polls: 0, timer: null, running: false, items: {} };
        root.replaceChildren();
        if (wasStarted) this.open();
      }
    };
  }

  // translation: the connection of the translation controls of the page. silvercord.js uses it for the control of the document.
  window.ClaireSilvercordOpinions = { create: create, translation: translation };

  // The note page (note_item.html): the translation of the note of the page. The article names the address of the note and its language. The server made the body and the content warning; they come back when the reader asks for the original.
  function bootNoteTranslation() {
    var article = document.getElementById("note-item");
    var host = document.getElementById("ni-translate");
    var body = document.getElementById("ni-body");
    var object = article ? String(article.getAttribute("data-translation-object") || "") : "";
    if (!host || !body || !object || host.dataset.translationMounted === "1") return;
    host.dataset.translationMounted = "1";
    markBareUrlLinks(body);
    var language = article.getAttribute("data-translation-language") || null;
    var warning = article.querySelector("details.ni-cw");
    var warningText = warning ? warning.querySelector("summary") : null;
    var original = { nodes: Array.prototype.slice.call(body.childNodes), lang: body.getAttribute("lang"), warning: warningText ? warningText.textContent : "" };
    var api = null;
    // The fields of the translation that the page shows now, or null for the original.
    var shown = null;

    function update() {
      var fields = api.fieldsFor(object, "post");
      if (fields !== shown) {
        shown = fields;
        if (fields) {
          // content_html is HTML that the server cleaned (translation.service.build_fields), as it cleans the original body of this page. It has no leading mention row: the row of the page stays.
          body.replaceChildren(htmlNodes(fields.content_html));
          markBareUrlLinks(body);
          body.setAttribute("lang", fields.target_language && LANG_RE.test(String(fields.target_language)) ? String(fields.target_language) : "");
        } else {
          body.replaceChildren.apply(body, original.nodes);
          body.setAttribute("lang", original.lang && LANG_RE.test(String(original.lang)) ? String(original.lang) : "");
        }
        if (warningText) {
          var template = String(warning.getAttribute("data-cw-template") || "{summary}");
          warningText.textContent = fields && fields.summary ? template.replace("{summary}", function () { return String(fields.summary); }) : original.warning;
        }
      }
      translation.show(host, api.controlHtml({ object: object, part: "post", language: language }));
      api.observe(host);
    }

    translation.connect(function (changed, part) {
      if (api && changed === object && part === "post") update();
    }).then(function (found) {
      api = found;
      if (api) update();
    });
  }

  function bootAuto() {
    document.querySelectorAll('[data-opinions-auto="1"][data-opinions-url]').forEach(function (el) {
      if (el.dataset.opinionsMounted === "1") return;
      el.dataset.opinionsMounted = "1";
      var reqUrl = el.getAttribute("data-opinions-url");
      var rtr = function (key, params) { return window.ClaireI18n && typeof window.ClaireI18n.t === "function" ? window.ClaireI18n.t(key, params) : key; };
      create({ root: el, url: reqUrl, rtr: rtr, live: document.getElementById("ni-live") }).open();
    });
  }

  function bootNotePage() {
    bootAuto();
    bootNoteTranslation();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bootNotePage);
  } else {
    bootNotePage();
  }
})();

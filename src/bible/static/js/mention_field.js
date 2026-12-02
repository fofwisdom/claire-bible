/* Claire Bible — the mention field of the compose dialogs, and the mention row of a post (owner request 2026-12-02).
 *
 * A note or a reply has its mentions in a first paragraph of their own: the mention line "@a@host @b@host", two line breaks, and then the text. The user selects the targets in the mention field (a combobox with chips) above the text field. The server makes the HTML of the note (render_note): the first paragraph has only the mentions, as normal ActivityPub, and each target gets a Mention tag.
 * Where Claire shows a post whose first paragraph starts with mentions, these mentions show as a separate row of chips above the text (splitHtml for HTML that the page renders; the server helper federation/lead_mentions.py for the other places). This includes the usual reply form of Mastodon: the mentions and then the text in one paragraph. A mention in the middle or at the end of the text stays in the text.
 *
 * Rules of this file:
 * - Each text is a catalog key (post.mention.*). Each value from the server or of a post goes into the page as a text node or an escaped attribute.
 * - The suggestions come from GET /api/federation/mention-suggestions (owner scope). A typed full handle @name@host is always a choice: the sidecar resolves it at send time.
 * - A note has 16 mentions at most (FEDERATION.md Section 25.3).
 */
(function () {
  "use strict";

  var SUGGEST_PATH = "/api/federation/mention-suggestions";
  var MAX_MENTIONS = 16;
  var DEBOUNCE_MS = 150;
  // The handle rule of src/claire/federation/notes.py (normalize_handle).
  var HANDLE_RE = /^@?([A-Za-z0-9_][A-Za-z0-9_.-]{0,63})@([A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?)$/;
  // The text of a mention link in the HTML of a post: @name or @name@host.
  var LINK_LABEL_RE = /^@[^\s@<>]{1,64}(?:@[A-Za-z0-9.-]{1,253})?$/;
  var LINK_REL = "nofollow noopener noreferrer";
  var counter = 0;

  function defaultTr(key, params) {
    if (window.ClaireI18n && typeof window.ClaireI18n.t === "function") return window.ClaireI18n.t(key, params);
    if (typeof window.rtr === "function") return window.rtr(key, params);
    return key;
  }

  function esc(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }

  function webUrl(value) {
    var text = String(value || "");
    return /^https?:\/\//i.test(text) ? text : "";
  }

  // "@name@host" with a lowercase host, or null.
  function normalizeHandle(value) {
    var match = HANDLE_RE.exec(String(value || "").trim());
    return match ? "@" + match[1] + "@" + match[2].toLowerCase() : null;
  }

  // The content of a note: the mention line, two line breaks, then the text. Without mentions, the text only.
  function composeContent(handles, text) {
    var body = String(text || "").trim();
    var list = (handles || []).filter(Boolean);
    if (!list.length) return body;
    return body ? list.join(" ") + "\n\n" + body : list.join(" ");
  }

  // The reverse of composeContent for the edit of a note: the handles at the start of the first block (the text before the first empty line) are the chips, and the text starts after them. The handles can be a block of their own (the form of composeContent) or the start of a line with other words (the usual reply form of Mastodon). A handle in the middle of the text stays in the text. The rule is that of splitHtml and of federation/lead_mentions.py.
  function splitText(plain) {
    var same = { handles: [], text: String(plain || "") };
    var source = String(plain || "").replace(/\r\n?/g, "\n").replace(/^\s+/, "");
    var gap = /\n[ \t]*\n/.exec(source);
    var blockEnd = gap ? gap.index : source.length;
    var token = /\S+/g;
    var handles = [];
    var position = 0;
    var match;
    while ((match = token.exec(source)) !== null && match.index < blockEnd) {
      var handle = match[0].charAt(0) === "@" ? normalizeHandle(match[0]) : null;
      if (!handle) break;
      if (handles.indexOf(handle) === -1) handles.push(handle);
      position = match.index + match[0].length;
    }
    var rest = source.slice(position).replace(/^\s+/, "");
    if (!handles.length || !rest.trim()) return same;
    return { handles: handles, text: rest };
  }

  // A mention link of a post: a web address, not a hashtag, and the text @name or @name@host.
  function mentionLink(node) {
    var label = node.textContent.trim();
    var href = webUrl(node.getAttribute("href"));
    return href && !node.classList.contains("hashtag") && LINK_LABEL_RE.test(label) ? { label: label, href: href } : null;
  }

  // Reads one node that must have only mentions: a mention link, a full handle as text, spaces, line breaks, and span wrappers. Gives false when the node has a different part.
  function readRowNode(node, mentions) {
    if (node.nodeType === 3) {
      var tokens = node.textContent.split(/\s+/).filter(Boolean);
      for (var i = 0; i < tokens.length; i++) {
        if (!normalizeHandle(tokens[i]) || tokens[i].charAt(0) !== "@") return false;
        mentions.push({ label: tokens[i], href: null });
      }
      return true;
    }
    if (node.nodeType !== 1) return node.nodeType === 8;
    var tag = node.tagName;
    if (tag === "BR") return true;
    if (tag === "A") {
      var mention = mentionLink(node);
      if (mention) mentions.push(mention);
      return Boolean(mention);
    }
    if (tag !== "SPAN") return false;
    for (var child = node.firstChild; child; child = child.nextSibling) {
      if (!readRowNode(child, mentions)) return false;
    }
    return true;
  }

  // True when a space, a line break, or the end of the paragraph follows node: only then a mention is a part of the row (a mention such as "@name's" is a part of the text).
  function rowEndsAfter(node) {
    var next = node.nextSibling;
    while (next && (next.nodeType === 8 || (next.nodeType === 3 && next.textContent === ""))) next = next.nextSibling;
    if (!next) return true;
    if (next.nodeType === 3) return /^\s/.test(next.textContent);
    return next.nodeType === 1 && next.tagName === "BR";
  }

  // The mentions at the start of a paragraph. Gives {mentions, remove (the nodes of the row), trim (a text node whose start has the last handles of the row, or null), offset (the position in trim where the text starts)}. The read stops at the first part that is not a mention.
  function readLead(paragraph) {
    var lead = { mentions: [], remove: [], trim: null, offset: 0 };
    for (var node = paragraph.firstChild; node; node = node.nextSibling) {
      if (node.nodeType === 8 || (node.nodeType === 1 && node.tagName === "BR")) {
        lead.remove.push(node);
        continue;
      }
      if (node.nodeType === 3) {
        var text = node.textContent;
        var token = /\S+/g;
        var position = /^\s*/.exec(text)[0].length;
        var match;
        while ((match = token.exec(text)) !== null) {
          var end = match.index + match[0].length;
          if (match[0].charAt(0) !== "@" || !normalizeHandle(match[0]) || (end === text.length && !rowEndsAfter(node))) break;
          lead.mentions.push({ label: match[0], href: null });
          position = end + /^\s*/.exec(text.slice(end))[0].length;
        }
        if (position < text.length) {
          lead.trim = node;
          lead.offset = position;
          return lead;
        }
        lead.remove.push(node);
        continue;
      }
      var found = [];
      if (node.nodeType !== 1 || (node.tagName !== "A" && node.tagName !== "SPAN") || !readRowNode(node, found) || !found.length || !rowEndsAfter(node)) return lead;
      lead.mentions = lead.mentions.concat(found);
      lead.remove.push(node);
    }
    return lead;
  }

  // For HTML that the page renders itself (sanitized before): when the first paragraph of container starts with mentions and the post has text after them, the function removes these mentions from the paragraph (or the paragraph, when it has only mentions) and gives them ({label, href}). If not, it changes nothing and gives an empty list. The rule is that of federation/lead_mentions.py.
  function splitHtml(container) {
    if (!container) return [];
    var first = container.firstChild;
    while (first && first.nodeType !== 1) {
      if (first.nodeType === 3 && first.textContent.trim()) return [];
      first = first.nextSibling;
    }
    if (!first || first.tagName !== "P") return [];
    var lead = readLead(first);
    if (!lead.mentions.length) return [];
    // The nodes of the row are the first nodes of the paragraph. The text of the post after the row: the rest of the paragraph, then the nodes after the paragraph.
    var whole = !lead.trim && lead.remove.length === first.childNodes.length;
    var restText = lead.trim ? lead.trim.textContent.slice(lead.offset) : "";
    var node;
    for (node = whole ? null : first.childNodes[lead.remove.length + (lead.trim ? 1 : 0)]; node; node = node.nextSibling) restText += node.textContent;
    for (node = first.nextSibling; node; node = node.nextSibling) restText += node.textContent;
    if (!restText.trim()) return [];
    if (whole) {
      first.remove();
    } else {
      lead.remove.forEach(function (item) { item.remove(); });
      if (lead.trim) lead.trim.textContent = lead.trim.textContent.slice(lead.offset);
    }
    var seen = {};
    return lead.mentions.filter(function (mention) {
      var key = mention.label.toLowerCase() + " " + (mention.href || "");
      if (seen[key]) return false;
      seen[key] = true;
      return true;
    });
  }

  // The row of mentions above the text of a post, as an element. mentions: [{label, href}] (also the lead_mentions of the server).
  function rowNode(mentions, tr) {
    var t = tr || defaultTr;
    var list = document.createElement("ul");
    list.className = "mention-row";
    list.setAttribute("aria-label", t("post.mention.row_label"));
    (mentions || []).forEach(function (mention) {
      var item = document.createElement("li");
      var href = webUrl(mention && mention.href);
      var chip = document.createElement(href ? "a" : "span");
      chip.className = "mention-chip";
      chip.textContent = String((mention && mention.label) || "");
      if (href) {
        chip.href = href;
        chip.rel = LINK_REL;
        chip.target = "_blank";
      }
      item.appendChild(chip);
      list.appendChild(item);
    });
    return list;
  }

  // The same row as HTML text, for a page that renders with template strings.
  function rowHtml(mentions, tr) {
    var t = tr || defaultTr;
    if (!mentions || !mentions.length) return "";
    return '<ul class="mention-row" aria-label="' + esc(t("post.mention.row_label")) + '">' + mentions.map(function (mention) {
      var href = webUrl(mention && mention.href);
      var label = esc((mention && mention.label) || "");
      return "<li>" + (href ? '<a class="mention-chip" href="' + esc(href) + '" rel="' + LINK_REL + '" target="_blank">' + label + "</a>" : '<span class="mention-chip">' + label + "</span>") + "</li>";
    }).join("") + "</ul>";
  }

  function make(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = String(text);
    return node;
  }

  // The mention field. options: host (the element that gets the field), t (the translation function), url (the suggestion route), onChange (called after each change of the chips).
  // The field gives: element, input, handles(), set(list), add(handle), clear(), commit() (adds a typed full handle; false when the typed text is not a handle), focus().
  function create(options) {
    var opts = options || {};
    var t = opts.t || defaultTr;
    var url = opts.url || SUGGEST_PATH;
    var id = "mention-field-" + (++counter);
    var S = { handles: [], options: [], active: -1, timer: null, sequence: 0, announceTimer: null };

    var root = make("div", "mention-field");
    var label = make("label", "mention-field-label", t("post.mention.label"));
    label.htmlFor = id + "-input";
    var box = make("div", "mention-field-box");
    var chips = make("ul", "mention-field-chips");
    chips.setAttribute("aria-label", t("post.mention.selected_label"));
    var input = make("input", "mention-field-input");
    input.type = "text";
    input.id = id + "-input";
    input.setAttribute("role", "combobox");
    input.setAttribute("aria-autocomplete", "list");
    input.setAttribute("aria-expanded", "false");
    input.setAttribute("aria-controls", id + "-list");
    input.autocomplete = "off";
    input.setAttribute("autocapitalize", "none");
    input.spellcheck = false;
    input.placeholder = t("post.mention.placeholder");
    var list = make("ul", "mention-field-list");
    list.id = id + "-list";
    list.setAttribute("role", "listbox");
    list.setAttribute("aria-label", t("post.mention.list_label"));
    list.hidden = true;
    var msg = make("p", "mention-field-msg");
    msg.setAttribute("aria-live", "polite");
    box.appendChild(chips);
    box.appendChild(input);
    [label, box, list, msg].forEach(function (node) { root.appendChild(node); });
    if (opts.host) opts.host.appendChild(root);

    function say(text) {
      msg.textContent = text || "";
    }

    function renderChips() {
      chips.replaceChildren();
      S.handles.forEach(function (handle) {
        var chip = make("li", "mention-chip");
        chip.dataset.handle = handle;
        chip.appendChild(make("span", "mention-chip-label", handle));
        var remove = make("button", "mention-chip-remove", "×");
        remove.type = "button";
        remove.setAttribute("aria-label", t("post.mention.remove", { handle: handle }));
        remove.addEventListener("click", function () {
          removeHandle(handle);
          input.focus();
        });
        chip.appendChild(remove);
        chips.appendChild(chip);
      });
      if (typeof opts.onChange === "function") opts.onChange(S.handles.slice());
    }

    function add(value) {
      var handle = normalizeHandle(value);
      if (!handle) return false;
      if (S.handles.indexOf(handle) !== -1) return true;
      if (S.handles.length >= MAX_MENTIONS) {
        say(t("post.mention.limit", { count: MAX_MENTIONS }));
        return false;
      }
      S.handles.push(handle);
      renderChips();
      say("");
      return true;
    }

    function removeHandle(handle) {
      S.handles = S.handles.filter(function (item) { return item !== handle; });
      renderChips();
      say("");
    }

    function close() {
      S.options = [];
      S.active = -1;
      list.replaceChildren();
      list.hidden = true;
      input.setAttribute("aria-expanded", "false");
      input.removeAttribute("aria-activedescendant");
    }

    function setActive(index) {
      S.active = index;
      Array.prototype.forEach.call(list.children, function (option, i) {
        option.setAttribute("aria-selected", i === index ? "true" : "false");
      });
      var current = list.children[index];
      if (current) {
        input.setAttribute("aria-activedescendant", current.id);
        // Keep the active option inside the list box. The list scrolls itself: the page must not scroll (the graph page has no element scroll calls).
        if (current.offsetTop < list.scrollTop) list.scrollTop = current.offsetTop;
        else if (current.offsetTop + current.offsetHeight > list.scrollTop + list.clientHeight) list.scrollTop = current.offsetTop + current.offsetHeight - list.clientHeight;
      } else {
        input.removeAttribute("aria-activedescendant");
      }
    }

    function choose(index) {
      var option = S.options[index];
      if (!option) return;
      if (add(option.handle)) input.value = "";
      close();
      input.focus();
    }

    function announce(count) {
      window.clearTimeout(S.announceTimer);
      S.announceTimer = window.setTimeout(function () { say(count ? t("post.mention.results", { count: count }) : ""); }, 400);
    }

    function show(entries) {
      S.options = entries;
      list.replaceChildren();
      entries.forEach(function (entry, i) {
        var option = make("li", "mention-option");
        option.id = id + "-option-" + i;
        option.setAttribute("role", "option");
        option.setAttribute("aria-selected", "false");
        option.dataset.handle = entry.handle;
        option.appendChild(make("span", "mention-option-handle", entry.typed ? t("post.mention.typed", { handle: entry.handle }) : entry.handle));
        if (entry.name) option.appendChild(make("span", "mention-option-name", entry.name));
        if (entry.source && ["following", "follower", "timeline", "local"].indexOf(entry.source) !== -1) option.appendChild(make("span", "mention-option-source", t("post.mention.source." + entry.source)));
        // The input keeps the focus: a press on an option does not move it.
        option.addEventListener("mousedown", function (event) { event.preventDefault(); });
        option.addEventListener("click", function () { choose(i); });
        list.appendChild(option);
      });
      if (!entries.length) {
        close();
        announce(0);
        return;
      }
      list.hidden = false;
      input.setAttribute("aria-expanded", "true");
      setActive(0);
      announce(entries.length);
    }

    function suggest() {
      var query = input.value.trim();
      var sequence = ++S.sequence;
      if (!query) {
        close();
        return;
      }
      var typed = normalizeHandle(query);
      var done = function (found) {
        if (sequence !== S.sequence) return;
        var entries = (found || []).filter(function (entry) {
          return entry && typeof entry.handle === "string" && S.handles.indexOf(entry.handle) === -1;
        }).map(function (entry) {
          return { handle: entry.handle, name: typeof entry.name === "string" ? entry.name : "", source: entry.source };
        });
        if (typed && S.handles.indexOf(typed) === -1 && !entries.some(function (entry) { return entry.handle === typed; })) entries.unshift({ handle: typed, typed: true });
        show(entries);
      };
      fetch(url + "?q=" + encodeURIComponent(query), { credentials: "same-origin", cache: "no-store", headers: { Accept: "application/json" } })
        .then(function (resp) { return resp.ok ? resp.json() : { suggestions: [] }; })
        .then(function (data) { done(Array.isArray(data && data.suggestions) ? data.suggestions : []); })
        .catch(function () { done([]); });
    }

    function commit() {
      var text = input.value.trim();
      if (!text) return true;
      if (add(text)) {
        input.value = "";
        close();
        return true;
      }
      if (!normalizeHandle(text)) say(t("post.mention.invalid"));
      input.focus();
      return false;
    }

    box.addEventListener("click", function (event) {
      if (event.target === box) input.focus();
    });
    input.addEventListener("input", function () {
      say("");
      window.clearTimeout(S.timer);
      S.timer = window.setTimeout(suggest, DEBOUNCE_MS);
    });
    input.addEventListener("blur", function () {
      window.setTimeout(close, 120);
    });
    input.addEventListener("keydown", function (event) {
      var open = !list.hidden && S.options.length > 0;
      var key = event.key;
      if (event.isComposing) return;
      if (key === "ArrowDown" || key === "ArrowUp") {
        event.preventDefault();
        if (!open) {
          suggest();
          return;
        }
        var step = key === "ArrowDown" ? 1 : -1;
        setActive((S.active + step + S.options.length) % S.options.length);
      } else if (key === "Enter") {
        // Enter in the mention field never sends the form.
        event.preventDefault();
        if (open && S.active >= 0) choose(S.active);
        else if (input.value.trim()) commit();
      } else if (key === "Tab") {
        if (open && S.active >= 0) {
          event.preventDefault();
          choose(S.active);
        } else if (normalizeHandle(input.value)) {
          event.preventDefault();
          commit();
        }
      } else if (key === "Escape") {
        if (open) {
          // The first Escape closes the list only, not the dialog.
          event.preventDefault();
          event.stopPropagation();
          close();
        }
      } else if (key === "Backspace") {
        if (!input.value && input.selectionStart === 0 && S.handles.length) {
          event.preventDefault();
          removeHandle(S.handles[S.handles.length - 1]);
        }
      } else if (key === " " || key === ",") {
        if (normalizeHandle(input.value)) {
          event.preventDefault();
          commit();
        }
      }
    });

    return {
      element: root,
      input: input,
      handles: function () { return S.handles.slice(); },
      set: function (handles) {
        S.handles = [];
        (handles || []).forEach(function (handle) {
          var normal = normalizeHandle(handle);
          if (normal && S.handles.indexOf(normal) === -1 && S.handles.length < MAX_MENTIONS) S.handles.push(normal);
        });
        input.value = "";
        close();
        say("");
        renderChips();
      },
      add: add,
      clear: function () {
        S.handles = [];
        input.value = "";
        close();
        say("");
        renderChips();
      },
      commit: commit,
      focus: function () { input.focus(); }
    };
  }

  window.ClaireMentionField = {
    MAX_MENTIONS: MAX_MENTIONS,
    create: create,
    composeContent: composeContent,
    splitText: splitText,
    splitHtml: splitHtml,
    rowNode: rowNode,
    rowHtml: rowHtml,
    normalizeHandle: normalizeHandle
  };
})();

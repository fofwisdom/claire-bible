/* Canonical Console UI HTML helpers for /account/*, /settings/*, /admin/*, and embedded /syndication consoles. */
(function (root) {
  "use strict";

  var SAFE_CARD_TAGS = { section: true, div: true, form: true, article: true };
  var ATTR_NAME_RE = /^[a-zA-Z_:][a-zA-Z0-9_.:-]*$/;

  function esc(v) {
    if (v == null) return "";
    return String(v).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }

  function icon(name) {
    if (!name) return "";
    if (root.ClaireIcons && typeof root.ClaireIcons.svg === "function") {
      var s = root.ClaireIcons.svg(name);
      if (s) return s;
    }
    return '<span data-icon="' + esc(name) + '"></span>';
  }

  function joinClasses() {
    var out = [];
    for (var i = 0; i < arguments.length; i += 1) {
      var part = arguments[i];
      if (part && String(part).trim()) out.push(String(part).trim());
    }
    return out.join(" ");
  }

  function attrsHtml(attrs) {
    if (!attrs || typeof attrs !== "object") return "";
    var parts = [];
    Object.keys(attrs).forEach(function (key) {
      if (!ATTR_NAME_RE.test(key)) return;
      var val = attrs[key];
      if (val === false || val == null) return;
      if (val === true) parts.push(" " + key);
      else parts.push(" " + key + '="' + esc(val) + '"');
    });
    return parts.join("");
  }

  function card(opts) {
    var o = opts || {};
    var tag = SAFE_CARD_TAGS[o.tag] ? o.tag : "section";
    var cls = joinClasses("console-subcard", o.split === false ? "no-split" : "", o.extraClass);
    var idAttr = o.id ? ' id="' + esc(o.id) + '"' : "";
    var ariaAttr = o.ariaLabel ? ' aria-label="' + esc(o.ariaLabel) + '"' : "";
    var titleContent = o.titleHtml != null ? String(o.titleHtml) : esc(o.title || "");
    var iconPart = o.icon ? icon(o.icon) + " " : "";
    var badgePart = o.badgeHtml ? " " + String(o.badgeHtml) : "";
    var headingHtml = (titleContent || o.icon || o.badgeHtml) ? "<h2>" + iconPart + titleContent + badgePart + "</h2>" : "";
    var headerHtml = o.actionsHtml ? '<div class="console-card-head">' + headingHtml + String(o.actionsHtml) + "</div>" : headingHtml;
    var hintHtml = "";
    if (o.hintHtml != null && o.hintHtml !== "") hintHtml = '<p class="hint">' + String(o.hintHtml) + "</p>";
    else if (o.hint != null && o.hint !== "") hintHtml = '<p class="hint">' + esc(o.hint) + "</p>";
    var bodyHtml = o.bodyHtml != null ? String(o.bodyHtml) : "";
    return "<" + tag + ' class="' + esc(cls) + '"' + idAttr + ariaAttr + attrsHtml(o.attrs) + ">" + headerHtml + hintHtml + bodyHtml + "</" + tag + ">";
  }

  function field(opts) {
    var o = opts || {};
    var cls = joinClasses("console-field", o.extraClass);
    var forAttr = o.id ? ' for="' + esc(o.id) + '"' : "";
    var labelContent = o.labelHtml != null ? String(o.labelHtml) : esc(o.label || "");
    var controlHtml = o.controlHtml != null ? String(o.controlHtml) : "";
    var hintHtml = "";
    if (o.hintHtml != null && o.hintHtml !== "") hintHtml = '<small class="console-field-hint">' + String(o.hintHtml) + "</small>";
    else if (o.hint != null && o.hint !== "") hintHtml = '<small class="console-field-hint">' + esc(o.hint) + "</small>";
    return '<label class="' + esc(cls) + '"' + forAttr + attrsHtml(o.attrs) + ">" + labelContent + controlHtml + hintHtml + "</label>";
  }

  function toggleRow(opts) {
    var o = opts || {};
    var idAttr = o.id ? ' id="' + esc(o.id) + '"' : "";
    var labelContent = o.labelHtml != null ? String(o.labelHtml) : esc(o.label || "");
    var labelEl = o.id ? '<label for="' + esc(o.id) + '"><strong>' + labelContent + "</strong></label>" : "<strong>" + labelContent + "</strong>";
    var descHtml = "";
    if (o.descHtml != null && o.descHtml !== "") descHtml = "<span>" + String(o.descHtml) + "</span>";
    else if (o.desc != null && o.desc !== "") descHtml = "<span>" + esc(o.desc) + "</span>";
    var checkedAttr = o.checked ? " checked" : "";
    var disabledAttr = o.disabled ? " disabled" : "";
    return '<div class="pref-row"><div class="pref-row-label">' + labelEl + descHtml + '</div><input' + idAttr + ' type="checkbox" switch' + checkedAttr + disabledAttr + attrsHtml(o.attrs) + "/></div>";
  }

  function notice(html, tone, extraClass, attrs) {
    var cls = joinClasses("pref-notice", extraClass);
    var toneVal = tone || "info";
    return '<div class="' + esc(cls) + '" data-tone="' + esc(toneVal) + '"' + attrsHtml(attrs) + ">" + (html != null ? String(html) : "") + "</div>";
  }

  function pill(text, tone, extraClass, attrs) {
    var cls = joinClasses("pref-pill", extraClass);
    var toneVal = tone || "neutral";
    return '<span class="' + esc(cls) + '" data-tone="' + esc(toneVal) + '"' + attrsHtml(attrs) + ">" + esc(text) + "</span>";
  }

  function table(opts) {
    var o = opts || {};
    var headers = Array.isArray(o.headers) ? o.headers : [];
    var tblCls = joinClasses("pref-table", o.extraClass);
    var ariaAttr = o.ariaLabel ? ' aria-label="' + esc(o.ariaLabel) + '"' : "";
    var caption = o.captionHtml ? "<caption>" + String(o.captionHtml) + "</caption>" : "";
    var thead = "";
    if (headers.length) {
      thead = "<thead><tr>" + headers.map(function (h) {
        if (h && typeof h === "object") {
          var thCls = h.className ? ' class="' + esc(h.className) + '"' : "";
          var thContent = h.html != null ? String(h.html) : esc(h.label || "");
          return "<th" + thCls + attrsHtml(h.attrs) + ">" + thContent + "</th>";
        }
        return "<th>" + esc(h) + "</th>";
      }).join("") + "</tr></thead>";
    }
    var tbodyIdAttr = o.tbodyId ? ' id="' + esc(o.tbodyId) + '"' : "";
    var bodyHtml = o.bodyHtml != null ? String(o.bodyHtml) : "";
    return '<div class="pref-table-wrap"><table class="' + esc(tblCls) + '"' + ariaAttr + ">" + caption + thead + "<tbody" + tbodyIdAttr + ">" + bodyHtml + "</tbody></table></div>";
  }

  function statRow(items, attrs) {
    var list = Array.isArray(items) ? items : [];
    var inner = list.map(function (item) {
      if (typeof item === "string") return item;
      var it = item || {};
      if (it.html != null) return String(it.html);
      var valHtml = it.valueHtml != null ? String(it.valueHtml) : esc(it.value != null ? it.value : "");
      var lblHtml = it.labelHtml != null ? String(it.labelHtml) : esc(it.label != null ? it.label : "");
      return '<div class="pref-stat"' + attrsHtml(it.attrs) + "><b>" + valHtml + "</b><span>" + lblHtml + "</span></div>";
    }).join("");
    return '<div class="pref-stat-row"' + attrsHtml(attrs) + ">" + inner + "</div>";
  }

  function kv(rows, attrs) {
    var list = Array.isArray(rows) ? rows : [];
    var inner = list.map(function (row) {
      if (Array.isArray(row)) {
        return "<dt>" + esc(row[0]) + "</dt><dd>" + esc(row[1]) + "</dd>";
      }
      var r = row || {};
      var dtHtml = r.labelHtml != null ? String(r.labelHtml) : esc(r.label != null ? r.label : "");
      var ddHtml = r.valueHtml != null ? String(r.valueHtml) : esc(r.value != null ? r.value : "");
      return "<dt" + attrsHtml(r.dtAttrs) + ">" + dtHtml + "</dt><dd" + attrsHtml(r.attrs) + ">" + ddHtml + "</dd>";
    }).join("");
    return '<dl class="console-kv"' + attrsHtml(attrs) + ">" + inner + "</dl>";
  }

  function result(id, attrs) {
    var idAttr = id ? ' id="' + esc(id) + '"' : "";
    return '<p class="result" role="status" aria-live="polite"' + idAttr + attrsHtml(attrs) + "></p>";
  }

  function btn(label, opts) {
    var o = opts || {};
    var variant = o.variant ? String(o.variant) : "";
    var tokens = variant ? variant.split(/\s+/) : [];
    var isAccent = tokens.indexOf("accent") >= 0 || tokens.indexOf("pri") >= 0 || tokens.indexOf("primary") >= 0;
    var isDanger = tokens.indexOf("danger") >= 0;
    var isSm = Boolean(o.sm) || o.size === "sm" || tokens.indexOf("sm") >= 0;
    var cls = joinClasses("pref-btn", isAccent ? "pref-btn-accent" : "", isDanger ? "pref-btn-danger" : "", isSm ? "pref-btn-sm" : "", o.extraClass);
    var idAttr = o.id ? ' id="' + esc(o.id) + '"' : "";
    var iconPart = o.icon ? icon(o.icon) + " " : "";
    var labelContent = o.labelHtml != null ? String(o.labelHtml) : esc(label || "");
    if (o.href != null) {
      return '<a class="' + esc(cls) + '" href="' + esc(o.href) + '"' + idAttr + attrsHtml(o.attrs) + ">" + iconPart + labelContent + "</a>";
    }
    var btnType = o.type ? String(o.type) : "button";
    var disabledAttr = o.disabled ? " disabled" : "";
    return '<button type="' + esc(btnType) + '" class="' + esc(cls) + '"' + idAttr + disabledAttr + attrsHtml(o.attrs) + ">" + iconPart + labelContent + "</button>";
  }

  function actions(html, extraClass) {
    var cls = joinClasses("console-actions", extraClass);
    return '<div class="' + esc(cls) + '">' + (html != null ? String(html) : "") + "</div>";
  }

  function disclosure(opts) {
    var o = opts || {};
    var cls = joinClasses("pref-disclosure", o.extraClass);
    var idAttr = o.id ? ' id="' + esc(o.id) + '"' : "";
    var openAttr = o.open ? " open" : "";
    var summaryContent = o.summaryHtml != null ? String(o.summaryHtml) : esc(o.summary || "");
    var countPart = o.count != null ? " " + pill(String(o.count), "neutral", "pref-disclosure-count") : "";
    var bodyHtml = o.bodyHtml != null ? String(o.bodyHtml) : "";
    return '<details class="' + esc(cls) + '"' + idAttr + openAttr + attrsHtml(o.attrs) + "><summary>" + summaryContent + countPart + '</summary><div class="pref-disclosure-body">' + bodyHtml + "</div></details>";
  }

  function resolveContainer(containerEl) {
    if (!containerEl) return null;
    if (typeof containerEl === "string") return document.querySelector(containerEl);
    return containerEl;
  }

  function formatTemplate(tmpl, params) {
    return String(tmpl).replace(/\{([a-zA-Z0-9_]+)\}/g, function (match, key) {
      return params && Object.prototype.hasOwnProperty.call(params, key) && params[key] != null ? String(params[key]) : match;
    });
  }

  function renderPagedDisclosure(containerEl, opts) {
    var host = resolveContainer(containerEl);
    if (!host) return null;
    var state = Object.assign({ pageSize: 5, open: false, items: [] }, opts || {});
    var pageSize = Math.max(1, Number(state.pageSize) || 5);
    var isOpen = Boolean(state.open);
    var visibleCount = pageSize;
    var countVal = state.count !== undefined ? state.count : (Array.isArray(state.items) ? state.items.length : 0);

    host.innerHTML = disclosure({
      id: state.id || "",
      summary: state.summary || "",
      summaryHtml: state.summaryHtml,
      count: countVal,
      open: isOpen,
      bodyHtml: "",
      extraClass: state.extraClass,
      attrs: state.attrs
    });

    var detailsEl = host.querySelector("details.pref-disclosure");
    var summaryEl = detailsEl ? detailsEl.querySelector("summary") : null;
    var bodyEl = detailsEl ? detailsEl.querySelector(".pref-disclosure-body") : null;
    if (!detailsEl || !bodyEl) return null;

    function updateSummaryCount() {
      if (!summaryEl) return;
      var items = Array.isArray(state.items) ? state.items : [];
      var nextCount = state.count !== undefined ? state.count : items.length;
      var pillEl = summaryEl.querySelector(".pref-disclosure-count");
      if (nextCount == null) {
        if (pillEl) pillEl.remove();
        return;
      }
      if (pillEl) {
        pillEl.textContent = String(nextCount);
      } else {
        summaryEl.insertAdjacentHTML("beforeend", " " + pill(String(nextCount), "neutral", "pref-disclosure-count"));
      }
    }

    function renderBody(focusMode) {
      var items = Array.isArray(state.items) ? state.items : [];
      if (!items.length) {
        bodyEl.innerHTML = state.emptyHtml != null ? String(state.emptyHtml) : "";
        return;
      }
      var shown = items.slice(0, visibleCount);
      var itemsHtml = typeof state.renderItems === "function" ? String(state.renderItems(shown, items) || "") : "";
      var remaining = Math.max(0, items.length - shown.length);
      var step = Math.min(pageSize, remaining);
      var footerBtns = "";
      if (remaining > 0) {
        var moreText = typeof state.moreLabel === "function"
          ? state.moreLabel(remaining, step)
          : (state.moreLabel != null ? formatTemplate(state.moreLabel, { remaining: remaining, step: step }) : "Show " + step + " more");
        footerBtns += btn(moreText, { sm: true, attrs: { "data-paged-more": "" } });
      }
      if (visibleCount > pageSize && state.collapseLabel) {
        var collapseText = typeof state.collapseLabel === "function"
          ? state.collapseLabel(pageSize, items.length)
          : formatTemplate(state.collapseLabel, { pageSize: pageSize, total: items.length });
        footerBtns += btn(collapseText, { sm: true, attrs: { "data-paged-collapse": "" } });
      }
      var footerHtml = footerBtns ? '<div class="pref-disclosure-footer console-actions">' + footerBtns + "</div>" : "";
      bodyEl.innerHTML = itemsHtml + footerHtml;

      if (focusMode === "more") {
        var nextMore = bodyEl.querySelector("[data-paged-more]");
        var nextCollapse = bodyEl.querySelector("[data-paged-collapse]");
        if (nextMore) nextMore.focus();
        else if (nextCollapse) nextCollapse.focus();
        else if (summaryEl) summaryEl.focus();
      } else if (focusMode === "collapse") {
        var restoredMore = bodyEl.querySelector("[data-paged-more]");
        if (restoredMore) restoredMore.focus();
        else if (summaryEl) summaryEl.focus();
      }
    }

    detailsEl.addEventListener("toggle", function () {
      isOpen = detailsEl.open;
    });

    bodyEl.addEventListener("click", function (ev) {
      var target = ev.target;
      if (!target || typeof target.closest !== "function") return;
      if (target.closest("[data-paged-more]")) {
        visibleCount += pageSize;
        isOpen = true;
        detailsEl.open = true;
        renderBody("more");
        return;
      }
      if (target.closest("[data-paged-collapse]")) {
        visibleCount = pageSize;
        isOpen = true;
        detailsEl.open = true;
        renderBody("collapse");
      }
    });

    renderBody(null);

    return {
      update: function (nextOpts) {
        state = Object.assign({}, state, nextOpts || {});
        pageSize = Math.max(1, Number(state.pageSize) || 5);
        if (nextOpts && Object.prototype.hasOwnProperty.call(nextOpts, "open")) {
          isOpen = Boolean(state.open);
          detailsEl.open = isOpen;
        }
        updateSummaryCount();
        renderBody(null);
      },
      getVisibleCount: function () { return visibleCount; },
      setOpen: function (val) {
        isOpen = Boolean(val);
        detailsEl.open = isOpen;
      }
    };
  }

  function normEntityText(val) {
    return String(val == null ? "" : val).trim().toLowerCase();
  }

  function entityKey(item) {
    if (!item || typeof item !== "object") return "";
    return normEntityText(item.type) + "::" + normEntityText(item.norm_name || item.name);
  }

  function cloneEntity(item) {
    var out = {};
    Object.keys(item || {}).forEach(function (k) { out[k] = item[k]; });
    out.type = String(out.type || "");
    out.name = String(out.name || "");
    if (out.norm_name == null) out.norm_name = normEntityText(out.name);
    if (!Array.isArray(out.aliases)) out.aliases = [];
    return out;
  }

  function mountEntityPicker(containerEl, opts) {
    var host = resolveContainer(containerEl);
    if (!host) return null;
    var o = opts || {};
    var idPrefix = String(o.idPrefix || "console-picker");
    var maxItems = Math.max(1, Number(o.maxItems) || 20);
    var labels = o.labels || {};
    var inputId = idPrefix + "-input";
    var listboxId = idPrefix + "-listbox";
    var statusId = idPrefix + "-status";
    var hintId = idPrefix + "-hint";
    var searchLabel = labels.searchLabel || o.label || "Entity search";
    var listboxLabel = labels.listboxLabel || o.label || "Search results";
    var selectedLabel = labels.selectedLabel || "Selected entities";

    var selectedItems = [];
    var selectedKeys = {};
    var options = [];
    var activeIdx = -1;
    var isOpen = false;
    var fetchSeq = 0;
    var debounceTimer = null;
    var skipNextFocusFetch = false;

    function addUnique(rawList) {
      selectedItems = [];
      selectedKeys = {};
      (Array.isArray(rawList) ? rawList : []).forEach(function (raw) {
        if (!raw || typeof raw !== "object") return;
        var item = cloneEntity(raw);
        if (!item.type || !item.name) return;
        var key = entityKey(item);
        if (selectedKeys[key] || selectedItems.length >= maxItems) return;
        selectedKeys[key] = true;
        selectedItems.push(item);
      });
    }
    addUnique(o.initialItems);

    var hintHtml = o.hint ? '<small class="console-field-hint" id="' + esc(hintId) + '">' + esc(o.hint) + "</small>" : "";
    var describedBy = (o.hint ? hintId + " " : "") + statusId;

    host.innerHTML =
      '<div class="console-entity-picker" data-entity-picker>' +
      '  <search class="console-picker-search" aria-label="' + esc(searchLabel) + '">' +
      '    <label class="console-field" for="' + esc(inputId) + '">' + esc(o.label || "") + hintHtml + "</label>" +
      '    <div class="console-picker-wrap">' +
      '      <input id="' + esc(inputId) + '" type="text" class="pref-input console-picker-input" data-picker-input role="combobox" aria-autocomplete="list" aria-expanded="false" aria-controls="' + esc(listboxId) + '" aria-activedescendant="" aria-invalid="false" aria-describedby="' + esc(describedBy) + '" autocomplete="off" autocorrect="off" autocapitalize="none" spellcheck="false" placeholder="' + esc(o.placeholder || "") + '"/>' +
      '      <ul id="' + esc(listboxId) + '" class="console-picker-listbox" data-picker-listbox role="listbox" aria-label="' + esc(listboxLabel) + '" hidden></ul>' +
      "    </div>" +
      '    <div class="console-picker-status-row">' +
      '      <p id="' + esc(statusId) + '" class="result console-picker-status" role="status" aria-live="polite" data-picker-status></p>' +
      '      <span class="console-picker-count" data-picker-count></span>' +
      "    </div>" +
      "  </search>" +
      '  <div class="console-picker-selected" data-picker-selected></div>' +
      "</div>";

    var rootEl = host.querySelector("[data-entity-picker]");
    var inputEl = host.querySelector("[data-picker-input]");
    var listboxEl = host.querySelector("[data-picker-listbox]");
    var statusEl = host.querySelector("[data-picker-status]");
    var countEl = host.querySelector("[data-picker-count]");
    var selectedEl = host.querySelector("[data-picker-selected]");

    function typeText(item) {
      if (typeof labels.typeLabel === "function") return String(labels.typeLabel(item.type, item) || item.type || "");
      return String(item.type || "");
    }

    function setStatus(message, isError) {
      statusEl.textContent = message ? String(message) : "";
      if (isError) {
        statusEl.setAttribute("data-state", "error");
        inputEl.setAttribute("aria-invalid", "true");
      } else {
        statusEl.removeAttribute("data-state");
        inputEl.setAttribute("aria-invalid", "false");
      }
    }

    function renderCount() {
      if (typeof labels.countFormat === "function") {
        countEl.textContent = String(labels.countFormat(selectedItems.length, maxItems));
      } else if (typeof labels.countFormat === "string") {
        countEl.textContent = formatTemplate(labels.countFormat, { count: selectedItems.length, max: maxItems });
      } else {
        countEl.textContent = selectedItems.length + " / " + maxItems;
      }
    }

    function removeLabelFor(item) {
      if (typeof labels.remove === "function") return String(labels.remove(item));
      if (typeof labels.remove === "string") {
        if (labels.remove.indexOf("{name}") >= 0) return formatTemplate(labels.remove, { name: item.name, type: typeText(item) });
        return labels.remove + " " + item.name;
      }
      return "Remove " + item.name;
    }

    function renderChips() {
      renderCount();
      if (!selectedItems.length) {
        selectedEl.innerHTML = '<p class="hint console-picker-empty">' + esc(labels.empty || "") + "</p>";
        return;
      }
      var itemsHtml = selectedItems.map(function (item, idx) {
        var metaHtml = typeof o.formatChipMeta === "function" ? String(o.formatChipMeta(item) || "") : "";
        var metaPart = metaHtml ? '<span class="console-seed-chip-meta">' + metaHtml + "</span>" : "";
        return (
          '<li class="pref-pill console-seed-chip" data-seed-type="' + esc(item.type) + '" data-seed-name="' + esc(item.name) + '">' +
          '<span class="console-seed-chip-type">' + esc(typeText(item)) + "</span>" +
          '<span class="console-seed-chip-name">' + esc(item.name) + "</span>" +
          metaPart +
          '<button type="button" class="console-seed-chip-remove" data-seed-remove="' + idx + '" aria-label="' + esc(removeLabelFor(item)) + '"><span aria-hidden="true">&times;</span></button>' +
          "</li>"
        );
      }).join("");
      selectedEl.innerHTML = '<ul class="console-seed-chips" role="list" aria-label="' + esc(selectedLabel) + '">' + itemsHtml + "</ul>";
    }

    function closeListbox() {
      fetchSeq += 1;
      if (debounceTimer) {
        clearTimeout(debounceTimer);
        debounceTimer = null;
      }
      listboxEl.hidden = true;
      inputEl.setAttribute("aria-expanded", "false");
      inputEl.setAttribute("aria-activedescendant", "");
      activeIdx = -1;
      isOpen = false;
    }

    function openListbox() {
      listboxEl.hidden = false;
      inputEl.setAttribute("aria-expanded", "true");
      isOpen = true;
    }

    function isOptionDisabled(idx) {
      var item = options[idx];
      return !item || Boolean(selectedKeys[entityKey(item)]);
    }

    function setActiveIdx(nextIdx) {
      activeIdx = nextIdx;
      var optEls = listboxEl.querySelectorAll("[data-opt-idx]");
      Array.prototype.forEach.call(optEls, function (el) {
        var idx = Number(el.getAttribute("data-opt-idx"));
        var active = idx === activeIdx;
        el.classList.toggle("is-active", active);
        el.setAttribute("aria-selected", active ? "true" : "false");
      });
      if (activeIdx >= 0) {
        var activeEl = listboxEl.querySelector('[data-opt-idx="' + activeIdx + '"]');
        if (activeEl) {
          inputEl.setAttribute("aria-activedescendant", activeEl.id);
          if (typeof activeEl.scrollIntoView === "function") activeEl.scrollIntoView({ block: "nearest" });
          return;
        }
      }
      inputEl.setAttribute("aria-activedescendant", "");
    }

    function renderListbox(items, loading) {
      if (loading) {
        options = [];
        activeIdx = -1;
        listboxEl.innerHTML = '<li class="console-picker-empty-opt" role="presentation">' + esc(labels.loading || "Loading...") + "</li>";
        inputEl.setAttribute("aria-activedescendant", "");
        openListbox();
        return;
      }
      options = (Array.isArray(items) ? items : []).filter(function (it) {
        return it && typeof it === "object" && it.type && it.name;
      }).map(cloneEntity);
      activeIdx = -1;
      inputEl.setAttribute("aria-activedescendant", "");
      if (!options.length) {
        listboxEl.innerHTML = '<li class="console-picker-empty-opt" role="presentation">' + esc(labels.noMatches || "No matching entities") + "</li>";
        openListbox();
        return;
      }
      listboxEl.innerHTML = options.map(function (item, idx) {
        var already = Boolean(selectedKeys[entityKey(item)]);
        var aliases = Array.isArray(item.aliases) ? item.aliases.filter(function (a) { return a && normEntityText(a) !== normEntityText(item.name); }) : [];
        var aliasPart = aliases.length ? '<span class="console-picker-aliases">' + esc(aliases.slice(0, 3).join(", ")) + "</span>" : "";
        var badgeHtml = typeof o.formatOptionBadge === "function" ? String(o.formatOptionBadge(item) || "") : "";
        var badgePart = badgeHtml ? '<span class="console-picker-badge">' + badgeHtml + "</span>" : "";
        return (
          '<li id="' + esc(idPrefix + "-opt-" + idx) + '" class="console-picker-option" role="option" data-opt-idx="' + idx + '" data-seed-type="' + esc(item.type) + '" data-seed-name="' + esc(item.name) + '" aria-selected="false"' + (already ? ' aria-disabled="true"' : "") + ">" +
          '<span class="console-picker-option-main"><span class="pref-pill console-picker-type" data-tone="neutral">' + esc(typeText(item)) + '</span><strong class="console-picker-name">' + esc(item.name) + "</strong>" + aliasPart + "</span>" +
          badgePart +
          "</li>"
        );
      }).join("");
      openListbox();
    }

    function moveActive(delta) {
      if (!options.length) return;
      var enabled = [];
      for (var i = 0; i < options.length; i += 1) {
        if (!isOptionDisabled(i)) enabled.push(i);
      }
      if (!enabled.length) return;
      var pos = enabled.indexOf(activeIdx);
      if (pos < 0) {
        setActiveIdx(delta > 0 ? enabled[0] : enabled[enabled.length - 1]);
      } else {
        var nextPos = (pos + delta + enabled.length) % enabled.length;
        setActiveIdx(enabled[nextPos]);
      }
    }

    function selectOption(idx) {
      var item = options[idx];
      if (!item || isOptionDisabled(idx)) return;
      if (selectedItems.length >= maxItems) {
        var maxMsg = labels.maxReached ? formatTemplate(labels.maxReached, { max: maxItems }) : "Maximum " + maxItems + " entities allowed.";
        setStatus(maxMsg, true);
        closeListbox();
        return;
      }
      selectedKeys[entityKey(item)] = true;
      selectedItems.push(item);
      inputEl.value = "";
      closeListbox();
      renderChips();
      setStatus(labels.added ? formatTemplate(labels.added, { name: item.name }) : "", false);
      if (typeof o.onChange === "function") o.onChange(selectedItems.map(cloneEntity));
      if (document.activeElement !== inputEl) {
        skipNextFocusFetch = true;
        inputEl.focus();
      }
    }

    function runFetch(query, shouldOpen) {
      if (typeof o.fetchOptions !== "function") return Promise.resolve([]);
      fetchSeq += 1;
      var mySeq = fetchSeq;
      if (shouldOpen) renderListbox([], true);
      return Promise.resolve().then(function () {
        return o.fetchOptions(query);
      }).then(function (res) {
        if (mySeq !== fetchSeq) return [];
        var list = Array.isArray(res) ? res : (res && Array.isArray(res.entities) ? res.entities : []);
        if (document.activeElement === inputEl) renderListbox(list, false);
        return list;
      }).catch(function () {
        if (mySeq !== fetchSeq) return [];
        closeListbox();
        return [];
      });
    }

    inputEl.addEventListener("focus", function () {
      if (skipNextFocusFetch) {
        skipNextFocusFetch = false;
        return;
      }
      runFetch(inputEl.value.trim(), true);
    });

    inputEl.addEventListener("input", function () {
      setStatus("", false);
      if (debounceTimer) clearTimeout(debounceTimer);
      debounceTimer = setTimeout(function () {
        runFetch(inputEl.value.trim(), true);
      }, 150);
    });

    inputEl.addEventListener("keydown", function (ev) {
      if (ev.key === "Enter") {
        if (ev.isComposing || ev.keyCode === 229) return;
        ev.preventDefault();
        if (isOpen && activeIdx >= 0 && !isOptionDisabled(activeIdx)) {
          selectOption(activeIdx);
          return;
        }
        var blockedMsg = labels.freeTextBlocked || "Select an entity from the search results. Free text cannot be added.";
        setStatus(blockedMsg, true);
        return;
      }
      if (ev.key === "ArrowDown") {
        if (ev.isComposing || ev.keyCode === 229) return;
        ev.preventDefault();
        if (!isOpen) {
          runFetch(inputEl.value.trim(), true);
          return;
        }
        moveActive(1);
        return;
      }
      if (ev.key === "ArrowUp") {
        if (ev.isComposing || ev.keyCode === 229) return;
        ev.preventDefault();
        if (isOpen) moveActive(-1);
        return;
      }
      if (ev.key === "Escape") {
        if (isOpen) {
          ev.preventDefault();
          ev.stopPropagation();
          closeListbox();
        }
      }
    });

    listboxEl.addEventListener("mousedown", function (ev) {
      ev.preventDefault();
    });

    listboxEl.addEventListener("click", function (ev) {
      var opt = ev.target && typeof ev.target.closest === "function" ? ev.target.closest("[data-opt-idx]") : null;
      if (!opt || opt.getAttribute("aria-disabled") === "true") return;
      selectOption(Number(opt.getAttribute("data-opt-idx")));
    });

    selectedEl.addEventListener("click", function (ev) {
      var rmBtn = ev.target && typeof ev.target.closest === "function" ? ev.target.closest("[data-seed-remove]") : null;
      if (!rmBtn) return;
      var idx = Number(rmBtn.getAttribute("data-seed-remove"));
      if (idx < 0 || idx >= selectedItems.length) return;
      var removed = selectedItems.splice(idx, 1)[0];
      delete selectedKeys[entityKey(removed)];
      renderChips();
      if (isOpen && options.length) renderListbox(options, false);
      setStatus(labels.removed ? formatTemplate(labels.removed, { name: removed.name }) : "", false);
      if (typeof o.onChange === "function") o.onChange(selectedItems.map(cloneEntity));
      var remainingBtns = selectedEl.querySelectorAll("[data-seed-remove]");
      if (remainingBtns.length) {
        var focusTarget = remainingBtns[Math.min(idx, remainingBtns.length - 1)];
        if (focusTarget) focusTarget.focus();
      } else {
        skipNextFocusFetch = true;
        inputEl.focus();
      }
    });

    rootEl.addEventListener("focusout", function (ev) {
      if (!ev.relatedTarget || !rootEl.contains(ev.relatedTarget)) closeListbox();
    });

    function onDocumentPointerDown(ev) {
      if (!document.body.contains(rootEl)) {
        document.removeEventListener("mousedown", onDocumentPointerDown);
        return;
      }
      if (!rootEl.contains(ev.target)) closeListbox();
    }
    document.addEventListener("mousedown", onDocumentPointerDown);

    renderChips();

    return {
      getItems: function () { return selectedItems.map(cloneEntity); },
      setItems: function (items) {
        addUnique(items);
        renderChips();
        setStatus("", false);
        if (isOpen && options.length) renderListbox(options, false);
      },
      refresh: function () {
        renderChips();
        if (isOpen || document.activeElement === inputEl) return runFetch(inputEl.value.trim(), true);
        return Promise.resolve([]);
      }
    };
  }

  var matchGraphSeq = 0;

  function truncateSvgText(text, maxChars) {
    var s = String(text == null ? "" : text);
    if (s.length <= maxChars) return s;
    return s.slice(0, Math.max(1, maxChars - 1)) + "…";
  }

  function seedFilterKey(type, normName, name) {
    return normEntityText(type) + "::" + normEntityText(normName || name);
  }

  function renderMatchGraph(containerEl, opts) {
    var host = resolveContainer(containerEl);
    if (!host) return null;
    var o = opts || {};
    var userSeeds = Array.isArray(o.userSeeds) ? o.userSeeds : [];
    var edges = Array.isArray(o.edges) ? o.edges : [];
    var matchedKbs = Array.isArray(o.matchedKbs) ? o.matchedKbs : [];
    var selectedFilter = o.selectedFilter || null;
    var labels = o.labels || {};

    matchGraphSeq += 1;
    var titleId = "cmg-title-" + matchGraphSeq;
    var descId = "cmg-desc-" + matchGraphSeq;
    var titleText = labels.title || "Seed Match Graph";
    var descText = labels.desc || "Links between your personal seed entities and matching shared knowledge bases.";
    var leftTitle = labels.leftTitle || "Your seeds";
    var rightTitle = labels.rightTitle || "Matched shared KBs";
    var exactLegend = labels.exactLegend || "Exact match";
    var aliasLegend = labels.aliasLegend || "Alias match";
    var emptySeeds = labels.emptySeeds || "No seed entities selected.";
    var emptyMatches = labels.emptyMatches || "No matching shared KBs yet.";

    var activeSeedKey = selectedFilter && selectedFilter.kind === "seed" ? seedFilterKey(selectedFilter.type, selectedFilter.norm_name, selectedFilter.name) : "";
    var activeKbNum = selectedFilter && selectedFilter.kind === "kb" ? String(selectedFilter.number) : "";
    var hasFilter = Boolean(activeSeedKey || activeKbNum);

    var connectedSeedKeys = {};
    var connectedKbNums = {};
    edges.forEach(function (edge) {
      var sKey = seedFilterKey(edge.user_type, edge.user_norm_name, edge.user_name);
      var kNum = String(edge.kb_number);
      if (activeSeedKey && sKey === activeSeedKey) {
        connectedSeedKeys[sKey] = true;
        connectedKbNums[kNum] = true;
      }
      if (activeKbNum && kNum === activeKbNum) {
        connectedKbNums[kNum] = true;
        connectedSeedKeys[sKey] = true;
      }
    });

    var W = 760;
    var leftX = 16;
    var nodeW = 248;
    var rightX = 496;
    var leftH = 48;
    var rightH = 54;
    var rowStep = 66;
    var topY = 42;
    var rows = Math.max(userSeeds.length, matchedKbs.length, 1);
    var H = Math.max(156, topY + rows * rowStep + 16);

    var leftPos = {};
    var seedNodesHtml = "";
    if (!userSeeds.length) {
      seedNodesHtml = '<text class="cmg-empty-text" x="' + leftX + '" y="' + (topY + 24) + '">' + esc(emptySeeds) + "</text>";
    } else {
      seedNodesHtml = userSeeds.map(function (seed, idx) {
        var y = topY + idx * rowStep;
        var sKey = seedFilterKey(seed.type, seed.norm_name, seed.name);
        leftPos[sKey] = { x: leftX + nodeW, cy: y + leftH / 2, seed: seed };
        var isSel = Boolean(activeSeedKey && sKey === activeSeedKey);
        var isDim = Boolean(hasFilter && !isSel && !connectedSeedKeys[sKey]);
        var cls = joinClasses("cmg-node cmg-node-seed", isSel ? "is-selected" : "", isDim ? "is-dimmed" : "");
        var ariaLabel = String(seed.name || "") + " (" + String(seed.type || "") + ")";
        return (
          '<g class="' + esc(cls) + '" role="button" tabindex="0" aria-pressed="' + (isSel ? "true" : "false") + '" aria-label="' + esc(ariaLabel) + '" data-cmg-kind="seed" data-cmg-type="' + esc(seed.type || "") + '" data-cmg-norm="' + esc(seed.norm_name || normEntityText(seed.name)) + '" data-cmg-name="' + esc(seed.name || "") + '">' +
          "<title>" + esc(ariaLabel) + "</title>" +
          '<rect class="cmg-node-box" x="' + leftX + '" y="' + y + '" width="' + nodeW + '" height="' + leftH + '" rx="8"/>' +
          '<text class="cmg-node-title" x="' + (leftX + 12) + '" y="' + (y + 20) + '">' + esc(truncateSvgText(seed.name, 22)) + "</text>" +
          '<text class="cmg-node-sub" x="' + (leftX + 12) + '" y="' + (y + 38) + '">' + esc(seed.type || "") + "</text>" +
          "</g>"
        );
      }).join("");
    }

    var rightPos = {};
    var kbExcludedMap = {};
    var kbNodesHtml = "";
    if (!matchedKbs.length) {
      kbNodesHtml = '<text class="cmg-empty-text" x="' + rightX + '" y="' + (topY + 24) + '">' + esc(emptyMatches) + "</text>";
    } else {
      kbNodesHtml = matchedKbs.map(function (kb, idx) {
        var y = topY + idx * rowStep;
        var kNum = String(kb.number);
        var isExcluded = Boolean(kb.excluded);
        kbExcludedMap[kNum] = isExcluded;
        rightPos[kNum] = { x: rightX, cy: y + rightH / 2, kb: kb };
        var isSel = Boolean(activeKbNum && kNum === activeKbNum);
        var isDim = Boolean(hasFilter && !isSel && !connectedKbNums[kNum]);
        var cls = joinClasses("cmg-node cmg-node-kb", isSel ? "is-selected" : "", isExcluded ? "is-excluded" : "", isDim ? "is-dimmed" : "");
        var countNum = kb.candidate_count != null ? Number(kb.candidate_count) : 0;
        var metaParts = [];
        if (kb.mode) metaParts.push(String(kb.mode));
        metaParts.push(String(countNum));
        var metaText = metaParts.join(" · ");
        var ariaLabel = String(kb.label || kNum) + " (" + metaText + (isExcluded ? ", excluded" : "") + ")";
        var exclMark = isExcluded ? '<text class="cmg-node-badge" x="' + (rightX + nodeW - 12) + '" y="' + (y + 21) + '" text-anchor="end">' + esc(labels.excludedMark || "excluded") + "</text>" : "";
        return (
          '<g class="' + esc(cls) + '" role="button" tabindex="0" aria-pressed="' + (isSel ? "true" : "false") + '" aria-label="' + esc(ariaLabel) + '" data-cmg-kind="kb" data-cmg-number="' + esc(kNum) + '" data-cmg-label="' + esc(kb.label || "") + '"' + (isExcluded ? ' data-excluded="true"' : "") + ">" +
          "<title>" + esc(ariaLabel) + "</title>" +
          '<rect class="cmg-node-box" x="' + rightX + '" y="' + y + '" width="' + nodeW + '" height="' + rightH + '" rx="8"/>' +
          '<text class="cmg-node-title" x="' + (rightX + 12) + '" y="' + (y + 21) + '">' + esc(truncateSvgText(kb.label || kNum, isExcluded ? 15 : 22)) + "</text>" +
          exclMark +
          '<text class="cmg-node-sub" x="' + (rightX + 12) + '" y="' + (y + 41) + '">' + esc(metaText) + "</text>" +
          "</g>"
        );
      }).join("");
    }

    var edgesHtml = edges.map(function (edge) {
      var sKey = seedFilterKey(edge.user_type, edge.user_norm_name, edge.user_name);
      var kNum = String(edge.kb_number);
      var from = leftPos[sKey];
      var to = rightPos[kNum];
      if (!from || !to) return "";
      var midX = Math.round((from.x + to.x) / 2);
      var d = "M " + from.x + " " + from.cy + " C " + midX + " " + from.cy + ", " + midX + " " + to.cy + ", " + to.x + " " + to.cy;
      var isAlias = edge.match_kind === "alias";
      var isExcl = Boolean(edge.excluded || kbExcludedMap[kNum]);
      var isMatchFilter = (activeSeedKey && sKey === activeSeedKey) || (activeKbNum && kNum === activeKbNum);
      var isDim = Boolean(hasFilter && !isMatchFilter);
      var cls = joinClasses("cmg-edge", isAlias ? "cmg-edge-alias" : "cmg-edge-exact", isExcl ? "is-excluded" : "", isMatchFilter ? "is-selected" : "", isDim ? "is-dimmed" : "");
      var edgeTitle = String(edge.user_name || "") + " -> " + String(edge.kb_label || kNum) + " (" + String(edge.kb_seed_name || "") + ", " + (isAlias ? "alias" : "exact") + ")";
      return '<path class="' + esc(cls) + '" d="' + d + '"><title>' + esc(edgeTitle) + "</title></path>";
    }).join("");

    var filterBarHtml = "";
    if (hasFilter) {
      var clearLabel = labels.clearFilter || "Clear filter";
      var activeLabel = labels.filterActive ? formatTemplate(labels.filterActive, { label: selectedFilter.name || selectedFilter.label || selectedFilter.number || "" }) : (selectedFilter.name || selectedFilter.label || selectedFilter.number || "");
      filterBarHtml = '<span class="cmg-filter-bar">' + pill(activeLabel, "accent") + btn(clearLabel, { sm: true, attrs: { "data-cmg-clear-filter": "" } }) + "</span>";
    }

    host.innerHTML =
      '<figure class="console-match-graph">' +
      '  <div class="console-match-graph-wrap" tabindex="0" role="region" aria-label="' + esc(titleText) + '">' +
      '    <svg class="console-match-graph-svg" role="img" aria-labelledby="' + esc(titleId + " " + descId) + '" viewBox="0 0 ' + W + " " + H + '">' +
      '      <title id="' + esc(titleId) + '">' + esc(titleText) + "</title>" +
      '      <desc id="' + esc(descId) + '">' + esc(descText) + "</desc>" +
      '      <text class="cmg-col-title" x="' + leftX + '" y="24">' + esc(leftTitle) + "</text>" +
      '      <text class="cmg-col-title" x="' + rightX + '" y="24">' + esc(rightTitle) + "</text>" +
      '      <g class="cmg-edges">' + edgesHtml + "</g>" +
      '      <g class="cmg-nodes">' + seedNodesHtml + kbNodesHtml + "</g>" +
      "    </svg>" +
      "  </div>" +
      '  <figcaption class="console-match-graph-caption">' +
      '    <span class="cmg-legend">' +
      '      <span class="cmg-legend-item"><span class="cmg-swatch cmg-swatch-exact" aria-hidden="true"></span><span>' + esc(exactLegend) + "</span></span>" +
      '      <span class="cmg-legend-item"><span class="cmg-swatch cmg-swatch-alias" aria-hidden="true"></span><span>' + esc(aliasLegend) + "</span></span>" +
      "    </span>" +
      filterBarHtml +
      "  </figcaption>" +
      "</figure>";

    function activateNode(nodeEl) {
      if (typeof o.onSelectFilter !== "function") return;
      var kind = nodeEl.getAttribute("data-cmg-kind");
      if (kind === "seed") {
        var sType = nodeEl.getAttribute("data-cmg-type") || "";
        var sNorm = nodeEl.getAttribute("data-cmg-norm") || "";
        var sName = nodeEl.getAttribute("data-cmg-name") || "";
        var clickedKey = seedFilterKey(sType, sNorm, sName);
        if (activeSeedKey && clickedKey === activeSeedKey) o.onSelectFilter(null);
        else o.onSelectFilter({ kind: "seed", type: sType, norm_name: sNorm, name: sName });
        return;
      }
      if (kind === "kb") {
        var kNum = nodeEl.getAttribute("data-cmg-number") || "";
        var kLabel = nodeEl.getAttribute("data-cmg-label") || "";
        if (activeKbNum && kNum === activeKbNum) o.onSelectFilter(null);
        else o.onSelectFilter({ kind: "kb", number: kNum, label: kLabel });
      }
    }

    var svgEl = host.querySelector(".console-match-graph-svg");
    if (svgEl) {
      svgEl.addEventListener("click", function (ev) {
        var node = ev.target && typeof ev.target.closest === "function" ? ev.target.closest(".cmg-node[data-cmg-kind]") : null;
        if (node) activateNode(node);
      });
      svgEl.addEventListener("keydown", function (ev) {
        if (ev.key !== "Enter" && ev.key !== " ") return;
        var node = ev.target && typeof ev.target.closest === "function" ? ev.target.closest(".cmg-node[data-cmg-kind]") : null;
        if (!node) return;
        ev.preventDefault();
        activateNode(node);
      });
    }

    var clearBtn = host.querySelector("[data-cmg-clear-filter]");
    if (clearBtn && typeof o.onSelectFilter === "function") {
      clearBtn.addEventListener("click", function () {
        o.onSelectFilter(null);
      });
    }

    return host.querySelector(".console-match-graph");
  }

  // --- Step-up through an external IdP (external IdP completion design Section 12.3) ---

  function tr(key, params) {
    return root.ClaireI18n.t(key, params);
  }

  // The ways of a step-up for this account, from the console bootstrap: {password: <bool>, idps: [{id, display_name}]}.
  function reauthOptions() {
    var node = document.getElementById("console-bootstrap");
    var data = {};
    try {
      data = node ? JSON.parse(node.textContent || "{}") : {};
    } catch (err) {
      data = {};
    }
    var reauth = data.reauth || {};
    return { password: reauth.password === true, idps: Array.isArray(reauth.idps) ? reauth.idps : [] };
  }

  // Start the step-up at one IdP entry: Claire gives the authorization URL, and the browser goes to the IdP. After the sign-in there, the IdP returns to this page with `?reauth=done`.
  function startIdpReauth(id, onError) {
    return fetch("/api/auth/reauth/oidc/" + encodeURIComponent(id) + "/start", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "Accept": "application/json" },
      body: JSON.stringify({ return_to: root.location.pathname + root.location.search })
    }).then(function (resp) {
      return resp.json().catch(function () { return {}; }).then(function (body) {
        if (resp.ok && body && typeof body.authorization_url === "string") {
          root.location.assign(body.authorization_url);
          return;
        }
        if (typeof onError === "function") onError(tr("console.js.reauth.idp_failed"));
      });
    }).catch(function () {
      if (typeof onError === "function") onError(tr("console.js.common.network_error"));
    });
  }

  // Fill each `[data-reauth-idps]` place under `scope` with one button for each IdP of the account. When the account has no usable password, hide each `[data-reauth-password]` element (the password field, its text, and its submit button).
  function mountReauth(scope) {
    var base = scope || document;
    var opts = reauthOptions();
    Array.prototype.forEach.call(base.querySelectorAll("[data-reauth-idps]"), function (slot) {
      if (!opts.idps.length) {
        // No password and no IdP that can confirm the identity: the place tells the person to sign in again.
        slot.hidden = opts.password;
        slot.innerHTML = opts.password ? "" : '<p class="hint" data-reauth-none>' + esc(tr("console.js.reauth.none")) + "</p>";
        return;
      }
      var buttons = opts.idps.map(function (idp) {
        return btn(tr("console.js.reauth.idp_button", { name: idp.display_name }), { attrs: { "data-reauth-idp": idp.id } });
      }).join("");
      slot.innerHTML = buttons + result(null, { "data-reauth-idp-result": "" });
      slot.hidden = false;
      var status = slot.querySelector("[data-reauth-idp-result]");
      Array.prototype.forEach.call(slot.querySelectorAll("[data-reauth-idp]"), function (button) {
        button.addEventListener("click", function () {
          button.disabled = true;
          startIdpReauth(button.getAttribute("data-reauth-idp"), function (message) {
            button.disabled = false;
            if (status) {
              status.textContent = message;
              status.setAttribute("data-state", "error");
            }
          });
        });
      });
    });
    if (!opts.password) {
      Array.prototype.forEach.call(base.querySelectorAll("[data-reauth-password]"), function (node) {
        node.hidden = true;
        Array.prototype.forEach.call(node.querySelectorAll("input"), function (input) {
          input.required = false;
          input.disabled = true;
        });
      });
    }
  }

  // After the IdP returns, the page address has `reauth=done` or `reauth=cancelled`: show the result above the page content one time and remove the parameter.
  function showReauthResult() {
    var params = new URLSearchParams(root.location.search);
    var value = params.get("reauth");
    if (value !== "done" && value !== "cancelled") return;
    params.delete("reauth");
    var query = params.toString();
    root.history.replaceState(null, "", root.location.pathname + (query ? "?" + query : "") + root.location.hash);
    var main = document.getElementById("console-main");
    if (!main) return;
    var text = value === "done" ? tr("console.js.reauth.idp_done") : tr("console.js.reauth.idp_cancelled");
    main.insertAdjacentHTML("afterbegin", notice(esc(text), value === "done" ? "ok" : "warn", "", { "data-reauth-result": value, role: "status" }));
  }

  function bootReauth() {
    mountReauth(document);
    showReauthResult();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", bootReauth);
  } else {
    bootReauth();
  }

  root.ClaireConsoleUI = {
    reauthOptions: reauthOptions,
    startIdpReauth: startIdpReauth,
    mountReauth: mountReauth,
    esc: esc,
    icon: icon,
    card: card,
    field: field,
    toggleRow: toggleRow,
    notice: notice,
    pill: pill,
    table: table,
    statRow: statRow,
    kv: kv,
    result: result,
    btn: btn,
    actions: actions,
    disclosure: disclosure,
    renderPagedDisclosure: renderPagedDisclosure,
    mountEntityPicker: mountEntityPicker,
    renderMatchGraph: renderMatchGraph
  };
})(window);

/**
 * Claire Bible - Unified Document View Renderer & Controllers
 * Shared presentation layer across Workspace, Silvercord, and Syndication.
 */
(function (rootScope) {
  "use strict";

  var docContent = rootScope.ClaireDocContent || (typeof require === "function" ? require("./renderers/doc_content.js") : null);
  var esc = docContent ? docContent.esc : function (s) { return String(s == null ? "" : s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#39;"); };
  var renderPlainText = docContent ? docContent.renderPlainText : function (src) { return src ? "<p>" + esc(src) + "</p>" : ""; };
  var applyMathRendering = docContent ? docContent.applyMathRendering : function () {};
  var DOMPURIFY_OPTS = docContent ? docContent.DOMPURIFY_OPTS : { ADD_ATTR: ["target", "aria-hidden", "data-math", "style", "xmlns", "display", "class"], ADD_TAGS: ["mark", "math", "semantics", "mrow", "mi", "mo", "mn", "msup", "msub", "msubsup", "mfrac", "munder", "mover", "munderover", "mtable", "mtr", "mtd", "mtext", "mspace", "mpadded", "mphantom", "annotation", "span"] };

  var FS_STORAGE_KEY = "claireReadFS";
  var FONT_STORAGE_KEY = "claireReadFont";
  var MARKS_STORAGE_KEY = "claireEntityMarks";
  var FS_MIN = 12;
  var FS_MAX = 28;
  var FS_DEFAULT = 16;
  var ENTITY_CHAR_LIMIT = 400000;
  var ENTITY_NAME_LIMIT = 300;
  var LANG_RE = /^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{1,8})*$/;

  function langAttrValue(tag) {
    var clean = tag && LANG_RE.test(String(tag)) ? String(tag) : "";
    return ' lang="' + esc(clean) + '"';
  }

  function translate(opts, key, params) {
    if (opts && typeof opts.t === "function") return opts.t(key, params);
    if (typeof rootScope.ClaireI18n !== "undefined" && rootScope.ClaireI18n && typeof rootScope.ClaireI18n.t === "function") {
      return rootScope.ClaireI18n.t(key, params);
    }
    if (typeof rootScope.rtr === "function") return rootScope.rtr(key, params);
    if (!params) return String(key);
    return String(key).replace(/\{([a-zA-Z0-9_]+)\}/g, function (m, name) {
      return params[name] != null ? String(params[name]) : m;
    });
  }

  function iconHtml(name) {
    if (typeof rootScope.ClaireIcons !== "undefined" && rootScope.ClaireIcons && typeof rootScope.ClaireIcons.svg === "function") {
      return rootScope.ClaireIcons.svg(name);
    }
    return '<span data-icon="' + esc(name) + '"></span>';
  }

  function isWebUrl(u) {
    return Boolean(u) && /^https?:\/\//i.test(String(u).trim());
  }

  // Clean a stored body for innerHTML. Without a purifier it fails closed: the HTML is parsed in an inert document (DOMParser runs no script and loads nothing) and only its text is shown.
  function sanitizeHtml(rawHtml, opts) {
    if (!rawHtml) return "";
    var purifier = (opts && opts.purifier) || (typeof rootScope !== "undefined" ? rootScope.DOMPurify : null);
    if (purifier && typeof purifier.sanitize === "function") {
      return purifier.sanitize(rawHtml, DOMPURIFY_OPTS);
    }
    if (typeof DOMParser === "undefined") return "<p>" + esc(String(rawHtml)) + "</p>";
    return renderPlainText(new DOMParser().parseFromString(String(rawHtml), "text/html").body.textContent || "");
  }

  /* --- Reading Preferences (claireReadFS & claireReadFont) --- */
  function clampReadFS(val) {
    var num = parseInt(val, 10);
    if (!isFinite(num)) return FS_DEFAULT;
    return Math.max(FS_MIN, Math.min(FS_MAX, num));
  }

  function getReadFS() {
    try {
      if (typeof localStorage !== "undefined") {
        var raw = localStorage.getItem(FS_STORAGE_KEY);
        if (raw !== null && raw !== "") return clampReadFS(raw);
      }
    } catch (_) {}
    return FS_DEFAULT;
  }

  function setReadFS(nextSize) {
    var clamped = clampReadFS(nextSize);
    try {
      if (typeof localStorage !== "undefined") {
        localStorage.setItem(FS_STORAGE_KEY, String(clamped));
      }
    } catch (_) {}
    return clamped;
  }

  function adjustReadFS(delta) {
    return setReadFS(getReadFS() + Number(delta || 0));
  }

  function getReadFont() {
    try {
      if (typeof localStorage !== "undefined") {
        return localStorage.getItem(FONT_STORAGE_KEY) === "serif" ? "serif" : "sans";
      }
    } catch (_) {}
    return "sans";
  }

  function setReadFont(font) {
    var normalized = font === "serif" ? "serif" : "sans";
    try {
      if (typeof localStorage !== "undefined") {
        localStorage.setItem(FONT_STORAGE_KEY, normalized);
      }
    } catch (_) {}
    return normalized;
  }

  function toggleReadFont() {
    return setReadFont(getReadFont() === "serif" ? "sans" : "serif");
  }

  function applyReadingPrefs(stageEl, opts) {
    var fs = getReadFS();
    var font = getReadFont();
    if (stageEl && stageEl.style) {
      stageEl.style.setProperty("--doc-fs", fs + "px");
      stageEl.style.setProperty("--read-fs", fs + "px");
      if (stageEl.classList) stageEl.classList.toggle("font-serif", font === "serif");
    }
    if (opts && opts.fsLabelEl) {
      opts.fsLabelEl.textContent = String(fs);
    }
    if (opts && opts.fontBtnEl) {
      opts.fontBtnEl.textContent = translate(opts, font === "serif" ? "reader.font.serif" : "reader.font.sans");
      opts.fontBtnEl.setAttribute("aria-pressed", font === "serif" ? "true" : "false");
    }
    return { fontSize: fs, fontFamily: font };
  }

  function renderReadingControlsHtml(opts) {
    var o = opts || {};
    var fs = getReadFS();
    var font = getReadFont();
    var smallerTitle = translate(o, "reader.font.smaller");
    var largerTitle = translate(o, "reader.font.larger");
    var toggleTitle = translate(o, "reader.font.toggle");
    var fontLabel = translate(o, font === "serif" ? "reader.font.serif" : "reader.font.sans");
    return '<div class="doc-read-controls">' +
      '<button type="button" class="doc-ctl-btn" data-doc-font-delta="-1" title="' + esc(smallerTitle) + '" aria-label="' + esc(smallerTitle) + '">A-</button>' +
      (o.showSizeValue ? '<span class="doc-ctl-fs" data-doc-fs-label>' + esc(String(fs)) + '</span>' : '') +
      '<button type="button" class="doc-ctl-btn" data-doc-font-delta="1" title="' + esc(largerTitle) + '" aria-label="' + esc(largerTitle) + '">A+</button>' +
      '<button type="button" class="doc-ctl-btn" data-doc-font-toggle="1" aria-pressed="' + (font === "serif" ? "true" : "false") + '" title="' + esc(toggleTitle) + '" aria-label="' + esc(toggleTitle) + '">' + esc(fontLabel) + '</button>' +
      '</div>';
  }

  function bindReadingControls(root, stageEl, opts) {
    var o = opts || {};
    var sync = function () {
      var fsLabelEl = o.fsLabelEl || (root && root.querySelector ? root.querySelector("[data-doc-fs-label]") : null);
      var fontBtnEl = o.fontBtnEl || (root && root.querySelector ? root.querySelector("[data-doc-font-toggle]") : null);
      return applyReadingPrefs(stageEl, { t: o.t, fsLabelEl: fsLabelEl, fontBtnEl: fontBtnEl });
    };
    sync();
    if (!root || !root.querySelectorAll) return { sync: sync };
    root.querySelectorAll("[data-doc-font-delta]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        var delta = Number(btn.getAttribute("data-doc-font-delta") || 0);
        adjustReadFS(delta);
        var state = sync();
        if (typeof o.onChange === "function") o.onChange(state);
      });
    });
    root.querySelectorAll("[data-doc-font-toggle]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        toggleReadFont();
        var state = sync();
        if (typeof o.onChange === "function") o.onChange(state);
      });
    });
    return { sync: sync };
  }

  /* --- Zone 1: Metadata & Provenance Badges --- */
  function formatParserName(name, fallback) {
    if (!name) return fallback;
    if (name === "pypdfium2") return "PyPDFium2";
    if (name === "pypdf") return "PyPDF";
    if (name === "docling") return "Docling";
    return String(name);
  }

  function buildTruncMeta(dc, opts) {
    var meta = dc.meta || {};
    var isTrunc = Boolean(dc.raw_truncated || meta.raw_truncated);
    var isAppTrunc = isTrunc && Boolean(dc.appendix_truncated || meta.appendix_truncated);
    var isRefTrunc = isTrunc && Boolean(dc.references_truncated || meta.references_truncated);
    var isStt = Boolean(dc.is_stt || meta.is_stt || meta.stt_applied || meta.stt);
    var isSttTrunc = isStt && Boolean(dc.stt_truncated || meta.stt_truncated || isTrunc);
    var origChars = (dc.orig_chars || meta.orig_chars || dc.stt_orig_chars || meta.stt_orig_chars) || 0;
    var rawChars = (dc.raw_chars || meta.raw_chars || dc.stt_raw_chars || meta.stt_raw_chars) || 0;
    var truncTip = "";
    if (isAppTrunc && isRefTrunc) truncTip = translate(opts, "reader.trunc.appendix_references");
    else if (isRefTrunc) truncTip = translate(opts, "reader.trunc.references");
    else if (isAppTrunc) truncTip = translate(opts, "reader.trunc.appendix");
    else if (isSttTrunc) truncTip = translate(opts, "reader.trunc.stt");
    else if (isTrunc) truncTip = translate(opts, "reader.trunc.limit");
    if (truncTip && origChars > 0 && rawChars > 0) {
      truncTip += " (" + translate(opts, "reader.chars_cut", { orig: origChars.toLocaleString(), raw: rawChars.toLocaleString() }) + ")";
    }
    var truncKind = (isAppTrunc && isRefTrunc) ? "appendix-references" : (isRefTrunc ? "references" : (isAppTrunc ? "appendix" : (isSttTrunc ? "stt" : (isTrunc ? "limit" : ""))));
    return { isTrunc: isTrunc, isAppTrunc: isAppTrunc, isRefTrunc: isRefTrunc, isStt: isStt, isSttTrunc: isSttTrunc, origChars: origChars, rawChars: rawChars, truncTip: truncTip, truncKind: truncKind };
  }

  function renderDocMetaHtml(dc, opts) {
    if (!dc) return "";
    var o = typeof opts === "boolean" ? { showOrigin: opts } : (opts || {});
    var showOrigin = o.showOrigin !== false;
    var meta = dc.meta || {};
    var hasUrl = isWebUrl(dc.url);
    var canAccessRaw = Boolean(o.canAccessRaw) || Boolean(dc.can_access_raw);
    var isParserFallback = Boolean(dc.pdf_parser_fallback || meta.pdf_parser_fallback);
    var fallbackReason = dc.pdf_parser_fallback_reason || meta.pdf_parser_fallback_reason || translate(o, "reader.tag.parser_runtime_error");
    var parserRequested = dc.pdf_parser_requested || meta.pdf_parser_requested || "";
    var parserUsed = dc.pdf_parser_used || meta.pdf_parser_used || "";
    var isEncodingFlaw = Boolean(dc.pdf_encoding_flaw_detected || meta.pdf_encoding_flaw_detected);
    var encodingFlaws = dc.pdf_encoding_flaws || meta.pdf_encoding_flaws || [];
    var isScanned = Boolean(dc.pdf_is_scanned || meta.pdf_is_scanned);
    var hasTranscript = Boolean(dc.has_transcript || meta.has_transcript);
    var trunc = buildTruncMeta(dc, o);
    var isCc = !trunc.isStt && (hasTranscript || Boolean(meta.caption_status === "available" || (meta.transcript_source && meta.transcript_source !== "stt")));
    var isVlm = Boolean(dc.vlm_transcribed || meta.vlm_transcribed);
    var presentation = dc.presentation_pdf || meta.presentation_pdf || {};
    var hasPresentation = presentation.status === "available" && isWebUrl(presentation.public_url);
    var fallbackChars = (dc.raw_text ? dc.raw_text.length : 0) || (dc.detail ? dc.detail.length : 0);
    var totalChars = trunc.origChars || trunc.rawChars || fallbackChars;
    var charTip = "";
    if (trunc.origChars > 0 && trunc.rawChars > 0 && trunc.origChars !== trunc.rawChars) {
      charTip = translate(o, "reader.char_tip_cut", { orig: trunc.origChars.toLocaleString(), raw: trunc.rawChars.toLocaleString() });
    } else if (totalChars > 0) {
      charTip = translate(o, "reader.char_tip", { count: totalChars.toLocaleString() });
    }
    var hasRawLink = showOrigin && canAccessRaw && Boolean(dc.has_raw_file) && Boolean(o.rawHref || (dc.address && dc.address.raw_path));
    var hasRawText = Boolean(trunc.rawChars > 0 || dc.has_raw_file || (dc.raw_text && String(dc.raw_text).length > 0));
    var exModel = String(dc.extraction_model || "").trim();
    var exProvider = String(dc.extraction_provider || "").trim();
    // An agent client that sent no model name: the badge shows the name of the client.
    var exClient = exProvider === "agent_client" && !exModel ? String(dc.extraction_client || "").trim() : "";
    var exModelLabel = exModel || (exProvider === "agent_client" ? exClient : exProvider);

    var hasAnyFlags = trunc.isTrunc || trunc.isStt || isCc || isParserFallback || hasPresentation || isEncodingFlaw || isScanned || isVlm || hasRawText || Boolean(exModelLabel) || totalChars > 0;
    if ((showOrigin && !hasUrl && !hasRawLink && !trunc.isStt && !hasPresentation) && !hasAnyFlags) return "";
    if (!showOrigin && !hasAnyFlags) return "";

    var h = '<p class="docmeta"' + (charTip ? ' title="' + esc(charTip) + '"' : "") + ">";
    if (showOrigin) {
      var links = [];
      if (hasUrl) {
        links.push('<a href="' + esc(dc.url) + '" target="_blank" rel="noopener">' + esc(translate(o, "reader.open_source")) + "</a>");
      }
      // The raw file lives under the permalink (`U8`): without `dc.address` the link is omitted.
      var rawHref = o.rawHref || (dc.address && dc.address.raw_path) || "";
      if (canAccessRaw && dc.has_raw_file && rawHref) {
        links.push('<a href="' + esc(rawHref) + '" target="_blank" rel="noopener">' + iconHtml("doc") + " " + esc(translate(o, "reader.open_raw")) + "</a>");
      }
      if (trunc.isStt) {
        var sttAttr = o.sttOnclick ? ' onclick="' + esc(o.sttOnclick) + '"' : ' onclick="if(typeof openSttReader===\'function\'){openSttReader();}return false;"';
        links.push('<a href="#" class="stt-link" data-doc-open-stt="1"' + sttAttr + ' title="' + esc(translate(o, "reader.open_transcript_title")) + '">' + esc(translate(o, "reader.open_transcript")) + "</a>");
      }
      if (hasPresentation) {
        links.push('<a href="' + esc(presentation.public_url) + '" target="_blank" rel="noopener">↗ Presentation PDF</a>');
      }
      h += links.length ? ('<span class="docmeta-links">' + links.join(" ") + "</span>") : "<span></span>";
    }

    var tags = [];
    if (isParserFallback) {
      var reqName = formatParserName(parserRequested, "PyPDFium2");
      var usedName = formatParserName(parserUsed, "PyPDF");
      var fallbackTitle = translate(o, "reader.tag.parser_fallback", { requested: reqName, used: usedName });
      tags.push('<span class="prov det trunc-tag parser-fallback-tag" title="' + esc(translate(o, "reader.tag.fallback_reason", { reason: fallbackReason })) + '">' + iconHtml("warning") + " " + esc(fallbackTitle) + "</span>");
    }
    if (isEncodingFlaw) {
      var flawTxt = Array.isArray(encodingFlaws) && encodingFlaws.length ? encodingFlaws.join(", ") : translate(o, "reader.tag.encoding");
      tags.push('<span class="prov det trunc-tag encoding-flaw-tag" title="' + esc(translate(o, "reader.tag.encoding_detail", { detail: flawTxt })) + '">' + iconHtml("warning") + " " + esc(translate(o, "reader.tag.pdf_encoding")) + "</span>");
    }
    if (isScanned) {
      tags.push('<span class="prov det trunc-tag scanned-tag" title="' + esc(translate(o, "reader.tag.scanned_tip")) + '">' + iconHtml("camera") + " " + esc(translate(o, "reader.tag.scanned")) + "</span>");
    }
    if (hasPresentation) {
      var pdfChars = Number(presentation.raw_chars || 0);
      var pdfParser = String(presentation.parser_used || "").trim();
      var artifactState = presentation.artifact_path ? translate(o, "reader.tag.artifact_kept") : translate(o, "reader.tag.artifact_unknown");
      var bundleIcon = trunc.isStt ? (iconHtml("mic") + iconHtml("doc")) : (iconHtml("captions") + iconHtml("doc"));
      var bundleType = trunc.isStt ? "STT×PDF" : "CC×PDF";
      var bundleSource = translate(o, trunc.isStt ? "reader.tag.bundle_stt" : "reader.tag.bundle_cc");
      var metaParts = [];
      if (pdfChars > 0) metaParts.push(translate(o, "reader.chars", { count: pdfChars.toLocaleString() }));
      if (pdfParser) metaParts.push(pdfParser);
      if (presentation.parser_fallback) metaParts.push(translate(o, "reader.tag.docling_fallback"));
      var metaDetail = metaParts.length ? " (" + metaParts.join(" · ") + ")" : "";
      var tip = translate(o, "reader.tag.bundle_tip", { source: bundleSource }) + metaDetail + " · " + artifactState;
      tags.push('<span class="prov det focus-tag' + (trunc.isStt ? " stt-tag" : "") + '" title="' + esc(tip) + '">' + bundleIcon + " " + bundleType + "</span>");
    }
    if (trunc.isStt && !hasPresentation) {
      var sttLang = String(dc.stt_language || meta.stt_language || "").trim();
      var sttTip = sttLang ? translate(o, "reader.tag.stt_lang", { lang: sttLang }) : translate(o, "reader.tag.stt");
      tags.push('<span class="prov det focus-tag stt-tag" title="' + esc(sttTip) + '">' + iconHtml("mic") + " STT</span>");
    }
    if (isCc && !hasPresentation) {
      var capLang = String(dc.caption_language || meta.caption_language || "").trim();
      var ccTip = capLang ? translate(o, "reader.tag.cc_lang", { lang: capLang }) : translate(o, "reader.tag.cc");
      tags.push('<span class="prov det focus-tag cc-tag" title="' + esc(ccTip) + '">' + iconHtml("captions") + " CC</span>");
    }
    if (isVlm) {
      var vlmCount = Number((dc.vlm_images_count !== undefined ? dc.vlm_images_count : meta.vlm_images_count) || 0);
      var vlmModel = String(dc.vlm_model || meta.vlm_model || "").trim();
      var vlmLang = String(dc.vlm_language || meta.vlm_language || "").trim();
      var vlmLabel = translate(o, "reader.tag.vlm_label");
      if (vlmCount > 0) vlmLabel += " (" + translate(o, "reader.tag.images", { count: vlmCount.toLocaleString() }) + ")";
      var vlmTip = vlmLang ? translate(o, "reader.tag.vlm_lang", { lang: vlmLang }) : translate(o, "reader.tag.vlm");
      if (vlmCount > 0) vlmTip += " (" + translate(o, "reader.tag.images_transcribed", { count: vlmCount.toLocaleString() }) + ")";
      if (vlmModel) vlmTip += " · " + translate(o, "reader.tag.model", { model: vlmModel });
      tags.push('<span class="prov det focus-tag vlm-tag" title="' + esc(vlmTip) + '">' + iconHtml("image") + " " + esc(vlmLabel) + "</span>");
    }
    if (trunc.isTrunc) {
      var keptPartLabel = translate(o, "reader.source_kept_partial");
      if (trunc.origChars > 0 && trunc.rawChars > 0) {
        keptPartLabel += " (" + translate(o, "reader.chars_part", { raw: trunc.rawChars.toLocaleString(), orig: trunc.origChars.toLocaleString() }) + ")";
      } else if (trunc.rawChars > 0) {
        keptPartLabel += " (" + translate(o, "reader.chars", { count: trunc.rawChars.toLocaleString() }) + ")";
      }
      tags.push('<span class="prov det source-badge" data-source-badge="partial" data-trunc="' + esc(trunc.truncKind) + '" title="' + esc(trunc.truncTip) + '">' + esc(keptPartLabel) + "</span>");
    } else if (hasRawText) {
      tags.push('<span class="prov det source-badge" data-source-badge="full">' + esc(translate(o, "reader.source_kept")) + "</span>");
    }
    if (exModelLabel) {
      tags.push('<span class="prov det model-badge" data-model-badge="' + (exClient ? "client" : "model") + '" title="' + esc(translate(o, exClient ? "reader.client_tip" : "reader.model_tip")) + '">' + esc(exModelLabel) + "</span>");
    }

    if (tags.length) {
      h += '<span class="docmeta-tags">' + tags.join(" ") + "</span>";
    } else if (!showOrigin) {
      return "";
    }
    h += "</p>";
    return h;
  }

  function getDocMetaMessages(dc, opts) {
    if (!dc) return [];
    var o = opts || {};
    var meta = dc.meta || {};
    var messages = [];
    var isParserFallback = Boolean(dc.pdf_parser_fallback || meta.pdf_parser_fallback);
    var fallbackReason = dc.pdf_parser_fallback_reason || meta.pdf_parser_fallback_reason || translate(o, "reader.tag.parser_runtime_error");
    var parserRequested = dc.pdf_parser_requested || meta.pdf_parser_requested || "";
    var parserUsed = dc.pdf_parser_used || meta.pdf_parser_used || "";
    var isEncodingFlaw = Boolean(dc.pdf_encoding_flaw_detected || meta.pdf_encoding_flaw_detected);
    var encodingFlaws = dc.pdf_encoding_flaws || meta.pdf_encoding_flaws || [];
    var isScanned = Boolean(dc.pdf_is_scanned || meta.pdf_is_scanned);
    var trunc = buildTruncMeta(dc, o);
    var hasTranscript = Boolean(dc.has_transcript || meta.has_transcript);
    var isCc = !trunc.isStt && (hasTranscript || Boolean(meta.caption_status === "available" || (meta.transcript_source && meta.transcript_source !== "stt")));
    var isVlm = Boolean(dc.vlm_transcribed || meta.vlm_transcribed);
    var presentation = dc.presentation_pdf || meta.presentation_pdf || {};
    var hasPresentation = presentation.status === "available" && isWebUrl(presentation.public_url);

    if (isParserFallback) {
      var fallbackTitle = translate(o, "reader.tag.parser_fallback", { requested: formatParserName(parserRequested, "PyPDFium2"), used: formatParserName(parserUsed, "PyPDF") });
      messages.push(translate(o, "reader.tag.fallback_reason", { reason: fallbackReason }) + " (" + fallbackTitle + ")");
    }
    if (isEncodingFlaw) {
      var flawTxt = Array.isArray(encodingFlaws) && encodingFlaws.length ? encodingFlaws.join(", ") : translate(o, "reader.tag.encoding");
      messages.push(translate(o, "reader.tag.encoding_detail", { detail: flawTxt }));
    }
    if (isScanned) messages.push(translate(o, "reader.tag.scanned_tip"));
    if (hasPresentation) {
      var pdfChars = Number(presentation.raw_chars || 0);
      var pdfParser = String(presentation.parser_used || "").trim();
      var artifactState = presentation.artifact_path ? translate(o, "reader.tag.artifact_kept") : translate(o, "reader.tag.artifact_unknown");
      var bundleSource = translate(o, trunc.isStt ? "reader.tag.bundle_stt" : "reader.tag.bundle_cc");
      var metaParts = [];
      if (pdfChars > 0) metaParts.push(translate(o, "reader.chars", { count: pdfChars.toLocaleString() }));
      if (pdfParser) metaParts.push(pdfParser);
      if (presentation.parser_fallback) metaParts.push(translate(o, "reader.tag.docling_fallback"));
      var metaDetail = metaParts.length ? " (" + metaParts.join(" · ") + ")" : "";
      messages.push(translate(o, "reader.tag.bundle_tip", { source: bundleSource }) + metaDetail + " · " + artifactState);
    }
    if (trunc.isStt && !hasPresentation) {
      var sttLang = String(dc.stt_language || meta.stt_language || "").trim();
      messages.push(sttLang ? translate(o, "reader.tag.stt_lang", { lang: sttLang }) : translate(o, "reader.tag.stt"));
    }
    if (isCc && !hasPresentation) {
      var capLang = String(dc.caption_language || meta.caption_language || "").trim();
      messages.push(capLang ? translate(o, "reader.tag.cc_lang", { lang: capLang }) : translate(o, "reader.tag.cc"));
    }
    if (isVlm) {
      var vlmCount = Number((dc.vlm_images_count !== undefined ? dc.vlm_images_count : meta.vlm_images_count) || 0);
      var vlmModel = String(dc.vlm_model || meta.vlm_model || "").trim();
      var vlmLang = String(dc.vlm_language || meta.vlm_language || "").trim();
      var msg = vlmLang ? translate(o, "reader.tag.vlm_lang", { lang: vlmLang }) : translate(o, "reader.tag.vlm");
      if (vlmCount > 0) msg += " (" + translate(o, "reader.tag.images_transcribed", { count: vlmCount.toLocaleString() }) + ")";
      if (vlmModel) msg += " · " + translate(o, "reader.tag.model", { model: vlmModel });
      messages.push(msg);
    }
    if (trunc.truncTip) messages.push(trunc.truncTip);
    return messages;
  }

  function docMetaMessageHtml(dc, opts) {
    if (!dc) return "";
    var msgs = getDocMetaMessages(dc, opts);
    if (!msgs.length) return "";
    return '<div class="docmeta-message-box">' + msgs.map(function (m) { return "<div>" + esc(m) + "</div>"; }).join("") + "</div>";
  }

  function extraSourcesHtml(dc, opts) {
    var es = (dc && dc.extra_sources) || [];
    if (!es.length) return "";
    var o = opts || {};
    return '<div class="doc-sec-label doc-rail-sec rsection">' + esc(translate(o, "reader.merged_sources", { count: es.length })) + '</div><ul class="srclist">' + es.map(function (s) {
      if (!isWebUrl(s.url)) return "<li>" + esc(s.title || s.url || "") + "</li>";
      return '<li><a href="' + esc(String(s.url).trim()) + '" target="_blank" rel="noopener">' + esc(s.title || s.url || "") + "</a></li>";
    }).join("") + "</ul>";
  }

  /* --- Zone 3: Abstract Callout Card (DQ1=A) --- */
  function renderAbstractHtml(dc, opts) {
    if (!dc) return "";
    var o = opts || {};
    var summaryLabel = translate(o, "reader.section.summary");
    var metaText = o.metaText ? String(o.metaText) : "";
    if (dc.summary) {
      return '<section class="doc-abstract-card" aria-label="' + esc(summaryLabel) + '">' +
        '<div class="doc-sec-head">' +
          '<div class="doc-sec-label doc-rail-sec rsection">' + esc(summaryLabel) + "</div>" +
          (metaText ? '<span class="doc-sec-meta">' + esc(metaText) + "</span>" : "") +
        "</div>" +
        '<div class="doc-content cb-prose"' + langAttrValue(dc.summary_language || dc.lang) + ">" + renderPlainText(dc.summary) + "</div>" +
        "</section>";
    }
    if (dc.detail_html) {
      var regenBtn = "";
      if (o.canRegen) {
        var regenDisabled = Boolean(o.regenDisabled);
        var regenReason = String(o.regenDisabledReason || translate(o, "nav.ingest_disabled_no_api") || "");
        var regenDisAttr = regenDisabled ? ' disabled aria-disabled="true" data-api-disabled="1" title="' + esc(regenReason) + '" aria-description="' + esc(regenReason) + '"' : "";
        var regenOnclick = (!regenDisabled && o.regenOnclick) ? ' onclick="' + esc(o.regenOnclick) + '"' : "";
        regenBtn = '<div class="doc-abstract-actions"><button type="button" class="sec doc-regen-btn" data-regen-kind="summary"' + regenDisAttr + regenOnclick + ">" + iconHtml("repeat") + " " + esc(translate(o, "reader.regen_summary")) + "</button></div>";
      }
      return '<section class="doc-abstract-card" aria-label="' + esc(summaryLabel) + '">' +
        '<div class="doc-sec-head"><div class="doc-sec-label doc-rail-sec rsection">' + esc(summaryLabel) + "</div></div>" +
        '<div class="doc-content stt-trunc-banner" style="margin:0">' + iconHtml("warning") + " " + translate(o, "reader.banner.no_summary", { command: "<code>./cb-manuscript app regenerate " + esc(dc.id || "") + " --summary --apply</code>" }) + regenBtn + "</div>" +
        "</section>";
    }
    return "";
  }

  /* --- Zone 4: Unified Rendition Bar (DQ2=A, DQ5=A) --- */
  function renditionLabel(tpl, opts) {
    return translate(opts, "rendition.template." + String(tpl || "") + ".label");
  }

  function renditionDate(ts) {
    if (!ts) return "";
    if (typeof rootScope.ClaireTime !== "undefined" && rootScope.ClaireTime && typeof rootScope.ClaireTime.date === "function") {
      return rootScope.ClaireTime.date(Number(ts));
    }
    return "";
  }

  function renditionVersion(ver, opts) {
    if (!ver) return "";
    return ver === "pre-template" ? translate(opts, "reader.rendition.version_pre_template") : String(ver);
  }

  function renderRenditionInfoText(entry, account, opts) {
    if (!entry) return "";
    var ver = entry.version || entry.template_version || "";
    var ts = entry.updated_at || entry.created_at || "";
    return [renditionLabel(entry.template, opts), renditionVersion(ver, opts), account || entry.account || "", renditionDate(ts)].filter(Boolean).join(" · ");
  }

  function plusOptionHtml(plus, opts) {
    return plus ? ' <span class="ro-plus">' + esc(translate(opts, "reader.rendition.plus_one_count", { count: plus.score })) + '<span class="sr-only">.</span></span>' : "";
  }

  function plusOneHtml(config, plus) {
    if (!plus) return "";
    var o = config || {};
    var p = o.idPrefix || "doc-";
    var count = '<span class="sc-count-badge" id="' + esc(p) + 'plus-one-count">' + esc(String(plus.score)) + "</span>";
    var control = o.plusOne || {};
    if (control.url && !plus.own) {
      return '<button type="button" id="' + esc(p) + 'plus-one" class="sc-btn doc-plus-btn sc-plus-btn" aria-pressed="' + (plus.mine ? "true" : "false") + '" aria-label="' + esc(translate(o, "reader.rendition.plus_one_label")) + '"><span aria-hidden="true">+1</span> ' + count + "</button>";
    }
    var x = '<span class="doc-plus-text sc-plus-text"><span aria-hidden="true">+1</span><span class="sr-only">' + esc(translate(o, "reader.rendition.plus_one_count", { count: plus.score })) + "</span> " + count + "</span>";
    if (control.sign_in && !plus.own) {
      x += ' <a class="doc-plus-signin sc-plus-signin" href="' + esc(control.sign_in) + '">' + esc(translate(o, "reader.rendition.plus_one_sign_in")) + "</a>";
    }
    return x;
  }

  function isEntryPrimary(entry) {
    return Boolean(entry && (entry.primary || entry.is_primary));
  }

  function renderRenditionSectionHtml(config) {
    var cfg = config || {};
    var renditions = Array.isArray(cfg.renditions) ? cfg.renditions : [];
    var same = Array.isArray(cfg.sameSourceRenditions) ? cfg.sameSourceRenditions : [];
    var remote = Array.isArray(cfg.remoteRenditions) ? cfg.remoteRenditions : [];
    var p = cfg.idPrefix || "doc-";
    if (!renditions.length && !same.length && !remote.length) {
      return cfg.bodyHtml !== undefined ? '<div id="' + esc(p) + 'rendition-body" class="doc-rendition-body">' + cfg.bodyHtml + "</div>" : "";
    }
    var activeTpl = cfg.activeTemplate || cfg.rendition || "";
    var sel = renditions.find(function (r) { return r && r.template === activeTpl; }) || renditions.find(isEntryPrimary) || renditions[0] || {};
    var selectId = cfg.selectId || (p + "rendition-select");
    var addBtnId = cfg.addBtnId || (p + "rendition-add-btn");
    var addPopId = cfg.addPopoverId || (p + "rendition-add");
    var missing = Array.isArray(cfg.missingRenditions) ? cfg.missingRenditions : [];
    var canAdd = cfg.canAdd !== false && (Boolean(cfg.addUrl) || Boolean(cfg.hasAddHandler)) && missing.length > 0;

    var x = '<div class="doc-rendition-wrap">';
    x += '<div class="doc-sec-head"><div class="doc-sec-label doc-rail-sec doc-rendition-sec sc-rendition-sec"><label for="' + esc(selectId) + '">' + esc(translate(cfg, "reader.section.rendition")) + "</label></div></div>";
    x += '<div class="doc-rendition-bar sc-rendition-bar">';
    x += '<select id="' + esc(selectId) + '" class="doc-rendition-select sc-rendition-select" name="rendition"><button type="button"><selectedcontent></selectedcontent></button>';
    x += '<optgroup label="' + esc(translate(cfg, "reader.rendition.group_document")) + '">';
    renditions.forEach(function (r) {
      if (!r || !r.template) return;
      var optVal = r.url || r.template;
      x += '<option value="' + esc(optVal) + '" data-template="' + esc(r.template) + '"' + (r === sel ? " selected" : "") + '><span class="ro-title">' + esc(renditionLabel(r.template, cfg)) + '<span class="sr-only">.</span></span>' +
        (isEntryPrimary(r) ? ' <span class="ro-badge">' + esc(translate(cfg, "reader.rendition.primary")) + '<span class="sr-only">.</span></span>' : "") +
        plusOptionHtml(r.plus, cfg) +
        ' <span class="ro-meta">' + esc(renditionDate(r.updated_at || r.created_at)) + "</span></option>";
    });
    x += "</optgroup>";

    if (same.length) {
      x += '<optgroup label="' + esc(translate(cfg, "reader.rendition.group_same_server")) + '">';
      same.forEach(function (r) {
        x += '<option value="' + esc(r.url || r.template) + '" data-template="' + esc(r.template) + '" data-group="same-server"><span class="ro-title">' + esc(renditionLabel(r.template, cfg)) + '<span class="sr-only">.</span></span>' +
          ' <span class="ro-account">' + esc(r.account || "") + '<span class="sr-only">.</span></span>' +
          (isEntryPrimary(r) ? ' <span class="ro-badge">' + esc(translate(cfg, "reader.rendition.primary")) + '<span class="sr-only">.</span></span>' : "") +
          plusOptionHtml(r.plus, cfg) +
          ' <span class="ro-meta">' + esc(renditionDate(r.updated_at || r.created_at)) + "</span></option>";
      });
      x += "</optgroup>";
    }

    if (remote.length) {
      x += '<optgroup label="' + esc(translate(cfg, "reader.rendition.group_other_servers")) + '">';
      remote.forEach(function (r) {
        x += '<option value="remote:' + esc(r.key) + '" data-template="' + esc(r.template) + '" data-group="other-servers"' + (r.body_iri ? ' data-body-iri="' + esc(r.body_iri) + '"' : "") + (r.language ? ' data-language="' + esc(r.language) + '"' : "") + '><span class="ro-title">' + esc(renditionLabel(r.template, cfg)) + '<span class="sr-only">.</span></span>' +
          ' <span class="ro-account">' + esc(r.account || "") + '<span class="sr-only">.</span></span>' +
          plusOptionHtml(r.plus, cfg) +
          ' <span class="ro-meta">' + esc(String(r.updated || "").slice(0, 10)) + "</span></option>";
      });
      x += "</optgroup>";
    }

    x += "</select>";
    if (cfg.plusOne || cfg.showPlusSlot) {
      x += '<span id="' + esc(p) + 'plus-one-slot" class="doc-plus-slot sc-plus-slot">' + plusOneHtml(cfg, sel.plus) + "</span>";
    }
    if (canAdd) {
      var addDisabled = Boolean(cfg.addDisabled);
      var addReason = String(cfg.addDisabledReason || translate(cfg, "reader.rendition.add_disabled_no_api") || "");
      var addDisAttr = addDisabled ? ' disabled aria-disabled="true" data-api-disabled="1" title="' + esc(addReason) + '" aria-description="' + esc(addReason) + '"' : "";
      x += '<button type="button" class="doc-ctl-btn doc-rendition-add-btn sc-btn" id="' + esc(addBtnId) + '" popovertarget="' + esc(addPopId) + '"' + addDisAttr + ">" + iconHtml("plus") + " " + esc(translate(cfg, "reader.rendition.add")) + "</button>";
      x += '<div id="' + esc(addPopId) + '" class="doc-rendition-add sc-rendition-add" popover><p class="doc-rendition-cost sc-rendition-cost">' + esc(translate(cfg, "reader.rendition.add_cost")) + '</p><div class="doc-rendition-add-list sc-rendition-add-list">';
      missing.forEach(function (tpl) {
        x += '<button type="button" class="sc-btn" data-add-rendition="' + esc(tpl) + '"' + (addDisabled ? ' disabled aria-disabled="true"' : "") + '><span class="ro-title">' + esc(renditionLabel(tpl, cfg)) + '</span> <span class="ro-meta">' + esc(translate(cfg, "rendition.template." + tpl + ".desc")) + "</span></button>";
      });
      x += "</div></div>";
    }
    x += "</div>";
    var infoText = renderRenditionInfoText(sel, cfg.renditionAccount || "", cfg);
    x += '<p class="doc-rendition-info sc-rendition-info" id="' + esc(p) + 'rendition-info">' + esc(infoText) + "</p>";
    x += '<p id="' + esc(p) + 'rendition-status" class="doc-rendition-status sc-rendition-status" role="status" aria-live="polite"></p>';
    x += "</div>";
    if (cfg.bodyHtml !== undefined) {
      x += '<div id="' + esc(p) + 'rendition-body" class="doc-rendition-body">' + cfg.bodyHtml + "</div>";
    }
    return x;
  }

  function installSpeculationPrefetch(renditions, selectEl) {
    if (!selectEl || !(rootScope.HTMLScriptElement && typeof rootScope.HTMLScriptElement.supports === "function" && rootScope.HTMLScriptElement.supports("speculationrules"))) return;
    var here = typeof window !== "undefined" && window.location ? window.location.pathname : "";
    var urls = (renditions || []).map(function (r) { return String((r && r.url) || ""); }).filter(function (url) {
      return url.indexOf("/silvercord/") === 0 && url !== here && url.indexOf("/workspace") === -1;
    });
    if (!urls.length) return;
    var done = false;
    var timer = null;
    var add = function () {
      if (done) return;
      done = true;
      var rules = document.createElement("script");
      rules.type = "speculationrules";
      rules.id = "sc-rendition-prefetch";
      rules.textContent = JSON.stringify({ prefetch: [{ urls: urls, eagerness: "immediate" }] });
      document.head.appendChild(rules);
    };
    selectEl.addEventListener("focus", add);
    selectEl.addEventListener("pointerenter", function () { timer = window.setTimeout(add, 200); });
    selectEl.addEventListener("pointerleave", function () { if (timer !== null) window.clearTimeout(timer); });
  }

  function bindRenditionBar(root, config) {
    var cfg = config || {};
    var scope = root || (typeof document !== "undefined" ? document : null);
    if (!scope) return null;
    var p = cfg.idPrefix || "doc-";
    var qById = function (id) {
      return (scope.querySelector ? scope.querySelector("#" + id) : null) || (typeof document !== "undefined" ? document.getElementById(id) : null);
    };
    var selectEl = qById(cfg.selectId || (p + "rendition-select"));
    var bodyEl = qById(cfg.bodyId || (p + "rendition-body"));
    var infoEl = qById(cfg.infoId || (p + "rendition-info"));
    var statusEl = qById(cfg.statusId || (p + "rendition-status"));
    var plusSlot = qById(p + "plus-one-slot");
    var addBtn = qById(cfg.addBtnId || (p + "rendition-add-btn"));
    var addPopoverEl = qById(cfg.addPopoverId || (p + "rendition-add"));

    var renditions = Array.isArray(cfg.renditions) ? cfg.renditions : [];
    var sameList = Array.isArray(cfg.sameSourceRenditions) ? cfg.sameSourceRenditions : [];
    var remoteList = Array.isArray(cfg.remoteRenditions) ? cfg.remoteRenditions : [];
    var activeTpl = cfg.activeTemplate || cfg.rendition || "";
    var localEntry = renditions.find(function (r) { return r && r.template === activeTpl; }) || renditions.find(isEntryPrimary) || renditions[0] || {};
    var localBody = bodyEl ? bodyEl.innerHTML : "";
    var localInfo = infoEl ? infoEl.innerHTML : "";
    var localValue = selectEl ? selectEl.value : "";

    if (cfg.prefetch) installSpeculationPrefetch(renditions, selectEl);

    var plusTarget = { rendition: localEntry.template, plus: localEntry.plus };

    function setStatus(text, isError) {
      if (!statusEl) return;
      if (statusEl.classList) statusEl.classList.toggle("is-error", Boolean(isError));
      statusEl.textContent = text || "";
    }

    function updateInfo(entry, account) {
      if (!infoEl) return;
      infoEl.textContent = renderRenditionInfoText(entry, account != null ? account : (cfg.renditionAccount || ""), cfg);
    }

    function renderPlus() {
      if (!plusSlot) return;
      plusSlot.innerHTML = plusOneHtml(cfg, plusTarget.plus);
      var btn = qById(p + "plus-one");
      if (btn) btn.addEventListener("click", handlePlusClick);
    }

    async function handlePlusClick() {
      var btn = qById(p + "plus-one");
      var target = plusTarget;
      if (!btn || !target.plus) return;
      if (typeof cfg.onPlusOne === "function") {
        await cfg.onPlusOne(target, { buttonEl: btn, statusEl: statusEl, setStatus: setStatus, updateSlot: renderPlus });
        if (plusTarget === target) renderPlus();
        return;
      }
      if (!cfg.plusOne || !cfg.plusOne.url) return;
      var on = !target.plus.mine;
      btn.disabled = true;
      try {
        var resp = await fetch(cfg.plusOne.url, {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json", Accept: "application/json" },
          body: JSON.stringify({ token: cfg.token, rendition: target.rendition, on: on })
        });
        var data = await resp.json().catch(function () { return null; });
        if (resp.ok && data && typeof data.on === "boolean") {
          target.plus.mine = data.on;
          target.plus.score = data.score;
          setStatus("", false);
        } else {
          setStatus(translate(cfg, "reader.rendition.plus_one_failed", { error: String((data && data.error) || resp.status) }), true);
        }
      } catch (_) {
        setStatus(translate(cfg, "reader.rendition.plus_one_failed", { error: "network_error" }), true);
      }
      if (plusTarget === target) renderPlus();
    }

    if (plusSlot) renderPlus();

    function swapBody(update) {
      if (bodyEl && typeof Element !== "undefined" && "startViewTransition" in Element.prototype && typeof bodyEl.startViewTransition === "function") {
        var transition = bodyEl.startViewTransition(function () { update(); });
        if (transition && transition.ready && typeof transition.ready.catch === "function") transition.ready.catch(function () {});
      } else {
        update();
      }
    }

    function setOpinionsSource(url) {
      if (!url || typeof document === "undefined") return;
      document.documentElement.dataset.opinionsUrl = url;
      document.dispatchEvent(new CustomEvent("claire:opinions-source", { detail: { url: url } }));
    }

    function showRemote(key, push) {
      var r = remoteList.find(function (x) { return x && x.key === key; });
      if (!r) return false;
      var ctx = { key: key, selectEl: selectEl, bodyEl: bodyEl, infoEl: infoEl, statusEl: statusEl, setStatus: setStatus };
      if (typeof cfg.onSelectRemote === "function") {
        cfg.onSelectRemote(r, ctx);
        return true;
      }
      if (!bodyEl) return false;
      setOpinionsSource(r.opinions_url);
      swapBody(function () {
        var title = translate(cfg, "reader.rendition.remote_frame_title", { account: r.account || r.domain, label: renditionLabel(r.template, cfg) });
        var est = Number(r.estimated_height);
        var hStyle = isFinite(est) && est > 0 ? ' style="height:' + Math.max(360, Math.min(900, Math.round(est))) + 'px"' : "";
        bodyEl.innerHTML = '<iframe class="doc-rendition-frame sc-rendition-frame"' + hStyle + ' sandbox="allow-popups allow-popups-to-escape-sandbox" referrerpolicy="no-referrer" title="' + esc(title) + '" data-base-src="' + esc(r.frame_url) + '" src="' + esc(r.frame_url) + '"></iframe>';
        if (infoEl) {
          var info = [renditionLabel(r.template, cfg), renditionVersion(r.version, cfg), r.account || "", String(r.updated || "").slice(0, 10), r.domain].filter(Boolean).join(" · ");
          infoEl.innerHTML = esc(info) + (isWebUrl(r.origin_url) ? ' · <a href="' + esc(String(r.origin_url).trim()) + '" target="_blank" rel="noopener noreferrer">' + esc(translate(cfg, "reader.rendition.open_origin")) + "</a>" : "");
        }
        if (typeof cfg.onAfterBodySwap === "function") cfg.onAfterBodySwap(bodyEl, "remote", r);
      });
      plusTarget = { rendition: "remote:" + r.key, plus: r.plus };
      renderPlus();
      if (push && typeof window !== "undefined" && window.location && window.history && window.history.replaceState) {
        var url = new URL(window.location.href);
        url.searchParams.set("rendition", key);
        window.history.replaceState(null, "", url);
      }
      return true;
    }

    function showLocal() {
      if (!bodyEl) return;
      setOpinionsSource(cfg.opinionsUrl);
      swapBody(function () {
        bodyEl.innerHTML = localBody;
        if (infoEl) infoEl.innerHTML = localInfo;
        applyMathRendering(bodyEl);
        if (typeof cfg.onAfterBodySwap === "function") cfg.onAfterBodySwap(bodyEl, "local", localEntry);
      });
      plusTarget = { rendition: localEntry.template, plus: localEntry.plus };
      renderPlus();
      if (typeof window !== "undefined" && window.location && window.history && window.history.replaceState) {
        var url = new URL(window.location.href);
        url.searchParams.delete("rendition");
        window.history.replaceState(null, "", url);
      }
    }

    if (selectEl) {
      selectEl.addEventListener("change", function () {
        var value = selectEl.value || "";
        var opt = selectEl.options && selectEl.selectedIndex >= 0 ? selectEl.options[selectEl.selectedIndex] : null;
        var group = opt ? opt.getAttribute("data-group") : "";
        var tpl = opt ? opt.getAttribute("data-template") : "";
        if (value.indexOf("remote:") === 0) {
          showRemote(value.slice(7), true);
          return;
        }
        var ctx = { value: value, template: tpl || value, group: group, selectEl: selectEl, bodyEl: bodyEl, infoEl: infoEl, statusEl: statusEl, setStatus: setStatus, updateInfo: updateInfo };
        if (group === "same-server") {
          var sameEntry = sameList.find(function (r) { return r && (r.url === value || r.template === tpl); }) || { url: value, template: tpl };
          if (typeof cfg.onSelectLocal === "function") {
            cfg.onSelectLocal(sameEntry, ctx);
          } else if (value && typeof window !== "undefined" && window.location && value !== window.location.pathname) {
            window.location.assign(value);
          }
          return;
        }
        var entry = renditions.find(function (r) { return r && (r.url === value || r.template === value || r.template === tpl); }) || { url: value, template: tpl || value };
        if (typeof cfg.onSelectLocal === "function") {
          updateInfo(entry, cfg.renditionAccount || "");
          cfg.onSelectLocal(entry, ctx);
          return;
        }
        if (value === localValue) {
          showLocal();
          return;
        }
        if (value && typeof window !== "undefined" && window.location && value !== window.location.pathname) {
          window.location.assign(value);
        }
      });
    }

    if (cfg.syncUrlQuery !== false && typeof window !== "undefined" && window.location) {
      var asked = new URLSearchParams(window.location.search).get("rendition");
      if (asked && selectEl && showRemote(asked, false)) {
        selectEl.value = "remote:" + asked;
      }
    }

    var addButtons = Array.from(scope.querySelectorAll ? scope.querySelectorAll("[data-add-rendition]") : []);
    function setAddButtonsDisabled(disabled) {
      addButtons.forEach(function (b) { b.disabled = Boolean(disabled); });
      if (selectEl) selectEl.disabled = Boolean(disabled);
    }

    addButtons.forEach(function (btn) {
      btn.addEventListener("click", async function () {
        if (cfg.addDisabled || btn.disabled || (addBtn && addBtn.disabled)) return;
        var template = btn.getAttribute("data-add-rendition");
        if (!template) return;
        setAddButtonsDisabled(true);
        if (addPopoverEl && typeof addPopoverEl.hidePopover === "function") {
          try { addPopoverEl.hidePopover(); } catch (_) {}
        }
        setStatus(translate(cfg, "reader.rendition.adding", { label: renditionLabel(template, cfg) }), false);
        var addCtx = { template: template, buttonEl: btn, popoverEl: addPopoverEl, statusEl: statusEl, setStatus: setStatus, setDisabled: setAddButtonsDisabled };
        try {
          if (typeof cfg.onAddRendition === "function") {
            await cfg.onAddRendition(template, addCtx);
            return;
          }
          if (!cfg.addUrl) return;
          var resp = await fetch(cfg.addUrl, {
            method: "POST",
            credentials: "same-origin",
            headers: { "Content-Type": "application/json", Accept: "application/json" },
            body: JSON.stringify({ template: template })
          });
          var data = await resp.json().catch(function () { return null; });
          var item = data && data.rendition;
          if (resp.ok && item && (item.state === "made" || item.state === "existing")) {
            if (typeof cfg.onAdded === "function") {
              await cfg.onAdded(template, data, addCtx);
              return;
            }
            if (cfg.token && typeof window !== "undefined" && window.location) {
              window.location.assign("/silvercord/" + encodeURIComponent(cfg.token) + "/renditions/" + encodeURIComponent(template));
              return;
            }
          }
          var err = (item && item.error) || (data && data.error && (data.error.message || data.error.code || data.error)) || resp.status;
          setStatus(translate(cfg, "reader.rendition.add_failed", { error: String(err) }), true);
        } catch (errObj) {
          setStatus(translate(cfg, "reader.rendition.add_failed", { error: String((errObj && errObj.message) || "network_error") }), true);
        } finally {
          if (scope.isConnected !== false) setAddButtonsDisabled(false);
        }
      });
    });

    return {
      updateInfo: updateInfo,
      setStatus: setStatus,
      showLocal: showLocal,
      showRemote: showRemote
    };
  }

  /* --- Zone 5: Body Rendering, Long-Body Deferral & Accessible Blocks --- */
  function renderBodyHtml(dc, opts) {
    if (!dc) return "";
    var o = opts || {};
    if (dc.detail_html) {
      // content_language is the language of the body text (a BCP 47 tag). Always emit lang (or lang="") so ancestor <html lang> cannot leak into unlabelled prose.
      return '<div class="doc-content cb-prose"' + langAttrValue(dc.content_language || dc.lang) + ">" + sanitizeHtml(dc.detail_html, o) + "</div>";
    }
    var regenDisabled = Boolean(o.regenDisabled);
    var regenReason = String(o.regenDisabledReason || translate(o, "nav.ingest_disabled_no_api") || "");
    var regenDisAttr = regenDisabled ? ' disabled aria-disabled="true" data-api-disabled="1" title="' + esc(regenReason) + '" aria-description="' + esc(regenReason) + '"' : "";
    var regenOnclick = (!regenDisabled && o.regenOnclick) ? ' onclick="' + esc(o.regenOnclick) + '"' : "";
    if (dc.summary) {
      var detailBtn = o.canRegen ? '<div class="doc-abstract-actions"><button type="button" class="sec doc-regen-btn" data-regen-kind="detail"' + regenDisAttr + regenOnclick + ">" + iconHtml("repeat") + " " + esc(translate(o, "reader.regen_detail")) + "</button></div>" : "";
      return '<div class="doc-content stt-trunc-banner" style="margin-top:.5em">' + iconHtml("warning") + " " + translate(o, "reader.banner.no_detail", { command: "<code>./cb-manuscript app regenerate " + esc(dc.id || "") + " --detail --apply</code>" }) + detailBtn + "</div>";
    }
    var allBtn = o.canRegen ? '<div class="doc-abstract-actions"><button type="button" class="sec doc-regen-btn" data-regen-kind="all"' + regenDisAttr + regenOnclick + ">" + iconHtml("repeat") + " " + esc(translate(o, "reader.regen_all")) + "</button></div>" : "";
    return '<div class="doc-content stt-trunc-banner" style="margin-top:.5em">' + iconHtml("warning") + " " + translate(o, "reader.banner.no_both", { command: "<code>./cb-manuscript app regenerate " + esc(dc.id || "") + " --all --apply</code>" }) + allBtn + "</div>";
  }

  function deferLongBody(root) {
    if (!root || typeof root.querySelectorAll !== "function") return;
    root.querySelectorAll(".doc-content").forEach(function (content) {
      var heads = Array.from(content.children || []).filter(function (el) { return el.tagName === "H2"; });
      if (heads.length < 3) return;
      heads.forEach(function (head) {
        var part = document.createElement("div");
        part.className = "sc-body-part";
        var next = head.nextElementSibling;
        while (next && next.tagName !== "H2" && next.tagName !== "H1") {
          var move = next;
          next = next.nextElementSibling;
          part.appendChild(move);
        }
        if (part.childElementCount) head.after(part);
      });
      var firstScreen = (typeof window !== "undefined" && window.innerHeight) ? window.innerHeight : 800;
      content.querySelectorAll(":scope > .sc-body-part").forEach(function (part) {
        if (typeof part.getBoundingClientRect === "function" && part.getBoundingClientRect().top > firstScreen) {
          part.classList.add("is-deferred");
        }
      });
    });
  }

  function setupAccessibleBlocks(root, opts) {
    if (!root || typeof root.querySelectorAll !== "function") return;
    var o = opts || {};
    root.querySelectorAll("table, pre, .mathblock").forEach(function (el) {
      if (!el.hasAttribute("tabindex")) el.setAttribute("tabindex", "0");
      if (!el.hasAttribute("role")) el.setAttribute("role", "region");
      if (!el.hasAttribute("aria-label")) {
        var labelKey = el.tagName === "TABLE" ? "reader.block.table" : (el.tagName === "PRE" ? "reader.block.code" : "reader.block.math");
        el.setAttribute("aria-label", translate(o, labelKey));
      }
    });
  }

  function isBareUrlText(text) {
    var t = String(text || "").trim();
    if (!t || /\s/.test(t)) return false;
    return /^(?:https?:\/\/|www\.|[a-z0-9-]+(?:\.[a-z0-9-]+)+\/)/i.test(t);
  }

  function markBareUrlLinks(root) {
    if (!root || typeof root.querySelectorAll !== "function") return;
    root.querySelectorAll(".cb-prose a[href]").forEach(function (a) {
      if (a.classList.contains("mention") || a.classList.contains("hashtag") || a.classList.contains("xref")) return;
      if (isBareUrlText(a.textContent)) a.classList.add("cb-prose-url");
    });
  }

  function enhanceDocumentBody(root, opts) {
    if (!root) return;
    deferLongBody(root);
    applyMathRendering(root);
    setupAccessibleBlocks(root, opts);
    markBareUrlLinks(root);
  }

  /* --- Shared Heading Navigation Rail (.cb-heading-rail) --- */
  function clsAdd(el, c) {
    if (el && el.classList && el.classList.add) el.classList.add(c);
    else if (el && el.className !== undefined && el.className.indexOf(c) === -1) el.className = (el.className + " " + c).trim();
  }

  function clsRem(el, c) {
    if (el && el.classList && el.classList.remove) el.classList.remove(c);
    else if (el && el.className) el.className = el.className.replace(new RegExp("\\b" + c + "\\b", "g"), "").trim();
  }

  function attachHeadingRail(opts) {
    var o = opts || {};
    var scrollMode = o.scrollMode === "window" ? "window" : "container";
    var contentRoot = o.contentRoot;
    var scrollEl = o.scrollEl || contentRoot;
    var rail = o.railEl;
    if (!rail || !contentRoot) return { update: function () {}, destroy: function () {} };
    if (typeof rail._cbRailCleanup === "function") {
      rail._cbRailCleanup();
    }
    var track = o.trackEl || rail.querySelector(".cb-rail-track");
    var fill = o.fillEl || rail.querySelector(".cb-rail-fill");
    var diamonds = o.diamondsEl || rail.querySelector(".cb-diamond-layer");
    if (!track || !fill || !diamonds) return { update: function () {}, destroy: function () {} };

    var headingSelector = o.headingSelector || ".doc-rail-sec, .rsection, .sec, .doc-content h1, .doc-content h2, .doc-content h3, .doc-content h4";
    var minTotalScroll = Number(o.minTotalScroll != null ? o.minTotalScroll : (scrollMode === "window" ? 80 : 0));
    var headings = [];
    var isPressing = false;
    var scrubIdx = -1;

    function getScrollTop() {
      if (scrollMode === "window") {
        return (typeof window !== "undefined" && (window.scrollY || window.pageYOffset)) || (document.documentElement ? document.documentElement.scrollTop : 0) || (document.body ? document.body.scrollTop : 0) || 0;
      }
      return (scrollEl && scrollEl.scrollTop) || 0;
    }

    function getTotalScroll() {
      if (scrollMode === "window") {
        var d = document.documentElement;
        var b = document.body;
        var sH = Math.max(d ? d.scrollHeight : 0, d ? d.offsetHeight : 0, b ? b.scrollHeight : 0, b ? b.offsetHeight : 0);
        return Math.max(0, sH - ((typeof window !== "undefined" && window.innerHeight) || 0));
      }
      return Math.max(0, ((scrollEl && scrollEl.scrollHeight) || 0) - ((scrollEl && scrollEl.clientHeight) || 0));
    }

    function getElTop(el) {
      if (!el) return 0;
      if (scrollMode === "window") {
        return typeof el.getBoundingClientRect === "function" ? (el.getBoundingClientRect().top + getScrollTop()) : 0;
      }
      if (typeof el.getBoundingClientRect === "function" && scrollEl && typeof scrollEl.getBoundingClientRect === "function") {
        return el.getBoundingClientRect().top - scrollEl.getBoundingClientRect().top + (scrollEl.scrollTop || 0);
      }
      return el.offsetParent === scrollEl ? (el.offsetTop || 0) : Math.max(0, (el.offsetTop || 0) - ((scrollEl && scrollEl.offsetTop) || 0));
    }

    function scrollToTop(targetTop) {
      var top = Math.max(0, targetTop);
      if (scrollMode === "window") {
        if (typeof window !== "undefined" && typeof window.scrollTo === "function") {
          window.scrollTo({ top: top, behavior: "smooth" });
        }
        return;
      }
      if (scrollEl && typeof scrollEl.scrollTo === "function") {
        try { scrollEl.scrollTo({ top: top, behavior: "smooth" }); return; } catch (_) {}
      }
      if (scrollEl) scrollEl.scrollTop = top;
    }

    function computePositions() {
      var tScroll = getTotalScroll();
      var count = headings.length;
      headings.forEach(function (item, idx) {
        var ratio = tScroll > 0 ? Math.max(0, Math.min(1, getElTop(item.el) / tScroll)) : (count > 1 ? idx / (count - 1) : 0.5);
        item.percent = ratio * 100;
        var uniform = count > 1 ? (idx / (count - 1)) * 96 + 2 : 50;
        item.expandedPercent = item.percent * 0.2 + uniform * 0.8;
      });
      if (!isPressing && diamonds.querySelectorAll) {
        diamonds.querySelectorAll(".cb-diamond-marker").forEach(function (m, idx) {
          if (headings[idx]) m.style.top = headings[idx].percent + "%";
        });
      }
    }

    function onScroll() {
      if (!headings.length) return;
      var top = getScrollTop();
      var tScroll = getTotalScroll();
      var ratio = tScroll > 0 ? top / tScroll : 0;
      var pct = Math.min(100, Math.max(0, Math.round(ratio * 100)));
      fill.style.height = pct + "%";
      var activeIdx = 0;
      var threshold = top + (scrollMode === "window" ? 90 : 80);
      for (var i = 0; i < headings.length; i++) {
        if (getElTop(headings[i].el) <= threshold) activeIdx = i;
        else break;
      }
      diamonds.querySelectorAll(".cb-diamond-marker").forEach(function (m, idx) {
        if (idx === activeIdx) clsAdd(m, "active");
        else clsRem(m, "active");
      });
    }

    function update() {
      var els = contentRoot.querySelectorAll ? contentRoot.querySelectorAll(headingSelector) : [];
      var tScroll = getTotalScroll();
      if (els.length <= 1 || (minTotalScroll > 0 && tScroll <= minTotalScroll)) {
        clsRem(rail, "visible");
        diamonds.replaceChildren();
        headings = [];
        return;
      }
      clsAdd(rail, "visible");
      headings = Array.from(els).map(function (el) {
        var isSec = el.classList && (el.classList.contains("doc-rail-sec") || el.classList.contains("rsection") || el.classList.contains("sec"));
        var tag = isSec ? "rsec" : (el.tagName === "H1" ? "h1" : (el.tagName === "H3" ? "h3" : (el.tagName === "H4" ? "h4" : "h2")));
        return { el: el, tag: tag, title: (el.innerText || el.textContent || "").trim(), percent: 0, expandedPercent: 0 };
      });
      computePositions();
      diamonds.replaceChildren();
      var jumpOffset = scrollMode === "window" ? 16 : 12;
      headings.forEach(function (item, idx) {
        var marker = document.createElement("div");
        marker.className = "cb-diamond-marker cb-marker-" + item.tag;
        marker.style.top = item.percent + "%";
        marker.dataset.index = String(idx);
        marker.innerHTML = '<div class="cb-diamond-tooltip">' + esc(item.title) + '</div><div class="cb-diamond-shape"></div>';
        marker.addEventListener("click", function (e) {
          e.stopPropagation();
          scrollToTop(getElTop(item.el) - jumpOffset);
        });
        diamonds.appendChild(marker);
      });
      onScroll();
    }

    function updateScrub(clientY) {
      if (!isPressing) return;
      var rect = track.getBoundingClientRect ? track.getBoundingClientRect() : { top: 0, height: 100 };
      var ratio = Math.max(0, Math.min(1, (clientY - rect.top) / (rect.height || 100)));
      var curPct = ratio * 100;
      var closestIdx = 0;
      var minDiff = 999;
      headings.forEach(function (item, idx) {
        var diff = Math.abs(item.expandedPercent - curPct);
        if (diff < minDiff) {
          minDiff = diff;
          closestIdx = idx;
        }
      });
      scrubIdx = closestIdx;
      diamonds.querySelectorAll(".cb-diamond-marker").forEach(function (m, idx) {
        if (idx === scrubIdx) clsAdd(m, "scrub-focus");
        else clsRem(m, "scrub-focus");
      });
    }

    function startExpand(clientY) {
      if (!headings.length) return;
      isPressing = true;
      clsAdd(rail, "is-expanding");
      diamonds.querySelectorAll(".cb-diamond-marker").forEach(function (m, idx) {
        if (headings[idx]) m.style.top = headings[idx].expandedPercent + "%";
      });
      updateScrub(clientY);
    }

    function endExpand() {
      if (!isPressing) return;
      isPressing = false;
      clsRem(rail, "is-expanding");
      var jumpOffset = scrollMode === "window" ? 16 : 12;
      if (scrubIdx >= 0 && headings[scrubIdx]) {
        scrollToTop(getElTop(headings[scrubIdx].el) - jumpOffset);
      }
      diamonds.querySelectorAll(".cb-diamond-marker").forEach(function (m, idx) {
        clsRem(m, "scrub-focus");
        if (headings[idx]) m.style.top = headings[idx].percent + "%";
      });
      scrubIdx = -1;
    }

    var onMouseDown = function (e) { e.preventDefault(); startExpand(e.clientY); };
    var onMouseMove = function (e) { if (isPressing) updateScrub(e.clientY); };
    var onMouseUp = function () { endExpand(); };
    var onTouchStart = function (e) { if (e.touches.length > 0) startExpand(e.touches[0].clientY); };
    var onTouchMove = function (e) { if (isPressing && e.touches.length > 0) updateScrub(e.touches[0].clientY); };
    var onTouchEnd = function () { endExpand(); };
    var onResize = function () {
      if (typeof o.isActive === "function" && !o.isActive()) return;
      if (scrollMode === "window") {
        computePositions();
        onScroll();
      } else {
        update();
      }
    };
    var onOrientation = function () { setTimeout(onResize, 200); };
    var onLoad = function () { computePositions(); onScroll(); };

    var scrollTarget = scrollMode === "window" ? window : scrollEl;
    if (scrollTarget && scrollTarget.addEventListener) scrollTarget.addEventListener("scroll", onScroll, { passive: true });
    rail.addEventListener("mousedown", onMouseDown);
    rail.addEventListener("touchstart", onTouchStart, { passive: true });
    if (typeof window !== "undefined" && window.addEventListener) {
      window.addEventListener("mousemove", onMouseMove);
      window.addEventListener("mouseup", onMouseUp);
      window.addEventListener("touchmove", onTouchMove, { passive: true });
      window.addEventListener("touchend", onTouchEnd);
      window.addEventListener("resize", onResize);
      window.addEventListener("orientationchange", onOrientation);
      if (scrollMode === "window") window.addEventListener("load", onLoad);
    }

    function destroy() {
      if (scrollTarget && scrollTarget.removeEventListener) scrollTarget.removeEventListener("scroll", onScroll);
      rail.removeEventListener("mousedown", onMouseDown);
      rail.removeEventListener("touchstart", onTouchStart);
      if (typeof window !== "undefined" && window.removeEventListener) {
        window.removeEventListener("mousemove", onMouseMove);
        window.removeEventListener("mouseup", onMouseUp);
        window.removeEventListener("touchmove", onTouchMove);
        window.removeEventListener("touchend", onTouchEnd);
        window.removeEventListener("resize", onResize);
        window.removeEventListener("orientationchange", onOrientation);
        if (scrollMode === "window") window.removeEventListener("load", onLoad);
      }
      if (rail._cbRailCleanup === destroy) delete rail._cbRailCleanup;
    }

    rail._cbRailCleanup = destroy;
    update();
    return { update: update, destroy: destroy };
  }

  /* --- Shared Entity Marks Controller (CSS Custom Highlight API) --- */
  function isAsciiAlnum(ch) {
    if (!ch) return false;
    var code = ch.charCodeAt(0);
    return (code >= 48 && code <= 57) || (code >= 65 && code <= 90) || (code >= 97 && code <= 122);
  }

  function collectEntityCandidates(entities) {
    if (!Array.isArray(entities)) return { candidates: [], totalNames: 0 };
    var raw = [];
    var totalNames = 0;
    entities.forEach(function (n) {
      if (!n) return;
      var names = [];
      if (n.label) names.push(n.label);
      else if (n.name) names.push(n.name);
      if (Array.isArray(n.aliases)) {
        n.aliases.forEach(function (a) { if (a && typeof a === "string") names.push(a); });
      }
      names.forEach(function (nameStr) {
        var trimmed = String(nameStr).trim();
        if (!trimmed) return;
        totalNames += 1;
        if (trimmed.length < 2) return;
        var isShortAscii = trimmed.length <= 3 && /^[A-Za-z0-9]{2,3}$/.test(trimmed);
        raw.push({
          text: trimmed,
          entityId: n.id,
          isShortAscii: isShortAscii,
          key: isShortAscii ? ("exact:" + trimmed) : ("lower:" + trimmed.toLowerCase())
        });
      });
    });
    if (totalNames > ENTITY_NAME_LIMIT) return { candidates: [], totalNames: totalNames };

    var keyEntities = new Map();
    raw.forEach(function (c) {
      if (!keyEntities.has(c.key)) keyEntities.set(c.key, new Set());
      keyEntities.get(c.key).add(c.entityId);
    });
    var valid = [];
    var seen = new Set();
    raw.forEach(function (c) {
      var entSet = keyEntities.get(c.key);
      if (entSet && entSet.size === 1) {
        var pair = c.key + "|" + c.entityId;
        if (!seen.has(pair)) {
          seen.add(pair);
          valid.push(c);
        }
      }
    });
    valid.sort(function (a, b) { return (b.text.length - a.text.length) || a.text.localeCompare(b.text); });
    return { candidates: valid, totalNames: totalNames };
  }

  function findMarkableTextNodes(root) {
    var nodes = [];
    if (!root || typeof document === "undefined" || !document.createTreeWalker) return nodes;
    var walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
      acceptNode: function (node) {
        if (!node.nodeValue || !node.nodeValue.trim()) return NodeFilter.FILTER_REJECT;
        var p = node.parentElement;
        if (!p) return NodeFilter.FILTER_REJECT;
        if (p.closest("h1, h2, h3, h4, h5, h6, code, pre, a, .katex, .katex-display, script, style")) return NodeFilter.FILTER_REJECT;
        if (!p.closest("p, li, td, th, blockquote")) return NodeFilter.FILTER_REJECT;
        return NodeFilter.FILTER_ACCEPT;
      }
    });
    var curr;
    while ((curr = walker.nextNode())) nodes.push(curr);
    return nodes;
  }

  function getCaretAtPoint(ev) {
    if (typeof document === "undefined") return null;
    if (document.caretPositionFromPoint) {
      var pos = document.caretPositionFromPoint(ev.clientX, ev.clientY);
      if (pos) return { node: pos.offsetNode, offset: pos.offset };
    } else if (document.caretRangeFromPoint) {
      var r = document.caretRangeFromPoint(ev.clientX, ev.clientY);
      if (r) return { node: r.startContainer, offset: r.startOffset };
    }
    return null;
  }

  function createEntityMarksController(opts) {
    var o = opts || {};
    var activeRanges = [];
    var hoverEntityId = null;
    var boundTarget = null;
    var boundCleanup = null;

    function getLegendEl() {
      if (typeof o.getLegendEl === "function") return o.getLegendEl();
      return o.legendEl || null;
    }

    function updateLegend(message, visible) {
      var el = getLegendEl();
      if (!el) return;
      if (visible && message) {
        el.textContent = message;
        if (el.classList) el.classList.add("visible");
      } else {
        el.textContent = "";
        if (el.classList) el.classList.remove("visible");
      }
    }

    function setHover(entityId) {
      if (!entityId || typeof CSS === "undefined" || !CSS.highlights || typeof Highlight === "undefined") return;
      var matching = [];
      activeRanges.forEach(function (item) {
        if (item.entityId === entityId) matching.push(item.range);
      });
      if (matching.length > 0) {
        CSS.highlights.set("claire-entity-hover", new Highlight(...matching));
      } else {
        CSS.highlights.delete("claire-entity-hover");
      }
    }

    function clearHover() {
      if (typeof CSS !== "undefined" && CSS.highlights) {
        CSS.highlights.delete("claire-entity-hover");
      }
    }

    function clear() {
      activeRanges = [];
      hoverEntityId = null;
      if (typeof CSS !== "undefined" && CSS.highlights) {
        CSS.highlights.delete("claire-entity");
        CSS.highlights.delete("claire-entity-hover");
      }
      updateLegend("", false);
    }

    function markAtPoint(ev) {
      if (!activeRanges.length) return null;
      var caret = getCaretAtPoint(ev);
      if (!caret) return null;
      for (var i = 0; i < activeRanges.length; i++) {
        var item = activeRanges[i];
        if (item.textNode !== caret.node || caret.offset < item.start || caret.offset > item.end) continue;
        var rects = item.range.getClientRects();
        for (var k = 0; k < rects.length; k++) {
          var r = rects[k];
          if (ev.clientX >= r.left - 1 && ev.clientX <= r.right + 1 && ev.clientY >= r.top - 1 && ev.clientY <= r.bottom + 1) return item;
        }
      }
      return null;
    }

    function bindTargetListeners(targetEl) {
      if (!targetEl || boundTarget === targetEl) return;
      if (boundCleanup) boundCleanup();
      boundTarget = targetEl;
      var onMouseMove = function (ev) {
        if (!activeRanges.length) {
          if (targetEl.style && targetEl.style.cursor === "pointer") targetEl.style.cursor = "";
          return;
        }
        var hit = markAtPoint(ev);
        if (hit) {
          if (targetEl.style) targetEl.style.cursor = "pointer";
          if (hoverEntityId !== hit.entityId) {
            hoverEntityId = hit.entityId;
            if (typeof o.onHoverEntity === "function") o.onHoverEntity(hit.entityId);
            else setHover(hit.entityId);
          }
        } else {
          if (targetEl.style && targetEl.style.cursor === "pointer") targetEl.style.cursor = "";
          if (hoverEntityId !== null) {
            hoverEntityId = null;
            if (typeof o.onClearHover === "function") o.onClearHover();
            else clearHover();
          }
        }
      };
      var onMouseLeave = function () {
        if (targetEl.style && targetEl.style.cursor === "pointer") targetEl.style.cursor = "";
        if (hoverEntityId !== null) {
          hoverEntityId = null;
          if (typeof o.onClearHover === "function") o.onClearHover();
          else clearHover();
        }
      };
      var onClick = function (ev) {
        if (!activeRanges.length) return;
        var sel = typeof window !== "undefined" && window.getSelection ? window.getSelection() : null;
        if (sel && !sel.isCollapsed && sel.toString().trim().length > 0) return;
        var hit = markAtPoint(ev);
        if (hit) {
          hoverEntityId = null;
          if (typeof o.onClearHover === "function") o.onClearHover();
          else clearHover();
          if (typeof o.onClickEntity === "function") o.onClickEntity(hit.entityId, ev);
        }
      };
      targetEl.addEventListener("mousemove", onMouseMove);
      targetEl.addEventListener("mouseleave", onMouseLeave);
      targetEl.addEventListener("click", onClick);
      boundCleanup = function () {
        targetEl.removeEventListener("mousemove", onMouseMove);
        targetEl.removeEventListener("mouseleave", onMouseLeave);
        targetEl.removeEventListener("click", onClick);
      };
    }

    function apply(root, entities) {
      if (typeof o.isExcluded === "function" && o.isExcluded()) {
        clear();
        return;
      }
      if (!root) return;
      if (typeof CSS === "undefined" || !CSS.highlights || typeof Highlight === "undefined") {
        updateLegend(translate(o, "reader.marks.unsupported"), true);
        return;
      }
      clear();

      if (o.respectPreference !== false) {
        var marksEnabled = true;
        try {
          if (typeof localStorage !== "undefined" && localStorage.getItem(MARKS_STORAGE_KEY) === "0") {
            marksEnabled = false;
          }
        } catch (_) {}
        if (!marksEnabled) {
          updateLegend(translate(o, "reader.marks.disabled"), true);
          return;
        }
      }

      if ((root.textContent || "").length > ENTITY_CHAR_LIMIT) {
        updateLegend(translate(o, "reader.marks.limits_exceeded"), true);
        return;
      }

      var collected = collectEntityCandidates(entities);
      if (collected.totalNames > ENTITY_NAME_LIMIT) {
        updateLegend(translate(o, "reader.marks.limits_exceeded"), true);
        return;
      }
      if (!collected.candidates.length) {
        updateLegend("", false);
        return;
      }

      var docRoots = root.querySelectorAll ? Array.from(root.querySelectorAll(".doc-content")) : [];
      if (!docRoots.length && root.classList && root.classList.contains("doc-content")) docRoots = [root];
      if (!docRoots.length) return;

      docRoots.forEach(function (docRoot) {
        findMarkableTextNodes(docRoot).forEach(function (textNode) {
          var content = textNode.nodeValue || "";
          if (!content) return;
          var lower = content.toLowerCase();
          var intervals = [];
          collected.candidates.forEach(function (cand) {
            var q = cand.isShortAscii ? cand.text : cand.text.toLowerCase();
            var target = cand.isShortAscii ? content : lower;
            var len = cand.text.length;
            var pos = 0;
            while (pos < target.length) {
              var idx = target.indexOf(q, pos);
              if (idx === -1) break;
              var endIdx = idx + len;
              pos = idx + 1;
              if (isAsciiAlnum(cand.text[0]) && idx > 0 && isAsciiAlnum(content[idx - 1])) continue;
              if (isAsciiAlnum(cand.text[len - 1]) && endIdx < content.length && isAsciiAlnum(content[endIdx])) continue;
              var overlaps = false;
              for (var k = 0; k < intervals.length; k++) {
                if (Math.max(idx, intervals[k].start) < Math.min(endIdx, intervals[k].end)) {
                  overlaps = true;
                  break;
                }
              }
              if (overlaps) continue;
              intervals.push({ start: idx, end: endIdx });
              try {
                var range = new Range();
                range.setStart(textNode, idx);
                range.setEnd(textNode, endIdx);
                activeRanges.push({ range: range, entityId: cand.entityId, textNode: textNode, start: idx, end: endIdx });
              } catch (_) {}
            }
          });
        });
      });

      if (activeRanges.length > 0) {
        CSS.highlights.set("claire-entity", new Highlight(...activeRanges.map(function (i) { return i.range; })));
        updateLegend(translate(o, "reader.marks.legend"), true);
        bindTargetListeners(o.hoverTarget || root);
      } else {
        updateLegend("", false);
      }
    }

    function destroy() {
      clear();
      if (boundCleanup) boundCleanup();
      boundCleanup = null;
      boundTarget = null;
    }

    return {
      apply: apply,
      clear: clear,
      setHover: setHover,
      clearHover: clearHover,
      destroy: destroy
    };
  }

  /* --- Shared STT Transcript Modal Controller --- */
  function formatSttTimestamp(sec) {
    var totalSec = Math.floor(Number(sec || 0));
    var hrs = Math.floor(totalSec / 3600);
    var mins = Math.floor((totalSec % 3600) / 60);
    var secs = totalSec % 60;
    if (hrs > 0) return String(hrs).padStart(2, "0") + ":" + String(mins).padStart(2, "0") + ":" + String(secs).padStart(2, "0");
    return String(mins).padStart(2, "0") + ":" + String(secs).padStart(2, "0");
  }

  function highlightQueryHtml(text, q) {
    if (!q) return esc(text);
    var lower = text.toLowerCase();
    var lq = q.toLowerCase();
    var idx = 0;
    var out = "";
    while (true) {
      var next = lower.indexOf(lq, idx);
      if (next === -1) {
        out += esc(text.slice(idx));
        break;
      }
      out += esc(text.slice(idx, next)) + "<mark>" + esc(text.slice(next, next + q.length)) + "</mark>";
      idx = next + q.length;
    }
    return out;
  }

  function ensureSttModalElement(opts) {
    if (typeof document === "undefined") return null;
    var existing = document.getElementById("sttmodal");
    if (existing) return existing;
    var modal = document.createElement("div");
    modal.id = "sttmodal";
    modal.className = "sttmodal";
    modal.setAttribute("role", "dialog");
    modal.setAttribute("aria-modal", "true");
    modal.setAttribute("aria-labelledby", "stttitle");
    modal.style.display = "none";
    modal.innerHTML =
      '<div class="sttsheet" tabindex="-1">' +
        '<div class="stthead">' +
          '<div class="sttheading">' +
            '<h2 id="stttitle">' + esc(translate(opts, "share.stt_title")) + "</h2>" +
            '<p class="sttdoctitle" id="sttdoctitle"></p>' +
            '<p class="sttmeta" id="sttmeta"></p>' +
          "</div>" +
          '<div class="stttools">' +
            '<button type="button" data-stt-copy="0" title="' + esc(translate(opts, "ws.stt.copy_text_title")) + '">' + iconHtml("clipboard") + " " + esc(translate(opts, "ws.stt.copy_text")) + "</button>" +
            '<button type="button" data-stt-copy="1" title="' + esc(translate(opts, "ws.stt.copy_ts_title")) + '">' + iconHtml("clock") + " " + esc(translate(opts, "ws.stt.copy_ts")) + "</button>" +
          "</div>" +
          '<button type="button" class="rclose sttclose" data-stt-close="1" title="' + esc(translate(opts, "ws.reader.close_title")) + '" aria-label="' + esc(translate(opts, "ws.stt.close")) + '">✕</button>' +
        "</div>" +
        '<div class="sttsearchbar">' +
          '<input id="sttq" placeholder="' + esc(translate(opts, "ws.stt.search")) + '"/>' +
          '<span id="sttcount" class="sttcount"></span>' +
        "</div>" +
        '<div id="sttbody" class="sttbody"></div>' +
      "</div>";
    document.body.appendChild(modal);
    return modal;
  }

  function createSttModalController(opts) {
    var o = opts || {};
    var curData = null;
    var curFilter = "";
    var bound = false;

    function notify(msg) {
      if (typeof o.onAlert === "function") o.onAlert(msg);
      else if (typeof window !== "undefined" && typeof window.alert === "function") window.alert(msg);
    }

    function getEls() {
      var modal = o.modalEl || (typeof document !== "undefined" ? (document.getElementById("sttmodal") || ensureSttModalElement(o)) : null);
      if (!modal) return null;
      return {
        modal: modal,
        titleEl: o.titleEl || modal.querySelector("#stttitle"),
        docTitleEl: o.docTitleEl || modal.querySelector("#sttdoctitle"),
        metaEl: o.metaEl || modal.querySelector("#sttmeta"),
        searchInputEl: o.searchInputEl || modal.querySelector("#sttq"),
        countEl: o.countEl || modal.querySelector("#sttcount"),
        bodyEl: o.bodyEl || modal.querySelector("#sttbody")
      };
    }

    function renderLines() {
      var els = getEls();
      if (!els || !els.bodyEl || !curData) return;
      var dc = curData;
      var segs = dc.transcript_segments || (dc.meta && dc.meta.transcript_segments) || [];
      var rawText = dc.stt_transcript || "";
      var h = "";
      if (dc.stt_truncated || (dc.meta && dc.meta.stt_truncated)) {
        h += '<div class="stt-trunc-banner">' + iconHtml("warning") + " " + translate(o, "reader.stt.trunc_banner", { command: "<code>./cb-manuscript app video-reprocess --doc-id " + esc(dc.id || "") + " --apply --full-content</code>" }) + "</div>";
      }
      var q = (curFilter || "").toLowerCase().trim();
      var matchCount = 0;
      var totalCount = 0;
      if (segs && segs.length > 0) {
        totalCount = segs.length;
        segs.forEach(function (s) {
          var startF = s.start_sec != null ? s.start_sec : (s.start != null ? s.start : 0.0);
          var ts = formatSttTimestamp(startF);
          var txt = String(s.text || "");
          if (!q || txt.toLowerCase().indexOf(q) !== -1 || ts.indexOf(q) !== -1) {
            matchCount += 1;
            h += '<div class="stt-line' + (q ? " highlight" : "") + '">';
            h += '<span class="stt-ts" title="' + esc(translate(o, "reader.stt.copy_ts_title")) + '" data-ts="' + esc(ts) + '">[' + esc(ts) + "]</span>";
            h += '<span class="stt-text">' + highlightQueryHtml(txt, q) + "</span>";
            h += "</div>";
          }
        });
      } else if (rawText) {
        var lines = String(rawText).split("\n");
        totalCount = lines.length;
        lines.forEach(function (line) {
          var trimmed = line.trim();
          if (!trimmed) return;
          if (!q || trimmed.toLowerCase().indexOf(q) !== -1) {
            matchCount += 1;
            h += '<div class="stt-line' + (q ? " highlight" : "") + '"><span class="stt-text">' + highlightQueryHtml(trimmed, q) + "</span></div>";
          }
        });
      } else {
        h = '<p class="hint">' + esc(translate(o, "reader.stt.empty")) + "</p>";
      }
      els.bodyEl.innerHTML = h;
      if (els.countEl) {
        if (q) {
          els.countEl.textContent = translate(o, "reader.stt.matches", { count: matchCount.toLocaleString(), total: totalCount.toLocaleString() });
        } else {
          els.countEl.textContent = totalCount > 0 ? translate(o, "reader.stt.items", { count: totalCount.toLocaleString() }) : "";
        }
      }
    }

    function copyTimestamp(ts) {
      if (typeof navigator !== "undefined" && navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText("[" + ts + "]").catch(function () {});
      }
    }

    function copy(withTs) {
      if (!curData) return;
      var dc = curData;
      var segs = dc.transcript_segments || (dc.meta && dc.meta.transcript_segments) || [];
      var out = "";
      if (segs && segs.length > 0) {
        out = segs.map(function (s) {
          var startF = s.start_sec != null ? s.start_sec : (s.start != null ? s.start : 0.0);
          var ts = formatSttTimestamp(startF);
          var txt = String(s.text || "").trim();
          return withTs ? ("[" + ts + "] " + txt) : txt;
        }).join("\n");
      } else if (dc.stt_transcript) {
        out = String(dc.stt_transcript);
        if (!withTs) out = out.replace(/^\[\d{1,2}:\d{2}(?::\d{2})?\]\s*/gm, "");
      }
      if (out && typeof navigator !== "undefined" && navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(out).then(function () {
          notify(translate(o, "reader.stt.copied"));
        }).catch(function () {
          notify(translate(o, "reader.copy_failed"));
        });
      }
    }

    function close() {
      var els = getEls();
      if (!els) return;
      els.modal.classList.remove("open");
      els.modal.style.display = "none";
      if (typeof document !== "undefined" && document.body) document.body.classList.remove("stt-modal-open");
    }

    function filter(val) {
      curFilter = String(val == null ? "" : val);
      renderLines();
    }

    function bindOnce(els) {
      if (bound || !els) return;
      bound = true;
      els.modal.addEventListener("click", function (ev) {
        if (ev.target === els.modal) { close(); return; }
        var closeBtn = ev.target && ev.target.closest ? ev.target.closest("[data-stt-close]") : null;
        if (closeBtn) { close(); return; }
        var copyBtn = ev.target && ev.target.closest ? ev.target.closest("[data-stt-copy]") : null;
        if (copyBtn) { copy(copyBtn.getAttribute("data-stt-copy") === "1"); return; }
        var tsEl = ev.target && ev.target.closest ? ev.target.closest("[data-ts]") : null;
        if (tsEl) { copyTimestamp(tsEl.getAttribute("data-ts") || ""); }
      });
      if (els.searchInputEl) {
        els.searchInputEl.addEventListener("input", function () {
          filter(els.searchInputEl.value);
        });
      }
      if (typeof window !== "undefined" && window.addEventListener) {
        window.addEventListener("keydown", function (e) {
          if (e.key === "Escape" && els.modal.classList.contains("open")) {
            e.stopPropagation();
            close();
          }
        });
      }
    }

    function open(dc) {
      if (!dc) return;
      var els = getEls();
      if (!els) return;
      bindOnce(els);
      curData = dc;
      if (!dc.is_stt && !(dc.meta && (dc.meta.is_stt || dc.meta.transcript_segments))) {
        notify(translate(o, "reader.stt.none"));
        return;
      }
      if (els.docTitleEl) {
        els.docTitleEl.textContent = dc.title || translate(o, "reader.no_title");
        if (els.titleEl) els.titleEl.textContent = translate(o, "share.stt_title");
      } else if (els.titleEl) {
        els.titleEl.textContent = translate(o, "reader.stt.title", { title: dc.title || translate(o, "reader.no_title") });
      }
      if (els.metaEl) {
        var metaTxt = "";
        var dur = (dc.meta && dc.meta.duration_sec) || dc.duration_sec || 0;
        if (dur > 0) metaTxt += translate(o, "reader.stt.duration", { minutes: Math.floor(dur / 60), seconds: Math.floor(dur % 60) });
        var segs = dc.transcript_segments || (dc.meta && dc.meta.transcript_segments) || [];
        if (segs.length > 0) metaTxt += (metaTxt ? " · " : "") + translate(o, "reader.stt.segments", { count: segs.length.toLocaleString() });
        els.metaEl.textContent = metaTxt;
      }
      if (els.searchInputEl) els.searchInputEl.value = "";
      curFilter = "";
      renderLines();
      els.modal.classList.add("open");
      els.modal.style.display = "flex";
      if (typeof document !== "undefined" && document.body) document.body.classList.add("stt-modal-open");
      if (els.searchInputEl && typeof requestAnimationFrame === "function") {
        requestAnimationFrame(function () { els.searchInputEl.focus(); });
      }
    }

    return {
      open: open,
      close: close,
      filter: filter,
      copy: copy,
      copyTimestamp: copyTimestamp,
      renderLines: renderLines
    };
  }

  var ClaireDocView = {
    getReadFS: getReadFS,
    setReadFS: setReadFS,
    adjustReadFS: adjustReadFS,
    getReadFont: getReadFont,
    setReadFont: setReadFont,
    toggleReadFont: toggleReadFont,
    applyReadingPrefs: applyReadingPrefs,
    renderReadingControlsHtml: renderReadingControlsHtml,
    bindReadingControls: bindReadingControls,
    renderDocMetaHtml: renderDocMetaHtml,
    getDocMetaMessages: getDocMetaMessages,
    docMetaMessageHtml: docMetaMessageHtml,
    extraSourcesHtml: extraSourcesHtml,
    renderAbstractHtml: renderAbstractHtml,
    renditionLabel: renditionLabel,
    renditionDate: renditionDate,
    renditionVersion: renditionVersion,
    renderRenditionInfoText: renderRenditionInfoText,
    renderRenditionSectionHtml: renderRenditionSectionHtml,
    bindRenditionBar: bindRenditionBar,
    sanitizeHtml: sanitizeHtml,
    renderBodyHtml: renderBodyHtml,
    deferLongBody: deferLongBody,
    setupAccessibleBlocks: setupAccessibleBlocks,
    enhanceDocumentBody: enhanceDocumentBody,
    attachHeadingRail: attachHeadingRail,
    createEntityMarksController: createEntityMarksController,
    createSttModalController: createSttModalController,
    ensureSttModalElement: ensureSttModalElement
  };

  if (typeof window !== "undefined") {
    window.ClaireDocView = ClaireDocView;
  }
  if (typeof module !== "undefined" && module.exports) {
    module.exports = ClaireDocView;
  }
})(typeof globalThis !== "undefined" ? globalThis : this);

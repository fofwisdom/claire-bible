/* The card "Search crawlers and sitemap" #server-crawling of /admin/server.
 * Sends PUT (save) and DELETE (reset) requests to /api/admin/server/crawling via window.ClaireUi.request.
 * ClaireUi.request opens the step-up dialog when the server answers 401 reauth_required. Each text is a catalog key (ClaireI18n).
 */
(function () {
  "use strict";

  var tr = function (key, params) { return window.ClaireI18n.t(key, params); };

  var SOURCE_TONES = {
    database: "ok",
    environment: "neutral",
    environment_fallback: "danger"
  };

  function show(out, state, text) {
    if (!out) return;
    out.setAttribute("data-state", state);
    out.textContent = text;
  }

  function sourceLabel(source) {
    var jsKey = "console.js.admin.crawling.source." + source;
    var text = tr(jsKey);
    if (text !== jsKey) return text;
    var serverKey = "console.admin.server.crawling.source." + source;
    var fallbackText = tr(serverKey);
    return fallbackText !== serverKey ? fallbackText : source;
  }

  function init() {
    var form = document.querySelector("[data-crawling-form]");
    if (!form || !window.ClaireUi) return;
    form.noValidate = true;

    var card = form.closest("#server-crawling") || form.parentElement || document;
    var out = form.querySelector("[data-crawling-result]") || card.querySelector("[data-crawling-result]");
    var policySelect = form.querySelector('select[name="robots_policy"]');
    var blockAiInput = form.querySelector('input[name="block_ai_crawlers"]');
    var sitemapEnabledInput = form.querySelector('input[name="sitemap_enabled"]');
    var ttlInput = form.querySelector('input[name="sitemap_cache_ttl"]');
    var customRulesInput = form.querySelector('textarea[name="custom_rules"]');
    var saveBtn = form.querySelector("[data-crawling-save]") || form.querySelector("button[type=submit]");
    var resetBtn = form.querySelector("[data-crawling-reset]");
    var sourcePill = card.querySelector("[data-crawling-source]");
    var previewEl = card.querySelector("[data-crawling-preview]");

    var currentSource = sourcePill ? String(sourcePill.getAttribute("data-crawling-source") || "environment") : "environment";

    function setBusy(busy) {
      if (saveBtn) saveBtn.disabled = busy;
      if (resetBtn) resetBtn.disabled = busy ? true : currentSource === "environment";
    }

    function applySuccess(data, isReset) {
      var cfg = data.config || {};
      if (policySelect && typeof cfg.robots_policy === "string") policySelect.value = cfg.robots_policy;
      if (blockAiInput && typeof cfg.block_ai_crawlers === "boolean") blockAiInput.checked = cfg.block_ai_crawlers;
      if (sitemapEnabledInput && typeof cfg.sitemap_enabled === "boolean") sitemapEnabledInput.checked = cfg.sitemap_enabled;
      if (ttlInput && cfg.sitemap_cache_ttl != null) ttlInput.value = String(cfg.sitemap_cache_ttl);
      if (customRulesInput && typeof cfg.custom_rules === "string") customRulesInput.value = cfg.custom_rules;
      if (previewEl && typeof data.robots_txt_preview === "string") previewEl.textContent = data.robots_txt_preview;

      currentSource = String(data.source || "environment");
      if (sourcePill) {
        sourcePill.setAttribute("data-crawling-source", currentSource);
        sourcePill.setAttribute("data-tone", SOURCE_TONES[currentSource] || "neutral");
        sourcePill.textContent = sourceLabel(currentSource);
      }

      var corruptNotice = card.querySelector("[data-crawling-corrupt]");
      if (corruptNotice && corruptNotice.parentNode) {
        corruptNotice.parentNode.removeChild(corruptNotice);
      }
      if (resetBtn) resetBtn.disabled = currentSource === "environment";
      show(out, "ok", tr(isReset ? "console.js.admin.crawling.reset" : "console.js.admin.crawling.saved"));
    }

    function applyError(res) {
      if (res.error === "invalid_robots_policy") {
        show(out, "error", tr("console.js.admin.crawling.invalid_policy"));
      } else if (res.error === "invalid_sitemap_cache_ttl") {
        show(out, "error", tr("console.js.admin.crawling.invalid_ttl"));
      } else if (res.error === "invalid_custom_rules") {
        show(out, "error", tr("console.js.admin.crawling.invalid_custom_rules"));
      } else if (res.error === "reauth_cancelled") {
        show(out, "error", tr("console.js.admin.crawling.reauth_cancelled"));
      } else if (res.status === 0) {
        show(out, "error", tr("console.js.common.network_error"));
      } else {
        show(out, "error", tr("console.js.common.http_error", { status: res.status }));
      }
    }

    setBusy(false);

    form.addEventListener("submit", function (event) {
      event.preventDefault();
      var rawTtl = ttlInput ? String(ttlInput.value).trim() : "";
      var ttlValue = /^[0-9]+$/.test(rawTtl) ? Number(rawTtl) : rawTtl;
      var payload = {
        robots_policy: policySelect ? String(policySelect.value) : "",
        block_ai_crawlers: Boolean(blockAiInput && blockAiInput.checked),
        sitemap_enabled: Boolean(sitemapEnabledInput && sitemapEnabledInput.checked),
        sitemap_cache_ttl: ttlValue,
        custom_rules: customRulesInput ? String(customRulesInput.value) : ""
      };
      setBusy(true);
      show(out, "busy", tr("console.js.admin.crawling.saving"));
      window.ClaireUi.request(form.getAttribute("data-endpoint"), { method: "PUT", body: payload }).then(function (res) {
        setBusy(false);
        if (res.ok && res.data) {
          applySuccess(res.data, false);
          return;
        }
        applyError(res);
      });
    });

    if (resetBtn) {
      resetBtn.addEventListener("click", function () {
        setBusy(true);
        show(out, "busy", tr("console.js.admin.crawling.resetting"));
        window.ClaireUi.request(form.getAttribute("data-endpoint"), { method: "DELETE" }).then(function (res) {
          setBusy(false);
          if (res.ok && res.data) {
            applySuccess(res.data, true);
            return;
          }
          applyError(res);
        });
      });
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();

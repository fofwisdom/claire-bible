/* The card "Log retention" #server-log-retention of /admin/server (TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.8 "Retention (TD13)").
 * It sends the value to PUT /api/admin/server/log-retention. The server checks the value (a whole number, 0 or more): a text that is not a whole number goes to the server as it is and gets 400 invalid_log_retention_days.
 * ClaireUi.request opens the step-up dialog when the server answers 401 reauth_required. Each text is a catalog key (ClaireI18n).
 */
(function () {
  "use strict";

  var tr = function (key, params) { return window.ClaireI18n.t(key, params); };

  function show(out, state, text) {
    if (!out) return;
    out.setAttribute("data-state", state);
    out.textContent = text;
  }

  function init() {
    var form = document.querySelector("[data-log-retention-form]");
    if (!form || !window.ClaireUi) return;
    var out = form.querySelector("[data-log-retention-result]");
    var input = form.elements.namedItem("log_retention_days");
    var button = form.querySelector("button[type=submit]");

    form.addEventListener("submit", function (event) {
      event.preventDefault();
      var raw = input ? String(input.value).trim() : "";
      var value = /^[0-9]+$/.test(raw) ? Number(raw) : raw;
      if (button) button.disabled = true;
      show(out, "busy", tr("console.js.admin.log_retention.saving"));
      window.ClaireUi.request(form.getAttribute("data-endpoint"), { method: "PUT", body: { log_retention_days: value } }).then(function (res) {
        if (button) button.disabled = false;
        if (res.ok && res.data) {
          var days = res.data.log_retention_days;
          if (input) input.value = String(days);
          show(out, "ok", days === 0 ? tr("console.js.admin.log_retention.saved_no_limit") : tr("console.js.admin.log_retention.saved", { days: days }));
          return;
        }
        if (res.error === "invalid_log_retention_days") {
          show(out, "error", tr("console.js.admin.log_retention.invalid"));
        } else if (res.error === "reauth_cancelled") {
          show(out, "error", tr("console.js.admin.log_retention.reauth_cancelled"));
        } else if (res.status === 0) {
          show(out, "error", tr("console.js.common.network_error"));
        } else {
          show(out, "error", tr("console.js.common.http_error", { status: res.status }));
        }
      });
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();

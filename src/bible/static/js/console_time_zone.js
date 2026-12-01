/* The card "Time zone" #settings-time-zone of /account/profile (TIME_AND_LOG_UNIFICATION_DESIGN.md Section 3.7).
 * The server builds the card (console.py `_settings_time_zone_html`). This file fills the list with the IANA names of the browser (Intl.supportedValuesOf("timeZone")), filters it with the search field, and saves with PATCH /api/me: {"time_zone": <name>} or {"time_zone": null} (automatic). After a save the page loads again, thus each time on it uses the new zone.
 */
(function () {
  "use strict";

  var tr = function (key, params) { return window.ClaireI18n.t(key, params); };
  var MAX_ITEMS = 200;

  function zoneNames() {
    var names = [];
    try {
      if (typeof Intl.supportedValuesOf === "function") names = Intl.supportedValuesOf("timeZone").slice();
    } catch (_) {
      names = [];
    }
    if (names.indexOf("UTC") < 0) names.unshift("UTC");
    return names;
  }

  // The search text matches each part of a name without case: "seoul" and "asia/seo" find Asia/Seoul, "new york" finds America/New_York.
  function matches(name, query) {
    var hay = name.toLowerCase().replace(/_/g, " ");
    return query.split(/\s+/).every(function (part) { return !part || hay.indexOf(part) >= 0; });
  }

  function showResult(card, state, text) {
    var out = card.querySelector("[data-time-zone-result]");
    if (!out) return;
    out.setAttribute("data-state", state);
    out.textContent = text;
  }

  function bind(card) {
    if (card.dataset.timeZoneBound === "1") return;
    card.dataset.timeZoneBound = "1";
    var auto = card.querySelector("[data-time-zone-auto]");
    var picker = card.querySelector("[data-time-zone-picker]");
    var search = card.querySelector("[data-time-zone-search]");
    var list = card.querySelector("[data-time-zone-list]");
    var save = card.querySelector("[data-time-zone-save]");
    var current = card.querySelector("[data-time-zone-current]");
    var selected = card.getAttribute("data-time-zone-selected") || "";
    var names = zoneNames();

    // The zone that applies now on this page: the selected zone, else the browser zone.
    if (current && window.ClaireTime) current.textContent = window.ClaireTime.zoneText();

    function render() {
      var query = String(search.value || "").trim().toLowerCase().replace(/_/g, " ");
      var keep = list.value || selected;
      var found = names.filter(function (name) { return matches(name, query); }).slice(0, MAX_ITEMS);
      list.replaceChildren.apply(list, found.map(function (name) {
        var opt = document.createElement("option");
        opt.value = name;
        opt.textContent = name;
        return opt;
      }));
      if (found.indexOf(keep) >= 0) list.value = keep;
      else if (found.length === 1) list.value = found[0];
      showResult(card, found.length ? "" : "error", found.length ? "" : tr("console.js.time_zone.no_match"));
    }

    function syncPicker() {
      picker.hidden = auto.checked;
      if (!auto.checked) render();
    }

    auto.addEventListener("change", syncPicker);
    search.addEventListener("input", render);
    search.addEventListener("keydown", function (ev) {
      if (ev.key === "ArrowDown" && list.options.length) { ev.preventDefault(); list.focus(); if (!list.value) list.value = list.options[0].value; }
      if (ev.key === "Enter") { ev.preventDefault(); if (list.options.length === 1) list.value = list.options[0].value; }
    });
    list.addEventListener("change", function () { if (list.value) search.value = list.value; });

    save.addEventListener("click", function () {
      var value = null;
      if (!auto.checked) {
        value = list.value || (names.indexOf(search.value.trim()) >= 0 ? search.value.trim() : "");
        if (!value) { showResult(card, "error", tr("console.js.time_zone.select_one")); list.focus(); return; }
      }
      save.disabled = true;
      showResult(card, "busy", tr("console.js.common.saving"));
      fetch("/api/me", {
        method: "PATCH",
        credentials: "same-origin",
        headers: { "Accept": "application/json", "Content-Type": "application/json" },
        body: JSON.stringify({ time_zone: value })
      }).then(function (res) {
        return res.json().catch(function () { return null; }).then(function (data) { return { ok: res.ok, data: data }; });
      }).then(function (r) {
        if (r.ok) {
          showResult(card, "ok", tr("console.js.time_zone.saved"));
          window.location.reload();
          return;
        }
        save.disabled = false;
        showResult(card, "error", tr("console.js.time_zone.save_failed", { error: (r.data && r.data.error) || "" }));
      }).catch(function () {
        save.disabled = false;
        showResult(card, "error", tr("console.js.time_zone.save_failed", { error: "network" }));
      });
    });

    syncPicker();
  }

  function init() {
    document.querySelectorAll("#settings-time-zone").forEach(bind);
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();

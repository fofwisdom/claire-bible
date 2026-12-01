/* ClaireTime: the one place that formats a time for a person in the browser (TIME_AND_LOG_UNIFICATION_DESIGN.md Sections 3.6 and 3.7, rule TR8).
 *
 * - The server sends instants (Unix seconds, or the TR1 text in `<time datetime>`). This file formats them.
 * - Language: `document.documentElement.lang`.
 * - Zone: `data-time-zone` of the root element (the zone that the person selected), else the zone of the browser.
 * - A page of a signed-in person has `data-time-zone-seen` on the root element. When the zone of the browser is different, this file sends it one time with `PATCH /api/me {"time_zone_seen": ...}` (automatic recognition).
 * - At the start, `ClaireTime.upgrade(document)` fills each `<time data-claire-time="<kind>">` that the server made (`console_ui.time_html`).
 */
(function () {
  "use strict";

  var DAY = 86400;
  var KINDS = { dateTime: true, date: true, clock: true, relative: true };

  function lang() {
    return document.documentElement.lang || "en";
  }

  function validZone(name) {
    if (!name) return false;
    try {
      new Intl.DateTimeFormat("en", { timeZone: name });
      return true;
    } catch (_) {
      return false;
    }
  }

  function browserZone() {
    try {
      return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
    } catch (_) {
      return "UTC";
    }
  }

  // The zone that applies: the selected zone of the account, else the browser zone.
  function zone() {
    var selected = document.documentElement.getAttribute("data-time-zone");
    return validZone(selected) ? selected : browserZone();
  }

  function toDate(seconds) {
    if (seconds === null || seconds === undefined || seconds === "") return null;
    var num = Number(seconds);
    if (!isFinite(num)) return null;
    var date = new Date(num * 1000);
    return isNaN(date.getTime()) ? null : date;
  }

  function format(seconds, options) {
    var date = toDate(seconds);
    if (!date) return "";
    var opts = Object.assign({ timeZone: zone() }, options);
    try {
      return new Intl.DateTimeFormat(lang(), opts).format(date);
    } catch (_) {
      return new Intl.DateTimeFormat("en", opts).format(date);
    }
  }

  function dateTime(seconds) { return format(seconds, { dateStyle: "medium", timeStyle: "short" }); }
  function date(seconds) { return format(seconds, { dateStyle: "medium" }); }
  function clock(seconds) { return format(seconds, { timeStyle: "medium" }); }

  // A relative text for 30 days or less, else the date (the rule of syndication_client.js before ClaireTime).
  function relative(seconds) {
    var when = toDate(seconds);
    if (!when) return "";
    var diff = Math.round(Number(seconds) - Date.now() / 1000);
    var abs = Math.abs(diff);
    if (abs >= DAY * 30) return date(seconds);
    var rtf;
    try {
      rtf = new Intl.RelativeTimeFormat(lang(), { numeric: "auto" });
    } catch (_) {
      rtf = new Intl.RelativeTimeFormat("en", { numeric: "auto" });
    }
    if (abs < 60) return rtf.format(diff, "second");
    if (abs < 3600) return rtf.format(Math.round(diff / 60), "minute");
    if (abs < DAY) return rtf.format(Math.round(diff / 3600), "hour");
    return rtf.format(Math.round(diff / DAY), "day");
  }

  // The wall clock fields of an instant in a zone.
  function wallParts(ms, name) {
    var parts = new Intl.DateTimeFormat("en-US", { timeZone: name, hourCycle: "h23", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit" }).formatToParts(new Date(ms));
    var out = {};
    parts.forEach(function (p) { if (p.type !== "literal") out[p.type] = Number(p.value); });
    return out;
  }

  // The offset of a zone at an instant, in minutes east of UTC.
  function offsetMinutes(ms, name) {
    var w = wallParts(ms, name);
    var asUtc = Date.UTC(w.year, w.month - 1, w.day, w.hour % 24, w.minute, w.second);
    return Math.round((asUtc - Math.floor(ms / 1000) * 1000) / 60000);
  }

  function pad(n) { return String(n).padStart(2, "0"); }

  // YYYY-MM-DD of the instant in the zone that applies, for grouping.
  function dayKey(seconds) {
    var when = toDate(seconds);
    if (!when) return "";
    var w = wallParts(when.getTime(), zone());
    return w.year + "-" + pad(w.month) + "-" + pad(w.day);
  }

  // UTC+09:00 for the zone that applies now (or at an instant).
  function offsetText(seconds) {
    var when = toDate(seconds);
    var minutes = offsetMinutes(when ? when.getTime() : Date.now(), zone());
    var sign = minutes < 0 ? "-" : "+";
    var abs = Math.abs(minutes);
    return "UTC" + sign + pad(Math.floor(abs / 60)) + ":" + pad(abs % 60);
  }

  // The zone that applies now and its offset: "Asia/Seoul (UTC+09:00)".
  function zoneText() {
    return zone() + " (" + offsetText() + ")";
  }

  // The TR1 text of an instant: 2026-11-30T13:04:33.215Z.
  function utcText(seconds) {
    var when = toDate(seconds);
    return when ? when.toISOString() : "";
  }

  function textFor(seconds, kind) {
    if (kind === "date") return date(seconds);
    if (kind === "clock") return clock(seconds);
    if (kind === "relative") return relative(seconds);
    return dateTime(seconds);
  }

  // The full date, time, and zone name, for the title of a <time> element.
  function fullText(seconds) {
    return format(seconds, { dateStyle: "full", timeStyle: "long" }) + " · " + zone();
  }

  function fill(el, seconds, kind) {
    el.setAttribute("datetime", utcText(seconds));
    el.setAttribute("data-claire-time", kind);
    el.textContent = textFor(seconds, kind);
    el.title = fullText(seconds);
    return el;
  }

  // <time datetime="<TR1>" title="<full>" data-claire-time="<kind>">text</time>, or null when the value is not an instant.
  function element(seconds, kind) {
    if (!toDate(seconds)) return null;
    return fill(document.createElement("time"), seconds, KINDS[kind] ? kind : "dateTime");
  }

  // The HTML of `element`, for code that builds HTML text. An empty text when the value is not an instant.
  function html(seconds, kind) {
    var el = element(seconds, kind);
    return el ? el.outerHTML : "";
  }

  // Fill each <time data-claire-time> under root from its datetime attribute.
  function upgrade(root) {
    var scope = root || document;
    if (!scope.querySelectorAll) return;
    scope.querySelectorAll("time[data-claire-time]").forEach(function (el) {
      var ms = Date.parse(el.getAttribute("datetime") || "");
      if (isNaN(ms)) return;
      var kind = el.getAttribute("data-claire-time");
      fill(el, ms / 1000, KINDS[kind] ? kind : "dateTime");
    });
  }

  // Unix seconds of the value of a date input ("2026-11-30") or a datetime-local input ("2026-11-30T22:03"), read in the zone that applies (TR7). NaN for another value.
  function instant(inputValue) {
    var m = /^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2})(?:\.(\d{1,3}))?)?)?$/.exec(String(inputValue || "").trim());
    if (!m) return NaN;
    var guess = Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3]), Number(m[4] || 0), Number(m[5] || 0), Number(m[6] || 0), Number((m[7] || "0").padEnd(3, "0")));
    var name = zone();
    var ms = guess - offsetMinutes(guess, name) * 60000;
    // A second step corrects the offset near a change of daylight saving time.
    ms = guess - offsetMinutes(ms, name) * 60000;
    return ms / 1000;
  }

  // Automatic recognition (design Section 3.7): only on a page of a signed-in person, and one time for each page.
  var reported = false;
  function reportZone() {
    var root = document.documentElement;
    if (reported || !root.hasAttribute("data-time-zone-seen")) return;
    var current = browserZone();
    if (!validZone(current) || current === root.getAttribute("data-time-zone-seen")) return;
    reported = true;
    try {
      fetch("/api/me", {
        method: "PATCH",
        credentials: "same-origin",
        // keepalive: a navigation of the page must not cut the report.
        keepalive: true,
        headers: { "Accept": "application/json", "Content-Type": "application/json" },
        body: JSON.stringify({ time_zone_seen: current })
      }).then(function (res) {
        if (res.ok) root.setAttribute("data-time-zone-seen", current);
      }).catch(function () {});
    } catch (_) {}
  }

  window.ClaireTime = {
    dateTime: dateTime,
    date: date,
    clock: clock,
    relative: relative,
    dayKey: dayKey,
    zone: zone,
    browserZone: browserZone,
    validZone: validZone,
    offsetText: offsetText,
    zoneText: zoneText,
    utcText: utcText,
    element: element,
    html: html,
    upgrade: upgrade,
    instant: instant,
    reportZone: reportZone
  };

  function start() {
    upgrade(document);
    reportZone();
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();

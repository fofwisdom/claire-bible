/* Response times of the controls of a page, measured in the browser (docs/implementation/TELEMETRY.md Section 3.9). Global: ClaireInteractionTiming.
 *
 * Record. One record for each trusted `click` on a control (capture phase on `document`) and for each `change` of a `select`. A control is the nearest element that matches CONTROL_SELECTOR. A record has the kind, the path of the page, the label of the control, `ack_ms`, `duration_ms`, the number of requests, and the method, path, and time of the slowest request. The server changes each path into a route label and writes one log line (POST /api/interaction-timing).
 *
 * Privacy. The label of a control is its tag name plus `#id`, else `[data-action=…]`, else `[name=…]`, else its first class. It has only the characters A-Z a-z 0-9 # . _ - [ ] = and at most 80 characters. A part with three digits or more in sequence becomes `N` (the number or token of one item). No text, value, `href`, or `title` of an element goes into a record. The recorder reads the `href` of a link only to find if the click leaves the page. A path has no query string.
 *
 * `ack_ms`: the time from the event (`event.timeStamp`) to the first frame (`requestAnimationFrame`) after the first visible change. A visible change is:
 *   - the first DOM mutation in the document after the event (one MutationObserver, connected only while an interaction has no `ack_ms`);
 *   - the next frame for a checkbox, a radio button, and a select (they change their own display without a DOM mutation);
 *   - the progress bar of this file (below);
 *   - a `hashchange`, or the moment at which the page becomes hidden (the response is not in this page: a new tab, a dialog of the browser);
 *   - `pagehide`, when the click leaves the page (see "Navigation").
 * A DOM mutation that another task of the page makes at the same time (a polling loop, a timer) also counts: the recorder cannot tell the cause of a mutation. When there is no visible change in 10 s, the record closes with `ack_ms` = `duration_ms` = 10000.
 *
 * Requests. `window.fetch` is wrapped (the pages do not use XMLHttpRequest). A request of the origin of the page belongs to the newest open interaction whose window is open at the start of the request. The window is open:
 *   - in the task of the event handlers of the click (until the first timer task after the event) and for 100 ms after the event;
 *   - while the body of a request of the interaction is in transfer (the page code continues after the headers or after the body);
 *   - for 100 ms after the end of each request of the interaction.
 * Thus a request of a polling loop that only overlaps a click is not counted, unless it starts in one of these windows. A request starts at the call of `fetch`. It ends at `responseEnd` of its Resource Timing entry (the end of the body), or at the rejection of the promise. A request whose answer is a stream ends with the stream. The wrapper returns the promise of the native `fetch` and changes no argument. It adds handlers to that promise only for a counted request.
 *
 * `duration_ms`: an interaction is complete when it has an `ack_ms`, no request of it is in flight, and 100 ms passed without a new request. `duration_ms` is the time from the event to the first frame after the end of the last request (not less than `ack_ms`). Without a request `duration_ms` is `ack_ms`. Hard limit: 30 s after the event the record closes with `duration_ms` = 30000, and each request in flight ends at that moment.
 *
 * Progress bar. When an interaction has a request in flight 150 ms or more after the event, the recorder shows one bar at the top edge of the viewport (`.claire-interaction-progress` in css/theme.css, `aria-hidden`) and sets `aria-busy="true"` on the control. At the end of the interaction it hides the bar and restores the earlier `aria-busy` state.
 *
 * Navigation. A click leaves the page when, after the event handlers, the default action is not prevented and the control is a link to another document in this tab, or the click sends a form that loads a document in this tab. Such an interaction does not complete in this page: it stays open until `pagehide`. When the page does not unload in 30 s (a download, an answer without content), it gives no record. At `pagehide` the recorder stores the control, the page path, the epoch time of the click, and the time to `pagehide` of that interaction (else of the newest open interaction) in `sessionStorage`. After `load` of the next page it makes a `navigation` record: `ack_ms` is the stored time to `pagehide`, `duration_ms` is the end of `load` minus the click time. The stored click is used only when the navigation of the new page started between the click and the `pagehide`. A page load without a stored click gives a `navigation` record with the control `-` from Navigation Timing: `ack_ms` is `responseEnd`, `duration_ms` is `loadEventEnd`. The navigation request is the slowest request of a navigation record.
 *
 * Send. The records wait in a queue (at most 200; the oldest is dropped). The queue is sent with `navigator.sendBeacon` and a JSON body (`application/json`, at most 50 records and 15000 characters in one body) when the page becomes hidden, at `pagehide`, and 15 s after a record enters an empty queue. The browser adds the session cookie and the `Origin` header of the page, which the server needs for a cookie POST. The server drops the records of a request without a signed-in account. `ClaireInteractionTiming.flush()` sends the queue now and returns the number of records that the browser accepted.
 *
 * The recorder does nothing in a browser without `fetch`, MutationObserver, Resource Timing by PerformanceObserver, `requestAnimationFrame`, or `sendBeacon`. No function of this file throws into the code of the page.
 */
(function () {
  "use strict";

  if (window.ClaireInteractionTiming) return;

  var ENDPOINT = "/api/interaction-timing";
  var CONTROL_SELECTOR = 'button, a[href], [role="button"], input[type="button"], input[type="submit"], input[type="checkbox"], input[type="radio"], summary, [onclick]';
  var NATIVE_STATE_SELECTOR = 'input[type="checkbox"], input[type="radio"], select';
  var QUIET_MS = 100;
  var BUSY_AFTER_MS = 150;
  var NO_CHANGE_MS = 10000;
  var HARD_LIMIT_MS = 30000;
  var SEND_INTERVAL_MS = 15000;
  var MAX_RECORDS_PER_BODY = 50;
  var MAX_BODY_CHARS = 15000;
  var MAX_QUEUE = 200;
  var MAX_TIME_MS = 600000;
  var MAX_REQUESTS = 1000;
  var MAX_PATH_CHARS = 512;
  var MAX_LABEL_CHARS = 80;
  var METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"];
  // The Resource Timing entry of a request starts at the call of fetch or a short time after it. This is the tolerance for the rounding of the clock.
  var ENTRY_START_TOLERANCE_MS = 50;
  var BODY_GRACE_MS = 25;
  var NAVIGATION_KEY = "claireInteractionNavigation";
  var NAVIGATION_TOLERANCE_MS = 50;

  var queue = [];
  var sendTimer = null;

  function supported() {
    try {
      return typeof window.fetch === "function" && typeof window.MutationObserver === "function" && typeof window.requestAnimationFrame === "function" && typeof window.PerformanceObserver === "function" && Array.isArray(PerformanceObserver.supportedEntryTypes) && PerformanceObserver.supportedEntryTypes.indexOf("resource") >= 0 && typeof navigator.sendBeacon === "function" && typeof performance.now === "function" && typeof performance.timeOrigin === "number" && typeof window.WeakMap === "function" && typeof window.Blob === "function";
    } catch (_) {
      return false;
    }
  }

  function now() { return performance.now(); }

  function round1(ms) { return Math.round(Math.min(Math.max(ms, 0), MAX_TIME_MS) * 10) / 10; }

  // Run a function of the recorder. An error stays in the recorder.
  function guard(fn) {
    return function () {
      try {
        return fn.apply(this, arguments);
      } catch (_) {
        return undefined;
      }
    };
  }

  // ---- Queue and send ----

  function sendBatch(records) {
    try {
      return navigator.sendBeacon(ENDPOINT, new Blob([JSON.stringify({ records: records })], { type: "application/json" })) === true;
    } catch (_) {
      return false;
    }
  }

  function flush() {
    var sent = 0;
    if (sendTimer !== null) { clearTimeout(sendTimer); sendTimer = null; }
    while (queue.length > 0) {
      var count = 0;
      var chars = 0;
      while (count < queue.length && count < MAX_RECORDS_PER_BODY) {
        var size = JSON.stringify(queue[count]).length + 1;
        if (count > 0 && chars + size > MAX_BODY_CHARS) break;
        chars += size;
        count += 1;
      }
      if (!sendBatch(queue.slice(0, count))) break;
      queue.splice(0, count);
      sent += count;
    }
    if (queue.length > 0) sendTimer = setTimeout(guard(flush), SEND_INTERVAL_MS);
    return sent;
  }

  function enqueue(record) {
    if (record.page.length > MAX_PATH_CHARS || (record.slowest_path !== null && record.slowest_path.length > MAX_PATH_CHARS)) return;
    queue.push(record);
    if (queue.length > MAX_QUEUE) queue.shift();
    if (sendTimer === null) sendTimer = setTimeout(guard(flush), SEND_INTERVAL_MS);
  }

  if (!supported()) {
    window.ClaireInteractionTiming = { flush: function () { return 0; } };
    return;
  }

  // ---- Frames ----

  var frameWaiters = [];

  function runFrame() {
    var list = frameWaiters;
    var t = now();
    frameWaiters = [];
    for (var i = 0; i < list.length; i += 1) guard(list[i])(t);
  }

  // Call `callback(time)` in the next frame. A hidden page has no frames: the callback runs now, and the waiting callbacks run when the page becomes hidden.
  function frame(callback) {
    if (document.visibilityState === "hidden") {
      guard(callback)(now());
      return;
    }
    frameWaiters.push(callback);
    if (frameWaiters.length === 1) requestAnimationFrame(guard(runFrame));
  }

  // ---- Control label ----

  function labelPart(value) {
    if (!value) return "";
    return String(value).replace(/[^A-Za-z0-9._-]/g, "").replace(/[A-Za-z0-9]*[0-9]{3,}[A-Za-z0-9]*/g, "N");
  }

  function controlLabel(el) {
    var tag = labelPart(String(el.tagName || "").toLowerCase()) || "element";
    var label = tag;
    var id = labelPart(el.getAttribute("id"));
    var action = labelPart(el.getAttribute("data-action"));
    var name = labelPart(el.getAttribute("name"));
    var firstClass = labelPart(String(el.getAttribute("class") || "").replace(/^\s+/, "").split(/\s+/)[0]);
    if (id) label = tag + "#" + id;
    else if (action) label = tag + "[data-action=" + action + "]";
    else if (name) label = tag + "[name=" + name + "]";
    else if (firstClass) label = tag + "." + firstClass;
    return label.slice(0, MAX_LABEL_CHARS);
  }

  // ---- Progress bar and aria-busy ----

  var bar = null;
  var busyCount = 0;
  var busyControls = new WeakMap();

  function setBar(on) {
    if (on) {
      if (bar === null) {
        bar = document.createElement("div");
        bar.className = "claire-interaction-progress";
        bar.setAttribute("aria-hidden", "true");
        // A manual popover is in the top layer: the bar is also above a modal dialog.
        if (typeof bar.showPopover === "function") bar.setAttribute("popover", "manual");
        bar.hidden = true;
      }
      if (!bar.isConnected) (document.body || document.documentElement).appendChild(bar);
      bar.hidden = false;
      if (typeof bar.showPopover === "function") guard(function () { bar.showPopover(); })();
    } else if (bar !== null) {
      if (typeof bar.hidePopover === "function") guard(function () { bar.hidePopover(); })();
      bar.hidden = true;
    }
  }

  function setControlBusy(el) {
    var state = busyControls.get(el);
    if (state) {
      state.count += 1;
      return;
    }
    busyControls.set(el, { count: 1, earlier: el.getAttribute("aria-busy") });
    el.setAttribute("aria-busy", "true");
  }

  function clearControlBusy(el) {
    var state = busyControls.get(el);
    if (!state) return;
    state.count -= 1;
    if (state.count > 0) return;
    busyControls.delete(el);
    // The code of the page changed the attribute: its value stays.
    if (el.getAttribute("aria-busy") !== "true") return;
    if (state.earlier === null) el.removeAttribute("aria-busy");
    else el.setAttribute("aria-busy", state.earlier);
  }

  // ---- Interactions ----

  var open = [];
  var mutationObserver = new MutationObserver(guard(onMutations));
  var mutationConnected = false;
  var resourceObserver = new PerformanceObserver(guard(function (list) { onResources(list.getEntries()); }));
  var resourceConnected = false;

  function syncObservers() {
    var needMutations = false;
    for (var i = 0; i < open.length; i += 1) {
      if (open[i].ackAt === null && !open[i].navigating) needMutations = true;
    }
    if (needMutations && !mutationConnected) {
      mutationObserver.observe(document, { subtree: true, childList: true, attributes: true, characterData: true });
      mutationConnected = true;
    } else if (!needMutations && mutationConnected) {
      mutationObserver.disconnect();
      mutationConnected = false;
    }
    if (open.length > 0 && !resourceConnected) {
      resourceObserver.observe({ type: "resource" });
      resourceConnected = true;
    } else if (open.length === 0 && resourceConnected) {
      resourceObserver.disconnect();
      resourceConnected = false;
    }
  }

  // A DOM change of the recorder itself is not a change of the page: the mutation records of it are dropped.
  function ownChange(fn) {
    if (mutationConnected) onMutations(mutationObserver.takeRecords());
    guard(fn)();
    if (mutationConnected) mutationObserver.takeRecords();
  }

  function acknowledge(it, t) {
    if (it.closed || it.ackAt !== null) return;
    it.ackAt = Math.max(t, it.t0);
    clearTimeout(it.noChangeTimer);
    syncObservers();
    check(it);
  }

  function acknowledgeInFrame(it) {
    if (it.closed || it.ackAt !== null || it.ackWaiting) return;
    it.ackWaiting = true;
    frame(function (t) { acknowledge(it, t); });
  }

  function onMutations(records) {
    if (!records || records.length === 0) return;
    for (var i = 0; i < open.length; i += 1) acknowledgeInFrame(open[i]);
  }

  function close(it) {
    if (it.closed) return;
    it.closed = true;
    clearTimeout(it.taskTimer);
    clearTimeout(it.quietTimer);
    clearTimeout(it.busyTimer);
    clearTimeout(it.noChangeTimer);
    clearTimeout(it.hardTimer);
    for (var i = 0; i < it.requests.length; i += 1) cancelDrain(it.requests[i]);
    var index = open.indexOf(it);
    if (index >= 0) open.splice(index, 1);
    if (it.busy) {
      it.busy = false;
      busyCount -= 1;
      ownChange(function () {
        clearControlBusy(it.el);
        if (busyCount === 0) setBar(false);
      });
    }
    syncObservers();
  }

  function makeRecord(it, ackMs, durationMs) {
    var record = { kind: "click", page: it.page, control: it.control, ack_ms: round1(ackMs), duration_ms: round1(Math.max(durationMs, ackMs)), requests: Math.min(it.count, MAX_REQUESTS), slowest_method: null, slowest_path: null, slowest_ms: 0 };
    if (it.count > 0 && it.slowest !== null) {
      record.slowest_method = it.slowest.method;
      record.slowest_path = it.slowest.path;
      record.slowest_ms = round1(it.slowest.ms);
    } else {
      record.requests = 0;
    }
    return record;
  }

  function complete(it) {
    var end = it.count > 0 ? Math.max(it.ackAt, it.lastEnd, it.endFrameAt) : it.ackAt;
    close(it);
    enqueue(makeRecord(it, it.ackAt - it.t0, end - it.t0));
  }

  // Close an interaction at a limit: `limitMs` is NO_CHANGE_MS (no visible change) or HARD_LIMIT_MS. Each request in flight ends now.
  function closeAtLimit(it, limitMs) {
    if (it.closed) return;
    var t = now();
    for (var i = 0; i < it.requests.length; i += 1) {
      if (!it.requests[i].done) endRequest(it.requests[i], t, false);
    }
    var ackMs = it.ackAt === null ? limitMs : it.ackAt - it.t0;
    close(it);
    enqueue(makeRecord(it, ackMs, limitMs));
  }

  // Complete the interaction when it has a visible change, no request in flight, and a quiet time of QUIET_MS.
  function check(it) {
    if (it.closed || it.navigating || it.ackAt === null || it.inTask || it.pending > 0 || it.endFrames > 0) return;
    var wait = it.quietUntil - now();
    if (wait > 0) {
      clearTimeout(it.quietTimer);
      it.quietTimer = setTimeout(guard(function () { check(it); }), wait + 1);
      return;
    }
    complete(it);
  }

  function showBusy(it) {
    if (it.closed || it.busy || it.pending === 0 || now() - it.t0 < BUSY_AFTER_MS) return;
    it.busy = true;
    busyCount += 1;
    ownChange(function () {
      setControlBusy(it.el);
      if (busyCount === 1) setBar(true);
    });
    // The bar is a visible change.
    acknowledgeInFrame(it);
  }

  function openInteraction(el, t0, ev) {
    var started = now();
    var it = { el: el, event: ev, submitEvent: null, navigating: false, control: controlLabel(el), page: location.pathname, t0: t0, ackAt: null, ackWaiting: false, inTask: true, quietUntil: started + QUIET_MS, requests: [], count: 0, pending: 0, inBody: 0, slowest: null, lastEnd: 0, endFrameAt: 0, endFrames: 0, busy: false, closed: false, taskTimer: null, quietTimer: null, busyTimer: null, noChangeTimer: null, hardTimer: null };
    var elapsed = started - t0;
    open.push(it);
    // A timer task cannot run before the end of the task of the event handlers.
    it.taskTimer = setTimeout(guard(function () {
      it.inTask = false;
      if (leavesPage(it)) {
        it.navigating = true;
        clearTimeout(it.noChangeTimer);
        syncObservers();
      }
      check(it);
    }), 0);
    it.busyTimer = setTimeout(guard(function () { showBusy(it); }), Math.max(BUSY_AFTER_MS - elapsed, 0) + 1);
    it.noChangeTimer = setTimeout(guard(function () { if (it.ackAt === null && !it.navigating) closeAtLimit(it, NO_CHANGE_MS); }), Math.max(NO_CHANGE_MS - elapsed, 0));
    it.hardTimer = setTimeout(guard(function () {
      // The page did not unload: the result of the navigation is not known, and there is no record.
      if (it.navigating) close(it);
      else closeAtLimit(it, HARD_LIMIT_MS);
    }), Math.max(HARD_LIMIT_MS - elapsed, 0));
    syncObservers();
    if (el.matches(NATIVE_STATE_SELECTOR)) acknowledgeInFrame(it);
  }

  function eventTime(ev) {
    var t = ev.timeStamp;
    var current = now();
    return typeof t === "number" && t > 0 && t <= current ? t : current;
  }

  function onClick(ev) {
    if (!ev.isTrusted || !ev.target || typeof ev.target.closest !== "function") return;
    var el = ev.target.closest(CONTROL_SELECTOR);
    if (!el) return;
    // A link that opens another tab or saves a file gives no response in this page.
    if (el.matches("a[href]") && (ev.button !== 0 || ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.altKey || el.hasAttribute("download"))) return;
    openInteraction(el, eventTime(ev), ev);
  }

  function onChange(ev) {
    if (!ev.isTrusted || !ev.target || ev.target.tagName !== "SELECT") return;
    openInteraction(ev.target, eventTime(ev), ev);
  }

  // The form is sent in the task of the click on its button: the interaction of that click keeps the event.
  function onSubmit(ev) {
    if (!ev.isTrusted) return;
    for (var i = open.length - 1; i >= 0; i -= 1) {
      if (open[i].inTask) {
        open[i].submitEvent = ev;
        return;
      }
    }
  }

  // After the event handlers: true when the default action of the click loads a document in this tab.
  function leavesPage(it) {
    var el = it.el;
    var target = "";
    if (it.event.type === "click" && el.matches("a[href]") && !it.event.defaultPrevented) {
      var href = String(el.getAttribute("href"));
      var url = new URL(href, document.baseURI);
      target = el.getAttribute("target") || "";
      if ((target !== "" && target !== "_self") || (url.protocol !== "http:" && url.protocol !== "https:")) return false;
      // A link to a fragment of this document moves in the document.
      return !(href.indexOf("#") >= 0 && url.origin === location.origin && url.pathname === location.pathname && url.search === location.search);
    }
    var submit = it.submitEvent;
    if (submit !== null && !submit.defaultPrevented && submit.target && typeof submit.target.getAttribute === "function") {
      var submitter = submit.submitter || null;
      var method = (submitter && submitter.getAttribute("formmethod")) || submit.target.getAttribute("method") || "";
      target = (submitter && submitter.getAttribute("formtarget")) || submit.target.getAttribute("target") || "";
      return (target === "" || target === "_self") && method.toLowerCase() !== "dialog";
    }
    return false;
  }

  // ---- Requests ----

  function windowOwner() {
    var t = now();
    for (var i = open.length - 1; i >= 0; i -= 1) {
      var it = open[i];
      if (it.inTask || it.inBody > 0 || t <= it.quietUntil) return it;
    }
    return null;
  }

  function beginRequest(input, init) {
    var it = windowOwner();
    if (it === null) return null;
    var method = "GET";
    var address = "";
    if (typeof input === "string") address = input;
    else if (input && typeof input.url === "string") {
      address = input.url;
      if (typeof input.method === "string") method = input.method;
    } else address = String(input);
    if (init && init.method) method = String(init.method);
    method = method.toUpperCase();
    var url = new URL(address, document.baseURI);
    if (url.origin !== location.origin || METHODS.indexOf(method) < 0) return null;
    url.hash = "";
    var request = { it: it, method: method, path: url.pathname, href: url.href, start: now(), settledAt: null, bodyEnd: null, inBody: false, done: false, bodyTimer: null, drainReader: null };
    it.requests.push(request);
    it.count += 1;
    it.pending += 1;
    clearTimeout(it.quietTimer);
    guard(showBusy)(it);
    return request;
  }

  function cancelDrain(request) {
    if (request.bodyTimer !== null) {
      clearTimeout(request.bodyTimer);
      request.bodyTimer = null;
    }
    if (request.drainReader !== null) {
      var reader = request.drainReader;
      request.drainReader = null;
      guard(function () {
        var cancelled = reader.cancel();
        if (cancelled && typeof cancelled.catch === "function") cancelled.catch(function () {});
      })();
    }
  }

  function endRequest(request, end, fromPage) {
    var it = request.it;
    if (request.done) return;
    request.done = true;
    cancelDrain(request);
    if (request.inBody) {
      request.inBody = false;
      it.inBody -= 1;
    }
    it.pending -= 1;
    var ms = Math.max(end - request.start, 0);
    if (it.slowest === null || ms > it.slowest.ms) it.slowest = { method: request.method, path: request.path, ms: ms };
    if (end > it.lastEnd) it.lastEnd = end;
    if (it.closed || !fromPage) return;
    it.quietUntil = now() + QUIET_MS;
    it.endFrames += 1;
    frame(function (t) {
      it.endFrames -= 1;
      if (t > it.endFrameAt) it.endFrameAt = t;
      check(it);
    });
  }

  function isStreamingResponse(response) {
    try {
      if (!response || !response.headers || typeof response.headers.get !== "function") return false;
      var ct = String(response.headers.get("content-type") || "").toLowerCase();
      var semi = ct.indexOf(";");
      if (semi >= 0) ct = ct.slice(0, semi);
      ct = ct.trim();
      return ct === "text/event-stream" || ct === "application/x-ndjson";
    } catch (_) {
      return false;
    }
  }

  function finishBody(request, endAt) {
    if (request.done || request.it.closed) return;
    if (request.bodyEnd !== null) {
      endRequest(request, Math.max(request.settledAt, request.bodyEnd), true);
      return;
    }
    if (request.bodyTimer !== null) clearTimeout(request.bodyTimer);
    request.bodyTimer = setTimeout(guard(function () {
      request.bodyTimer = null;
      if (request.done || request.it.closed) return;
      var t = request.bodyEnd !== null ? request.bodyEnd : endAt;
      endRequest(request, Math.max(request.settledAt, t), true);
    }), BODY_GRACE_MS);
  }

  // Drain a clone of a non-streaming response so callers that inspect only r.ok or r.status do not leave the body unconsumed and stall Resource Timing for 30 s.
  function drainResponse(request, response) {
    if (isStreamingResponse(response)) return;
    if (!response || typeof response.clone !== "function") {
      finishBody(request, request.settledAt);
      return;
    }
    if (response.bodyUsed) return;
    var cloned;
    try {
      cloned = response.clone();
    } catch (_) {
      return;
    }
    if (!cloned || !cloned.body || typeof cloned.body.getReader !== "function") {
      finishBody(request, request.settledAt);
      return;
    }
    var reader = cloned.body.getReader();
    request.drainReader = reader;
    var pump = function () {
      if (request.done || request.it.closed || request.drainReader !== reader) {
        guard(function () {
          var cancelled = reader.cancel();
          if (cancelled && typeof cancelled.catch === "function") cancelled.catch(function () {});
        })();
        return;
      }
      reader.read().then(guard(function (chunk) {
        if (chunk && !chunk.done) {
          pump();
          return;
        }
        if (request.drainReader === reader) request.drainReader = null;
        finishBody(request, now());
      }), guard(function () {
        if (request.drainReader === reader) request.drainReader = null;
        finishBody(request, now());
      }));
    };
    pump();
  }

  function settleRequest(request, fulfilled, response) {
    if (request.done || request.it.closed) return;
    request.settledAt = now();
    if (!fulfilled) {
      endRequest(request, request.settledAt, true);
    } else if (request.bodyEnd !== null) {
      endRequest(request, Math.max(request.settledAt, request.bodyEnd), true);
    } else {
      // The body is in transfer. The Resource Timing entry gives its end; non-streaming bodies also drain via a clone so unread responses do not wait for HARD_LIMIT_MS.
      request.inBody = true;
      request.it.inBody += 1;
      drainResponse(request, response);
    }
  }

  function onResources(entries) {
    for (var e = 0; e < entries.length; e += 1) {
      var entry = entries[e];
      var best = null;
      var bestGap = Infinity;
      for (var i = 0; i < open.length; i += 1) {
        var requests = open[i].requests;
        for (var r = 0; r < requests.length; r += 1) {
          var request = requests[r];
          var gap = entry.startTime - request.start;
          if (request.done || request.bodyEnd !== null || request.href !== entry.name || gap < -ENTRY_START_TOLERANCE_MS || gap >= bestGap) continue;
          best = request;
          bestGap = gap;
        }
      }
      if (best === null) continue;
      best.bodyEnd = entry.responseEnd;
      if (best.settledAt !== null) endRequest(best, Math.max(best.settledAt, best.bodyEnd), true);
    }
  }

  var nativeFetch = window.fetch;

  window.fetch = function fetch() {
    var request = null;
    try {
      request = beginRequest(arguments[0], arguments[1]);
    } catch (_) {
      request = null;
    }
    var promise;
    try {
      promise = nativeFetch.apply(this, arguments);
    } catch (error) {
      if (request !== null) guard(settleRequest)(request, false, null);
      throw error;
    }
    if (request !== null) {
      try {
        promise.then(guard(function (response) { settleRequest(request, true, response); }), guard(function () { settleRequest(request, false, null); }));
      } catch (_) {
        guard(settleRequest)(request, false, null);
      }
    }
    return promise;
  };

  // ---- Navigation ----

  function storeNavigation(it, t) {
    try {
      sessionStorage.setItem(NAVIGATION_KEY, JSON.stringify({ control: it.control, page: it.page, at: performance.timeOrigin + it.t0, ack: round1(t - it.t0) }));
    } catch (_) {
      // Without sessionStorage the next page gives a navigation record without a control.
    }
  }

  function takeStoredNavigation() {
    try {
      var text = sessionStorage.getItem(NAVIGATION_KEY);
      if (text === null) return null;
      sessionStorage.removeItem(NAVIGATION_KEY);
      var stored = JSON.parse(text);
      if (!stored || typeof stored.control !== "string" || typeof stored.page !== "string" || typeof stored.at !== "number" || typeof stored.ack !== "number") return null;
      return stored;
    } catch (_) {
      return null;
    }
  }

  function recordNavigation() {
    var stored = takeStoredNavigation();
    var entries = performance.getEntriesByType("navigation");
    var entry = entries.length > 0 ? entries[0] : null;
    if (entry === null || !(entry.loadEventEnd > 0)) return;
    var record = { kind: "navigation", page: location.pathname, control: "-", ack_ms: round1(entry.responseEnd), duration_ms: round1(entry.loadEventEnd), requests: 1, slowest_method: "GET", slowest_path: location.pathname, slowest_ms: round1(entry.responseEnd) };
    // The stored click made this navigation when the navigation started between the click and the pagehide of the earlier page.
    if (stored !== null && performance.timeOrigin >= stored.at - NAVIGATION_TOLERANCE_MS && performance.timeOrigin <= stored.at + stored.ack + NAVIGATION_TOLERANCE_MS) {
      record.page = stored.page;
      record.control = stored.control;
      record.ack_ms = round1(stored.ack);
      record.duration_ms = round1(Math.max(performance.timeOrigin + entry.loadEventEnd - stored.at, stored.ack));
    }
    enqueue(record);
  }

  function onPageHide() {
    var t = now();
    var leaving = null;
    for (var i = open.length - 1; i >= 0 && leaving === null; i -= 1) {
      if (open[i].navigating) leaving = open[i];
    }
    if (leaving === null && open.length > 0) leaving = open[open.length - 1];
    if (leaving !== null) storeNavigation(leaving, t);
    while (open.length > 0) close(open[open.length - 1]);
    flush();
  }

  function onVisibilityChange() {
    if (document.visibilityState !== "hidden") return;
    var t = now();
    runFrame();
    var list = open.slice();
    for (var i = 0; i < list.length; i += 1) acknowledge(list[i], t);
    flush();
  }

  function onHashChange() {
    for (var i = 0; i < open.length; i += 1) acknowledgeInFrame(open[i]);
  }

  document.addEventListener("click", guard(onClick), true);
  document.addEventListener("change", guard(onChange), true);
  document.addEventListener("submit", guard(onSubmit), true);
  document.addEventListener("visibilitychange", guard(onVisibilityChange));
  window.addEventListener("hashchange", guard(onHashChange));
  window.addEventListener("pagehide", guard(onPageHide));
  // A page from the back/forward cache has no new load: a stored click is not of this view.
  window.addEventListener("pageshow", guard(function (ev) { if (ev.persisted) takeStoredNavigation(); }));
  if (document.readyState === "complete") setTimeout(guard(recordNavigation), 0);
  else window.addEventListener("load", function () { setTimeout(guard(recordNavigation), 0); });

  window.ClaireInteractionTiming = {
    flush: function () {
      var sent = guard(flush)();
      return typeof sent === "number" ? sent : 0;
    }
  };
})();

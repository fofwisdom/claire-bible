# One time standard for logs, records, and people (`TIME_AND_LOG_UNIFICATION_DESIGN`)

- **Status**: Implemented (units `TL1` to `TL8`, verified against `HEAD e4aa3d10`, `SCHEMA_VERSION = 95`): `src/claire/core/timefmt.py`, `src/claire/core/log_paths.py`, `src/claire/ops/log_retention.py`, `src/bible/static/js/time.js`, `src/claire/telegram/time_text.py`, and `claire.db` `v61`–`v62`. The former Rauthy log-file exception in Section 3.8 is obsolete because Rauthy was retired under [`BUILTIN_MCP_OAUTH21_AND_RAUTHY_RETIREMENT_DESIGN.md`](BUILTIN_MCP_OAUTH21_AND_RAUTHY_RETIREMENT_DESIGN.md) (`BO1`), and `"rauthy"` was removed from `src/claire/core/log_paths.py::LOG_SUBDIRS`. Current behavior: [`TELEMETRY.md`](../implementation/TELEMETRY.md) §3, [`OPERATIONS.md`](../implementation/OPERATIONS.md) (log directory), [`ENVIRONMENT_VARIABLES.md`](../implementation/ENVIRONMENT_VARIABLES.md), [`WEBUI.md`](../implementation/WEBUI.md) (`ClaireTime`, `time_html`), [`ACCOUNTS.md`](../implementation/ACCOUNTS.md) (time zone of an account), [`I18N.md`](../implementation/I18N.md), [`COMMANDS.md`](../implementation/COMMANDS.md), [`SCHEMA_VERSIONING.md`](../implementation/SCHEMA_VERSIONING.md) (`v61`, `v62`). Owner decisions TD1 to TD13 are in Section 8.
- **Owner request (2026-11-30)**: Rauthy writes its log in UTC with an offset mark, thus its time is clear. Make each log that Claire Bible writes follow the same standard. Remove the time zone confusion of the people who use the server. The bundles, the sidecars, and each tool that Claire Bible uses must follow one log and time zone standard.
- **Related**: [`TELEMETRY.md`](../implementation/TELEMETRY.md) §3 (Support Bundle, worker loops, host records), [`OPERATIONS.md`](../implementation/OPERATIONS.md) (environment backfill), [`ENVIRONMENT_VARIABLES.md`](../implementation/ENVIRONMENT_VARIABLES.md) §2.1 (`TZ`).

## 1. Current state (commit `fb0bec40`, 2026-11-30)

### 1.1 The time zone setting

- `TZ` of `.env` goes into each container through `docker-compose.yml`. In the development container `refresh`, `TZ=Asia/Seoul`, and `date` and Python give KST. [measured] Thus the setting has an effect. It is not visible because most visible texts have a fixed UTC format in the code (Sections 1.2 and 1.3).
- `ops/cb_manuscript.py::_detect_system_timezone` gives `KST` on a host whose `timedatectl` value is `Asia/Seoul`. [measured] Step 2 (`datetime.now().astimezone()`) gives an abbreviation, and the steps that read `/etc/localtime` and `/etc/timezone` do not run. The code does not call `timedatectl`, but `.env.example`, `ENVIRONMENT_VARIABLES.md` §2.1, and `OPERATIONS.md` tell that it does. [code]
- `TZ=KST` in the Claire image (glibc) gives the UTC clock with the label `KST`: a time that is wrong by 9 hours. In the edge image (musl) it gives UTC. [measured]
- `docker-compose.yml` gives the `rauthy` service `${TZ:-Asia/Seoul}`; the other services get `${TZ:-}`. [code]

### 1.2 Logs and records

| Writer | Where | Time now | Clear? |
| :--- | :--- | :--- | :--- |
| `api` file log (`api/server.py`, `%(asctime)s`) | `data/logs/api.log` | `2026-11-30 22:03:51,687`: clock of `TZ`, no offset | No |
| Telegram file log (`telegram/bot.py`, `%(asctime)s`) | `data/logs/telegram.log` | The same | No |
| Standard output of `api` and `bot` (`logging.basicConfig`) | Docker | No time in the line | Only with `docker logs -t` |
| Worker loops (`ops/loop_runtime.py`) | `data/logs/<name>-loop.log` | `2026-11-30T13:04:33Z` | Yes |
| Worker loops, standard output (`print`) | Docker | No time in the line | Only with `docker logs -t` |
| Stall record (`ops/host_runtime.py`) | `data/logs/api-stall.log` | `…Z` | Yes |
| Host records (`ops/host_runtime.py`) | `data/logs/host-<service>.log` | `at`: Unix seconds | Yes |
| Loop state | `data/run/loop_<name>.json` | Unix seconds | Yes |
| Fedify sidecar (`console.error`, `console.warn`, about 50 places) | Docker | No time in the line. LogTape is a dependency but the code does not configure it | Only with `docker logs -t` |
| Edge (`nginx`, `error_log /dev/stderr`) | Docker | `2026/11/30 22:04:05`: clock of `TZ`, no offset. nginx has no setting for this format | No |
| Rauthy | Docker | `2026-11-30T02:42:59.215956Z` | Yes |
| Support Bundle, graph bundle, account backup: manifests | In the archive | `…+00:00` (`isoformat`) | Yes, a second form of UTC |
| Support Bundle, graph bundle, account backup: file names | `data/` | `20261130_130433`: UTC, no mark | Only from the documentation |
| Merge checkpoint (`ingest/service.py`, `time.strftime`) | File name | Clock of `TZ`, no mark | No |
| Backup ID of `cb-manuscript` (`_backup_id`) | Directory or archive name | `cb-20261130-220351`: clock of the host, no mark | No |
| E2E run ID (`scripts/e2e.sh`) | Directory name | Clock of the host, no mark | No |

The stored times in the databases are Unix seconds. No table has a local time text. [code]

### 1.3 Times that people read

| Place | Now | Problem |
| :--- | :--- | :--- |
| Console pages from the server: `accounts_routes/common.py` (`… UTC`), `storage.py`, `laboratory.py`, `server.py` | Fixed UTC text | A person must calculate the local time |
| `console_notifications.js` | UTC text made in the browser | The same |
| `user_home_ap.js`, `share.html` (`renditionDate`): `toISOString().slice(0, 10)` | UTC date without a mark | In Korea the date is wrong for 9 hours of each day |
| `app.js` (`formatDecisionTimestamp`, the date key), `manage_panels.js` | Browser clock, format made by hand | Not the format of the interface language |
| `appbar.js`, `syndication_client.js`, `syndication_feeds.js` | `toLocaleString()` without a language | Format of the browser language, not of the interface language |
| `console_admin.js`, `console_invites.js`, `console_kb.js`, `silvercord_opinions.js`, `syndication_live.js` | Browser clock, interface language | Correct, but each file has its own function |
| Telegram bot: bundle lists (`telegram/bot.py`, 2 places) | Clock of `TZ`, no zone mark; one place gives only `HH:MM` | The reader cannot know the zone or the date |
| CLI: `cli.py` (3 places), `ops/status.py` | Clock of `TZ`, no offset | The same |
| Day and month of the usage ledger (`store/usage_ledger.py`), campaign day (`collaboration/campaign.py`), date of the last ingest (`api/server.py`) | UTC day | In Korea the day changes at 09:00, and no text tells that |

The browser shows 10 or more different time formats. No code of Claire Bible sends e-mail. [code]

### 1.4 Inputs without a zone

`cli.py::_parse_since_timestamp` (a text without an offset is read in the clock of `TZ`), `api/mcp_tools.py` and `store/telemetry.py` (`since` through `datetime.fromisoformat`, the same). Thus the same input selects a different period on servers with a different `TZ`. [code]

## 2. Rules

| ID | Rule |
| :--- | :--- |
| TR1 | The project has no time zone setting. Each container runs in UTC. A stored or sent time is an instant: a number is Unix seconds; a text is RFC 3339 with `Z` and milliseconds, `2026-11-30T13:04:33.215Z` (the time format of RFC 5424 and of the Rauthy log). |
| TR2 | Each log line that Claire Bible collects and keeps has a time with an offset. No program of Claire Bible writes a clock time without an offset, also in record fields and file names. |
| TR3 | A log line that the code of Claire Bible writes has one form in each process and each file: `<time> <LEVEL> [<logger>] <message>`, with the time of TR1. |
| TR4 | For a component whose log does not have an offset, this design records why it cannot follow the standard, and the collection gives each of its lines a TR1 time (Section 3.4). |
| TR5 | A time for a person is shown in the time zone of the account (Section 3.7): the zone that the person selected, else the zone that the browser or the application of that person has. A visitor without an account gets the zone of the browser. The server sends the instant to a browser; the browser formats it. |
| TR6 | Where the server makes the text (Telegram, an exported file), it uses the time zone of the account and puts the offset in the text. When the account has no known zone, the text has no clock time: it gives a duration from now (`expires in 23 hours`). When a clock time is necessary, it is the TR1 text. Section 7 lists the cases. |
| TR7 | A time input without an offset is not guessed. A browser changes the input of a person into an instant before it sends. CLI, API, and MCP read a text without an offset as UTC, and the manual tells that. |
| TR8 | One function in each language makes each form: Python `claire.core.timefmt`, the sidecar `log.ts`, the browser `ClaireTime`. A contract test refuses other calls. |

## 3. Design

### 3.1 Removal of `TZ`

- `.env.example` and `.env.dev.example` lose the `TZ` line. `ops/cb_manuscript.py` loses `_detect_system_timezone`, `_ensure_timezone`, their calls, and the `TZ` lines of the environment that it gives to Compose.
- `docker-compose.yml` gives each service `TZ: "UTC"` as a fixed text in place of `${TZ:-…}`. Reason: the env file of an existing server keeps its line `TZ=Asia/Seoul` (the update does not remove lines of the operator, principle E2), and the Claire services load that file with `env_file`. `environment` has priority over `env_file`, thus the old line has no effect. `claire preflight` tells that the line has no effect and can be removed.
- The Chromium that fetches pages then runs in UTC on each server. A page that prints dates with JavaScript gives the same text on each server. Documents that are already stored do not change.
- No migration of data: the stored times are Unix seconds.

### 3.2 Python module `claire.core.timefmt` (new)

| Function | Result |
| :--- | :--- |
| `utc_text(ts: float) -> str` | TR1 text of Unix seconds. |
| `utc_file_stamp(ts: float) -> str` | `20261130T130433Z` for file and directory names. |
| `parse_instant(text: str) -> float` | Unix seconds of an RFC 3339 text or of Unix seconds as text. A text without an offset is UTC (TR7). |
| `duration_parts(seconds: float) -> tuple[str, int]` | The largest unit and its count (`("hours", 23)`), for the catalog keys of TR6. |
| `UtcFormatter(logging.Formatter)` | Format `%(asctime)s %(levelname)-5s [%(name)s] %(message)s`; `formatTime` gives `utc_text(record.created)`. |
| `configure_process_logging() -> None` | Puts one standard-output handler with `UtcFormatter` on the root logger, level `INFO`, and installs the log scrubber. A second call changes nothing. |

`ops/cb_manuscript.py` cannot import `claire`. It gets its own two functions with the same results (`_utc_text`, `_utc_file_stamp`).

### 3.3 Logs that the code of Claire Bible writes

**Python.**

- `configure_process_logging()` replaces each `logging.basicConfig(level=logging.INFO)` (`api/server.py::run_api`, `telegram/bot.py`, `telegram/supervisor.py`). Thus `docker logs` and the files show the same lines.
- The file handlers of `api.log` and `telegram.log` and `ops/loop_runtime.py::_start_log` use `UtcFormatter`. The stall stamp of `ops/host_runtime.py` uses `utc_text`.
- Uvicorn: `uvicorn_options` gets `"log_config": None`, thus the Uvicorn loggers go to the root handler. [unverified: make sure that the start and error lines of the Uvicorn version in `uv.lock` then have the TR3 form]
- The libraries that use the Python `logging` module (httpx, python-telegram-bot, Scrapling, plugins through `claire.plugin.<id>`) get the form from the root handler without a change.
- A message with more than one line (a traceback) keeps its lines. A line that starts with a TR1 time starts a record.
- A file from before the change keeps its old lines until the rotation removes them. An old line has a space after the date and no `Z`, thus a reader can tell the two forms apart. No migration of log files.

**Fedify sidecar.**

- New `sidecar/fedify/src/log.ts`: `logInfo`, `logWarn`, `logError`. Each writes one TR3 line (`new Date().toISOString()` is TR1) with the logger name `fedify.sidecar`.
- Each `console.error` and `console.warn` of `sidecar/fedify/src/` becomes a call of these functions. The message texts do not change.
- LogTape (the log library of Fedify) gets a configuration at the start of `main.ts`: category `fedify`, lowest level `warning`, one sink that writes TR3 lines. [unverified: read the configuration interface of `@logtape/logtape` 2.4.2 before the work]

### 3.4 Components that Claire Bible does not write

| Component | Time in its log | Offset? | Why, and what the design does |
| :--- | :--- | :--- | :--- |
| Rauthy 0.37.2 | `2026-11-30T02:42:59.215956Z` [measured] | Yes | The log goes to a file (Section 3.8). The time of the lines does not follow a setting. Its e-mail texts use the time zone of the user (Section 3.7). |
| Docker (`json-file`) | Each record has `2026-11-30T13:36:43.367824847Z` (`docker logs --timestamps`) [measured] | Yes | The time when Docker got the line. It is the reference for a program that writes no time. `./cb-manuscript logs` adds `--timestamps`. |
| Edge: nginx 1.30.7 error log | `2026/11/30 13:42:03 [notice] …` [measured] | **No** | See below. |
| Chromium, ffmpeg, yt-dlp, Asciidoctor (child processes) | No time in their lines | No time | They write a diagnostic text, not a log. Where Claire Bible keeps their output, the Python logger that reports the failure gives the TR1 time. |
| Deno runtime (sidecar) | No time in its own lines (a crash trace) | No time | The same: the Docker record gives the time. |

**Why nginx cannot follow the standard.** The error log of nginx has no format setting: `error_log` takes only a target and a level. [unverified: confirm in the nginx documentation of `error_log`] The time text comes from a cached text that nginx makes one time each second in the fixed form `YYYY/MM/DD HH:MM:SS`, in the clock of `TZ`, without an offset. [measured: the line follows `TZ` and has no offset] The access log is different: it has `log_format` and the variable `$time_iso8601`, which has an offset. The syslog target of nginx does not help: it writes the old syslog form (RFC 3164), which has no year and no offset. [unverified: confirm in the nginx documentation of syslog logging] Thus the gap is in the design of nginx (a fixed text for speed, older than RFC 5424), and no setting closes it.

**What the design does for nginx.** The edge runs in UTC (Section 3.1), thus each of its lines is a UTC clock time in a known fixed form. The collection (Section 3.8) changes `YYYY/MM/DD HH:MM:SS` at the start of a line into the TR1 text; this is a change of form without a guess. An nginx line that is read directly with `docker logs` has no `Z`: the Docker record time is next to it.

### 3.5 Records, bundles, and file names

- Structured records keep Unix seconds (`host-*.log`, `loop_*.json`, telemetry rows). No change.
- The manifests and summaries of the Support Bundle, the account-scope bundle, the graph bundle, the graph bundle review, and the account backup use `utc_text` (`…Z` in place of `…+00:00`; the same instant). Each reader of these fields uses `parse_instant`.
- The log files in the bundle are copies, thus they follow Section 3.3.
- New file names use `utc_file_stamp`: the merge checkpoint of `ingest/service.py` and the backup ID of `cb-manuscript` (`cb-20261130T130433Z`). `BACKUP_ID_RE` accepts the old form and the new form; the existing backups keep their names.
- The names of the existing bundle files (`support_bundle_<UTC>_<id8>.tar.zst`) and the bundle IDs do not change: they are already UTC, and `TELEMETRY.md` tells that.
- `scripts/e2e.sh`: the run ID becomes `date -u +%Y%m%dT%H%M%SZ`.

### 3.6 Times in the browser

**`ClaireTime` (new `src/bible/static/js/time.js`).**

| Function | Result |
| :--- | :--- |
| `ClaireTime.dateTime(seconds)` | `Intl.DateTimeFormat(lang, {dateStyle: "medium", timeStyle: "short"})` |
| `ClaireTime.date(seconds)` | `{dateStyle: "medium"}` |
| `ClaireTime.clock(seconds)` | `{timeStyle: "medium"}` |
| `ClaireTime.relative(seconds)` | `Intl.RelativeTimeFormat`, then `date` for more than 30 days (the rule of `syndication_client.js` today) |
| `ClaireTime.dayKey(seconds)` | `YYYY-MM-DD` of the browser zone, for grouping |
| `ClaireTime.zoneText()` | The text of `getBrowserTimezoneInfo` of today |
| `ClaireTime.element(seconds, kind)` | `<time datetime="<TR1>" title="<full date, time, and zone name>">` with the text of `kind` |
| `ClaireTime.upgrade(root)` | Fills each `<time data-claire-time="<kind>">` under `root` |
| `ClaireTime.instant(inputValue)` | Unix seconds of the value of a date or time input field, read in the browser zone (TR7) |

`lang` is `document.documentElement.lang`. The zone is the selected zone of the account when it has one (the page gets it in `data-time-zone` of the root element), else the zone of the browser (`Intl.DateTimeFormat().resolvedOptions().timeZone`). Each browser place of Section 1.3 uses these functions; the files keep no own date function. The two UTC date places (`user_home_ap.js`, `share.html`) then show the date of the reader.

**Server HTML.** `console_ui.py` gets `time_html(seconds, kind)`: `<time datetime="<TR1>" data-claire-time="<kind>"><TR1></time>`. `console_shell.html` and the public templates load `time.js` and call `ClaireTime.upgrade(document)`. The four console places and the date of the last ingest use `time_html`.

**Day and month limits.** The usage ledger and the campaign day keep the UTC day. Where a screen shows such a limit, it shows the instant of the next reset with `ClaireTime.dateTime`.

### 3.7 Time zone of an account (TD6)

**Data** (next schema version of `claire.db`, completes alone; no existing row needs a value).

| Column | Meaning |
| :--- | :--- |
| `accounts.time_zone` | The IANA name that the person selected. `NULL`: automatic. |
| `accounts.time_zone_seen` | The IANA name that a browser of the account reported last. `NULL`: no browser reported one. |

The zone of the account is `time_zone`, else `time_zone_seen`, else none. `claire.core.timefmt` gets `account_zone(account) -> ZoneInfo | None` and `local_text(ts, zone) -> str` (`2026-11-30 22:03 (UTC+09:00)`).

**Automatic recognition.** `ClaireTime` reads the zone of the browser on each page of a signed-in person. When it is different from the `time_zone_seen` that the page has (`data-time-zone-seen`), it sends `PATCH /api/me {"time_zone_seen": "<name>"}` one time. The server accepts a name that `zoneinfo.ZoneInfo` accepts and ignores another name. Thus a person who only signs in gets the correct zone in Telegram and in exports without an action. A person with browsers in two zones gets the zone of the browser that reported last; a selected zone stops that.

**Card `#settings-time-zone` on `/account/profile`** (built with `console_ui.py`, texts through `en` and `ko` catalog keys):

- A switch (`input[type="checkbox"][switch]`) "Automatic". Next to it: the zone that applies now and its offset (for example `Asia/Seoul (UTC+09:00)`).
- With the switch off: one search field with a list of the IANA names. The list comes from `Intl.supportedValuesOf("timeZone")` in the browser; the person types a part of a name (`seoul`) and selects one. The button `.pref-btn-accent` saves it.
- `PATCH /api/me {"time_zone": "<name>" | null}`. A name that `ZoneInfo` refuses gives 400 `invalid_time_zone`. `GET /api/me` gives `time_zone`, `time_zone_seen`, and `time_zone_effective`; agent clients and API clients use the last one to format times for their person.

**Components with a time zone of each user.** After each change of the zone of the account (a selection, or a new `time_zone_seen` while the account is automatic), Claire Bible sends the zone to each component that keeps a time zone of the user:

- Rauthy: the time zone value of the user, through the same `GET` then `PUT /users/{sub}` path that the e-mail sync of `accounts/rauthy_ops.py` uses. [unverified: the field name in the Rauthy 0.37.2 user API; the binary has a `tz` column of the user values and a time zone selector on its account page] A failure of this call does not undo the change in Claire Bible; the next change or the next sign-in sends it again. Claire Bible is the source: a change on the Rauthy account page is replaced at the next send.
- No other component has such a value today (Fedify sidecar, edge, Telegram). A new component with one gets the same send.

**Where the zone of the account is used.**

| Place | Text |
| :--- | :--- |
| Browser pages of a signed-in person | `ClaireTime` with the selected zone; automatic uses the browser zone. |
| Telegram messages | `local_text` with the zone of the account; without a zone, a duration (U1). |
| Exports that a signed-in person asks for (Markdown `date:`, a compiled presentation) | The date in the zone of the account; a date and time has the offset. Without an account or a zone: UTC (U7). |
| Day and month limits | The stored day stays the UTC day. The reset instant is shown in the zone of the account. |

### 3.8 The log directory (TD7, TD8)

**One directory for all logs, outside the data directory.** `cb-manuscript` gets the storage path `CB_LOG_DIR` (in `.env.example`: `./var/log`; in `.env.dev.example`: `./.dev/var/log`), resolved with the data and plugin paths (`resolve_storage`) and given to Compose as an absolute path. `cb-manuscript` makes the directory and its subdirectories with the UID and GID of the services, mode `0750`. Each mount has `create_host_path: false`.

| Subdirectory | Writer | Files | Mount |
| :--- | :--- | :--- | :--- |
| `claire/` | Python services | `api.log`, `telegram.log`, `<name>-loop.log`, `host-<service>.log`, `api-stall.log` (the files of `data/logs/` today, in the form of Section 3.3) | The Claire services mount the whole log directory at `/app/logs`: they write `claire/`, and `api` reads the other subdirectories for the bundle. |
| `fedify/` | Fedify sidecar | `fedify.log` | Only this subdirectory, at `/logs`. `log.ts` writes each line to the standard output and to the file. |
| `edge/` | nginx | `error.log` | Only this subdirectory, at `/logs`. A second `error_log` line in `nginx.conf` with the same level. |
| `rauthy/` | Rauthy | `rauthy.log`, `rauthy.log.<YYYY-MM-DD>`, then `.gz` | Only this subdirectory, at `/app/logs`. See below. |

**Rauthy** (from its documentation, `config/logging.html`). **Not implemented (2026-12-01):** Rauthy 0.37.2, the pinned version, does not have `log_file`, and it stops at start on an unknown key of `[logging]` (`Unknown data in section: 'logging'`). [measured] Rauthy 0.38.0 (2026-11-30) has it, with these differences from the text below: the value `0` of `log_file_keep_for` is refused, `'0s'` turns off the removal; the current file already has the date in its name (`rauthy.log.2026-12-01`), there is no file without a date; the lines have the time `2026-12-01T02:52:19.704987Z` and no color codes. [measured] The upgrade to 0.38.0 changes the storage of Rauthy in one direction (no downgrade). Until the owner decides it, the Rauthy log stays in Docker, `./cb-manuscript logs rauthy` reads Docker, and the subdirectory `rauthy/` and its mount exist without files. `tz_fallback` is in the section `[email.tz_fmt]`, not in `[email]`. [measured] Text of the design: `log_file` makes Rauthy write a rolling log file; the file changes each day (UTC) to `<name>.<YYYY-MM-DD>`; `log_file_keep_for` (default `30d`) removes old files; `log_file_archive_after` compresses them to `.gz`. `config.toml.template` gets `log_file = '/app/logs/rauthy.log'` and `log_file_keep_for = '0'` in `[logging]`: the value `0` stops the removal by Rauthy, because Claire Bible removes the old files by the one setting of the server administrator (below). The events of Rauthy (its audit records) are also written to the log, thus they are in the file.

- With `log_file`, the standard output of Rauthy gets no lines. Thus `./cb-manuscript logs rauthy` shows the end of the file, and the start check of `cb-manuscript` that reads `docker compose logs rauthy` today reads the file.
- [unverified: the time form of the lines in the file, and whether the file has terminal color codes as the standard output has. The first run of TL7 shows this; the bundle removes color codes.]

**Paths in the code.** The Claire services get `CLAIRE_LOG_DIR: "/app/logs"` from `docker-compose.yml`; `Settings.log_dir` is this value. Each use of `data_dir / "logs"` (`api/server.py`, `telegram/bot.py`, `ops/loop_runtime.py`, `ops/host_runtime.py`, `ops/support_bundle.py`) becomes `log_dir / "claire"`. A process on the host (`uv run`) gets `CLAIRE_LOG_DIR` from the env file; no code makes this path from the data directory. The old read paths of the bundle (`data/telegram.log`, `data/api.log`) go away.

**Existing servers.** `./cb-manuscript update` adds `CB_LOG_DIR` to the env file (a new key of the template), makes the directories, and moves each file of `data/logs/` to `claire/` when the target does not have that name. It then removes the empty `data/logs/`. The operator does nothing.

**Bundle.** The Support Bundle collects the last 5000 lines of each file of the four subdirectories, with the masking rules of the log files of today. It reads the current file and, when that has fewer lines, the newest dated files. It changes the time at the start of an nginx line into TR1 (Section 3.4). An nginx line can have the address of a client and a request line: the same masking applies. The standard output of each service except Rauthy stays, thus `docker logs` works as today for them.

**One file for each UTC day.** Each writer starts a new file at 00:00 UTC, and the old file gets the date in its name: `<name>.log.<YYYY-MM-DD>` (the form of Rauthy). The size rules of today (10 MB and 3 old files, 5 MB for `telegram.log` and the host records) go away: a size rule removes lines after an unknown time, and the retention is in days.

| Writer | How |
| :--- | :--- |
| Python services | `TimedRotatingFileHandler(when="midnight", utc=True)` in place of `RotatingFileHandler`. The host records and the stall record use the same day rule; the reader of the host records for the bundle reads the dated files of its period. |
| Fedify sidecar | `log.ts` compares the UTC date before each write and renames the file on a new date. |
| Edge | A script in `/docker-entrypoint.d/` of the edge image renames `error.log` after 00:00 UTC and calls `nginx -s reopen`. |
| Rauthy | Its own daily file. |

**Retention (TD13).**

- The server setting `log_retention_days` (`server_settings` of `claire.db`): a whole number, 0 or more. The migration that adds it writes `92`, thus the value is visible in the database. `0` means no limit: no file is removed.
- Card `#server-log-retention` on `/admin/server` (built with `console_ui.py`, catalog keys in `en` and `ko`): a number field, the text "0: no limit", and the button `.pref-btn-accent`. Only the server administrator sees and changes it. The save goes through the path of the other server settings of that page. A value that is not a whole number of 0 or more gives 400 `invalid_log_retention_days`.
- A change is written to the admin audit records (old value, new value, account).
- The `api` service removes the old files: at its start and one time each day, it reads the setting and removes each dated file of the four subdirectories whose date is more than `log_retention_days` days before the current UTC date. It does not remove a file without a date in its name (the current file of each writer). It writes one log line with the number of removed files.
- A smaller value removes the older files at the next run; the card tells that before the save.
- The files are not compressed in this design.

**Backup (TD10, TD11).** `./cb-manuscript backup` does not include the log directory. An option of the command (`--with-logs`) adds it as a separate part of the backup; a restore of such a backup puts the logs back. No automatic backup of the logs is added.

## 4. What does not change

- Database columns and API fields that are Unix seconds.
- The time fields of ActivityPub, feeds, OPML, the sitemap, JSON-LD, `citation_*` meta, and the S3 signature: programs read them, and they are UTC.
- The level names, the logger names, and the message texts of the logs.
- The names of the current log files.
- The content rules of the bundles (what is masked).
- The Rauthy configuration file.

## 5. Units

| Unit | Work | Check |
| :--- | :--- | :--- |
| TL1 | `claire.core.timefmt`; `configure_process_logging`; the file handlers of `api.log` and `telegram.log`; `loop_runtime`; the stall stamp; Uvicorn `log_config` | Unit test of the I/O: a line of each handler matches `^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z ` and is the UTC instant, also when the test process has `TZ=Asia/Seoul` |
| TL2 | Removal of `TZ`: templates, `cb-manuscript`, `TZ: "UTC"` in `docker-compose.yml` and the devnet, `preflight` note, backup ID, `BACKUP_ID_RE`, `logs --timestamps`, `scripts/e2e.sh` | `scripts/ci.sh`: no `${TZ` in a Compose file. Unit tests: `update` does not write `TZ`; the two ID forms; the argument list of `logs`. In a development container whose env file has `TZ=Asia/Seoul`, `date` gives UTC |
| TL3 | Sidecar `log.ts`, the replacement of `console.*`, the LogTape configuration | Deno test of the line form; the two-sidecar tests stay green |
| TL4 | Bundles and backups: `utc_text` in manifests, `parse_instant` in the readers, the merge checkpoint name | Unit test: each time text of a new manifest ends with `Z`; a reader accepts the old and the new text |
| TL5 | `time.js` (`ClaireTime`), `time_html`, and the replacement in each browser place of Section 1.3 | E2E (through `scripts/e2e.sh`): one console page in two browser zones (`timezoneId` `Asia/Seoul` and `America/New_York`): the `datetime` attribute is the same, the text differs, and each text is the local time |
| TL6 | Account time zone (Section 3.7): schema, `PATCH`/`GET /api/me`, the card, the report of the browser zone, `ClaireTime` with the selected zone, the send to Rauthy | Unit tests of the store and of the Rauthy call (external interface). E2E: a browser in `America/New_York` signs in, the account gets `time_zone_seen`; the person selects `Asia/Seoul` on the card by a search for `seoul`; a console time then shows Seoul time. The card passes `tests/test_console_ui_contract.py` |
| TL6b | Server texts with the zone of the account: Telegram, exports; CLI and inputs after the decisions of Section 7 | Unit tests of `local_text`, `duration_parts`, `parse_instant`; one bot test of the bundle list text with and without a zone |
| TL7 | The log directory (Section 3.8): `CB_LOG_DIR`, `CLAIRE_LOG_DIR`, the mounts, the move of `data/logs/`, the sidecar file, the edge file, the Rauthy `log_file`, `cb-manuscript logs rauthy`, the daily files of each writer, the bundle collection and the nginx time change, `backup --with-logs` | Unit tests: the move of the old files (two runs give the same result), the daily change of the Python files, the nginx time change, the bundle collection of the four subdirectories, the backup with and without the option. Deno test of the daily change of the sidecar file. One run of the development stack in which each subdirectory gets a line; this run answers the two unverified items of Rauthy |
| TL7b | Retention: the setting, the migration, the card on `/admin/server`, the audit record, the removal task | Unit test of the removal with files of different dates for the values 92, 1, and 0. E2E: the server administrator changes the value on the card, and a file that is older than the new value is removed after the run of the task; another account does not see the card |
| TL8 | Contract test `tests/test_time_contract.py` | Refuses in `src/`, `ops/`, `sidecar/fedify/src/`: `%(asctime)s` outside `timefmt`, `time.localtime(`, `datetime.now()` and `fromtimestamp(` without a zone, `.astimezone()` without an argument, `strftime` on a local clock, `console.log/warn/error` in the sidecar source, `toLocaleString(`/`toLocaleDateString(`/`toLocaleTimeString(`/`toISOString().slice` on a date outside `time.js`, and `TZ` in the templates and Compose files except the fixed `TZ: "UTC"` |

Order: TL1, TL2, TL3, TL4, TL5, TL6, TL6b, TL7, TL7b, TL8. TL8 is last because it refuses the old code.

## 6. Known limits

- An nginx line that is read directly from Docker has no `Z` (Section 3.4).
- The compose services have no `logging` option, thus the Docker `json-file` log has no size limit and Docker removes it with the container. The kept copy is the file of Section 3.8. With `log_file`, Rauthy writes nothing to Docker.
- With the retention `0`, or with many lines in one day, the log directory has no size limit. The files are not compressed.
- The removal runs in the `api` service: while that service does not run, no file is removed.
- A person who uses only Telegram and never opens a page has no zone until a browser reports one or the person selects one: the texts then give durations.

## 7. Cases without a time zone of the reader

In these cases no browser formats the time. The rows with "Decided" follow the owner decisions. TD9 accepted the proposals of the agent for the other rows.

| ID | Case | Where now | Proposal |
| :--- | :--- | :--- | :--- |
| U1 | Telegram messages. The Bot API gives the language of a person, not the time zone. | Two bundle lists of `telegram/bot.py` (expiry) | Decided (TD5, TD6): `local_text` with the zone of the account. An account without a zone gets a duration from now ("expires in 23 hours"), with catalog keys in `en` and `ko`. |
| U2 | Push notification texts. The server writes the text; the device shows it later. | No push text has a time today. [code] | Decided (TD9): no clock time and no duration in the text (a late message makes a duration wrong). The text names the event, and the page that opens shows the time. |
| U3 | HTML before the script runs, and readers without scripts (search engines, link previews). | Console and public pages | The TR1 text inside `<time datetime>`: clear and marked. `ClaireTime.upgrade` replaces it for a person. |
| U4 | CLI text. The command runs in a container for an operator, not for an account. | `cli.py` (3 places), `ops/status.py` | Decided (TD9): the TR1 text in text mode and in `--json` mode, and a duration where it helps ("last received 5 minutes ago"). `cli.py::_format_local_iso` then gives TR1. |
| U5 | Agent clients, MCP tools, and API clients. | Tool results and JSON | The instant (Unix seconds or TR1). The client program or the agent changes it for its person. No change. |
| U6 | A time input without an offset from CLI, API, or MCP (`--since 2026-11-01`). | Section 1.4 | Decided (TD9): read as UTC (TR7), and `COMMANDS.md` and the tool descriptions tell that. Programs send these inputs, and one meaning on each server is more important than the zone of an account. Other option: refuse the input and ask for an offset (principle C1). |
| U7 | Files that leave the server: Markdown export (`date:`), a compiled presentation, a downloaded bundle or backup. | `markdown_export.py` (UTC date), file names | Decided (TD6): an export for a signed-in person uses the zone of the account. Without an account or a zone, a date is the UTC date and a date and time is TR1. File names and bundle contents stay TR1: operators and programs read them. `:revdate:` of a document is the publication date of its source, not a server time: no change. |
| U8 | E-mail from Rauthy (for example a password reset with an expiry). Claire Bible sends no e-mail. | Rauthy `[email.tz_fmt]`, `tz_fallback` | Decided: Rauthy formats the time of an e-mail in the time zone of the user and prints the zone (`%Z` in each default format); a user without a zone gets `tz_fallback`, default `UTC`. [from the Rauthy reference configuration] Section 3.7 sends the zone of the account to Rauthy, thus the e-mail follows the account. `config.toml.template` sets `tz_fallback = 'UTC'` as a visible line. |
| U9 | A "day" for a limit or a count (usage day, campaign day). The server has no zone, and a day of each account would make the limit different for each account. | `usage_ledger.py`, `campaign.py` | Decided (TD9): the UTC day stays, and the reset instant is shown in the zone of the account (browser, or `local_text` in Telegram). |
| U10 | Posts and notes on other servers of the federation. | ActivityPub `published` | The instant in UTC; the other server formats it. No change. |
| U11 | The operator who reads logs and bundles. | Files | TR1. A log viewer changes the zone when the operator wants that. |

## 8. Owner decisions (2026-11-30 and 2026-12-01)

| ID | Decision |
| :--- | :--- |
| TD1 | The project has no `TZ`. (This replaces the earlier decisions of the same day about a `TZ` environment variable.) |
| TD2 | Each log that Claire Bible collects and keeps for audit has an offset. |
| TD3 | For a component that does not have an offset, find why it cannot follow the international standard. |
| TD4 | A time for a person uses the time zone that is set in the browser or the application of that person. |
| TD5 | The cases without a time zone of the reader are decided together. An expiry (for example of a bundle) can be given as a duration from now. |
| TD6 | Each person gets the automatic recognition as the default, and can search and select a time zone in the profile settings. The selected value goes to each component that has a time zone of each user, such as Rauthy. This also solves cases such as the Markdown export. |
| TD7 | The logs that Claire Bible collects and keeps for audit follow option A where possible: each component writes a file, and the bundle collects it. |
| TD8 | The logs go to one log directory that is separate from the data directory. Rauthy writes its log file by its own settings (`config/logging.html`). |
| TD9 | The open cases of Section 7 follow the proposals of the agent (U2, U4, U6, U9), and U8 follows the Rauthy documentation. |
| TD10 | The logs are an option of a backup, not a fixed part. |
| TD11 | No automatic backup function for the logs. |
| TD12 | The time text has milliseconds. |
| TD13 | The server administrator sets the retention period of the audit logs in the web interface. The default is 92 days. `0` means no limit. |

## 9. Documents to change with the work

- `TELEMETRY.md` §3: the form of the log lines, the log directory, the collected set (the sidecar leaves the list "Not in the bundle").
- `OPERATIONS.md`, `ENVIRONMENT_VARIABLES.md`, `DATA_STORE_LAYOUT_DESIGN.md` or its implementation document: `CB_LOG_DIR` and the layout of the log directory.
- `ACCOUNTS.md`, `API_HTTP_CONTRACT.md`, `SCHEMA_VERSIONING.md`: the time zone of an account.
- `GLOSSARY.md`: "계정 시간대 (time zone of an account)".
- `OPERATIONS.md`, `ENVIRONMENT_VARIABLES.md` §2.1, `.env.example`, `.env.dev.example`: removal of `TZ`.
- `PRINCIPLES.md` E2: the example "타임존" in the list of kept values goes away.
- `WEBUI.md`: `ClaireTime` and `time_html`.
- `COMMANDS.md`: the time form of the CLI output, the rule for an input without an offset, `logs --timestamps`.
- `API_AND_MCP_GUIDE.md`: the rule for an input without an offset.
- `PRINCIPLES.md`: TR1 to TR8 can become one principle after the owner reads this design.

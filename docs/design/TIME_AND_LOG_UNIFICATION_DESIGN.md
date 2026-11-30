# One time standard for logs, records, and people (`TIME_AND_LOG_UNIFICATION_DESIGN`)

- **Status**: Proposal, not implemented (2026-11-30). The selections of Section 7 wait for the owner.
- **Owner request (2026-11-30)**: Rauthy writes its log in UTC with an offset mark, thus its time is clear. Make each log that Claire Bible writes follow the same standard. Remove the time zone confusion of the people who use the server. The bundles, the sidecars, and each tool that Claire Bible uses must follow one log and time zone standard.
- **Related**: [`TELEMETRY.md`](../implementation/TELEMETRY.md) §3 (Support Bundle, worker loops, host records), [`OPERATIONS.md`](../implementation/OPERATIONS.md) (environment backfill), [`ENVIRONMENT_VARIABLES.md`](../implementation/ENVIRONMENT_VARIABLES.md) §2.1 (`TZ`), [`ACCOUNT_PREFERRED_LANGUAGES_DESIGN.md`](ACCOUNT_PREFERRED_LANGUAGES_DESIGN.md) (the pattern "account value, else server value").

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

The browser shows 10 or more different time formats. No code sends e-mail. [code]

## 2. Rules

| ID | Rule |
| :--- | :--- |
| TR1 | A stored or sent time is an instant in UTC. A number is Unix seconds. A text is RFC 3339 with `Z` and milliseconds: `2026-11-30T13:04:33.215Z`. This is the time format of RFC 5424 and of the Rauthy log. |
| TR2 | No program writes a clock time without an offset. This applies to log lines, record fields, and file names. |
| TR3 | A log line of Claire Bible has one form in each process and each file: `<time> <LEVEL> [<logger>] <message>`. The time is TR1. It does not change with `TZ`. |
| TR4 | A tool with a fixed log format that Claire Bible cannot change runs with the UTC clock. The time of the Docker log record (`docker logs --timestamps`, RFC 3339 UTC) is the reference for the standard output of each container. |
| TR5 | A time that a person reads in a browser is in the time zone of that browser and in the format of the interface language. The server sends the instant. The server does not send a formatted local time. |
| TR6 | A time that a person reads without a browser (Telegram, CLI text) has the offset in the text. Its zone is the server time zone. |
| TR7 | The server time zone is the value of `TZ`: one IANA name. It is only for TR6 and for the browser that fetches pages. Logs, records, and limits do not use it. |
| TR8 | One function in each language makes each form: Python `claire.core.timefmt`, the sidecar `log.ts`, the browser `ClaireTime`. A contract test refuses other calls. |

## 3. Design

### 3.1 Python module `claire.core.timefmt` (new)

| Function | Result |
| :--- | :--- |
| `utc_text(ts: float) -> str` | TR1 text of Unix seconds. |
| `utc_file_stamp(ts: float) -> str` | `20261130T130433Z` for file and directory names. |
| `UtcFormatter(logging.Formatter)` | Format `%(asctime)s %(levelname)-5s [%(name)s] %(message)s`; `formatTime` gives `utc_text(record.created)`. |
| `configure_process_logging() -> None` | Puts one standard-output handler with `UtcFormatter` on the root logger, level `INFO`, and installs the log scrubber. A second call changes nothing. |
| `server_time_zone() -> ZoneInfo` | `ZoneInfo(os.environ["TZ"])`. An absent, empty, or invalid value raises `ServerTimeZoneError` with the value in the message. |
| `local_text(ts: float, zone: ZoneInfo) -> str` | TR6 text: `2026-11-30 22:03 (UTC+09:00)`. |

`ops/cb_manuscript.py` cannot import `claire`. It gets its own two functions with the same results (`_utc_text`, `_utc_file_stamp`).

### 3.2 Python logs

- `configure_process_logging()` replaces each `logging.basicConfig(level=logging.INFO)` (`api/server.py::run_api`, `telegram/bot.py`, `telegram/supervisor.py`). Thus `docker logs` and the files show the same lines.
- The file handlers of `api.log` and `telegram.log` use `UtcFormatter`.
- `ops/loop_runtime.py::_start_log` uses `UtcFormatter` (now seconds; then milliseconds and the level).
- `ops/host_runtime.py`: the stall stamp uses `utc_text`.
- Uvicorn: `uvicorn_options` gets `"log_config": None`, thus the Uvicorn loggers go to the root handler. [unverified: make sure that the start and error lines of the Uvicorn version in `uv.lock` then have the TR3 form]
- The libraries that use the Python `logging` module (httpx, python-telegram-bot, Scrapling, plugins through `claire.plugin.<id>`) get the form from the root handler without a change.
- A message with more than one line (a traceback) keeps its lines. A line that starts with a TR1 time starts a record.
- A file from before the change keeps its old lines until the rotation removes them. An old line has a space after the date and no `Z`, thus a reader can tell the two forms apart. No migration of log files.

### 3.3 Fedify sidecar

- New `sidecar/fedify/src/log.ts`: `logInfo`, `logWarn`, `logError`. Each writes one TR3 line (`new Date().toISOString()` is TR1) with the logger name `fedify.sidecar`. `logInfo` writes to the standard output; the others write to the standard error.
- Each `console.error` and `console.warn` of `sidecar/fedify/src/` becomes a call of these functions. The message texts do not change.
- LogTape (the log library of Fedify) gets a configuration at the start of `main.ts`: category `fedify`, lowest level `warning`, one sink that writes TR3 lines. Thus the messages of the Fedify library also show. [unverified: read the configuration interface of `@logtape/logtape` 2.4.2 before the work]
- `docker-compose.yml`: `TZ: "UTC"` for the `fedify` service. The sidecar shows no time to a person.

### 3.4 Edge, Rauthy, and other tools

| Tool | Decision |
| :--- | :--- |
| Edge (nginx) | `TZ: "UTC"` in `docker-compose.yml`. The format of the nginx error log is fixed (`YYYY/MM/DD HH:MM:SS`), thus the line has no `Z`: this is the one known exception of TR2, and TR4 covers it. `access_log off` stays. |
| Rauthy | `TZ: "UTC"` in `docker-compose.yml` in place of `${TZ:-Asia/Seoul}`. The log is already TR1 with microseconds. The pages of Rauthy use the browser zone. [unverified: the binary contains local-time code (`chrono`, `iana-time-zone`); find what it formats before the change, for example the text of an e-mail] |
| Docker | `./cb-manuscript logs` adds `--timestamps` when the arguments do not have it. Each line of each service then starts with the Docker time (RFC 3339, UTC). This also covers the programs that write without a time: Chromium, ffmpeg, yt-dlp, Asciidoctor, and each `print` of the worker loops. |
| Devnet nginx (`ops/dev/devnet`) | `TZ: "UTC"`, the same as the edge. |
| `scripts/e2e.sh` | The run ID becomes `date -u +%Y%m%dT%H%M%SZ`. |

### 3.5 Records, bundles, and file names

- Structured records keep Unix seconds (`host-*.log`, `loop_*.json`, telemetry rows). No change.
- The manifests and summaries of the Support Bundle, the account-scope bundle, the graph bundle, the graph bundle review, and the account backup use `utc_text` (`…Z` in place of `…+00:00`). The two texts are the same instant in RFC 3339. `telegram/bot.py` reads `expires_at` with `datetime.fromisoformat`, which reads `Z`.
- The Support Bundle manifest gets `time`: `{"log_time": "utc", "server_time_zone": <value of TZ or null>, "created_at": <TR1>}`. A person who reads the bundle then knows the zone of the server without a question to the operator.
- The log files in the bundle are copies, thus they follow Section 3.2.
- New file names use `utc_file_stamp`: the merge checkpoint of `ingest/service.py` and the backup ID of `cb-manuscript` (`cb-20261130T130433Z`). `BACKUP_ID_RE` accepts the old form and the new form; the existing backups keep their names.
- The names of the existing bundle files (`support_bundle_<UTC>_<id8>.tar.zst`) and the bundle IDs do not change: they are already UTC, and `TELEMETRY.md` tells that.

### 3.6 The server time zone (`TZ`)

- **Which source.** `TZ` in `.env` is the one source. A container cannot read `timedatectl` of the host, and `timedatectl` exists only on a Linux host with systemd. The host is read one time, by `cb-manuscript`, to fill an empty `TZ`; the result is written to `.env`, where the operator can see and change it.
- **Detection** (`_detect_system_timezone`): (1) the target of the link `/etc/localtime` after `zoneinfo/`; (2) `/etc/timezone`; (3) `timedatectl show -p Timezone --value` when the command exists. The first value that `zoneinfo.ZoneInfo` accepts is the result. The step that gives an abbreviation goes away. The step that reads `TZ` of the process stays first, with the same check. No result: `cb-manuscript` does not write `TZ` and tells the operator to set it (no silent `UTC`).
- **Repair of a wrong value that the tool wrote.** When `TZ` in `.env` is not an IANA name and the detected zone has that text as its abbreviation now (`KST` for `Asia/Seoul`), `./cb-manuscript update` replaces it with the detected name and reports the change. Another invalid value stays (principle E2), and the report names it.
- **Use.** `claire preflight` gives a finding for an invalid or empty `TZ`. The server starts. A TR6 text of such a server is the TR1 text (UTC with `Z`): it is correct and marked, and the finding tells why.
- **Compose.** The Claire services (`api`, `bot`, `refresh`, `recover`, `expand`) keep `TZ: "${TZ:-}"`. The Chromium that fetches pages uses it: a page that prints dates with JavaScript then prints them in the server time zone. This is the behavior of today and does not change.
- `/admin/server` shows the server time zone as a status line (not a form: the value is in `.env`).

### 3.7 Times that people read

**Browser: `ClaireTime` (new `src/bible/static/js/time.js`).**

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

`lang` is `document.documentElement.lang`. Each place of Section 1.3 in the browser uses these functions; the files keep no own date function. The two UTC date places (`user_home_ap.js`, `share.html`) then show the date of the reader.

**Server HTML.** `console_ui.py` gets `time_html(seconds, kind)`: `<time datetime="<TR1>" data-claire-time="<kind>"><TR1></time>`. `console_shell.html` and the public templates load `time.js` and call `ClaireTime.upgrade(document)`. Without JavaScript the person reads the TR1 text, which is clear. The four console places and the date of the last ingest use `time_html`. Machine data in HTML (`citation_*` meta, JSON-LD, the sitemap, feeds, ActivityPub) stays UTC text: programs read it.

**Telegram.** The two bundle lists use `local_text(ts, server_time_zone())`: date, time, and offset.

**CLI.** Text output uses RFC 3339 with the offset of the server time zone (`cli.py::_format_local_iso` does this today); `--json` output uses TR1. The three places of `cli.py` and `ops/status.py` change.

### 3.8 Day and month limits

The usage ledger and the campaign day keep the UTC day: the stored keys do not change and the limit is the same for each server. Where a screen shows a day or month limit, it shows the instant of the next reset with `ClaireTime.dateTime`, thus a reader in Korea sees `09:00`. Selection S2 gives the other option.

## 4. What does not change

- Database columns and API fields that are Unix seconds.
- The time fields of ActivityPub, feeds, OPML, the sitemap, JSON-LD, and the S3 signature.
- The level names, the logger names, and the message texts of the logs.
- The rotation sizes and the file names of the logs.
- The content rules of the bundles (what is collected, what is masked).
- The Rauthy configuration file. Rauthy keeps its own `tz` value of each user for its own pages; Claire does not read or write it.

## 5. Units

| Unit | Work | Check |
| :--- | :--- | :--- |
| TL1 | `claire.core.timefmt`; `configure_process_logging`; the file handlers of `api.log` and `telegram.log`; `loop_runtime`; the stall stamp; Uvicorn `log_config` | Unit test of the I/O: with `TZ=Asia/Seoul`, a line of each handler matches `^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z ` and is the UTC instant |
| TL2 | Sidecar `log.ts`, the replacement of `console.*`, the LogTape configuration | Deno test of the line form; the two-sidecar tests stay green |
| TL3 | `docker-compose.yml` and devnet: `TZ: "UTC"` for `fedify`, `edge`, `rauthy`; `cb-manuscript logs --timestamps`; `scripts/e2e.sh` | `scripts/ci.sh` Compose check; unit test of the argument list of `logs` |
| TL4 | `cb-manuscript`: detection, repair of `KST`, no silent `UTC`, backup ID, `BACKUP_ID_RE`; `claire preflight` finding; `.env.example` and the documents | Unit tests of the detection with file fixtures (link, `/etc/timezone`, abbreviation, no result) and of the two ID forms |
| TL5 | Bundles and backups: `utc_text` in manifests, `time` in the Support Bundle manifest, the merge checkpoint name | Unit test: each time text of a new manifest ends with `Z`; `telegram/bot.py` reads the new `expires_at` |
| TL6 | `time.js` (`ClaireTime`), `time_html`, and the replacement in each place of Section 1.3 | E2E (through `scripts/e2e.sh`): one console page in two browser zones (`timezoneId` `Asia/Seoul` and `America/New_York`): the `datetime` attribute is the same, the text differs, and each text is the local time |
| TL7 | Telegram texts, CLI texts, `/admin/server` status line | Unit test of `local_text`; one bot test of the bundle list text |
| TL8 | Contract test `tests/test_time_contract.py` | Refuses in `src/`, `ops/`, `sidecar/fedify/src/`: `%(asctime)s` outside `timefmt`, `time.localtime(`, `datetime.now()` and `fromtimestamp(` without a zone, `strftime` on a local clock, `console.log/warn/error` in the sidecar source, and `toLocaleString(`/`toLocaleDateString(`/`toLocaleTimeString(`/`toISOString().slice` on a date outside `time.js` |

Order: TL1, TL4, TL3, TL2, TL5, TL6, TL7, TL8. Each unit can go in alone; TL8 is last because it refuses the old code.

## 6. Known limits

- An nginx error line has no `Z` (Section 3.4).
- The standard output of a program without a time (Chromium, ffmpeg, yt-dlp, the `print` lines of the worker loops) has a time only from Docker. The worker loops also have the file copy with the time.
- The standard output of the Fedify sidecar is not in the Support Bundle (`TELEMETRY.md`, "Not in the bundle"). This design changes its form, not its collection (selection S3).
- The compose services have no `logging` option, thus the Docker `json-file` log has no size limit. This is not a time subject and is not in this design.

## 7. Selections for the owner

| ID | Question | Options | Proposal |
| :--- | :--- | :--- | :--- |
| S1 | Zone of the Telegram and CLI texts | **A.** The server time zone with the offset in the text. **B.** A time zone of each account (`accounts.time_zone`, card on `/account/profile`, else the server time zone), the same pattern as the preferred languages. | A. The text is clear with the offset, and only two Telegram texts have a time. B is a schema change for those two texts. |
| S2 | Day and month limits | **A.** Keep the UTC day and show the next reset instant. **B.** Use the day of the server time zone (the stored keys change, and a change of `TZ` moves the limit). | A |
| S3 | Sidecar log in the Support Bundle | **A.** Not collected (today). **B.** The sidecar also writes `data/fedify/logs/fedify.log` (a directory that it can write), and the bundle collects the last 5000 lines. | B, as a separate unit after TL2: it removes a gap of the bundle, but it is new collection, thus the owner decides. |
| S4 | Milliseconds or microseconds | **A.** Milliseconds for the lines of Claire Bible (the precision that the sidecar has). **B.** Microseconds, the same digits as Rauthy; the sidecar adds `000`. | A |

## 8. Documents to change with the work

- `TELEMETRY.md` §3: the form of the log lines, the `time` field of the manifest.
- `OPERATIONS.md` and `ENVIRONMENT_VARIABLES.md` §2.1: the meaning of `TZ` (TR7), the detection order, the repair, `TZ: "UTC"` of the three services.
- `.env.example`: the comment of `TZ`.
- `WEBUI.md`: `ClaireTime` and `time_html`.
- `COMMANDS.md`: the time form of the CLI text and of `--json`; `logs --timestamps`.
- `GLOSSARY.md`: "서버 타임존 (server time zone)".
- `PRINCIPLES.md`: no change proposed. TR1 to TR8 can become one principle after the owner reads this design.

// Log lines of the sidecar (TIME_AND_LOG_UNIFICATION_DESIGN.md rules TR1 and TR3, Sections 3.3 and 3.8).
//
// Each line has the form `<time> <LEVEL> [<logger>] <message>`. The time is RFC 3339 in UTC with `Z` and milliseconds.
// The level names are the names of the Python services (`INFO`, `WARNING`, `ERROR`), padded to 5 characters like `%(levelname)-5s`.
// A line goes to the standard output (INFO and lower) or to the standard error (WARNING and higher), and also to the log file when main.ts opens one.
// The log file changes at 00:00 UTC: the old file gets the name `<file>.<YYYY-MM-DD>` with the UTC day of its lines.
// This module is the only writer of log lines in `src/`. It does not use `console`.

import { AsyncLocalStorage } from "node:async_hooks";
import { configureSync, type LogLevel, type LogRecord, sanitizeControlSequences } from "@logtape/logtape";

// The logger name of the lines that the code of the sidecar writes.
export const SIDECAR_LOGGER = "fedify.sidecar";
// The environment variable that gives the path of the log file. Compose sets `/logs/fedify.log`.
export const LOG_FILE_VARIABLE = "CLAIRE_FEDIFY_LOG_FILE";

export type LevelName = "TRACE" | "DEBUG" | "INFO" | "WARNING" | "ERROR" | "CRITICAL";

// The LogTape levels with the names of the Python levels. Python has no TRACE level: the name stays.
const LEVEL_NAMES: Record<LogLevel, LevelName> = {
  trace: "TRACE",
  debug: "DEBUG",
  info: "INFO",
  warning: "WARNING",
  error: "ERROR",
  fatal: "CRITICAL",
};

const STDOUT_LEVELS: ReadonlySet<LevelName> = new Set(["TRACE", "DEBUG", "INFO"]);
const encoder = new TextEncoder();

// One log line without the line end.
export function formatLine(time: Date, level: LevelName, logger: string, message: string): string {
  return `${time.toISOString()} ${level.padEnd(5)} [${logger}] ${message}`;
}

// The UTC day of a time, `YYYY-MM-DD`.
export function utcDay(time: Date): string {
  const two = (value: number) => String(value).padStart(2, "0");
  return `${time.getUTCFullYear()}-${two(time.getUTCMonth() + 1)}-${two(time.getUTCDate())}`;
}

function writeAll(target: { writeSync(data: Uint8Array): number }, data: Uint8Array): void {
  let written = 0;
  while (written < data.length) written += target.writeSync(data.subarray(written));
}

// The log file of one writer with one file for each UTC day.
export class DailyLogFile {
  readonly path: string;
  #file: Deno.FsFile | null = null;
  // The UTC day of the lines in the open file.
  #day = "";
  #errorReported = false;

  constructor(path: string) {
    this.path = path;
  }

  // Writes one line. The UTC day of `time` selects the file. An error does not stop the caller: the first error of a sequence goes to the standard error one time.
  write(line: string, time: Date): void {
    const day = utcDay(time);
    try {
      if (this.#file === null) this.#open(day);
      if (day !== this.#day) this.#rotate(day);
      writeAll(this.#file!, encoder.encode(`${line}\n`));
      this.#errorReported = false;
    } catch (error) {
      this.#close();
      if (!this.#errorReported) {
        this.#errorReported = true;
        writeAll(Deno.stderr, encoder.encode(`${formatLine(new Date(), "ERROR", SIDECAR_LOGGER, `log file ${this.path} write failed: ${(error as Error).name}: ${(error as Error).message}`)}\n`));
      }
    }
  }

  close(): void {
    this.#close();
  }

  // Opens the file for appends. A file that exists keeps the day of its last change: a file from an earlier day gets its dated name at the next write.
  #open(day: string): void {
    let fileDay = day;
    try {
      const mtime = Deno.statSync(this.path).mtime;
      if (mtime !== null) fileDay = utcDay(mtime);
    } catch (error) {
      if (!(error instanceof Deno.errors.NotFound)) throw error;
    }
    this.#file = Deno.openSync(this.path, { append: true, create: true, mode: 0o640 });
    this.#day = fileDay;
  }

  // Gives the open file the name of its day and opens a new file. When a file with that name exists, the lines go to the end of it.
  #rotate(day: string): void {
    const dated = `${this.path}.${this.#day}`;
    this.#close();
    let exists = true;
    try {
      Deno.statSync(dated);
    } catch (error) {
      if (!(error instanceof Deno.errors.NotFound)) throw error;
      exists = false;
    }
    if (exists) {
      Deno.writeFileSync(dated, Deno.readFileSync(this.path), { append: true });
      Deno.removeSync(this.path);
    } else {
      Deno.renameSync(this.path, dated);
    }
    this.#file = Deno.openSync(this.path, { append: true, create: true, mode: 0o640 });
    this.#day = day;
  }

  #close(): void {
    if (this.#file !== null) {
      try {
        this.#file.close();
      } catch {
        // The file is closed already.
      }
    }
    this.#file = null;
  }
}

let logFile: DailyLogFile | null = null;

// Sets the log file that gets each line in addition to the standard streams. `null` stops the file. Tests use this function.
export function setLogFile(file: DailyLogFile | null): void {
  logFile?.close();
  logFile = file;
}

// Opens the log file of CLAIRE_FEDIFY_LOG_FILE. Without the variable, or without the permission to read it, the sidecar writes no log file and tells that in one WARNING line.
export function openLogFileFromEnvironment(): void {
  if (Deno.permissions.querySync({ name: "env", variable: LOG_FILE_VARIABLE }).state !== "granted") {
    logWarn(`the sidecar writes no log file: the process has no permission to read ${LOG_FILE_VARIABLE}`);
    return;
  }
  const path = Deno.env.get(LOG_FILE_VARIABLE);
  if (!path) {
    logWarn(`the sidecar writes no log file: ${LOG_FILE_VARIABLE} is not set`);
    return;
  }
  setLogFile(new DailyLogFile(path));
}

// Writes one line to its standard stream and to the log file. `time` is the time of the event.
export function writeLogLine(level: LevelName, logger: string, message: string, time: Date): void {
  const line = formatLine(time, level, logger, message);
  writeAll(STDOUT_LEVELS.has(level) ? Deno.stdout : Deno.stderr, encoder.encode(`${line}\n`));
  logFile?.write(line, time);
}

export function logInfo(message: string): void {
  writeLogLine("INFO", SIDECAR_LOGGER, message, new Date());
}

export function logWarn(message: string): void {
  writeLogLine("WARNING", SIDECAR_LOGGER, message, new Date());
}

export function logError(message: string): void {
  writeLogLine("ERROR", SIDECAR_LOGGER, message, new Date());
}

// A value in a LogTape message can come from another server: control characters and line ends are escaped, thus one record is one line.
function renderValue(value: unknown): string {
  const text = typeof value === "string" ? value : Deno.inspect(value, { colors: false, compact: true, breakLength: Infinity });
  return sanitizeControlSequences(text, { newlines: "escape", sgr: "escape" });
}

// The server actor (an Application, as the instance actor of other software) has no collections. Fedify warns about each configured collection that an actor document does not have, at each read; the knowledge self-check reads the server actor each 30 s, so these warnings filled 40 % of the log. A personal actor has all its collections, so only the server actor gives them.
const SERVER_ACTOR_COLLECTION_WARNING = /^You configured an? [a-z ]+ collection dispatcher, but the actor does not have an? [A-Za-z]+ property\./;

// The LogTape sink (configured in main.ts): the logger name is the category, joined with dots like a Python logger name.
export function logtapeSink(record: LogRecord): void {
  if (record.category.join(".") === "fedify.federation.actor" && typeof record.message[0] === "string" && SERVER_ACTOR_COLLECTION_WARNING.test(record.message[0])) return;
  let message = "";
  record.message.forEach((part, index) => {
    message += index % 2 === 0 ? String(part) : renderValue(part);
  });
  writeLogLine(LEVEL_NAMES[record.level], record.category.join("."), message, new Date(record.timestamp));
}

// LogTape is the log library of Fedify. Fedify writes with the category `fedify` and its subcategories; records of level `warning` and higher go to `logtapeSink`.
// The meta logger of LogTape (errors of the logging itself) uses the same sink and level. Without its configuration LogTape writes it with `console` in another form.
export function configureLogTape(): void {
  configureSync({
    // Fedify writes its records with implicit contexts. Without a context storage the meta logger warns at each such record.
    contextLocalStorage: new AsyncLocalStorage(),
    sinks: { claire: logtapeSink },
    loggers: [
      { category: "fedify", sinks: ["claire"], lowestLevel: "warning" },
      { category: ["logtape", "meta"], sinks: ["claire"], lowestLevel: "warning" },
    ],
  });
}

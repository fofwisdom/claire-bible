// The log lines and the log file of the sidecar (TIME_AND_LOG_UNIFICATION_DESIGN.md rules TR1 and TR3, Section 3.8, units TL3 and TL7).
// The test task permits writes only in `.test_tmp/` of the sidecar directory. Each test removes its files.

import assert from "node:assert/strict";
import { getLogger, resetSync, withContext } from "@logtape/logtape";
import { configureLogTape, DailyLogFile, logError, logInfo, logWarn, openLogFileFromEnvironment, setLogFile, writeLogLine } from "../src/log.ts";

const LINE = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z (INFO |WARNING|ERROR) \[/;
const TMP_ROOT = ".test_tmp";

type Stream = { writeSync(data: Uint8Array): number };

// Runs `fn` and gives the text that it writes to the standard output and to the standard error. The streams do not get the text.
function capture(fn: () => void): { stdout: string; stderr: string } {
  const decoder = new TextDecoder();
  const out: Record<"stdout" | "stderr", string> = { stdout: "", stderr: "" };
  const streams: Array<["stdout" | "stderr", Stream]> = [["stdout", Deno.stdout], ["stderr", Deno.stderr]];
  const originals = streams.map(([, stream]) => stream.writeSync);
  for (const [name, stream] of streams) {
    stream.writeSync = (data: Uint8Array) => {
      out[name] += decoder.decode(data);
      return data.length;
    };
  }
  try {
    fn();
  } finally {
    streams.forEach(([, stream], index) => (stream.writeSync = originals[index]));
  }
  return out;
}

function withTempDir(fn: (dir: string) => void): void {
  Deno.mkdirSync(TMP_ROOT, { recursive: true });
  const dir = Deno.makeTempDirSync({ dir: TMP_ROOT });
  try {
    fn(dir);
  } finally {
    setLogFile(null);
    Deno.removeSync(dir, { recursive: true });
    try {
      Deno.removeSync(TMP_ROOT);
    } catch {
      // Another test uses the directory.
    }
  }
}

function lines(path: string): string[] {
  return Deno.readTextFileSync(path).split("\n").filter((line) => line !== "");
}

Deno.test("each log function writes one line of the TR3 form to its stream and to the log file", () => {
  withTempDir((dir) => {
    const path = `${dir}/fedify.log`;
    setLogFile(new DailyLogFile(path));
    const before = Date.now();
    const out = capture(() => {
      logInfo("sidecar started");
      logWarn("inbox activity Follow rejected: blocked");
      logError("heartbeat failed: connection refused");
    });
    const after = Date.now();
    const written = lines(path);
    assert.equal(written.length, 3);
    assert.deepEqual(out.stdout.trimEnd().split("\n"), written.slice(0, 1));
    assert.deepEqual(out.stderr.trimEnd().split("\n"), written.slice(1));
    for (const line of written) {
      assert.match(line, LINE);
      const time = Date.parse(line.slice(0, 24));
      assert.ok(before <= time && time <= after, line);
    }
    assert.ok(written[0].endsWith(" INFO  [fedify.sidecar] sidecar started"), written[0]);
    assert.ok(written[1].endsWith(" WARNING [fedify.sidecar] inbox activity Follow rejected: blocked"), written[1]);
    assert.ok(written[2].endsWith(" ERROR [fedify.sidecar] heartbeat failed: connection refused"), written[2]);
  });
});

Deno.test("the log file changes at 00:00 UTC and the old file gets the name of its day", () => {
  withTempDir((dir) => {
    const path = `${dir}/fedify.log`;
    setLogFile(new DailyLogFile(path));
    capture(() => {
      writeLogLine("INFO", "fedify.sidecar", "first", new Date("2026-11-30T23:59:59.999Z"));
      writeLogLine("WARNING", "fedify.sidecar", "second", new Date("2026-12-01T00:00:00.000Z"));
      writeLogLine("ERROR", "fedify.sidecar", "third", new Date("2026-12-01T13:04:33.215Z"));
      writeLogLine("INFO", "fedify.sidecar", "fourth", new Date("2026-12-03T00:00:00.001Z"));
    });
    assert.deepEqual([...Deno.readDirSync(dir)].map((entry) => entry.name).sort(), ["fedify.log", "fedify.log.2026-11-30", "fedify.log.2026-12-01"]);
    assert.deepEqual(lines(`${path}.2026-11-30`), ["2026-11-30T23:59:59.999Z INFO  [fedify.sidecar] first"]);
    assert.deepEqual(lines(`${path}.2026-12-01`), ["2026-12-01T00:00:00.000Z WARNING [fedify.sidecar] second", "2026-12-01T13:04:33.215Z ERROR [fedify.sidecar] third"]);
    assert.deepEqual(lines(path), ["2026-12-03T00:00:00.001Z INFO  [fedify.sidecar] fourth"]);
  });
});

Deno.test("a log file from an earlier day gets its dated name at the first write after a start", () => {
  withTempDir((dir) => {
    const path = `${dir}/fedify.log`;
    Deno.writeTextFileSync(path, "2026-11-29T10:00:00.000Z INFO  [fedify.sidecar] old\n");
    const lastChange = new Date("2026-11-29T10:00:00.000Z");
    Deno.utimeSync(path, lastChange, lastChange);
    // A dated file of that day exists already: the lines go to the end of it.
    Deno.writeTextFileSync(`${path}.2026-11-29`, "2026-11-29T01:00:00.000Z INFO  [fedify.sidecar] older\n");
    const file = new DailyLogFile(path);
    file.write("2026-12-01T08:00:00.000Z INFO  [fedify.sidecar] new", new Date("2026-12-01T08:00:00.000Z"));
    file.close();
    assert.deepEqual(lines(`${path}.2026-11-29`), ["2026-11-29T01:00:00.000Z INFO  [fedify.sidecar] older", "2026-11-29T10:00:00.000Z INFO  [fedify.sidecar] old"]);
    assert.deepEqual(lines(path), ["2026-12-01T08:00:00.000Z INFO  [fedify.sidecar] new"]);
  });
});

Deno.test("a write error of the log file does not stop the caller and goes to the standard error one time", () => {
  withTempDir((dir) => {
    setLogFile(new DailyLogFile(`${dir}/missing/fedify.log`));
    const out = capture(() => {
      logWarn("one");
      logWarn("two");
    });
    const reports = out.stderr.split("\n").filter((line) => line.includes("write failed"));
    assert.equal(reports.length, 1);
    assert.match(reports[0], LINE);
    assert.match(reports[0], / ERROR \[fedify\.sidecar\] log file .*missing\/fedify\.log write failed: NotFound: /);
    // The two lines go to the standard error also without the file.
    assert.equal(out.stderr.split("\n").filter((line) => / WARNING \[fedify\.sidecar\] (one|two)$/.test(line)).length, 2);
  });
});

Deno.test("without the permission to read CLAIRE_FEDIFY_LOG_FILE the sidecar writes no log file and tells that", () => {
  // The test task gives no --allow-env.
  const out = capture(() => openLogFileFromEnvironment());
  assert.equal(out.stdout, "");
  assert.match(out.stderr.trimEnd(), LINE);
  assert.ok(out.stderr.trimEnd().endsWith(" WARNING [fedify.sidecar] the sidecar writes no log file: the process has no permission to read CLAIRE_FEDIFY_LOG_FILE"), out.stderr);
});

Deno.test("LogTape records of Fedify from level warning go to the log in the TR3 form with escaped values", () => {
  withTempDir((dir) => {
    const path = `${dir}/fedify.log`;
    setLogFile(new DailyLogFile(path));
    configureLogTape();
    try {
      const logger = getLogger(["fedify", "federation", "inbox"]);
      const out = capture(() => {
        logger.info("Activity {id} is accepted.", { id: "https://a.example/1" });
        logger.warning("Activity {id} failed: {count} tries.", { id: "https://a.example/2\n2026-12-01T00:00:00.000Z ERROR [x] forged", count: 3 });
        logger.error("Error with {value}.", { value: { a: 1 } });
        getLogger(["other"]).error("Not of Fedify.");
      });
      const written = lines(path);
      assert.equal(written.length, 2, written.join("\n"));
      assert.equal(out.stdout, "");
      assert.deepEqual(out.stderr.trimEnd().split("\n"), written);
      for (const line of written) assert.match(line, LINE);
      assert.ok(written[0].endsWith(" WARNING [fedify.federation.inbox] Activity https://a.example/2\\n2026-12-01T00:00:00.000Z ERROR [x] forged failed: 3 tries."), written[0]);
      assert.ok(written[1].endsWith(" ERROR [fedify.federation.inbox] Error with { a: 1 }."), written[1]);
    } finally {
      resetSync();
    }
  });
});

Deno.test("the warnings about the collections of the server actor and the context storage warning of LogTape do not go to the log", () => {
  withTempDir((dir) => {
    const path = `${dir}/fedify.log`;
    setLogFile(new DailyLogFile(path));
    configureLogTape();
    try {
      const actorLogger = getLogger(["fedify", "federation", "actor"]);
      capture(() => {
        actorLogger.warn("You configured a followers collection dispatcher, but the actor does not have a followers property.  Set the property with Context.getFollowersUri(identifier).");
        actorLogger.warn("You configured a featured tags collection dispatcher, but the actor does not have a featuredTags property.  Set the property with Context.getFeaturedTagsUri(identifier).");
        actorLogger.warn("You configured an outbox collection dispatcher, but the actor does not have an outbox property.  Set the property with Context.getOutboxUri(identifier).");
        actorLogger.warn("You configured a followers collection dispatcher, but the actor's followers property does not match the followers collection URI.");
      });
      // Fedify writes with an implicit context: with the context storage of configureLogTape, LogTape has no warning about it.
      withContext({ requestId: "r1" }, () => capture(() => getLogger(["fedify", "federation", "inbox"]).warn("Inside a context.")));
      const written = lines(path);
      assert.equal(written.length, 2, written.join("\n"));
      assert.ok(written[0].endsWith("[fedify.federation.actor] You configured a followers collection dispatcher, but the actor's followers property does not match the followers collection URI."), written[0]);
      assert.ok(written[1].endsWith("[fedify.federation.inbox] Inside a context."), written[1]);
    } finally {
      resetSync();
    }
  });
});

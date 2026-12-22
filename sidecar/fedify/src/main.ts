// Entry point of the Fedify sidecar (design Section 4.2).
//
// Environment variables:
//   CLAIRE_FEDIFY_SOCKET            Unix socket of the Claire internal federation API. Default: /data/run/federation.sock
//   CLAIRE_FEDIFY_SERVICE_KEY_FILE  Service key file (32 bytes). Default: /data/auth/fedify_service.key
//   CLAIRE_FEDIFY_DB                Sidecar database (cache and queue). Default: /data/fedify/fedify.db
//   CLAIRE_FEDIFY_HOST              Listen address. Default: 0.0.0.0
//   CLAIRE_FEDIFY_PORT              Listen port. Default: 8790
//   CLAIRE_FEDIFY_LOG_FILE          Log file (src/log.ts). No default: without the variable the sidecar writes no log file and tells that in one WARNING line.
//
// Permission flags: --allow-net (public listener, deliveries, the socket, and the placeholder host claire.internal:80),
// --allow-read for the service key file, --allow-read and --allow-write for the database directory and the socket path
// (Deno requires write access to a Unix socket to connect to it), --allow-read and --allow-write for the log directory
// (the daily change of the log file reads and renames it), --allow-env for the variables above.

import { DatabaseSync } from "node:sqlite";
import { SqliteKvStore } from "@fedify/sqlite";
import { CONTEXT_TASK_BATCH } from "./context.ts";
import { OPINION_TASK_BATCH } from "./opinions.ts";
import { FILL_TASK_BATCH } from "./fills.ts";
import { loopbackFetch } from "./loopback.ts";
import { ssrfGuardFetch } from "./private_network.ts";
import { CONTRACT_VERSION, InternalApi } from "./internal_api.ts";
import { resolvePublicHost } from "./probes.ts";
import { createSidecarQueues } from "./queues.ts";
import { isFedifyDebugEnabled, OUTBOX_TASK_BATCH, Sidecar } from "./sidecar.ts";
import { configureLogTape, logError, logInfo, logWarn, openLogFileFromEnvironment } from "./log.ts";

export const SIDECAR_VERSION = "0.1.0";
const HEARTBEAT_SECONDS = 30;
// The interval between two reads of the outbox tasks of Claire (design Section 9.3).
const OUTBOX_POLL_SECONDS = 5;
// The interval between two reads of the knowledge federation reads that are due.
const KNOWLEDGE_POLL_SECONDS = 60;
// The interval between two reports about other servers (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Sections 6.2 and 7.2).
const SERVER_REPORT_SECONDS = 60;
// The longest time that the last report at the stop of the sidecar can take.
const STOP_REPORT_SECONDS = 5;

function env(name: string, fallback: string): string {
  return Deno.env.get(name) || fallback;
}

function openDatabase(path: string): DatabaseSync {
  // The database is a secret store while a delivery waits (design Section 7 item 5). SQLite gives the same mode to the WAL files.
  try {
    Deno.openSync(path, { write: true, createNew: true, mode: 0o600 }).close();
  } catch (error) {
    if (!(error instanceof Deno.errors.AlreadyExists)) throw error;
    Deno.chmodSync(path, 0o600);
  }
  const db = new DatabaseSync(path);
  db.exec("PRAGMA journal_mode=WAL;");
  return db;
}

if (import.meta.main) {
  // The log comes first: each later line, also a line of Fedify, has the form of TIME_AND_LOG_UNIFICATION_DESIGN.md rule TR3.
  openLogFileFromEnvironment();
  configureLogTape();
  const socketPath = env("CLAIRE_FEDIFY_SOCKET", "/data/run/federation.sock");
  const key = Deno.readFileSync(env("CLAIRE_FEDIFY_SERVICE_KEY_FILE", "/data/auth/fedify_service.key"));
  const db = openDatabase(env("CLAIRE_FEDIFY_DB", "/data/fedify/fedify.db"));
  const client = Deno.createHttpClient({ proxy: { transport: "unix", path: socketPath } });
  // The real fetch of the network: the internal API and the self-checks of the public path use it, and the loopback (below) gives it each request to another server.
  const realFetch = globalThis.fetch;
  const api = new InternalApi({ key, transport: (request) => realFetch(request, { client }) });
  const sidecarQueues = createSidecarQueues(db);
  let onWakeImpl: (() => void) | null = null;
  const sidecar = new Sidecar({ api, kv: new SqliteKvStore(db), queue: sidecarQueues.queues, serviceKey: key, debug: isFedifyDebugEnabled(), ssrfGuardInstalled: true, discoveryFetch: realFetch, onWake: () => { onWakeImpl?.(); } });
  // Private network SSRF guard (PRIVATE_NETWORK_FEDERATION_DESIGN.md Section 7.1): wraps realFetch below loopbackFetch so every outbound request and redirect hop enforces the 3-way IP classifier and FQDN allowlist.
  const guardedFetch = ssrfGuardFetch(realFetch, {
    policy: () => sidecar.privateNetworkPolicy(),
    onBlockedSubdomain: (host, parentHost, context) => sidecar.recordBlockedSubdomain(host, parentHost, context),
  });
  // RD30 (FEDERATION_REMOTE_READING_DESIGN.md Section 6.7): a request of Fedify to the origin of this server goes to the request handler of this process, not to the network.
  globalThis.fetch = loopbackFetch(guardedFetch, async () => (await sidecar.config()).canonical_origin, (request) => sidecar.handle(request), async () => (await sidecar.config()).handle_host);

  const beat = async () => {
    try {
      const config = await sidecar.config();
      // The path record (GF18) tells which addresses the public host has for this process.
      const [selfCheck, knowledgeSelfCheck, publicHost] = await Promise.all([
        sidecar.publicSelfCheck(config, realFetch),
        sidecar.knowledgeSelfCheck(config, realFetch),
        resolvePublicHost(config.canonical_origin),
      ]);
      await api.heartbeat({
        contract_version: CONTRACT_VERSION,
        sidecar_version: SIDECAR_VERSION,
        queue_depth: await sidecarQueues.depth(),
        marker: sidecar.marker,
        public_host: publicHost,
        self_check: selfCheck,
        knowledge_self_check: knowledgeSelfCheck,
        loops: sidecar.loops(),
        traffic: sidecar.traffic(),
        diagnostics: sidecar.diagnostics.snapshot(),
      });
    } catch (error) {
      logError(`heartbeat failed: ${(error as Error).message}`);
    }
  };

  // One poll at a time, coalescing wake signals that arrive during an active run. An error stops this poll only.
  let polling = false;
  let pollAgain = false;
  const poll = async () => {
    if (polling) {
      pollAgain = true;
      return;
    }
    polling = true;
    try {
      do {
        pollAgain = false;
        // A full batch can mean that more tasks are ready.
        while ((await sidecar.processOutboxTasks()) >= OUTBOX_TASK_BATCH);
        // The client tasks (contract 1.3): follows, unfollows, and removed followers.
        while ((await sidecar.processClientTasks()) >= OUTBOX_TASK_BATCH);
        // The outbound interactions (contract 1.6): notes, favourites, and boosts.
        while ((await sidecar.processInteractionTasks()) >= OUTBOX_TASK_BATCH);
      } while (pollAgain);
    } catch (error) {
      logError(`outbox poll failed: ${(error as Error).name}: ${(error as Error).message}`);
    } finally {
      polling = false;
    }
  };
  onWakeImpl = () => {
    void poll();
  };
  poll();
  setInterval(poll, OUTBOX_POLL_SECONDS * 1000);

  // The thread fetches (contract 1.5) have their own loop: one fetch can make many requests, and it must not delay the other tasks.
  let fetching = false;
  const pollContext = async () => {
    if (fetching) return;
    fetching = true;
    try {
      while ((await sidecar.processContextTasks()) >= CONTEXT_TASK_BATCH);
      // The fetches of opinions (contract 1.23) share this loop: each one can make many requests too.
      while ((await sidecar.processOpinionTasks()) >= OPINION_TASK_BATCH);
      // The fills of recent posts after a follow (contract 1.24) share this loop too.
      while ((await sidecar.processFillTasks()) >= FILL_TASK_BATCH);
    } catch (error) {
      logError(`context poll failed: ${(error as Error).name}: ${(error as Error).message}`);
    } finally {
      fetching = false;
    }
  };
  pollContext();
  setInterval(pollContext, OUTBOX_POLL_SECONDS * 1000);

  // The reads of the knowledge federation (KNOWLEDGE_FEDERATION_DESIGN.md Sections 6.2 and 8.1) have their own loop: Claire gives a server one time each day, and one read can make many requests.
  const pollKnowledge = async () => {
    try {
      await sidecar.runKnowledgeReads();
    } catch (error) {
      logError(`knowledge read poll failed: ${(error as Error).name}: ${(error as Error).message}`);
    }
  };
  const initialKnowledgeReads = pollKnowledge();
  setInterval(pollKnowledge, KNOWLEDGE_POLL_SECONDS * 1000);

  // The outbound activities of the knowledge federation and the reads for curations (unit KF3) have their own loop: a reviewer waits for a read, and one delivery can wait for another server.
  const pollKnowledgeExchange = async () => {
    try {
      await sidecar.runKnowledgeExchange();
    } catch (error) {
      logError(`knowledge exchange poll failed: ${(error as Error).name}: ${(error as Error).message}`);
    }
  };
  const initialKnowledgeExchange = pollKnowledgeExchange();
  setInterval(pollKnowledgeExchange, OUTBOX_POLL_SECONDS * 1000);

  // The reports about other servers (contract 1.29): the sums of the delivery attempts and of the refused inbox requests, the inboxes that Fedify gave up, and the purge of the Fedify data of purged servers.
  const reportServers = async () => {
    try {
      await sidecar.runServerReports();
    } catch (error) {
      logError(`server report failed: ${(error as Error).name}: ${(error as Error).message}`);
    }
  };
  // The first run handles the purged hosts in the list of Claire at the start.
  reportServers();
  setInterval(reportServers, SERVER_REPORT_SECONDS * 1000);

  // The stop of the sidecar (SIGTERM of the container runtime, or SIGINT): the sums since the last report go to Claire, and the process ends. Without this report Claire loses the results of 60 seconds at most (design Section 7.2).
  let stopping = false;
  const stop = async (signal: string) => {
    if (stopping) return;
    stopping = true;
    logInfo(`${signal}: the sidecar sends its last server report and stops`);
    let timer: ReturnType<typeof setTimeout> | undefined;
    const limit = new Promise<"limit">((resolve) => {
      timer = setTimeout(() => resolve("limit"), STOP_REPORT_SECONDS * 1000);
    });
    if ((await Promise.race([reportServers(), limit])) === "limit") logWarn(`the last server report did not end in ${STOP_REPORT_SECONDS} seconds`);
    clearTimeout(timer);
    sidecar.close();
    Deno.exit(0);
  };
  for (const signal of ["SIGTERM", "SIGINT"] as const) Deno.addSignalListener(signal, () => void stop(signal));

  void (async () => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    await Promise.race([
      Promise.allSettled([initialKnowledgeReads, initialKnowledgeExchange]),
      new Promise<void>((resolve) => {
        timer = setTimeout(resolve, 5_000);
      }),
    ]);
    clearTimeout(timer);
    await beat();
  })();
  setInterval(beat, HEARTBEAT_SECONDS * 1000);

  // The start line of Deno has the same text, in the form of the other log lines.
  const onListen = ({ hostname, port }: Deno.NetAddr) => logInfo(`Listening on http://${hostname}:${port}/`);
  Deno.serve({ hostname: env("CLAIRE_FEDIFY_HOST", "0.0.0.0"), port: Number(env("CLAIRE_FEDIFY_PORT", "8790")), onListen }, (request) => sidecar.handle(request));
}

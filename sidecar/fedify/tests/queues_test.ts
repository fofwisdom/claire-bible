// Role-split SQLite message queues, legacy queue migration, AbortController lifecycle, and per-inbox idempotency (FN3/FN4).

import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import { generateCryptoKeyPair, MemoryKvStore, type MessageQueue, ParallelMessageQueue, signRequest } from "@fedify/fedify";
import { CryptographicKey, Endpoints, Follow, Person } from "@fedify/fedify/vocab";
import { SqliteMessageQueue } from "@fedify/sqlite";
import { InternalApi } from "../src/internal_api.ts";
import { createSidecarQueues, LEGACY_QUEUE_TABLE, migrateLegacyQueue, QUEUE_TABLES } from "../src/queues.ts";
import { CONFIG_CACHE_SECONDS, Sidecar } from "../src/sidecar.ts";
import { fakeClaire, KEY } from "./fixtures.ts";

const ORIGIN = "https://claire.example.com";
const ALICE = "116412345678901234";
const ALICE_URL = `${ORIGIN}/ap/actors/${ALICE}`;
const AS2 = "application/activity+json";

Deno.test("createSidecarQueues creates role-split SQLite tables, wraps outbox in ParallelMessageQueue, and reports combined depth", async () => {
  const db = new DatabaseSync(":memory:");
  try {
    const { queues, depth } = createSidecarQueues(db);
    assert.ok(queues.outbox instanceof ParallelMessageQueue);
    assert.equal(await depth(), 0);

    await queues.inbox!.enqueue({ type: "inbox", id: "i1" });
    await queues.outbox!.enqueue({ type: "outbox", id: "o1" });
    await queues.fanout!.enqueue({ type: "fanout", id: "f1" });
    await queues.task!.enqueue({ type: "task", id: "t1" });
    assert.equal(await depth(), 4);

    const tables = db.prepare("SELECT name FROM sqlite_master WHERE type = 'table'").all() as { name: string }[];
    const tableNames = new Set(tables.map((row) => row.name));
    for (const table of Object.values(QUEUE_TABLES)) assert.ok(tableNames.has(table), `missing table ${table}`);
  } finally {
    db.close();
  }
});

Deno.test("migrateLegacyQueue moves queued rows by JSON type into role tables and drops legacy fedify_message", async () => {
  const db = new DatabaseSync(":memory:");
  try {
    // No legacy table is a safe no-op.
    const inbox = new SqliteMessageQueue(db, { tableName: QUEUE_TABLES.inbox });
    const outbox = new SqliteMessageQueue(db, { tableName: QUEUE_TABLES.outbox });
    const fanout = new SqliteMessageQueue(db, { tableName: QUEUE_TABLES.fanout });
    const task = new SqliteMessageQueue(db, { tableName: QUEUE_TABLES.task });
    assert.equal(migrateLegacyQueue(db, { inbox, outbox, fanout, task }), 0);

    // Seed a legacy queue table with one message of each role plus a non-JSON fallback row.
    const legacy = new SqliteMessageQueue(db, { tableName: LEGACY_QUEUE_TABLE });
    await legacy.enqueue({ type: "inbox", seq: 1 });
    await legacy.enqueue({ type: "outbox", seq: 2 });
    await legacy.enqueue({ type: "fanout", seq: 3 });
    await legacy.enqueue({ type: "task", seq: 4 });
    db.prepare(`INSERT INTO "${LEGACY_QUEUE_TABLE}" (id, message, created, scheduled, ordering_key) VALUES (?, ?, ?, ?, ?)`).run("raw-id", "not-json", 1, 1, null);

    const { depth } = createSidecarQueues(db);
    assert.equal(await depth(), 5);
    assert.equal(db.prepare("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?").get(LEGACY_QUEUE_TABLE), undefined);
    assert.equal((db.prepare(`SELECT COUNT(*) AS n FROM "${QUEUE_TABLES.inbox}"`).get() as { n: number }).n, 1);
    assert.equal((db.prepare(`SELECT COUNT(*) AS n FROM "${QUEUE_TABLES.outbox}"`).get() as { n: number }).n, 2);
    assert.equal((db.prepare(`SELECT COUNT(*) AS n FROM "${QUEUE_TABLES.fanout}"`).get() as { n: number }).n, 1);
    assert.equal((db.prepare(`SELECT COUNT(*) AS n FROM "${QUEUE_TABLES.task}"`).get() as { n: number }).n, 1);
  } finally {
    db.close();
  }
});

Deno.test("Sidecar aborts prior queue listeners when rebuilding Federation and stops active listeners on close()", async () => {
  const fake = fakeClaire();
  const api = new InternalApi({ key: KEY, transport: fake.transport, now: () => fake.now });
  const signals: AbortSignal[] = [];
  const spyQueue: MessageQueue = {
    nativeRetrial: false,
    enqueue: async () => {},
    enqueueMany: async () => {},
    listen: (_handler, options) => {
      if (options?.signal !== undefined) signals.push(options.signal);
      return Promise.resolve();
    },
  };
  const sidecar = new Sidecar({ api, kv: new MemoryKvStore(), queue: spyQueue, now: () => fake.now });
  try {
    const first = await sidecar.handle(new Request(`${ORIGIN}/.well-known/webfinger?resource=acct:alice@claire.example.com`));
    await first.body?.cancel();
    assert.equal(signals.length, 1);
    assert.equal(signals[0].aborted, false);

    // Trigger Federation rebuild via canonical_origin change past the config cache TTL.
    fake.config = { canonical_origin: "https://renamed.example.com" };
    fake.now += CONFIG_CACHE_SECONDS + 1;
    const second = await sidecar.handle(new Request("https://renamed.example.com/.well-known/webfinger?resource=acct:alice@renamed.example.com"));
    await second.body?.cancel();
    assert.equal(signals.length, 2);
    assert.equal(signals[0].aborted, true);
    assert.equal(signals[1].aborted, false);
  } finally {
    sidecar.close();
  }
  assert.equal(signals[1].aborted, true);
});

Deno.test("withIdempotency('per-inbox') deduplicates replayed signed inbox deliveries to the same inbox", async () => {
  const fake = fakeClaire();
  fake.decision = { decision: "accepted", reply: null, reason: null };
  const api = new InternalApi({ key: KEY, transport: fake.transport, now: () => fake.now });
  const sidecar = new Sidecar({ api, kv: new MemoryKvStore(), now: () => Date.now() / 1000 });
  const remoteKeys = await generateCryptoKeyPair("RSASSA-PKCS1-v1_5");
  const bob = "https://remote.example/users/bob";
  const realFetch = globalThis.fetch;
  globalThis.fetch = async (input: RequestInfo | URL) => {
    const url = input instanceof Request ? input.url : String(input);
    const actor = new Person({
      id: new URL(bob),
      preferredUsername: "bob",
      inbox: new URL(`${bob}/inbox`),
      endpoints: new Endpoints({ sharedInbox: new URL("https://remote.example/inbox") }),
      publicKey: new CryptographicKey({ id: new URL(`${bob}#main-key`), owner: new URL(bob), publicKey: remoteKeys.publicKey }),
    });
    assert.ok(url.startsWith(bob), `unexpected fetch ${url}`);
    return new Response(JSON.stringify(await actor.toJsonLd()), { headers: { "content-type": AS2 } });
  };
  try {
    const body = JSON.stringify(await new Follow({ id: new URL("https://remote.example/activities/replay-1"), actor: new URL(bob), object: new URL(ALICE_URL) }).toJsonLd());
    const makeSigned = async () => await signRequest(new Request(`${ORIGIN}/ap/actors/${ALICE}/inbox`, { method: "POST", headers: { "content-type": AS2 }, body }), remoteKeys.privateKey, new URL(`${bob}#main-key`));
    const first = await sidecar.handle(await makeSigned());
    await first.body?.cancel();
    const second = await sidecar.handle(await makeSigned());
    await second.body?.cancel();
    assert.equal(first.status, 202);
    assert.equal(second.status, 202);
    assert.equal(fake.events.length, 1);
  } finally {
    sidecar.close();
    globalThis.fetch = realFetch;
  }
});

// Reports about other servers (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Sections 6.2, 7.2, 7.3, 7.4, and 9; contract 1.29): the sums of the delivery attempts, the refused inbox requests, the inboxes that Fedify gave up, the hosts that get no delivery, and the purge of the Fedify data of a server.
// All servers are in this process. The remote server answers actor documents to a GET and gives each inbox POST the next status of its host. The journal is around the global fetch, as main.ts sets it, so each delivery of Fedify goes through it.

import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import { generateCryptoKeyPair, InProcessMessageQueue, type KvKey, type KvStore, MemoryKvStore, type MessageQueue, signRequest } from "@fedify/fedify";
import { CryptographicKey, Endpoints, Follow, Person } from "@fedify/fedify/vocab";
import { SqliteKvStore } from "@fedify/sqlite";
import { FederationDiagnostics } from "../src/diagnostics.ts";
import { ContractError, InternalApi, InternalApiError } from "../src/internal_api.ts";
import { HOST_KV_PREFIXES, hostOfKeyPart, purgeHosts } from "../src/purge.ts";
import { KNOCK_SECONDS } from "../src/server_reports.ts";
import { Sidecar } from "../src/sidecar.ts";
import { fakeClaire, fixture, KEY } from "./fixtures.ts";

const ORIGIN = "https://claire.example.com";
const ALICE = "116412345678901234";
const ALICE_URL = `${ORIGIN}/ap/actors/${ALICE}`;
const PREFIX = "/internal/federation/v1";
const AS2 = "application/activity+json";
const CLAIRE_CONTEXT = "https://w3id.org/claire-bible/ns/v1";

const remoteKeys = await generateCryptoKeyPair("RSASSA-PKCS1-v1_5");

async function remoteActor(iri: string): Promise<unknown> {
  const url = new URL(iri);
  return await new Person({
    id: url,
    preferredUsername: iri.split("/").pop(),
    inbox: new URL(`${iri}/inbox`),
    endpoints: new Endpoints({ sharedInbox: new URL(`${url.origin}/inbox`) }),
    publicKey: new CryptographicKey({ id: new URL(`${iri}#main-key`), owner: url, publicKey: remoteKeys.publicKey }),
  }).toJsonLd();
}

function rules(changes: Record<string, unknown> = {}) {
  return { status: 200, response: { suspended: ["blocked.example"], unavailable: [], reject_media: [], purged: [], ...changes } };
}

function setup(options: { queue?: MessageQueue; kv?: KvStore } = {}) {
  const fake = fakeClaire();
  const api = new InternalApi({ key: KEY, transport: fake.transport, now: () => fake.now });
  const sidecar = new Sidecar({ api, kv: options.kv ?? new MemoryKvStore(), queue: options.queue, now: () => fake.now });
  // The statuses of the next inbox POSTs to a host. A host without a status answers 202.
  const inboxStatuses = new Map<string, number[]>();
  // Each request to another server: "METHOD URL".
  const requests: string[] = [];
  const realFetch = globalThis.fetch;
  globalThis.fetch = sidecar.diagnostics.wrap(async (input: RequestInfo | URL, init?: RequestInit) => {
    const request = new Request(input, init);
    requests.push(`${request.method} ${request.url}`);
    if (request.method === "GET") return new Response(JSON.stringify(await remoteActor(request.url.split("#")[0])), { headers: { "content-type": AS2 } });
    await request.body?.cancel();
    return new Response(null, { status: inboxStatuses.get(new URL(request.url).hostname)?.shift() ?? 202 });
  });
  const setTasks = (tasks: unknown[]) => fake.overrides.set(`GET ${PREFIX}/client-tasks?limit=10`, { status: 200, response: { tasks } });
  const setAck = (id: number, status = "handed_off") => fake.overrides.set(`POST ${PREFIX}/client-tasks/${id}/ack`, { status: 200, response: { id, status } });
  const answer = (path: string, response: unknown, status = 200) => fake.overrides.set(`POST ${PREFIX}${path}`, { status, response });
  const reports = (path: string) => fake.serverReports.filter((report) => report.path === path).map((report) => report.body);
  // One delivery of Fedify to the inbox of an actor: the Undo of a Follow.
  const deliver = async (id: number, target: string) => {
    setTasks([task(id, "undo_follow", target, String(id))]);
    setAck(id);
    await sidecar.processClientTasks();
  };
  // A Follow to an inbox of this server from an actor of another server.
  const follow = async (path: string, actor: string | null, options: { sign?: boolean; knowledge?: boolean } = {}) => {
    const body: Record<string, unknown> = actor === null ? { "@context": "https://www.w3.org/ns/activitystreams", id: "https://remote.example/activities/none", type: "Follow", object: ALICE_URL } : await new Follow({ id: new URL(`${new URL(actor).origin}/activities/1`), actor: new URL(actor), object: new URL(ALICE_URL) }).toJsonLd() as Record<string, unknown>;
    if (options.knowledge) body["@context"] = ["https://www.w3.org/ns/activitystreams", CLAIRE_CONTEXT];
    let request = new Request(`${ORIGIN}${path}`, { method: "POST", headers: { "content-type": AS2 }, body: JSON.stringify(body) });
    // The sidecar checks the signature of an activity of the knowledge federation with its own clock (the clock of the fake Claire); Fedify checks the other activities with the clock of the computer.
    if (options.sign !== false && actor !== null) request = await signRequest(request, remoteKeys.privateKey, new URL(`${actor}#main-key`), options.knowledge ? { currentTime: Temporal.Instant.fromEpochMilliseconds(fake.now * 1000) } : {});
    const response = await sidecar.handle(request);
    await response.body?.cancel();
    return response.status;
  };
  return { fake, api, sidecar, inboxStatuses, requests, setTasks, setAck, answer, reports, deliver, follow, restore: () => (globalThis.fetch = realFetch) };
}

function task(id: number, kind: string, target: string, followingId: string | null) {
  return { id, kind, actor_public_id: ALICE, target, following_id: followingId, created_at: 1800000360.0, lease_until: 1800000700.0 };
}

// A POST of an activity of alice to an inbox, as Fedify sends it.
function post(inbox: string, id: string): Request {
  return new Request(inbox, { method: "POST", headers: { "content-type": AS2, signature: `keyId="${ALICE_URL}#main-key",algorithm="rsa-sha256",headers="(request-target) host date digest",signature="AAAA"` }, body: JSON.stringify({ id: `${ALICE_URL}#accepts/${id}`, type: "Accept", actor: ALICE_URL, object: { id: "https://remote.example/activities/1", type: "Follow" } }) });
}

async function waitFor(condition: () => boolean, what: string): Promise<void> {
  for (let wait = 0; wait < 400 && !condition(); wait += 1) await new Promise((resolve) => setTimeout(resolve, 25));
  assert.ok(condition(), `no ${what} in 10 seconds`);
}

// --- Internal API client ---

Deno.test("the report calls send the bodies of contract 1.29 and accept only the answers of the contract", async () => {
  const { fake, api, answer, reports, restore } = setup();
  try {
    const contact = { host: "remote.example", reason: "no_signature", verified: false, count: 2, last_at: 1_800_000_300.5 };
    answer("/server-contacts", { stored: 1, skipped: 0 });
    assert.deepEqual(await api.serverContacts([contact]), { stored: 1, skipped: 0 });
    const result = { host: "remote.example", succeeded: 3, failed: 1, last_success_at: 1_800_000_310, last_failure_at: 1_800_000_305, last_error: "503" };
    answer("/delivery-results", { recorded: 1, unavailable: ["remote.example"] });
    assert.deepEqual(await api.deliveryResults([result]), { recorded: 1, unavailable: ["remote.example"] });
    const gone = { inbox: "https://remote.example/users/dan/inbox", status: 410, reason: "http" as const, actor_ids: ["https://remote.example/users/dan"] };
    answer("/delivery-gone", { removed_followers: 2 });
    assert.equal(await api.deliveryGone(gone), 2);
    assert.deepEqual(fake.serverReports, [{ path: "/server-contacts", body: { contacts: [contact] } }, { path: "/delivery-results", body: { results: [result] } }, { path: "/delivery-gone", body: gone }]);
    assert.deepEqual(fake.calls, ["server-contacts", "delivery-results", "delivery-gone"].map((name) => `POST ${PREFIX}/${name}`));

    // An answer outside the sealed shape is an error, and a Claire without the route is an error (not an empty result).
    answer("/server-contacts", { stored: 1 });
    await assert.rejects(api.serverContacts([contact]), ContractError);
    answer("/delivery-results", { recorded: 1, unavailable: [1] });
    await assert.rejects(api.deliveryResults([result]), ContractError);
    answer("/delivery-gone", { removed_followers: -1 });
    await assert.rejects(api.deliveryGone(gone), ContractError);
    answer("/delivery-gone", { error: "not_found" }, 404);
    await assert.rejects(api.deliveryGone(gone), (error: InternalApiError) => error.status === 404);
    assert.equal(reports("/delivery-gone").length, 3);
  } finally {
    restore();
  }
});

// --- Sums of the delivery attempts ---

Deno.test("an attempt has one outcome: the second knock decides, a first knock without a second one is the outcome after its time, and a redirect is no outcome", async () => {
  let now = 1_800_000_000;
  const diagnostics = new FederationDiagnostics(() => now);
  diagnostics.reports.setOwnHost("claire.example.com");
  const answers: (number | Error | [number, string])[] = [];
  const send = diagnostics.wrap(() => {
    const next = answers.shift() ?? 202;
    if (next instanceof Error) return Promise.reject(next);
    return Promise.resolve(Array.isArray(next) ? new Response(null, { status: next[0], headers: { location: next[1] } }) : new Response(null, { status: next }));
  });
  // a.example: 401 and then 202 in the other form: one good attempt.
  answers.push(401, 202);
  await send(post("https://A.example/inbox", "1"));
  await send(post("https://a.example/inbox", "1"));
  // b.example: the two knocks fail: one failed attempt with the status of the second knock. Then one good attempt.
  now += 1;
  answers.push(401, 403, 202);
  await send(post("https://b.example/inbox", "2"));
  await send(post("https://b.example/inbox", "2"));
  now += 1;
  await send(post("https://b.example/inbox", "3"));
  // c.example: no answer. The class of the error is the text.
  answers.push(new TypeError("error sending request: connection refused (os error 111)"));
  await assert.rejects(send(post("https://c.example/inbox", "4")), TypeError);
  // d.example: a redirect to e.example, which answers 500 two times. The redirect is not counted; the failure is of e.example.
  answers.push([308, "https://e.example/inbox"], 500, 500);
  await send(post("https://d.example/inbox", "5"));
  await send(post("https://e.example/inbox", "5"));
  await send(post("https://e.example/inbox", "5"));
  // The own host is not in a report.
  await send(post(`${ORIGIN}/ap/inbox`, "6"));
  // f.example: a first knock with an HTTP error, and no second knock yet.
  now += 1;
  answers.push(404);
  await send(post("https://f.example/inbox", "7"));

  assert.deepEqual(diagnostics.reports.takeDeliveryResults(), [
    { host: "a.example", succeeded: 1, failed: 0, last_success_at: 1_800_000_000, last_failure_at: null, last_error: null },
    { host: "b.example", succeeded: 1, failed: 1, last_success_at: 1_800_000_002, last_failure_at: 1_800_000_001, last_error: "403" },
    { host: "c.example", succeeded: 0, failed: 1, last_success_at: null, last_failure_at: 1_800_000_002, last_error: "connect" },
    { host: "e.example", succeeded: 0, failed: 1, last_success_at: null, last_failure_at: 1_800_000_002, last_error: "500" },
  ]);
  // The sums start at zero. The first knock of f.example becomes a failed attempt when the time of a second knock is over.
  assert.deepEqual(diagnostics.reports.takeDeliveryResults(), []);
  now += KNOCK_SECONDS;
  assert.deepEqual(diagnostics.reports.takeDeliveryResults(), [{ host: "f.example", succeeded: 0, failed: 1, last_success_at: null, last_failure_at: 1_800_000_003, last_error: "404" }]);

  // A report that Claire did not get: its sums are added to the new sums.
  await send(post("https://b.example/inbox", "8"));
  diagnostics.reports.restoreDeliveryResults([{ host: "b.example", succeeded: 1, failed: 1, last_success_at: 1_800_000_002, last_failure_at: 1_800_000_001, last_error: "403" }, { host: "c.example", succeeded: 0, failed: 2, last_success_at: null, last_failure_at: 1_800_000_002, last_error: "dns" }]);
  assert.deepEqual(diagnostics.reports.takeDeliveryResults(), [
    { host: "b.example", succeeded: 2, failed: 1, last_success_at: now, last_failure_at: 1_800_000_001, last_error: "403" },
    { host: "c.example", succeeded: 0, failed: 2, last_success_at: null, last_failure_at: 1_800_000_002, last_error: "dns" },
  ]);
});

Deno.test("a delivery of Fedify with a double knock is one good delivery in the report, and a report that fails keeps its sums", async () => {
  const { fake, sidecar, inboxStatuses, requests, answer, reports, deliver, restore } = setup();
  try {
    // The inbox of dan refuses the first signature form: Fedify sends the request again in the other form.
    inboxStatuses.set("remote.example", [401, 202]);
    await deliver(21, "https://remote.example/users/dan");
    assert.deepEqual(requests.filter((request) => request.startsWith("POST ")), ["POST https://remote.example/users/dan/inbox", "POST https://remote.example/users/dan/inbox"]);
    // The inbox of eve refuses the two forms: the attempt failed.
    inboxStatuses.set("down.example", [403, 403]);
    await deliver(22, "https://down.example/users/eve");
    assert.equal(sidecar.outboxCounters.failed, 1);

    // Claire is not available: the report fails, and the sums stay.
    fake.failStatus = 503;
    await assert.rejects(sidecar.runServerReports(), (error: InternalApiError) => error.status === 503);
    fake.failStatus = null;
    answer("/delivery-results", { recorded: 2, unavailable: [] });
    await sidecar.runServerReports();
    const expected = { results: [{ host: "down.example", succeeded: 0, failed: 1, last_success_at: null, last_failure_at: fake.now, last_error: "403" }, { host: "remote.example", succeeded: 1, failed: 0, last_success_at: fake.now, last_failure_at: null, last_error: null }] };
    assert.deepEqual(reports("/delivery-results"), [expected]);
    // No new attempt: no new report.
    await sidecar.runServerReports();
    assert.equal(reports("/delivery-results").length, 1);

    // A body that Claire refuses is not sent again.
    await deliver(23, "https://remote.example/users/dan");
    answer("/delivery-results", { error: "invalid_request" }, 400);
    await assert.rejects(sidecar.runServerReports(), (error: InternalApiError) => error.status === 400);
    answer("/delivery-results", { recorded: 0, unavailable: [] });
    await sidecar.runServerReports();
    assert.equal(reports("/delivery-results").length, 2);
  } finally {
    restore();
  }
});

// --- No delivery to an unavailable server ---

Deno.test("a host that a report made unavailable gets no delivery at once: its followers are no recipients, and a client task for it is rejected with server_unavailable", async () => {
  const { fake, sidecar, requests, setTasks, setAck, answer, deliver, restore } = setup();
  try {
    // The followers of alice in the fixtures are on remote.example. One more follower is on another server.
    const followers = [...(fixture("followers").response.items as unknown[]), { id: "716412345678901299", actor_iri: "https://other.example/users/zoe", inbox_iri: "https://other.example/users/zoe/inbox", shared_inbox_iri: null }];
    fake.overrides.set(`GET ${PREFIX}/actors/${ALICE}/followers?limit=80`, { status: 200, response: { public_id: ALICE, total: followers.length, items: followers, next_max_id: null } });
    assert.equal((await sidecar.deliveryRecipients(ALICE)).length, 3);
    await deliver(31, "https://remote.example/users/dan");
    answer("/delivery-results", { recorded: 1, unavailable: ["remote.example"] });
    await sidecar.runServerReports();
    assert.equal(await sidecar.isUnavailable("remote.example"), true);
    assert.equal(await sidecar.isBlocked("remote.example"), false);
    assert.deepEqual((await sidecar.deliveryRecipients(ALICE)).map((recipient) => recipient.id?.href), ["https://other.example/users/zoe"]);

    // A follow by handle, an unfollow, and the removal of a follower: no lookup, no delivery, and the reason for the account.
    const before = requests.length;
    setTasks([task(32, "follow", "@carol@remote.example", "5"), task(33, "undo_follow", "https://remote.example/users/dan", "3"), task(34, "reject_follow", "https://remote.example/users/erin", null), task(35, "follow", "https://other.example/users/frank", "6")]);
    for (const id of [32, 33, 34]) setAck(id, "rejected");
    setAck(35);
    assert.equal(await sidecar.processClientTasks(), 4);
    assert.deepEqual(fake.clientAcks.slice(1).map((ack) => [ack.id, ack.result, ack.error_code]), [[32, "rejected", "server_unavailable"], [33, "rejected", "server_unavailable"], [34, "rejected", "server_unavailable"], [35, "handed_off", null]]);
    assert.deepEqual(requests.slice(before).filter((request) => request.includes("remote.example")), []);
    assert.ok(requests.slice(before).includes("POST https://other.example/users/frank/inbox"));
  } finally {
    restore();
  }
});

Deno.test("the unavailable hosts of the rules: an actor whose inbox is on such a host gets no Follow, and a suspended domain keeps its own reason", async () => {
  const { fake, sidecar, requests, setTasks, setAck, restore } = setup();
  try {
    fake.overrides.set(`GET ${PREFIX}/server-rules`, rules({ unavailable: ["blocked.example", "inbox.example"] }));
    // The actor document is on another host than the inbox: the lookup is made, and the host of the inbox decides.
    const realFetch = globalThis.fetch;
    globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
      const request = new Request(input, init);
      if (request.method !== "GET" || new URL(request.url).hostname !== "actors.example") return await realFetch(input, init);
      requests.push(`GET ${request.url}`);
      const actor = await remoteActor(request.url) as Record<string, unknown>;
      return new Response(JSON.stringify({ ...actor, inbox: "https://inbox.example/users/gina/inbox", endpoints: undefined }), { headers: { "content-type": AS2 } });
    };
    try {
      setTasks([task(41, "follow", "https://actors.example/users/gina", "7"), task(42, "follow", "@mallory@blocked.example", "8")]);
      setAck(41, "rejected");
      setAck(42, "rejected");
      assert.equal(await sidecar.processClientTasks(), 2);
    } finally {
      globalThis.fetch = realFetch;
    }
    assert.deepEqual(fake.clientAcks.map((ack) => [ack.id, ack.result, ack.error_code]), [[41, "rejected", "server_unavailable"], [42, "rejected", "blocked_domain"]]);
    assert.deepEqual(requests.filter((request) => request.startsWith("POST ")), []);
    assert.deepEqual(requests.filter((request) => request.includes("blocked.example")), []);
  } finally {
    restore();
  }
});

// --- Refused contacts ---

Deno.test("each refused inbox request is a contact of its host for Claire: a failed signature is not verified, a suspended domain is verified", async () => {
  const { fake, sidecar, answer, reports, follow, restore } = setup();
  try {
    // No signature: the host is the host of the actor in the body. Two requests are one sum.
    assert.equal(await follow(`/ap/actors/${ALICE}/inbox`, "https://Remote.example/users/bob", { sign: false }), 401);
    assert.equal(await follow("/ap/inbox", "https://remote.example/users/bob", { sign: false }), 401);
    // An inbox request of the knowledge federation without a signature: the same rule.
    assert.equal(await follow("/ap/inbox", "https://kb.example/ap/actors/server", { sign: false, knowledge: true }), 401);
    // A suspended domain with a valid signature: 403, and the contact is verified.
    assert.equal(await follow("/ap/inbox", "https://sub.blocked.example/users/eve"), 403);
    assert.equal(await follow("/ap/inbox", "https://blocked.example/ap/actors/server", { knowledge: true }), 403);
    // No usable host, and the host of this server: no contact.
    assert.ok([400, 401].includes(await follow("/ap/inbox", null)));
    assert.equal(await follow("/ap/inbox", `${ORIGIN}/ap/actors/316412345678901234`, { sign: false }), 401);
    // A read with a signature that fails is not a contact.
    const read = await sidecar.handle(new Request(`${ORIGIN}/ap/kb`, { headers: { accept: AS2, signature: 'keyId="https://reader.example/ap/actors/server#main-key",algorithm="rsa-sha256",headers="(request-target) host date",signature="AAAA"', date: new Date(fake.now * 1000).toUTCString() } }));
    await read.body?.cancel();
    assert.equal(read.status, 404);

    answer("/server-contacts", { stored: 4, skipped: 0 });
    await sidecar.runServerReports();
    assert.deepEqual(reports("/server-contacts"), [{
      contacts: [
        { host: "blocked.example", reason: "blocked_domain", verified: true, count: 1, last_at: fake.now },
        { host: "kb.example", reason: "no_signature", verified: false, count: 1, last_at: fake.now },
        { host: "remote.example", reason: "no_signature", verified: false, count: 2, last_at: fake.now },
        { host: "sub.blocked.example", reason: "blocked_domain", verified: true, count: 1, last_at: fake.now },
      ],
    }]);
    // The sums start at zero, and a report that fails keeps its sums.
    await sidecar.runServerReports();
    assert.equal(reports("/server-contacts").length, 1);
    assert.equal(await follow("/ap/inbox", "https://remote.example/users/bob", { sign: false }), 401);
    answer("/server-contacts", { error: "internal_error" }, 500);
    await assert.rejects(sidecar.runServerReports(), (error: InternalApiError) => error.status === 500);
    answer("/server-contacts", { stored: 1, skipped: 0 });
    await sidecar.runServerReports();
    const one = { contacts: [{ host: "remote.example", reason: "no_signature", verified: false, count: 1, last_at: fake.now }] };
    assert.deepEqual(reports("/server-contacts").slice(1), [one, one]);
  } finally {
    restore();
  }
});

// --- Purge of a server ---

async function keysOf(kv: KvStore): Promise<string[]> {
  const keys: string[] = [];
  for await (const { key } of kv.list(["_fedify"])) keys.push(key.join(" "));
  return keys.sort();
}

// The purge reads the keys with `list` of the store: the entries of the purged host go, and no other host loses an entry.
async function purgeIn(kv: KvStore): Promise<void> {
  const gone: KvKey[] = [
    [...HOST_KV_PREFIXES.circuitBreaker, "gone.example"],
    [...HOST_KV_PREFIXES.circuitBreaker, "gone.example:8443"],
    [...HOST_KV_PREFIXES.publicKey, "3", "https://gone.example/users/a#main-key"],
    [...HOST_KV_PREFIXES.publicKey, "__fetchError", "https://gone.example/users/b#main-key"],
    [...HOST_KV_PREFIXES.publicKey, "__compatible", "verify", "https://gone.example/users/c#main-key"],
    [...HOST_KV_PREFIXES.remoteDocument, "https://GONE.example/users/a"],
    [...HOST_KV_PREFIXES.httpMessageSignaturesSpec, "https://gone.example"],
  ];
  const kept: KvKey[] = [
    [...HOST_KV_PREFIXES.circuitBreaker, "sub.gone.example"],
    [...HOST_KV_PREFIXES.circuitBreaker, "__fedify_meta", "gone.example"],
    [...HOST_KV_PREFIXES.publicKey, "3", "https://kept.example/users/a#main-key"],
    [...HOST_KV_PREFIXES.remoteDocument, "https://kept.example/notes/1?from=gone.example"],
    [...HOST_KV_PREFIXES.httpMessageSignaturesSpec, "https://notgone.example"],
    ["_fedify", "activityIdempotence", "https://gone.example/activities/1"],
  ];
  for (const key of [...gone, ...kept]) await kv.set(key, "value");
  assert.deepEqual([hostOfKeyPart("https://Gone.example:8443/users/a#main-key"), hostOfKeyPart("gone.example:8443"), hostOfKeyPart("https://gone.example"), hostOfKeyPart("not a host")], ["gone.example", "gone.example", "gone.example", null]);
  assert.equal(await purgeHosts(kv, new Set(["gone.example"])), gone.length);
  assert.deepEqual(await keysOf(kv), kept.map((key) => key.join(" ")).sort());
  // A second purge finds nothing.
  assert.equal(await purgeHosts(kv, new Set(["gone.example"])), 0);
  assert.equal(await purgeHosts(kv, new Set()), 0);
}

Deno.test("a purged host loses its circuit state, keys, documents, and signature form in the store of Fedify, and no other host loses an entry", () => purgeIn(new MemoryKvStore()));

// The store of main.ts.
Deno.test("the purge of a host finds the same entries in the SQLite store of Fedify", () => purgeIn(new SqliteKvStore(new DatabaseSync(":memory:"))));

Deno.test("the sidecar purges each host of the rules one time, and again only after a newer purge", async () => {
  const kv = new MemoryKvStore();
  const { fake, sidecar, deliver, answer, reports, restore } = setup({ kv });
  try {
    const circuit: KvKey = [...HOST_KV_PREFIXES.circuitBreaker, "gone.example"];
    const other: KvKey = [...HOST_KV_PREFIXES.circuitBreaker, "kept.example"];
    await kv.set(circuit, "state");
    await kv.set(other, "state");
    fake.overrides.set(`GET ${PREFIX}/server-rules`, rules({ purged: [{ host: "gone.example", at: 1_800_000_100 }] }));
    // A delivery to the host before the sidecar handles its purge: the purge removes the sum, so the report does not make the server known again.
    await deliver(51, "https://gone.example/users/dan");
    assert.equal(await kv.get(circuit), "state");
    answer("/delivery-results", { recorded: 0, unavailable: [] });
    // The first run of the process handles each entry of the list.
    await sidecar.runServerReports();
    assert.equal(await kv.get(circuit), undefined);
    assert.equal(await kv.get(other), "state");
    assert.deepEqual(reports("/delivery-results"), []);

    // The same entry is not handled again: a new state of the host stays.
    await kv.set(circuit, "new state");
    await sidecar.runServerReports();
    assert.equal(await kv.get(circuit), "new state");

    // A newer purge of the same host is handled.
    fake.overrides.set(`GET ${PREFIX}/server-rules`, rules({ purged: [{ host: "gone.example", at: 1_800_000_500 }] }));
    fake.config = { server_rules_etag: '"purged again"' };
    fake.now += 10;
    await sidecar.runServerReports();
    assert.equal(await kv.get(circuit), undefined);
    assert.equal(await kv.get(other), "state");
  } finally {
    restore();
  }
});

// --- Inboxes that are gone, and the circuit breaker (the queue of Fedify) ---
// These tests are the last ones of the file: the queue of Fedify works in the background after its test.

Deno.test({ name: "an inbox that answers 410 goes to Claire as delivery-gone with its actor, and an entry that Claire did not get goes with the next report", sanitizeOps: false, sanitizeResources: false }, async () => {
  const { sidecar, inboxStatuses, answer, reports, deliver, restore } = setup({ queue: new InProcessMessageQueue() });
  try {
    inboxStatuses.set("remote.example", [410, 410]);
    // Claire is not available for the first report of the inbox.
    answer("/delivery-gone", { error: "internal_error" }, 503);
    await deliver(61, "https://remote.example/users/dan");
    await waitFor(() => reports("/delivery-gone").length === 1, "delivery-gone report");
    const gone = { inbox: "https://remote.example/users/dan/inbox", status: 410, reason: "http", actor_ids: ["https://remote.example/users/dan"] };
    assert.deepEqual(reports("/delivery-gone"), [gone]);
    // The next report gives the entry again, one time.
    answer("/delivery-gone", { removed_followers: 1 });
    answer("/delivery-results", { recorded: 1, unavailable: [] });
    await sidecar.runServerReports();
    await sidecar.runServerReports();
    assert.deepEqual(reports("/delivery-gone"), [gone, gone]);
    // The 410 is a failed delivery too.
    assert.deepEqual((reports("/delivery-results")[0] as { results: { host: string; failed: number; last_error: string }[] }).results.map((result) => [result.host, result.failed, result.last_error]), [["remote.example", 1, "410"]]);
  } finally {
    restore();
  }
});

Deno.test({ name: "the circuit breaker of Fedify tells each change of the state of a host, and the sidecar writes one log line for it", sanitizeOps: false, sanitizeResources: false }, async () => {
  const { sidecar, inboxStatuses, requests, setTasks, setAck, restore } = setup({ queue: new InProcessMessageQueue() });
  const decoder = new TextDecoder();
  let written = "";
  const streams = [Deno.stdout, Deno.stderr] as { writeSync(data: Uint8Array): number }[];
  const originals = streams.map((stream) => stream.writeSync);
  for (const stream of streams) {
    stream.writeSync = (data: Uint8Array) => {
      written += decoder.decode(data);
      return data.length;
    };
  }
  try {
    // Five deliveries to one host fail with 503 (the two knocks of each one): the default policy of Fedify opens the circuit of the host.
    inboxStatuses.set("failing.example", new Array(10).fill(503));
    setTasks([1, 2, 3, 4, 5].map((n) => task(70 + n, "undo_follow", `https://failing.example/users/u${n}`, String(70 + n))));
    for (let n = 1; n <= 5; n += 1) setAck(70 + n);
    assert.equal(await sidecar.processClientTasks(), 5);
    await waitFor(() => written.includes("circuit breaker of failing.example: closed -> open"), "log line of the circuit breaker");
    assert.match(written, /^\d{4}-\d{2}-\d{2}T[0-9:.]+Z WARNING \[fedify\.sidecar\] circuit breaker of failing\.example: closed -> open$/m);
    assert.equal(requests.filter((request) => request.startsWith("POST https://failing.example/")).length, 10);
  } finally {
    streams.forEach((stream, index) => (stream.writeSync = originals[index]));
    restore();
  }
});

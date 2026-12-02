// Diagnostic records of the federation traffic (contract 1.26): the delivery journal at the fetch function, and the record of each inbox request that failed the signature check.
// The journal tests give the journal a stub of the network. The inbox tests send signed requests to a sidecar in this process: the remote server is a key pair and an actor document in the stub of the global fetch.

import assert from "node:assert/strict";
import { generateCryptoKeyPair, MemoryKvStore, signRequest } from "@fedify/fedify";
import { CryptographicKey, Endpoints, Follow, Person } from "@fedify/fedify/vocab";
import { UrlError } from "jsr:@fedify/vocab-runtime@^2.4.6";
import { FederationDiagnostics } from "../src/diagnostics.ts";
import { InternalApi } from "../src/internal_api.ts";
import { Sidecar } from "../src/sidecar.ts";
import { fakeClaire, KEY } from "./fixtures.ts";

const ORIGIN = "https://claire.example.com";
const ALICE = "116412345678901234";
const ALICE_URL = `${ORIGIN}/ap/actors/${ALICE}`;
const AS2 = "application/activity+json";
const ACCEPTED = { decision: "accepted", reply: "accept", reason: null };

const remoteKeys = await generateCryptoKeyPair("RSASSA-PKCS1-v1_5");

// A POST of an activity of alice to an inbox, as Fedify sends it: a Request with a body and a signature header.
function post(inbox: string, form: "rfc9421" | "draft-cavage", id = `${ALICE_URL}#accepts/00112233445566778899aabbccddeeff`): Request {
  const headers: Record<string, string> = { "content-type": AS2 };
  if (form === "rfc9421") {
    headers["signature-input"] = `sig1=("@method" "@target-uri" "content-digest");keyid="${ALICE_URL}#main-key";created=1800000000`;
    headers.signature = "sig1=:AAAA:";
  } else headers.signature = `keyId="${ALICE_URL}#main-key",algorithm="rsa-sha256",headers="(request-target) host date digest",signature="AAAA"`;
  return new Request(inbox, { method: "POST", headers, body: JSON.stringify({ id, type: "Accept", actor: ALICE_URL, object: { id: "https://remote.example/activities/1", type: "Follow" } }) });
}

Deno.test("the journal records a 2xx delivery with the inbox kind, the signature form, and the addresses of this server only", async () => {
  let now = 1_800_000_000;
  const diagnostics = new FederationDiagnostics(() => now);
  diagnostics.noteSharedInbox("https://remote.example/inbox");
  const send = diagnostics.wrap(() => Promise.resolve(new Response(null, { status: 202 })));
  assert.equal((await send(post("https://Remote.example/inbox", "draft-cavage"))).status, 202);
  now += 10;
  // An activity ID on another origin than the actor is not an address of this server: the journal leaves it out.
  await send(post("https://remote.example/users/bob/inbox", "rfc9421", "https://other.example/activities/9"));
  // A GET (a key fetch or a document fetch) is not a delivery.
  await send(new Request("https://remote.example/users/bob", { headers: { accept: AS2 } }));
  const { deliveries } = diagnostics.snapshot();
  assert.deepEqual(deliveries.map((d) => [d.host, d.inbox, d.signature, d.status, d.activity_id === null, d.knock, d.attempt]), [
    ["remote.example", "personal", "rfc9421", 202, true, 1, 1],
    ["remote.example", "shared", "draft-cavage", 202, false, 1, 1],
  ]);
  assert.deepEqual(deliveries[1], { at: 1_800_000_000, host: "remote.example", inbox: "shared", kind: "account", type: "Accept", activity_id: `${ALICE_URL}#accepts/00112233445566778899aabbccddeeff`, actor: ALICE_URL, object_id: null, signature: "draft-cavage", status: 202, error: null, knock: 1, attempt: 1 });
});

Deno.test("the journal shows the 401 of a first knock and the second knock in the other form as one attempt, and a later retry as the next attempt", async () => {
  let now = 1_800_000_000;
  const diagnostics = new FederationDiagnostics(() => now);
  const statuses = [401, 202, 500, 500];
  const send = diagnostics.wrap(() => Promise.resolve(new Response(null, { status: statuses.shift()! })));
  const inbox = "https://remote.example/users/bob/inbox";
  await send(post(inbox, "rfc9421"));
  now += 1;
  await send(post(inbox, "draft-cavage"));
  // The queue of Fedify sends the activity again later: a new attempt with its own two knocks.
  now += 600;
  await send(post(inbox, "draft-cavage"));
  now += 1;
  await send(post(inbox, "rfc9421"));
  assert.deepEqual(diagnostics.snapshot().deliveries.reverse().map((d) => [d.signature, d.status, d.knock, d.attempt]), [
    ["rfc9421", 401, 1, 1],
    ["draft-cavage", 202, 2, 1],
    ["draft-cavage", 500, 1, 2],
    ["rfc9421", 500, 2, 2],
  ]);
});

Deno.test("the journal records a network error with its class, and an address that the check of Fedify refused before the request", async () => {
  const now = 1_800_000_000;
  const diagnostics = new FederationDiagnostics(() => now);
  const send = diagnostics.wrap(() => Promise.reject(new TypeError("error sending request: connection refused (os error 111)")));
  await assert.rejects(send(post("https://down.example/inbox", "draft-cavage")), TypeError);
  // The address check of Fedify refuses a private address before the fetch: the error handler of the outbox queue gives it to the journal.
  diagnostics.outboxError(new UrlError("Invalid or private address: 192.168.153.23"), { id: `${ALICE_URL}#accepts/aa`, type: "Accept", actor: ALICE_URL, object: null });
  // An error that the fetch saw is in the journal already: a SendActivityError of Fedify makes no second record.
  diagnostics.outboxError(Object.assign(new Error("Failed to send activity"), { name: "SendActivityError" }), { id: `${ALICE_URL}#accepts/bb`, type: "Accept", actor: ALICE_URL, object: null });
  assert.deepEqual(diagnostics.snapshot().deliveries.map((d) => [d.host, d.status, d.error, d.activity_id]), [
    [null, null, "not_permitted", `${ALICE_URL}#accepts/aa`],
    ["down.example", null, "connect", `${ALICE_URL}#accepts/00112233445566778899aabbccddeeff`],
  ]);
});

Deno.test("the records end after 24 hours, and the counts of the rejections are by host, reason, and type", () => {
  let now = 1_800_000_000;
  const diagnostics = new FederationDiagnostics(() => now);
  for (let i = 0; i < 3; i++) diagnostics.inboundRejected({ host: "Remote.example", inbox: "personal", type: "Follow", reason: "key_address_refused", signature: "draft-cavage" });
  diagnostics.inboundRejected({ host: "other.example", inbox: "shared", type: "Create", reason: "invalid_signature", signature: "rfc9421" });
  diagnostics.inboundDecision({ host: "remote.example", inbox: "personal", type: "Follow", decision: "rejected", reason: "recipient_mismatch", recipient: ALICE, object_id: ALICE_URL });
  const first = diagnostics.snapshot();
  assert.deepEqual(first.inbound_rejected_by.map((c) => [c.host, c.reason, c.type, c.count]), [["remote.example", "key_address_refused", "Follow", 3], ["other.example", "invalid_signature", "Create", 1]]);
  assert.equal(first.inbound_rejections.length, 4);
  assert.equal(first.inbound_decisions[0].decision, "rejected");
  now += 86_400 + 3600;
  assert.deepEqual(diagnostics.snapshot(), { window_seconds: 86_400, deliveries: [], inbound_rejections: [], inbound_rejected_by: [], inbound_decisions: [] });
});

async function remoteActor(iri: string): Promise<unknown> {
  const actor = new Person({
    id: new URL(iri),
    preferredUsername: iri.split("/").pop(),
    inbox: new URL(`${iri}/inbox`),
    endpoints: new Endpoints({ sharedInbox: new URL(`${new URL(iri).origin}/inbox`) }),
    publicKey: new CryptographicKey({ id: new URL(`${iri}#main-key`), owner: new URL(iri), publicKey: remoteKeys.publicKey }),
  });
  return await actor.toJsonLd();
}

// A sidecar with the journal around the global fetch, as main.ts sets it. The remote server: `gone.example` answers 410 for each document; an inbox POST gets the next status of `inboxStatuses`, else 202.
function setup() {
  const fake = fakeClaire();
  fake.decision = ACCEPTED;
  const api = new InternalApi({ key: KEY, transport: fake.transport, now: () => fake.now });
  // The clock of the sidecar is the clock of Fedify: the time window check of the record uses it.
  const sidecar = new Sidecar({ api, kv: new MemoryKvStore(), now: () => Date.now() / 1000 });
  const inboxStatuses: number[] = [];
  const realFetch = globalThis.fetch;
  globalThis.fetch = sidecar.diagnostics.wrap(async (input: RequestInfo | URL, init?: RequestInit) => {
    const request = new Request(input, init);
    if (request.method === "GET") {
      if (new URL(request.url).hostname === "gone.example") return new Response("Gone", { status: 410 });
      return new Response(JSON.stringify(await remoteActor(request.url.split("#")[0])), { headers: { "content-type": AS2 } });
    }
    await request.body?.cancel();
    return new Response(null, { status: inboxStatuses.shift() ?? 202 });
  });
  const follow = async (path: string, actor: string, options: { key?: CryptoKey; sign?: boolean } = {}) => {
    const body = await new Follow({ id: new URL(`${new URL(actor).origin}/activities/1`), actor: new URL(actor), object: new URL(ALICE_URL) }).toJsonLd();
    let request = new Request(`${ORIGIN}${path}`, { method: "POST", headers: { "content-type": AS2 }, body: JSON.stringify(body) });
    if (options.sign !== false) request = await signRequest(request, options.key ?? remoteKeys.privateKey, new URL(`${actor}#main-key`));
    const response = await sidecar.handle(request);
    await response.body?.cancel();
    return response.status;
  };
  return { fake, sidecar, follow, inboxStatuses, restore: () => (globalThis.fetch = realFetch) };
}

Deno.test("the Accept of a Follow passes through the journal, also the 401 of the first knock that Fedify repeats in the other form", async () => {
  const { sidecar, follow, inboxStatuses, restore } = setup();
  try {
    inboxStatuses.push(401);
    assert.equal(await follow(`/ap/actors/${ALICE}/inbox`, "https://remote.example/users/bob"), 202);
    const deliveries = sidecar.diagnostics.snapshot().deliveries.reverse();
    assert.deepEqual(deliveries.map((d) => [d.host, d.inbox, d.type, d.status, d.knock, d.attempt]), [
      ["remote.example", "personal", "Accept", 401, 1, 1],
      ["remote.example", "personal", "Accept", 202, 2, 1],
    ]);
    assert.notEqual(deliveries[0].signature, deliveries[1].signature);
    assert.ok(deliveries[1].activity_id?.startsWith(`${ALICE_URL}#accepts/`), String(deliveries[1].activity_id));
  } finally {
    restore();
  }
});

Deno.test("each inbox request that fails the signature check gets a record with the host of the key, the activity type, and the reason", async () => {
  const { fake, sidecar, follow, restore } = setup();
  try {
    const other = await generateCryptoKeyPair("RSASSA-PKCS1-v1_5");
    assert.equal(await follow(`/ap/actors/${ALICE}/inbox`, "https://remote.example/users/bob", { key: other.privateKey }), 401);
    assert.equal(await follow("/ap/inbox", "https://remote.example/users/bob", { sign: false }), 401);
    assert.equal(await follow(`/ap/actors/${ALICE}/inbox`, "https://gone.example/users/carol"), 401);
    // The key host is at a private address: the address check of Fedify refuses the key fetch (key_address.ts).
    assert.equal(await follow(`/ap/actors/${ALICE}/inbox`, "https://192.168.153.23/users/dan"), 401);
    assert.deepEqual(fake.events, []);
    const { inbound_rejections, inbound_rejected_by } = sidecar.diagnostics.snapshot();
    assert.deepEqual(inbound_rejections.reverse().map((r) => [r.host, r.inbox, r.type, r.reason, r.signature]), [
      ["remote.example", "personal", "Follow", "invalid_signature", "draft-cavage"],
      ["remote.example", "shared", "Follow", "no_signature", null],
      ["gone.example", "personal", "Follow", "key_fetch_failed:410", "draft-cavage"],
      ["192.168.153.23", "personal", "Follow", "key_address_refused", "draft-cavage"],
    ]);
    assert.equal(inbound_rejected_by.length, 4);
  } finally {
    restore();
  }
});

Deno.test("a verified Follow that Claire rejects gets a decision record with the reason of Claire", async () => {
  const { fake, sidecar, follow, restore } = setup();
  try {
    fake.decision = { decision: "rejected", reply: null, reason: "recipient_mismatch" };
    assert.equal(await follow(`/ap/actors/${ALICE}/inbox`, "https://remote.example/users/bob"), 202);
    const [decision] = sidecar.diagnostics.snapshot().inbound_decisions;
    assert.deepEqual({ ...decision, at: 0 }, { at: 0, host: "remote.example", inbox: "personal", type: "Follow", decision: "rejected", reason: "recipient_mismatch", recipient: ALICE, object_id: ALICE_URL });
  } finally {
    restore();
  }
});

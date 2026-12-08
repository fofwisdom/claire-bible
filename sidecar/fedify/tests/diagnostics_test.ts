// Diagnostic records of the federation traffic (contract 1.26): the delivery journal at the fetch function, and the record of each inbox request that failed the signature check.
// The journal tests give the journal a stub of the network. The inbox tests send signed requests to a sidecar in this process: the remote server is a key pair and an actor document in the stub of the global fetch.

import assert from "node:assert/strict";
import { generateCryptoKeyPair, MemoryKvStore, signRequest } from "@fedify/fedify";
import { CryptographicKey, Endpoints, Follow, Person } from "@fedify/fedify/vocab";
import { UrlError } from "@fedify/vocab-runtime";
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

Deno.test("the journal records successful deliveries, knowledge deliveries, and circuit breaker drops with own-origin filtering", () => {
  let now = 1_800_000_000;
  const diagnostics = new FederationDiagnostics(() => now);
  diagnostics.reports.setOwnHost("claire.example.com");
  diagnostics.noteSharedInbox("https://remote.example/inbox");

  diagnostics.recordDeliverySuccess("https://Remote.example/inbox", "Accept", "account", { activityId: `${ALICE_URL}#accepts/00112233445566778899aabbccddeeff`, actor: ALICE_URL, inbox: "shared", status: 202 });
  now += 10;
  // An activity ID on another origin is not kept; host names from meter attributes resolve inbox kind to personal when omitted.
  diagnostics.recordDeliverySuccess("https://remote.example", "Follow", "account", { activityId: "https://other.example/activities/9", actor: ALICE_URL, status: 202 });
  // Knowledge deliveries carry kind "knowledge" and map outcome errors to statuses/classes.
  diagnostics.recordKnowledgeDelivery({ result: "delivered", error: null }, { recipient: "https://remote.example/ap/kb/0/inbox", activity: { type: "Create", id: `${ORIGIN}/ap/kb/1/activities/1`, actor: `${ORIGIN}/ap/kb/1` } });
  diagnostics.recordKnowledgeDelivery({ result: "failed", error: "inbox_status_503" }, { recipient: "https://down.example/ap/kb/0/inbox", activity: { type: "Offer", id: "https://other.example/kb/1", actor: `${ORIGIN}/ap/actors/server` } });
  // Circuit breaker drops record error "other" without forwarding to server_reports.
  diagnostics.recordCircuitBreakerDrop("Breaker.example", "Create");

  const { deliveries } = diagnostics.snapshot();
  assert.deepEqual(deliveries.map((d) => [d.host, d.inbox, d.kind, d.type, d.status, d.error, d.activity_id === null, d.knock, d.attempt]), [
    ["breaker.example", "personal", "account", "Create", null, "other", true, 1, 1],
    ["down.example", "personal", "knowledge", "Offer", 503, null, true, 1, 1],
    ["remote.example", "personal", "knowledge", "Create", 202, null, false, 1, 1],
    ["remote.example", "personal", "account", "Follow", 202, null, true, 1, 1],
    ["remote.example", "shared", "account", "Accept", 202, null, false, 1, 1],
  ]);
  assert.deepEqual(deliveries[4], { at: 1_800_000_000, host: "remote.example", inbox: "shared", kind: "account", type: "Accept", activity_id: `${ALICE_URL}#accepts/00112233445566778899aabbccddeeff`, actor: ALICE_URL, object_id: null, signature: null, status: 202, error: null, knock: 1, attempt: 1 });
});

Deno.test("outboxError records UrlError, SendActivityError, and network error classes", () => {
  let now = 1_800_000_000;
  const diagnostics = new FederationDiagnostics(() => now);
  diagnostics.noteSharedInbox("https://shared.example/inbox");

  // Private or invalid address rejected before HTTP request.
  diagnostics.outboxError(new UrlError("Invalid or private address: 192.168.153.23"), { id: `${ALICE_URL}#accepts/aa`, type: "Accept", actor: ALICE_URL, object: null });
  now += 1;
  // SendActivityError from Fedify carries inbox URL and statusCode.
  diagnostics.outboxError(Object.assign(new Error("Failed to send activity: 503 Service Unavailable"), { name: "SendActivityError", statusCode: 503, inbox: new URL("https://Shared.example/inbox") }), { id: `${ALICE_URL}#accepts/bb`, type: "Create", actor: ALICE_URL, object: null });
  now += 1;
  // Network error mapped to its failure class.
  diagnostics.outboxError(Object.assign(new TypeError("error sending request: connection refused (os error 111)"), { inbox: new URL("https://down.example/users/bob/inbox") }), { id: `${ALICE_URL}#accepts/cc`, type: "Follow", actor: ALICE_URL, object: null });

  assert.deepEqual(diagnostics.snapshot().deliveries.map((d) => [d.host, d.inbox, d.status, d.error, d.activity_id]), [
    ["down.example", "personal", null, "connect", `${ALICE_URL}#accepts/cc`],
    ["shared.example", "shared", 503, null, `${ALICE_URL}#accepts/bb`],
    [null, "personal", null, "not_permitted", `${ALICE_URL}#accepts/aa`],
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
  const posts: string[] = [];
  const realFetch = globalThis.fetch;
  globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const request = new Request(input, init);
    if (request.method === "GET") {
      if (new URL(request.url).hostname === "gone.example") return new Response("Gone", { status: 410 });
      return new Response(JSON.stringify(await remoteActor(request.url.split("#")[0])), { headers: { "content-type": AS2 } });
    }
    posts.push(request.url);
    await request.body?.cancel();
    return new Response(null, { status: inboxStatuses.shift() ?? 202 });
  };
  const follow = async (path: string, actor: string, options: { key?: CryptoKey; sign?: boolean } = {}) => {
    const body = await new Follow({ id: new URL(`${new URL(actor).origin}/activities/1`), actor: new URL(actor), object: new URL(ALICE_URL) }).toJsonLd();
    let request = new Request(`${ORIGIN}${path}`, { method: "POST", headers: { "content-type": AS2 }, body: JSON.stringify(body) });
    if (options.sign !== false) request = await signRequest(request, options.key ?? remoteKeys.privateKey, new URL(`${actor}#main-key`));
    const response = await sidecar.handle(request);
    await response.body?.cancel();
    return response.status;
  };
  return { fake, sidecar, follow, inboxStatuses, posts, restore: () => (globalThis.fetch = realFetch) };
}

Deno.test("the Accept of a Follow records one final delivery outcome in the journal after Fedify completes the double knock", async () => {
  const { sidecar, follow, inboxStatuses, posts, restore } = setup();
  try {
    inboxStatuses.push(401);
    assert.equal(await follow(`/ap/actors/${ALICE}/inbox`, "https://remote.example/users/bob"), 202);
    assert.equal(posts.length, 2);
    const deliveries = sidecar.diagnostics.snapshot().deliveries;
    assert.deepEqual(deliveries.map((d) => [d.host, d.inbox, d.type, d.status, d.signature, d.knock, d.attempt]), [
      ["remote.example", "personal", "Accept", 202, null, 1, 1],
    ]);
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
    // RFC 9421 POST on standard inbox without content-digest signed is rejected uniformly before Fedify verification.
    const body = await new Follow({ id: new URL("https://remote.example/activities/2"), actor: new URL("https://remote.example/users/bob"), object: new URL(ALICE_URL) }).toJsonLd();
    const unsignedDigest = new Request(`${ORIGIN}/ap/inbox`, {
      method: "POST",
      headers: {
        "content-type": AS2,
        "signature-input": `sig1=("@method" "@target-uri");keyid="https://remote.example/users/bob#main-key";created=1800000000`,
        signature: "sig1=:AAAA:",
      },
      body: JSON.stringify(body),
    });
    const digestRes = await sidecar.handle(unsignedDigest);
    await digestRes.body?.cancel();
    assert.equal(digestRes.status, 401);
    assert.deepEqual(fake.events, []);
    const { inbound_rejections, inbound_rejected_by } = sidecar.diagnostics.snapshot();
    assert.deepEqual(inbound_rejections.reverse().map((r) => [r.host, r.inbox, r.type, r.reason, r.signature]), [
      ["remote.example", "personal", "Follow", "invalid_signature", "draft-cavage"],
      ["remote.example", "shared", "Follow", "no_signature", null],
      ["gone.example", "personal", "Follow", "key_fetch_failed:410", "draft-cavage"],
      ["192.168.153.23", "personal", "Follow", "key_address_refused", "draft-cavage"],
      ["remote.example", "shared", "Follow", "digest_not_signed", "rfc9421"],
    ]);
    assert.equal(inbound_rejected_by.length, 5);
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

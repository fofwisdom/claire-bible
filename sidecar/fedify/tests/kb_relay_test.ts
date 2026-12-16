// Tests for Wave 1 Decision 2B: host KB actor inbox (/ap/kb/{number}/inbox) relay fanout, KV dedup, and inbound KB-relayed OIP verification.

import assert from "node:assert/strict";
import { generateCryptoKeyPair, MemoryKvStore, signObject, signRequest } from "@fedify/fedify";
import { Create, CryptographicKey, Delete, Endpoints, Group, Note, Person, Update } from "@fedify/fedify/vocab";
import { InternalApi } from "../src/internal_api.ts";
import { didKeyMaterialFromPair } from "../src/portable.ts";
import { Sidecar } from "../src/sidecar.ts";
import { fakeClaire, fixture, KEY } from "./fixtures.ts";

const ORIGIN = "https://claire.example.com";
const AS2 = "application/activity+json";
const KB_NUM = "1846000000000000100";
const KB_IRI = `${ORIGIN}/ap/kb/${KB_NUM}`;
const REMOTE_KB_IRI = "https://remote.example/ap/kb/77";
const PREFIX = "/internal/federation/v1";
const ALICE = "116412345678901234";

const carolRsa = await generateCryptoKeyPair("RSASSA-PKCS1-v1_5");
const carolEd = await generateCryptoKeyPair("Ed25519");
const carolDid = await didKeyMaterialFromPair(carolEd.privateKey, carolEd.publicKey);
const CAROL_IRI = `https://remote.example/.well-known/apgateway/${carolDid.did}/ap/actors/99`;

const danRsa = await generateCryptoKeyPair("RSASSA-PKCS1-v1_5");
const DAN_IRI = "https://other.example/users/dan";

const erinRsa = await generateCryptoKeyPair("RSASSA-PKCS1-v1_5");
const ERIN_IRI = "https://third.example/users/erin";

const localKbRsa = await generateCryptoKeyPair("RSASSA-PKCS1-v1_5");
const remoteKbRsa = await generateCryptoKeyPair("RSASSA-PKCS1-v1_5");

function stripJwkExtras(jwk: Record<string, unknown>): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [k, v] of Object.entries(jwk)) {
    if (typeof v === "string") out[k] = v;
  }
  return out;
}

async function jwkPair(pair: CryptoKeyPair) {
  return {
    alg: "rsa2048",
    public_jwk: stripJwkExtras(await crypto.subtle.exportKey("jwk", pair.publicKey) as Record<string, unknown>),
    private_jwk: stripJwkExtras(await crypto.subtle.exportKey("jwk", pair.privateKey) as Record<string, unknown>),
  };
}

async function portableActorDoc(iri: string, rsaPair: CryptoKeyPair, did: typeof carolDid) {
  const actor = new Person({
    id: new URL(iri),
    preferredUsername: "carol",
    inbox: new URL(`${iri}/inbox`),
    endpoints: new Endpoints({ sharedInbox: new URL("https://remote.example/inbox") }),
    gateways: [new URL("https://remote.example")],
    publicKey: new CryptographicKey({ id: new URL(`${iri}#main-key`), owner: new URL(iri), publicKey: rsaPair.publicKey }),
    assertionMethod: did.verificationMethod,
  });
  return await (await signObject(actor, did.privateKey, did.verificationMethod)).toJsonLd();
}

async function simpleActorDoc(iri: string, rsaPair: CryptoKeyPair, isGroup = false) {
  const Cls = isGroup ? Group : Person;
  return await new Cls({
    id: new URL(iri),
    preferredUsername: isGroup ? "kb" : iri.split("/").pop() ?? "u",
    inbox: new URL(`${iri}/inbox`),
    endpoints: new Endpoints({ sharedInbox: new URL(`${new URL(iri).origin}/inbox`) }),
    publicKey: new CryptographicKey({ id: new URL(`${iri}#main-key`), owner: new URL(iri), publicKey: rsaPair.publicKey }),
  }).toJsonLd();
}

function setup() {
  const fake = fakeClaire();
  fake.config = { allow_private_addresses: true };
  const deliveries: { url: string; headers: Headers; body: Record<string, unknown> }[] = [];
  const kbInboxEventsCalls: Record<string, unknown>[] = [];
  const realFetch = globalThis.fetch;
  globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const req = new Request(input, init);
    const clean = req.url.split("#")[0];
    if (req.method === "POST") {
      deliveries.push({ url: req.url, headers: new Headers(req.headers), body: JSON.parse(await req.text()) });
      return new Response(null, { status: 202 });
    }
    if (clean === CAROL_IRI) return new Response(JSON.stringify(await portableActorDoc(CAROL_IRI, carolRsa, carolDid)), { headers: { "content-type": AS2 } });
    if (clean === DAN_IRI) return new Response(JSON.stringify(await simpleActorDoc(DAN_IRI, danRsa)), { headers: { "content-type": AS2 } });
    if (clean === ERIN_IRI) return new Response(JSON.stringify(await simpleActorDoc(ERIN_IRI, erinRsa)), { headers: { "content-type": AS2 } });
    if (clean === REMOTE_KB_IRI) return new Response(JSON.stringify(await simpleActorDoc(REMOTE_KB_IRI, remoteKbRsa, true)), { headers: { "content-type": AS2 } });
    if (clean === carolDid.did || clean.startsWith("did:key:")) {
      return new Response(JSON.stringify({ "@context": "https://w3id.org/security/multikey/v1", id: carolDid.verificationMethod.href, type: "Multikey", controller: CAROL_IRI }), { headers: { "content-type": AS2 } });
    }
    return new Response("Not Found", { status: 404 });
  };
  const baseTransport = fake.transport;
  const wrappedFake = {
    ...fake,
    transport: async (req: Request) => {
      const url = new URL(req.url);
      if (req.method === "POST" && url.pathname === `${PREFIX}/kb-inbox-events`) {
        kbInboxEventsCalls.push(JSON.parse(await req.clone().text()));
      }
      return await baseTransport(req);
    },
  };
  const kbApi = new InternalApi({ key: KEY, transport: wrappedFake.transport, now: () => fake.now });
  const kbSidecar = new Sidecar({ api: kbApi, kv: new MemoryKvStore(), now: () => fake.now });
  return { fake, sidecar: kbSidecar, deliveries, kbInboxEventsCalls, restore: () => (globalThis.fetch = realFetch) };
}

Deno.test("host KB actor inbox verifies HTTP sig + OIP, relays signed by KB #main-key to personal inboxes, and deduplicates", async () => {
  const { fake, sidecar, deliveries, kbInboxEventsCalls, restore } = setup();
  try {
    fake.overrides.set(`GET ${PREFIX}/knowledge-kb-actors/${KB_NUM}/keys`, {
      status: 200,
      response: { public_id: KB_NUM, keys: [await jwkPair(localKbRsa)] },
    });
    fake.overrides.set(`POST ${PREFIX}/kb-inbox-events`, {
      status: 200,
      response: { accepted: true, reason: null, relay_recipients: [DAN_IRI, ERIN_IRI] },
    });

    const note = await signObject(
      new Note({
        id: new URL(`https://remote.example/.well-known/apgateway/${carolDid.did}/ap/objects/500`),
        attribution: new URL(CAROL_IRI),
        content: "<p>KB note from Carol</p>",
        to: new URL(KB_IRI),
        audience: new URL(KB_IRI),
      }),
      carolEd.privateKey,
      carolDid.verificationMethod,
    );
    const create = await signObject(
      new Create({
        id: new URL(`https://remote.example/.well-known/apgateway/${carolDid.did}/ap/objects/500#create`),
        actor: new URL(CAROL_IRI),
        to: new URL(KB_IRI),
        audience: new URL(KB_IRI),
        object: note,
      }),
      carolEd.privateKey,
      carolDid.verificationMethod,
    );
    const createDoc = await create.toJsonLd() as Record<string, unknown>;

    // 1. Unsigned request -> 401.
    const unsigned = await sidecar.handle(new Request(`${KB_IRI}/inbox`, { method: "POST", headers: { "content-type": AS2 }, body: JSON.stringify(createDoc) }));
    assert.equal(unsigned.status, 401);
    await unsigned.body?.cancel();

    // 2. Signed with mismatched actor key (Dan signing Carol's Create) -> 401.
    const wrongSig = await signRequest(
      new Request(`${KB_IRI}/inbox`, { method: "POST", headers: { "content-type": AS2 }, body: JSON.stringify(createDoc) }),
      danRsa.privateKey,
      new URL(`${DAN_IRI}#main-key`),
      { currentTime: Temporal.Instant.fromEpochMilliseconds(fake.now * 1000) },
    );
    const mismatchRes = await sidecar.handle(wrongSig);
    assert.equal(mismatchRes.status, 401);
    await mismatchRes.body?.cancel();

    // 3. Valid HTTP sig by Carol + valid OIP -> 202, calls kb-inbox-events, relays to Dan & Erin personal inboxes with KB #main-key.
    const validReq = await signRequest(
      new Request(`${KB_IRI}/inbox`, { method: "POST", headers: { "content-type": AS2 }, body: JSON.stringify(createDoc) }),
      carolRsa.privateKey,
      new URL(`${CAROL_IRI}#main-key`),
      { currentTime: Temporal.Instant.fromEpochMilliseconds(fake.now * 1000) },
    );
    const okRes = await sidecar.handle(validReq);
    assert.equal(okRes.status, 202);
    await okRes.body?.cancel();

    assert.equal(kbInboxEventsCalls.length, 1);
    assert.equal(kbInboxEventsCalls[0].kb_number, KB_NUM);
    assert.equal(kbInboxEventsCalls[0].activity_type, "Create");
    assert.equal(kbInboxEventsCalls[0].signer_actor_iri, CAROL_IRI);
    assert.equal(kbInboxEventsCalls[0].verified_oip, true);
    const sentObj = kbInboxEventsCalls[0].object as Record<string, unknown>;
    assert.equal(sentObj.visibility, "kb");
    assert.equal(sentObj.target_kb_iri, KB_IRI);

    assert.deepEqual(deliveries.map((d) => d.url).sort(), [`${DAN_IRI}/inbox`, `${ERIN_IRI}/inbox`]);
    for (const d of deliveries) {
      const sigInput = d.headers.get("signature-input") ?? "";
      assert.ok(sigInput.includes(`${KB_IRI}#main-key`), `expected KB keyId in ${sigInput}`);
      assert.ok(!("bto" in d.body) && !("bcc" in d.body));
    }

    // 4. Duplicate delivery of same activity_id is deduplicated in KV and does not re-relay.
    deliveries.length = 0;
    const dupReq = await signRequest(
      new Request(`${KB_IRI}/inbox`, { method: "POST", headers: { "content-type": AS2 }, body: JSON.stringify(createDoc) }),
      carolRsa.privateKey,
      new URL(`${CAROL_IRI}#main-key`),
      { currentTime: Temporal.Instant.fromEpochMilliseconds(fake.now * 1000) },
    );
    const dupRes = await sidecar.handle(dupReq);
    assert.equal(dupRes.status, 202);
    await dupRes.body?.cancel();
    assert.equal(deliveries.length, 0);

    // 5. Update and Delete activities also route to kb-inbox-events.
    const updateDoc = await (await signObject(
      new Update({
        id: new URL(`https://remote.example/.well-known/apgateway/${carolDid.did}/ap/objects/500#updates/1`),
        actor: new URL(CAROL_IRI),
        to: new URL(KB_IRI),
        audience: new URL(KB_IRI),
        object: note,
      }),
      carolEd.privateKey,
      carolDid.verificationMethod,
    )).toJsonLd();
    const updReq = await signRequest(
      new Request(`${KB_IRI}/inbox`, { method: "POST", headers: { "content-type": AS2 }, body: JSON.stringify(updateDoc) }),
      carolRsa.privateKey,
      new URL(`${CAROL_IRI}#main-key`),
      { currentTime: Temporal.Instant.fromEpochMilliseconds(fake.now * 1000) },
    );
    assert.equal((await sidecar.handle(updReq)).status, 202);

    const delDoc = await (await signObject(
      new Delete({
        id: new URL(`https://remote.example/.well-known/apgateway/${carolDid.did}/ap/objects/500#delete`),
        actor: new URL(CAROL_IRI),
        to: new URL(KB_IRI),
        object: new URL(`https://remote.example/.well-known/apgateway/${carolDid.did}/ap/objects/500`),
      }),
      carolEd.privateKey,
      carolDid.verificationMethod,
    )).toJsonLd();
    const delReq = await signRequest(
      new Request(`${KB_IRI}/inbox`, { method: "POST", headers: { "content-type": AS2 }, body: JSON.stringify(delDoc) }),
      carolRsa.privateKey,
      new URL(`${CAROL_IRI}#main-key`),
      { currentTime: Temporal.Instant.fromEpochMilliseconds(fake.now * 1000) },
    );
    assert.equal((await sidecar.handle(delReq)).status, 202);
    assert.equal(kbInboxEventsCalls[2].activity_type, "Update");
    assert.equal(kbInboxEventsCalls[3].activity_type, "Delete");
    assert.equal(kbInboxEventsCalls[3].deleted_iri, `https://remote.example/.well-known/apgateway/${carolDid.did}/ap/objects/500`);
  } finally {
    restore();
  }
});

Deno.test("personal inbox accepts KB-relayed Create with valid OIP and sets relayed_by_kb_iri even when author is unfollowed", async () => {
  const { fake, sidecar, restore } = setup();
  try {
    const aliceBase = fixture("actor").response as Record<string, unknown>;
    fake.overrides.set(`GET ${PREFIX}/actors/${ALICE}`, { status: 200, response: aliceBase });
    fake.timelineDecision = { decision: "accepted", reason: null, items: 1, notices: [], forward_actor_public_ids: [] };

    const note = await signObject(
      new Note({
        id: new URL(`https://remote.example/.well-known/apgateway/${carolDid.did}/ap/objects/501`),
        attribution: new URL(CAROL_IRI),
        content: "<p>Relayed KB post</p>",
        to: new URL(REMOTE_KB_IRI),
        audience: new URL(REMOTE_KB_IRI),
      }),
      carolEd.privateKey,
      carolDid.verificationMethod,
    );
    const createDoc = await new Create({
      id: new URL(`https://remote.example/.well-known/apgateway/${carolDid.did}/ap/objects/501#create`),
      actor: new URL(CAROL_IRI),
      to: new URL(REMOTE_KB_IRI),
      audience: new URL(REMOTE_KB_IRI),
      object: note,
    }).toJsonLd();

    // Remote KB relays the activity signed by remote KB's #main-key to Alice's personal inbox.
    const req = await signRequest(
      new Request(`${ORIGIN}/ap/actors/${ALICE}/inbox`, { method: "POST", headers: { "content-type": AS2 }, body: JSON.stringify(createDoc) }),
      remoteKbRsa.privateKey,
      new URL(`${REMOTE_KB_IRI}#main-key`),
      { currentTime: Temporal.Instant.fromEpochMilliseconds(fake.now * 1000) },
    );
    const res = await sidecar.handle(req);
    assert.equal(res.status, 202);
    await res.body?.cancel();

    assert.equal(fake.timelineEvents.length, 1);
    const ev = fake.timelineEvents[0];
    assert.equal(ev.relayed_by_kb_iri, REMOTE_KB_IRI);
    assert.equal(ev.public, false);
    const obj = ev.object as Record<string, unknown>;
    assert.equal(obj.visibility, "kb");
    assert.equal(obj.target_kb_iri, REMOTE_KB_IRI);
  } finally {
    restore();
  }
});

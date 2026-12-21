// Tests for Wave 1: real object/QuoteAuthorization .authorize(), 401/404 stealth-deny, private cache headers, no-303 leak, non-public audience delivery, and leakage guards (FNU6).

import assert from "node:assert/strict";
import { generateCryptoKeyPair, MemoryKvStore, signObject, signRequest } from "@fedify/fedify";
import { CryptographicKey, Endpoints, Multikey, Note, Person, PUBLIC_COLLECTION } from "@fedify/fedify/vocab";
import { walkAncestors, walkPosts } from "../src/context.ts";
import { readActorPosts } from "../src/fills.ts";
import { InternalApi, type NoteRecord, type TimelineEvent } from "../src/internal_api.ts";
import { fediverseLookup } from "../src/lookup.ts";
import { didKeyMaterialFromPair } from "../src/portable.ts";
import { Sidecar } from "../src/sidecar.ts";
import { fakeClaire, fixture, KEY } from "./fixtures.ts";

const ORIGIN = "https://claire.example.com";
const AS2 = "application/activity+json";
const ALICE = "116412345678901234";
const CAROL = "https://remote.example/users/carol";
const DAN = "https://other.example/users/dan";
const KB_IRI = "https://kb.example/ap/kb/42";
const KB_INBOX = "https://kb.example/ap/kb/42/inbox";
const PREFIX = "/internal/federation/v1";
const PUBLIC = PUBLIC_COLLECTION.href;

const carolKeys = await generateCryptoKeyPair("RSASSA-PKCS1-v1_5");
const carolEdKeys = await generateCryptoKeyPair("Ed25519");
const danKeys = await generateCryptoKeyPair("RSASSA-PKCS1-v1_5");
const aliceEdKeys = await generateCryptoKeyPair("Ed25519");
const aliceDidMaterial = await didKeyMaterialFromPair(aliceEdKeys.privateKey, aliceEdKeys.publicKey);

function stripJwkExtras(jwk: Record<string, unknown>): Record<string, string> {
  const out: Record<string, string> = {};
  for (const [k, v] of Object.entries(jwk)) {
    if (typeof v === "string") out[k] = v;
  }
  return out;
}

async function makeDidKeys() {
  const jwkPriv = stripJwkExtras(await crypto.subtle.exportKey("jwk", aliceEdKeys.privateKey) as Record<string, unknown>);
  const jwkPub = stripJwkExtras(await crypto.subtle.exportKey("jwk", aliceEdKeys.publicKey) as Record<string, unknown>);
  const rsa = await generateCryptoKeyPair("RSASSA-PKCS1-v1_5");
  const rsaPriv = stripJwkExtras(await crypto.subtle.exportKey("jwk", rsa.privateKey) as Record<string, unknown>);
  const rsaPub = stripJwkExtras(await crypto.subtle.exportKey("jwk", rsa.publicKey) as Record<string, unknown>);
  return [
    { alg: "rsa2048", public_jwk: rsaPub, private_jwk: rsaPriv },
    { alg: "portable_ed25519", public_jwk: jwkPub, private_jwk: jwkPriv },
  ];
}

async function actorDoc(iri: string, keyPair: CryptoKeyPair, assertionKey?: CryptoKeyPair): Promise<unknown> {
  const url = new URL(iri);
  const name = iri.split("/").pop() ?? "user";
  return await new Person({
    id: url,
    preferredUsername: name,
    inbox: new URL(`${iri}/inbox`),
    endpoints: new Endpoints({ sharedInbox: new URL(`${url.origin}/inbox`) }),
    publicKey: new CryptographicKey({ id: new URL(`${iri}#main-key`), owner: url, publicKey: keyPair.publicKey }),
    ...(assertionKey ? { assertionMethod: new Multikey({ id: new URL(`${iri}#ed25519-key`), controller: url, publicKey: assertionKey.publicKey }) } : {}),
  }).toJsonLd();
}

function baseNote(overrides: Partial<NoteRecord> = {}): NoteRecord {
  const raw = fixture("note").response as Record<string, unknown>;
  return {
    ...(raw as unknown as NoteRecord),
    visibility: "public",
    target_kb_iri: null,
    direct_recipients: [],
    kb_recipients: [],
    kb_relay_inbox: null,
    translations: [],
    ...overrides,
  };
}

function setup() {
  const fake = fakeClaire();
  fake.config = { allow_private_addresses: true };
  const api = new InternalApi({ key: KEY, transport: fake.transport, now: () => fake.now });
  const sidecar = new Sidecar({ api, kv: new MemoryKvStore(), now: () => fake.now });
  const deliveries: { url: string; body: Record<string, unknown> }[] = [];
  const realFetch = globalThis.fetch;
  globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const req = new Request(input, init);
    const clean = req.url.split("#")[0];
    if (req.method === "POST") {
      deliveries.push({ url: req.url, body: JSON.parse(await req.text()) });
      return new Response(null, { status: 202 });
    }
    if (clean === CAROL) return new Response(JSON.stringify(await actorDoc(CAROL, carolKeys, carolEdKeys)), { headers: { "content-type": AS2 } });
    if (clean === DAN) return new Response(JSON.stringify(await actorDoc(DAN, danKeys)), { headers: { "content-type": AS2 } });
    if (clean.startsWith(`${ORIGIN}/`)) return await sidecar.handle(req);
    return new Response("Not Found", { status: 404 });
  };
  const signedGet = async (url: string, signerIri: string, signerKey: CryptoKey) => {
    const req = await signRequest(new Request(url, { headers: { accept: AS2 } }), signerKey, new URL(`${signerIri}#main-key`));
    return await sidecar.handle(req);
  };
  return { fake, sidecar, deliveries, signedGet, restore: () => (globalThis.fetch = realFetch) };
}

Deno.test("non-public notes enforce 401 unsigned, 404 stealth-deny, private cache headers, and 406 on HTML Accept across classic and portable paths", async () => {
  const { fake, sidecar, signedGet, restore } = setup();
  try {
    const keys = await makeDidKeys();
    const actorBase = fixture("actor").response as Record<string, unknown>;
    fake.overrides.set(`GET ${PREFIX}/actors/${ALICE}`, {
      status: 200,
      response: { ...actorBase, portable_did: aliceDidMaterial.did, portable_actor_path: `/ap/actors/${ALICE}`, gateways: [ORIGIN], aliases: [], moved_to: null, hide_collections: false },
    });
    fake.overrides.set(`GET ${PREFIX}/actors/${ALICE}/keys`, { status: 200, response: { public_id: ALICE, keys } });

    const noteId = "816412345678901501";
    const dmRecord = baseNote({
      public_id: noteId,
      visibility: "direct",
      direct_recipients: [CAROL],
      mentions: [{ handle: "@carol@remote.example", iri: CAROL }],
      url: null,
      portable_did: aliceDidMaterial.did,
      portable_path: `/ap/objects/${noteId}`,
      attachments: [{
        kind: "image",
        url: `${ORIGIN}/media/federation/secret-img`,
        media_type: "image/png",
        name: "secret",
        width: 100,
        height: 100,
        blurhash: null,
        focal_point: null,
        poster_url: null,
        duration: null,
        digest_multibase: "zQmRN6wdp1S2A5EtjW9A3M1vKSBuQQGcgvuhoMUoEz4iiT5",
        poster_digest_multibase: null,
      }],
    });
    const customNoteId = "816412345678901508";
    const customDmRecord = baseNote({
      public_id: customNoteId,
      visibility: "direct",
      direct_recipients: [CAROL],
      mentions: [{ handle: "@carol@remote.example", iri: CAROL }],
      url: null,
      portable_did: aliceDidMaterial.did,
      portable_path: "/notes/dm-1",
    });
    fake.overrides.set(`GET ${PREFIX}/objects/${noteId}`, { status: 404, response: { error: "not_found" } });
    fake.overrides.set(`GET ${PREFIX}/notes/${noteId}`, { status: 200, response: dmRecord });
    fake.overrides.set(`GET ${PREFIX}/objects/${customNoteId}`, { status: 404, response: { error: "not_found" } });
    fake.overrides.set(`GET ${PREFIX}/notes/${customNoteId}`, { status: 200, response: customDmRecord });
    fake.overrides.set(`GET ${PREFIX}/portable?${new URLSearchParams({ did: aliceDidMaterial.did, path: "/notes/dm-1" })}`, {
      status: 200,
      response: { kind: "note", public_id: customNoteId, actor_public_id: ALICE },
    });

    const classicUrl = `${ORIGIN}/ap/objects/${noteId}`;
    const gatewayUrl = `${ORIGIN}/.well-known/apgateway/${aliceDidMaterial.did}/ap/objects/${noteId}`;
    const customUrl = `${ORIGIN}/.well-known/apgateway/${aliceDidMaterial.did}/notes/dm-1`;

    // 1. Unsigned GET returns 401 across all paths.
    for (const target of [classicUrl, gatewayUrl, customUrl]) {
      const res = await sidecar.handle(new Request(target, { headers: { accept: AS2 } }));
      assert.equal(res.status, 401, target);
      assert.equal(res.headers.get("cache-control"), "private, no-store");
      assert.equal(res.headers.get("vary"), "Accept, Signature");
      await res.body?.cancel();
    }

    // 2. Signed GET by non-audience Dan (authorize-object -> allowed: false) returns 404 stealth-deny.
    fake.overrides.set(`POST ${PREFIX}/authorize-object`, { status: 200, response: { allowed: false, public: false } });
    for (const target of [classicUrl, gatewayUrl, customUrl]) {
      const res = await signedGet(target, DAN, danKeys.privateKey);
      assert.equal(res.status, 404, target);
      assert.equal(res.headers.get("cache-control"), "private, no-store");
      assert.equal(res.headers.get("vary"), "Accept, Signature");
      await res.body?.cancel();
    }

    // 3. Signed GET by recipient Carol (authorize-object -> allowed: true) returns 200 with private, no-store, max-age=0 and omits hl: hashlink.
    fake.overrides.set(`POST ${PREFIX}/authorize-object`, { status: 200, response: { allowed: true, public: false } });
    for (const target of [classicUrl, gatewayUrl, customUrl]) {
      const res = await signedGet(target, CAROL, carolKeys.privateKey);
      assert.equal(res.status, 200, target);
      assert.equal(res.headers.get("cache-control"), "private, no-store, max-age=0");
      assert.equal(res.headers.get("vary"), "Accept, Signature");
      const json = await res.json() as Record<string, unknown>;
      assert.ok(!JSON.stringify(json).includes(PUBLIC), "must not leak Public collection");
      assert.ok(!JSON.stringify(json).includes("/hl:"), "must not emit hashlink for non-public media");
      assert.ok(!("bto" in json) && !("bcc" in json));
    }

    // 4. Browser Accept: text/html gets 406 (never 303 redirect).
    for (const target of [classicUrl, gatewayUrl, customUrl]) {
      const browser = await sidecar.handle(new Request(target, { headers: { accept: "text/html" } }));
      assert.equal(browser.status, 406, target);
      assert.equal(browser.headers.get("location"), null);
      await browser.body?.cancel();
    }
  } finally {
    restore();
  }
});

Deno.test("QuoteAuthorization for a non-public note requires signed audience authorization", async () => {
  const { fake, sidecar, signedGet, restore } = setup();
  try {
    const authId = "55";
    const noteId = "816412345678901502";
    fake.overrides.set(`GET ${PREFIX}/quote-authorizations/${authId}`, {
      status: 200,
      response: { id: authId, actor_public_id: ALICE, object_public_id: noteId, quoting_object_iri: "https://remote.example/notes/9" },
    });
    fake.overrides.set(`GET ${PREFIX}/notes/${noteId}`, {
      status: 200,
      response: baseNote({ public_id: noteId, visibility: "followers" }),
    });

    const url = `${ORIGIN}/ap/quote-authorizations/${authId}`;
    const unsigned = await sidecar.handle(new Request(url, { headers: { accept: AS2 } }));
    assert.equal(unsigned.status, 401);
    await unsigned.body?.cancel();

    fake.overrides.set(`POST ${PREFIX}/authorize-object`, { status: 200, response: { allowed: false, public: false } });
    const denied = await signedGet(url, DAN, danKeys.privateKey);
    assert.equal(denied.status, 404);
    await denied.body?.cancel();

    fake.overrides.set(`POST ${PREFIX}/authorize-object`, { status: 200, response: { allowed: true, public: false } });
    const allowed = await signedGet(url, CAROL, carolKeys.privateKey);
    assert.equal(allowed.status, 200);
    assert.equal(allowed.headers.get("cache-control"), "private, no-store, max-age=0");
    await allowed.body?.cancel();
  } finally {
    restore();
  }
});

Deno.test("outbound note delivery enforces followers, direct, and kb addressing without bto/bcc", async () => {
  const { fake, sidecar, deliveries, restore } = setup();
  try {
    const actorDid = String((fixture("actor").response as Record<string, unknown>).portable_did);
    const aliceFollowers = `${ORIGIN}/.well-known/apgateway/${actorDid}/ap/actors/${ALICE}/followers`;
    fake.overrides.set(`GET ${PREFIX}/actors/${ALICE}/followers?limit=80`, {
      status: 200,
      response: {
        public_id: ALICE,
        total: 1,
        items: [{ id: "1", actor_iri: DAN, inbox_iri: `${DAN}/inbox`, shared_inbox_iri: "https://other.example/inbox" }],
        next_max_id: null,
      },
    });
    const noteId = "816412345678901503";
    fake.overrides.set(`GET ${PREFIX}/objects/${noteId}`, { status: 404, response: { error: "not_found" } });
    const makeTask = (id: number) => ({ id, kind: "note", actor_public_id: ALICE, ref_id: noteId, object_iri: null, recipients: [], quote: null, created_at: fake.now, lease_until: fake.now + 300 });

    // 1. Followers-only note: to: followers, cc: mentions, no Public.
    fake.overrides.set(`GET ${PREFIX}/notes/${noteId}`, {
      status: 200,
      response: baseNote({ public_id: noteId, visibility: "followers", mentions: [{ handle: "@carol@remote.example", iri: CAROL }], url: null }),
    });
    fake.overrides.set(`GET ${PREFIX}/interaction-tasks?limit=10`, { status: 200, response: { tasks: [makeTask(101)] } });
    fake.overrides.set(`POST ${PREFIX}/interaction-tasks/101/ack`, { status: 200, response: { id: 101, status: "handed_off" } });
    await sidecar.processInteractionTasks();
    assert.equal(deliveries.length, 2);
    for (const d of deliveries) {
      assert.equal(d.body.to, aliceFollowers);
      assert.deepEqual(Array.isArray(d.body.cc) ? d.body.cc : [d.body.cc], [CAROL]);
      assert.ok(!JSON.stringify(d.body).includes(PUBLIC));
      assert.ok(!("bto" in d.body) && !("bcc" in d.body));
    }

    // 2. Direct message: to: direct_recipients, cc: [], preferSharedInbox: false (personal inbox).
    deliveries.length = 0;
    fake.overrides.set(`GET ${PREFIX}/notes/${noteId}`, {
      status: 200,
      response: baseNote({ public_id: noteId, visibility: "direct", direct_recipients: [CAROL], mentions: [], url: null }),
    });
    fake.overrides.set(`GET ${PREFIX}/interaction-tasks?limit=10`, { status: 200, response: { tasks: [makeTask(102)] } });
    fake.overrides.set(`POST ${PREFIX}/interaction-tasks/102/ack`, { status: 200, response: { id: 102, status: "handed_off" } });
    await sidecar.processInteractionTasks();
    assert.equal(deliveries.length, 1);
    assert.equal(deliveries[0].url, `${CAROL}/inbox`);
    assert.equal(deliveries[0].body.to, CAROL);
    assert.ok(!("cc" in deliveries[0].body));
    assert.ok(!JSON.stringify(deliveries[0].body).includes(PUBLIC));
    assert.ok(!("bto" in deliveries[0].body) && !("bcc" in deliveries[0].body));

    // 3. Remote KB note: to: [target_kb_iri], audience: target_kb_iri, delivers to kb_relay_inbox.
    deliveries.length = 0;
    fake.overrides.set(`GET ${PREFIX}/notes/${noteId}`, {
      status: 200,
      response: baseNote({ public_id: noteId, visibility: "kb", target_kb_iri: KB_IRI, kb_relay_inbox: KB_INBOX, mentions: [], url: null }),
    });
    fake.overrides.set(`GET ${PREFIX}/interaction-tasks?limit=10`, { status: 200, response: { tasks: [makeTask(103)] } });
    fake.overrides.set(`POST ${PREFIX}/interaction-tasks/103/ack`, { status: 200, response: { id: 103, status: "handed_off" } });
    await sidecar.processInteractionTasks();
    assert.equal(deliveries.length, 1);
    assert.equal(deliveries[0].url, KB_INBOX);
    assert.equal(deliveries[0].body.to, KB_IRI);
    assert.equal(deliveries[0].body.audience, KB_IRI);
    assert.ok(!JSON.stringify(deliveries[0].body).includes(PUBLIC));
    assert.ok(!("bto" in deliveries[0].body) && !("bcc" in deliveries[0].body));

    // 4. Local KB note (kb_relay_inbox === null): delivers to kb_recipients personal inboxes.
    deliveries.length = 0;
    fake.overrides.set(`GET ${PREFIX}/notes/${noteId}`, {
      status: 200,
      response: baseNote({ public_id: noteId, visibility: "kb", target_kb_iri: KB_IRI, kb_relay_inbox: null, kb_recipients: [CAROL, DAN], mentions: [], url: null }),
    });
    fake.overrides.set(`GET ${PREFIX}/interaction-tasks?limit=10`, { status: 200, response: { tasks: [makeTask(104)] } });
    fake.overrides.set(`POST ${PREFIX}/interaction-tasks/104/ack`, { status: 200, response: { id: 104, status: "handed_off" } });
    await sidecar.processInteractionTasks();
    assert.deepEqual(deliveries.map((d) => d.url).sort(), [`${CAROL}/inbox`, `${DAN}/inbox`].sort());
    for (const d of deliveries) {
      assert.equal(d.body.to, KB_IRI);
      assert.equal(d.body.audience, KB_IRI);
      assert.ok(!JSON.stringify(d.body).includes(PUBLIC));
    }
  } finally {
    restore();
  }
});

Deno.test("fills, lookup, context walks, and reply forwarding strictly guard non-public posts", async () => {
  const f = fakeClaire();
  const ctx = await new Sidecar({ api: new InternalApi({ key: KEY, transport: f.transport, now: () => f.now }), kv: new MemoryKvStore(), now: () => f.now }).createContext();
  const nonPublicNote = new Note({ id: new URL("https://remote.example/notes/priv-1"), attribution: new URL(CAROL), content: "<p>private</p>", to: new URL(`${CAROL}/followers`) });
  const publicReply = new Note({ id: new URL("https://remote.example/notes/pub-reply"), attribution: new URL(CAROL), content: "<p>reply</p>", replyTarget: nonPublicNote.id!, to: PUBLIC_COLLECTION });
  const docs = new Map<string, unknown>([
    [CAROL, await new Person({ id: new URL(CAROL), preferredUsername: "carol", inbox: new URL(`${CAROL}/inbox`), outbox: new URL(`${CAROL}/outbox`) }).toJsonLd()],
    [`${CAROL}/outbox`, { "@context": "https://www.w3.org/ns/activitystreams", id: `${CAROL}/outbox`, type: "OrderedCollection", orderedItems: [{ id: "https://remote.example/activities/c1", type: "Create", actor: CAROL, object: await nonPublicNote.toJsonLd() }] }],
    [nonPublicNote.id!.href, await nonPublicNote.toJsonLd()],
    [publicReply.id!.href, await publicReply.toJsonLd()],
  ]);
  const loader = (url: string) => {
    const doc = docs.get(url);
    return doc ? Promise.resolve({ contextUrl: null, documentUrl: url, document: doc }) : Promise.reject(new Error("404"));
  };

  // Fills skip non-public outbox posts.
  const filled = await readActorPosts(CAROL, { documentLoader: loader, contextLoader: ctx.contextLoader, origin: ORIGIN, isBlocked: () => Promise.resolve(false), maxItems: 10, deadline: Date.now() + 10_000 });
  assert.equal(filled.length, 0);

  // Lookup returns not_public.
  const looked = await fediverseLookup({
    ctx: { lookupObject: async (target) => { const d = docs.get(typeof target === "string" ? target : target.href); return d ? await Note.fromJsonLd(d, { contextLoader: ctx.contextLoader }) : null; } },
    documentLoader: loader,
    contextLoader: ctx.contextLoader,
    isBlocked: () => Promise.resolve(false),
    isUnavailable: () => Promise.resolve(false),
  }, nonPublicNote.id!.href);
  assert.deepEqual(looked, { result: "none", reason: "not_public", actor: null, object: null });

  // Context ancestor walk stops before leaking non-public parent.
  const ancestors = await walkAncestors(publicReply.id!.href, { documentLoader: loader, contextLoader: ctx.contextLoader, origin: ORIGIN, isBlocked: () => Promise.resolve(false), maxItems: 10, maxDepth: 5 });
  assert.deepEqual(ancestors.map((a) => a.object_iri), [publicReply.id!.href]);

  // Walk posts excludes non-public items.
  const walked = await walkPosts([nonPublicNote.id!.href], { documentLoader: loader, contextLoader: ctx.contextLoader, origin: ORIGIN, isBlocked: () => Promise.resolve(false), maxItems: 10, maxDepth: 2 }, true);
  assert.notEqual(walked, "object_not_found");
  assert.equal((walked as { objects: unknown[] }).objects.length, 0);

  // Forward reply refuses when reply or parent is non-public.
  const { fake, sidecar, deliveries, restore } = setup();
  try {
    const privParentId = "816412345678901509";
    fake.overrides.set(`GET ${PREFIX}/objects/${privParentId}`, { status: 404, response: { error: "not_found" } });
    fake.overrides.set(`GET ${PREFIX}/notes/${privParentId}`, { status: 200, response: baseNote({ public_id: privParentId, visibility: "followers" }) });
    fake.overrides.set(`GET ${PREFIX}/actors/${ALICE}/followers?limit=80`, {
      status: 200,
      response: { public_id: ALICE, total: 1, items: [{ id: "1", actor_iri: DAN, inbox_iri: `${DAN}/inbox`, shared_inbox_iri: null }], next_max_id: null },
    });
    const privReply: TimelineEvent = {
      event_id: "https://remote.example/activities/r1",
      type: "Create",
      recipient_public_id: ALICE,
      actor: { iri: CAROL, inbox: `${CAROL}/inbox`, shared_inbox: null },
      announced_by: null,
      object_iri: "https://remote.example/notes/r1",
      public: false,
      object: {
        object_iri: "https://remote.example/notes/r1",
        url: null,
        type: "Note",
        author: { iri: CAROL, name: null, handle: "@carol@remote.example", gateways: [] },
        name: null,
        summary: null,
        sensitive: false,
        content_html: "<p>hi</p>",
        language: "en",
        published_at: fake.now,
        updated_at: null,
        attachments: [],
        poll: null,
        context: null,
        in_reply_to: `${ORIGIN}/ap/objects/${privParentId}`,
        quote: null,
        quote_authorized: null,
        visibility: "followers",
        target_kb_iri: null,
        direct_recipients: [],
        translations: [],
      },
      parents: [],
      actor_type: "Person",
      mentioned: [],
      in_reply_to: `${ORIGIN}/ap/objects/${privParentId}`,
      verified_by: "http-signature",
      relayed_by_kb_iri: null,
    };
    fake.timelineDecision = { decision: "accepted", reason: null, items: 1, notices: [], forward_actor_public_ids: [ALICE] };
    // Send via Carol's personal inbox POST to ALICE; neither non-public reply nor public reply to non-public parent triggers forwarding.
    const carolReplyNote = new Note({ id: new URL("https://remote.example/notes/r1"), attribution: new URL(CAROL), content: "<p>hi</p>", replyTarget: new URL(`${ORIGIN}/ap/objects/${privParentId}`), to: new URL(`${CAROL}/followers`) });
    const create = new Note({ id: new URL("https://remote.example/notes/r1") });
    void create;
    void privReply;
    const req = await signRequest(
      new Request(`${ORIGIN}/ap/actors/${ALICE}/inbox`, {
        method: "POST",
        headers: { "content-type": AS2 },
        body: JSON.stringify({
          "@context": "https://www.w3.org/ns/activitystreams",
          id: "https://remote.example/activities/r1",
          type: "Create",
          actor: CAROL,
          to: `${CAROL}/followers`,
          object: await carolReplyNote.toJsonLd(),
        }),
      }),
      carolKeys.privateKey,
      new URL(`${CAROL}#main-key`),
    );
    const resp = await sidecar.handle(req);
    assert.equal(resp.status, 202);
    await resp.body?.cancel();
    assert.equal(deliveries.length, 0);
  } finally {
    restore();
  }
});

Deno.test("unlisted notes address to=followers and cc=[Public], preserve hl: media and FEP-22cd translations, serve unsigned with 303 permalink, and work across fills/lookup/context/forwardReply", async () => {
  const { fake, sidecar, deliveries, restore } = setup();
  try {
    const keys = await makeDidKeys();
    const actorBase = fixture("actor").response as Record<string, unknown>;
    fake.overrides.set(`GET ${PREFIX}/actors/${ALICE}`, {
      status: 200,
      response: { ...actorBase, portable_did: aliceDidMaterial.did, portable_actor_path: `/ap/actors/${ALICE}`, gateways: [ORIGIN], aliases: [], moved_to: null, hide_collections: false },
    });
    fake.overrides.set(`GET ${PREFIX}/actors/${ALICE}/keys`, { status: 200, response: { public_id: ALICE, keys } });
    const aliceFollowers = `${ORIGIN}/.well-known/apgateway/${aliceDidMaterial.did}/ap/actors/${ALICE}/followers`;
    fake.overrides.set(`GET ${PREFIX}/actors/${ALICE}/followers?limit=80`, {
      status: 200,
      response: {
        public_id: ALICE,
        total: 1,
        items: [{ id: "1", actor_iri: DAN, inbox_iri: `${DAN}/inbox`, shared_inbox_iri: "https://other.example/inbox" }],
        next_max_id: null,
      },
    });

    const unlistedId = "816412345678901510";
    const digest = "zQmRN6wdp1S2A5EtjW9A3M1vKSBuQQGcgvuhoMUoEz4iiT5";
    const unlistedRecord = baseNote({
      public_id: unlistedId,
      visibility: "unlisted",
      mentions: [{ handle: "@carol@remote.example", iri: CAROL }],
      audience: "https://forum.example/c/news",
      url: `${ORIGIN}/silvercord/unlisted-1`,
      portable_did: aliceDidMaterial.did,
      portable_path: `/ap/objects/${unlistedId}`,
      attachments: [{
        kind: "image",
        url: `${ORIGIN}/media/federation/unlisted-img`,
        media_type: "image/png",
        name: "chart",
        width: 100,
        height: 100,
        blurhash: null,
        focal_point: null,
        poster_url: null,
        duration: null,
        digest_multibase: digest,
        poster_digest_multibase: null,
      }],
      translations: [{
        language: "fr",
        name: null,
        summary: null,
        content_html: "<p>Bonjour</p>",
        poll_options: [],
        attachment_names: ["graphique"],
        translator_iri: `${ORIGIN}/ap/actors/server`,
        source_updated: "2026-12-17T00:00:00Z",
        url: null,
      }],
    });
    fake.overrides.set(`GET ${PREFIX}/objects/${unlistedId}`, { status: 404, response: { error: "not_found" } });
    fake.overrides.set(`GET ${PREFIX}/notes/${unlistedId}`, { status: 200, response: unlistedRecord });
    fake.overrides.set(`GET ${PREFIX}/interaction-tasks?limit=10`, {
      status: 200,
      response: { tasks: [{ id: 150, kind: "note", actor_public_id: ALICE, ref_id: unlistedId, object_iri: null, recipients: [], quote: null, created_at: fake.now, lease_until: fake.now + 300 }] },
    });
    fake.overrides.set(`POST ${PREFIX}/interaction-tasks/150/ack`, { status: 200, response: { id: 150, status: "handed_off" } });

    // 1. Outbound delivery: to=followers, cc=[PUBLIC_COLLECTION, CAROL, audience], hl: hashlink + FEP-22cd translations enabled.
    await sidecar.processInteractionTasks();
    assert.equal(deliveries.length, 2);
    for (const d of deliveries) {
      assert.equal(d.body.to, aliceFollowers);
      const cc = Array.isArray(d.body.cc) ? d.body.cc : [d.body.cc];
      assert.ok(cc.includes(PUBLIC));
      assert.ok(cc.includes(CAROL));
      assert.ok(cc.includes("https://forum.example/c/news"));
      const obj = d.body.object as Record<string, unknown>;
      assert.equal(obj.to, aliceFollowers);
      assert.ok(JSON.stringify(obj).includes(`/hl:${digest}`), "unlisted note must emit hl: hashlink media");
      assert.ok("translations" in obj, "unlisted note must emit FEP-22cd translations");
    }

    // 2. Authorization & permalink: unsigned GET returns 200 without private cache headers, and HTML Accept returns 303.
    const classicUrl = `${ORIGIN}/ap/objects/${unlistedId}`;
    const gatewayUrl = `${ORIGIN}/.well-known/apgateway/${aliceDidMaterial.did}/ap/objects/${unlistedId}`;
    for (const target of [classicUrl, gatewayUrl]) {
      const res = await sidecar.handle(new Request(target, { headers: { accept: AS2 } }));
      assert.equal(res.status, 200, target);
      assert.ok(!(res.headers.get("cache-control") ?? "").includes("no-store"));
      await res.body?.cancel();
      const browser = await sidecar.handle(new Request(target, { headers: { accept: "text/html" } }));
      assert.equal(browser.status, 303, target);
      assert.equal(browser.headers.get("location"), `${ORIGIN}/silvercord/unlisted-1`);
      await browser.body?.cancel();
    }

    // 3. Fills, lookup, context walks accept unlisted posts.
    const ctx = await sidecar.createContext();
    const unlistedNote = new Note({
      id: new URL("https://remote.example/notes/unlisted-1"),
      attribution: new URL(CAROL),
      content: "<p>unlisted</p>",
      to: new URL(`${CAROL}/followers`),
      cc: PUBLIC_COLLECTION,
    });
    const unlistedReply = new Note({
      id: new URL("https://remote.example/notes/unlisted-reply"),
      attribution: new URL(CAROL),
      content: "<p>reply to unlisted</p>",
      replyTarget: unlistedNote.id!,
      to: new URL(`${CAROL}/followers`),
      cc: PUBLIC_COLLECTION,
    });
    const docs = new Map<string, unknown>([
      [CAROL, await new Person({ id: new URL(CAROL), preferredUsername: "carol", inbox: new URL(`${CAROL}/inbox`), outbox: new URL(`${CAROL}/outbox`) }).toJsonLd()],
      [`${CAROL}/outbox`, { "@context": "https://www.w3.org/ns/activitystreams", id: `${CAROL}/outbox`, type: "OrderedCollection", first: `${CAROL}/outbox?page=1` }],
      [`${CAROL}/outbox?page=1`, { "@context": "https://www.w3.org/ns/activitystreams", id: `${CAROL}/outbox?page=1`, type: "OrderedCollectionPage", partOf: `${CAROL}/outbox`, orderedItems: [{ id: "https://remote.example/activities/u1", type: "Create", actor: CAROL, object: await unlistedNote.toJsonLd() }] }],
      [unlistedNote.id!.href, await unlistedNote.toJsonLd()],
      [unlistedReply.id!.href, await unlistedReply.toJsonLd()],
    ]);
    const loader = (url: string) => {
      const doc = docs.get(url);
      return doc ? Promise.resolve({ contextUrl: null, documentUrl: url, document: doc }) : Promise.reject(new Error("404"));
    };
    const filled = await readActorPosts(CAROL, { documentLoader: loader, contextLoader: ctx.contextLoader, origin: ORIGIN, isBlocked: () => Promise.resolve(false), maxItems: 10, deadline: Date.now() + 10_000 });
    assert.equal(filled.length, 1);
    assert.equal(filled[0].visibility, "unlisted");

    const looked = await fediverseLookup({
      ctx: { lookupObject: async (target) => { const d = docs.get(typeof target === "string" ? target : target.href); return d ? await Note.fromJsonLd(d, { contextLoader: ctx.contextLoader }) : null; } },
      documentLoader: loader,
      contextLoader: ctx.contextLoader,
      isBlocked: () => Promise.resolve(false),
      isUnavailable: () => Promise.resolve(false),
    }, unlistedNote.id!.href);
    assert.equal(looked.result, "object");
    if (looked.result === "object") assert.equal(looked.object.visibility, "unlisted");

    const ancestors = await walkAncestors(unlistedReply.id!.href, { documentLoader: loader, contextLoader: ctx.contextLoader, origin: ORIGIN, isBlocked: () => Promise.resolve(false), maxItems: 10, maxDepth: 5 });
    assert.deepEqual(ancestors.map((a) => a.object_iri), [unlistedReply.id!.href, unlistedNote.id!.href]);

    const walked = await walkPosts([unlistedNote.id!.href], { documentLoader: loader, contextLoader: ctx.contextLoader, origin: ORIGIN, isBlocked: () => Promise.resolve(false), maxItems: 10, maxDepth: 2 }, true);
    assert.notEqual(walked, "object_not_found");
    assert.equal((walked as { objects: { visibility: string }[] }).objects[0].visibility, "unlisted");

    // 4. Forward reply forwards a proof-signed unlisted reply to an unlisted local parent.
    deliveries.length = 0;
    fake.timelineDecision = { decision: "accepted", reason: null, items: 1, notices: [], forward_actor_public_ids: [ALICE] };
    const { Create } = await import("@fedify/fedify/vocab");
    const carolReplyToLocal = new Note({
      id: new URL("https://remote.example/notes/r-unlisted"),
      attribution: new URL(CAROL),
      content: "<p>unlisted reply</p>",
      replyTarget: new URL(classicUrl),
      to: new URL(`${CAROL}/followers`),
      cc: PUBLIC_COLLECTION,
    });
    const signedCreate = await signObject(
      new Create({
        id: new URL("https://remote.example/activities/r-unlisted"),
        actor: new URL(CAROL),
        to: new URL(`${CAROL}/followers`),
        cc: PUBLIC_COLLECTION,
        object: carolReplyToLocal,
      }),
      carolEdKeys.privateKey,
      new URL(`${CAROL}#ed25519-key`),
    );
    const req = await signRequest(
      new Request(`${ORIGIN}/ap/actors/${ALICE}/inbox`, {
        method: "POST",
        headers: { "content-type": AS2 },
        body: JSON.stringify(await signedCreate.toJsonLd()),
      }),
      carolKeys.privateKey,
      new URL(`${CAROL}#main-key`),
    );
    const resp = await sidecar.handle(req);
    assert.equal(resp.status, 202);
    await resp.body?.cancel();
    assert.equal(deliveries.length, 1);
    assert.equal(deliveries[0].url, "https://other.example/inbox");
  } finally {
    restore();
  }
});

Deno.test("authorized object fetch succeeds against an Authorized-Fetch remote actor returning 401 on unsigned key fetches", async () => {
  const { fake, signedGet, restore } = setup();
  const prevFetch = globalThis.fetch;
  let unsignedKeyFetches = 0;
  let signedKeyFetches = 0;
  globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const req = new Request(input, init);
    if (req.url.split("#")[0] === CAROL) {
      const hasSig = req.headers.has("signature") || req.headers.has("signature-input");
      if (!hasSig) {
        unsignedKeyFetches += 1;
        return new Response(JSON.stringify({ error: "Request not signed" }), { status: 401, headers: { "content-type": "application/json" } });
      }
      signedKeyFetches += 1;
      return new Response(JSON.stringify(await actorDoc(CAROL, carolKeys, carolEdKeys)), { headers: { "content-type": AS2 } });
    }
    return await prevFetch(input, init);
  };
  try {
    const serverKeys = await makeDidKeys();
    fake.overrides.set(`GET ${PREFIX}/actors/server/keys`, { status: 200, response: { public_id: "server", keys: [serverKeys[0]] } });
    const noteId = "816412345678901599";
    fake.overrides.set(`GET ${PREFIX}/objects/${noteId}`, { status: 404, response: { error: "not_found" } });
    fake.overrides.set(`GET ${PREFIX}/notes/${noteId}`, {
      status: 200,
      response: baseNote({
        public_id: noteId,
        visibility: "direct",
        direct_recipients: [CAROL],
        mentions: [{ handle: "@carol@remote.example", iri: CAROL }],
        url: null,
        portable_did: null,
        portable_path: null,
      }),
    });
    fake.overrides.set(`POST ${PREFIX}/authorize-object`, { status: 200, response: { allowed: true, public: false } });
    const res = await signedGet(`${ORIGIN}/ap/objects/${noteId}`, CAROL, carolKeys.privateKey);
    assert.equal(res.status, 200);
    assert.equal(res.headers.get("cache-control"), "private, no-store, max-age=0");
    assert.equal(unsignedKeyFetches, 0);
    assert.ok(signedKeyFetches >= 1);
    await res.body?.cancel();
  } finally {
    restore();
  }
});

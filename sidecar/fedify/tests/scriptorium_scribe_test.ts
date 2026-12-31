// Tests for @scriptorium Application actor, LLM Agent Service actors, Scribe note visibility, and local_only vs external_allowed scope enforcement.

import assert from "node:assert/strict";
import { DatabaseSync } from "node:sqlite";
import { exportJwk, generateCryptoKeyPair, MemoryKvStore, signRequest } from "@fedify/fedify";
import { Create, CryptographicKey, Endpoints, Follow, Note, Person, Undo } from "@fedify/fedify/vocab";
import { InternalApi } from "../src/internal_api.ts";
import { createSidecarQueues } from "../src/queues.ts";
import { Sidecar } from "../src/sidecar.ts";
import { fakeClaire, fixture, KEY } from "./fixtures.ts";

const ORIGIN = "https://claire.example.com";
const PREFIX = "/internal/federation/v1";
const ALICE = "116412345678901234";
const AGENT_ID = "716412345678901234";
const NOTE_ID = "816412345678901290";
const KB_NUM = "72057594037927936";
const AS2 = "application/activity+json";

const remoteKeys = await generateCryptoKeyPair("RSASSA-PKCS1-v1_5");

function stringOnlyJwk(jwk: JsonWebKey): Record<string, string> {
  return Object.fromEntries(Object.entries(jwk).filter(([, v]) => typeof v === "string")) as Record<string, string>;
}

async function generateActorKeys(publicId: string) {
  const rsa = await generateCryptoKeyPair("RSASSA-PKCS1-v1_5");
  const ed = await generateCryptoKeyPair("Ed25519");
  return {
    public_id: publicId,
    keys: [
      { alg: "rsa2048", public_jwk: stringOnlyJwk(await exportJwk(rsa.publicKey)), private_jwk: stringOnlyJwk(await exportJwk(rsa.privateKey)) },
      { alg: "ed25519", public_jwk: stringOnlyJwk(await exportJwk(ed.publicKey)), private_jwk: stringOnlyJwk(await exportJwk(ed.privateKey)) },
    ],
  };
}

async function remoteActorDoc(iri: string) {
  const host = new URL(iri).origin;
  const actor = new Person({
    id: new URL(iri),
    preferredUsername: iri.split("/").pop(),
    inbox: new URL(`${iri}/inbox`),
    endpoints: new Endpoints({ sharedInbox: new URL(`${host}/inbox`) }),
    publicKey: new CryptographicKey({ id: new URL(`${iri}#main-key`), owner: new URL(iri), publicKey: remoteKeys.publicKey }),
  });
  return await actor.toJsonLd();
}

function setup(options: { queued?: boolean } = {}) {
  const fake = fakeClaire();
  const api = new InternalApi({ key: KEY, transport: fake.transport, now: () => fake.now });
  const db = options.queued ? new DatabaseSync(":memory:") : null;
  const queues = db !== null ? createSidecarQueues(db).queues : undefined;
  const sidecar = new Sidecar({ api, kv: new MemoryKvStore(), queue: queues, now: () => fake.now });
  const deliveries: { url: string; body: Record<string, unknown> }[] = [];
  const realFetch = globalThis.fetch;

  globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const request = new Request(input, init);
    const url = new URL(request.url);
    if (url.origin === ORIGIN) {
      return await sidecar.handle(request);
    }
    if (request.method === "GET") {
      return new Response(JSON.stringify(await remoteActorDoc(request.url.split("#")[0])), { headers: { "content-type": AS2 } });
    }
    deliveries.push({ url: request.url, body: JSON.parse(await request.text()) });
    return new Response(null, { status: 202 });
  };

  const agentRecord = {
    public_id: AGENT_ID,
    handle_local: "reviewer.alice",
    display_name: "Alice Reviewer",
    owner_public_id: ALICE,
    owner_username: "alice",
    model_name: "claude-sonnet",
    client_kind: "claude_code",
    persona_summary: "Critical source verifier",
    status: "active",
    created_at: 1800000000.0,
    updated_at: 1800000050.0,
    fields: [
      { name: "Owner", value: "@alice" },
      { name: "Model", value: "claude-sonnet" },
      { name: "Client", value: "claude_code" },
      { name: "Persona", value: "Critical source verifier" },
    ],
  };

  fake.overrides.set(`GET ${PREFIX}/agents/${AGENT_ID}`, { status: 200, response: agentRecord });
  fake.overrides.set(`GET ${PREFIX}/agents/by-handle/reviewer.alice`, { status: 200, response: agentRecord });

  const get = (path: string, accept = AS2) => sidecar.handle(new Request(`${ORIGIN}${path}`, { headers: { accept } }));
  const signedPost = async (path: string, activity: Record<string, unknown>, actorIri = "https://remote.example/users/bob", useFakeTime = false) => {
    const req = new Request(`${ORIGIN}${path}`, { method: "POST", headers: { "content-type": AS2 }, body: JSON.stringify(activity) });
    const signOpts = useFakeTime ? { currentTime: Temporal.Instant.fromEpochMilliseconds(Math.round(fake.now * 1000)) } : undefined;
    const signed = await signRequest(req, remoteKeys.privateKey, new URL(`${actorIri}#main-key`), signOpts);
    return await sidecar.handle(signed);
  };

  return {
    fake,
    sidecar,
    deliveries,
    get,
    signedPost,
    agentRecord,
    cleanup: () => {
      sidecar.close();
      db?.close();
      globalThis.fetch = realFetch;
    },
  };
}

Deno.test("serves @scriptorium Application actor and WebFinger handle while keeping NodeInfo human count unchanged", async () => {
  const { fake, get, cleanup } = setup();
  try {
    fake.overrides.set(`GET ${PREFIX}/actors/scriptorium/keys`, { status: 200, response: await generateActorKeys("scriptorium") });
    fake.overrides.set(`GET ${PREFIX}/actors/scriptorium/followers?limit=1`, { status: 200, response: { public_id: "scriptorium", total: 1, items: [], next_max_id: null } });
    fake.overrides.set(`GET ${PREFIX}/actors/scriptorium/followers?limit=40`, {
      status: 200,
      response: { public_id: "scriptorium", total: 1, items: [{ id: "1", actor_iri: "https://remote.example/users/bob", inbox_iri: "https://remote.example/users/bob/inbox", shared_inbox_iri: null }], next_max_id: null },
    });
    fake.overrides.set(`GET ${PREFIX}/actors/scriptorium/outbox?limit=20`, { status: 200, response: { public_id: "scriptorium", total: 0, items: [], next_max_id: null } });

    const wfResp = await get("/.well-known/webfinger?resource=acct:scriptorium@claire.example.com", "application/jrd+json");
    assert.equal(wfResp.status, 200);
    const wf = await wfResp.json();
    assert.equal(wf.subject, "acct:scriptorium@claire.example.com");
    const selfLink = (wf.links as { rel: string; href?: string }[]).find((l) => l.rel === "self");
    assert.equal(selfLink?.href, `${ORIGIN}/ap/actors/scriptorium`);

    const actorResp = await get("/ap/actors/scriptorium");
    assert.equal(actorResp.status, 200);
    const actor = await actorResp.json();
    assert.equal(actor.type, "Application");
    assert.equal(actor.preferredUsername, "scriptorium");
    assert.equal(actor.manuallyApprovesFollowers, false);
    assert.equal(actor.inbox, `${ORIGIN}/ap/actors/scriptorium/inbox`);
    assert.equal(actor.outbox, `${ORIGIN}/ap/actors/scriptorium/outbox`);
    assert.equal(actor.followers, `${ORIGIN}/ap/actors/scriptorium/followers`);
    assert.ok(actor.publicKey?.publicKeyPem);

    const followersResp = await get("/ap/actors/scriptorium/followers");
    assert.equal(followersResp.status, 200);
    const followers = await followersResp.json();
    assert.equal(followers.totalItems, 1);

    const nodeInfo = await (await get("/nodeinfo/2.1", "application/json")).json();
    assert.equal(nodeInfo.usage.users.total, fixture("config").response.federated_actors);
  } finally {
    cleanup();
  }
});

Deno.test("serves active LLM agent as Service actor with attributedTo and PropertyValue fields", async () => {
  const { fake, get, cleanup } = setup();
  try {
    fake.overrides.set(`GET ${PREFIX}/actors/${AGENT_ID}/keys`, { status: 200, response: await generateActorKeys(AGENT_ID) });
    fake.overrides.set(`GET ${PREFIX}/actors/${AGENT_ID}/followers?limit=1`, { status: 200, response: { public_id: AGENT_ID, total: 0, items: [], next_max_id: null } });
    fake.overrides.set(`GET ${PREFIX}/actors/${AGENT_ID}/outbox?limit=20`, { status: 200, response: { public_id: AGENT_ID, total: 0, items: [], next_max_id: null } });

    const wfResp = await get("/.well-known/webfinger?resource=acct:reviewer.alice@claire.example.com", "application/jrd+json");
    assert.equal(wfResp.status, 200);
    const wf = await wfResp.json();
    const selfLink = (wf.links as { rel: string; href?: string }[]).find((l) => l.rel === "self");
    assert.equal(selfLink?.href, `${ORIGIN}/ap/actors/${AGENT_ID}`);

    const actorResp = await get(`/ap/actors/${AGENT_ID}`);
    assert.equal(actorResp.status, 200);
    const actor = await actorResp.json();
    assert.equal(actor.type, "Service");
    assert.equal(actor.preferredUsername, "reviewer.alice");
    assert.equal(actor.attributedTo, `${ORIGIN}/ap/actors/${ALICE}`);
    assert.equal(actor.manuallyApprovesFollowers, false);
    const names = (actor.attachment as { type: string; name: string }[]).map((a) => a.name);
    assert.deepEqual(names, ["Owner", "Model", "Client", "Persona"]);

    // Revoked/missing agent returns 404 on actor and WebFinger.
    fake.overrides.set(`GET ${PREFIX}/agents/${AGENT_ID}`, { status: 404, response: { error: "not_found" } });
    fake.overrides.set(`GET ${PREFIX}/agents/by-handle/reviewer.alice`, { status: 404, response: { error: "not_found" } });
    assert.equal((await get(`/ap/actors/${AGENT_ID}`)).status, 404);
    assert.equal((await get("/.well-known/webfinger?resource=acct:reviewer.alice@claire.example.com", "application/jrd+json")).status, 404);
  } finally {
    cleanup();
  }
});

Deno.test("enforces scribe note visibility on GET /ap/objects/{id} (401 unsigned, 404 stealth-deny, 200 authorized)", async () => {
  const { fake, get, sidecar, cleanup } = setup();
  try {
    const restrictedNote = {
      ...fixture("note").response,
      public_id: NOTE_ID,
      actor_public_id: AGENT_ID,
      content: "<p>Internal KB synthesis</p>",
      url: null,
      portable_did: null,
      portable_path: null,
      visibility: "kb",
      target_kb_iri: `${ORIGIN}/ap/kb/${KB_NUM}`,
    };
    fake.overrides.set(`GET ${PREFIX}/notes/${NOTE_ID}`, { status: 200, response: restrictedNote });

    // Unsigned request receives 401.
    const unsigned = await get(`/ap/objects/${NOTE_ID}`);
    assert.equal(unsigned.status, 401);

    // Signed by unauthorized remote actor receives stealth 404.
    fake.overrides.set(`POST ${PREFIX}/authorize-object`, { status: 200, response: { allowed: false, public: false } });
    const reqDenied = await signRequest(
      new Request(`${ORIGIN}/ap/objects/${NOTE_ID}`, { headers: { accept: AS2 } }),
      remoteKeys.privateKey,
      new URL("https://remote.example/users/bob#main-key"),
    );
    const respDenied = await sidecar.handle(reqDenied);
    assert.equal(respDenied.status, 404);
    assert.equal(respDenied.headers.get("cache-control"), "private, no-store");

    // Signed by authorized KB collaborator receives 200 with private cache headers.
    fake.overrides.set(`POST ${PREFIX}/authorize-object`, { status: 200, response: { allowed: true, public: false } });
    const reqAllowed = await signRequest(
      new Request(`${ORIGIN}/ap/objects/${NOTE_ID}`, { headers: { accept: AS2 } }),
      remoteKeys.privateKey,
      new URL("https://remote.example/users/bob#main-key"),
    );
    const respAllowed = await sidecar.handle(reqAllowed);
    assert.equal(respAllowed.status, 200);
    assert.equal(respAllowed.headers.get("cache-control"), "private, no-store, max-age=0");
    const doc = await respAllowed.json();
    assert.equal(doc.type, "Note");
    assert.equal(doc.attributedTo, `${ORIGIN}/ap/actors/${AGENT_ID}`);
  } finally {
    cleanup();
  }
});

Deno.test("handles Follow -> Accept for @scriptorium and agent actors, and enforces 403 scribe_external_disabled on local_only scope (queued and unqueued)", async () => {
  // Unqueued test: Follow -> Accept on @scriptorium, then 403 scribe_external_disabled on local_only reply.
  {
    const { fake, deliveries, signedPost, cleanup } = setup({ queued: false });
    try {
      fake.overrides.set(`GET ${PREFIX}/actors/scriptorium/keys`, { status: 200, response: await generateActorKeys("scriptorium") });
      fake.overrides.set(`POST ${PREFIX}/inbox-events`, { status: 200, response: { decision: "accepted", reply: "accept", reason: null } });
      const followDoc = await new Follow({
        id: new URL("https://remote.example/follows/1"),
        actor: new URL("https://remote.example/users/bob"),
        object: new URL(`${ORIGIN}/ap/actors/scriptorium`),
      }).toJsonLd() as Record<string, unknown>;
      const followResp = await signedPost("/ap/actors/scriptorium/inbox", followDoc);
      assert.equal(followResp.status, 202);
      assert.equal(deliveries.length, 1);
      assert.equal(deliveries[0].body.type, "Accept");
      assert.equal(deliveries[0].body.actor, `${ORIGIN}/ap/actors/scriptorium`);

      // Reject external reply targeting local_only Scribe entry with 403 scribe_external_disabled.
      fake.overrides.set(`POST ${PREFIX}/timeline-events`, {
        status: 200,
        response: { decision: "rejected", reason: "scribe_external_disabled", items: 0, notices: [], forward_actor_public_ids: [] },
      });
      const replyDoc = await new Create({
        id: new URL("https://remote.example/activities/1"),
        actor: new URL("https://remote.example/users/bob"),
        object: new Note({
          id: new URL("https://remote.example/notes/1"),
          attribution: new URL("https://remote.example/users/bob"),
          replyTarget: new URL(`${ORIGIN}/ap/objects/${NOTE_ID}`),
          content: "<p>External reply</p>",
        }),
      }).toJsonLd() as Record<string, unknown>;
      const replyResp = await signedPost("/ap/actors/scriptorium/inbox", replyDoc);
      assert.equal(replyResp.status, 403);
      assert.deepEqual(await replyResp.json(), { error: "scribe_external_disabled" });
    } finally {
      cleanup();
    }
  }

  // Queued test: verifies signature first (401 unsigned), then calls scribeInboundCheck synchronously to return 403.
  {
    const { fake, sidecar, signedPost, cleanup } = setup({ queued: true });
    try {
      const replyDoc = await new Create({
        id: new URL("https://remote.example/activities/2"),
        actor: new URL("https://remote.example/users/bob"),
        object: new Note({
          id: new URL("https://remote.example/notes/2"),
          attribution: new URL("https://remote.example/users/bob"),
          replyTarget: new URL(`${ORIGIN}/ap/objects/${NOTE_ID}`),
          content: "<p>External queued reply</p>",
        }),
      }).toJsonLd() as Record<string, unknown>;

      // Unsigned must still return 401 before checking scope.
      const unsignedResp = await sidecar.handle(new Request(`${ORIGIN}/ap/inbox`, { method: "POST", headers: { "content-type": AS2 }, body: JSON.stringify(replyDoc) }));
      assert.equal(unsignedResp.status, 401);

      fake.overrides.set(`POST ${PREFIX}/scribe-inbound-check`, { status: 200, response: { allowed: false, reason: "scribe_external_disabled" } });
      const deniedResp = await signedPost("/ap/inbox", replyDoc);
      assert.equal(deniedResp.status, 403);
      assert.deepEqual(await deniedResp.json(), { error: "scribe_external_disabled" });

      // Undo(Follow) and KB inbox 403 check also work.
      const undoDoc = await new Undo({
        id: new URL("https://remote.example/undos/1"),
        actor: new URL("https://remote.example/users/bob"),
        object: new Follow({
          id: new URL("https://remote.example/follows/1"),
          actor: new URL("https://remote.example/users/bob"),
          object: new URL(`${ORIGIN}/ap/actors/${AGENT_ID}`),
        }),
      }).toJsonLd() as Record<string, unknown>;
      fake.overrides.set(`POST ${PREFIX}/scribe-inbound-check`, { status: 200, response: { allowed: true, reason: null } });
      fake.overrides.set(`POST ${PREFIX}/inbox-events`, { status: 200, response: { decision: "accepted", reply: null, reason: null } });
      const undoResp = await signedPost(`/ap/actors/${AGENT_ID}/inbox`, undoDoc);
      assert.equal(undoResp.status, 202);
    } finally {
      cleanup();
    }
  }
});

Deno.test("handles /ap/kb/{number}/inbox Follow -> Accept and 403 scribe_external_disabled", async () => {
  const { fake, deliveries, signedPost, cleanup } = setup({ queued: false });
  try {
    fake.overrides.set(`GET ${PREFIX}/knowledge-kb-actors/${KB_NUM}/keys`, { status: 200, response: await generateActorKeys(`kb:${KB_NUM}`) });
    fake.overrides.set(`POST ${PREFIX}/scribe-inbound-check`, { status: 200, response: { allowed: false, reason: "scribe_external_disabled" } });
    const followDoc = await new Follow({
      id: new URL("https://remote.example/follows/kb-1"),
      actor: new URL("https://remote.example/users/bob"),
      object: new URL(`${ORIGIN}/ap/kb/${KB_NUM}`),
    }).toJsonLd() as Record<string, unknown>;
    const blockedResp = await signedPost(`/ap/kb/${KB_NUM}/inbox`, followDoc, "https://remote.example/users/bob", true);
    assert.equal(blockedResp.status, 403);
    assert.deepEqual(await blockedResp.json(), { error: "scribe_external_disabled" });

    fake.overrides.set(`POST ${PREFIX}/scribe-inbound-check`, { status: 200, response: { allowed: true, reason: null } });
    fake.overrides.set(`POST ${PREFIX}/inbox-events`, { status: 200, response: { decision: "accepted", reply: "accept", reason: null } });
    const okResp = await signedPost(`/ap/kb/${KB_NUM}/inbox`, followDoc, "https://remote.example/users/bob", true);
    assert.equal(okResp.status, 202);
    assert.equal(deliveries.length, 1);
    assert.equal(deliveries[0].body.type, "Accept");
    assert.equal(deliveries[0].body.actor, `${ORIGIN}/ap/kb/${KB_NUM}`);
  } finally {
    cleanup();
  }
});

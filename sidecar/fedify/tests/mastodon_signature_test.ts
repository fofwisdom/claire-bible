// Inbox deliveries signed with IETF draft-cavage-http-signatures and IETF RFC 9421 (per Mastodon public Security documentation at https://docs.joinmastodon.org/spec/security/), on the request path of production: the external reverse proxy terminates TLS, and the edge sends plain HTTP with the Host of the request to the sidecar.
// The remote server is a key pair and an actor document in the form of a Mastodon 5.0 actor, in the stub of the global fetch.
// The private-address tests show the probable cause of the 401 answers that netsphere.one (Mastodon 5.0.0-rc.3) got from claire.bible: the DNS of the network of claire.bible gives the private address 192.168.153.23 for netsphere.one, and the address check of Fedify refuses the key fetch. The tests use an IP literal: it gets the same refusal without DNS (the tests have no net permission, so Fedify does not resolve a name).

import assert from "node:assert/strict";
import { exportSpki, generateCryptoKeyPair, MemoryKvStore } from "@fedify/fedify";
import { InternalApi } from "../src/internal_api.ts";
import { setLogFile } from "../src/log.ts";
import { Sidecar } from "../src/sidecar.ts";
import { KeyAddressNotice } from "../src/key_address.ts";
import { UrlError } from "@fedify/vocab-runtime";
import { fakeClaire, KEY } from "./fixtures.ts";

const ORIGIN = "https://claire.example.com";
const HOST = "claire.example.com";
const ALICE = "116412345678901234";
const ALICE_DID = "did:key:z6MkjiPhkzwUoc1hbLK8EsfUEX43FvYu5Uu58cnVvo5rqTLV";
const ALICE_URL = `${ORIGIN}/.well-known/apgateway/${ALICE_DID}/ap/actors/${ALICE}`;
const REMOTE = "https://mastodon.example";
// The same server as the DNS of the network of claire.bible gives it: a private address.
const PRIVATE_REMOTE = "https://192.168.153.23";
const AS2 = "application/activity+json";
const ACCEPTED = { decision: "accepted", reply: "accept", reason: null };

const remoteKeys = await generateCryptoKeyPair("RSASSA-PKCS1-v1_5");

// The actor document of a Mastodon 5.0 account, in the form that netsphere.one gave on 2026-12-02 (the context list and the publicKey block), with the key of this test.
async function mastodonActor(remote: string): Promise<Record<string, unknown>> {
  const actor = `${remote}/users/FoW`;
  return {
    "@context": [
      "https://www.w3.org/ns/activitystreams",
      "https://w3id.org/security/v1",
      "https://purl.archive.org/socialweb/webfinger",
      { manuallyApprovesFollowers: "as:manuallyApprovesFollowers", toot: "http://joinmastodon.org/ns#", featured: { "@id": "toot:featured", "@type": "@id" }, discoverable: "toot:discoverable", indexable: "toot:indexable", memorial: "toot:memorial" },
    ],
    id: actor,
    webfinger: "FoW@mastodon.example",
    type: "Person",
    following: `${actor}/following`,
    followers: `${actor}/followers`,
    inbox: `${actor}/inbox`,
    outbox: `${actor}/outbox`,
    featured: `${actor}/collections/featured`,
    preferredUsername: "FoW",
    name: "FoW",
    url: `${remote}/@FoW`,
    manuallyApprovesFollowers: false,
    discoverable: true,
    indexable: true,
    published: "2023-02-24T00:00:00Z",
    memorial: false,
    publicKey: { id: `${actor}#main-key`, owner: actor, publicKeyPem: await exportSpki(remoteKeys.publicKey) },
    endpoints: { sharedInbox: `${remote}/inbox` },
  };
}

function encodeBase64(data: ArrayBuffer): string {
  return btoa(String.fromCharCode(...new Uint8Array(data)));
}

async function sha256(body: Uint8Array<ArrayBuffer>): Promise<string> {
  return encodeBase64(await crypto.subtle.digest("SHA-256", body));
}

async function rsaSign(text: string): Promise<string> {
  return encodeBase64(await crypto.subtle.sign("RSASSA-PKCS1-v1_5", remoteKeys.privateKey, new TextEncoder().encode(text)));
}

// Common HTTP delivery headers per Mastodon public Security documentation (https://docs.joinmastodon.org/spec/security/).
function commonHeaders(date: string): [string, string][] {
  return [["User-Agent", "http.rb/5.3.1 (Mastodon/5.0.0-rc.3; +https://mastodon.example/)"], ["Host", HOST], ["Date", date], ["Accept-Encoding", "gzip"], ["Content-Type", AS2]];
}

// IETF draft-cavage-http-signatures: Digest and Signature headers that cover Host, Date, Content-Type, Digest, and (request-target) per https://docs.joinmastodon.org/spec/security/.
async function cavageHeaders(path: string, body: Uint8Array<ArrayBuffer>, date: string, remote = REMOTE): Promise<Headers> {
  const headers = [...commonHeaders(date), ["Digest", `SHA-256=${await sha256(body)}`]] as [string, string][];
  const covered = headers.filter(([name]) => !["User-Agent", "Accept-Encoding", "Accept"].includes(name));
  covered.push(["(request-target)", `post ${path}`]);
  const signature = await rsaSign(covered.map(([name, value]) => `${name.toLowerCase()}: ${value}`).join("\n"));
  headers.push(["Signature", `keyId="${remote}/users/FoW#main-key",algorithm="rsa-sha256",headers="${covered.map(([name]) => name).join(" ").toLowerCase()}",signature="${signature}"`]);
  return new Headers(headers);
}

// IETF RFC 9421 ("double knock" after a 400 or 401): Content-Digest, Signature-Input, and Signature covering @method, @target-uri, and content-digest with created and keyid.
async function rfc9421Headers(path: string, body: Uint8Array<ArrayBuffer>, date: string, created: number): Promise<Headers> {
  const headers = new Headers([...commonHeaders(date), ["content-digest", `sha-256=:${await sha256(body)}:`]]);
  const params = `("@method" "@target-uri" "content-digest");created=${created};keyid="${REMOTE}/users/FoW#main-key"`;
  const base = [`"@method": POST`, `"@target-uri": ${ORIGIN}${path}`, `"content-digest": ${headers.get("content-digest")}`, `"@signature-params": ${params}`].join("\n");
  headers.set("Signature-Input", `sig1=${params}`);
  headers.set("Signature", `sig1=:${await rsaSign(base)}:`);
  return headers;
}

// The request as the sidecar gets it in production: the external reverse proxy terminated TLS, the edge sent it with plain HTTP, the Host of the request, and no forwarded header (ops/edge/claire/federation_location.conf).
function throughEdge(path: string, headers: Headers, body: Uint8Array<ArrayBuffer>): Request {
  const proxied = new Headers(headers);
  proxied.set("Content-Length", String(body.byteLength));
  return new Request(`http://${HOST}${path}`, { method: "POST", headers: proxied, body });
}

function setup() {
  const fake = fakeClaire();
  // The inbox of Fedify compares the Date header with the clock of the process, so this test uses that clock.
  fake.now = Math.floor(Date.now() / 1000);
  fake.decision = ACCEPTED;
  const api = new InternalApi({ key: KEY, transport: fake.transport, now: () => fake.now });
  const sidecar = new Sidecar({ api, kv: new MemoryKvStore(), now: () => fake.now });
  const deliveries: string[] = [];
  const sent: Record<string, unknown>[] = [];
  const fetched: string[] = [];
  const realFetch = globalThis.fetch;
  globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const request = new Request(input, init);
    const url = new URL(request.url);
    if (request.method === "GET" && url.pathname === "/users/FoW") {
      fetched.push(request.url);
      return new Response(JSON.stringify(await mastodonActor(url.origin)), { headers: { "content-type": `${AS2}; charset=utf-8` } });
    }
    if (request.method === "POST") {
      deliveries.push(request.url);
      sent.push(await request.json());
      return new Response(null, { status: 202 });
    }
    return new Response("Not Found", { status: 404 });
  };
  const date = new Date(fake.now * 1000).toUTCString();
  return { fake, sidecar, deliveries, sent, fetched, date, restore: () => (globalThis.fetch = realFetch) };
}

function mastodonFollow(remote = REMOTE): Uint8Array<ArrayBuffer> {
  return new TextEncoder().encode(JSON.stringify({ "@context": "https://www.w3.org/ns/activitystreams", id: `${remote}/1d36a7c0-5b0e-4f4e-9a55-0c3f1d7e2b11`, type: "Follow", actor: `${remote}/users/FoW`, object: ALICE_URL }));
}

// Runs `fn` and gives the lines that the sidecar writes to the standard error. The stream does not get them.
async function stderrOf(fn: () => Promise<void>): Promise<string> {
  const decoder = new TextDecoder();
  let text = "";
  const original = Deno.stderr.writeSync;
  Deno.stderr.writeSync = (data: Uint8Array) => {
    text += decoder.decode(data);
    return data.length;
  };
  try {
    setLogFile(null);
    await fn();
  } finally {
    Deno.stderr.writeSync = original;
  }
  return text;
}

for (const path of [`/ap/actors/${ALICE}/inbox`, "/ap/inbox"]) {
  Deno.test(`a Follow that Mastodon signs with draft-cavage gets 202 on ${path} behind the edge, and the Accept goes to the inbox of the follower`, async () => {
    const { fake, sidecar, deliveries, sent, date, restore } = await setup();
    try {
      const body = mastodonFollow();
      const response = await sidecar.handle(throughEdge(path, await cavageHeaders(path, body, date), body));
      assert.equal(response.status, 202, await response.text());
      assert.equal(fake.events.length, 1);
      assert.equal(fake.events[0].type, "Follow");
      assert.deepEqual(deliveries, [`${REMOTE}/users/FoW/inbox`]);
      assert.equal(sent[0].type, "Accept");
      assert.equal(sent[0].actor, ALICE_URL);
    } finally {
      restore();
    }
  });
}

Deno.test("an Undo of a Follow that Mastodon signs with draft-cavage gets 202 on the shared inbox behind the edge", async () => {
  const { fake, sidecar, date, restore } = await setup();
  try {
    const path = "/ap/inbox";
    const body = new TextEncoder().encode(JSON.stringify({ "@context": "https://www.w3.org/ns/activitystreams", id: `${REMOTE}/users/FoW#follows/1880/undo`, type: "Undo", actor: `${REMOTE}/users/FoW`, object: { id: `${REMOTE}/1d36a7c0-5b0e-4f4e-9a55-0c3f1d7e2b11`, type: "Follow", actor: `${REMOTE}/users/FoW`, object: ALICE_URL } }));
    const response = await sidecar.handle(throughEdge(path, await cavageHeaders(path, body, date), body));
    assert.equal(response.status, 202, await response.text());
    assert.equal(fake.events.length, 1);
  } finally {
    restore();
  }
});

Deno.test("a Follow that Mastodon signs with RFC 9421 (the second knock) gets 202 behind the edge", async () => {
  const { fake, sidecar, date, restore } = await setup();
  try {
    const path = `/ap/actors/${ALICE}/inbox`;
    const body = mastodonFollow();
    const response = await sidecar.handle(throughEdge(path, await rfc9421Headers(path, body, date, fake.now), body));
    assert.equal(response.status, 202, await response.text());
    assert.equal(fake.events.length, 1);
  } finally {
    restore();
  }
});

Deno.test("a Follow from a server at a private address gets 401 on the personal and the shared inbox without a key fetch, and the sidecar writes the cause one time", async () => {
  const { fake, sidecar, deliveries, fetched, date, restore } = await setup();
  try {
    const body = mastodonFollow(PRIVATE_REMOTE);
    const statuses: number[] = [];
    const log = await stderrOf(async () => {
      for (const path of [`/ap/actors/${ALICE}/inbox`, "/ap/inbox"]) {
        const response = await sidecar.handle(throughEdge(path, await cavageHeaders(path, body, date, PRIVATE_REMOTE), body));
        statuses.push(response.status);
        await response.body?.cancel();
      }
    });
    // The signature is valid, but the address check of Fedify refuses the key URL before a request: the answer is 401, and Claire gets no event.
    assert.deepEqual(statuses, [401, 401]);
    assert.deepEqual(fetched, []);
    assert.deepEqual(fake.events, []);
    assert.deepEqual(deliveries, []);
    const notices = log.split("\n").filter((line) => line.includes("[fedify.sidecar] signed inbox request refused"));
    assert.equal(notices.length, 1, log);
    assert.match(notices[0], /the key host 192\.168\.153\.23 \(Invalid or private address: 192\.168\.153\.23\)/);
    assert.match(notices[0], /split-horizon DNS/);
  } finally {
    restore();
  }
});

Deno.test("a Follow from a server at a private address gets 202 while allow_private_addresses is on (development)", async () => {
  const { fake, sidecar, fetched, date, restore } = await setup();
  try {
    fake.config = { allow_private_addresses: true };
    const path = `/ap/actors/${ALICE}/inbox`;
    const body = mastodonFollow(PRIVATE_REMOTE);
    const response = await sidecar.handle(throughEdge(path, await cavageHeaders(path, body, date, PRIVATE_REMOTE), body));
    assert.equal(response.status, 202, await response.text());
    assert.ok(fetched.includes(`${PRIVATE_REMOTE}/users/FoW#main-key`), String(fetched));
    assert.equal(fake.events.length, 1);
  } finally {
    restore();
  }
});

Deno.test("the key address notice ignores a failed DNS lookup and writes a refused host again after one hour", async () => {
  let now = 1_000_000;
  const headers = (host: string) => new Headers({ signature: `keyId="https://${host}/users/FoW#main-key",algorithm="rsa-sha256",headers="host date",signature="x"` });
  const notice = new KeyAddressNotice(() => now, (url) => Promise.reject(new URL(url).host === "gone.example" ? new UrlError("DNS lookup failed", { reason: "dns" }) : new UrlError("Invalid or private address: 192.168.153.23")));
  assert.equal(await notice.notice(headers("gone.example")), null);
  assert.match(await notice.notice(headers("netsphere.example")) ?? "", /key host netsphere\.example \(Invalid or private address: 192\.168\.153\.23\)/);
  now += 3599;
  assert.equal(await notice.notice(headers("netsphere.example")), null);
  now += 1;
  assert.notEqual(await notice.notice(headers("netsphere.example")), null);
});

Deno.test("Mastodon Accept(Follow) and Reject(Follow) with unsigned embedded portable Follow succeed on all 3 inbox paths for draft-cavage and RFC 9421", async () => {
  const { fake, sidecar, date, restore } = await setup();
  try {
    fake.decision = { decision: "accepted", reply: null, reason: null };
    const paths = [`/.well-known/apgateway/${ALICE_DID}/ap/actors/${ALICE}/inbox`, `/ap/actors/${ALICE}/inbox`, "/ap/inbox"];
    const followId = `${ALICE_URL}#follows/1`;
    let seq = 0;
    for (const path of paths) {
      for (const kind of ["Accept", "Reject"] as const) {
        for (const sigForm of ["cavage", "rfc9421"] as const) {
          seq += 1;
          const payload = {
            "@context": "https://www.w3.org/ns/activitystreams",
            id: `${REMOTE}/users/FoW#${kind.toLowerCase()}s/${seq}`,
            type: kind,
            actor: `${REMOTE}/users/FoW`,
            object: { id: followId, type: "Follow", actor: ALICE_URL, object: `${REMOTE}/users/FoW` },
          };
          const body = new TextEncoder().encode(JSON.stringify(payload));
          const hdrs = sigForm === "cavage" ? await cavageHeaders(path, body, date) : await rfc9421Headers(path, body, date, fake.now);
          const response = await sidecar.handle(throughEdge(path, hdrs, body));
          assert.equal(response.status, 202, `${path} ${kind} ${sigForm}: ${await response.text()}`);
        }
      }
    }
    assert.equal(fake.events.length, 12);
    for (const [index, event] of fake.events.entries()) {
      assert.equal(event.object_iri, followId);
      assert.equal(event.verified_by, "http-signature");
      const actor = event.actor as Record<string, unknown>;
      assert.equal(actor.iri, `${REMOTE}/users/FoW`);
      assert.deepEqual(actor.profile, {
        handle: "@FoW@mastodon.example",
        name: "FoW",
        actor_type: "Person",
        url: `${REMOTE}/@FoW`,
        icon: null,
        image: null,
        locked: false,
        indexable: true,
        gateways: [],
      });
      const expectedRecipient = index < 8 ? ALICE : null;
      assert.equal(event.recipient_public_id, expectedRecipient);
    }
  } finally {
    restore();
  }
});

Deno.test("Mastodon Accept(QuoteRequest) with unsigned embedded portable QuoteRequest preserves result and dispatches quote event", async () => {
  const { fake, sidecar, date, restore } = await setup();
  try {
    const authUrl = `${REMOTE}/users/FoW/quote_authorizations/9`;
    const localNote = `${ORIGIN}/.well-known/apgateway/${ALICE_DID}/ap/objects/816412345678901242`;
    const quoteRequestId = `${localNote}#quote-request`;
    const realFetch = globalThis.fetch;
    globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
      const req = new Request(input, init);
      if (req.method === "GET" && req.url === authUrl) {
        return new Response(
          JSON.stringify({
            "@context": [
              "https://www.w3.org/ns/activitystreams",
              {
                gts: "https://gotosocial.org/ns#",
                QuoteAuthorization: "https://w3id.org/fep/044f#QuoteAuthorization",
                interactingObject: { "@id": "gts:interactingObject", "@type": "@id" },
                interactionTarget: { "@id": "gts:interactionTarget", "@type": "@id" },
              },
            ],
            id: authUrl,
            type: "QuoteAuthorization",
            attributedTo: `${REMOTE}/users/FoW`,
            interactingObject: localNote,
            interactionTarget: `${REMOTE}/users/FoW/statuses/1`,
          }),
          { headers: { "content-type": `${AS2}; charset=utf-8` } },
        );
      }
      return await realFetch(input, init);
    };
    fake.quoteDecision = { decision: "accepted", reason: null, state: "approved" };
    const path = `/ap/actors/${ALICE}/inbox`;
    const body = new TextEncoder().encode(JSON.stringify({
      "@context": "https://www.w3.org/ns/activitystreams",
      id: `${REMOTE}/users/FoW#accepts/quotes/9`,
      type: "Accept",
      actor: `${REMOTE}/users/FoW`,
      object: { id: quoteRequestId, type: "QuoteRequest", actor: ALICE_URL, object: `${REMOTE}/users/FoW/statuses/1`, instrument: localNote },
      result: authUrl,
    }));
    const response = await sidecar.handle(throughEdge(path, await cavageHeaders(path, body, date), body));
    assert.equal(response.status, 202, await response.text());
    assert.equal(fake.quoteEvents.length, 1);
    assert.equal(fake.quoteEvents[0].type, "Accept");
    assert.equal(fake.quoteEvents[0].object_iri, quoteRequestId);
    assert.deepEqual(fake.quoteEvents[0].authorization, {
      iri: authUrl,
      interacting_object: localNote,
      interaction_target: `${REMOTE}/users/FoW/statuses/1`,
      attributed_to: `${REMOTE}/users/FoW`,
    });
  } finally {
    restore();
  }
});

Deno.test("Mastodon Accept(Follow) enforces signature, actor match, blocked domain (403 after sig), 404 actor check, and local ownership", async () => {
  const { fake, sidecar, date, restore } = await setup();
  try {
    const path = `/ap/actors/${ALICE}/inbox`;
    const payload = {
      "@context": "https://www.w3.org/ns/activitystreams",
      id: `${REMOTE}/users/FoW#accepts/sec`,
      type: "Accept",
      actor: `${REMOTE}/users/FoW`,
      object: { id: `${ALICE_URL}#follows/1`, type: "Follow", actor: ALICE_URL, object: `${REMOTE}/users/FoW` },
    };
    const body = new TextEncoder().encode(JSON.stringify(payload));

    // Unsigned request gets 401.
    const unsigned = await sidecar.handle(throughEdge(path, new Headers(commonHeaders(date)), body));
    assert.equal(unsigned.status, 401);

    // Signed by a different actor gets 401.
    const spoofed = new TextEncoder().encode(JSON.stringify({ ...payload, id: "https://other.example/users/eve#accepts/1", actor: "https://other.example/users/eve" }));
    const mismatch = await sidecar.handle(throughEdge(path, await cavageHeaders(path, spoofed, date), spoofed));
    assert.equal(mismatch.status, 401);

    // Blocked domain: unsigned still gets 401, signed gets 403 after signature check.
    const blockedBody = new TextEncoder().encode(JSON.stringify({
      "@context": "https://www.w3.org/ns/activitystreams",
      id: "https://blocked.example/users/FoW#accepts/1",
      type: "Accept",
      actor: "https://blocked.example/users/FoW",
      object: { id: `${ALICE_URL}#follows/1`, type: "Follow", actor: ALICE_URL, object: "https://blocked.example/users/FoW" },
    }));
    const blockedUnsigned = await sidecar.handle(throughEdge(path, new Headers(commonHeaders(date)), blockedBody));
    assert.equal(blockedUnsigned.status, 401);
    const blockedSigned = await sidecar.handle(throughEdge(path, await cavageHeaders(path, blockedBody, date, "https://blocked.example"), blockedBody));
    assert.equal(blockedSigned.status, 403);

    // Non-existent personal inbox actor gets 404.
    const missingPath = "/ap/actors/316412345678901234/inbox";
    const missingActorRes = await sidecar.handle(throughEdge(missingPath, await cavageHeaders(missingPath, body, date), body));
    assert.equal(missingActorRes.status, 404);

    // Foreign portable object ID not owned by this server is not bypassed and fails Fedify verification with 401.
    const foreignBody = new TextEncoder().encode(JSON.stringify({
      ...payload,
      object: { id: "https://other.example/.well-known/apgateway/did:key:z6MkOtherDid/ap/actors/1#follows/1", type: "Follow", actor: "https://other.example/.well-known/apgateway/did:key:z6MkOtherDid/ap/actors/1", object: `${REMOTE}/users/FoW` },
    }));
    const foreignRes = await sidecar.handle(throughEdge(path, await cavageHeaders(path, foreignBody, date), foreignBody));
    assert.equal(foreignRes.status, 401);

    assert.equal(fake.events.length, 0);
  } finally {
    restore();
  }
});

Deno.test("Mastodon Accept(Follow) succeeds against an Authorized-Fetch actor that returns 401 on unsigned key fetches", async () => {
  const { fake, sidecar, date, restore } = await setup();
  const prevFetch = globalThis.fetch;
  let unsignedKeyFetches = 0;
  let signedKeyFetches = 0;
  const actorJson = JSON.stringify(await mastodonActor(REMOTE));
  globalThis.fetch = (input: RequestInfo | URL, init?: RequestInit) => {
    const request = new Request(input, init);
    if (request.url.split("#")[0] === `${REMOTE}/users/FoW`) {
      const hasSig = request.headers.has("signature") || request.headers.has("signature-input");
      if (!hasSig) {
        unsignedKeyFetches += 1;
        return Promise.resolve(new Response(JSON.stringify({ error: "Request not signed" }), { status: 401, headers: { "content-type": "application/json" } }));
      }
      signedKeyFetches += 1;
      return Promise.resolve(new Response(actorJson, { headers: { "content-type": AS2 } }));
    }
    return prevFetch(input, init);
  };
  try {
    const path = `/ap/actors/${ALICE}/inbox`;
    const followId = `${ALICE_URL}#follows/1`;
    const body = new TextEncoder().encode(JSON.stringify({
      "@context": "https://www.w3.org/ns/activitystreams",
      id: `${REMOTE}/users/FoW#accepts/authfetch`,
      type: "Accept",
      actor: `${REMOTE}/users/FoW`,
      object: { id: followId, type: "Follow", actor: ALICE_URL, object: `${REMOTE}/users/FoW` },
    }));
    const cavageRes = await sidecar.handle(throughEdge(path, await cavageHeaders(path, body, date), body));
    assert.equal(cavageRes.status, 202);
    assert.equal(unsignedKeyFetches, 0);
    assert.ok(signedKeyFetches >= 1);
    assert.equal(fake.events.length, 1);
    assert.equal(fake.events[0].type, "Accept");
    assert.equal(fake.events[0].object_iri, followId);
    assert.equal(fake.events[0].verified_by, "http-signature");
  } finally {
    restore();
  }
});

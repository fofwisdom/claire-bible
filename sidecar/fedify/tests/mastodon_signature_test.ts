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

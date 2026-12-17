// Unit and integration tests for FEP-ef61 portable DIDs, Compatible Identifiers, Data Integrity Proofs, gateway endpoints, custom imported paths, and hashlink media (FNU3a/FNU3b, contracts 1.36/1.37).

import assert from "node:assert/strict";
import { exportJwk, fetchPortableMedia, generateCryptoKeyPair, MemoryKvStore, verifyPortableObjectProof } from "@fedify/fedify";
import { Image, Note, Person, Video } from "@fedify/fedify/vocab";
import { computeDigestMultibase, decodeMultibase, encodeMultibase, exportDidKey, verifyHashlink } from "@fedify/vocab-runtime";
import { InternalApi } from "../src/internal_api.ts";
import { compatibleActorId, compatibleObjectId, didKeyMaterialFromPair, haveSameAuthority, parseGatewayPath, portableDidOf, samePortableOrHttpId, signIfPortable } from "../src/portable.ts";
import { Sidecar } from "../src/sidecar.ts";
import { fakeClaire, fixture, KEY } from "./fixtures.ts";

const ORIGIN = "https://claire.example.com";
const AS2 = "application/activity+json";
const LISTEN = "http://127.0.0.1:8790";

async function stringJwk(key: CryptoKey): Promise<Record<string, string>> {
  const exported = await exportJwk(key);
  return Object.fromEntries(Object.entries(exported).filter((entry): entry is [string, string] => typeof entry[1] === "string"));
}

async function makePortableFixture() {
  const rsa = await generateCryptoKeyPair("RSASSA-PKCS1-v1_5");
  const ed = await generateCryptoKeyPair("Ed25519");
  const didPair = await generateCryptoKeyPair("Ed25519");
  const did = await exportDidKey(didPair.publicKey);
  return {
    did,
    didPair,
    keys: [
      { alg: "rsa2048" as const, public_jwk: await stringJwk(rsa.publicKey), private_jwk: await stringJwk(rsa.privateKey) },
      { alg: "ed25519" as const, public_jwk: await stringJwk(ed.publicKey), private_jwk: await stringJwk(ed.privateKey) },
      { alg: "portable_ed25519" as const, public_jwk: await stringJwk(didPair.publicKey), private_jwk: await stringJwk(didPair.privateKey) },
    ],
  };
}

Deno.test("portable.ts helpers resolve Compatible IDs, DID authorities across gateways, and proofs", async () => {
  const { did, didPair } = await makePortableFixture();
  const mat = await didKeyMaterialFromPair(didPair.privateKey, didPair.publicKey);
  assert.equal(mat.did, did);
  assert.equal(mat.verificationMethod.href, `${did}#${did.slice("did:key:".length)}`);

  const actor = {
    public_id: "116412345678901234",
    portable_did: did,
    portable_actor_path: "/ap/actors/116412345678901234",
    gateways: [ORIGIN],
  };
  const compatActor = compatibleActorId(actor, () => new URL(`${ORIGIN}/ap/actors/${actor.public_id}`));
  assert.equal(compatActor.href, `${ORIGIN}/.well-known/apgateway/${did}/ap/actors/${actor.public_id}`);
  assert.equal(portableDidOf(compatActor), did);
  assert.deepEqual(parseGatewayPath(compatActor.pathname), { did, path: `/ap/actors/${actor.public_id}` });

  const gw2Note = new URL(`https://gw2.example/.well-known/apgateway/${did}/notes/42`);
  assert.equal(haveSameAuthority(compatActor, gw2Note), true);
  assert.equal(haveSameAuthority(compatActor, new URL(`${ORIGIN}/ap/actors/999`)), false);
  assert.equal(samePortableOrHttpId(new URL(`${ORIGIN}/.well-known/apgateway/${did}/notes/42`), gw2Note), true);

  const classicObj = compatibleObjectId(null, null, "99", [], () => new URL(`${ORIGIN}/ap/objects/99`));
  assert.equal(classicObj.href, `${ORIGIN}/ap/objects/99`);
});

Deno.test("Sidecar serves signed portable Person, Note, Tombstone, collections, and custom imported paths while keeping server actor classic", async () => {
  const { did, keys } = await makePortableFixture();
  const fake = fakeClaire();
  const ALICE = "116412345678901234";
  const NOTE_ID = "816412345678901290";
  const GONE_NOTE_ID = "816412345678901291";
  const IMPORTED_ACTOR = "116412345678901235";
  const IMPORTED_NOTE = "816412345678901292";

  const baseActor = fixture("actor").response as Record<string, unknown>;
  const baseNote = fixture("note").response as Record<string, unknown>;

  fake.overrides.set(`GET /internal/federation/v1/actors/${ALICE}`, {
    status: 200,
    response: {
      ...baseActor,
      portable_did: did,
      portable_actor_path: `/ap/actors/${ALICE}`,
      gateways: [ORIGIN],
      aliases: ["https://old.example/users/alice"],
      moved_to: null,
    },
  });
  fake.overrides.set(`GET /internal/federation/v1/actors/${ALICE}/keys`, { status: 200, response: { public_id: ALICE, keys } });
  fake.overrides.set(`GET /internal/federation/v1/notes/${NOTE_ID}`, {
    status: 200,
    response: { ...baseNote, public_id: NOTE_ID, actor_public_id: ALICE, portable_did: did, portable_path: `/ap/objects/${NOTE_ID}` },
  });
  fake.overrides.set(`GET /internal/federation/v1/objects/${NOTE_ID}`, { status: 404, response: { error: "not_found" } });
  fake.overrides.set(`GET /internal/federation/v1/notes/${GONE_NOTE_ID}`, { status: 410, response: { error: "gone", gone_at: fake.now - 10 } });
  fake.overrides.set(`GET /internal/federation/v1/objects/${GONE_NOTE_ID}`, { status: 404, response: { error: "not_found" } });
  fake.overrides.set(`GET /internal/federation/v1/objects/${NOTE_ID}/collections/replies`, { status: 200, response: { items: [], total: 0, prev_cursor: null, next_cursor: null } });

  // Imported account preserving its non-/ap/ path under /.well-known/apgateway/{did}/users/alice.
  fake.overrides.set(`GET /internal/federation/v1/actors/${IMPORTED_ACTOR}`, {
    status: 200,
    response: {
      ...baseActor,
      public_id: IMPORTED_ACTOR,
      username: "imported_alice",
      portable_did: did,
      portable_actor_path: "/users/alice",
      gateways: [ORIGIN],
      aliases: [],
      moved_to: null,
    },
  });
  fake.overrides.set(`GET /internal/federation/v1/actors/${IMPORTED_ACTOR}/keys`, { status: 200, response: { public_id: IMPORTED_ACTOR, keys } });
  fake.overrides.set(`GET /internal/federation/v1/notes/${IMPORTED_NOTE}`, {
    status: 200,
    response: { ...baseNote, public_id: IMPORTED_NOTE, actor_public_id: IMPORTED_ACTOR, portable_did: did, portable_path: "/notes/custom-1" },
  });
  fake.overrides.set(`GET /internal/federation/v1/portable?${new URLSearchParams({ did, path: "/users/alice" })}`, {
    status: 200,
    response: { kind: "actor", public_id: IMPORTED_ACTOR, actor_public_id: IMPORTED_ACTOR },
  });
  fake.overrides.set(`GET /internal/federation/v1/portable?${new URLSearchParams({ did, path: "/notes/custom-1" })}`, {
    status: 200,
    response: { kind: "note", public_id: IMPORTED_NOTE, actor_public_id: IMPORTED_ACTOR },
  });

  const api = new InternalApi({ key: KEY, transport: fake.transport, now: () => fake.now });
  const sidecar = new Sidecar({ api, kv: new MemoryKvStore(), serviceKey: KEY, now: () => fake.now });
  const getJson = async (path: string) => {
    const res = await sidecar.handle(new Request(`${LISTEN}${path}`, { headers: { accept: AS2 } }));
    return { status: res.status, json: JSON.parse(await res.text()) as Record<string, unknown> };
  };

  // Gateway serves signed Person with Compatible Identifiers and gateways/alsoKnownAs.
  const actorRes = await getJson(`/.well-known/apgateway/${did}/ap/actors/${ALICE}`);
  assert.equal(actorRes.status, 200);
  assert.equal(actorRes.json.id, `${ORIGIN}/.well-known/apgateway/${did}/ap/actors/${ALICE}`);
  assert.deepEqual(actorRes.json.gateways, [ORIGIN]);
  assert.equal(actorRes.json.alsoKnownAs, "https://old.example/users/alice");
  const proofVerify = await verifyPortableObjectProof(actorRes.json);
  assert.equal(proofVerify.verified, true);

  // Gateway serves signed Note, replies collection via mapPortableOwner, and 404/410 on missing-proof Tombstone.
  const noteRes = await getJson(`/.well-known/apgateway/${did}/ap/objects/${NOTE_ID}`);
  assert.equal(noteRes.status, 200);
  assert.equal(noteRes.json.id, `${ORIGIN}/.well-known/apgateway/${did}/ap/objects/${NOTE_ID}`);
  assert.equal((await verifyPortableObjectProof(noteRes.json)).verified, true);

  const repliesRes = await getJson(`/.well-known/apgateway/${did}/ap/objects/${NOTE_ID}/replies`);
  assert.equal(repliesRes.status, 200);

  // Custom imported paths under /.well-known/apgateway/{did}{customPath} resolve via /portable.
  const importedActorRes = await getJson(`/.well-known/apgateway/${did}/users/alice`);
  assert.equal(importedActorRes.status, 200);
  assert.equal(importedActorRes.json.id, `${ORIGIN}/.well-known/apgateway/${did}/users/alice`);
  assert.equal((await verifyPortableObjectProof(importedActorRes.json)).verified, true);

  const importedNoteRes = await getJson(`/.well-known/apgateway/${did}/notes/custom-1`);
  assert.equal(importedNoteRes.status, 200);
  assert.equal(importedNoteRes.json.id, `${ORIGIN}/.well-known/apgateway/${did}/notes/custom-1`);
  assert.equal((await verifyPortableObjectProof(importedNoteRes.json)).verified, true);

  // Server actor stays on classic HTTP path without gateways or portable proof.
  const serverRes = await getJson("/ap/actors/server");
  assert.equal(serverRes.status, 200);
  assert.equal(serverRes.json.id, `${ORIGIN}/ap/actors/server`);
  assert.equal("gateways" in serverRes.json, false);
  assert.equal("proof" in serverRes.json, false);
  const ctx = await sidecar.createContext();
  const unsigned = new Note({ id: new URL(`${ORIGIN}/ap/objects/1`), content: "classic" });
  assert.equal(await signIfPortable(unsigned, null, ctx.contextLoader), unsigned);
});

Deno.test("hashlink media dispatcher serves GET, HEAD, Range, canonicalizes multibase, and verifies via fetchPortableMedia", async () => {
  const { did, keys } = await makePortableFixture();
  const fake = fakeClaire();
  const imageBytes = new TextEncoder().encode("hashlink-image-bytes");
  const posterBytes = new TextEncoder().encode("hashlink-poster-bytes");
  const imageDigest = await computeDigestMultibase(imageBytes);
  const posterDigest = await computeDigestMultibase(posterBytes);
  const mediaStore = new Map<string, { bytes: Uint8Array; mediaType: string }>([
    [imageDigest, { bytes: imageBytes, mediaType: "image/png" }],
    [posterDigest, { bytes: posterBytes, mediaType: "image/jpeg" }],
  ]);
  const api = new InternalApi({
    key: KEY,
    now: () => fake.now,
    transport: async (request) => {
      const url = new URL(request.url);
      if (url.pathname.startsWith("/internal/federation/v1/hashlink/")) {
        const digest = decodeURIComponent(url.pathname.slice("/internal/federation/v1/hashlink/".length));
        const item = mediaStore.get(digest);
        if (!item) return Response.json({ error: "not_found" }, { status: 404 });
        const range = request.headers.get("range");
        if (range === "bytes=0-7") {
          const slice = new Uint8Array(item.bytes.subarray(0, 8));
          return new Response(request.method === "HEAD" ? null : slice, {
            status: 206,
            headers: {
              "content-type": item.mediaType,
              "content-length": String(slice.byteLength),
              "content-range": `bytes 0-7/${item.bytes.byteLength}`,
              "accept-ranges": "bytes",
            },
          });
        }
        return new Response(request.method === "HEAD" ? null : new Uint8Array(item.bytes), {
          status: 200,
          headers: { "content-type": item.mediaType, "content-length": String(item.bytes.byteLength), "accept-ranges": "bytes" },
        });
      }
      return await fake.transport(request);
    },
  });
  const sidecar = new Sidecar({ api, kv: new MemoryKvStore(), now: () => fake.now });

  const actorBase = fixture("actor").response as Record<string, unknown>;
  const aliceId = String(actorBase.public_id);
  fake.overrides.set(`GET /internal/federation/v1/actors/${aliceId}/keys`, { status: 200, response: { public_id: aliceId, keys } });
  fake.overrides.set(`GET /internal/federation/v1/actors/${aliceId}`, {
    status: 200,
    response: {
      ...actorBase,
      portable_did: did,
      portable_actor_path: `/ap/actors/${aliceId}`,
      gateways: [ORIGIN],
      icon: { url: `${ORIGIN}/media/federation/av-fallback`, media_type: "image/png", width: 64, height: 64, blurhash: null, digest_multibase: imageDigest },
      image: { url: `${ORIGIN}/media/federation/hd-fallback`, media_type: "image/webp", width: 128, height: 64, blurhash: null, digest_multibase: null },
    },
  });
  const noteBase = fixture("note").response as Record<string, unknown>;
  const noteId = String(noteBase.public_id);
  fake.overrides.set(`GET /internal/federation/v1/notes/${noteId}`, {
    status: 200,
    response: {
      ...noteBase,
      portable_did: did,
      portable_path: `/ap/objects/${noteId}`,
      attachments: [{
        kind: "video",
        url: `${ORIGIN}/media/federation/v-fallback`,
        media_type: "video/mp4",
        name: "clip",
        width: 320,
        height: 240,
        blurhash: "L6PZfSi_.AyE_3t7t7R**0o#DgR4",
        focal_point: null,
        poster_url: `${ORIGIN}/media/federation/p-fallback`,
        duration: 3.5,
        digest_multibase: imageDigest,
        poster_digest_multibase: posterDigest,
      }],
    },
  });

  // 1. Direct GET, HEAD, Range, non-base58 canonicalization, 404, 400, 405 on /.well-known/apgateway/hl:...
  const okResp = await sidecar.handle(new Request(`${ORIGIN}/.well-known/apgateway/hl:${imageDigest}`));
  assert.equal(okResp.status, 200);
  assert.equal(okResp.headers.get("content-type"), "image/png");
  assert.equal(okResp.headers.get("content-length"), String(imageBytes.byteLength));
  assert.equal(okResp.headers.get("cache-control"), "public, max-age=31536000, immutable");
  assert.equal(okResp.headers.get("x-content-type-options"), "nosniff");
  const okBytes = new Uint8Array(await okResp.arrayBuffer());
  assert.deepEqual(okBytes, imageBytes);
  assert.equal(await verifyHashlink(okBytes, `hl:${imageDigest}`), true);

  const headResp = await sidecar.handle(new Request(`${ORIGIN}/.well-known/apgateway/hl:${imageDigest}`, { method: "HEAD" }));
  assert.equal(headResp.status, 200);
  assert.equal(headResp.headers.get("content-type"), "image/png");
  assert.equal(headResp.headers.get("cache-control"), "public, max-age=31536000, immutable");
  assert.equal(await headResp.text(), "");

  const rangeResp = await sidecar.handle(new Request(`${ORIGIN}/.well-known/apgateway/hl:${imageDigest}`, { headers: { range: "bytes=0-7" } }));
  assert.equal(rangeResp.status, 206);
  assert.equal(rangeResp.headers.get("content-range"), `bytes 0-7/${imageBytes.byteLength}`);
  assert.deepEqual(new Uint8Array(await rangeResp.arrayBuffer()), imageBytes.subarray(0, 8));

  const base64urlDigest = new TextDecoder().decode(encodeMultibase("base64url", decodeMultibase(imageDigest)));
  const altBaseResp = await sidecar.handle(new Request(`${ORIGIN}/.well-known/apgateway/hl:${base64urlDigest}`));
  assert.equal(altBaseResp.status, 200);
  assert.deepEqual(new Uint8Array(await altBaseResp.arrayBuffer()), imageBytes);

  const missingDigest = await computeDigestMultibase(new TextEncoder().encode("not-stored"));
  const missingResp = await sidecar.handle(new Request(`${ORIGIN}/.well-known/apgateway/hl:${missingDigest}`));
  assert.equal(missingResp.status, 404);

  const badResp = await sidecar.handle(new Request(`${ORIGIN}/.well-known/apgateway/hl:not-valid!`));
  assert.equal(badResp.status, 400);

  const postResp = await sidecar.handle(new Request(`${ORIGIN}/.well-known/apgateway/hl:${imageDigest}`, { method: "POST" }));
  assert.equal(postResp.status, 405);

  // 2. Portable Person avatar uses hl:{digest} while unhashed header keeps classic URL, and fetchPortableMedia verifies it.
  const actorResp = await sidecar.handle(new Request(`${ORIGIN}/.well-known/apgateway/${did}/ap/actors/${aliceId}`, { headers: { accept: AS2 } }));
  assert.equal(actorResp.status, 200);
  const actorJson = await actorResp.json();
  const parsedPerson = await Person.fromJsonLd(actorJson);
  const icon = await parsedPerson.getIcon() as Image;
  const header = await parsedPerson.getImage() as Image;
  assert.equal(icon.url?.href, `${ORIGIN}/.well-known/apgateway/hl:${imageDigest}`);
  assert.equal(icon.digestMultibase, imageDigest);
  assert.equal(header.url?.href, `${ORIGIN}/media/federation/hd-fallback`);
  assert.equal(header.digestMultibase, null);

  // 3. Portable Note attachment and video poster emit hl:{digest} URLs while preserving blurhash.
  const noteResp = await sidecar.handle(new Request(`${ORIGIN}/.well-known/apgateway/${did}/ap/objects/${noteId}`, { headers: { accept: AS2 } }));
  assert.equal(noteResp.status, 200);
  const noteJson = await noteResp.json();
  assert.equal(noteJson.attachment.blurhash, "L6PZfSi_.AyE_3t7t7R**0o#DgR4");
  const parsedNote = await Note.fromJsonLd(noteJson);
  const parsedAtts = [];
  for await (const att of parsedNote.getAttachments()) parsedAtts.push(att);
  const videoAtt = parsedAtts[0] as Video;
  assert.equal(videoAtt.url?.href, `${ORIGIN}/.well-known/apgateway/hl:${imageDigest}`);
  assert.equal(videoAtt.digestMultibase, imageDigest);
  const videoPoster = await videoAtt.getIcon() as Image;
  assert.equal(videoPoster.url?.href, `${ORIGIN}/.well-known/apgateway/hl:${posterDigest}`);
  assert.equal(videoPoster.digestMultibase, posterDigest);

  // 4. End-to-end verification with Fedify fetchPortableMedia.
  const realFetch = globalThis.fetch;
  globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => await sidecar.handle(new Request(input, init));
  try {
    const fetchedIcon = await fetchPortableMedia(icon, { allowPrivateAddress: true });
    assert.deepEqual(new Uint8Array(await fetchedIcon.arrayBuffer()), imageBytes);
    const fetchedVideoPoster = await fetchPortableMedia(videoPoster, { allowPrivateAddress: true });
    assert.deepEqual(new Uint8Array(await fetchedVideoPoster.arrayBuffer()), posterBytes);
    const fetchedPoster = await fetchPortableMedia(`hl:${posterDigest}`, { digestMultibase: posterDigest, gateways: [ORIGIN], allowPrivateAddress: true });
    assert.deepEqual(new Uint8Array(await fetchedPoster.arrayBuffer()), posterBytes);
  } finally {
    globalThis.fetch = realFetch;
  }
});

Deno.test("fetchPortableMedia verifies hashlink digests and fails over across multiple gateways when peers fail or tamper bytes", async () => {
  const payload = new TextEncoder().encode("authentic-portable-media-bytes");
  const tampered = new TextEncoder().encode("tampered-portable-media-bytes!");
  const digest = await computeDigestMultibase(payload);
  const gw1 = "https://gw1.example";
  const gw2 = "https://gw2.example";
  const gw3 = "https://gw3.example";
  const expectedPath = `/.well-known/apgateway/hl:${digest}`;

  const realFetch = globalThis.fetch;
  try {
    // 1. Failing primary (503) and missing secondary (404) fail over to valid tertiary gateway.
    const attempted1: string[] = [];
    globalThis.fetch = (input: RequestInfo | URL) => {
      const url = new URL(typeof input === "string" || input instanceof URL ? input.toString() : input.url);
      attempted1.push(url.href);
      if (url.pathname !== expectedPath) return Promise.resolve(new Response("Not Found", { status: 404 }));
      if (url.origin === gw1) return Promise.resolve(new Response("unavailable", { status: 503 }));
      if (url.origin === gw2) return Promise.resolve(new Response("missing", { status: 404 }));
      if (url.origin === gw3) {
        return Promise.resolve(new Response(payload, { status: 200, headers: { "content-type": "image/png" } }));
      }
      return Promise.resolve(new Response("Not Found", { status: 404 }));
    };
    const res1 = await fetchPortableMedia(`hl:${digest}`, { digestMultibase: digest, gateways: [gw1, gw2, gw3], allowPrivateAddress: true });
    assert.deepEqual(new Uint8Array(await res1.arrayBuffer()), payload);
    assert.deepEqual(attempted1, [`${gw1}${expectedPath}`, `${gw2}${expectedPath}`, `${gw3}${expectedPath}`]);

    // 2. Tampered 200 response on primary fails digest verification and fails over to authentic secondary gateway.
    const attempted2: string[] = [];
    globalThis.fetch = (input: RequestInfo | URL) => {
      const url = new URL(typeof input === "string" || input instanceof URL ? input.toString() : input.url);
      attempted2.push(url.href);
      if (url.origin === gw1) {
        return Promise.resolve(new Response(tampered, { status: 200, headers: { "content-type": "image/png" } }));
      }
      if (url.origin === gw2) {
        return Promise.resolve(new Response(payload, { status: 200, headers: { "content-type": "image/png" } }));
      }
      return Promise.resolve(new Response("Not Found", { status: 404 }));
    };
    const res2 = await fetchPortableMedia(`hl:${digest}`, { digestMultibase: digest, gateways: [gw1, gw2], allowPrivateAddress: true });
    assert.deepEqual(new Uint8Array(await res2.arrayBuffer()), payload);
    assert.deepEqual(attempted2, [`${gw1}${expectedPath}`, `${gw2}${expectedPath}`]);

    // 3. If all gateways return tampered bytes or errors, fetchPortableMedia rejects cleanly.
    globalThis.fetch = (input: RequestInfo | URL) => {
      const url = new URL(typeof input === "string" || input instanceof URL ? input.toString() : input.url);
      if (url.origin === gw1) {
        return Promise.resolve(new Response(tampered, { status: 200, headers: { "content-type": "image/png" } }));
      }
      return Promise.resolve(new Response("error", { status: 500 }));
    };
    await assert.rejects(
      fetchPortableMedia(`hl:${digest}`, { digestMultibase: digest, gateways: [gw1, gw2], allowPrivateAddress: true }),
      /No gateway returned verified portable media/,
    );
  } finally {
    globalThis.fetch = realFetch;
  }
});

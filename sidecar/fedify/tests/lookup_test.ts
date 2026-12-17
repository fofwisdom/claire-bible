// Fediverse lookup of the sidecar (`GET /internal/lookup`, FEDERATION.md Section 30): the route against the shared fixtures of tests/fixtures/federation_lookup/, the checks of the request, and the calls to Fedify.
// All servers are in this process, as in the other test files: the test task has no network permission. The remote servers are a table of documents that the fetch of this file gives; another address gives 404.

import assert from "node:assert/strict";
import { getDocumentLoader, MemoryKvStore } from "@fedify/fedify";
import { createFederation } from "@fedify/testing";
import { Collection, Image, LanguageString, lookupObject, Note, type Object as ASObject, OrderedCollection, Person, PropertyValue, PUBLIC_COLLECTION, Question } from "@fedify/fedify/vocab";
import { AUDIENCE_SIDECAR, InternalApi, signedHeaders } from "../src/internal_api.ts";
import { fediverseLookup, lookupTarget } from "../src/lookup.ts";
import { Sidecar } from "../src/sidecar.ts";
import { CONTENT_MAX_BYTES } from "../src/timeline.ts";
import { fakeClaire, type Fixture, FIXTURE_DIR, KEY } from "./fixtures.ts";

const ALICE = "116412345678901234";
const ALICE_KEY = `https://claire.example.com/.well-known/apgateway/did:key:z6MkjiPhkzwUoc1hbLK8EsfUEX43FvYu5Uu58cnVvo5rqTLV/ap/actors/${ALICE}#main-key`;
const AS2 = "application/activity+json";
// The reverse proxy of Claire sends requests to this address.
const LISTEN = "http://127.0.0.1:8790";
const DAN = "https://remote.example/users/dan";
const NOTE = "https://remote.example/users/dan/statuses/1";

function lookupFixture(name: string): Fixture {
  return JSON.parse(Deno.readTextFileSync(new URL(`federation_lookup/${name}.json`, FIXTURE_DIR)));
}

function path(target: string, actor: string | null = ALICE): string {
  return `/internal/lookup?target=${encodeURIComponent(target)}${actor === null ? "" : `&actor=${actor}`}`;
}

function none(reason: string) {
  return { result: "none", reason, actor: null, object: null };
}

function dan(values: Record<string, unknown> = {}): Person {
  return new Person({ id: new URL(DAN), preferredUsername: "dan", name: "Dan", inbox: new URL(`${DAN}/inbox`), url: new URL("https://remote.example/@dan"), summary: '<p>Notes about <a href="https://remote.example/tags/maps">#maps</a></p>', indexable: true, followers: new URL(`${DAN}/followers`), following: new URL(`${DAN}/following`), outbox: new URL(`${DAN}/outbox`), ...values });
}

function note(values: Record<string, unknown> = {}): Note {
  return new Note({ id: new URL(NOTE), url: new URL("https://remote.example/@dan/1"), attribution: new URL(DAN), content: new LanguageString("<p>A post of Dan</p>", "en"), published: Temporal.Instant.fromEpochMilliseconds(1_800_000_300_000), to: PUBLIC_COLLECTION, ...values });
}

// The sidecar with the service key of Claire, and the server remote.example of the fixtures: the WebFinger answer of dan, the actor document of dan with its three collections, and one public note.
async function setup() {
  const fake = fakeClaire();
  const api = new InternalApi({ key: KEY, transport: fake.transport, now: () => fake.now });
  const sidecar = new Sidecar({ api, kv: new MemoryKvStore(), serviceKey: KEY, now: () => fake.now });
  const documents = new Map<string, unknown>();
  // The self link of each handle that WebFinger knows.
  const handles = new Map<string, string>([["acct:dan@remote.example", DAN]]);
  // Each request to another server: the address and the key of its signature (null for a request without a signature).
  const fetched: { url: string; keyId: string | null }[] = [];
  const realFetch = globalThis.fetch;
  globalThis.fetch = (input: RequestInfo | URL, init?: RequestInit) => {
    const request = new Request(input, init);
    const url = new URL(request.url);
    const signature = `${request.headers.get("signature-input") ?? ""} ${request.headers.get("signature") ?? ""}`;
    fetched.push({ url: request.url, keyId: /keyid="([^"]+)"/i.exec(signature)?.[1] ?? null });
    if (url.pathname === "/.well-known/webfinger") {
      const resource = url.searchParams.get("resource") ?? "";
      const self = handles.get(resource);
      if (self === undefined) return Promise.resolve(new Response("Not Found", { status: 404 }));
      return Promise.resolve(new Response(JSON.stringify({ subject: resource, links: [{ rel: "self", type: AS2, href: self }] }), { headers: { "content-type": "application/jrd+json" } }));
    }
    const document = documents.get(request.url);
    if (document === undefined) return Promise.resolve(new Response("Not Found", { status: 404 }));
    return Promise.resolve(new Response(JSON.stringify(document), { headers: { "content-type": AS2 } }));
  };
  const add = async (object: ASObject, at?: string) => documents.set(at ?? object.id!.href, await object.toJsonLd());
  await add(dan());
  await add(new OrderedCollection({ id: new URL(`${DAN}/followers`), totalItems: 12 }));
  await add(new OrderedCollection({ id: new URL(`${DAN}/following`), totalItems: 3 }));
  await add(new OrderedCollection({ id: new URL(`${DAN}/outbox`), totalItems: 40, first: new URL(`${DAN}/outbox?page=true`) }));
  await add(note());
  // A request with the signature of Claire, or without it.
  const call = async (target: string, options: { method?: string; signed?: boolean } = {}) => {
    const method = options.method ?? "GET";
    const headers: Record<string, string> = options.signed === false ? {} : await signedHeaders(KEY, AUDIENCE_SIDECAR, method, target, new Uint8Array(), fake.now);
    const response = await sidecar.handle(new Request(`${LISTEN}${target}`, { method, headers }));
    const text = await response.text();
    return { status: response.status, headers: response.headers, text, json: response.headers.get("content-type")?.startsWith("application/json") ? JSON.parse(text) : null };
  };
  const requestsTo = (host: string) => fetched.filter((entry) => new URL(entry.url).hostname === host).map((entry) => entry.url);
  return { fake, sidecar, documents, handles, fetched, add, call, requestsTo, restore: () => (globalThis.fetch = realFetch) };
}

Deno.test("each fixture of the Fediverse lookup has a test in this file", () => {
  const names = [...Deno.readDirSync(new URL("federation_lookup/", FIXTURE_DIR))].filter((entry) => entry.name.endsWith(".json")).map((entry) => entry.name.slice(0, -5)).sort();
  assert.deepEqual(names, ["actor", "none", "object"]);
});

for (const name of ["actor", "object", "none"]) {
  Deno.test(`GET /internal/lookup gives the answer of the fixture ${name}`, async () => {
    const { call, restore } = await setup();
    try {
      const expected = lookupFixture(name);
      assert.equal(expected.request.method, "GET");
      const answer = await call(expected.request.path);
      assert.equal(answer.status, expected.status);
      assert.equal(answer.headers.get("content-type"), "application/json; charset=utf-8");
      assert.equal(answer.headers.get("cache-control"), "no-store");
      if (name === "object") {
        const expectedObj = expected.response.object as Record<string, unknown>;
        assert.deepEqual(answer.json, {
          ...expected.response,
          object: {
            ...expectedObj,
            author: {
              ...(expectedObj.author as Record<string, unknown>),
              icon: null,
              url: "https://remote.example/@dan",
              type: "Person",
              locked: false,
              gateways: [],
            },
          },
        });
      } else {
        assert.deepEqual(answer.json, expected.response);
      }
    } finally {
      restore();
    }
  });
}

Deno.test("the lookup of a handle asks WebFinger, and the key of the account signs each read of a document", async () => {
  const { call, fetched, restore } = await setup();
  try {
    assert.equal((await call(path("@dan@remote.example"))).json.result, "actor");
    assert.equal(fetched[0].url, "https://remote.example/.well-known/webfinger?resource=acct%3Adan%40remote.example");
    const documents = fetched.slice(1);
    assert.deepEqual(documents.map((entry) => entry.url).sort(), [DAN, `${DAN}/followers`, `${DAN}/following`, `${DAN}/outbox`]);
    assert.deepEqual([...new Set(documents.map((entry) => entry.keyId))], [ALICE_KEY]);

    // The other forms of a handle, with spaces around the target, give the same actor.
    for (const target of ["dan@remote.example", "acct:dan@remote.example", "  @dan@remote.example "]) assert.equal((await call(path(target))).json.actor.iri, DAN, target);

    // The read of an address and the read of the author of a post have the signature too.
    fetched.length = 0;
    assert.equal((await call(path(NOTE))).json.result, "object");
    assert.deepEqual(fetched, [{ url: NOTE, keyId: ALICE_KEY }, { url: DAN, keyId: ALICE_KEY }]);
  } finally {
    restore();
  }
});

Deno.test("the lookup route refuses a request without the signature of Claire, another method, and bad parameters", async () => {
  const { call, fetched, restore } = await setup();
  try {
    const good = path("@dan@remote.example");
    assert.equal((await call(good, { signed: false })).status, 401);
    const post = await call(good, { method: "POST" });
    assert.equal(post.status, 405);
    assert.equal(post.headers.get("allow"), "GET");

    // A target that is not a handle and not an `https:` address. The canonical origin of the fixtures is `https:`, so an `http:` address is refused.
    for (const target of ["", "   ", "dan", "not a handle", "ftp://remote.example/users/dan", "mailto:dan@remote.example", "http://remote.example/users/dan", `https://remote.example/${"a".repeat(2048)}`]) {
      const answer = await call(path(target));
      assert.equal(answer.status, 400, target);
      assert.ok(answer.headers.get("content-type")?.startsWith("text/plain"));
    }
    assert.equal((await call("/internal/lookup?actor=" + ALICE)).status, 400);
    assert.equal((await call(`${path("@dan@remote.example")}&skip_counts=bad`)).status, 400);
    for (const actor of [null, "", "alice", "0"]) assert.equal((await call(path("@dan@remote.example", actor))).status, 400, String(actor));

    // An account that has no key is not an actor: 404, and no request with a loader that has no signature.
    const noKey = await call(path("@dan@remote.example", "316412345678901234"));
    assert.equal(noKey.status, 404);
    assert.ok(noKey.headers.get("content-type")?.startsWith("text/plain"));
    assert.deepEqual(fetched, []);
  } finally {
    restore();
  }
});

Deno.test("an http address is a target when the canonical origin of the server is http", async () => {
  const { fake, call, restore } = await setup();
  try {
    fake.config = { canonical_origin: "http://claire.test:8000", handle_host: "claire.test:8000" };
    const answer = await call(path("http://remote.example/users/nobody"));
    assert.equal(answer.status, 200);
    assert.deepEqual(answer.json, none("not_found"));
  } finally {
    restore();
  }
});

Deno.test("the lookup makes no request to a blocked domain and no request for a server that is unavailable", async () => {
  const { add, handles, call, fetched, requestsTo, restore } = await setup();
  try {
    // blocked.example has the rule `suspend` and dead.example is unavailable in the server rules of the contract fixtures.
    for (const target of ["@mallory@blocked.example", "https://blocked.example/users/mallory", "https://sub.blocked.example/notes/1"]) assert.deepEqual((await call(path(target))).json, none("blocked_domain"), target);
    for (const target of ["@frank@dead.example", "https://dead.example/users/frank"]) assert.deepEqual((await call(path(target))).json, none("server_unavailable"), target);
    assert.deepEqual(fetched, []);

    // The WebFinger answer of a server that is not blocked gives an actor on a blocked domain: the actor document is not read.
    handles.set("acct:proxy@remote.example", "https://blocked.example/users/mallory");
    await add(new Person({ id: new URL("https://blocked.example/users/mallory"), preferredUsername: "mallory", inbox: new URL("https://blocked.example/users/mallory/inbox") }));
    assert.deepEqual((await call(path("@proxy@remote.example"))).json, none("blocked_domain"));
    assert.deepEqual(requestsTo("blocked.example"), []);
    assert.equal(requestsTo("remote.example").length, 1);
  } finally {
    restore();
  }
});

Deno.test("a post that is not public, an object of another type, and a post over the content limit have no normal form", async () => {
  const { add, call, restore } = await setup();
  try {
    // A post for the followers only: the public collection is not in `to` or `cc`.
    await add(note({ id: new URL(`${DAN}/statuses/2`), to: new URL(`${DAN}/followers`) }));
    assert.deepEqual((await call(path(`${DAN}/statuses/2`))).json, none("not_public"));
    // A collection is not an actor and not a post.
    assert.deepEqual((await call(path(`${DAN}/followers`))).json, none("unsupported_type"));
    // A post whose author is on another origin.
    await add(note({ id: new URL(`${DAN}/statuses/3`), attribution: new URL("https://other.example/users/eve") }));
    assert.deepEqual((await call(path(`${DAN}/statuses/3`))).json, none("unsupported_type"));
    await add(note({ id: new URL(`${DAN}/statuses/4`), content: "a".repeat(CONTENT_MAX_BYTES + 1) }));
    assert.deepEqual((await call(path(`${DAN}/statuses/4`))).json, none("too_large"));
    // A document whose object has an ID on another origin: `lookupObject` of Fedify gives null for it.
    await add(note({ id: new URL("https://other.example/notes/1"), attribution: new URL("https://other.example/users/eve") }), `${DAN}/statuses/5`);
    assert.deepEqual((await call(path(`${DAN}/statuses/5`))).json, none("not_found"));
  } finally {
    restore();
  }
});

Deno.test("a collection that fails gives a null count, and the answer is still the actor", async () => {
  const { documents, add, call, requestsTo, restore } = await setup();
  try {
    // The followers collection is not available, the following collection has no total, and the outbox is on another origin.
    documents.delete(`${DAN}/followers`);
    await add(new OrderedCollection({ id: new URL(`${DAN}/following`) }));
    await add(dan({ outbox: new URL("https://other.example/users/dan/outbox"), manuallyApprovesFollowers: true }));
    await add(new OrderedCollection({ id: new URL("https://other.example/users/dan/outbox"), totalItems: 99 }));
    const answer = await call(path(DAN));
    assert.equal(answer.status, 200);
    assert.deepEqual(answer.json, { result: "actor", reason: null, actor: { ...(lookupFixture("actor").response.actor as object), locked: true, followers: null, following: null, posts: null }, object: null });
    assert.deepEqual(requestsTo("other.example"), []);

    // When the actor document of the author is not available, the author of a post has the ID only.
    documents.delete(DAN);
    const post = await call(path(NOTE));
    assert.deepEqual(post.json.object.author, { iri: DAN, name: null, handle: null, gateways: [] });
  } finally {
    restore();
  }
});

Deno.test("lookup actor extracts icon, image, PropertyValue fields, and indexable", async () => {
  const { add, documents, call, restore } = await setup();
  try {
    await add(dan({
      icon: new Image({ url: new URL("https://remote.example/media/avatar.png"), mediaType: "image/png" }),
      attachments: [
        new PropertyValue({ name: "Website", value: '<a href="https://remote.example">remote.example</a>' }),
        new PropertyValue({ name: "City", value: "Seoul" }),
        new PropertyValue({ name: "Role", value: "Writer" }),
        new PropertyValue({ name: "Lang", value: "Korean" }),
        new PropertyValue({ name: "Ignored", value: "Fifth" }),
      ],
      indexable: undefined,
    }));
    const rawDan = documents.get(DAN) as Record<string, unknown>;
    rawDan.image = "https://remote.example/media/header.jpg";
    const answer = await call(path(DAN));
    assert.equal(answer.status, 200);
    assert.equal(answer.json.actor.icon, "https://remote.example/media/avatar.png");
    assert.equal(answer.json.actor.image, "https://remote.example/media/header.jpg");
    assert.equal(answer.json.actor.indexable, false);
    assert.deepEqual(answer.json.actor.fields, [
      { name: "Website", value_html: '<a href="https://remote.example">remote.example</a>' },
      { name: "City", value_html: "Seoul" },
      { name: "Role", value_html: "Writer" },
      { name: "Lang", value_html: "Korean" },
    ]);
  } finally {
    restore();
  }
});

Deno.test("fediverseLookup with @fedify/testing resolves Question polls and refuses portable ap:// IRIs", async () => {
  const pollIri = `${DAN}/statuses/poll-1`;
  const docs = new Map<string, unknown>([
    [DAN, await dan().toJsonLd()],
    [pollIri, await new Question({
      id: new URL(pollIri),
      attribution: new URL(DAN),
      content: "<p>Choose a format</p>",
      to: PUBLIC_COLLECTION,
      exclusiveOptions: [
        new Note({ name: "Markdown", to: PUBLIC_COLLECTION, replies: new Collection({ totalItems: 9 }) }),
        new Note({ name: "HTML", to: PUBLIC_COLLECTION, replies: new Collection({ totalItems: 3 }) }),
      ],
      voters: 12,
      endTime: Temporal.Instant.fromEpochMilliseconds(2_000_000_000_000),
    }).toJsonLd()],
  ]);
  const documentLoader = (url: string) => {
    const doc = docs.get(url);
    if (doc === undefined) return Promise.reject(new Error(`not found: ${url}`));
    return Promise.resolve({ contextUrl: null, documentUrl: url, document: doc });
  };
  const contextLoader = getDocumentLoader();
  const mockFed = createFederation<void>({ origin: "https://claire.example.com", documentLoader, contextLoader });
  const mockCtx = mockFed.createContext(new URL("https://claire.example.com"), undefined);
  const ctx = {
    lookupObject: (target: string | URL, options?: { documentLoader?: typeof documentLoader; contextLoader?: typeof contextLoader }) =>
      typeof target === "string" && target.startsWith("ap://")
        ? mockCtx.lookupObject(target, options)
        : lookupObject(target, { documentLoader: options?.documentLoader ?? documentLoader, contextLoader: options?.contextLoader ?? contextLoader }),
  };
  const res = await fediverseLookup({ ctx, documentLoader, contextLoader, isBlocked: () => Promise.resolve(false), isUnavailable: () => Promise.resolve(false) }, pollIri);
  assert.equal(res.result, "object");
  assert.equal(res.object?.type, "Question");
  assert.deepEqual(res.object?.poll, {
    multiple: false,
    options: [{ title: "Markdown", votes_count: 9 }, { title: "HTML", votes_count: 3 }],
    voters_count: 12,
    closed_at: 2_000_000_000,
    closed: false,
  });

  // Portable FEP-ef61 ap:// IRIs pass lookupTarget when they carry a DID authority; unknown objects return not_found.
  assert.equal(lookupTarget("ap://did:web:remote.example/notes/1", "https://claire.example"), "ap://did:web:remote.example/notes/1");
  const apRes = await fediverseLookup({ ctx: mockCtx, documentLoader, contextLoader, isBlocked: () => Promise.resolve(false), isUnavailable: () => Promise.resolve(false) }, "ap://did:web:remote.example/notes/1");
  assert.deepEqual(apRes, { result: "none", reason: "not_found", actor: null, object: null });
});

Deno.test("GET /internal/lookup supports skip_counts=1 and actor=server fallback", async () => {
  const { call, fetched, restore } = await setup();
  try {
    const skipped = await call(`${path(DAN, "server")}&skip_counts=1`);
    assert.equal(skipped.status, 200);
    assert.equal(skipped.json.result, "actor");
    assert.equal(skipped.json.actor.iri, DAN);
    assert.equal(skipped.json.actor.handle, "@dan@remote.example");
    assert.equal(skipped.json.actor.followers, null);
    assert.equal(skipped.json.actor.following, null);
    assert.equal(skipped.json.actor.posts, null);
    assert.deepEqual(fetched, [{ url: DAN, keyId: "https://claire.example.com/ap/actors/server#main-key" }]);
  } finally {
    restore();
  }
});

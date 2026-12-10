// Tests for fills.ts (ctx.traverseCollection migration, MAX_REQUESTS, FILL_SECONDS deadline, same-origin guard, and isBlocked guard).

import assert from "node:assert/strict";
import { getDocumentLoader, MemoryKvStore } from "@fedify/fedify";
import { Create, Note, type Object as ASObject, OrderedCollection, OrderedCollectionPage, Person, PUBLIC_COLLECTION } from "@fedify/fedify/vocab";
import { readActorPosts } from "../src/fills.ts";
import { InternalApi } from "../src/internal_api.ts";
import { Sidecar } from "../src/sidecar.ts";
import { fakeClaire, fixture, KEY } from "./fixtures.ts";

const DAN = "https://remote.example/users/dan";

function setup() {
  const fake = fakeClaire();
  const api = new InternalApi({ key: KEY, transport: fake.transport, now: () => fake.now });
  const sidecar = new Sidecar({ api, kv: new MemoryKvStore(), now: () => fake.now });
  const documents = new Map<string, unknown>();
  const fetched: string[] = [];
  const standard = getDocumentLoader();
  const realFetch = globalThis.fetch;
  globalThis.fetch = (input: RequestInfo | URL, init?: RequestInit) => {
    const request = new Request(input, init);
    const url = request.url;
    fetched.push(url);
    if (documents.has(url)) return Promise.resolve(new Response(JSON.stringify(documents.get(url)), { headers: { "content-type": "application/activity+json" } }));
    return Promise.resolve(new Response("Not Found", { status: 404 }));
  };
  const documentLoader = async (url: string, init?: { signal?: AbortSignal }) => {
    fetched.push(url);
    if (documents.has(url)) return { contextUrl: null, documentUrl: url, document: documents.get(url) };
    if (url.startsWith("https://")) return { contextUrl: null, documentUrl: url, document: { error: "not_found" } };
    return await standard(url, init);
  };
  const add = async (object: ASObject) => documents.set(object.id!.href, await object.toJsonLd());
  const note = (id: string, author = DAN) => new Note({ id: new URL(id), attribution: new URL(author), content: "<p>post</p>", to: PUBLIC_COLLECTION });
  return { sidecar, documents, fetched, documentLoader, add, note, restore: () => (globalThis.fetch = realFetch) };
}

Deno.test("readActorPosts traverses multiple pages via ctx.traverseCollection and stops at 2 * maxItems", async () => {
  const { sidecar, fetched, documentLoader, add, note, restore } = setup();
  try {
    const outbox = `${DAN}/outbox`;
    await add(new Person({ id: new URL(DAN), preferredUsername: "dan", inbox: new URL(`${DAN}/inbox`), outbox: new URL(outbox) }));
    await add(new OrderedCollection({ id: new URL(outbox), first: new URL(`${outbox}?page=1`) }));
    for (let page = 1; page <= 4; page++) {
      const items = [
        new Create({ id: new URL(`https://remote.example/activities/p${page}-1`), actor: new URL(DAN), object: note(`https://remote.example/notes/p${page}-1`) }),
        new Create({ id: new URL(`https://remote.example/activities/p${page}-2`), actor: new URL(DAN), object: note(`https://remote.example/notes/p${page}-2`) }),
      ];
      await add(new OrderedCollectionPage({ id: new URL(`${outbox}?page=${page}`), partOf: new URL(outbox), next: page < 4 ? new URL(`${outbox}?page=${page + 1}`) : null, items }));
    }
    const ctx = await sidecar.createContext();
    const posts = await readActorPosts(DAN, {
      documentLoader,
      contextLoader: ctx.contextLoader,
      traverseCollection: ctx.traverseCollection.bind(ctx),
      origin: "https://claire.example.com",
      isBlocked: () => Promise.resolve(false),
      maxItems: 2,
      deadline: Date.now() + 30_000,
    });
    assert.deepEqual(posts.map((p) => p.object_iri), [
      "https://remote.example/notes/p1-1",
      "https://remote.example/notes/p1-2",
      "https://remote.example/notes/p2-1",
      "https://remote.example/notes/p2-2",
    ]);
    assert.ok(!fetched.includes(`${outbox}?page=3`), fetched.join("\n"));
  } finally {
    restore();
  }
});

Deno.test("readActorPosts enforces same-origin guard, isBlocked guard, MAX_REQUESTS, and deadline", async () => {
  const { sidecar, fetched, documentLoader, add, note, restore } = setup();
  try {
    const outbox = `${DAN}/outbox`;
    const featured = `${DAN}/featured`;
    await add(new Person({ id: new URL(DAN), preferredUsername: "dan", inbox: new URL(`${DAN}/inbox`), featured: new URL(featured), outbox: new URL(outbox) }));
    await add(new OrderedCollection({ id: new URL(featured), first: new URL("https://evil.example/featured-page-1") }));
    await add(new OrderedCollection({ id: new URL(outbox), first: new URL(`${outbox}?page=1`) }));
    await add(new OrderedCollectionPage({
      id: new URL(`${outbox}?page=1`),
      partOf: new URL(outbox),
      next: new URL("https://other.example/outbox?page=2"),
      items: [
        new Create({ id: new URL("https://remote.example/activities/1"), actor: new URL(DAN), object: new URL("https://other.example/notes/foreign") }),
        new Create({ id: new URL("https://remote.example/activities/2"), actor: new URL(DAN), object: note("https://remote.example/notes/ok") }),
      ],
    }));
    const ctx = await sidecar.createContext();
    const posts = await readActorPosts(DAN, {
      documentLoader,
      contextLoader: ctx.contextLoader,
      traverseCollection: ctx.traverseCollection.bind(ctx),
      origin: "https://claire.example.com",
      isBlocked: () => Promise.resolve(false),
      maxItems: 10,
      deadline: Date.now() + 30_000,
    });
    assert.deepEqual(posts.map((p) => p.object_iri), ["https://remote.example/notes/ok"]);
    assert.ok(!fetched.some((u) => u.startsWith("https://evil.example/") || u.startsWith("https://other.example/")));

    // Blocked domain returns empty without fetching.
    fetched.length = 0;
    const blocked = await readActorPosts(DAN, {
      documentLoader,
      contextLoader: ctx.contextLoader,
      traverseCollection: ctx.traverseCollection.bind(ctx),
      origin: "https://claire.example.com",
      isBlocked: (host) => Promise.resolve(host === "remote.example"),
      maxItems: 10,
      deadline: Date.now() + 30_000,
    });
    assert.deepEqual(blocked, []);
    assert.deepEqual(fetched, []);

    // Expired deadline returns empty without fetching.
    const expired = await readActorPosts(DAN, {
      documentLoader,
      contextLoader: ctx.contextLoader,
      traverseCollection: ctx.traverseCollection.bind(ctx),
      origin: "https://claire.example.com",
      isBlocked: () => Promise.resolve(false),
      maxItems: 10,
      deadline: Date.now() - 1,
    });
    assert.deepEqual(expired, []);

    // MAX_REQUESTS (60) caps multi-page traversal cleanly.
    fetched.length = 0;
    for (let page = 1; page <= 80; page++) {
      await add(new OrderedCollectionPage({
        id: new URL(`${outbox}?page=${page}`),
        partOf: new URL(outbox),
        next: new URL(`${outbox}?page=${page + 1}`),
        items: [new Create({ id: new URL(`https://remote.example/activities/cap-${page}`), actor: new URL(DAN), object: note(`https://remote.example/notes/cap-${page}`) })],
      }));
    }
    const capped = await readActorPosts(DAN, {
      documentLoader,
      contextLoader: ctx.contextLoader,
      traverseCollection: ctx.traverseCollection.bind(ctx),
      origin: "https://claire.example.com",
      isBlocked: () => Promise.resolve(false),
      maxItems: 200,
      deadline: Date.now() + 30_000,
    });
    assert.ok(capped.length <= 60);
    assert.ok(fetched.length <= 60, `fetched ${fetched.length} URLs`);
  } finally {
    restore();
  }
});

Deno.test("readActorPosts reads portable outbox Create items with #create fragment IDs cleanly", async () => {
  const providerFake = fakeClaire();
  const origin = "https://claire.example.com";
  const prefix = "/internal/federation/v1";
  const did = "did:key:z6MkjiPhkzwUoc1hbLK8EsfUEX43FvYu5Uu58cnVvo5rqTLV";
  const actorId = "116412345678901234";
  const actorUrl = `${origin}/.well-known/apgateway/${did}/ap/actors/${actorId}`;
  const noteId = "816412345678901240";
  const noteUrl = `${origin}/.well-known/apgateway/${did}/ap/objects/${noteId}`;
  // Return empty featured so the test verifies outbox traversal alone produces the portable Note.
  providerFake.overrides.set(`GET ${prefix}/actors/${actorId}/featured`, { status: 200, response: { public_id: actorId, total: 0, items: [] } });
  providerFake.overrides.set(`GET ${prefix}/actors/${actorId}/outbox?limit=20`, { status: 200, response: { public_id: actorId, total: 1, items: [{ id: noteId, published_at: 1800000370.0, updated_at: 1800000370.0 }], next_max_id: null } });
  const providerSidecar = new Sidecar({ api: new InternalApi({ key: KEY, transport: providerFake.transport, now: () => providerFake.now }), kv: new MemoryKvStore(), now: () => providerFake.now });

  const consumerFake = fakeClaire();
  consumerFake.config = { canonical_origin: "https://consumer.example" };
  const consumerSidecar = new Sidecar({ api: new InternalApi({ key: KEY, transport: consumerFake.transport, now: () => consumerFake.now }), kv: new MemoryKvStore(), now: () => consumerFake.now });
  const realFetch = globalThis.fetch;
  globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const req = new Request(input, init);
    if (new URL(req.url).origin === origin) return await providerSidecar.handle(req);
    return new Response("Not Found", { status: 404 });
  };
  try {
    const ctx = await consumerSidecar.createContext();
    const documentLoader = async (url: string) => {
      const resp = await providerSidecar.handle(new Request(url, { headers: { accept: "application/activity+json" } }));
      if (!resp.ok) throw new Error(`HTTP ${resp.status} for ${url}`);
      return { contextUrl: null, documentUrl: resp.url || url, document: await resp.json() };
    };
    const posts = await readActorPosts(actorUrl, {
      documentLoader,
      contextLoader: ctx.contextLoader,
      traverseCollection: ctx.traverseCollection.bind(ctx),
      verifyPortableObject: ctx.verifyPortableObject?.bind(ctx),
      origin: "https://consumer.example",
      isBlocked: () => Promise.resolve(false),
      maxItems: 20,
      deadline: Date.now() + 30_000,
    });
    assert.deepEqual(posts.map((p) => p.object_iri), [noteUrl]);
    assert.equal(posts[0].type, "Note");
    assert.equal((fixture("note").response as Record<string, unknown>).public_id, noteId);
  } finally {
    globalThis.fetch = realFetch;
  }
});

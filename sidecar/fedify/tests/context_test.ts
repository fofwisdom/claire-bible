// Thread fetch of the sidecar (contract 1.5, unit FP4-6): the context collection, the reply tree, the limits, the rules for an object in a collection, and the calls to Claire.
// All servers are in this process, as in the other test files: the test task has no network permission. The remote servers are a table of documents that the fetch of this file gives; another address gives an actor document.

import assert from "node:assert/strict";
import { MemoryKvStore } from "@fedify/fedify";
import { Announce, Collection, CollectionPage, Create, Note, type Object as ASObject, OrderedCollection, OrderedCollectionPage, Person, PUBLIC_COLLECTION } from "@fedify/fedify/vocab";
import { fetchThread, objectBatches, OBJECTS_BATCH, requestLimit, walkAncestors, walkPosts } from "../src/context.ts";
import { CONTENT_MAX_BYTES } from "../src/timeline.ts";
import { processOpinionTasks } from "../src/opinions.ts";
import { processFillTasks, readActorPosts } from "../src/fills.ts";
import { InternalApi, type OpinionObject, type TimelineObject } from "../src/internal_api.ts";
import { Sidecar } from "../src/sidecar.ts";
import { fakeClaire, fixture, KEY } from "./fixtures.ts";

const ORIGIN = "https://claire.example.com";
const PREFIX = "/internal/federation/v1";
const AS2 = "application/activity+json";
const DAN = "https://remote.example/users/dan";
const ERIN = "https://remote.example/users/erin";
const ROOT = "https://remote.example/notes/40";
const CONTEXT = "https://remote.example/contexts/40";

async function remoteActor(iri: string): Promise<unknown> {
  const name = iri.split("/").pop() ?? "";
  return await new Person({ id: new URL(iri), preferredUsername: name, name: name.charAt(0).toUpperCase() + name.slice(1), inbox: new URL(`${iri}/inbox`) }).toJsonLd();
}

function note(id: string, author: string, values: Record<string, unknown> = {}): Note {
  return new Note({ id: new URL(id), attribution: new URL(author), content: "<p>text</p>", to: PUBLIC_COLLECTION, ...values });
}

function setup() {
  const fake = fakeClaire();
  const api = new InternalApi({ key: KEY, transport: fake.transport, now: () => fake.now });
  const sidecar = new Sidecar({ api, kv: new MemoryKvStore(), now: () => fake.now });
  const documents = new Map<string, unknown>();
  const fetched: string[] = [];
  const realFetch = globalThis.fetch;
  globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = new Request(input, init).url.split("#")[0];
    fetched.push(url);
    if (url.endsWith("/missing")) return new Response("Not Found", { status: 404 });
    return new Response(JSON.stringify(documents.get(url) ?? await remoteActor(url)), { headers: { "content-type": AS2 } });
  };
  const add = async (object: ASObject, at?: string) => documents.set(at ?? object.id!.href, await object.toJsonLd());
  // A thread fetch with the signed loader of the sidecar, as a task does it.
  const fetchWith = async (maxItems: number, maxDepth = 5, blocked: string[] = []) => {
    const ctx = await sidecar.createContext();
    return await fetchThread(ROOT, { documentLoader: await ctx.getDocumentLoader({ identifier: "116412345678901234" }), contextLoader: ctx.contextLoader, origin: ORIGIN, isBlocked: (host) => Promise.resolve(blocked.includes(host)), maxItems, maxDepth });
  };
  const iris = (result: TimelineObject[] | string) => (result as TimelineObject[]).map((object) => object.object_iri);
  return { fake, sidecar, documents, fetched, add, fetchWith, iris, restore: () => (globalThis.fetch = realFetch) };
}

// The thread of the contract fixtures: the root of dan with a context collection that has the root and one public reply of erin.
async function fixtureThread(add: (object: ASObject, at?: string) => Promise<unknown>) {
  await add(note(ROOT, DAN, { contexts: [new URL(CONTEXT)] }));
  await add(note("https://remote.example/notes/41", ERIN, { content: "<p>A reply from Erin</p>", published: Temporal.Instant.fromEpochMilliseconds(1_800_000_395_000), contexts: [new URL(CONTEXT)], replyTarget: new URL(ROOT) }));
  await add(new OrderedCollection({ id: new URL(CONTEXT), items: [new URL(ROOT), new URL("https://remote.example/notes/41")] }));
}

Deno.test("a thread fetch task reads the context collection and gives the objects to Claire as the contract fixtures", async () => {
  const { fake, sidecar, add, restore } = setup();
  try {
    await fixtureThread(add);
    fake.overrides.set(`POST ${PREFIX}/client-tasks/4/ack`, { status: 200, response: { id: 4, status: "handed_off" } });
    assert.equal(await sidecar.processContextTasks(), 1);
    // The body of the request is the body of the fixture: the fake answers 404 for another body, and then there is no acknowledgement.
    assert.deepEqual(fake.calls.filter((call) => call.includes("/context-") || call.includes("/client-tasks")), [`GET ${fixture("context_tasks").request.path}`, `POST ${fixture("context_objects").request.path}`, `POST ${PREFIX}/client-tasks/4/ack`]);
    assert.deepEqual(fake.clientAcks, [{ id: 4, result: "handed_off", error_code: null, actor: null }]);
    assert.equal(sidecar.outboxCounters.handed_off, 1);
  } finally {
    restore();
  }
});

Deno.test("a start object that is not available rejects the task", async () => {
  const { fake, sidecar, documents, restore } = setup();
  try {
    documents.set(ROOT, await remoteActor(ROOT));
    fake.overrides.set(`POST ${PREFIX}/client-tasks/4/ack`, { status: 200, response: { id: 4, status: "rejected" } });
    assert.equal(await sidecar.processContextTasks(), 1);
    assert.deepEqual(fake.clientAcks, [{ id: 4, result: "rejected", error_code: "object_not_found", actor: null }]);
    assert.ok(!fake.calls.some((call) => call.includes("/context-objects")));
  } finally {
    restore();
  }
});

Deno.test("a paged context collection stops at the item limit, and the fetch makes no request to a blocked domain", async () => {
  const { add, fetchWith, fetched, iris, restore } = setup();
  try {
    await add(note(ROOT, DAN, { contexts: [new URL(CONTEXT)] }));
    const ids = (from: number, to: number) => Array.from({ length: to - from + 1 }, (_, i) => `https://remote.example/notes/${from + i}`);
    for (const id of ids(41, 46)) await add(note(id, ERIN, { replyTarget: new URL(ROOT) }));
    await add(note("https://blocked.example/notes/1", "https://blocked.example/users/x", { replyTarget: new URL(ROOT) }));
    await add(new OrderedCollection({ id: new URL(CONTEXT), first: new URL(`${CONTEXT}?page=1`) }));
    await add(new CollectionPage({ id: new URL(`${CONTEXT}?page=1`), partOf: new URL(CONTEXT), next: new URL(`${CONTEXT}?page=2`), items: [new URL(ROOT), new URL(`${ORIGIN}/ap/objects/816412345678901234`), new URL("https://blocked.example/notes/1"), ...ids(41, 43).map((id) => new URL(id))] }));
    await add(new CollectionPage({ id: new URL(`${CONTEXT}?page=2`), partOf: new URL(CONTEXT), items: ids(44, 46).map((id) => new URL(id)) }));

    assert.deepEqual(iris(await fetchWith(100, 5, ["blocked.example"])), ids(41, 46));
    // An object of this server in the collection is read as each other object (RD30: in the sidecar the read goes to the loopback); here it is not a post, so it is not in the result.
    assert.ok(!fetched.some((url) => url.includes("blocked.example")));

    // The limit counts the items of the walk: the object of this server takes one of the 4 places (here the fake server gives no post for it).
    assert.deepEqual(iris(await fetchWith(4, 5, ["blocked.example"])), ids(41, 43));
    assert.deepEqual(await fetchWith(0), []);
  } finally {
    restore();
  }
});

Deno.test("an object without a context collection gives the reply tree: the parents and the replies collections, within the depth", async () => {
  const { add, fetchWith, iris, restore } = setup();
  try {
    const replies = (id: string, items: string[]) => new Collection({ id: new URL(`${id}/replies`), items: items.map((item) => new URL(item)) });
    // The context of Mastodon before 4.5 is an address without a collection.
    await add(note("https://remote.example/notes/39", DAN));
    await add(note(ROOT, DAN, { contexts: [new URL("https://remote.example/contexts/missing")], replyTarget: new URL("https://remote.example/notes/39"), replies: replies(ROOT, ["https://remote.example/notes/41", "https://remote.example/notes/42"]) }));
    await add(note("https://remote.example/notes/41", ERIN, { replyTarget: new URL(ROOT), replies: replies("https://remote.example/notes/41", ["https://remote.example/notes/43"]) }));
    await add(note("https://remote.example/notes/42", ERIN, { replyTarget: new URL(ROOT) }));
    await add(note("https://remote.example/notes/43", DAN, { replyTarget: new URL("https://remote.example/notes/41") }));

    assert.deepEqual(iris(await fetchWith(100)).sort(), [39, 41, 42, 43].map((n) => `https://remote.example/notes/${n}`));
    assert.deepEqual(iris(await fetchWith(100, 1)).sort(), [39, 41, 42].map((n) => `https://remote.example/notes/${n}`));
    assert.deepEqual(await fetchWith(100, 0), []);
  } finally {
    restore();
  }
});

Deno.test("the context collection and the reply tree are merged (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.11 F)", async () => {
  const { add, fetchWith, iris, restore } = setup();
  try {
    // A context collection with one reply, and a reply tree with another one that the collection does not have: the fetch gives both.
    await add(note(ROOT, DAN, { contexts: [new URL(CONTEXT)], replies: new Collection({ id: new URL(`${ROOT}/replies`), items: [new URL("https://remote.example/notes/42")] }) }));
    await add(note("https://remote.example/notes/41", ERIN, { replyTarget: new URL(ROOT), contexts: [new URL(CONTEXT)] }));
    await add(note("https://remote.example/notes/42", ERIN, { replyTarget: new URL(ROOT) }));
    await add(new OrderedCollection({ id: new URL(CONTEXT), items: [new URL(ROOT), new URL("https://remote.example/notes/41")] }));
    assert.deepEqual(iris(await fetchWith(100)).sort(), [41, 42].map((n) => `https://remote.example/notes/${n}`));
  } finally {
    restore();
  }
});

Deno.test("the reply tree follows the first and next pages of a replies collection (R15: @fedify/backfill 2.4.6)", async () => {
  const { add, fetchWith, iris, restore } = setup();
  try {
    const replies = `${ROOT}/replies`;
    await add(note(ROOT, DAN, { replies: new Collection({ id: new URL(replies), first: new CollectionPage({ id: new URL(`${replies}?page=1`), partOf: new URL(replies), next: new URL(`${replies}?page=2`), items: [new URL("https://remote.example/notes/41")] }) }) }));
    await add(new CollectionPage({ id: new URL(`${replies}?page=2`), partOf: new URL(replies), items: [new URL("https://remote.example/notes/42")] }));
    await add(note("https://remote.example/notes/41", ERIN, { replyTarget: new URL(ROOT) }));
    await add(note("https://remote.example/notes/42", ERIN, { replyTarget: new URL(ROOT) }));
    assert.deepEqual(iris(await fetchWith(100)).sort(), ["https://remote.example/notes/41", "https://remote.example/notes/42"]);
  } finally {
    restore();
  }
});

Deno.test("the opinions of an own object start from the known replies, read the quote posts without a walk, keep them in the result, and report a start that is gone", async () => {
  const { fake, sidecar, add, fetched, restore } = setup();
  try {
    const own = `${ORIGIN}/ap/objects/816412345678901234`;
    // carol replied to the own object; erin replied to carol on another server; the reply of erin is in the replies collection of carol only.
    await add(note("https://remote.example/notes/50", DAN, { replyTarget: new URL(own), replies: new Collection({ id: new URL("https://remote.example/notes/50/replies"), items: [new URL("https://other.example/notes/51")] }) }));
    await add(note("https://other.example/notes/51", "https://other.example/users/erin", { replyTarget: new URL("https://remote.example/notes/50") }));
    // dan quoted the own object; the replies of the quote post are not opinions of the object, so the walk does not read them.
    await add(note("https://remote.example/notes/60", DAN, { replies: new Collection({ id: new URL("https://remote.example/notes/60/replies"), items: [new URL("https://other.example/notes/61")] }) }));
    await add(note("https://other.example/notes/61", "https://other.example/users/erin", { replyTarget: new URL("https://remote.example/notes/60") }));
    const ctx = await sidecar.createContext();
    const options = { documentLoader: await ctx.getDocumentLoader({ identifier: "server" }), contextLoader: ctx.contextLoader, origin: ORIGIN, isBlocked: () => Promise.resolve(false), maxItems: 100, maxDepth: 5 };
    const result = await walkPosts(["https://remote.example/notes/50", "https://remote.example/missing"], options, true, ["https://remote.example/notes/60"]);
    assert.ok(result !== "object_not_found");
    assert.deepEqual(result.objects.map((o) => o.object_iri).sort(), ["https://other.example/notes/51", "https://remote.example/notes/50", "https://remote.example/notes/60"]);
    assert.ok(!fetched.includes("https://other.example/notes/61") && !fetched.includes("https://remote.example/notes/60/replies"), fetched.join("\n"));
    assert.deepEqual(result.gone, ["https://remote.example/missing"]);
    // A start keeps its reply target although the walk cannot read it (the own object): Claire attaches the post to the object with it.
    const parents = Object.fromEntries(result.objects.map((o) => [o.object_iri, o.in_reply_to]));
    assert.deepEqual(parents, { "https://remote.example/notes/50": own, "https://other.example/notes/51": "https://remote.example/notes/50", "https://remote.example/notes/60": null });

    // The task: the lease of Claire, the walk, and one call with the posts, the gone start, and done.
    fake.overrides.set(`GET ${PREFIX}/opinion-tasks?limit=2`, { status: 200, response: { tasks: [{ id: 7, object_iri: own, own: true, start: ["https://remote.example/notes/50", "https://remote.example/missing"], quotes: ["https://remote.example/notes/60"], ancestor_start: null, max_items: 100, max_depth: 5, lease_until: fake.now + 300 }] } });
    const sent: unknown[] = [];
    const api = InternalApi.prototype;
    const original = api.opinionObjects;
    api.opinionObjects = function (taskId: number, objects: OpinionObject[], gone: string[], done: boolean) {
      sent.push({ taskId, roles: objects.map((o) => [o.object_iri, o.role]).sort((a, b) => a[0].localeCompare(b[0])), gone, done });
      return Promise.resolve({ decision: "accepted" as const, stored: objects.length });
    };
    try {
      assert.equal(await processOpinionTasks({ api: new InternalApi({ key: KEY, transport: fake.transport, now: () => fake.now }), ctx, origin: ORIGIN, isBlocked: () => Promise.resolve(false), counters: sidecar.outboxCounters }), 1);
    } finally {
      api.opinionObjects = original;
    }
    assert.deepEqual(sent, [{ taskId: 7, roles: [["https://other.example/notes/51", "opinion"], ["https://remote.example/notes/50", "opinion"], ["https://remote.example/notes/60", "opinion"]], gone: ["https://remote.example/missing"], done: true }]);
  } finally {
    restore();
  }
});

Deno.test("a fill reads the first page of the featured collection and of the outbox, and keeps the public posts of the actor (phase E10a)", async () => {
  const { fake, sidecar, add, fetched, restore } = setup();
  try {
    const outbox = `${DAN}/outbox`;
    const featured = `${DAN}/featured`;
    await add(new Person({ id: new URL(DAN), preferredUsername: "dan", name: "Dan", inbox: new URL(`${DAN}/inbox`), outbox: new URL(outbox), featured: new URL(featured) }));
    // A pinned post (embedded), a post in a Create of the outbox page, a boost of another post (skipped), a post that is not public, and a second page that the fill does not read.
    await add(new OrderedCollection({ id: new URL(featured), items: [note("https://remote.example/notes/60", DAN, { content: "<p>pinned</p>" })] }));
    await add(new OrderedCollection({ id: new URL(outbox), first: new URL(`${outbox}?page=1`) }));
    await add(new OrderedCollectionPage({ id: new URL(`${outbox}?page=1`), partOf: new URL(outbox), next: new URL(`${outbox}?page=2`), items: [
      new Create({ id: new URL("https://remote.example/activities/61"), actor: new URL(DAN), object: note("https://remote.example/notes/61", DAN) }),
      new Announce({ id: new URL("https://remote.example/activities/62"), actor: new URL(DAN), object: new URL("https://other.example/notes/9") }),
      new Create({ id: new URL("https://remote.example/activities/63"), actor: new URL(DAN), object: new Note({ id: new URL("https://remote.example/notes/63"), attribution: new URL(DAN), content: "<p>followers only</p>", to: new URL(`${DAN}/followers`) }) }),
    ] }));
    await add(new OrderedCollectionPage({ id: new URL(`${outbox}?page=2`), partOf: new URL(outbox), items: [
      new Create({ id: new URL("https://remote.example/activities/64"), actor: new URL(DAN), object: note("https://remote.example/notes/64", DAN) }),
    ] }));
    const ctx = await sidecar.createContext();
    const options = { documentLoader: await ctx.getDocumentLoader({ identifier: "116412345678901234" }), contextLoader: ctx.contextLoader, traverseCollection: ctx.traverseCollection.bind(ctx), origin: ORIGIN, isBlocked: () => Promise.resolve(false), maxItems: 20, deadline: Date.now() + 30000 };
    const objects = await readActorPosts(DAN, options);
    assert.deepEqual(objects.map((o) => o.object_iri), ["https://remote.example/notes/60", "https://remote.example/notes/61", "https://remote.example/notes/64"]);
    assert.ok(!fetched.includes("https://other.example/notes/9") && fetched.includes(`${outbox}?page=2`), fetched.join("\n"));

    // The task: the lease of Claire, the read with the key of the account, and one call with the posts and done.
    fake.overrides.set(`GET ${PREFIX}/fill-tasks?limit=2`, { status: 200, response: { tasks: [{ id: 3, actor_public_id: "116412345678901234", actor_iri: DAN, max_items: 20, lease_until: fake.now + 120 }] } });
    const sent: unknown[] = [];
    const api = InternalApi.prototype;
    const original = api.fillObjects;
    api.fillObjects = function (taskId: number, objects: TimelineObject[], done: boolean) {
      sent.push({ taskId, iris: objects.map((o) => o.object_iri), done });
      return Promise.resolve({ decision: "accepted" as const, stored: objects.length });
    };
    try {
      assert.equal(await processFillTasks({ api: new InternalApi({ key: KEY, transport: fake.transport, now: () => fake.now }), ctx, origin: ORIGIN, isBlocked: () => Promise.resolve(false), counters: sidecar.outboxCounters }), 1);
    } finally {
      api.fillObjects = original;
    }
    assert.deepEqual(sent, [{ taskId: 3, iris: ["https://remote.example/notes/60", "https://remote.example/notes/61", "https://remote.example/notes/64"], done: true }]);
  } finally {
    restore();
  }
});

Deno.test("the opinions of an object of another server start from the object at its origin (Section 5.11 C2)", async () => {
  const { fake, sidecar, add, restore } = setup();
  try {
    await fixtureThread(add);
    const ctx = await sidecar.createContext();
    fake.overrides.set(`GET ${PREFIX}/opinion-tasks?limit=2`, { status: 200, response: { tasks: [{ id: 8, object_iri: ROOT, own: false, start: [], quotes: [], ancestor_start: null, max_items: 100, max_depth: 5, lease_until: fake.now + 300 }] } });
    const sent: unknown[] = [];
    const api = InternalApi.prototype;
    const original = api.opinionObjects;
    api.opinionObjects = function (taskId: number, objects: OpinionObject[], gone: string[], done: boolean) {
      sent.push({ taskId, roles: objects.map((o) => [o.object_iri, o.role]), gone, done });
      return Promise.resolve({ decision: "accepted" as const, stored: objects.length });
    };
    try {
      assert.equal(await processOpinionTasks({ api: new InternalApi({ key: KEY, transport: fake.transport, now: () => fake.now }), ctx, origin: ORIGIN, isBlocked: () => Promise.resolve(false), counters: sidecar.outboxCounters }), 1);
    } finally {
      api.opinionObjects = original;
    }
    // The object itself is not an opinion of itself; its reply is.
    assert.deepEqual(sent, [{ taskId: 8, roles: [["https://remote.example/notes/41", "opinion"]], gone: [], done: true }]);
  } finally {
    restore();
  }
});

Deno.test("only a public post from its own server with an author on that server goes to Claire", async () => {
  const { add, documents, fetchWith, iris, restore } = setup();
  try {
    await add(note(ROOT, DAN, { contexts: [new URL(CONTEXT)] }));
    const real = note("https://other.example/notes/1", "https://other.example/users/zoe", { content: "<p>real text</p>", replyTarget: new URL(ROOT) });
    await add(real);
    await add(new Note({ id: new URL("https://remote.example/notes/51"), attribution: new URL(ERIN), content: "<p>private</p>", to: new URL(`${ERIN}/followers`), replyTarget: new URL(ROOT) }));
    await add(note("https://remote.example/notes/52", "https://other.example/users/zoe", { replyTarget: new URL(ROOT) }));
    await add(note("https://remote.example/notes/53", ERIN, { content: `<p>${"x".repeat(CONTENT_MAX_BYTES + 1024)}</p>`, replyTarget: new URL(ROOT) }));
    // The collection of remote.example has a changed copy of the object of other.example, and an object whose ID is on a server that gives another document.
    const forged = note("https://other.example/notes/1", "https://other.example/users/zoe", { content: "<p>forged text</p>", replyTarget: new URL(ROOT) });
    const absent = note("https://other.example/notes/missing", "https://other.example/users/zoe", { content: "<p>forged text</p>", replyTarget: new URL(ROOT) });
    await add(new OrderedCollection({ id: new URL(CONTEXT), items: [forged, absent, new URL("https://remote.example/notes/51"), new URL("https://remote.example/notes/52"), new URL("https://remote.example/notes/53")] }));

    const result = await fetchWith(100) as TimelineObject[];
    assert.deepEqual(iris(result), ["https://other.example/notes/1"]);
    assert.equal(result[0].content_html, "<p>real text</p>");
    assert.deepEqual(result[0].author, { iri: "https://other.example/users/zoe", name: "Zoe", handle: "@zoe@other.example", icon: null, url: null, type: "Person", locked: false, gateways: [] });
    assert.ok(documents.size > 0);
  } finally {
    restore();
  }
});

Deno.test("the request limit stops a fetch, and the objects go to Claire in parts", async () => {
  const { add, fetchWith, fetched, restore } = setup();
  try {
    await add(note(ROOT, DAN, { contexts: [new URL(CONTEXT)] }));
    const ids = Array.from({ length: 60 }, (_, i) => `https://remote.example/notes/${100 + i}`);
    for (const id of ids) await add(note(id, `https://remote.example/users/u${id.slice(-3)}`, { replyTarget: new URL(ROOT) }));
    await add(new OrderedCollection({ id: new URL(CONTEXT), items: ids.map((id) => new URL(id)) }));
    fetched.length = 0;
    const result = await fetchWith(2) as TimelineObject[];
    assert.equal(result.length, 2);
    // The requests of Fedify for JSON-LD contexts are not in the table of this file: each address here is a document of a remote server.
    assert.ok(fetched.length <= requestLimit(2), `${fetched.length} requests`);

    const many = Array.from({ length: OBJECTS_BATCH + 5 }, () => result[0]);
    assert.deepEqual(objectBatches(many).map((part) => part.length), [OBJECTS_BATCH, 5]);
    const large = { ...result[0], content_html: "x".repeat(60 * 1024) };
    assert.ok(objectBatches(Array.from({ length: 20 }, () => large)).every((part) => new TextEncoder().encode(JSON.stringify(part)).byteLength < 1024 * 1024));
    assert.deepEqual(objectBatches([]), []);
  } finally {
    restore();
  }
});

Deno.test("walkAncestors follows inReplyTo up to Math.min(16, maxDepth) and enforces public, origin, blocked, loop, request, and deadline limits", async () => {
  const { sidecar, add, documents, fetched, restore } = setup();
  try {
    const ctx = await sidecar.createContext();
    const documentLoader = await ctx.getDocumentLoader({ identifier: "server" });
    const opts = (overrides: Partial<Parameters<typeof walkAncestors>[1]> = {}) => ({
      documentLoader,
      contextLoader: ctx.contextLoader,
      origin: ORIGIN,
      isBlocked: (host: string) => Promise.resolve(host === "blocked.example"),
      maxItems: 100,
      maxDepth: 20,
      ...overrides,
    });

    // Build an 18-level chain; walkAncestors caps at 16 levels even when maxDepth is 20, and respects smaller maxDepth.
    for (let i = 1; i <= 18; i++) {
      await add(note(`https://remote.example/chain/${i}`, DAN, i > 1 ? { replyTarget: new URL(`https://remote.example/chain/${i - 1}`) } : {}));
    }
    const capped = await walkAncestors("https://remote.example/chain/18", opts({ maxDepth: 20 }));
    assert.equal(capped.length, 16);
    assert.equal(capped[0].object_iri, "https://remote.example/chain/18");
    assert.equal(capped[1].object_iri, "https://remote.example/chain/17");
    assert.equal(capped[15].object_iri, "https://remote.example/chain/3");
    const shallow = await walkAncestors("https://remote.example/chain/18", opts({ maxDepth: 2 }));
    assert.deepEqual(shallow.map((o) => o.object_iri), ["https://remote.example/chain/18", "https://remote.example/chain/17"]);
    assert.deepEqual(await walkAncestors("https://remote.example/chain/18", opts({ maxDepth: 0 })), []);

    // Stops at non-public parent.
    await add(new Note({ id: new URL("https://remote.example/priv/1"), attribution: new URL(DAN), content: "<p>followers only</p>", to: new URL(`${DAN}/followers`) }));
    await add(note("https://remote.example/priv/2", ERIN, { replyTarget: new URL("https://remote.example/priv/1") }));
    assert.deepEqual((await walkAncestors("https://remote.example/priv/2", opts())).map((o) => o.object_iri), ["https://remote.example/priv/2"]);

    // Stops at blocked domain without fetching it.
    await add(note("https://blocked.example/notes/1", "https://blocked.example/users/x"));
    await add(note("https://remote.example/blk/2", ERIN, { replyTarget: new URL("https://blocked.example/notes/1") }));
    fetched.length = 0;
    assert.deepEqual((await walkAncestors("https://remote.example/blk/2", opts())).map((o) => o.object_iri), ["https://remote.example/blk/2"]);
    assert.ok(!fetched.some((url) => url.includes("blocked.example")));

    // Stops at missing (404) parent.
    await add(note("https://remote.example/miss/2", ERIN, { replyTarget: new URL("https://remote.example/notes/missing") }));
    assert.deepEqual((await walkAncestors("https://remote.example/miss/2", opts())).map((o) => o.object_iri), ["https://remote.example/miss/2"]);

    // Stops on forged object ID and on author-origin mismatch.
    await add(note("https://other.example/notes/forged", "https://other.example/users/zoe"), "https://remote.example/forged/1");
    await add(note("https://remote.example/forged/2", ERIN, { replyTarget: new URL("https://remote.example/forged/1") }));
    assert.deepEqual((await walkAncestors("https://remote.example/forged/2", opts())).map((o) => o.object_iri), ["https://remote.example/forged/2"]);
    await add(note("https://remote.example/xorigin/1", "https://other.example/users/zoe"));
    await add(note("https://remote.example/xorigin/2", ERIN, { replyTarget: new URL("https://remote.example/xorigin/1") }));
    assert.deepEqual((await walkAncestors("https://remote.example/xorigin/2", opts())).map((o) => o.object_iri), ["https://remote.example/xorigin/2"]);

    // Prevents cycles (A -> B -> A) via visited set.
    await add(note("https://remote.example/loop/a", DAN, { replyTarget: new URL("https://remote.example/loop/b") }));
    await add(note("https://remote.example/loop/b", ERIN, { replyTarget: new URL("https://remote.example/loop/a") }));
    assert.deepEqual((await walkAncestors("https://remote.example/loop/a", opts())).map((o) => o.object_iri), ["https://remote.example/loop/a", "https://remote.example/loop/b"]);

    // Respects deadline and requestLimit.
    assert.deepEqual(await walkAncestors("https://remote.example/chain/18", opts({ deadline: Date.now() - 1 })), []);
    for (let i = 1; i <= 16; i++) {
      await add(note(`https://remote.example/req/${i}`, `https://remote.example/users/req${i}`, i > 1 ? { replyTarget: new URL(`https://remote.example/req/${i - 1}`) } : {}));
    }
    fetched.length = 0;
    const limited = await walkAncestors("https://remote.example/req/16", opts({ maxItems: 1, maxDepth: 16 }));
    assert.ok(limited.length < 16);
    assert.ok(fetched.length <= requestLimit(1), `${fetched.length} requests`);
    assert.ok(documents.size > 0);
  } finally {
    restore();
  }
});

Deno.test("runOpinionTask emits role opinion for walkPosts and non-duplicate role ancestor for own notes", async () => {
  const { fake, sidecar, add, restore } = setup();
  try {
    const ownNote = `${ORIGIN}/ap/objects/816412345678901240`;
    // Parent chain of the own note: ancestor1 -> ancestor2. Also add a reply to the own note that overlaps with ancestor1 to verify deduplication.
    await add(note("https://remote.example/anc/2", DAN));
    await add(note("https://remote.example/anc/1", ERIN, { replyTarget: new URL("https://remote.example/anc/2") }));
    await add(note("https://remote.example/rep/1", DAN, { replyTarget: new URL(ownNote), replies: new Collection({ id: new URL("https://remote.example/rep/1/replies"), items: [new URL("https://remote.example/anc/1")] }) }));
    const ctx = await sidecar.createContext();
    fake.overrides.set(`GET ${PREFIX}/opinion-tasks?limit=2`, {
      status: 200,
      response: {
        tasks: [
          { id: 9, object_iri: ownNote, own: true, start: ["https://remote.example/rep/1"], quotes: [], ancestor_start: "https://remote.example/anc/1", max_items: 100, max_depth: 16, lease_until: fake.now + 300 },
          { id: 10, object_iri: ROOT, own: false, start: [], quotes: [], ancestor_start: "https://remote.example/anc/1", max_items: 100, max_depth: 16, lease_until: fake.now + 300 },
        ],
      },
    });
    await add(note(ROOT, DAN));
    const sent: { taskId: number; objects: [string, string][]; gone: string[]; done: boolean }[] = [];
    const api = InternalApi.prototype;
    const original = api.opinionObjects;
    api.opinionObjects = function (taskId: number, objects: OpinionObject[], gone: string[], done: boolean) {
      sent.push({ taskId, objects: objects.map((o) => [o.object_iri, o.role]), gone, done });
      return Promise.resolve({ decision: "accepted" as const, stored: objects.length });
    };
    try {
      assert.equal(await processOpinionTasks({ api: new InternalApi({ key: KEY, transport: fake.transport, now: () => fake.now }), ctx, origin: ORIGIN, isBlocked: () => Promise.resolve(false), counters: sidecar.outboxCounters }), 2);
    } finally {
      api.opinionObjects = original;
    }
    // Task 9 (own: true): rep/1 and anc/1 are opinions (walked from rep/1); anc/2 is appended as ancestor without duplicating anc/1.
    // Task 10 (own: false): ignores ancestor_start even if non-null.
    assert.deepEqual(sent, [
      { taskId: 9, objects: [["https://remote.example/rep/1", "opinion"], ["https://remote.example/anc/1", "opinion"], ["https://remote.example/anc/2", "ancestor"]], gone: [], done: true },
      { taskId: 10, objects: [], gone: [], done: true },
    ]);
  } finally {
    restore();
  }
});

Deno.test("walkPosts verifies and traverses signed portable gateway Notes and /replies collections via backfill", async () => {
  const providerFake = fakeClaire();
  const providerSidecar = new Sidecar({ api: new InternalApi({ key: KEY, transport: providerFake.transport, now: () => providerFake.now }), kv: new MemoryKvStore(), now: () => providerFake.now });
  const seedId = "816412345678901240";
  const replyId = "816412345678901241";
  const did = "did:key:z6MkjiPhkzwUoc1hbLK8EsfUEX43FvYu5Uu58cnVvo5rqTLV";
  const seedUrl = `${ORIGIN}/.well-known/apgateway/${did}/ap/objects/${seedId}`;
  const replyUrl = `${ORIGIN}/.well-known/apgateway/${did}/ap/objects/${replyId}`;
  const noteRecord = fixture("note").response as Record<string, unknown>;
  providerFake.overrides.set(`GET ${PREFIX}/objects/${seedId}/collections/replies`, {
    status: 200,
    response: { items: [replyUrl], total: 1, prev_cursor: null, next_cursor: null },
  });
  providerFake.overrides.set(`GET ${PREFIX}/notes/${replyId}`, {
    status: 200,
    response: { ...noteRecord, public_id: replyId, content: "<p>Portable reply</p>", in_reply_to: seedUrl, portable_path: `/ap/objects/${replyId}`, url: `${ORIGIN}/silvercord/${replyId}` },
  });

  const consumerFake = fakeClaire();
  consumerFake.config = { canonical_origin: "https://consumer.example" };
  const consumerSidecar = new Sidecar({ api: new InternalApi({ key: KEY, transport: consumerFake.transport, now: () => consumerFake.now }), kv: new MemoryKvStore(), now: () => consumerFake.now });
  const realFetch = globalThis.fetch;
  globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const req = new Request(input, init);
    if (new URL(req.url).origin === ORIGIN) return await providerSidecar.handle(req);
    return new Response("Not Found", { status: 404 });
  };
  try {
    const repliesDoc = await (await providerSidecar.handle(new Request(`${seedUrl}/replies`, { headers: { accept: AS2 } }))).json() as Record<string, unknown>;
    assert.equal((repliesDoc.proof as Record<string, unknown>)?.cryptosuite, "eddsa-jcs-2022");
    const pageDoc = await (await providerSidecar.handle(new Request(`${seedUrl}/replies?cursor=0`, { headers: { accept: AS2 } }))).json() as Record<string, unknown>;
    assert.equal((pageDoc.proof as Record<string, unknown>)?.cryptosuite, "eddsa-jcs-2022");

    const ctx = await consumerSidecar.createContext();
    const posts = await walkPosts([seedUrl], {
      documentLoader: await ctx.getDocumentLoader({ identifier: "server" }),
      contextLoader: ctx.contextLoader,
      verifyPortableObject: ctx.verifyPortableObject?.bind(ctx),
      origin: "https://consumer.example",
      isBlocked: () => Promise.resolve(false),
      maxItems: 100,
      maxDepth: 5,
    }, true);
    assert.notEqual(posts, "object_not_found");
    assert.deepEqual((posts as { objects: TimelineObject[] }).objects.map((p) => p.object_iri), [seedUrl, replyUrl]);
  } finally {
    globalThis.fetch = realFetch;
  }
});

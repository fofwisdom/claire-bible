// Publishing in the sidecar (unit FP3-3): handoff of outbox tasks as Create, Update, and Delete of an Article, delivery to followers, the object path, and the outbox collection.
// All servers are in this process. The remote server is a key-less capture of outbound requests: the followers come from Claire, so no remote document is fetched.

import assert from "node:assert/strict";
import { getDocumentLoader, MemoryKvStore, verifyRequest } from "@fedify/fedify";
import { CONTRACT_VERSION, ContractError, InternalApi } from "../src/internal_api.ts";
import { Sidecar } from "../src/sidecar.ts";
import { fakeClaire, fixture, KEY } from "./fixtures.ts";

const ORIGIN = "https://claire.example.com";
const ALICE = "116412345678901234";
const ALICE_DID = "did:key:z6MkjiPhkzwUoc1hbLK8EsfUEX43FvYu5Uu58cnVvo5rqTLV";
const ALICE_URL = `${ORIGIN}/.well-known/apgateway/${ALICE_DID}/ap/actors/${ALICE}`;
const OBJECT = "816412345678901234";
const OBJECT_URL = `${ORIGIN}/.well-known/apgateway/${ALICE_DID}/ap/objects/${OBJECT}`;
const GONE = "816412345678901239";
const GONE_URL = `${ORIGIN}/ap/objects/${GONE}`;
const GONE_COMPAT_URL = `${ORIGIN}/.well-known/apgateway/${ALICE_DID}/ap/objects/${GONE}`;
const PREFIX = "/internal/federation/v1";
const AS2 = "application/activity+json";
const PUBLIC = "https://www.w3.org/ns/activitystreams#Public";

interface Delivery {
  url: string;
  request: Request;
  body: Record<string, unknown>;
}

function task(id: number, kind: string, objectId: string | null = OBJECT) {
  return { id, kind, actor_public_id: ALICE, object_public_id: objectId, created_at: 1800000310.0, lease_until: 1800000700.0 };
}

function setup() {
  const fake = fakeClaire();
  const api = new InternalApi({ key: KEY, transport: fake.transport, now: () => fake.now });
  const sidecar = new Sidecar({ api, kv: new MemoryKvStore(), now: () => fake.now });
  const deliveries: Delivery[] = [];
  const realFetch = globalThis.fetch;
  globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const request = new Request(input, init);
    assert.equal(request.method, "POST", `unexpected outbound ${request.method} ${request.url}`);
    deliveries.push({ url: request.url, request: request.clone(), body: JSON.parse(await request.text()) });
    return new Response(null, { status: 202 });
  };
  // The followers of the fixtures as one page: u3 and u1 have the shared inbox of remote.example, u2 has a personal inbox only.
  const followers = [...(fixture("followers").response.items as unknown[]), ...(fixture("followers_next").response.items as unknown[])];
  const setFollowers = (items: unknown[]) => fake.overrides.set(`GET ${PREFIX}/actors/${ALICE}/followers?limit=80`, { status: 200, response: { public_id: ALICE, total: items.length, items, next_max_id: null } });
  const setTasks = (tasks: unknown[]) => fake.overrides.set(`GET ${PREFIX}/outbox-tasks?limit=10`, { status: 200, response: { tasks } });
  const setAck = (id: number, status: string) => fake.overrides.set(`POST ${PREFIX}/outbox-tasks/${id}/ack`, { status: 200, response: { id, status } });
  setFollowers(followers);
  const get = (url: string, accept = AS2) => sidecar.handle(new Request(url, { headers: { accept } }));
  const sorted = () => [...deliveries].sort((a, b) => a.url.localeCompare(b.url));
  return { fake, sidecar, deliveries, sorted, setFollowers, setTasks, setAck, get, restore: () => (globalThis.fetch = realFetch) };
}

Deno.test("a create task and a delete task become signed activities for the inboxes of the followers", async () => {
  const { fake, sidecar, deliveries, sorted, setAck, get, restore } = setup();
  try {
    // The tasks of the contract fixture: Create of the object fixture, and Delete of the deleted object.
    setAck(2, "handed_off");
    assert.equal(await sidecar.processOutboxTasks(), 2);
    assert.deepEqual(fake.acks, ["1 handed_off null", "2 handed_off null"]);
    assert.deepEqual(sidecar.outboxCounters, { handed_off: 2, rejected: 0, failed: 0 });

    // The shared inbox gets one delivery for the two followers that have it. The follower without a shared inbox gets a delivery to its inbox.
    assert.equal(deliveries.length, 4);
    const creates = sorted().filter((d) => d.body.type === "Create");
    assert.deepEqual(creates.map((d) => d.url), ["https://remote.example/inbox", "https://remote.example/users/u2/inbox"]);
    const create = creates[0].body;
    assert.equal(create.id, `${OBJECT_URL}#create`);
    assert.equal(create.actor, ALICE_URL);
    assert.equal(create.to, PUBLIC);
    assert.equal(create.cc, `${ALICE_URL}/followers`);
    const record = fixture("object").response;
    const createObject = { ...(create.object as Record<string, unknown>) };
    assert.ok("proof" in createObject);
    delete createObject["@context"];
    delete createObject.proof;
    assert.deepEqual(createObject, {
      id: OBJECT_URL,
      type: "Article",
      attributedTo: ALICE_URL,
      name: record.name,
      content: record.content,
      url: record.url,
      published: "2027-01-15T08:05:10Z",
      updated: "2027-01-15T08:05:20Z",
      to: PUBLIC,
      cc: `${ALICE_URL}/followers`,
      // A published document is always quotable (contract 1.18).
      interactionPolicy: { canQuote: { automaticApproval: "as:Public" } },
      // The collections of the object (contract 1.30).
      replies: `${OBJECT_URL}/replies`,
      likes: `${OBJECT_URL}/likes`,
      shares: `${OBJECT_URL}/shares`,
    });
    assert.ok(!("attachment" in (create.object as object)));
    assert.ok(!("nameMap" in (create.object as object)) && !("summaryMap" in (create.object as object)) && !("contentMap" in (create.object as object)));

    // Outbound follower deliveries include FEP-8fcf Collection-Synchronization header.
    for (const delivery of deliveries) {
      assert.ok(delivery.request.headers.has("collection-synchronization"), `missing Collection-Synchronization on ${delivery.url}`);
    }

    const deletes = sorted().filter((d) => d.body.type === "Delete");
    assert.equal(deletes.length, 2);
    assert.equal(deletes[0].body.id, `${GONE_COMPAT_URL}#delete`);
    assert.equal(deletes[0].body.actor, ALICE_URL);
    const delObj = deletes[0].body.object as Record<string, unknown>;
    assert.deepEqual({ id: delObj.id, type: delObj.type, formerType: delObj.formerType }, { id: GONE_COMPAT_URL, type: "Tombstone", formerType: "as:Article" });
    // A Delete needs no read of the object.
    assert.ok(!fake.calls.includes(`GET ${PREFIX}/objects/${GONE}`));

    // The remote server verifies each delivery with the public key in the actor document of the sidecar.
    const standard = getDocumentLoader();
    const remoteLoader = async (url: string) => {
      if (!url.startsWith(`${ORIGIN}/`)) return await standard(url);
      return { contextUrl: null, documentUrl: url, document: await (await get(url)).json() };
    };
    for (const delivery of deliveries) {
      const key = await verifyRequest(delivery.request, { documentLoader: remoteLoader, contextLoader: remoteLoader });
      assert.equal(key?.ownerId?.href, ALICE_URL, delivery.url);
      assert.ok(!JSON.stringify(delivery.body).includes('"d"'));
    }
  } finally {
    restore();
  }
});

Deno.test("a second handoff of the same task makes the same activity and the same object", async () => {
  const { fake, sidecar, deliveries, setTasks, setFollowers, restore } = setup();
  try {
    setFollowers([(fixture("followers").response.items as unknown[])[1]]);
    setTasks([task(1, "create")]);
    // Claire gives the task again: for example, the acknowledgement was lost and the lease ended.
    await sidecar.processOutboxTasks();
    await sidecar.processOutboxTasks();
    assert.deepEqual(fake.acks, ["1 handed_off null", "1 handed_off null"]);
    assert.equal(deliveries.length, 2);
    // The signatures and proofs have the time of the handoff. All other fields are equal.
    const unsigned = (body: Record<string, unknown>) => ({ ...body, proof: null, signature: null, object: typeof body.object === "object" && body.object !== null ? { ...(body.object as Record<string, unknown>), proof: null } : body.object });
    assert.deepEqual(unsigned(deliveries[0].body), unsigned(deliveries[1].body));
    assert.equal(deliveries[0].body.id, `${OBJECT_URL}#create`);
    assert.equal((deliveries[0].body.object as Record<string, unknown>).id, OBJECT_URL);
  } finally {
    restore();
  }
});

Deno.test("an update task becomes an Update whose ID has the time of the change", async () => {
  const { fake, sidecar, deliveries, setTasks, setFollowers, setAck, restore } = setup();
  try {
    setFollowers([(fixture("followers").response.items as unknown[])[1]]);
    setTasks([task(7, "update")]);
    setAck(7, "handed_off");
    await sidecar.processOutboxTasks();
    await sidecar.processOutboxTasks();
    // A later change of the document is a different activity.
    fake.overrides.set(`GET ${PREFIX}/objects/${OBJECT}`, { status: 200, response: { ...fixture("object").response, name: "New Title", updated_at: 1800000999.5 } });
    await sidecar.processOutboxTasks();
    assert.deepEqual(deliveries.map((d) => `${d.body.type} ${d.body.id}`), [`Update ${OBJECT_URL}#updates/1800000320000`, `Update ${OBJECT_URL}#updates/1800000320000`, `Update ${OBJECT_URL}#updates/1800000999500`]);
    const article = deliveries[2].body.object as Record<string, unknown>;
    assert.deepEqual([article.id, article.type, article.name, article.published], [OBJECT_URL, "Article", "New Title", "2027-01-15T08:05:10Z"]);
  } finally {
    restore();
  }
});

Deno.test("the summary of the object record becomes the summary of the Article, and a null summary gives no summary (contract 1.25)", async () => {
  const { fake, sidecar, deliveries, setTasks, setFollowers, setAck, get, restore } = setup();
  try {
    setFollowers([(fixture("followers").response.items as unknown[])[1]]);
    setTasks([task(7, "update")]);
    setAck(7, "handed_off");
    const summary = "<p>Skill &lt;demand&gt; &amp; supply<br>second line</p><p>Next paragraph.</p>";
    fake.overrides.set(`GET ${PREFIX}/objects/${OBJECT}`, { status: 200, response: { ...fixture("object").response, name: "Rendition Title", summary } });
    await sidecar.processOutboxTasks();
    const article = deliveries[0].body.object as Record<string, unknown>;
    assert.deepEqual([article.name, article.summary], ["Rendition Title", summary]);
    // The object path gives the same summary.
    const served = await (await get(OBJECT_URL)).json();
    assert.equal(served.summary, summary);
    fake.overrides.set(`GET ${PREFIX}/objects/${OBJECT}`, { status: 200, response: { ...fixture("object").response } });
    assert.ok(!("summary" in (await (await get(OBJECT_URL)).json())));
  } finally {
    restore();
  }
});

Deno.test("a task whose object is not available is rejected and sends nothing", async () => {
  const { fake, sidecar, deliveries, setTasks, setAck, restore } = setup();
  try {
    // 2: the object was deleted after the task was made (the contract fixture). 3: Claire does not show the object, for example the theme is private now. 4: the object is of a different actor.
    setTasks([task(2, "create", GONE), task(3, "update", "816412345678901230"), task(4, "create", "816412345678901231")]);
    setAck(3, "rejected");
    setAck(4, "rejected");
    fake.overrides.set(`GET ${PREFIX}/objects/816412345678901231`, { status: 200, response: { ...fixture("object").response, public_id: "816412345678901231", actor_public_id: "316412345678901234" } });
    assert.equal(await sidecar.processOutboxTasks(), 3);
    assert.deepEqual(fake.acks, ["2 rejected object_gone", "3 rejected object_not_found", "4 rejected actor_mismatch"]);
    assert.deepEqual(deliveries, []);
    assert.deepEqual(sidecar.outboxCounters, { handed_off: 0, rejected: 3, failed: 0 });
  } finally {
    restore();
  }
});

Deno.test("an error in one task gives no acknowledgement and does not stop the other tasks", async () => {
  const { fake, sidecar, deliveries, setTasks, setFollowers, setAck, restore } = setup();
  try {
    setFollowers([(fixture("followers").response.items as unknown[])[1]]);
    // 5: Claire gives an error for the object. 1: a good task.
    setTasks([task(5, "update", "816412345678901232"), task(1, "create")]);
    fake.overrides.set(`GET ${PREFIX}/objects/816412345678901232`, { status: 500, response: { error: "internal_error" } });
    setAck(5, "handed_off");
    assert.equal(await sidecar.processOutboxTasks(), 2);
    assert.deepEqual(fake.acks, ["1 handed_off null"]);
    assert.deepEqual(deliveries.map((d) => d.body.id), [`${OBJECT_URL}#create`]);
    assert.deepEqual(sidecar.outboxCounters, { handed_off: 1, rejected: 0, failed: 1 });

    // The followers are not available: the task stays with Claire.
    fake.overrides.set(`GET ${PREFIX}/actors/${ALICE}/followers?limit=80`, { status: 500, response: { error: "internal_error" } });
    setTasks([task(1, "create")]);
    await sidecar.processOutboxTasks();
    assert.deepEqual(fake.acks, ["1 handed_off null"]);
    assert.equal(deliveries.length, 1);
    assert.equal(sidecar.outboxCounters.failed, 2);
  } finally {
    restore();
  }
});

Deno.test("a follower on a blocked domain gets no delivery, and an actor without followers is handed off", async () => {
  const { fake, sidecar, deliveries, setTasks, setFollowers, restore } = setup();
  try {
    const follower = (host: string, name: string, shared: string | null = null) => ({ id: "716412345678901200", actor_iri: `https://${host}/users/${name}`, inbox_iri: `https://${host}/users/${name}/inbox`, shared_inbox_iri: shared });
    // The server-rules fixture has the suspended domain blocked.example. A block applies to a subdomain and to the host of an inbox.
    setFollowers([follower("blocked.example", "a"), follower("sub.blocked.example", "b"), follower("ok.example", "c", "https://blocked.example/inbox"), follower("notblocked.example", "d")]);
    setTasks([task(1, "create")]);
    await sidecar.processOutboxTasks();
    assert.deepEqual(deliveries.map((d) => d.url), ["https://notblocked.example/users/d/inbox"]);

    setFollowers([]);
    await sidecar.processOutboxTasks();
    assert.equal(deliveries.length, 1);
    assert.deepEqual(fake.acks, ["1 handed_off null", "1 handed_off null"]);
  } finally {
    restore();
  }
});

Deno.test("the object path gives the Article, 410 with a Tombstone for a deleted object, and 404 for all other IDs", async () => {
  const { fake, sidecar, get, restore } = setup();
  try {
    const response = await get(OBJECT_URL);
    assert.equal(response.status, 200);
    assert.match(response.headers.get("content-type") ?? "", /^application\/(?:activity|ld)\+json/);
    const article = await response.json();
    const record = fixture("object").response;
    assert.deepEqual([article.id, article.type, article.attributedTo, article.name, article.content, article.url], [OBJECT_URL, "Article", ALICE_URL, record.name, record.content, record.url]);
    assert.deepEqual([article.published, article.updated, article.to, article.cc], ["2027-01-15T08:05:10Z", "2027-01-15T08:05:20Z", "as:Public", `${ALICE_URL}/followers`]);

    const gone = await get(GONE_URL);
    assert.equal(gone.status, 410);
    assert.equal(gone.headers.get("content-type"), AS2);
    const goneBody = await gone.json();
    assert.ok(Array.isArray(goneBody["@context"]) ? goneBody["@context"].includes("https://www.w3.org/ns/activitystreams") : goneBody["@context"] === "https://www.w3.org/ns/activitystreams");
    assert.deepEqual({ id: goneBody.id, type: goneBody.type, formerType: goneBody.formerType, deleted: goneBody.deleted }, { id: GONE_URL, type: "Tombstone", formerType: "as:Article", deleted: "2027-01-15T08:05:30Z" });

    // The object-not-found fixture, and an object that Claire does not show.
    const missing = await get(`${ORIGIN}/ap/objects/816412345678901230`);
    assert.equal(missing.status, 404);
    assert.equal(await missing.text(), "Not Found");
    // A page request gets no activity document, and the object path accepts GET and HEAD only.
    // A browser at the object ID goes to the permalink of the document with 303 (PERMALINK_UNIFICATION_DESIGN.md U11).
    const browser = await get(OBJECT_URL, "text/html");
    assert.deepEqual([browser.status, browser.headers.get("location")], [303, "https://claire.example.com/silvercord/sharetkn23456abc"]);
    assert.equal((await sidecar.handle(new Request(OBJECT_URL, { method: "DELETE" }))).status, 405);
    // A read of a deleted object leaves no state: the next read of a different answer is correct.
    fake.overrides.set(`GET ${PREFIX}/objects/${GONE}`, { status: 404, response: { error: "not_found" } });
    assert.equal((await get(GONE_URL)).status, 404);
  } finally {
    restore();
  }
});

Deno.test("an own object has replies, likes, and shares served via Fedify OrderedCollection dispatchers (contract 1.30)", async () => {
  const { sidecar, get, restore } = setup();
  try {
    const article = await (await get(OBJECT_URL)).json();
    assert.equal(article.replies, `${OBJECT_URL}/replies`);
    assert.deepEqual([article.likes, article.shares], [{ id: `${OBJECT_URL}/likes`, type: "OrderedCollection", totalItems: 0 }, { id: `${OBJECT_URL}/shares`, type: "OrderedCollection", totalItems: 0 }]);

    const repliesRootResp = await get(`${OBJECT_URL}/replies`);
    assert.equal(repliesRootResp.status, 200);
    assert.match(repliesRootResp.headers.get("content-type") ?? "", /^application\/(?:activity|ld)\+json/);
    const repliesRoot = await repliesRootResp.json();
    assert.deepEqual([repliesRoot.type, repliesRoot.totalItems, repliesRoot.first], ["OrderedCollection", 3, `${OBJECT_URL}/replies?cursor=0`]);

    const firstResp = await get(repliesRoot.first);
    assert.equal(firstResp.status, 200);
    const first = await firstResp.json();
    assert.equal(first.partOf, `${OBJECT_URL}/replies`);
    assert.deepEqual(first.orderedItems, [
      "https://claire.example.com/ap/objects/816412345678901250",
      "https://claire.example.com/ap/objects/816412345678901251",
      "https://remote.example/users/carol/notes/9",
    ]);
    assert.equal(first.next, undefined);

    const secondResp = await get(`${OBJECT_URL}/replies?cursor=1`);
    assert.equal(secondResp.status, 200);
    const second = await secondResp.json();
    assert.deepEqual(second.orderedItems, ["https://claire.example.com/ap/objects/816412345678901251", "https://remote.example/users/carol/notes/9"]);
    assert.equal(second.prev, `${OBJECT_URL}/replies?cursor=0`);
    assert.equal(second.next, undefined);

    const likesResp = await get(`${OBJECT_URL}/likes`);
    assert.equal(likesResp.status, 200);
    const likes = await likesResp.json();
    assert.deepEqual([likes.type, likes.totalItems], ["OrderedCollection", 2]);

    // An object that is not public now has no collection, a query key that is not of a page has no answer, and the path accepts GET and HEAD only.
    assert.equal((await get(`${GONE_URL}/replies`)).status, 404);
    assert.equal((await get(`${OBJECT_URL}/replies?cursor=bad`)).status, 404);
    assert.equal((await get(`${OBJECT_URL}/followers`)).status, 404);
    assert.equal((await sidecar.handle(new Request(`${OBJECT_URL}/replies`, { method: "POST" }))).status, 405);
    const head = await sidecar.handle(new Request(`${OBJECT_URL}/likes`, { method: "HEAD", headers: { accept: AS2 } }));
    assert.deepEqual([head.status, await head.text()], [200, ""]);
  } finally {
    restore();
  }
});

Deno.test("the outbox collection has one Create for each public object, in pages", async () => {
  const { fake, sidecar, get, restore } = setup();
  try {
    const item = (id: string, at: number) => ({ id, published_at: at, updated_at: at });
    const outbox = `${PREFIX}/actors/${ALICE}/outbox`;
    fake.overrides.set(`GET ${outbox}?limit=20`, { status: 200, response: { public_id: ALICE, total: 2, items: [item("816412345678901235", 1800000340.0)], next_max_id: "816412345678901235" } });
    fake.overrides.set(`GET ${outbox}?limit=20&max_id=816412345678901235`, { status: 200, response: { public_id: ALICE, total: 2, items: [item(OBJECT, 1800000310.0)], next_max_id: null } });

    const root = await (await get(`${ALICE_URL}/outbox`)).json();
    assert.deepEqual([root.id, root.type, root.totalItems], [`${ALICE_URL}/outbox`, "OrderedCollection", 2]);
    assert.equal(root.orderedItems, undefined);
    const first = await (await get(root.first)).json();
    assert.equal(first.type, "OrderedCollectionPage");
    const item1Url = `${ORIGIN}/.well-known/apgateway/${ALICE_DID}/ap/objects/816412345678901235`;
    assert.deepEqual(first.orderedItems.map((i: Record<string, unknown>) => ({ ...i, "@context": undefined, proof: undefined })), [{ "@context": undefined, proof: undefined, id: `${item1Url}#create`, type: "Create", actor: ALICE_URL, object: item1Url, published: "2027-01-15T08:05:40Z", to: PUBLIC, cc: `${ALICE_URL}/followers` }]);
    const second = await (await get(first.next)).json();
    assert.deepEqual(second.orderedItems.map((i: { object: string }) => i.object), [OBJECT_URL]);
    assert.equal(second.next, undefined);

    // An account that is not an actor, the server actor, and a cursor that is not an ID have no collection.
    for (const url of [`${ORIGIN}/ap/actors/316412345678901234/outbox`, `${ORIGIN}/ap/actors/server/outbox`, `${ALICE_URL}/outbox?cursor=x`]) {
      assert.equal((await get(url)).status, 404, url);
    }
    // The outbox accepts no activity from a client.
    assert.equal((await sidecar.handle(new Request(`${ALICE_URL}/outbox`, { method: "POST", body: "{}" }))).status, 405);
  } finally {
    restore();
  }
});

Deno.test("an update_actor task becomes Update(Person) with the actor document", async () => {
  const { fake, sidecar, deliveries, setTasks, setFollowers, setAck, get, restore } = setup();
  try {
    setFollowers([(fixture("followers").response.items as unknown[])[1]]);
    setTasks([task(8, "update_actor", null)]);
    setAck(8, "handed_off");
    await sidecar.processOutboxTasks();
    await sidecar.processOutboxTasks();
    assert.deepEqual(fake.acks, ["8 handed_off null", "8 handed_off null"]);
    const record = fixture("actor").response as { updated_at: number; display_name: string };
    const [update, again] = deliveries.map((d) => d.body);
    assert.deepEqual([update.type, update.id, update.actor, update.to, update.cc], ["Update", `${ALICE_URL}#updates/${Math.round(record.updated_at * 1000)}`, ALICE_URL, PUBLIC, `${ALICE_URL}/followers`]);
    assert.equal(again.id, update.id);
    // The object is the actor document that the actor path gives.
    const person = update.object as Record<string, unknown>;
    const document = await (await get(ALICE_URL)).json();
    for (const field of ["id", "type", "preferredUsername", "name", "url", "inbox", "outbox", "followers", "published"]) assert.deepEqual(person[field], document[field], field);
    assert.equal(person.name, record.display_name);
    assert.equal((person.publicKey as Record<string, unknown>).publicKeyPem, document.publicKey.publicKeyPem);
    assert.ok(!JSON.stringify(update).includes('"d"'));

    // An account that is not an actor sends nothing: the task is rejected.
    setTasks([{ ...task(9, "update_actor", null), actor_public_id: "316412345678901234" }]);
    setAck(9, "rejected");
    await sidecar.processOutboxTasks();
    assert.equal(fake.acks[2], "9 rejected not_an_actor");
    assert.equal(deliveries.length, 2);
  } finally {
    restore();
  }
});

Deno.test("a delete_actor task becomes Delete(Person), signed with the keys that Claire gives for the purged actor", async () => {
  const { fake, sidecar, deliveries, setTasks, setFollowers, setAck, get, restore } = setup();
  try {
    // The purged actor of the actor-gone fixture. Claire gives its keys and its followers while the task waits.
    const purged = "916412345678901234";
    const purgedUrl = `${ORIGIN}/ap/actors/${purged}`;
    const follower = (fixture("followers").response.items as unknown[])[1];
    fake.overrides.set(`GET ${PREFIX}/actors/${purged}/keys`, { status: 200, response: { ...fixture("actor_keys").response, public_id: purged } });
    fake.overrides.set(`GET ${PREFIX}/actors/${purged}/followers?limit=80`, { status: 200, response: { public_id: purged, total: 1, items: [follower], next_max_id: null } });
    setFollowers([]);
    setTasks([{ ...task(10, "delete_actor", null), actor_public_id: purged }]);
    setAck(10, "handed_off");
    await sidecar.processOutboxTasks();
    assert.deepEqual(fake.acks, ["10 handed_off null"]);
    assert.equal(deliveries.length, 1);
    const body = deliveries[0].body;
    assert.deepEqual([body.type, body.id, body.actor, body.object, body.to], ["Delete", `${purgedUrl}#delete`, purgedUrl, purgedUrl, PUBLIC]);
    assert.equal(deliveries[0].url, "https://remote.example/users/u2/inbox");
    const signatureHeaders = `${deliveries[0].request.headers.get("signature")} ${deliveries[0].request.headers.get("signature-input")}`;
    assert.ok(signatureHeaders.includes(`keyid="${purgedUrl}#main-key"`) || signatureHeaders.includes(`keyId="${purgedUrl}#main-key"`), signatureHeaders);

    // The actor path of the purged actor: 410 with a Tombstone.
    const gone = await get(purgedUrl);
    assert.equal(gone.status, 410);
    const purgedBody = await gone.json();
    assert.ok(Array.isArray(purgedBody["@context"]) ? purgedBody["@context"].includes("https://www.w3.org/ns/activitystreams") : purgedBody["@context"] === "https://www.w3.org/ns/activitystreams");
    assert.deepEqual({ id: purgedBody.id, type: purgedBody.type, formerType: purgedBody.formerType, deleted: purgedBody.deleted }, { id: purgedUrl, type: "Tombstone", formerType: "as:Person", deleted: "2027-01-15T08:05:50Z" });
    assert.equal((await get(`${ORIGIN}/ap/actors/316412345678901234`)).status, 404);

    // After the acknowledgement Claire gives no key. A task that comes again is rejected, and nothing is sent.
    fake.overrides.delete(`GET ${PREFIX}/actors/${purged}/keys`);
    setAck(10, "rejected");
    await sidecar.processOutboxTasks();
    assert.equal(fake.acks[1], "10 rejected no_actor_key");
    assert.equal(deliveries.length, 1);
  } finally {
    restore();
  }
});

Deno.test("outbox pagination keeps https links when requests arrive over http behind a TLS proxy", async () => {
  const { fake, sidecar, restore } = setup();
  try {
    const outbox = `${PREFIX}/actors/${ALICE}/outbox`;
    const item = (id: string, at: number) => ({ id, published_at: at, updated_at: at });
    fake.overrides.set(`GET ${outbox}?limit=20`, { status: 200, response: { public_id: ALICE, total: 1, items: [item(OBJECT, 1800000310.0)], next_max_id: null } });

    const rootResp = await sidecar.handle(new Request(`http://claire.example.com/ap/actors/${ALICE}/outbox`, { headers: { accept: AS2 } }));
    assert.equal(rootResp.status, 200);
    const root = await rootResp.json();
    assert.match(root.first, /^https:\/\/claire\.example\.com\/ap\/actors\/116412345678901234\/outbox\?cursor=/);

    const pageResp = await sidecar.handle(new Request(`http://claire.example.com/ap/actors/${ALICE}/outbox?cursor=`, { headers: { accept: AS2 } }));
    assert.equal(pageResp.status, 200);
    const page = await pageResp.json();
    assert.equal(page.partOf, `${ORIGIN}/ap/actors/${ALICE}/outbox`);
  } finally {
    restore();
  }
});

Deno.test("outbox root deduplicates internal calls and exposes last cursor when total exceeds page size", async () => {
  const { fake, get, restore } = setup();
  try {
    const item = (id: string, at: number) => ({ id, published_at: at, updated_at: at });
    const outbox = `${PREFIX}/actors/${ALICE}/outbox`;
    fake.overrides.set(`GET ${outbox}?limit=1`, { status: 200, response: { public_id: ALICE, total: 25, items: [item("816412345678901299", 1800000350.0)], next_max_id: "816412345678901299" } });
    fake.overrides.set(`GET ${outbox}?limit=1&min_id=1`, { status: 200, response: { public_id: ALICE, total: 25, items: [item(OBJECT, 1800000310.0)], next_max_id: null } });

    fake.calls.length = 0;
    const rootResp = await get(`${ALICE_URL}/outbox`);
    assert.equal(rootResp.status, 200);
    const root = await rootResp.json();
    assert.equal(root.first, `${ALICE_URL}/outbox?cursor=`);
    assert.equal(root.last, `${ALICE_URL}/outbox?cursor=816412345678901235`);
    const metaCalls = fake.calls.filter((call) => call === `GET ${outbox}?limit=1`);
    assert.equal(metaCalls.length, 1);
  } finally {
    restore();
  }
});

Deno.test("an Article sets nameMap, summaryMap, and contentMap when present, omits them when null, and emits no Hashtag tags (FD8)", async () => {
  const { fake, sidecar, deliveries, setTasks, setFollowers, setAck, get, restore } = setup();
  try {
    setFollowers([(fixture("followers").response.items as unknown[])[1]]);
    setTasks([task(7, "update")]);
    setAck(7, "handed_off");
    const summary = "<p>English abstract</p>";
    const base = fixture("object").response;
    fake.overrides.set(`GET ${PREFIX}/objects/${OBJECT}`, { status: 200, response: { ...base, name: "한국어 제목", name_language: "ko", summary, content: "<p>English body</p>", content_language: "en" } });
    await sidecar.processOutboxTasks();
    const delivered = deliveries[0].body.object as Record<string, unknown>;
    assert.equal(delivered.name, "한국어 제목");
    assert.deepEqual(delivered.nameMap, { ko: "한국어 제목" });
    assert.equal(delivered.summary, summary);
    assert.deepEqual(delivered.summaryMap, { en: summary });
    assert.equal(delivered.content, "<p>English body</p>");
    assert.deepEqual(delivered.contentMap, { en: "<p>English body</p>" });
    assert.ok(!("tag" in delivered), "published Article must omit tag per FD8");

    // The object path returns the same language maps and omits tag.
    const served = await (await get(OBJECT_URL)).json();
    assert.deepEqual(served.nameMap, { ko: "한국어 제목" });
    assert.deepEqual(served.summaryMap, { en: summary });
    assert.deepEqual(served.contentMap, { en: "<p>English body</p>" });
    assert.ok(!("tag" in served), "served Article must omit tag per FD8");

    // When name_language is set and content_language is null with a summary, only nameMap appears.
    fake.overrides.set(`GET ${PREFIX}/objects/${OBJECT}`, { status: 200, response: { ...base, name: "제목", name_language: "ko", summary, content_language: null } });
    const partial = await (await get(OBJECT_URL)).json();
    assert.deepEqual(partial.nameMap, { ko: "제목" });
    assert.equal(partial.summary, summary);
    assert.ok(!("summaryMap" in partial) && !("contentMap" in partial) && !("tag" in partial));

    // When languages and summary are null, the Article omits nameMap, summary, summaryMap, contentMap, and tag.
    fake.overrides.set(`GET ${PREFIX}/objects/${OBJECT}`, { status: 200, response: { ...base, name_language: null, summary: null, content_language: null } });
    await sidecar.processOutboxTasks();
    const emptyDelivered = deliveries[1].body.object as Record<string, unknown>;
    for (const field of ["nameMap", "summary", "summaryMap", "contentMap", "tag"]) {
      assert.ok(!(field in emptyDelivered), `unexpected ${field} in delivered Article`);
    }
    const emptyServed = await (await get(OBJECT_URL)).json();
    for (const field of ["nameMap", "summary", "summaryMap", "contentMap", "tag"]) {
      assert.ok(!(field in emptyServed), `unexpected ${field} in served Article`);
    }
  } finally {
    restore();
  }
});

Deno.test("contract 1.27 object and config fixtures validate against the sealed shapes and build Article metadata", async () => {
  const { fake, get, restore } = setup();
  try {
    const api = new InternalApi({ key: KEY, transport: fake.transport, now: () => fake.now });
    const config = await api.config();
    assert.equal(CONTRACT_VERSION, "1.42");
    assert.equal(config.contract_version, "1.42");

    const obj = await api.object(OBJECT);
    assert.deepEqual(obj, { state: "found", record: fixture("object").response });

    const renditionId = "816412345678901260";
    const rendition = await api.object(renditionId);
    assert.deepEqual(rendition, { state: "found", record: fixture("object_rendition").response });
    const servedRendition = await (await get(`${ORIGIN}/ap/objects/${renditionId}`)).json();
    assert.deepEqual(servedRendition.nameMap, { ko: "간결" });
    assert.deepEqual(servedRendition.contentMap, { ko: fixture("object_rendition").response.content });
    assert.ok(!("summaryMap" in servedRendition) && !("tag" in servedRendition));

    // The object shape is sealed: invalid languages or unexpected tags fail validation.
    const base = fixture("object").response;
    for (const bad of [{ ...base, name_language: 123 }, { ...base, content_language: 456 }, { ...base, tags: [{ name: "#Tag", href: `${ORIGIN}/tags/tag` }] }]) {
      fake.overrides.set(`GET ${PREFIX}/objects/${OBJECT}`, { status: 200, response: bad });
      await assert.rejects(api.object(OBJECT), ContractError);
    }
  } finally {
    restore();
  }
});

Deno.test("move outbox task delivers DID-signed Move activity to followers and rejects missing or blocked target", async () => {
  const { fake, sidecar, deliveries, setTasks, setAck, setFollowers, restore } = setup();
  try {
    setFollowers([{ id: "f1", actor_iri: "https://remote.example/users/u1", inbox_iri: "https://remote.example/users/u1/inbox", shared_inbox_iri: "https://remote.example/inbox" }]);
    const actorUrl = `${ORIGIN}/.well-known/apgateway/${ALICE_DID}/ap/actors/${ALICE}`;
    const targetUrl = "https://target.example/users/alice";
    const actorBase = fixture("actor").response as Record<string, unknown>;
    fake.overrides.set(`GET ${PREFIX}/actors/${ALICE}`, { status: 200, response: { ...actorBase, moved_to: targetUrl, updated_at: 1800000399.0 } });
    setTasks([task(81, "move", null)]);
    setAck(81, "handed_off");
    assert.equal(await sidecar.processOutboxTasks(), 1);
    assert.equal(deliveries.length, 1);
    assert.equal(deliveries[0].body.type, "Move");
    assert.equal(deliveries[0].body.actor, actorUrl);
    assert.equal(deliveries[0].body.object, actorUrl);
    assert.equal(deliveries[0].body.target, targetUrl);
    assert.ok("proof" in deliveries[0].body);

    fake.overrides.set(`GET ${PREFIX}/actors/${ALICE}`, { status: 200, response: { ...actorBase, moved_to: null } });
    setTasks([task(82, "move", null)]);
    setAck(82, "rejected");
    assert.equal(await sidecar.processOutboxTasks(), 1);
    assert.ok(fake.acks.includes("82 rejected no_object"));

    fake.overrides.set(`GET ${PREFIX}/actors/${ALICE}`, { status: 200, response: { ...actorBase, moved_to: "https://blocked.example/users/alice" } });
    setTasks([task(83, "move", null)]);
    setAck(83, "rejected");
    assert.equal(await sidecar.processOutboxTasks(), 1);
    assert.ok(fake.acks.includes("83 rejected blocked_domain"));
  } finally {
    restore();
  }
});

Deno.test("scriptorium scribe tasks honor local_only vs external_allowed scope and kb termination emits Update(Group)", async () => {
  const { fake, sidecar, deliveries, setTasks, setAck, restore } = setup();
  try {
    const scriptoriumNote = {
      ...fixture("note").response,
      public_id: "816412345678901290",
      actor_public_id: "scriptorium",
      content: "<p>New contribution</p>",
      url: `${ORIGIN}/silvercord/share90`,
      portable_did: null,
      portable_path: null,
      visibility: "public",
      target_kb_iri: null,
    };
    fake.overrides.set(`GET ${PREFIX}/notes/816412345678901290`, { status: 200, response: scriptoriumNote });
    fake.overrides.set(`GET ${PREFIX}/actors/scriptorium/keys`, { status: 200, response: { ...fixture("actor_keys").response, public_id: "scriptorium" } });
    // Local-only scope excludes remote network delivery even if a remote follower appears in input.
    fake.overrides.set(`GET ${PREFIX}/scribe-delivery/816412345678901290`, {
      status: 200,
      response: {
        kind: "scribe_entry",
        federation_scope: "local_only",
        scribe_state: "active",
        visibility: "public",
        kb_number: "916412345678901234",
        kb_actor_iri: `${ORIGIN}/ap/kb/916412345678901234`,
        followers: [{ actor_iri: "https://remote.example/users/u1", inbox_iri: "https://remote.example/users/u1/inbox", shared_inbox_iri: "https://remote.example/inbox" }],
      },
    });
    setTasks([{ id: 91, kind: "create", actor_public_id: "scriptorium", object_public_id: "816412345678901290", created_at: 1800000400.0, lease_until: 1800000700.0 }]);
    setAck(91, "handed_off");
    assert.equal(await sidecar.processOutboxTasks(), 1);
    assert.equal(deliveries.length, 0);
    assert.ok(fake.acks.includes("91 handed_off null"));

    // External-allowed delivers Create(Note) to external follower inboxes.
    fake.overrides.set(`GET ${PREFIX}/scribe-delivery/816412345678901290`, {
      status: 200,
      response: {
        kind: "scribe_entry",
        federation_scope: "external_allowed",
        scribe_state: "active",
        visibility: "public",
        kb_number: "916412345678901234",
        kb_actor_iri: `${ORIGIN}/ap/kb/916412345678901234`,
        followers: [{ actor_iri: "https://remote.example/users/u1", inbox_iri: "https://remote.example/users/u1/inbox", shared_inbox_iri: "https://remote.example/inbox" }],
      },
    });
    setTasks([{ id: 92, kind: "create", actor_public_id: "scriptorium", object_public_id: "816412345678901290", created_at: 1800000410.0, lease_until: 1800000700.0 }]);
    setAck(92, "handed_off");
    assert.equal(await sidecar.processOutboxTasks(), 1);
    assert.equal(deliveries.length, 1);
    assert.equal(deliveries[0].body.type, "Create");
    assert.equal(deliveries[0].body.actor, `${ORIGIN}/ap/actors/scriptorium`);

    // KB termination update_actor task sends signed Update(Group) to followers.
    const kbNum = "72057594037927936";
    fake.overrides.set(`GET ${PREFIX}/knowledge-kb-actors/${kbNum}`, {
      status: 200,
      response: {
        document: {
          "@context": "https://www.w3.org/ns/activitystreams",
          id: `${ORIGIN}/ap/kb/${kbNum}`,
          type: "Group",
          preferredUsername: `kb-${kbNum}`,
          inbox: `${ORIGIN}/ap/kb/${kbNum}/inbox`,
        },
      },
    });
    fake.overrides.set(`GET ${PREFIX}/knowledge-kb-actors/${kbNum}/keys`, { status: 200, response: { ...fixture("actor_keys").response, public_id: `kb:${kbNum}` } });
    fake.overrides.set(`GET ${PREFIX}/scribe-delivery/${encodeURIComponent(`kb:${kbNum}`)}`, {
      status: 200,
      response: {
        kind: "scribe_entry",
        federation_scope: "external_allowed",
        scribe_state: "terminated",
        visibility: "public",
        kb_number: kbNum,
        kb_actor_iri: `${ORIGIN}/ap/kb/${kbNum}`,
        followers: [{ actor_iri: "https://remote.example/users/u1", inbox_iri: "https://remote.example/users/u1/inbox", shared_inbox_iri: "https://remote.example/inbox" }],
      },
    });
    setTasks([{ id: 93, kind: "update_actor", actor_public_id: `kb:${kbNum}`, object_public_id: null, created_at: 1800000420.0, lease_until: 1800000700.0 }]);
    setAck(93, "handed_off");
    assert.equal(await sidecar.processOutboxTasks(), 1);
    assert.equal(deliveries.length, 2);
    assert.equal(deliveries[1].body.type, "Update");
    assert.equal(deliveries[1].body.actor, `${ORIGIN}/ap/kb/${kbNum}`);
    assert.equal((deliveries[1].body.object as Record<string, unknown>)["claire:scribeFederationState"], "terminated");
  } finally {
    restore();
  }
});

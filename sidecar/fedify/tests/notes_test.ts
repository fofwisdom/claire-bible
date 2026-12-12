// Outbound interactions of the sidecar (contract 1.6, unit FP4-9): Create, Update, and Delete of a Note, Like, Announce, their Undo, the object path of a note, and the 410 of a deleted note.
// All servers are in this process. The remote server answers WebFinger and actor documents to a GET and captures each POST (a delivery to a local test inbox).

import assert from "node:assert/strict";
import { MemoryKvStore } from "@fedify/fedify";
import { Endpoints, Group, Person } from "@fedify/fedify/vocab";
import { InternalApi } from "../src/internal_api.ts";
import { Sidecar } from "../src/sidecar.ts";
import { fakeClaire, fixture, KEY } from "./fixtures.ts";

const ORIGIN = "https://claire.example.com";
const ALICE = "116412345678901234";
const ALICE_DID = "did:key:z6MkjiPhkzwUoc1hbLK8EsfUEX43FvYu5Uu58cnVvo5rqTLV";
const ALICE_URL = `${ORIGIN}/.well-known/apgateway/${ALICE_DID}/ap/actors/${ALICE}`;
const NOTE = "816412345678901240";
const NOTE_URL = `${ORIGIN}/.well-known/apgateway/${ALICE_DID}/ap/objects/${NOTE}`;
const GONE = "816412345678901241";
const GONE_URL = `${ORIGIN}/ap/objects/${GONE}`;
const GONE_COMPAT_URL = `${ORIGIN}/.well-known/apgateway/${ALICE_DID}/ap/objects/${GONE}`;
const CAROL = "https://remote.example/users/carol";
const DAN = "https://other.example/users/dan";
const PARENT = `${CAROL}/notes/1`;
const PREFIX = "/internal/federation/v1";
const AS2 = "application/activity+json";
const PUBLIC = "https://www.w3.org/ns/activitystreams#Public";

interface Delivery {
  url: string;
  request: Request;
  body: Record<string, unknown>;
}

async function remoteActor(iri: string): Promise<unknown> {
  const url = new URL(iri);
  const name = iri.split("/").pop() ?? "";
  const values = { id: url, preferredUsername: name, name: name.charAt(0).toUpperCase() + name.slice(1), inbox: new URL(`${iri}/inbox`), endpoints: new Endpoints({ sharedInbox: new URL(`${url.origin}/inbox`) }) };
  return await (url.pathname.startsWith("/c/") ? new Group(values) : new Person(values)).toJsonLd();
}

function setup() {
  const fake = fakeClaire();
  const api = new InternalApi({ key: KEY, transport: fake.transport, now: () => fake.now });
  const sidecar = new Sidecar({ api, kv: new MemoryKvStore(), now: () => fake.now });
  const deliveries: Delivery[] = [];
  // Hosts whose actors and WebFinger do not answer.
  const down = new Set<string>();
  const realFetch = globalThis.fetch;
  globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const request = new Request(input, init);
    const url = new URL(request.url);
    if (request.method === "GET" && down.has(url.hostname)) return new Response("not found", { status: 404 });
    if (request.method === "GET" && url.pathname === "/.well-known/webfinger") {
      const [user, host] = (url.searchParams.get("resource") ?? "").replace(/^acct:/, "").split("@");
      const jrd = { subject: `acct:${user}@${host}`, links: [{ rel: "self", type: AS2, href: `https://${host}/users/${user}` }] };
      return new Response(JSON.stringify(jrd), { headers: { "content-type": "application/jrd+json" } });
    }
    if (request.method === "GET") return new Response(JSON.stringify(await remoteActor(request.url.split("#")[0])), { headers: { "content-type": AS2 } });
    deliveries.push({ url: request.url, request: request.clone(), body: JSON.parse(await request.text()) });
    return new Response(null, { status: 202 });
  };
  // The followers of the fixtures as one page: u3 and u1 have the shared inbox of remote.example, u2 has a personal inbox only.
  const followers = [...(fixture("followers").response.items as unknown[]), ...(fixture("followers_next").response.items as unknown[])];
  const setFollowers = (items: unknown[]) => fake.overrides.set(`GET ${PREFIX}/actors/${ALICE}/followers?limit=80`, { status: 200, response: { public_id: ALICE, total: items.length, items, next_max_id: null } });
  setFollowers(followers);
  const setTasks = (tasks: unknown[]) => fake.overrides.set(`GET ${PREFIX}/interaction-tasks?limit=10`, { status: 200, response: { tasks } });
  const setAck = (id: number, status = "handed_off") => fake.overrides.set(`POST ${PREFIX}/interaction-tasks/${id}/ack`, { status: 200, response: { id, status } });
  const setNote = (changes: Record<string, unknown>) => fake.overrides.set(`GET ${PREFIX}/notes/${NOTE}`, { status: 200, response: { ...fixture("note").response, ...changes } });
  const get = (url: string, accept = AS2) => sidecar.handle(new Request(url, { headers: { accept } }));
  const urls = (type: string) => deliveries.filter((d) => d.body.type === type).map((d) => d.url).sort();
  return { fake, sidecar, deliveries, down, setFollowers, setTasks, setAck, setNote, get, urls, restore: () => (globalThis.fetch = realFetch) };
}

function task(id: number, kind: string, changes: Record<string, unknown> = {}) {
  return { id, kind, actor_public_id: ALICE, ref_id: NOTE, object_iri: null, recipients: [], quote: null, created_at: 1800000371.0, lease_until: 1800000700.0, ...changes };
}

function tags(object: Record<string, unknown>): Record<string, unknown>[] {
  return (Array.isArray(object.tag) ? object.tag : [object.tag]) as Record<string, unknown>[];
}

Deno.test("a reply arrives at the test inbox with inReplyTo and a Mention; the other tasks of the fixture become Delete, Like, and Announce", async () => {
  const { fake, sidecar, deliveries, setAck, urls, restore } = setup();
  try {
    // The tasks of the contract fixture: a reply of alice to a note of carol, a deleted note, and a favourite and a boost of the note of carol.
    for (const id of [11, 12, 13]) setAck(id);
    assert.equal(await sidecar.processInteractionTasks(), 4);
    assert.deepEqual(sidecar.outboxCounters, { handed_off: 4, rejected: 0, failed: 0 });
    // The sidecar resolved the handle of dan with WebFinger and gives the actor to Claire.
    assert.deepEqual(fake.interactionAcks[0], { id: 10, ...(fixture("interaction_task_ack").request.body as object) });
    assert.deepEqual(fake.interactionAcks.slice(1), [11, 12, 13].map((id) => ({ id, result: "handed_off", error_code: null, mentions: [] })));

    // Completion criterion: the Create gets to the inbox of the server of carol (the author of the parent), to the followers, and to the server of dan.
    assert.deepEqual(urls("Create"), ["https://other.example/inbox", "https://remote.example/inbox", "https://remote.example/users/u2/inbox"]);
    const create = deliveries.find((d) => d.body.type === "Create" && d.url === "https://remote.example/inbox")!.body;
    assert.equal(create.id, `${NOTE_URL}#create`);
    assert.equal(create.actor, ALICE_URL);
    assert.equal(create.to, PUBLIC);
    assert.deepEqual(create.cc, [`${ALICE_URL}/followers`, CAROL, DAN]);
    const note = create.object as Record<string, unknown>;
    const record = fixture("note").response;
    assert.equal(note.id, NOTE_URL);
    assert.equal(note.type, "Note");
    assert.equal(note.attributedTo, ALICE_URL);
    assert.equal(note.inReplyTo, PARENT);
    assert.equal(note.to, PUBLIC);
    assert.deepEqual(note.cc, [`${ALICE_URL}/followers`, CAROL, DAN]);
    assert.deepEqual(tags(note), [
      { type: "Mention", href: CAROL, name: "@carol@remote.example" },
      { type: "Mention", href: DAN, name: "@dan@other.example" },
      { type: "Hashtag", href: `${ORIGIN}/tags/claire`, name: "#Claire" },
    ]);
    // Content warning, and content with the language map (RT8). The HTML is the one that Claire made.
    assert.equal(note.summary, "Greeting");
    assert.deepEqual(note.summaryMap, { en: "Greeting" });
    assert.equal(note.sensitive, true);
    assert.equal(note.content, record.content);
    assert.deepEqual(note.contentMap, { en: record.content });
    assert.equal(note.published, "2027-01-15T08:06:10Z");
    assert.ok(!("updated" in note));

    // Delete of the deleted note: a Tombstone, to the followers and to the actor that Claire gives.
    assert.deepEqual(urls("Delete"), ["https://remote.example/inbox", "https://remote.example/users/u2/inbox"]);
    const del = deliveries.find((d) => d.body.type === "Delete")!.body;
    assert.equal(del.id, `${GONE_COMPAT_URL}#delete`);
    const delObject = del.object as Record<string, unknown>;
    assert.deepEqual({ id: delObject.id, type: delObject.type, formerType: delObject.formerType }, { id: GONE_COMPAT_URL, type: "Tombstone", formerType: "as:Note" });
    assert.ok(!fake.calls.includes(`GET ${PREFIX}/notes/${GONE}`));

    // Like: to the author only, with the number of the task in the ID.
    assert.deepEqual(urls("Like"), ["https://remote.example/inbox"]);
    const like = deliveries.find((d) => d.body.type === "Like")!.body;
    assert.deepEqual([like.id, like.actor, like.object, like.to], [`${ALICE_URL}#likes/12`, ALICE_URL, PARENT, CAROL]);

    // Announce: public, to the followers and the author.
    assert.deepEqual(urls("Announce"), ["https://remote.example/inbox", "https://remote.example/users/u2/inbox"]);
    const announce = deliveries.find((d) => d.body.type === "Announce")!.body;
    assert.deepEqual([announce.id, announce.object, announce.to], [`${ALICE_URL}#announces/13`, PARENT, PUBLIC]);
    assert.deepEqual(announce.cc, [`${ALICE_URL}/followers`, CAROL]);
  } finally {
    restore();
  }
});

Deno.test("an edited note becomes Update with updated, and a reply to a thread of a group goes to the group", async () => {
  const { fake, sidecar, deliveries, setTasks, setAck, setNote, setFollowers, urls, restore } = setup();
  try {
    setFollowers([]);
    const group = "https://forum.example/c/rust";
    setNote({ audience: group, mentions: [{ handle: "@carol@remote.example", iri: CAROL }], updated_at: 1800000390.5, edited_at: 1800000390.5, language: null, summary: null, sensitive: false });
    setTasks([task(20, "update_note")]);
    setAck(20);
    assert.equal(await sidecar.processInteractionTasks(), 1);
    assert.deepEqual(fake.interactionAcks, [{ id: 20, result: "handed_off", error_code: null, mentions: [] }]);
    assert.deepEqual(urls("Update"), ["https://forum.example/inbox", "https://remote.example/inbox"]);
    const update = deliveries[0].body;
    assert.equal(update.id, `${NOTE_URL}#updates/1800000390500`);
    const note = update.object as Record<string, unknown>;
    assert.equal(note.updated, "2027-01-15T08:06:30.5Z");
    assert.equal(note.audience, group);
    assert.deepEqual(note.cc, [`${ALICE_URL}/followers`, CAROL, group]);
    // Without a language the Note has no language map.
    assert.ok(!("contentMap" in note) && !("summary" in note) && !("summaryMap" in note));
  } finally {
    restore();
  }
});

Deno.test("a content warning of a note without a language has no summaryMap", async () => {
  const { sidecar, deliveries, setTasks, setAck, setNote, setFollowers, restore } = setup();
  try {
    setFollowers([]);
    setNote({ language: null, mentions: [{ handle: "@carol@remote.example", iri: CAROL }] });
    setTasks([task(21, "note")]);
    setAck(21);
    assert.equal(await sidecar.processInteractionTasks(), 1);
    const note = deliveries[0].body.object as Record<string, unknown>;
    assert.equal(note.summary, "Greeting");
    assert.ok(!("summaryMap" in note) && !("contentMap" in note));
  } finally {
    restore();
  }
});

Deno.test("a reply without a mention of the author of the parent goes to its inbox without a Mention tag and without an entry in cc", async () => {
  const { fake, sidecar, deliveries, setTasks, setAck, setNote, setFollowers, urls, restore } = setup();
  try {
    // Owner decision 2026-12-02: the user removed the author chip. Claire gives the author of the parent in `recipients`.
    setFollowers([]);
    const content = '<p>Hello <a href="https://claire.example.com/tags/claire" class="mention hashtag" rel="nofollow noopener noreferrer">#Claire</a></p>';
    setNote({ content, mentions: [] });
    setTasks([task(22, "note", { recipients: [CAROL] })]);
    setAck(22);
    assert.equal(await sidecar.processInteractionTasks(), 1);
    assert.deepEqual(fake.interactionAcks, [{ id: 22, result: "handed_off", error_code: null, mentions: [] }]);
    assert.deepEqual(urls("Create"), ["https://remote.example/inbox"]);
    const create = deliveries[0].body;
    const note = create.object as Record<string, unknown>;
    assert.equal(note.inReplyTo, PARENT);
    assert.deepEqual(create.cc, `${ALICE_URL}/followers`);
    assert.deepEqual(note.cc, `${ALICE_URL}/followers`);
    assert.deepEqual(tags(note).filter((t) => t.type === "Mention"), []);
  } finally {
    restore();
  }
});

Deno.test("a handle that does not resolve and an actor on a blocked domain get no tag and no delivery", async () => {
  const { fake, sidecar, deliveries, down, setTasks, setAck, setNote, setFollowers, urls, restore } = setup();
  try {
    setFollowers([]);
    down.add("other.example");
    setNote({ mentions: [{ handle: "@carol@remote.example", iri: CAROL }, { handle: "@dan@other.example", iri: null }, { handle: "@mallory@blocked.example", iri: null }, { handle: "@eve@blocked.example", iri: "https://blocked.example/users/eve" }] });
    setTasks([task(21, "note")]);
    setAck(21);
    assert.equal(await sidecar.processInteractionTasks(), 1);
    // The note is sent without the two mentions, and no actor goes to Claire.
    assert.deepEqual(fake.interactionAcks, [{ id: 21, result: "handed_off", error_code: null, mentions: [] }]);
    assert.deepEqual(urls("Create"), ["https://remote.example/inbox"]);
    const note = deliveries[0].body.object as Record<string, unknown>;
    assert.deepEqual(tags(note).filter((t) => t.type === "Mention").map((t) => t.href), [CAROL]);
    assert.ok(!JSON.stringify(deliveries).includes("blocked.example/users"));
  } finally {
    restore();
  }
});

Deno.test("a server that gets no delivery: a reply and a like to it are rejected with server_unavailable, and a delete, a boost, and an edit go to the other recipients without a request to it", async () => {
  const { fake, sidecar, deliveries, setTasks, setAck, setFollowers, urls, restore } = setup();
  // Each request to the unavailable server, also a lookup.
  const toUnavailable: string[] = [];
  const stub = globalThis.fetch;
  globalThis.fetch = (input: RequestInfo | URL, init?: RequestInit) => {
    const request = new Request(input, init);
    if (new URL(request.url).hostname === "remote.example") toUnavailable.push(`${request.method} ${request.url}`);
    return stub(request);
  };
  try {
    // remote.example (carol, and the followers of the fixtures) gets no delivery (contract 1.29). One more follower is on other.example.
    fake.overrides.set(`GET ${PREFIX}/server-rules`, { status: 200, response: { suspended: ["blocked.example"], unavailable: ["remote.example"], reject_media: [], purged: [], private_allowlist: [] } });
    setFollowers([...(fixture("followers").response.items as unknown[]), { id: "716412345678901299", actor_iri: "https://other.example/users/zoe", inbox_iri: "https://other.example/users/zoe/inbox", shared_inbox_iri: "https://other.example/inbox" }]);
    // The tasks of the contract fixture (a reply to a note of carol, a deleted note, a favourite and a boost of the note of carol), and an edit of the reply.
    const tasks = (fixture("interaction_tasks").response as { tasks: Record<string, unknown>[] }).tasks;
    setTasks([...tasks, task(14, "update_note", { recipients: [CAROL] })]);
    for (const id of [10, 12]) setAck(id, "rejected");
    for (const id of [11, 13, 14]) setAck(id);
    assert.equal(await sidecar.processInteractionTasks(), 5);
    assert.deepEqual(fake.interactionAcks.map((a) => `${a.id} ${a.result} ${a.error_code}`), ["10 rejected server_unavailable", "11 handed_off null", "12 rejected server_unavailable", "13 handed_off null", "14 handed_off null"]);
    assert.deepEqual(toUnavailable, []);
    assert.deepEqual([urls("Create"), urls("Like"), urls("Delete"), urls("Announce"), urls("Update")], [[], [], ["https://other.example/inbox"], ["https://other.example/inbox"], ["https://other.example/inbox"]]);
    // The boost keeps the address of the author, and the edit keeps the Mention of carol: Claire knows the actor.
    const announce = deliveries.find((d) => d.body.type === "Announce")!.body;
    assert.deepEqual(announce.cc, [`${ALICE_URL}/followers`, CAROL]);
    const edited = deliveries.find((d) => d.body.type === "Update")!.body.object as Record<string, unknown>;
    assert.deepEqual(tags(edited).filter((t) => t.type === "Mention").map((t) => t.href), [CAROL, DAN]);
  } finally {
    restore();
  }
});

Deno.test("an Undo has the ID of the activity that it undoes, and a task that cannot be sent is rejected", async () => {
  const { fake, sidecar, deliveries, down, setTasks, setAck, setFollowers, urls, restore } = setup();
  try {
    setFollowers([]);
    const remote = { object_iri: PARENT, recipients: [CAROL] };
    setTasks([
      task(30, "undo_like", { ...remote, ref_id: "12" }),
      task(31, "undo_announce", { ...remote, ref_id: "13" }),
      task(32, "like", { ref_id: "32", object_iri: "https://blocked.example/notes/1", recipients: ["https://blocked.example/users/eve"] }),
      task(33, "like", { ref_id: "33", object_iri: "https://other.example/notes/1", recipients: [DAN] }),
      task(34, "note", { ref_id: GONE }),
      task(35, "note", { ref_id: "816412345678901999" }),
    ]);
    down.add("other.example");
    for (const id of [30, 31]) setAck(id);
    for (const id of [32, 33, 34, 35]) setAck(id, "rejected");
    assert.equal(await sidecar.processInteractionTasks(), 6);
    assert.deepEqual(fake.interactionAcks.map((a) => `${a.id} ${a.result} ${a.error_code}`), ["30 handed_off null", "31 handed_off null", "32 rejected blocked_domain", "33 rejected actor_not_found", "34 rejected note_gone", "35 rejected note_not_found"]);
    assert.deepEqual(urls("Undo"), ["https://remote.example/inbox", "https://remote.example/inbox"]);
    const [undoLike, undoAnnounce] = deliveries.map((d) => d.body);
    assert.equal(undoLike.id, `${ALICE_URL}#likes/12/undo`);
    const like = undoLike.object as Record<string, unknown>;
    assert.deepEqual([like.type, like.id, like.object], ["Like", `${ALICE_URL}#likes/12`, PARENT]);
    assert.equal(undoAnnounce.id, `${ALICE_URL}#announces/13/undo`);
    const announce = undoAnnounce.object as Record<string, unknown>;
    assert.deepEqual([announce.type, announce.id, announce.object], ["Announce", `${ALICE_URL}#announces/13`, PARENT]);
    assert.equal(deliveries.length, 2);
  } finally {
    restore();
  }
});

Deno.test("the object path gives the Note, a deleted note gives 410 with a Tombstone, and a published document stays an Article", async () => {
  const { get, restore } = setup();
  try {
    const response = await get(NOTE_URL);
    assert.equal(response.status, 200);
    const note = await response.json();
    assert.deepEqual([note.id, note.type, note.attributedTo, note.inReplyTo, note.url], [NOTE_URL, "Note", ALICE_URL, PARENT, `${ORIGIN}/silvercord/ntetkn2345678abc`]);
    // A browser at the object ID goes to the permalink of the note with 303 (contract 1.17).
    const browser = await get(NOTE_URL, "text/html");
    assert.deepEqual([browser.status, browser.headers.get("location"), browser.headers.get("vary")], [303, `${ORIGIN}/silvercord/ntetkn2345678abc`, "Accept"]);
    const articleBrowser = await get(`${ORIGIN}/ap/objects/816412345678901234`, "text/html");
    assert.deepEqual([articleBrowser.status, articleBrowser.headers.get("location")], [303, `${ORIGIN}/silvercord/sharetkn23456abc`]);
    // A deleted note has no permalink: 406 as before.
    assert.equal((await get(GONE_URL, "text/html")).status, 406);
    // The object path makes no network request: only the mention that Claire knows is a tag.
    assert.deepEqual(tags(note).map((t) => t.type), ["Mention", "Hashtag"]);
    assert.deepEqual(note.cc, [`${ALICE_URL}/followers`, CAROL]);

    // Completion criterion: a deleted note gives 410.
    const gone = await get(GONE_URL);
    assert.equal(gone.status, 410);
    assert.equal(gone.headers.get("content-type"), AS2);
    const goneBody = await gone.json();
    assert.ok(Array.isArray(goneBody["@context"]) ? goneBody["@context"].includes("https://www.w3.org/ns/activitystreams") : goneBody["@context"] === "https://www.w3.org/ns/activitystreams");
    assert.deepEqual({ id: goneBody.id, type: goneBody.type, formerType: goneBody.formerType, deleted: goneBody.deleted }, { id: GONE_URL, type: "Tombstone", formerType: "as:Note", deleted: "2027-01-15T08:06:20Z" });

    const article = await (await get(`${ORIGIN}/ap/objects/816412345678901234`)).json();
    assert.equal(article.type, "Article");
    assert.ok(!("tag" in article));
    assert.ok(!("nameMap" in article) && !("summaryMap" in article) && !("contentMap" in article));
    const rendition = await (await get(`${ORIGIN}/ap/objects/816412345678901260`)).json();
    assert.equal(rendition.type, "Article");
    assert.deepEqual(rendition.nameMap, { ko: "간결" });
    assert.deepEqual(rendition.contentMap, { ko: fixture("object_rendition").response.content });
    assert.ok(!("summaryMap" in rendition) && !("tag" in rendition));
    const retracted = await get(`${ORIGIN}/ap/objects/816412345678901239`);
    assert.equal(retracted.status, 410);
    assert.equal((await retracted.json()).formerType, "as:Article");
    assert.equal((await get(`${ORIGIN}/ap/objects/816412345678901999`)).status, 404);
  } finally {
    restore();
  }
});

Deno.test("the object path sets Article nameMap, summaryMap, and contentMap when present, omits them when null, and emits no Hashtag tags (FD8)", async () => {
  const { fake, get, restore } = setup();
  try {
    const base = fixture("object").response;
    const summary = "<p>Summary paragraph</p>";
    fake.overrides.set(`GET ${PREFIX}/objects/816412345678901234`, {
      status: 200,
      response: { ...base, name_language: "en", summary, content_language: "ko" },
    });
    const present = await (await get(`${ORIGIN}/ap/objects/816412345678901234`)).json();
    assert.deepEqual(present.nameMap, { en: base.name });
    assert.equal(present.summary, summary);
    assert.deepEqual(present.summaryMap, { ko: summary });
    assert.deepEqual(present.contentMap, { ko: base.content });
    assert.ok(!("tag" in present));

    fake.overrides.set(`GET ${PREFIX}/objects/816412345678901234`, { status: 200, response: { ...base, name_language: null, summary: null, content_language: null } });
    const empty = await (await get(`${ORIGIN}/ap/objects/816412345678901234`)).json();
    for (const field of ["nameMap", "summary", "summaryMap", "contentMap", "tag"]) {
      assert.ok(!(field in empty), `unexpected ${field} in Article`);
    }
  } finally {
    restore();
  }
});

Deno.test("note attachments emit Image metadata with blurhash and focalPoint on object and featured endpoints", async () => {
  const { fake, sidecar, deliveries, setTasks, setAck, setNote, setFollowers, get, restore } = setup();
  try {
    setFollowers([]);
    const attachments = Array.from({ length: 5 }, (_, i) => ({
      kind: "image",
      url: `${ORIGIN}/media/federation/m${i + 1}`,
      media_type: "image/webp",
      name: `alt ${i + 1}`,
      width: 800 + i,
      height: 600 + i,
      blurhash: i === 0 ? "L6PZfSi_.AyE_3t7t7R**0o#DgR4" : null,
      focal_point: i === 0 ? [0.25, -0.5] : null,
      poster_url: null,
      duration: null,
      digest_multibase: null,
      poster_digest_multibase: null,
    }));
    setNote({ sensitive: true, attachments, mentions: [{ handle: "@carol@remote.example", iri: CAROL }] });
    setTasks([task(41, "note", { recipients: [CAROL] })]);
    setAck(41);
    assert.equal(await sidecar.processInteractionTasks(), 1);
    const deliveredNote = deliveries[0].body.object as Record<string, unknown>;
    assert.equal(deliveredNote.sensitive, true);
    const deliveredAttachments = deliveredNote.attachment as Record<string, unknown>[];
    assert.equal(deliveredAttachments.length, 4);
    assert.deepEqual(deliveredAttachments[0], { type: "Image", url: `${ORIGIN}/media/federation/m1`, mediaType: "image/webp", name: "alt 1", width: 800, height: 600 });

    const served = await (await get(NOTE_URL)).json();
    assert.equal(served.sensitive, true);
    assert.equal(served.attachment.length, 4);
    assert.deepEqual(served.attachment[0], {
      type: "Image",
      url: `${ORIGIN}/media/federation/m1`,
      mediaType: "image/webp",
      name: "alt 1",
      width: 800,
      height: 600,
      blurhash: "L6PZfSi_.AyE_3t7t7R**0o#DgR4",
      focalPoint: [0.25, -0.5],
    });

    fake.overrides.set(`GET ${PREFIX}/actors/${ALICE}/featured`, {
      status: 200,
      response: { public_id: ALICE, total: 1, items: [{ kind: "note", id: NOTE }] },
    });
    const featured = await (await get(`${ALICE_URL}/featured`)).json();
    assert.equal(featured.orderedItems[0].attachment[0].blurhash, "L6PZfSi_.AyE_3t7t7R**0o#DgR4");
    assert.deepEqual(featured.orderedItems[0].attachment[0].focalPoint, [0.25, -0.5]);
  } finally {
    restore();
  }
});

Deno.test("note attachments serialize Video with poster icon and Audio with ISO duration", async () => {
  const { sidecar, deliveries, setTasks, setAck, setNote, setFollowers, get, restore } = setup();
  try {
    setFollowers([]);
    setNote({
      attachments: [{
        kind: "video",
        url: `${ORIGIN}/media/federation/v1`,
        media_type: "video/mp4",
        name: "demo video",
        width: 1280,
        height: 720,
        blurhash: "L6PZfSi_.AyE_3t7t7R**0o#DgR4",
        focal_point: null,
        poster_url: `${ORIGIN}/media/federation/v1/poster`,
        duration: 12.5,
        digest_multibase: null,
        poster_digest_multibase: null,
      }],
      mentions: [{ handle: "@carol@remote.example", iri: CAROL }],
    });
    setTasks([task(42, "note", { recipients: [CAROL] })]);
    setAck(42);
    assert.equal(await sidecar.processInteractionTasks(), 1);
    const firstAttachment = (obj: Record<string, unknown>) => (Array.isArray(obj.attachment) ? obj.attachment[0] : obj.attachment) as Record<string, unknown>;
    const deliveredVideo = firstAttachment(deliveries[0].body.object as Record<string, unknown>);
    assert.equal(deliveredVideo.type, "Video");
    assert.equal(deliveredVideo.duration, "PT12.5S");
    assert.deepEqual(deliveredVideo.icon, { type: "Image", mediaType: "image/jpeg", url: `${ORIGIN}/media/federation/v1/poster` });

    const servedVideo = firstAttachment(await (await get(NOTE_URL)).json());
    assert.equal(servedVideo.type, "Video");
    assert.equal(servedVideo.duration, "PT12.5S");
    assert.equal(servedVideo.blurhash, "L6PZfSi_.AyE_3t7t7R**0o#DgR4");

    deliveries.length = 0;
    setNote({
      attachments: [{
        kind: "audio",
        url: `${ORIGIN}/media/federation/a1`,
        media_type: "audio/mpeg",
        name: "voice clip",
        width: null,
        height: null,
        blurhash: null,
        focal_point: null,
        poster_url: null,
        duration: 4.5,
        digest_multibase: null,
        poster_digest_multibase: null,
      }],
      mentions: [{ handle: "@carol@remote.example", iri: CAROL }],
    });
    setTasks([task(43, "note", { recipients: [CAROL] })]);
    setAck(43);
    assert.equal(await sidecar.processInteractionTasks(), 1);
    const deliveredAudio = firstAttachment(deliveries[0].body.object as Record<string, unknown>);
    assert.equal(deliveredAudio.type, "Audio");
    assert.equal(deliveredAudio.duration, "PT4.5S");
    assert.equal(deliveredAudio.mediaType, "audio/mpeg");
  } finally {
    restore();
  }
});

Deno.test("note with poll emits ActivityPub Question with oneOf/anyOf options, votersCount, and endTime/closed", async () => {
  const { fake, sidecar, deliveries, setTasks, setAck, setNote, setFollowers, get, restore } = setup();
  try {
    setFollowers([]);
    setNote({
      poll: {
        multiple: false,
        options: [{ title: "Red", votes_count: 3 }, { title: "Blue", votes_count: 5 }],
        voters_count: 8,
        closed_at: 1800086770.0,
        closed: false,
      },
      mentions: [{ handle: "@carol@remote.example", iri: CAROL }],
    });
    setTasks([task(44, "note", { recipients: [CAROL] })]);
    setAck(44);
    assert.equal(await sidecar.processInteractionTasks(), 1);
    const deliveredQuestion = deliveries[0].body.object as Record<string, unknown>;
    assert.equal(deliveredQuestion.type, "Question");
    assert.equal(deliveredQuestion.votersCount, 8);
    assert.equal(deliveredQuestion.endTime, "2027-01-16T08:06:10Z");
    assert.ok(!("closed" in deliveredQuestion));
    assert.deepEqual(deliveredQuestion.oneOf, [
      { type: "Note", name: "Red", replies: { type: "Collection", totalItems: 3 }, to: PUBLIC },
      { type: "Note", name: "Blue", replies: { type: "Collection", totalItems: 5 }, to: PUBLIC },
    ]);

    const servedQuestion = await (await get(NOTE_URL)).json();
    assert.equal(servedQuestion.type, "Question");
    assert.equal(servedQuestion.oneOf.length, 2);

    fake.overrides.set(`GET ${PREFIX}/actors/${ALICE}/featured`, {
      status: 200,
      response: { public_id: ALICE, total: 1, items: [{ kind: "note", id: NOTE }] },
    });
    const featured = await (await get(`${ALICE_URL}/featured`)).json();
    assert.equal(featured.orderedItems[0].type, "Question");

    deliveries.length = 0;
    setNote({
      poll: {
        multiple: true,
        options: [{ title: "Alpha", votes_count: 2 }, { title: "Beta", votes_count: 4 }],
        voters_count: 5,
        closed_at: 1800086770.0,
        closed: true,
      },
      mentions: [{ handle: "@carol@remote.example", iri: CAROL }],
    });
    setTasks([task(45, "update_note", { recipients: [CAROL] })]);
    setAck(45);
    assert.equal(await sidecar.processInteractionTasks(), 1);
    const updatedQuestion = deliveries[0].body.object as Record<string, unknown>;
    assert.equal(updatedQuestion.type, "Question");
    assert.equal(updatedQuestion.closed, "2027-01-16T08:06:10Z");
    assert.equal((updatedQuestion.anyOf as unknown[]).length, 2);
  } finally {
    restore();
  }
});

Deno.test("outbound Create(Note) for a portable actor verifies cleanly at a remote shared inbox without compound proof failure", async () => {
  const { sidecar, deliveries, setTasks, setAck, setNote, setFollowers, get, restore } = setup();
  try {
    setFollowers((fixture("followers").response.items as unknown[]).slice(0, 1));
    setNote({ in_reply_to: null, mentions: [{ handle: "@carol@remote.example", iri: CAROL }] });
    setTasks([task(46, "note")]);
    setAck(46);
    assert.equal(await sidecar.processInteractionTasks(), 1);
    assert.ok(deliveries.length >= 1);

    const receiverFake = fakeClaire();
    receiverFake.config.canonical_origin = "https://remote.example";
    receiverFake.followed.add(ALICE_URL);
    receiverFake.decision = { decision: "accepted", reply: null, reason: null };
    receiverFake.timelineDecision = { decision: "accepted", reason: null, notices: [], forward_actor_public_ids: [] };
    const receiver = new Sidecar({ api: new InternalApi({ key: KEY, transport: receiverFake.transport, now: () => receiverFake.now }), kv: new MemoryKvStore(), now: () => receiverFake.now });
    const aliceJson = await (await get(ALICE_URL)).json();
    const realFetch = globalThis.fetch;
    globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
      const req = new Request(input, init);
      if (req.method === "GET" && req.url.startsWith(ALICE_URL.split("#")[0])) return new Response(JSON.stringify(aliceJson), { headers: { "content-type": AS2 } });
      return await realFetch(req);
    };
    const inboxReq = new Request("https://remote.example/ap/inbox", { method: "POST", headers: deliveries[0].request.headers, body: JSON.stringify(deliveries[0].body) });
    const inboxRes = await receiver.handle(inboxReq);
    assert.equal(inboxRes.status, 202, `expected 202 at receiver shared inbox, got ${inboxRes.status}: ${await inboxRes.text()}`);
    assert.equal(receiver.counters.accepted, 1);
  } finally {
    restore();
  }
});

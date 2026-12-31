// Internal API client against the shared contract fixtures (module interface between the sidecar and Claire).

import assert from "node:assert/strict";
import { type DeliveryGone, type DeliveryResult, type OpinionObject, type PrivateBlockedItem, type ServerContact, type TimelineObject, AUDIENCE_FEDERATION_API, AUDIENCE_SIDECAR, CONTRACT_VERSION, ContractError, type InboxEvent, InternalApi, InternalApiError, NONCE_HEADER, NonceCache, type QuoteEvent, signRequest, type TimelineEvent } from "../src/internal_api.ts";
import { fakeClaire, fixture, FIXTURE_DIR, fixtureNames, KEY, NOW } from "./fixtures.ts";

function client(fake = fakeClaire(), now = NOW) {
  return { fake, api: new InternalApi({ key: KEY, transport: fake.transport, now: () => now }) };
}

Deno.test("the signature agrees with the vector that the Python code made", async () => {
  const vector = JSON.parse(Deno.readTextFileSync(new URL("federation_signature_vector.json", FIXTURE_DIR)));
  const key = Uint8Array.from(vector.key_hex.match(/../g).map((h: string) => parseInt(h, 16)));
  assert.equal(await signRequest(key, vector.audience, vector.method, vector.target, vector.timestamp, vector.nonce, new TextEncoder().encode(vector.body)), vector.signature);
});

Deno.test("the signature depends on the audience and the nonce", async () => {
  const body = new TextEncoder().encode("{}");
  const base = await signRequest(KEY, AUDIENCE_FEDERATION_API, "POST", "/internal/federation/v1/heartbeat", "1800000400", "00".repeat(16), body);
  assert.notEqual(await signRequest(KEY, AUDIENCE_SIDECAR, "POST", "/internal/federation/v1/heartbeat", "1800000400", "00".repeat(16), body), base);
  assert.notEqual(await signRequest(KEY, AUDIENCE_FEDERATION_API, "POST", "/internal/federation/v1/heartbeat", "1800000400", "01".repeat(16), body), base);
});

Deno.test("each call of the client has a new nonce, and the fake Claire refuses a replayed nonce", async () => {
  const seen: Request[] = [];
  const fake = fakeClaire();
  const api = new InternalApi({ key: KEY, transport: (request) => (seen.push(request.clone()), fake.transport(request)), now: () => NOW });
  await api.config();
  await api.config();
  const nonces = seen.map((r) => r.headers.get(NONCE_HEADER));
  assert.equal(nonces.length, 2);
  assert.match(nonces[0]!, /^[0-9a-f]{32}$/);
  assert.notEqual(nonces[0], nonces[1]);
  const replay = await fake.transport(seen[0]);
  assert.equal(replay.status, 401);
});

Deno.test("the nonce cache refuses a replay, forgets a stale nonce, and refuses when it is full", () => {
  const cache = new NonceCache(60, 2);
  assert.equal(cache.accept("a".repeat(32), 1000, 1000), "accepted");
  assert.equal(cache.accept("a".repeat(32), 1000, 1030), "replayed");
  assert.equal(cache.accept("b".repeat(32), 1000, 1030), "accepted");
  assert.equal(cache.accept("c".repeat(32), 1000, 1030), "full");
  // After the timestamp is stale (1000 + 60 < 1061), the entries go away.
  assert.equal(cache.accept("c".repeat(32), 1061, 1061), "accepted");
  assert.equal(cache.size, 1);
});

Deno.test("each fixture has a test in this file", () => {
  assert.deepEqual(fixtureNames(), ["actor", "actor_by_username", "actor_by_username_not_found", "actor_featured", "actor_featured_tags", "actor_gone", "actor_keys", "actor_keys_not_found", "actor_not_found", "actor_outbox", "actor_outbox_not_found", "authorize_object", "client_task_ack", "client_tasks", "config", "context_objects", "context_tasks", "delivery_gone", "delivery_results", "fill_objects", "fill_tasks", "followers", "followers_next", "followers_not_found", "following", "heartbeat", "heartbeat_version_mismatch", "inbox_event_accept_follow", "inbox_event_blocked_domain", "inbox_event_delete_actor", "inbox_event_flag", "inbox_event_follow", "inbox_event_ignored", "inbox_event_like", "inbox_event_no_object", "inbox_event_not_an_actor", "inbox_event_reports_rejected", "inbox_event_undo_follow", "inbox_event_undo_like", "inbox_event_update_actor", "interaction_task_ack", "interaction_tasks", "kb_inbox_event", "note", "note_gone", "object", "object_body", "object_body_unsigned", "object_collection_likes", "object_collection_not_found", "object_collection_plus_ones", "object_collection_renditions", "object_collection_replies", "object_collection_replies_page", "object_gone", "object_not_found", "object_rendition", "opinion_objects", "opinion_tasks", "outbox_task_ack", "outbox_task_ack_not_found", "outbox_task_ack_rejected", "outbox_tasks", "portable", "private_blocked", "quote_authorization", "quote_authorization_gone", "quote_event_accept", "quote_event_nobody", "quote_event_request", "quote_note", "quote_tasks", "server_actor_keys", "server_contacts", "server_rules", "source_index", "source_index_unsigned", "timeline_event_announce", "timeline_event_create", "timeline_event_delete", "timeline_event_kb_relay", "timeline_event_mention", "timeline_event_not_public", "timeline_event_private_notice", "timeline_interest"]);
});

Deno.test("portable lookup agrees with the fixture and handles 410 gone and 404", async () => {
  const { api, fake } = client();
  const portFix = fixture("portable");
  assert.deepEqual(await api.portable("did:key:z6MkjiPhkzwUoc1hbLK8EsfUEX43FvYu5Uu58cnVvo5rqTLV", "/ap/actors/116412345678901234"), { state: "found", ...(portFix.response as { kind: "actor" | "note" | "object"; public_id: string; actor_public_id: string }) });
  fake.overrides.set("GET /internal/federation/v1/portable?did=did%3Akey%3Az6MkGone&path=%2Fnotes%2F1", { status: 410, response: { error: "gone", gone_at: 1800000100 } });
  assert.deepEqual(await api.portable("did:key:z6MkGone", "/notes/1"), { state: "gone", gone_at: 1800000100 });
  assert.equal(await api.portable("did:key:z6MkMissing", "/notes/2"), null);
});

Deno.test("config, actor, and key calls agree with the fixtures", async () => {
  const { api, fake } = client();
  assert.deepEqual(await api.config(), fixture("config").response);
  assert.deepEqual(await api.actorByUsername("alice"), fixture("actor_by_username").response);
  assert.deepEqual(await api.actor("116412345678901234"), fixture("actor").response);
  assert.deepEqual(await api.actorKeys("116412345678901234"), fixture("actor_keys").response);
  assert.deepEqual(await api.actorKeys("server"), fixture("server_actor_keys").response);
  assert.deepEqual(fake.calls, ["config", "actor_by_username", "actor", "actor_keys", "server_actor_keys"].map((n) => `GET ${fixture(n).request.path}`));
});

Deno.test("a 404 is null", async () => {
  const { api } = client();
  assert.equal(await api.actorByUsername("suspended_carol"), null);
  assert.equal(await api.actor("316412345678901234"), null);
  assert.equal(await api.actorKeys("316412345678901234"), null);
});

Deno.test("heartbeat agrees with the fixture, and a different major version is an error", async () => {
  const { api } = client();
  const ok = fixture("heartbeat");
  assert.deepEqual(await api.heartbeat(ok.request.body as never), ok.response);
  const mismatch = fixture("heartbeat_version_mismatch");
  await assert.rejects(api.heartbeat(mismatch.request.body as never), (error: InternalApiError) => error.status === 409 && error.code === "contract_version_mismatch");
});

Deno.test("a request outside the time window or with a different key is refused", async () => {
  await assert.rejects(client(fakeClaire(), NOW - 600).api.config(), (error: InternalApiError) => error.status === 401);
  const fake = fakeClaire();
  const other = new InternalApi({ key: new Uint8Array(32), transport: fake.transport, now: () => NOW });
  await assert.rejects(other.config(), (error: InternalApiError) => error.status === 401);
  assert.throws(() => new InternalApi({ key: new Uint8Array(16), transport: fake.transport }));
});

Deno.test("a response outside the sealed shape is an error", async () => {
  for (const change of [{ extra_field: 1 }, { mode: "maybe" }, { federated_actors: "1" }, { trusted_proxies: [1] }, { software: { name: "claire-bible" } }, { limits: {} }, { server_rules_etag: null }, { domain_blocks_etag: '"old"' }]) {
    const { api, fake } = client();
    fake.config = change;
    await assert.rejects(api.config(), ContractError, JSON.stringify(change));
  }
  const { api, fake } = client();
  fake.config = { contract_version: "2.0" };
  await assert.rejects(api.config(), ContractError);
  fake.config = { contract_version: "1.7" };
  assert.equal((await api.config()).contract_version, "1.7");
});

Deno.test("follower pages and the rules for other servers agree with the fixtures", async () => {
  const { api, fake } = client();
  const first = await api.followers("116412345678901234", { limit: 2 });
  assert.deepEqual(first, fixture("followers").response);
  assert.deepEqual(await api.followers("116412345678901234", { limit: 2, maxId: first!.next_max_id! }), fixture("followers_next").response);
  assert.equal(await api.followers("316412345678901234"), null);
  const rules = await api.serverRules();
  assert.deepEqual(rules, fixture("server_rules").response);
  assert.equal(fixture("server_rules").request.path, "/internal/federation/v1/server-rules");
  // The entity tag of the rules is in the config only (contract 1.29).
  assert.equal(typeof (await api.config()).server_rules_etag, "string");
  assert.deepEqual(fake.calls.slice(0, 4), ["followers", "followers_next", "followers_not_found", "server_rules"].map((n) => `GET ${fixture(n).request.path}`));
});

Deno.test("the reports about other servers agree with the fixtures (contract 1.29)", async () => {
  const { api, fake } = client();
  const contacts = fixture("server_contacts");
  assert.deepEqual(await api.serverContacts((contacts.request.body as { contacts: ServerContact[] }).contacts), contacts.response);
  const results = fixture("delivery_results");
  assert.deepEqual(await api.deliveryResults((results.request.body as { results: DeliveryResult[] }).results), results.response);
  const gone = fixture("delivery_gone");
  assert.equal(await api.deliveryGone(gone.request.body as unknown as DeliveryGone), (gone.response as { removed_followers: number }).removed_followers);
  const privateBlocked = fixture("private_blocked");
  assert.deepEqual(await api.privateBlocked((privateBlocked.request.body as { events: PrivateBlockedItem[] }).events), privateBlocked.response);
  assert.deepEqual(fake.calls, ["server_contacts", "delivery_results", "delivery_gone", "private_blocked"].map((n) => `POST ${fixture(n).request.path}`));
});

Deno.test("each inbox event gets the decision of its fixture", async () => {
  const { api } = client();
  for (const name of fixtureNames().filter((n) => n.startsWith("inbox_event_"))) {
    const fx = fixture(name);
    assert.deepEqual(await api.inboxEvent(fx.request.body as InboxEvent), fx.response, name);
  }
  assert.deepEqual(await api.inboxEvent(fixture("inbox_event_follow").request.body as InboxEvent), { decision: "accepted", reply: "accept", reason: null });
});

Deno.test("an inbox event without a decision is an error", async () => {
  const { api, fake } = client();
  const event = fixture("inbox_event_follow").request.body as InboxEvent;
  // The fake has no fixture for this body. A 404 is not a decision.
  await assert.rejects(api.inboxEvent({ ...event, event_id: "https://remote.example/activities/unknown" }), (error: InternalApiError) => error.status === 404);
  fake.failStatus = 503;
  await assert.rejects(api.inboxEvent(event), (error: InternalApiError) => error.status === 503);
});

Deno.test("client tasks, their acknowledgement, and the following pages agree with the fixtures (contract 1.40)", async () => {
  const { api, fake } = client();
  assert.deepEqual(await api.clientTasks(10), (fixture("client_tasks").response as { tasks: unknown }).tasks);
  const body = fixture("client_task_ack").request.body as { actor: Parameters<typeof api.ackClientTask>[3] };
  assert.equal(await api.ackClientTask(1, "handed_off", null, body.actor), "handed_off");
  assert.equal(await api.ackClientTask(999, "rejected", "actor_not_found"), null);
  assert.deepEqual(await api.following("116412345678901234"), fixture("following").response);
  fake.overrides.set("GET /internal/federation/v1/actors/116412345678901234/following?limit=2&max_id=5", {
    status: 200,
    response: { public_id: "116412345678901234", total: 3, items: [{ id: "4", actor_iri: "https://remote.example/users/erin" }, { id: "3", actor_iri: "https://remote.example/users/dan" }], next_max_id: "3" },
  });
  assert.deepEqual(await api.following("116412345678901234", { limit: 2, maxId: "5" }), {
    public_id: "116412345678901234",
    total: 3,
    items: [{ id: "4", actor_iri: "https://remote.example/users/erin" }, { id: "3", actor_iri: "https://remote.example/users/dan" }],
    next_max_id: "3",
  });
  fake.overrides.set("GET /internal/federation/v1/actors/116412345678901234/following?limit=1", { status: 200, response: { public_id: "116412345678901234", total: 1 } });
  await assert.rejects(api.following("116412345678901234", { limit: 1 }), ContractError);
  assert.equal(await api.following("316412345678901234"), null);
  assert.equal(fake.calls[0], `GET ${fixture("client_tasks").request.path}`);
});

Deno.test("the timeline interest and each timeline event agree with the fixtures (unit FP4-4)", async () => {
  const { fake, api } = client();
  assert.deepEqual(await api.timelineInterest("https://remote.example/users/dan"), fixture("timeline_interest").response);
  assert.equal(fake.calls[0], `GET ${fixture("timeline_interest").request.path}`);
  for (const name of fixtureNames().filter((n) => n.startsWith("timeline_event_"))) {
    assert.deepEqual(await api.timelineEvent(fixture(name).request.body as TimelineEvent), fixture(name).response, name);
  }
  fake.timelineDecision = { decision: "accepted", reason: null };
  await assert.rejects(api.timelineEvent(fixture("timeline_event_create").request.body as TimelineEvent), ContractError);
});

Deno.test("the thread fetch tasks and the context objects agree with the fixtures (contract 1.5)", async () => {
  const { api, fake } = client();
  assert.deepEqual(await api.contextTasks(2), (fixture("context_tasks").response as { tasks: unknown }).tasks);
  const body = fixture("context_objects").request.body as { task_id: number; objects: Parameters<typeof api.contextObjects>[1] };
  assert.deepEqual(await api.contextObjects(body.task_id, body.objects), fixture("context_objects").response);
  // Claire has no such task that waits: 404.
  assert.equal(await api.contextObjects(999, []), null);
  assert.deepEqual(fake.calls.slice(0, 2), [`GET ${fixture("context_tasks").request.path}`, `POST ${fixture("context_objects").request.path}`]);
});

Deno.test("outbox tasks, acknowledgements, objects, and the outbox collection agree with the fixtures", async () => {
  const { api, fake } = client();
  assert.deepEqual(await api.outboxTasks(10), (fixture("outbox_tasks").response as { tasks: unknown }).tasks);
  assert.equal(await api.ackOutboxTask(1, "handed_off"), "handed_off");
  assert.equal(await api.ackOutboxTask(2, "rejected", "object_gone"), "rejected");
  assert.equal(await api.ackOutboxTask(999, "handed_off"), null);

  assert.deepEqual(await api.object("816412345678901234"), { state: "found", record: fixture("object").response });
  // A deleted object is not an absent object: the sidecar must answer 410 for it.
  assert.deepEqual(await api.object("816412345678901239"), { state: "gone", gone_at: 1800000330 });
  assert.equal(await api.object("816412345678901999"), null);

  assert.deepEqual(await api.actorOutbox("116412345678901234", { limit: 1 }), fixture("actor_outbox").response);
  // A purged actor (unit FP3-4).
  assert.deepEqual(await api.actorResult("916412345678901234"), { state: "gone", gone_at: 1800000350.0 });
  assert.equal(await api.actor("916412345678901234"), null);
  assert.deepEqual(await api.actorResult("116412345678901234"), { state: "found", record: fixture("actor").response });
  assert.equal(await api.actorResult("316412345678901234"), null);
  assert.equal(await api.actorOutbox("316412345678901234"), null);
  assert.equal(fake.calls[0], `GET ${fixture("outbox_tasks").request.path}`);

  fake.overrides.set(`GET ${fixture("outbox_tasks").request.path}`, { status: 200, response: { tasks: [{ id: 19, kind: "move", actor_public_id: "116412345678901234", object_public_id: null, created_at: 1800000360.0, lease_until: 1800000700.0 }] } });
  const moveTasks = await api.outboxTasks(10);
  assert.equal(moveTasks[0].kind, "move");
  fake.overrides.delete(`GET ${fixture("outbox_tasks").request.path}`);
  fake.failStatus = 500;
  await assert.rejects(api.object("816412345678901234"), (error: InternalApiError) => error.status === 500);
  await assert.rejects(api.outboxTasks(), (error: InternalApiError) => error.status === 500);
});

Deno.test("the structured and Lane B collections of an own object agree with the fixtures (contract 1.30)", async () => {
  const { api, fake } = client();
  assert.deepEqual(await api.structuredObjectCollection("816412345678901234", "replies"), fixture("object_collection_replies").response);
  assert.deepEqual(await api.structuredObjectCollection("816412345678901234", "replies", "1"), fixture("object_collection_replies_page").response);
  assert.deepEqual(await api.structuredObjectCollection("816412345678901234", "likes"), fixture("object_collection_likes").response);
  // An object that is not public now has no collection.
  assert.equal(await api.structuredObjectCollection("816412345678901239", "replies"), null);
  assert.deepEqual(await api.actorFeatured("116412345678901234"), fixture("actor_featured").response);
  assert.deepEqual(await api.actorFeaturedTags("116412345678901234"), fixture("actor_featured_tags").response);
  assert.deepEqual(fake.calls, ["object_collection_replies", "object_collection_replies_page", "object_collection_likes", "object_collection_not_found", "actor_featured", "actor_featured_tags"].map((n) => `GET ${fixture(n).request.path}`));
  // The shape is sealed: an answer with one more key is an error.
  fake.overrides.set(`GET ${fixture("object_collection_likes").request.path}`, { status: 200, response: { ...(fixture("object_collection_likes").response as object), extra: 1 } });
  await assert.rejects(api.structuredObjectCollection("816412345678901234", "likes"));
});

Deno.test("rendition objects, the collection of the renditions, and the body agree with the fixtures (contract 1.20)", async () => {
  const { api, fake } = client();
  assert.deepEqual(await api.object("816412345678901260"), { state: "found", record: fixture("object_rendition").response });
  const document = (name: string) => (fixture(name).response as { document: unknown }).document;
  assert.deepEqual(await api.objectCollection("816412345678901234", "renditions", {}), document("object_collection_renditions"));
  assert.deepEqual(await api.renditionBody("816412345678901260", "https://remote.example/ap/actors/server"), document("object_body"));
  // Without a verified signature Claire gives no body.
  assert.equal(await api.renditionBody("816412345678901260", undefined), null);
  assert.deepEqual(fake.calls, ["object_rendition", "object_collection_renditions", "object_body", "object_body_unsigned"].map((n) => `GET ${fixture(n).request.path}`));
});

Deno.test("the +1 counts of a rendition object agree with the fixtures (contract 1.22)", async () => {
  const { api } = client();
  assert.deepEqual(await api.objectCollection("816412345678901260", "plus-ones", {}), (fixture("object_collection_plus_ones").response as { document: unknown }).document);
});

Deno.test("the fills after a follow agree with the fixtures (contract 1.24)", async () => {
  const { api, fake } = client();
  assert.deepEqual(await api.fillTasks(2), (fixture("fill_tasks").response as { tasks: unknown }).tasks);
  const body = fixture("fill_objects").request.body as { task_id: number; objects: TimelineObject[]; done: boolean };
  assert.deepEqual(await api.fillObjects(body.task_id, body.objects, body.done), fixture("fill_objects").response);
  assert.deepEqual(fake.calls, ["GET /internal/federation/v1/fill-tasks?limit=2", "POST /internal/federation/v1/fill-objects"]);
});

Deno.test("the fetches of opinions agree with the fixtures (contract 1.28)", async () => {
  const { api, fake } = client();
  assert.deepEqual(await api.opinionTasks(2), (fixture("opinion_tasks").response as { tasks: unknown }).tasks);
  const body = fixture("opinion_objects").request.body as { task_id: number; objects: OpinionObject[]; gone: string[]; done: boolean };
  assert.deepEqual(await api.opinionObjects(body.task_id, body.objects, body.gone, body.done), fixture("opinion_objects").response);
  assert.deepEqual(fake.calls, ["GET /internal/federation/v1/opinion-tasks?limit=2", "POST /internal/federation/v1/opinion-objects"]);

  // The opinion task shape is sealed: missing or invalid ancestor_start fails validation.
  const baseTask = (fixture("opinion_tasks").response as { tasks: Record<string, unknown>[] }).tasks[0];
  fake.overrides.set("GET /internal/federation/v1/opinion-tasks?limit=2", { status: 200, response: { tasks: [{ ...baseTask, ancestor_start: 123 }] } });
  await assert.rejects(api.opinionTasks(2), ContractError);
  const withoutAncestorStart = { ...baseTask };
  delete withoutAncestorStart.ancestor_start;
  fake.overrides.set("GET /internal/federation/v1/opinion-tasks?limit=2", { status: 200, response: { tasks: [withoutAncestorStart] } });
  await assert.rejects(api.opinionTasks(2), ContractError);
});

Deno.test("the source index agrees with the fixtures (contract 1.21)", async () => {
  const { api, fake } = client();
  const document = (name: string) => (fixture(name).response as { document: unknown }).document;
  assert.deepEqual(await api.sourceIndex("c29fa68b67e1bf5c1e79f6a5129d9df583f0a5179b256ef98d1eb7e18be3f2e3", "https://remote.example/ap/actors/server"), document("source_index"));
  assert.equal(await api.sourceIndex("c29fa68b67e1bf5c1e79f6a5129d9df583f0a5179b256ef98d1eb7e18be3f2e3", undefined), null);
  assert.deepEqual(fake.calls, ["source_index", "source_index_unsigned"].map((n) => `GET ${fixture(n).request.path}`));
});

Deno.test("notes, interaction tasks, and their acknowledgement agree with the fixtures (contract 1.6)", async () => {
  const { api, fake } = client();
  assert.deepEqual(await api.note("816412345678901240"), { state: "found", record: fixture("note").response });
  // A deleted note is not an absent note: the sidecar must answer 410 for it.
  assert.deepEqual(await api.note("816412345678901241"), { state: "gone", gone_at: 1800000380 });
  assert.equal(await api.note("816412345678901999"), null);
  assert.deepEqual(await api.interactionTasks(10), (fixture("interaction_tasks").response as { tasks: unknown }).tasks);
  const body = fixture("interaction_task_ack").request.body as { mentions: Parameters<typeof api.ackInteractionTask>[3] };
  assert.equal(await api.ackInteractionTask(10, "handed_off", null, body.mentions), "handed_off");
  assert.equal(await api.ackInteractionTask(999, "rejected", "note_gone"), null);
  assert.deepEqual(fake.interactionAcks[0], { id: 10, ...(fixture("interaction_task_ack").request.body as object) });
  fake.overrides.set(`GET ${fixture("note").request.path}`, { status: 200, response: { ...fixture("note").response, quote_of: null } });
  await assert.rejects(api.note("816412345678901240"), ContractError);
});

Deno.test("quote tasks, the quoting note, authorizations, and quote events agree with the fixtures (contract 1.7)", async () => {
  const { api, fake } = client();
  assert.deepEqual(await api.interactionTasks(5), (fixture("quote_tasks").response as { tasks: unknown }).tasks);
  assert.deepEqual(await api.note("816412345678901242"), { state: "found", record: fixture("quote_note").response });
  assert.deepEqual(await api.quoteAuthorization("1"), { state: "found", record: fixture("quote_authorization").response });
  // A revoked authorization is not an absent one: the sidecar must answer 410 for it.
  assert.deepEqual(await api.quoteAuthorization("2"), { state: "gone", gone_at: 1800000392 });
  assert.equal(await api.quoteAuthorization("99"), null);
  for (const name of ["quote_event_request", "quote_event_nobody", "quote_event_accept"]) {
    const fx = fixture(name);
    assert.deepEqual(await api.quoteEvent(fx.request.body as QuoteEvent), fx.response, name);
  }
  assert.equal(fake.quoteEvents.length, 3);
  // An event without a decision is an error: the inbox queue tries again.
  await assert.rejects(api.quoteEvent({ ...(fixture("quote_event_request").request.body as QuoteEvent), event_id: "https://remote.example/other" }), (error: InternalApiError) => error.status === 404);
  fake.quoteDecision = { decision: "accepted", reason: "maybe", state: null };
  await assert.rejects(api.quoteEvent(fixture("quote_event_request").request.body as QuoteEvent), ContractError);
  fake.overrides.set(`GET ${fixture("quote_authorization").request.path}`, { status: 200, response: { ...fixture("quote_authorization").response, quoting_object: {} } });
  await assert.rejects(api.quoteAuthorization("1"), ContractError);
});

Deno.test("a server error is an error, not an absent actor", async () => {
  const { api, fake } = client();
  assert.equal(CONTRACT_VERSION, "1.42");
  const authzFx = fixture("authorize_object");
  const authzReq = authzFx.request.body as { object_public_id: string; signer_actor_iri: string };
  assert.deepEqual(await api.authorizeObject(authzReq.object_public_id, authzReq.signer_actor_iri), authzFx.response);
  const kbFx = fixture("kb_inbox_event");
  assert.deepEqual(await api.kbInboxEvents(kbFx.request.body as Parameters<typeof api.kbInboxEvents>[0]), kbFx.response);
  const badActor = { ...fixture("actor").response, fields: [{ name: "Site", value: 123 }] };
  fake.overrides.set(`GET ${fixture("actor").request.path}`, { status: 200, response: badActor });
  await assert.rejects(api.actor("116412345678901234"), ContractError);
  fake.overrides.set(`GET ${fixture("actor").request.path}`, { status: 200, response: { ...fixture("actor").response, hide_collections: "no" } });
  await assert.rejects(api.actor("116412345678901234"), ContractError);
  const withoutHide = { ...(fixture("actor").response as Record<string, unknown>) };
  delete withoutHide.hide_collections;
  fake.overrides.set(`GET ${fixture("actor").request.path}`, { status: 200, response: withoutHide });
  await assert.rejects(api.actor("116412345678901234"), ContractError);
  fake.overrides.delete(`GET ${fixture("actor").request.path}`);
  const badNote = { ...fixture("note").response, attachments: [{ kind: "image", url: "https://claire.example.com/media/1.png", media_type: "image/png", name: null, width: 100, height: 100, blurhash: null, focal_point: [0.5], poster_url: null, duration: null, digest_multibase: null, poster_digest_multibase: null }] };
  fake.overrides.set(`GET ${fixture("note").request.path}`, { status: 200, response: badNote });
  await assert.rejects(api.note("816412345678901240"), ContractError);
  const badKindNote = { ...fixture("note").response, attachments: [{ kind: "bad", url: "https://claire.example.com/media/1.png", media_type: "image/png", name: null, width: 100, height: 100, blurhash: null, focal_point: null, poster_url: null, duration: null, digest_multibase: null, poster_digest_multibase: null }] };
  fake.overrides.set(`GET ${fixture("note").request.path}`, { status: 200, response: badKindNote });
  await assert.rejects(api.note("816412345678901240"), ContractError);
  const badPollNote = { ...fixture("note").response, poll: { multiple: false, options: [{ title: "A", votes_count: -1 }], voters_count: 0, closed_at: null, closed: false } };
  fake.overrides.set(`GET ${fixture("note").request.path}`, { status: 200, response: badPollNote });
  await assert.rejects(api.note("816412345678901240"), ContractError);
  fake.overrides.delete(`GET ${fixture("note").request.path}`);
  fake.overrides.set(`GET ${fixture("client_tasks").request.path}`, { status: 200, response: { tasks: [{ id: 9, kind: "vote", actor_public_id: "116412345678901234", target: "https://remote.example/users/carol", following_id: null, object_iris: ["https://remote.example/notes/poll-1"], content: "Red", created_at: 1800000360.0, lease_until: 1800000700.0 }] } });
  const voteTasks = await api.clientTasks(10);
  assert.equal(voteTasks[0].kind, "vote");
  fake.overrides.delete(`GET ${fixture("client_tasks").request.path}`);
  fake.overrides.delete(`GET ${fixture("note").request.path}`);
  fake.timelineDecision = { decision: "accepted", reason: null, items: 1, notices: [] };
  await assert.rejects(api.timelineEvent(fixture("timeline_event_create").request.body as TimelineEvent), ContractError);
  fake.timelineDecision = null;
  fake.overrides.set(`GET ${fixture("client_tasks").request.path}`, { status: 200, response: { tasks: [{ id: 1, kind: "block", actor_public_id: "116412345678901234", target: "https://remote.example/users/carol", following_id: "1", created_at: 1800000360.0, lease_until: 1800000700.0 }] } });
  await assert.rejects(api.clientTasks(10), ContractError);
  fake.overrides.delete(`GET ${fixture("client_tasks").request.path}`);
  fake.overrides.set(`GET ${fixture("outbox_tasks").request.path}`, { status: 200, response: { tasks: [{ id: 19, kind: "move", actor_public_id: "116412345678901234", object_public_id: null, created_at: 1800000360.0, lease_until: 1800000700.0 }] } });
  const moveTasks = await api.outboxTasks(10);
  assert.equal(moveTasks[0].kind, "move");
  fake.overrides.delete(`GET ${fixture("outbox_tasks").request.path}`);
  fake.failStatus = 500;
  await assert.rejects(api.actor("116412345678901234"), (error: InternalApiError) => error.status === 500);
});

Deno.test("hashlinkMedia signs GET/HEAD/Range requests and handles 200, 206, 404, and 500", async () => {
  const digest = "zQmRN6wdp1S2A5EtjW9A3M1vKSBuQQGcgvuhoMUoEz4iiT5";
  const body = new TextEncoder().encode("hello");
  const seen: { method: string; path: string; range: string | null }[] = [];
  const api = new InternalApi({
    key: KEY,
    now: () => NOW,
    transport: (request) => {
      const url = new URL(request.url);
      seen.push({ method: request.method, path: url.pathname, range: request.headers.get("range") });
      if (url.pathname.endsWith("/missing")) return Promise.resolve(Response.json({ error: "not_found" }, { status: 404 }));
      if (url.pathname.endsWith("/boom")) return Promise.resolve(Response.json({ error: "backend_failed" }, { status: 500 }));
      if (request.headers.get("range") === "bytes=0-1") {
        return Promise.resolve(new Response(body.subarray(0, 2), { status: 206, headers: { "content-type": "image/png", "content-length": "2", "content-range": "bytes 0-1/5" } }));
      }
      return Promise.resolve(new Response(request.method === "HEAD" ? null : body, { status: 200, headers: { "content-type": "image/png", "content-length": "5" } }));
    },
  });
  const ok = await api.hashlinkMedia(digest, "GET");
  assert.ok(ok !== null);
  assert.deepEqual(new Uint8Array(await ok.arrayBuffer()), body);
  const partial = await api.hashlinkMedia(digest, "GET", "bytes=0-1");
  assert.equal(partial?.status, 206);
  assert.deepEqual(new Uint8Array(await partial!.arrayBuffer()), body.subarray(0, 2));
  const head = await api.hashlinkMedia(digest, "HEAD");
  assert.equal(head?.status, 200);
  await head?.body?.cancel();
  assert.equal(await api.hashlinkMedia("missing", "GET"), null);
  await assert.rejects(api.hashlinkMedia("boom", "GET"), (error: InternalApiError) => error.status === 500 && error.code === "backend_failed");
  assert.deepEqual(seen.slice(0, 3), [
    { method: "GET", path: `/internal/federation/v1/hashlink/${digest}`, range: null },
    { method: "GET", path: `/internal/federation/v1/hashlink/${digest}`, range: "bytes=0-1" },
    { method: "HEAD", path: `/internal/federation/v1/hashlink/${digest}`, range: null },
  ]);
});

Deno.test("Contract 1.42 accepts unlisted note visibility and exports version 1.42", async () => {
  assert.equal(CONTRACT_VERSION, "1.42");
  const { api, fake } = client();
  const unlistedNote = { ...fixture("note").response, visibility: "unlisted" };
  fake.overrides.set(`GET ${fixture("note").request.path}`, { status: 200, response: unlistedNote });
  const record = await api.note("816412345678901240");
  assert.equal(record?.state, "found");
  if (record?.state === "found") assert.equal(record.record.visibility, "unlisted");
});

Deno.test("agent actor, scribe delivery, and scribe inbound check calls validate sealed shapes", async () => {
  const { api, fake } = client();
  const agentPayload = {
    public_id: "716412345678901234",
    handle_local: "reviewer.alice",
    display_name: "Alice Reviewer",
    owner_public_id: "116412345678901234",
    owner_username: "alice",
    model_name: "claude-sonnet",
    client_kind: "claude_code",
    persona_summary: "Critical source verifier",
    status: "active",
    created_at: 1800000000.0,
    updated_at: 1800000050.0,
    fields: [{ name: "Owner", value: "@alice" }, { name: "Model", value: "claude-sonnet" }],
  };
  fake.overrides.set("GET /internal/federation/v1/agents/716412345678901234", { status: 200, response: agentPayload });
  fake.overrides.set("GET /internal/federation/v1/agents/by-handle/reviewer.alice", { status: 200, response: agentPayload });
  assert.deepEqual(await api.agentActor("716412345678901234"), agentPayload);
  assert.deepEqual(await api.agentActorByHandle("reviewer.alice"), agentPayload);
  assert.equal(await api.agentActor("999"), null);

  fake.overrides.set("GET /internal/federation/v1/agents/716412345678901234", { status: 200, response: { ...agentPayload, extra: true } });
  await assert.rejects(api.agentActor("716412345678901234"), ContractError);

  const deliveryPayload = {
    kind: "scribe_entry",
    federation_scope: "external_allowed",
    scribe_state: "active",
    visibility: "public",
    kb_number: "916412345678901234",
    kb_actor_iri: "https://claire.example.com/ap/kb/916412345678901234",
    followers: [{ actor_iri: "https://remote.example/users/u1", inbox_iri: "https://remote.example/users/u1/inbox", shared_inbox_iri: "https://remote.example/inbox" }],
  };
  fake.overrides.set("GET /internal/federation/v1/scribe-delivery/816412345678901240", { status: 200, response: deliveryPayload });
  assert.deepEqual(await api.scribeDelivery("816412345678901240"), deliveryPayload);

  fake.overrides.set("POST /internal/federation/v1/scribe-inbound-check", { status: 200, response: { allowed: false, reason: "scribe_external_disabled" } });
  assert.deepEqual(await api.scribeInboundCheck({ target_kind: "object", target_id: "816412345678901240", signer_actor_iri: "https://remote.example/users/u1", activity_type: "Create" }), { allowed: false, reason: "scribe_external_disabled" });
});

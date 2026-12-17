// Timeline events of the sidecar (unit FP4-4): the normal form of a remote object, the public rule, the fetch of an announced object, the parent chain of a reply, and the activities that stay inbox events.
// All servers are in this process. The remote servers are a key pair, actor documents, and a table of object documents that the fetch of this file gives.

import assert from "node:assert/strict";
import { generateCryptoKeyPair, MemoryKvStore, signObject, signRequest } from "@fedify/fedify";
import { type Activity, Announce, Audio, Collection, Create, CryptographicKey, Delete, Document, Endpoints, Image, LanguageString, Like, Mention, Multikey, Note, Page, Person, PUBLIC_COLLECTION, Question, QuoteAuthorization, Undo, Update, Video } from "@fedify/fedify/vocab";
import { InternalApi } from "../src/internal_api.ts";
import { didKeyMaterialFromPair, signIfPortable } from "../src/portable.ts";
import { Sidecar } from "../src/sidecar.ts";
import { CONTENT_MAX_BYTES, MAX_ATTACHMENTS, normalObject, postLanguage } from "../src/timeline.ts";
import { fakeClaire, fixture, KEY } from "./fixtures.ts";

const ORIGIN = "https://claire.example.com";
const AS2 = "application/activity+json";
const DAN = "https://remote.example/users/dan";
const BOB = "https://remote.example/users/bob";
const ERIN = "https://forum.example/users/erin";
const PUBLISHED = Temporal.Instant.fromEpochMilliseconds(1_800_000_390_000);

const IGNORED = { decision: "ignored", reply: null, reason: "unsupported_type" };

const remoteKeys = await generateCryptoKeyPair("RSASSA-PKCS1-v1_5");

async function remoteActor(iri: string): Promise<unknown> {
  const actor = new Person({
    id: new URL(iri),
    preferredUsername: iri.split("/").pop(),
    inbox: new URL(`${iri}/inbox`),
    endpoints: new Endpoints({ sharedInbox: new URL(`${new URL(iri).origin}/inbox`) }),
    publicKey: new CryptographicKey({ id: new URL(`${iri}#main-key`), owner: new URL(iri), publicKey: remoteKeys.publicKey }),
  });
  return await actor.toJsonLd();
}

function setup() {
  const fake = fakeClaire();
  const api = new InternalApi({ key: KEY, transport: fake.transport, now: () => fake.now });
  const sidecar = new Sidecar({ api, kv: new MemoryKvStore(), now: () => fake.now });
  // The object documents of the remote servers. A GET of another address gives an actor document.
  const objects = new Map<string, unknown>();
  const fetched: string[] = [];
  // The deliveries of the sidecar to the inboxes of the remote servers (unit FP4-8: the automatic notice).
  const deliveries: { url: string; body: Record<string, unknown> }[] = [];
  const realFetch = globalThis.fetch;
  globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const request = new Request(input, init);
    if (request.method === "POST") {
      deliveries.push({ url: request.url, body: JSON.parse(await request.text()) });
      return new Response(null, { status: 202 });
    }
    const url = request.url.split("#")[0];
    fetched.push(url);
    if (url.endsWith("/missing")) return new Response("Not Found", { status: 404 });
    return new Response(JSON.stringify(objects.get(url) ?? await remoteActor(url)), { headers: { "content-type": AS2 } });
  };
  const post = async (activity: Activity, path = "/ap/inbox") => {
    const document = await activity.toJsonLd() as Record<string, unknown>;
    const request = await signRequest(new Request(`${ORIGIN}${path}`, { method: "POST", headers: { "content-type": AS2 }, body: JSON.stringify(document) }), remoteKeys.privateKey, new URL(`${document.actor}#main-key`));
    const response = await sidecar.handle(request);
    await response.body?.cancel();
    return response.status;
  };
  const add = async (object: Note | Page) => objects.set(object.id!.href, await object.toJsonLd());
  return { fake, sidecar, post, add, objects, fetched, deliveries, restore: () => (globalThis.fetch = realFetch) };
}

function note(id: string, author: string, values: Record<string, unknown> = {}): Note {
  return new Note({ id: new URL(id), attribution: new URL(author), content: "<p>text</p>", to: PUBLIC_COLLECTION, cc: new URL(`${author}/followers`), ...values });
}

function withActorProfile(event: Record<string, unknown>, handle: string): Record<string, unknown> {
  const actor = event.actor as Record<string, unknown>;
  return {
    ...event,
    actor: {
      ...actor,
      profile: { handle, name: null, actor_type: "Person", url: null, icon: null, image: null, locked: false, indexable: false, gateways: [] },
    },
  };
}

function withTimelineActorDefaults(actor: unknown): unknown {
  if (typeof actor !== "object" || actor === null) return actor;
  return { ...(actor as Record<string, unknown>), icon: null, url: null, type: "Person", locked: false, gateways: [] };
}

function withTimelineProfiles(event: Record<string, unknown>, handle: string): Record<string, unknown> {
  const obj = event.object as Record<string, unknown> | null;
  return {
    ...withActorProfile(event, handle),
    announced_by: event.announced_by === null ? null : withTimelineActorDefaults(event.announced_by),
    object: obj === null ? null : { ...obj, author: withTimelineActorDefaults(obj.author) },
  };
}

// The Note of the timeline_event_create fixture.
function fixtureNote(): Note {
  return note("https://remote.example/notes/1", DAN, {
    url: new URL("https://remote.example/@dan/1"),
    content: new LanguageString("<p>Hello from Dan</p>", "en"),
    published: PUBLISHED,
    attachments: [new Document({ url: new URL("https://remote.example/media/1.png"), mediaType: "image/png", name: "alt text", width: 800, height: 600 })],
    contexts: [new URL("https://remote.example/contexts/1")],
  });
}

Deno.test("a public Create from a followed actor goes to Claire as the timeline event of the contract fixture", async () => {
  const { fake, sidecar, post, fetched, restore } = setup();
  try {
    await post(new Create({ id: new URL("https://remote.example/activities/201"), actor: new URL(DAN), object: fixtureNote(), to: PUBLIC_COLLECTION }));
    assert.deepEqual(fake.timelineEvents, [withTimelineProfiles(fixture("timeline_event_create").request.body as Record<string, unknown>, "@dan@remote.example")]);
    assert.deepEqual(fake.events, []);
    assert.deepEqual(sidecar.counters, { accepted: 1, rejected: 0, ignored: 0, blocked: 0, dropped: 0 });
    // The attachment is not fetched: the viewer gets media through the proxy of Claire only.
    assert.ok(!fetched.some((url) => url.includes("/media/")));
  } finally {
    restore();
  }
});

Deno.test("an Announce from a followed actor fetches the object and its author, and the event has the announcer", async () => {
  const { fake, post, add, fetched, restore } = setup();
  try {
    await add(new Page({ id: new URL("https://forum.example/post/42"), url: new URL("https://forum.example/post/42"), attribution: new URL(ERIN), name: "Forum post", content: "<p>A forum post</p>", published: PUBLISHED, to: PUBLIC_COLLECTION }));
    await post(new Announce({ id: new URL("https://remote.example/activities/202"), actor: new URL(DAN), object: new URL("https://forum.example/post/42"), to: PUBLIC_COLLECTION }));
    assert.deepEqual(fake.timelineEvents, [withTimelineProfiles(fixture("timeline_event_announce").request.body as Record<string, unknown>, "@dan@remote.example")]);
    assert.ok(fetched.includes("https://forum.example/post/42") && fetched.includes(ERIN));
  } finally {
    restore();
  }
});

Deno.test("an object that is not public goes to Claire with its classified visibility", async () => {
  const { fake, sidecar, post, restore } = setup();
  try {
    const secret = new Note({
      id: new URL("https://remote.example/notes/3"),
      url: new URL("https://remote.example/@dan/3"),
      attribution: new URL(DAN),
      content: new LanguageString("<p>Followers-only from Dan</p>", "en"),
      published: Temporal.Instant.fromEpochMilliseconds(1_800_000_391_000),
      to: new URL(`${DAN}/followers`),
    });
    await post(new Create({ id: new URL("https://remote.example/activities/203"), actor: new URL(DAN), object: secret, to: new URL(`${DAN}/followers`) }));
    assert.deepEqual(fake.timelineEvents, [withTimelineProfiles(fixture("timeline_event_not_public").request.body as Record<string, unknown>, "@dan@remote.example")]);
    assert.equal(sidecar.counters.accepted, 1);
  } finally {
    restore();
  }
});

Deno.test("a Delete of an object and an Undo(Announce) are timeline events without an object", async () => {
  const { fake, post, restore } = setup();
  try {
    await post(new Delete({ id: new URL("https://remote.example/activities/204"), actor: new URL(DAN), object: new URL("https://remote.example/notes/4") }));
    assert.deepEqual(fake.timelineEvents, [withTimelineProfiles(fixture("timeline_event_delete").request.body as Record<string, unknown>, "@dan@remote.example")]);
    fake.timelineDecision = { decision: "accepted", reason: null, items: 1, notices: [], forward_actor_public_ids: [] };
    const announce = new Announce({ id: new URL("https://remote.example/activities/202"), actor: new URL(DAN), object: new URL("https://forum.example/post/42") });
    await post(new Undo({ id: new URL("https://remote.example/activities/205"), actor: new URL(DAN), object: announce }));
    const undo = fake.timelineEvents[1];
    assert.deepEqual([undo.type, undo.object_iri, undo.public, undo.object], ["Undo", "https://forum.example/post/42", null, null]);
    assert.deepEqual(fake.events, []);
  } finally {
    restore();
  }
});

Deno.test("an actor that no account follows gets no fetch: the activity stays an inbox event", async () => {
  const { fake, post, fetched, restore } = setup();
  try {
    fake.decision = IGNORED;
    await post(new Announce({ id: new URL("https://remote.example/activities/210"), actor: new URL(BOB), object: new URL("https://forum.example/post/42") }));
    await post(new Create({ id: new URL("https://remote.example/activities/211"), actor: new URL(BOB), object: note("https://remote.example/notes/11", BOB, { replyTarget: new URL("https://forum.example/post/42") }) }));
    assert.deepEqual(fake.timelineEvents, []);
    assert.deepEqual(fake.events.map((e) => e.type), ["Announce", "Create"]);
    assert.ok(!fetched.some((url) => url.startsWith("https://forum.example/")));
  } finally {
    restore();
  }
});

Deno.test("a reply brings its parent chain, nearest first, within the depth of Claire, and the chain stops at a parent that is not public", async () => {
  const { fake, post, add, restore } = setup();
  try {
    fake.timelineDecision = { decision: "accepted", reason: null, items: 1, notices: [], forward_actor_public_ids: [] };
    fake.followed.add(BOB);
    await add(note("https://forum.example/c/3", ERIN, { replyTarget: new URL("https://forum.example/c/2") }));
    await add(note("https://forum.example/c/2", ERIN, { replyTarget: new URL("https://forum.example/c/1") }));
    await add(note("https://forum.example/c/1", ERIN, { replyTarget: new URL("https://forum.example/c/0") }));
    await add(new Note({ id: new URL("https://forum.example/c/0"), attribution: new URL(ERIN), content: "<p>private root</p>", to: new URL(`${ERIN}/followers`) }));
    const reply = (id: string) => new Create({ id: new URL(`https://remote.example/activities/${id}`), actor: new URL(BOB), object: note(`https://remote.example/notes/${id}`, BOB, { replyTarget: new URL("https://forum.example/c/3") }) });

    await post(reply("220"));
    const parents = (index: number) => (fake.timelineEvents[index].parents as { object_iri: string; in_reply_to: string; author: { handle: string } }[]);
    assert.deepEqual(parents(0).map((p) => p.object_iri), ["https://forum.example/c/3", "https://forum.example/c/2", "https://forum.example/c/1"]);
    assert.equal(parents(0)[0].author.handle, "@erin@forum.example");
    assert.ok(!JSON.stringify(fake.timelineEvents).includes("private root"));

    fake.context = { context_fetch: "on", context_depth: 1 };
    await post(reply("221"));
    assert.deepEqual(parents(1).map((p) => p.object_iri), ["https://forum.example/c/3"]);

    fake.context = { context_fetch: "off", context_depth: 5 };
    await post(reply("222"));
    assert.deepEqual(parents(2), []);
    assert.equal((fake.timelineEvents[2].object as { in_reply_to: string }).in_reply_to, "https://forum.example/c/3");
  } finally {
    restore();
  }
});

Deno.test("an object of another author, a body above the limit, and an announced object that is not available make no event", async () => {
  const { fake, sidecar, post, restore } = setup();
  try {
    fake.decision = IGNORED;
    await post(new Create({ id: new URL("https://remote.example/activities/230"), actor: new URL(DAN), object: note("https://remote.example/notes/30", BOB) }));
    await post(new Create({ id: new URL("https://remote.example/activities/231"), actor: new URL(DAN), object: note("https://remote.example/notes/31", DAN, { content: "x".repeat(CONTENT_MAX_BYTES + 1) }) }));
    assert.deepEqual(fake.timelineEvents, []);
    assert.equal(sidecar.counters.dropped, 2);
    // An object that the remote server does not give is not a post: the activity stays an inbox event, and Claire ignores it.
    await post(new Announce({ id: new URL("https://remote.example/activities/232"), actor: new URL(DAN), object: new URL("https://forum.example/missing") }));
    assert.deepEqual(fake.timelineEvents, []);
    assert.deepEqual(fake.events.map((e) => e.type), ["Announce"]);
  } finally {
    restore();
  }
});

Deno.test("an Update has the changed object and asks no interest, and only the first attachments within the limit are kept", async () => {
  const { fake, post, restore } = setup();
  try {
    fake.timelineDecision = { decision: "ignored", reason: "no_item", items: 0, notices: [], forward_actor_public_ids: [] };
    const attachments = Array.from({ length: MAX_ATTACHMENTS + 2 }, (_, i) => new Document({ url: new URL(`https://remote.example/media/${i}.png`), mediaType: "image/png" }));
    await post(new Update({ id: new URL("https://remote.example/activities/240"), actor: new URL(BOB), object: note("https://remote.example/notes/40", BOB, { content: "<p>changed</p>", attachments }) }));
    const [event] = fake.timelineEvents;
    assert.equal(event.type, "Update");
    const object = event.object as { content_html: string; attachments: { url: string }[] };
    assert.equal(object.content_html, "<p>changed</p>");
    assert.equal(object.attachments.length, MAX_ATTACHMENTS);
    assert.ok(!fake.calls.some((call) => call.includes("/timeline-interest")));
  } finally {
    restore();
  }
});

// --- Inbound interactions with an account (contract 1.4, unit FP4-8) ---

const ALICE_ACTOR = `${ORIGIN}/ap/actors/116412345678901234`;
const ALICE_COMPAT = `${ORIGIN}/.well-known/apgateway/did:key:z6MkjiPhkzwUoc1hbLK8EsfUEX43FvYu5Uu58cnVvo5rqTLV/ap/actors/116412345678901234`;
const ALICE_OBJECT = `${ORIGIN}/ap/objects/816412345678901234`;

Deno.test("a public reply with a mention from an actor that no account follows is the timeline event of the contract fixture, without a fetch of an object", async () => {
  const { fake, sidecar, post, fetched, restore } = setup();
  try {
    const reply = new Note({ id: new URL("https://remote.example/notes/60"), attribution: new URL(BOB), content: "<p>A public reply to Alice</p>", published: PUBLISHED, to: PUBLIC_COLLECTION, cc: new URL(ALICE_ACTOR), replyTarget: new URL(ALICE_OBJECT), tags: [new Mention({ href: new URL(ALICE_ACTOR), name: "@alice@claire.example.com" })] });
    await post(new Create({ id: new URL("https://remote.example/activities/260"), actor: new URL(BOB), object: reply, to: PUBLIC_COLLECTION }));
    assert.deepEqual(fake.timelineEvents, [withTimelineProfiles(fixture("timeline_event_mention").request.body as Record<string, unknown>, "@bob@remote.example")]);
    assert.deepEqual(fake.events, []);
    assert.equal(sidecar.counters.accepted, 1);
    // Only the actor document is fetched (the signature check). The object of this server and the parents are not.
    assert.ok(fetched.every((url) => url === BOB));
  } finally {
    restore();
  }
});

Deno.test("a direct message to an account goes to Claire with classified visibility, and any notice goes to the sender only", async () => {
  const { fake, post, deliveries, restore } = setup();
  try {
    const direct = new Note({
      id: new URL("https://remote.example/notes/61"),
      url: new URL("https://remote.example/@bob/61"),
      attribution: new URL(BOB),
      content: new LanguageString("<p>Direct message to Alice</p>", "en"),
      published: Temporal.Instant.fromEpochMilliseconds(1_800_000_392_000),
      to: new URL(ALICE_ACTOR),
      tags: [new Mention({ href: new URL(ALICE_ACTOR), name: "@alice@claire.example.com" })],
    });
    const create = (id = "https://remote.example/activities/261") => new Create({ id: new URL(id), actor: new URL(BOB), object: direct, to: new URL(ALICE_ACTOR) });
    await post(create());
    assert.deepEqual(fake.timelineEvents, [withTimelineProfiles(fixture("timeline_event_private_notice").request.body as Record<string, unknown>, "@bob@remote.example")]);
    assert.equal(deliveries.length, 0);

    // When Claire returns an automatic notice in the decision, the sidecar still delivers it to the sender only.
    const text = "Automatic notice";
    fake.timelineDecision = { decision: "ignored", reason: "not_public", items: 0, notices: [{ actor_public_id: "116412345678901234", content: text, language: "en" }], forward_actor_public_ids: [] };
    await post(create("https://remote.example/activities/261-notice"));
    assert.equal(deliveries.length, 1);
    const [delivery] = deliveries;
    assert.equal(delivery.url, `${BOB}/inbox`);
    const notice = delivery.body.object as Record<string, unknown>;
    assert.equal(delivery.body.type, "Create");
    assert.equal(delivery.body.actor, ALICE_COMPAT);
    assert.equal(delivery.body.to, BOB);
    assert.equal(delivery.body.cc, undefined);
    assert.equal(notice.type, "Note");
    assert.match(String(notice.id), new RegExp(`^${ALICE_COMPAT}#auto-replies/[0-9a-f]{32}$`));
    assert.equal(notice.attributedTo, ALICE_COMPAT);
    assert.equal(notice.inReplyTo, "https://remote.example/notes/61");
    assert.equal(notice.to, BOB);
    assert.equal(notice.cc, undefined);
    assert.equal(notice.content, text);
    assert.deepEqual(notice.contentMap, { en: text });
    assert.equal((notice.tag as Record<string, unknown>).type, "Mention");
    assert.equal((notice.tag as Record<string, unknown>).href, BOB);
    assert.ok(!JSON.stringify(delivery.body).includes("Public"));
    const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode("https://remote.example/notes/61")));
    assert.equal(notice.id, `${ALICE_COMPAT}#auto-replies/${[...digest.slice(0, 16)].map((b) => b.toString(16).padStart(2, "0")).join("")}`);
  } finally {
    restore();
  }
});

Deno.test("a Create from an actor that no account follows stays an inbox event when its object is not in the activity or has no relation to this server", async () => {
  const { fake, post, add, fetched, restore } = setup();
  try {
    fake.decision = IGNORED;
    // The object is an ID only: the sidecar does not fetch it for an actor that no account follows.
    await add(note("https://remote.example/notes/62", BOB, { tags: [new Mention({ href: new URL(ALICE_ACTOR) })] }));
    await post(new Create({ id: new URL("https://remote.example/activities/262"), actor: new URL(BOB), object: new URL("https://remote.example/notes/62") }));
    // A mention of an actor of another server, and a followers collection of this server in cc, are not a mention of an account.
    await post(new Create({ id: new URL("https://remote.example/activities/263"), actor: new URL(BOB), object: note("https://remote.example/notes/63", BOB, { cc: new URL(`${ALICE_ACTOR}/followers`), tags: [new Mention({ href: new URL(ERIN) })] }) }));
    assert.deepEqual(fake.timelineEvents, []);
    assert.deepEqual(fake.events.map((e) => e.type), ["Create", "Create"]);
    assert.ok(!fetched.includes("https://remote.example/notes/62"));
  } finally {
    restore();
  }
});

Deno.test("a Like and an Announce of an object of this server and their Undo are inbox events for the counters of Claire", async () => {
  const { fake, post, fetched, restore } = setup();
  try {
    const like = new Like({ id: new URL("https://remote.example/activities/250"), actor: new URL(BOB), object: new URL(ALICE_OBJECT) });
    await post(like);
    await post(new Undo({ id: new URL("https://remote.example/activities/251"), actor: new URL(BOB), object: like }));
    assert.deepEqual(fake.events, [
      withActorProfile(fixture("inbox_event_like").request.body as Record<string, unknown>, "@bob@remote.example"),
      withActorProfile(fixture("inbox_event_undo_like").request.body as Record<string, unknown>, "@bob@remote.example"),
    ]);
    fake.decision = { decision: "accepted", reply: null, reason: null };
    const announce = new Announce({ id: new URL("https://remote.example/activities/253"), actor: new URL(DAN), object: new URL(ALICE_OBJECT), to: PUBLIC_COLLECTION });
    await post(announce);
    await post(new Undo({ id: new URL("https://remote.example/activities/254"), actor: new URL(DAN), object: announce }));
    assert.deepEqual(fake.events.slice(2).map((e) => [e.type, e.object_type, e.object_iri]), [["Announce", null, ALICE_OBJECT], ["Undo", "Announce", ALICE_OBJECT]]);
    assert.deepEqual(fake.timelineEvents, []);
    // The object of this server is not fetched.
    assert.ok(!fetched.some((url) => url.startsWith(ORIGIN)));
  } finally {
    restore();
  }
});

Deno.test("a Create with a quote populates quote_authorized using remote QuoteAuthorization when followed and skips fetch when unfollowed", async () => {
  const { fake, post, objects, fetched, restore } = setup();
  try {
    fake.timelineDecision = { decision: "accepted", reason: null, items: 1, notices: [], forward_actor_public_ids: [] };
    const authId = "https://forum.example/quote-authorizations/1";
    const quotedId = "https://forum.example/post/42";
    const quotingId = "https://remote.example/notes/quote-1";
    objects.set(authId, await new QuoteAuthorization({
      id: new URL(authId),
      attribution: new URL(ERIN),
      interactingObject: new URL(quotingId),
      interactionTarget: new URL(quotedId),
    }).toJsonLd());
    const quoting = note(quotingId, DAN, { quote: new URL(quotedId), quoteAuthorization: new URL(authId) });
    await post(new Create({ id: new URL("https://remote.example/activities/quote-1"), actor: new URL(DAN), object: quoting, to: PUBLIC_COLLECTION }));
    assert.equal((fake.timelineEvents[0].object as { quote: string; quote_authorized: boolean | null }).quote_authorized, true);
    assert.ok(fetched.includes(authId));

    // Unfollowed actor mentioning Alice does not fetch remote QuoteAuthorization (gets quote_authorized: false).
    fetched.length = 0;
    const unfollowedAuthId = "https://forum.example/quote-authorizations/2";
    const mentionQuotingId = "https://remote.example/notes/quote-2";
    objects.set(unfollowedAuthId, await new QuoteAuthorization({
      id: new URL(unfollowedAuthId),
      attribution: new URL(ERIN),
      interactingObject: new URL(mentionQuotingId),
      interactionTarget: new URL(quotedId),
    }).toJsonLd());
    const mentionQuoting = note(mentionQuotingId, BOB, { quote: new URL(quotedId), quoteAuthorization: new URL(unfollowedAuthId), tags: [new Mention({ href: new URL(ALICE_ACTOR), name: "@alice@claire.example.com" })] });
    await post(new Create({ id: new URL("https://remote.example/activities/quote-2"), actor: new URL(BOB), object: mentionQuoting, to: PUBLIC_COLLECTION }));
    assert.equal((fake.timelineEvents[1].object as { quote_authorized: boolean | null }).quote_authorized, false);
    assert.ok(!fetched.includes(unfollowedAuthId));
  } finally {
    restore();
  }
});

Deno.test("inbound Create and Announce extract toot:blurhash on attachments into TimelineObject", async () => {
  const { fake, sidecar, objects, restore } = setup();
  try {
    fake.timelineDecision = { decision: "accepted", reason: null, items: 1, notices: [], forward_actor_public_ids: [] };
    const createdObj = await note("https://remote.example/notes/blur-1", DAN, {
      attachments: [new Document({ url: new URL("https://remote.example/media/blur1.png"), mediaType: "image/png", width: 640, height: 480 })],
    }).toJsonLd() as Record<string, unknown>;
    (createdObj.attachment as Record<string, unknown>).blurhash = "L6PZfSi_.AyE_3t7t7R**0o#DgR4";
    const createActivity = await new Create({ id: new URL("https://remote.example/activities/blur-1"), actor: new URL(DAN), to: PUBLIC_COLLECTION }).toJsonLd() as Record<string, unknown>;
    createActivity["@context"] = [
      ...(Array.isArray(createActivity["@context"]) ? createActivity["@context"] : [createActivity["@context"]]),
      { blurhash: "toot:blurhash" },
    ];
    createActivity.object = createdObj;
    const createBody = new TextEncoder().encode(JSON.stringify(createActivity));
    const createReq = await signRequest(new Request(`${ORIGIN}/ap/inbox`, { method: "POST", headers: { "content-type": AS2 }, body: createBody }), remoteKeys.privateKey, new URL(`${DAN}#main-key`));
    assert.equal((await sidecar.handle(createReq)).status, 202);
    const createdEvent = fake.timelineEvents[0].object as { attachments: { blurhash: string | null }[] };
    assert.equal(createdEvent.attachments[0].blurhash, "L6PZfSi_.AyE_3t7t7R**0o#DgR4");

    const announcedId = "https://forum.example/post/blur-2";
    const announcedDoc = await new Note({
      id: new URL(announcedId),
      attribution: new URL(ERIN),
      content: "<p>Boosted photo</p>",
      to: PUBLIC_COLLECTION,
      attachments: [new Document({ url: new URL("https://forum.example/media/blur2.webp"), mediaType: "image/webp" })],
    }).toJsonLd() as Record<string, unknown>;
    (announcedDoc.attachment as Record<string, unknown>)["toot:blurhash"] = "LKO2?U%2Tw=w]~RBVZRi};RPxuwH";
    objects.set(announcedId, announcedDoc);
    const announceBody = new TextEncoder().encode(JSON.stringify(await new Announce({ id: new URL("https://remote.example/activities/blur-2"), actor: new URL(DAN), object: new URL(announcedId), to: PUBLIC_COLLECTION }).toJsonLd()));
    const announceReq = await signRequest(new Request(`${ORIGIN}/ap/inbox`, { method: "POST", headers: { "content-type": AS2 }, body: announceBody }), remoteKeys.privateKey, new URL(`${DAN}#main-key`));
    assert.equal((await sidecar.handle(announceReq)).status, 202);
    const announcedEvent = fake.timelineEvents[1].object as { attachments: { blurhash: string | null }[] };
    assert.equal(announcedEvent.attachments[0].blurhash, "LKO2?U%2Tw=w]~RBVZRi};RPxuwH");
  } finally {
    restore();
  }
});

Deno.test("inbound Video and Audio extract kind, duration, poster_url, and toot:blurhash into TimelineObject", async () => {
  const { fake, sidecar, restore } = setup();
  try {
    fake.timelineDecision = { decision: "accepted", reason: null, items: 1, notices: [], forward_actor_public_ids: [] };
    const mediaNote = await note("https://remote.example/notes/video-1", DAN, {
      attachments: [
        new Video({
          url: new URL("https://remote.example/media/clip.mp4"),
          mediaType: "video/mp4",
          name: "clip",
          width: 1280,
          height: 720,
          duration: Temporal.Duration.from("PT1M30S"),
          icon: new Image({ url: new URL("https://remote.example/media/clip-poster.jpg"), mediaType: "image/jpeg" }),
        }),
        new Audio({
          url: new URL("https://remote.example/media/voice.mp3"),
          mediaType: "audio/mpeg",
          duration: Temporal.Duration.from({ milliseconds: 5250 }),
        }),
        new Document({
          url: new URL("https://remote.example/media/doc-video.webm"),
          mediaType: "video/webm",
        }),
      ],
    }).toJsonLd() as Record<string, unknown>;
    ((mediaNote.attachment as Record<string, unknown>[])[0]).blurhash = "L6PZfSi_.AyE_3t7t7R**0o#DgR4";
    const createActivity = await new Create({ id: new URL("https://remote.example/activities/video-1"), actor: new URL(DAN), to: PUBLIC_COLLECTION }).toJsonLd() as Record<string, unknown>;
    createActivity["@context"] = [
      ...(Array.isArray(createActivity["@context"]) ? createActivity["@context"] : [createActivity["@context"]]),
      { blurhash: "toot:blurhash" },
    ];
    createActivity.object = mediaNote;
    const body = new TextEncoder().encode(JSON.stringify(createActivity));
    const req = await signRequest(new Request(`${ORIGIN}/ap/inbox`, { method: "POST", headers: { "content-type": AS2 }, body }), remoteKeys.privateKey, new URL(`${DAN}#main-key`));
    assert.equal((await sidecar.handle(req)).status, 202);
    const parsedAttachments = (fake.timelineEvents[0].object as { attachments: { kind: string; poster_url: string | null; duration: number | null; blurhash: string | null }[] }).attachments;
    assert.deepEqual(parsedAttachments.map((a) => ({ kind: a.kind, poster_url: a.poster_url, duration: a.duration, blurhash: a.blurhash })), [
      { kind: "video", poster_url: "https://remote.example/media/clip-poster.jpg", duration: 90, blurhash: "L6PZfSi_.AyE_3t7t7R**0o#DgR4" },
      { kind: "audio", poster_url: null, duration: 5.25, blurhash: null },
      { kind: "video", poster_url: null, duration: null, blurhash: null },
    ]);
  } finally {
    restore();
  }
});

Deno.test("inbound Question poll extracts oneOf/anyOf options, voters_count, closed_at, and closed", async () => {
  const { fake, post, restore } = setup();
  try {
    fake.timelineDecision = { decision: "accepted", reason: null, items: 1, notices: [], forward_actor_public_ids: [] };
    const exclusivePoll = new Question({
      id: new URL("https://remote.example/notes/poll-1"),
      attribution: new URL(DAN),
      content: "<p>Pick a color</p>",
      to: PUBLIC_COLLECTION,
      cc: new URL(`${DAN}/followers`),
      exclusiveOptions: [
        new Note({ name: "Red", to: PUBLIC_COLLECTION, replies: new Collection({ totalItems: 4 }) }),
        new Note({ name: "Blue", to: PUBLIC_COLLECTION, replies: new Collection({ totalItems: 7 }) }),
      ],
      voters: 11,
      endTime: Temporal.Instant.fromEpochMilliseconds(2_000_000_000_000),
    });
    await post(new Create({ id: new URL("https://remote.example/activities/poll-1"), actor: new URL(DAN), object: exclusivePoll, to: PUBLIC_COLLECTION }));
    const first = fake.timelineEvents[0].object as { type: string; poll: unknown };
    assert.equal(first.type, "Question");
    assert.deepEqual(first.poll, {
      multiple: false,
      options: [{ title: "Red", votes_count: 4 }, { title: "Blue", votes_count: 7 }],
      voters_count: 11,
      closed_at: 2_000_000_000,
      closed: false,
    });

    const inclusiveClosedPoll = new Question({
      id: new URL("https://remote.example/notes/poll-2"),
      attribution: new URL(DAN),
      content: "<p>Closed poll</p>",
      to: PUBLIC_COLLECTION,
      inclusiveOptions: [
        new Note({ name: "A", replies: new Collection({ totalItems: 2 }) }),
        new Note({ name: "B", replies: new Collection({ totalItems: 3 }) }),
      ],
      closed: Temporal.Instant.fromEpochMilliseconds(1_800_000_390_000),
    });
    await post(new Create({ id: new URL("https://remote.example/activities/poll-2"), actor: new URL(DAN), object: inclusiveClosedPoll, to: PUBLIC_COLLECTION }));
    const second = fake.timelineEvents[1].object as { poll: unknown };
    assert.deepEqual(second.poll, {
      multiple: true,
      options: [{ title: "A", votes_count: 2 }, { title: "B", votes_count: 3 }],
      voters_count: null,
      closed_at: 1_800_000_390,
      closed: true,
    });
  } finally {
    restore();
  }
});

Deno.test("inbound Create(Note) poll votes target local Question and route to /inbox-events cleanly", async () => {
  const { fake, post, deliveries, restore } = setup();
  try {
    fake.decision = { decision: "accepted", reply: null, reason: null };
    const localPoll = `${ORIGIN}/ap/objects/816412345678901240`;
    const localActor = `${ORIGIN}/ap/actors/116412345678901234`;
    const voteNote = new Note({
      id: new URL("https://remote.example/votes/bob-1"),
      attribution: new URL(BOB),
      name: "Red",
      content: "",
      replyTarget: new URL(localPoll),
      to: new URL(localActor),
    });
    assert.equal(await post(new Create({ id: new URL("https://remote.example/activities/vote-1"), actor: new URL(BOB), object: voteNote, to: new URL(localActor) })), 202);
    assert.deepEqual(fake.timelineEvents, []);
    assert.deepEqual(deliveries, []);
    assert.equal(fake.events.length, 1);
    assert.deepEqual(fake.events[0], {
      event_id: "https://remote.example/activities/vote-1",
      type: "Create",
      object_type: "Note",
      recipient_public_id: null,
      actor: {
        iri: BOB,
        inbox: `${BOB}/inbox`,
        shared_inbox: "https://remote.example/inbox",
        profile: { handle: "@bob@remote.example", name: null, actor_type: "Person", url: null, icon: null, image: null, locked: false, indexable: false, gateways: [] },
      },
      object_iri: "https://remote.example/votes/bob-1",
      target_iri: localPoll,
      object_iris: [],
      report_content: null,
      vote_option: "Red",
      verified_by: "http-signature",
    });

    // Public vote Note also routes as an inbox poll vote rather than a timeline reply.
    const publicVote = new Note({
      id: new URL("https://remote.example/votes/bob-2"),
      attribution: new URL(BOB),
      name: "Blue",
      content: "   ",
      replyTarget: new URL(localPoll),
      to: PUBLIC_COLLECTION,
    });
    assert.equal(await post(new Create({ id: new URL("https://remote.example/activities/vote-2"), actor: new URL(BOB), object: publicVote, to: PUBLIC_COLLECTION })), 202);
    assert.deepEqual(fake.timelineEvents, []);
    assert.equal(fake.events.length, 2);
    assert.equal(fake.events[1].vote_option, "Blue");
  } finally {
    restore();
  }
});

Deno.test("an unfollowed portable Create(Note) reply mentioning a local portable actor routes to timelineEvents without fetching the Note", async () => {
  const { fake, sidecar, objects, fetched, restore } = setup();
  try {
    fake.timelineDecision = { decision: "accepted", reason: null, items: 1, notices: [], forward_actor_public_ids: [] };
    const edKeys = await generateCryptoKeyPair("Ed25519");
    const didKey = await didKeyMaterialFromPair(edKeys.privateKey, edKeys.publicKey);
    const erinActor = `https://remote.example/.well-known/apgateway/${didKey.did}/ap/actors/erin`;
    const erinPerson = await signObject(
      new Person({
        id: new URL(erinActor),
        preferredUsername: "erin",
        inbox: new URL(`${erinActor}/inbox`),
        endpoints: new Endpoints({ sharedInbox: new URL("https://remote.example/inbox") }),
        publicKey: new CryptographicKey({ id: new URL(`${erinActor}#main-key`), owner: new URL(erinActor), publicKey: remoteKeys.publicKey }),
        assertionMethod: new Multikey({ id: didKey.verificationMethod, controller: new URL(erinActor), publicKey: didKey.publicKey }),
      }),
      didKey.privateKey,
      didKey.verificationMethod,
    );
    objects.set(erinActor, await erinPerson.toJsonLd());

    const aliceActor = `${ORIGIN}/.well-known/apgateway/did:key:z6MkjiPhkzwUoc1hbLK8EsfUEX43FvYu5Uu58cnVvo5rqTLV/ap/actors/116412345678901234`;
    const localParent = `${ORIGIN}/.well-known/apgateway/did:key:z6MkjiPhkzwUoc1hbLK8EsfUEX43FvYu5Uu58cnVvo5rqTLV/ap/objects/816412345678901234`;
    const replyUrl = `https://remote.example/.well-known/apgateway/${didKey.did}/ap/objects/999`;
    const loader = (await sidecar.createContext()).contextLoader;
    const replyNote = await signIfPortable(
      new Note({
        id: new URL(replyUrl),
        attribution: new URL(erinActor),
        content: "<p>@alice hello</p>",
        replyTarget: new URL(localParent),
        to: PUBLIC_COLLECTION,
        ccs: [new URL(`${erinActor}/followers`), new URL(aliceActor)],
        tags: [new Mention({ href: new URL(aliceActor), name: "@alice@claire.example.com" })],
        published: PUBLISHED,
      }),
      didKey,
      loader,
    );
    const create = await signIfPortable(
      new Create({
        id: new URL(`${replyUrl}#create`),
        actor: new URL(erinActor),
        object: replyNote,
        to: PUBLIC_COLLECTION,
        ccs: [new URL(`${erinActor}/followers`), new URL(aliceActor)],
        published: PUBLISHED,
      }),
      didKey,
      loader,
    );
    const req = await signRequest(
      new Request(`${ORIGIN}/ap/actors/116412345678901234/inbox`, { method: "POST", headers: { "content-type": AS2 }, body: JSON.stringify(await create.toJsonLd({ format: "compact", contextLoader: loader })) }),
      remoteKeys.privateKey,
      new URL(`${erinActor}#main-key`),
    );
    const res = await sidecar.handle(req);
    assert.equal(res.status, 202, `${await res.text()} calls=${JSON.stringify(fake.calls)}`);
    assert.ok(!fetched.includes(replyUrl));
    assert.equal(fake.events.length, 0);
    assert.equal(fake.timelineEvents.length, 1);
    assert.equal(fake.timelineEvents[0].object_iri, replyUrl);
    assert.equal(fake.timelineEvents[0].in_reply_to, localParent);
    assert.deepEqual(fake.timelineEvents[0].mentioned, [aliceActor]);
    assert.equal(fake.timelineEvents[0].verified_by, "object-integrity-proof");
  } finally {
    restore();
  }
});

Deno.test("the language of a remote object comes from contentMap also with a plain content, then from summaryMap, and `und` is no language", async () => {
  const AS = "https://www.w3.org/ns/activitystreams";
  const base = { "@context": AS, type: "Note", id: "https://remote.example/notes/lang", attributedTo: DAN, to: `${AS}#Public` };
  const cases: [string, Record<string, unknown>, string | null][] = [
    // The normal form of many servers: the same text as `content` and in `contentMap`.
    ["content and contentMap", { ...base, content: "<p>Hello</p>", contentMap: { en: "<p>Hello</p>" } }, "en"],
    ["contentMap only", { ...base, contentMap: { ja: "<p>こんにちは</p>" } }, "ja"],
    ["@language of the context", { ...base, "@context": [AS, { "@language": "de" }], content: "<p>Hallo</p>" }, "de"],
    ["contentMap with und", { ...base, content: "<p>Hello</p>", contentMap: { und: "<p>Hello</p>" } }, null],
    ["plain content", { ...base, content: "<p>Hello</p>" }, null],
    ["summaryMap without content", { ...base, summaryMap: { ko: "요약" } }, "ko"],
  ];
  for (const [label, document, expected] of cases) {
    const post = await Note.fromJsonLd(document);
    assert.equal(postLanguage(post), expected, label);
    // The normal form for Claire has the same language.
    const normal = await normalObject(post, { iri: DAN, name: null, handle: null, gateways: [] }, {});
    assert.ok(typeof normal === "object", label);
    assert.equal(normal.language, expected, label);
  }
});

Deno.test("rich actor metadata (icon, url, type, locked) is extracted onto TimelineActor on Create and Announce", async () => {
  const { fake, sidecar, add, objects, restore } = setup();
  try {
    const richDan = await new Person({
      id: new URL(DAN),
      preferredUsername: "dan",
      name: "Dan Rich",
      url: new URL("https://remote.example/@dan"),
      icon: new Image({ url: new URL("https://remote.example/media/dan.png"), mediaType: "image/png" }),
      manuallyApprovesFollowers: true,
      indexable: true,
      inbox: new URL(`${DAN}/inbox`),
      endpoints: new Endpoints({ sharedInbox: new URL("https://remote.example/inbox") }),
      publicKey: new CryptographicKey({ id: new URL(`${DAN}#main-key`), owner: new URL(DAN), publicKey: remoteKeys.publicKey }),
    }).toJsonLd();
    objects.set(DAN, richDan);
    fake.timelineDecision = { decision: "accepted", reason: null, items: 1, notices: [], forward_actor_public_ids: [] };
    await add(new Note({ id: new URL("https://forum.example/notes/99"), attribution: new URL(ERIN), content: "<p>Post</p>", to: PUBLIC_COLLECTION }));
    const announce = new Announce({ id: new URL("https://remote.example/activities/rich-announce"), actor: new URL(DAN), object: new URL("https://forum.example/notes/99"), to: PUBLIC_COLLECTION });
    const req = await signRequest(new Request(`${ORIGIN}/ap/inbox`, { method: "POST", headers: { "content-type": AS2 }, body: JSON.stringify(await announce.toJsonLd()) }), remoteKeys.privateKey, new URL(`${DAN}#main-key`));
    const res = await sidecar.handle(req);
    assert.equal(res.status, 202);
    assert.equal(fake.timelineEvents.length, 1);
    assert.deepEqual(fake.timelineEvents[0].announced_by, {
      iri: DAN,
      name: "Dan Rich",
      handle: "@dan@remote.example",
      icon: "https://remote.example/media/dan.png",
      url: "https://remote.example/@dan",
      type: "Person",
      locked: true,
      gateways: [],
    });
  } finally {
    restore();
  }
});

Deno.test("inbound unlisted classification distinguishes to vs cc Public collection and propagates actor gateways onto ActorProfileSummary and TimelineActor", async () => {
  const { fake, sidecar, add, objects, restore } = setup();
  try {
    const edKeys = await generateCryptoKeyPair("Ed25519");
    const didKey = await didKeyMaterialFromPair(edKeys.privateKey, edKeys.publicKey);
    const portableDanId = `https://gw1.example/.well-known/apgateway/${didKey.did}/ap/actors/dan`;
    const loader = (await sidecar.createContext()).contextLoader;
    const portableDan = await signObject(
      new Person({
        id: new URL(portableDanId),
        preferredUsername: "dan",
        name: "Portable Dan",
        inbox: new URL(`${portableDanId}/inbox`),
        followers: new URL(`${portableDanId}/followers`),
        endpoints: new Endpoints({ sharedInbox: new URL("https://gw1.example/inbox") }),
        gateways: [new URL("https://gw1.example/"), new URL("https://gw2.example")],
        publicKey: new CryptographicKey({ id: new URL(`${portableDanId}#main-key`), owner: new URL(portableDanId), publicKey: remoteKeys.publicKey }),
        assertionMethod: new Multikey({ id: didKey.verificationMethod, controller: new URL(portableDanId), publicKey: didKey.publicKey }),
      }),
      didKey.privateKey,
      didKey.verificationMethod,
    );
    objects.set(portableDanId, await portableDan.toJsonLd());
    fake.followed.add(portableDanId);
    fake.timelineDecision = { decision: "accepted", reason: null, items: 1, notices: [], forward_actor_public_ids: [] };

    // 1. Unlisted Create (to=followers, cc=[Public]) classifies as visibility="unlisted" with public=true and carries actor gateways.
    const unlistedId = `https://gw1.example/.well-known/apgateway/${didKey.did}/ap/objects/501`;
    const unlistedNote = await signIfPortable(
      new Note({
        id: new URL(unlistedId),
        attribution: new URL(portableDanId),
        content: "<p>Quietly public</p>",
        to: new URL(`${portableDanId}/followers`),
        cc: PUBLIC_COLLECTION,
      }),
      didKey,
      loader,
    );
    objects.set(unlistedId, await unlistedNote.toJsonLd({ format: "compact", contextLoader: loader }));
    const createUnlisted = await signIfPortable(
      new Create({
        id: new URL(`${unlistedId}#create`),
        actor: new URL(portableDanId),
        object: unlistedNote,
        to: new URL(`${portableDanId}/followers`),
        cc: PUBLIC_COLLECTION,
      }),
      didKey,
      loader,
    );
    const req1 = await signRequest(
      new Request(`${ORIGIN}/ap/inbox`, { method: "POST", headers: { "content-type": AS2 }, body: JSON.stringify(await createUnlisted.toJsonLd({ format: "compact", contextLoader: loader })) }),
      remoteKeys.privateKey,
      new URL(`${portableDanId}#main-key`),
    );
    const res1 = await sidecar.handle(req1);
    assert.equal(res1.status, 202, JSON.stringify(fake.calls));
    await res1.body?.cancel();
    assert.equal(fake.timelineEvents.length, 1);
    const ev1 = fake.timelineEvents[0] as {
      public: boolean;
      actor: { profile: { gateways: string[] } };
      object: { visibility: string; author: { gateways: string[] } };
    };
    assert.equal(ev1.public, true);
    assert.equal(ev1.object.visibility, "unlisted");
    assert.deepEqual(ev1.actor.profile.gateways, ["https://gw1.example", "https://gw2.example"]);
    assert.deepEqual(ev1.object.author.gateways, ["https://gw1.example", "https://gw2.example"]);

    // 2. Announce of an unlisted post sets announced_by.gateways and preserves visibility="unlisted" with public=true.
    await add(new Note({
      id: new URL("https://forum.example/notes/502"),
      attribution: new URL(ERIN),
      content: "<p>Erin unlisted</p>",
      to: new URL(`${ERIN}/followers`),
      cc: PUBLIC_COLLECTION,
    }));
    const announce = await signIfPortable(
      new Announce({
        id: new URL(`https://gw1.example/.well-known/apgateway/${didKey.did}/ap/actors/dan#announces/502`),
        actor: new URL(portableDanId),
        object: new URL("https://forum.example/notes/502"),
        to: new URL(`${portableDanId}/followers`),
        cc: PUBLIC_COLLECTION,
      }),
      didKey,
      loader,
    );
    const req2 = await signRequest(
      new Request(`${ORIGIN}/ap/inbox`, { method: "POST", headers: { "content-type": AS2 }, body: JSON.stringify(await announce.toJsonLd({ format: "compact", contextLoader: loader })) }),
      remoteKeys.privateKey,
      new URL(`${portableDanId}#main-key`),
    );
    const res2 = await sidecar.handle(req2);
    assert.equal(res2.status, 202);
    await res2.body?.cancel();
    assert.equal(fake.timelineEvents.length, 2);
    const ev2 = fake.timelineEvents[1] as {
      public: boolean;
      announced_by: { gateways: string[] };
      object: { visibility: string; author: { gateways: string[] } };
    };
    assert.equal(ev2.public, true);
    assert.equal(ev2.object.visibility, "unlisted");
    assert.deepEqual(ev2.announced_by.gateways, ["https://gw1.example", "https://gw2.example"]);
    assert.deepEqual(ev2.object.author.gateways, []);
  } finally {
    restore();
  }
});

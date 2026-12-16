// Client tasks of the sidecar (contract 1.3, unit FP4-3): Follow after WebFinger resolution, Undo(Follow), Reject(Follow) of a removed follower, the block of a domain, and the following collection.
// All servers are in this process. The remote server answers WebFinger and actor documents to a GET and captures each POST (a delivery).

import assert from "node:assert/strict";
import { MemoryKvStore } from "@fedify/fedify";
import { Endpoints, Person } from "@fedify/fedify/vocab";
import { COLLECTION_PAGE_SIZE } from "../src/collections.ts";
import { InternalApi, SERVER_ACTOR_ID } from "../src/internal_api.ts";
import { Sidecar } from "../src/sidecar.ts";
import { fakeClaire, fixture, KEY } from "./fixtures.ts";

const ORIGIN = "https://claire.example.com";
const ALICE = "116412345678901234";
const ALICE_DID = "did:key:z6MkjiPhkzwUoc1hbLK8EsfUEX43FvYu5Uu58cnVvo5rqTLV";
const ALICE_URL = `${ORIGIN}/.well-known/apgateway/${ALICE_DID}/ap/actors/${ALICE}`;
const PREFIX = "/internal/federation/v1";
const AS2 = "application/activity+json";

interface Delivery {
  url: string;
  body: Record<string, unknown>;
}

async function remoteActor(iri: string): Promise<unknown> {
  const url = new URL(iri);
  const name = iri.split("/").pop() ?? "";
  return await new Person({
    id: url,
    preferredUsername: name,
    name: name.charAt(0).toUpperCase() + name.slice(1),
    inbox: new URL(`${iri}/inbox`),
    endpoints: new Endpoints({ sharedInbox: new URL(`${url.origin}/inbox`) }),
  }).toJsonLd();
}

function setup() {
  const fake = fakeClaire();
  const api = new InternalApi({ key: KEY, transport: fake.transport, now: () => fake.now });
  const sidecar = new Sidecar({ api, kv: new MemoryKvStore(), now: () => fake.now });
  const deliveries: Delivery[] = [];
  const realFetch = globalThis.fetch;
  globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const request = new Request(input, init);
    const url = new URL(request.url);
    if (request.method === "GET" && url.pathname === "/.well-known/webfinger") {
      const [user, host] = (url.searchParams.get("resource") ?? "").replace(/^acct:/, "").split("@");
      const jrd = { subject: `acct:${user}@${host}`, links: [{ rel: "self", type: AS2, href: `https://${host}/users/${user}` }] };
      return new Response(JSON.stringify(jrd), { headers: { "content-type": "application/jrd+json" } });
    }
    if (request.method === "GET") return new Response(JSON.stringify(await remoteActor(request.url.split("#")[0])), { headers: { "content-type": AS2 } });
    deliveries.push({ url: request.url, body: JSON.parse(await request.text()) });
    return new Response(null, { status: 202 });
  };
  const setTasks = (tasks: unknown[]) => fake.overrides.set(`GET ${PREFIX}/client-tasks?limit=10`, { status: 200, response: { tasks } });
  const setAck = (id: number, status = "handed_off") => fake.overrides.set(`POST ${PREFIX}/client-tasks/${id}/ack`, { status: 200, response: { id, status } });
  return { fake, sidecar, deliveries, setTasks, setAck, restore: () => (globalThis.fetch = realFetch) };
}

function task(id: number, kind: string, target: string, followingId: string | null, extra: { actor_public_id?: string; object_iris?: string[]; content?: string | null } = {}) {
  return { id, kind, actor_public_id: extra.actor_public_id ?? ALICE, target, following_id: followingId, object_iris: extra.object_iris ?? [], content: extra.content ?? null, created_at: 1800000360.0, lease_until: 1800000700.0 };
}

Deno.test("a follow task resolves the handle, sends Follow with the follow ID, and gives the actor to Claire; a removed follower gets Reject", async () => {
  const { fake, sidecar, deliveries, setAck, restore } = setup();
  try {
    // The tasks of the contract fixture: a follow of @carol@remote.example and a reject_follow of erin.
    setAck(2);
    assert.equal(await sidecar.processClientTasks(), 2);
    const ackFixture = fixture("client_task_ack").request.body as { result: string; error_code: string | null; actor: Record<string, unknown> };
    assert.deepEqual(fake.clientAcks[0], {
      id: 1,
      ...ackFixture,
      actor: {
        ...ackFixture.actor,
        handle: "@carol@remote.example",
        url: null,
        icon: null,
        image: null,
        locked: false,
        indexable: false,
      },
    });
    assert.deepEqual(fake.clientAcks[1], { id: 2, result: "handed_off", error_code: null, actor: null });

    const follow = deliveries.find((d) => d.body.type === "Follow");
    assert.ok(follow !== undefined);
    assert.equal(follow.url, "https://remote.example/users/carol/inbox");
    assert.equal(follow.body.id, `${ALICE_URL}#follows/1`);
    assert.equal(follow.body.actor, ALICE_URL);
    assert.equal(follow.body.object, "https://remote.example/users/carol");

    const reject = deliveries.find((d) => d.body.type === "Reject");
    assert.ok(reject !== undefined);
    assert.equal(reject.url, "https://remote.example/users/erin/inbox");
    assert.equal(reject.body.actor, ALICE_URL);
    const object = reject.body.object as Record<string, unknown>;
    assert.deepEqual([object.type, object.actor, object.object], ["Follow", "https://remote.example/users/erin", ALICE_URL]);
  } finally {
    restore();
  }
});

Deno.test("an undo task sends Undo of the same Follow ID", async () => {
  const { fake, sidecar, deliveries, setTasks, setAck, restore } = setup();
  try {
    setTasks([task(7, "undo_follow", "https://remote.example/users/dan", "3")]);
    setAck(7);
    assert.equal(await sidecar.processClientTasks(), 1);
    assert.deepEqual(fake.clientAcks, [{ id: 7, result: "handed_off", error_code: null, actor: null }]);
    assert.equal(deliveries.length, 1);
    const undo = deliveries[0].body;
    assert.equal(undo.type, "Undo");
    assert.equal(undo.id, `${ALICE_URL}#follows/3/undo`);
    assert.equal((undo.object as Record<string, unknown>).id, `${ALICE_URL}#follows/3`);
    assert.ok("proof" in (undo.object as Record<string, unknown>));
  } finally {
    restore();
  }
});

Deno.test("a follow of an actor on a blocked domain is rejected and sends nothing", async () => {
  const { fake, sidecar, deliveries, setTasks, setAck, restore } = setup();
  try {
    setTasks([task(8, "follow", "@mallory@blocked.example", "9")]);
    setAck(8, "rejected");
    assert.equal(await sidecar.processClientTasks(), 1);
    assert.deepEqual(fake.clientAcks, [{ id: 8, result: "rejected", error_code: "blocked_domain", actor: null }]);
    assert.equal(deliveries.length, 0);
  } finally {
    restore();
  }
});

Deno.test("the following collection paginates when public and shows total only when hide_collections is true", async () => {
  const { fake, sidecar, restore } = setup();
  try {
    fake.overrides.set(`GET ${PREFIX}/actors/${ALICE}/following?limit=1`, {
      status: 200,
      response: fixture("following").response,
    });
    fake.overrides.set(`GET ${PREFIX}/actors/${ALICE}/following?limit=${COLLECTION_PAGE_SIZE}`, {
      status: 200,
      response: fixture("following").response,
    });

    // Default (hide_collections: false) exposes paginated first link and items.
    const publicRoot = await sidecar.handle(new Request(`${ALICE_URL}/following`, { headers: { accept: AS2 } }));
    assert.equal(publicRoot.status, 200);
    const publicJson = await publicRoot.json();
    assert.equal(publicJson.totalItems, 1);
    assert.equal(publicJson.first, `${ALICE_URL}/following?cursor=`);

    const firstPage = await sidecar.handle(new Request(publicJson.first, { headers: { accept: AS2 } }));
    assert.equal(firstPage.status, 200);
    const pageJson = await firstPage.json();
    assert.deepEqual(pageJson.orderedItems, ["https://remote.example/users/dan"]);

    // When hide_collections is true, only totalItems is exposed.
    fake.overrides.set(`GET ${PREFIX}/actors/${ALICE}`, {
      status: 200,
      response: { ...fixture("actor").response, hide_collections: true },
    });
    const hiddenRoot = await sidecar.handle(new Request(`${ALICE_URL}/following`, { headers: { accept: AS2 } }));
    assert.equal(hiddenRoot.status, 200);
    const hiddenJson = await hiddenRoot.json();
    assert.equal(hiddenJson.totalItems, 1);
    assert.equal(hiddenJson.first, undefined);
    assert.equal(hiddenJson.orderedItems, undefined);
    assert.ok(!JSON.stringify(hiddenJson).includes("remote.example"));
  } finally {
    restore();
  }
});

Deno.test("block and unblock client tasks send Block with ResolvedActor ack and Undo(Block) with matching ID", async () => {
  const { fake, sidecar, deliveries, setTasks, setAck, restore } = setup();
  try {
    setTasks([
      task(10, "block", "@mallory@remote.example", "42"),
      task(11, "unblock", "https://remote.example/users/mallory", "42"),
    ]);
    setAck(10);
    setAck(11);
    assert.equal(await sidecar.processClientTasks(), 2);
    assert.equal(fake.clientAcks[0].result, "handed_off");
    assert.deepEqual(fake.clientAcks[0].actor, {
      iri: "https://remote.example/users/mallory",
      type: "Person",
      inbox: "https://remote.example/users/mallory/inbox",
      shared_inbox: "https://remote.example/inbox",
      name: "Mallory",
      handle: "@mallory@remote.example",
      url: null,
      icon: null,
      image: null,
      locked: false,
      indexable: false,
    });
    assert.deepEqual(fake.clientAcks[1], { id: 11, result: "handed_off", error_code: null, actor: null });

    assert.equal(deliveries.length, 2);
    const block = deliveries[0].body;
    assert.equal(block.type, "Block");
    assert.equal(block.id, `${ALICE_URL}#blocks/42`);
    assert.equal(block.actor, ALICE_URL);
    assert.equal(block.to, "https://remote.example/users/mallory");
    assert.equal(block.object, "https://remote.example/users/mallory");
    assert.ok(!JSON.stringify(block).includes("Public"));

    const unblock = deliveries[1].body;
    assert.equal(unblock.type, "Undo");
    assert.equal(unblock.id, `${ALICE_URL}#blocks/42/undo`);
    assert.equal(unblock.to, "https://remote.example/users/mallory");
    assert.deepEqual((unblock.object as Record<string, unknown>).id, `${ALICE_URL}#blocks/42`);
    assert.deepEqual((unblock.object as Record<string, unknown>).type, "Block");
    assert.ok("proof" in (unblock.object as Record<string, unknown>));
  } finally {
    restore();
  }
});

Deno.test("flag client task sends Flag from server actor with object_iris and content, and rejects blocked domains", async () => {
  const { fake, sidecar, deliveries, setTasks, setAck, restore } = setup();
  try {
    const serverActorUrl = `${ORIGIN}/ap/actors/${SERVER_ACTOR_ID}`;
    setTasks([
      task(12, "flag", "https://remote.example/users/mallory", null, {
        actor_public_id: SERVER_ACTOR_ID,
        object_iris: ["https://remote.example/users/mallory", "https://remote.example/notes/99"],
        content: "Spam link",
      }),
      task(13, "flag", "https://blocked.example/users/eve", null, {
        actor_public_id: SERVER_ACTOR_ID,
        object_iris: ["https://blocked.example/users/eve"],
        content: "Abuse",
      }),
    ]);
    setAck(12);
    setAck(13, "rejected");
    assert.equal(await sidecar.processClientTasks(), 2);
    assert.deepEqual(fake.clientAcks[0], { id: 12, result: "handed_off", error_code: null, actor: null });
    assert.deepEqual(fake.clientAcks[1], { id: 13, result: "rejected", error_code: "blocked_domain", actor: null });

    assert.equal(deliveries.length, 1);
    const flag = deliveries[0].body;
    assert.equal(flag.type, "Flag");
    assert.equal(flag.id, `${serverActorUrl}#flags/12`);
    assert.equal(flag.actor, serverActorUrl);
    assert.equal(flag.to, "https://remote.example/users/mallory");
    assert.deepEqual(flag.object, ["https://remote.example/users/mallory", "https://remote.example/notes/99"]);
    assert.equal(flag.content, "Spam link");
  } finally {
    restore();
  }
});

Deno.test("vote client task sends Create(Note) with name and inReplyTo to poll author, and rejects invalid or blocked votes", async () => {
  const { fake, sidecar, deliveries, setTasks, setAck, restore } = setup();
  try {
    setTasks([
      task(14, "vote", "https://remote.example/users/carol", null, {
        object_iris: ["https://remote.example/notes/poll-1"],
        content: "Red",
      }),
      task(15, "vote", "https://remote.example/users/carol", null, {
        object_iris: ["https://blocked.example/notes/poll-2"],
        content: "Red",
      }),
      task(16, "vote", "https://remote.example/users/carol", null, {
        object_iris: [],
        content: "",
      }),
    ]);
    setAck(14);
    setAck(15, "rejected");
    setAck(16, "rejected");
    assert.equal(await sidecar.processClientTasks(), 3);
    assert.deepEqual(fake.clientAcks, [
      { id: 14, result: "handed_off", error_code: null, actor: null },
      { id: 15, result: "rejected", error_code: "blocked_domain", actor: null },
      { id: 16, result: "rejected", error_code: "invalid_vote", actor: null },
    ]);

    assert.equal(deliveries.length, 1);
    const voteCreate = deliveries[0].body;
    assert.equal(voteCreate.type, "Create");
    assert.equal(voteCreate.id, `${ALICE_URL}#votes/14/create`);
    assert.equal(voteCreate.actor, ALICE_URL);
    assert.equal(voteCreate.to, "https://remote.example/users/carol");
    const voteNote = voteCreate.object as Record<string, unknown>;
    assert.equal(voteNote.id, `${ALICE_URL}#votes/14`);
    assert.equal(voteNote.type, "Note");
    assert.equal(voteNote.attributedTo, ALICE_URL);
    assert.equal(voteNote.name, "Red");
    assert.equal(voteNote.inReplyTo, "https://remote.example/notes/poll-1");
    assert.equal(voteNote.to, "https://remote.example/users/carol");
  } finally {
    restore();
  }
});

Deno.test("follow ackClientTask runs before sending Follow and skips delivery when Claire rejects", async () => {
  const { fake, sidecar, deliveries, setTasks, restore } = setup();
  try {
    let ackCountWhenFollowSent = -1;
    const baseFetch = globalThis.fetch;
    globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
      const request = new Request(input, init);
      if (request.method === "POST") {
        ackCountWhenFollowSent = fake.clientAcks.length;
      }
      return await baseFetch(request);
    };
    setTasks([task(20, "follow", "@carol@remote.example", "20")]);
    fake.overrides.set(`POST ${PREFIX}/client-tasks/20/ack`, { status: 200, response: { id: 20, status: "handed_off" } });
    assert.equal(await sidecar.processClientTasks(), 1);
    assert.equal(ackCountWhenFollowSent, 1);
    assert.equal(deliveries.length, 1);

    // If Claire rejects the follow ack (e.g. already_following), no Follow is sent.
    setTasks([task(21, "follow", "@dan@remote.example", "21")]);
    fake.overrides.set(`POST ${PREFIX}/client-tasks/21/ack`, { status: 200, response: { id: 21, status: "rejected" } });
    assert.equal(await sidecar.processClientTasks(), 1);
    assert.equal(deliveries.length, 1);
    assert.equal(sidecar.outboxCounters.rejected, 1);
  } finally {
    restore();
  }
});

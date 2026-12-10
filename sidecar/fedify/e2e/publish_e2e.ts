// End-to-end publish (phase FP3 completion criterion of unit FP3-3): a document that was published on a real Claire process arrives at a test inbox with a valid signature.
//
// The Python test tests/test_fedify_sidecar.py starts Claire, publishes three documents through the public API, retracts the second one (the removal of a privacy trigger), withdraws the third one (the 발행 취소 of the owner, PUBLISH_VIEW_AND_PREVIEW_DESIGN.md PV7), and runs this file. It is not in tests/, because it needs a Claire process.
// The remote server is in this process: it is a capture of deliveries, with the name remote.example (design Section 13, FS1 forbids a loopback address).
//
// Environment: CLAIRE_FEDIFY_SOCKET, CLAIRE_FEDIFY_SERVICE_KEY_FILE, E2E_ACTOR (public ID of the actor), E2E_OBJECT (public ID of the published object), E2E_GONE (public ID of the retracted object), E2E_WITHDRAWN (public ID of the withdrawn object).

import assert from "node:assert/strict";
import { getDocumentLoader, MemoryKvStore, verifyRequest } from "@fedify/fedify";
import { InternalApi } from "../src/internal_api.ts";
import { Sidecar } from "../src/sidecar.ts";

const AS2 = "application/activity+json";

Deno.test("a published document of a real Claire arrives at a test inbox with a valid signature", async () => {
  const socketPath = Deno.env.get("CLAIRE_FEDIFY_SOCKET")!;
  const actorId = Deno.env.get("E2E_ACTOR")!;
  const objectId = Deno.env.get("E2E_OBJECT")!;
  const goneId = Deno.env.get("E2E_GONE")!;
  const withdrawnId = Deno.env.get("E2E_WITHDRAWN")!;
  const key = Deno.readFileSync(Deno.env.get("CLAIRE_FEDIFY_SERVICE_KEY_FILE")!);
  const realFetch = globalThis.fetch;
  const client = Deno.createHttpClient({ proxy: { transport: "unix", path: socketPath } });
  // The internal API uses the real fetch on the Unix socket, the same as src/main.ts.
  const api = new InternalApi({ key, transport: (request) => realFetch(request, { client }) });
  const sidecar = new Sidecar({ api, kv: new MemoryKvStore() });
  const origin = (await sidecar.config()).canonical_origin;
  const actorRecord = await api.actor(actorId);
  const apPrefix = actorRecord?.portable_did ? `${origin}/.well-known/apgateway/${actorRecord.portable_did}/ap` : `${origin}/ap`;
  const actorUrl = `${apPrefix}/actors/${actorId}`;
  const objectUrl = `${apPrefix}/objects/${objectId}`;
  const goneUrl = `${apPrefix}/objects/${goneId}`;
  const withdrawnUrl = `${apPrefix}/objects/${withdrawnId}`;
  // The text of a withdrawn object: federation.withdrawn.name in the locale of the account (Korean here) and WITHDRAWN_MASK_HTML of Claire.
  const withdrawnName = "발행을 취소했습니다";
  const mask = "<p>▒▒▒▒▒▒▒▒▒▒▒▒ ▒▒▒▒▒▒▒ ▒▒▒▒▒▒▒▒▒▒<br>▒▒▒▒▒ ▒▒▒▒▒▒▒▒ ▒▒▒▒▒▒</p>";

  // The test inbox.
  const deliveries: { url: string; request: Request; body: Record<string, unknown> }[] = [];
  globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const request = new Request(input, init);
    assert.equal(request.method, "POST", `unexpected outbound ${request.method} ${request.url}`);
    deliveries.push({ url: request.url, request: request.clone(), body: JSON.parse(await request.text()) });
    return new Response(null, { status: 202 });
  };
  const get = (url: string) => sidecar.handle(new Request(url, { headers: { accept: AS2 } }));

  try {
    // Five tasks: Create of the first document, Create of the second document (retracted, thus rejected), Delete of the second document, and Create and Update of the third document (withdrawn).
    assert.equal(await sidecar.processOutboxTasks(), 5);
    assert.deepEqual(sidecar.outboxCounters, { handed_off: 4, rejected: 1, failed: 0 });

    // The follower on the blocked domain gets nothing. The other follower gets the four activities at its shared inbox.
    assert.deepEqual(deliveries.map((d) => `${d.body.type} ${d.url}`), ["Create https://remote.example/inbox", "Delete https://remote.example/inbox", "Create https://remote.example/inbox", "Update https://remote.example/inbox"]);
    const [create, del, , withdraw] = deliveries;
    assert.equal(create.body.id, `${objectUrl}#create`);
    assert.equal(create.body.actor, actorUrl);
    assert.ok(create.body.to === "as:Public" || create.body.to === "https://www.w3.org/ns/activitystreams#Public", String(create.body.to));
    assert.equal(create.body.cc, `${actorUrl}/followers`);
    const article = create.body.object as Record<string, string>;
    assert.deepEqual([article.id, article.type, article.attributedTo, article.name], [objectUrl, "Article", actorUrl, "First Post"]);
    // RD21: the object has the summary (the title here: no extraction) and the share link, never the body.
    // The url is the permalink of the document (PERMALINK_UNIFICATION_DESIGN.md U11).
    assert.ok(article.url.startsWith(`${origin}/silvercord/`), article.url);
    assert.ok(article.content.startsWith("<p>First Post</p>") && article.content.includes(`href="${article.url}"`) && !article.content.includes("world") && !article.content.includes("<script"), article.content);
    const delObject = del.body.object as Record<string, unknown>;
    assert.deepEqual({ id: delObject.id, type: delObject.type }, { id: goneUrl, type: "Tombstone" });
    assert.equal(del.body.id, `${goneUrl}#delete`);
    // A withdraw is an edit (PV7): an Update of the same Article with the title of a withdrawn publication, the mask in place of its text, and the same permalink. No Delete goes out for it.
    const masked = withdraw.body.object as Record<string, string>;
    assert.ok(String(withdraw.body.id).startsWith(`${withdrawnUrl}#updates/`), String(withdraw.body.id));
    assert.deepEqual([masked.id, masked.type, masked.attributedTo, masked.name, masked.summary], [withdrawnUrl, "Article", actorUrl, withdrawnName, mask]);
    assert.ok(masked.url.startsWith(`${origin}/silvercord/`), masked.url);
    assert.equal(masked.content, `${mask}<p><a href="${masked.url}" rel="noopener noreferrer">${masked.url}</a></p>`);
    assert.ok(!JSON.stringify(withdraw.body).includes("Third Post"));

    // The signature is valid for the key in the actor document, which is the key that Claire keeps.
    const standard = getDocumentLoader();
    const remoteLoader = async (url: string) => {
      if (!url.startsWith(`${origin}/`)) return await standard(url);
      return { contextUrl: null, documentUrl: url, document: await (await get(url)).json() };
    };
    for (const delivery of deliveries) {
      assert.equal((await verifyRequest(delivery.request, { documentLoader: remoteLoader, contextLoader: remoteLoader }))?.ownerId?.href, actorUrl);
    }

    // Claire has the acknowledgements: no task is ready.
    assert.equal(await sidecar.processOutboxTasks(), 0);
    assert.equal(deliveries.length, 4);

    // The object path: the Article that was delivered, and a Tombstone for the retracted object.
    const fetched = await get(objectUrl);
    assert.equal(fetched.status, 200);
    const document = await fetched.json();
    assert.deepEqual([document.id, document.type, document.name, document.content, document.url], [objectUrl, "Article", article.name, article.content, article.url]);
    // The collections of the object (contract 1.30): Fedify OrderedCollection dispatchers serve native responses from structured Claire data.
    assert.equal(document.replies, `${objectUrl}/replies`);
    assert.deepEqual([document.likes, document.shares], [{ id: `${objectUrl}/likes`, type: "OrderedCollection", totalItems: 0 }, { id: `${objectUrl}/shares`, type: "OrderedCollection", totalItems: 0 }]);
    const replies = await (await get(`${objectUrl}/replies`)).json();
    assert.deepEqual([replies.type, replies.totalItems, replies.first], ["OrderedCollection", 0, `${objectUrl}/replies?cursor=0`]);
    const repliesPage = await (await get(replies.first)).json();
    assert.deepEqual([repliesPage.type, repliesPage.partOf, repliesPage.orderedItems ?? []], ["OrderedCollectionPage", `${objectUrl}/replies`, []]);
    const likes = await (await get(`${objectUrl}/likes`)).json();
    assert.deepEqual([likes.id, likes.type, likes.totalItems], [`${objectUrl}/likes`, "OrderedCollection", 0]);
    assert.equal((await get(`${goneUrl}/replies`)).status, 404);
    // The renditions (phase E4b, contract 1.20): the object at its ID names the collection of its renditions, the collection has the document object first and the rendition object of "concise", and the rendition object names its document. A delivery has no claire: field.
    assert.equal(document["claire:renditions"], `${objectUrl}/renditions`);
    assert.ok(!("claire:renditions" in (create.body.object as Record<string, unknown>)));
    const renditions = await (await get(`${objectUrl}/renditions`)).json();
    assert.equal(renditions.type, "OrderedCollection");
    assert.equal(renditions.orderedItems.length, 2);
    assert.equal(renditions.orderedItems[0], objectUrl);
    const rendition = await (await get(renditions.orderedItems[1])).json();
    assert.deepEqual([rendition.type, rendition["claire:renditionOf"], rendition["claire:template"], rendition["claire:templateVersion"]], ["Article", objectUrl, "concise", "concise-v1"]);
    assert.ok(String(rendition.url).endsWith("/renditions/concise"));
    // The body needs the signature of the server actor of another Claire server.
    assert.equal((await get(`${renditions.orderedItems[1]}/body`)).status, 404);
    const gone = await get(`${origin}/ap/objects/${goneId}`);
    assert.equal(gone.status, 410);
    assert.deepEqual([(await gone.json()).type], ["Tombstone"]);
    // The withdrawn object exists at its ID with the mask and its collections; it offers no body and no rendition.
    const kept = await get(withdrawnUrl);
    assert.equal(kept.status, 200);
    const keptDocument = await kept.json();
    assert.deepEqual([keptDocument.id, keptDocument.type, keptDocument.name, keptDocument.summary, keptDocument.url], [withdrawnUrl, "Article", withdrawnName, mask, masked.url]);
    assert.ok(!("claire:body" in keptDocument) && !("claire:bodyHash" in keptDocument) && !("claire:sourceKey" in keptDocument));
    assert.equal((await get(`${withdrawnUrl}/replies`)).status, 200);
    assert.deepEqual((await (await get(`${withdrawnUrl}/renditions`)).json()).orderedItems, []);

    // The outbox collection has the published object only: not the retracted one and not the withdrawn one.
    const actor = await (await get(actorUrl)).json();
    assert.equal(actor.outbox, `${actorUrl}/outbox`);
    const outbox = await (await get(actor.outbox)).json();
    assert.equal(outbox.totalItems, 1);
    const page = await (await get(outbox.first)).json();
    assert.deepEqual(page.orderedItems.map((item: { type: string; object: string }) => `${item.type} ${item.object}`), [`Create ${objectUrl}`]);
  } finally {
    globalThis.fetch = realFetch;
    client.close();
  }
});

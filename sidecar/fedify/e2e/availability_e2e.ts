// End-to-end availability of another server (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 7, unit FS4): the sidecar code and a real Claire process.
//
// The Python test tests/test_server_availability_e2e.py starts Claire and runs this file one time for each phase (E2E_PHASE). It checks the rows of Claire between the phases.
// The other server dead.example is in this process, as in follow_e2e.ts: a key pair, actor documents, and an inbox that answers with the next status of a list (202 when the list is empty). The fetch of Fedify goes through the delivery journal of the sidecar, as main.ts sets it, so each delivery goes into the delivery results.
//
// Phases:
// - fail: the client task of Claire (Reject of the follower dan) goes to the inbox of dan, which refuses the two signature forms. The report gives Claire the failed delivery.
// - days: reports of failed deliveries on six later UTC days (the clock of the report) make the server unavailable. Then the sidecar gives no follower on dead.example as a recipient, and no request goes to dead.example.
// - recover: dan sends a signed Follow. The sidecar gives it to Claire, sends the Accept, and the report gives Claire the good delivery.
//
// Environment: CLAIRE_FEDIFY_SOCKET, CLAIRE_FEDIFY_SERVICE_KEY_FILE, E2E_ACTOR (public ID of the local actor), E2E_PHASE.

import assert from "node:assert/strict";
import { generateCryptoKeyPair, MemoryKvStore, signRequest } from "@fedify/fedify";
import { CryptographicKey, Endpoints, Follow, Person } from "@fedify/fedify/vocab";
import { InternalApi } from "../src/internal_api.ts";
import { Sidecar } from "../src/sidecar.ts";

const AS2 = "application/activity+json";
const DEAD = "dead.example";
const DAN = `https://${DEAD}/users/dan`;

Deno.test(`the availability of another server with a real Claire: ${Deno.env.get("E2E_PHASE")}`, async () => {
  const phase = Deno.env.get("E2E_PHASE")!;
  const actorId = Deno.env.get("E2E_ACTOR")!;
  const realFetch = globalThis.fetch;
  const client = Deno.createHttpClient({ proxy: { transport: "unix", path: Deno.env.get("CLAIRE_FEDIFY_SOCKET")! } });
  // The internal API uses the real fetch on the Unix socket, the same as src/main.ts.
  const api = new InternalApi({ key: Deno.readFileSync(Deno.env.get("CLAIRE_FEDIFY_SERVICE_KEY_FILE")!), transport: (request) => realFetch(request, { client }) });
  const sidecar = new Sidecar({ api, kv: new MemoryKvStore() });
  const origin = (await sidecar.config()).canonical_origin;
  const actorRecord = await api.actor(actorId);
  const actorUrl = actorRecord?.portable_did ? `${origin}/.well-known/apgateway/${actorRecord.portable_did}/ap/actors/${actorId}` : `${origin}/ap/actors/${actorId}`;

  const remoteKeys = await generateCryptoKeyPair("RSASSA-PKCS1-v1_5");
  const remoteActor = async (iri: string) =>
    await new Person({
      id: new URL(iri),
      preferredUsername: iri.split("/").pop(),
      inbox: new URL(`${iri}/inbox`),
      endpoints: new Endpoints({ sharedInbox: new URL(`${new URL(iri).origin}/inbox`) }),
      publicKey: new CryptographicKey({ id: new URL(`${iri}#main-key`), owner: new URL(iri), publicKey: remoteKeys.publicKey }),
    }).toJsonLd();
  // The statuses of the next inbox POSTs of dead.example.
  const statuses: number[] = phase === "fail" ? [401, 401] : [];
  const requests: string[] = [];
  globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const request = new Request(input, init);
    assert.ok(new URL(request.url).hostname.endsWith(".example"), `unexpected outbound request to ${request.url}`);
    requests.push(`${request.method} ${request.url}`);
    if (request.method === "GET") return new Response(JSON.stringify(await remoteActor(request.url.split("#")[0])), { headers: { "content-type": AS2 } });
    await request.body?.cancel();
    return new Response(null, { status: statuses.shift() ?? 202 });
  };
  const posts = () => requests.filter((request) => request.startsWith("POST "));

  try {
    if (phase === "fail") {
      // The Reject of the follower dan: the inbox refuses the two signature forms, so the attempt failed (decision A2).
      assert.equal(await sidecar.processClientTasks(), 1);
      assert.deepEqual(posts(), [`POST ${DAN}/inbox`, `POST ${DAN}/inbox`]);
      await sidecar.runServerReports();
    } else if (phase === "days") {
      // Six reports with failed deliveries on the six UTC days after the first failure, in the order of time: Claire counts only a day that is later than the last counted day. The seventh different day makes the server unavailable (decision A1); only the last report names it.
      const now = Date.now() / 1000;
      const made: string[][] = [];
      for (let day = 1; day <= 6; day += 1) {
        const at = now + day * 86400;
        made.push((await api.deliveryResults([{ host: DEAD, succeeded: 0, failed: 1, last_success_at: null, last_failure_at: at, last_error: "timeout" }])).unavailable);
      }
      assert.deepEqual(made, [[], [], [], [], [], [DEAD]]);
      // The sidecar reads the new rules: the follower on dead.example is not a recipient, the follower on another server is.
      assert.equal(await sidecar.isUnavailable(DEAD), true);
      assert.deepEqual((await sidecar.deliveryRecipients(actorId)).map((recipient) => recipient.id?.href), ["https://remote.example/users/bob"]);
      // Claire gives no client task for dead.example: it rejected the task with server_unavailable.
      assert.equal(await sidecar.processClientTasks(), 0);
      assert.deepEqual(requests, []);
    } else if (phase === "recover") {
      assert.equal(await sidecar.isUnavailable(DEAD), true);
      // A verified inbound request of the server: Claire processes it as each other request, and the state unavailable ends (Section 7.1 item 4, decision A3).
      const follow = new Follow({ id: new URL(`https://${DEAD}/activities/follow-dan`), actor: new URL(DAN), object: new URL(actorUrl) });
      const document = await follow.toJsonLd() as Record<string, unknown>;
      const signed = await signRequest(new Request(`${actorUrl}/inbox`, { method: "POST", headers: { "content-type": AS2 }, body: JSON.stringify(document) }), remoteKeys.privateKey, new URL(`${DAN}#main-key`));
      const response = await sidecar.handle(signed);
      await response.body?.cancel();
      assert.equal(response.status, 202);
      assert.equal(sidecar.counters.accepted, 1);
      // The reply to the verified activity is sent, and its good delivery goes to Claire.
      assert.deepEqual(posts(), [`POST ${DAN}/inbox`]);
      // The sidecar reads the rules again when the entity tag in the config changes; the Python test checks the state in Claire.
      await sidecar.runServerReports();
    } else {
      throw new Error(`unknown phase: ${phase}`);
    }
  } finally {
    globalThis.fetch = realFetch;
    client.close();
  }
});

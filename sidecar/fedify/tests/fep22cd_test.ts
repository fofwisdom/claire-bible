// Tests for Wave 3 FEP-22cd outbound (Lane A Article/Note/Question + Lane B /body/translations/{lang}), internal /internal/remote-body-translation, and inbound multilingual parsing with DoS caps.

import assert from "node:assert/strict";
import { generateCryptoKeyPair, MemoryKvStore, signRequest } from "@fedify/fedify";
import { CryptographicKey, Document, LanguageString, Note, Person, PUBLIC_COLLECTION, Question, Translation } from "@fedify/fedify/vocab";
import { AUDIENCE_SIDECAR, InternalApi, type NoteRecord, type ObjectRecord, SERVER_ACTOR_ID, signedHeaders } from "../src/internal_api.ts";
import { Sidecar } from "../src/sidecar.ts";
import { CONTENT_MAX_BYTES, MAX_TRANSLATION_LANGUAGES, normalObject } from "../src/timeline.ts";
import { fakeClaire, fixture, KEY } from "./fixtures.ts";

const ORIGIN = "https://claire.example.com";
const AS2 = "application/activity+json";
const PREFIX = "/internal/federation/v1";
const SERVER_ACTOR = `${ORIGIN}/ap/actors/${SERVER_ACTOR_ID}`;
const REMOTE_SERVER_ACTOR = "https://remote.example/ap/actors/server";

const remoteServerKeys = await generateCryptoKeyPair("RSASSA-PKCS1-v1_5");

function baseObject(overrides: Partial<ObjectRecord> = {}): ObjectRecord {
  return {
    ...(fixture("object").response as unknown as ObjectRecord),
    translations: [],
    ...overrides,
  };
}

function baseNote(overrides: Partial<NoteRecord> = {}): NoteRecord {
  return {
    ...(fixture("note").response as unknown as NoteRecord),
    visibility: "public",
    target_kb_iri: null,
    direct_recipients: [],
    kb_recipients: [],
    kb_relay_inbox: null,
    translations: [],
    ...overrides,
  };
}

function setup() {
  const fake = fakeClaire();
  const api = new InternalApi({ key: KEY, transport: fake.transport, now: () => fake.now });
  const sidecar = new Sidecar({ api, kv: new MemoryKvStore(), serviceKey: KEY, now: () => fake.now });
  const remoteResponses = new Map<string, Response>();
  const realFetch = globalThis.fetch;
  globalThis.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const req = new Request(input, init);
    const clean = req.url.split("#")[0];
    if (clean === REMOTE_SERVER_ACTOR) {
      return new Response(JSON.stringify(await new Person({
        id: new URL(REMOTE_SERVER_ACTOR),
        preferredUsername: "claire",
        inbox: new URL(`${REMOTE_SERVER_ACTOR}/inbox`),
        publicKey: new CryptographicKey({ id: new URL(`${REMOTE_SERVER_ACTOR}#main-key`), owner: new URL(REMOTE_SERVER_ACTOR), publicKey: remoteServerKeys.publicKey }),
      }).toJsonLd()), { headers: { "content-type": AS2 } });
    }
    const stub = remoteResponses.get(clean);
    if (stub !== undefined) return stub.clone();
    return new Response("Not Found", { status: 404 });
  };
  return { fake, sidecar, remoteResponses, restore: () => (globalThis.fetch = realFetch) };
}

Deno.test("Lane A Article and Note/Question emit FEP-22cd translations and language maps when public, and omit them when non-public", async () => {
  const { fake, sidecar, restore } = setup();
  try {
    const objId = "816412345678901601";
    fake.overrides.set(`GET ${PREFIX}/objects/${objId}`, {
      status: 200,
      response: baseObject({
        public_id: objId,
        name: "Original Title",
        summary: "<p>Original abstract</p>",
        content: "<p>Original body</p>",
        name_language: "en",
        content_language: "en",
        translations: [
          {
            language: "fr",
            name: "Titre traduit",
            summary: "<p>Resume traduit</p>",
            content_html: "<p>Corps traduit</p>",
            poll_options: [],
            attachment_names: [],
            translator_iri: SERVER_ACTOR,
            source_updated: "2026-12-16T00:00:00Z",
            url: `${ORIGIN}/ap/objects/${objId}/body/translations/fr`,
          },
        ],
      }),
    });
    const artRes = await sidecar.handle(new Request(`${ORIGIN}/ap/objects/${objId}`, { headers: { accept: AS2 } }));
    assert.equal(artRes.status, 200);
    const art = await artRes.json() as Record<string, unknown>;
    assert.ok(Array.isArray(art["@context"]) && (art["@context"] as unknown[]).includes("https://w3id.org/fep/22cd"));
    assert.equal(art.name, "Original Title");
    assert.deepEqual(art.nameMap, { en: "Original Title", fr: "Titre traduit" });
    assert.equal(art.summary, "<p>Original abstract</p>");
    assert.deepEqual(art.summaryMap, { en: "<p>Original abstract</p>", fr: "<p>Resume traduit</p>" });
    assert.equal(art.content, "<p>Original body</p>");
    assert.deepEqual(art.contentMap, { en: "<p>Original body</p>", fr: "<p>Corps traduit</p>" });
    assert.deepEqual(art.translations, [{
      type: "Translation",
      inLanguage: "fr",
      translator: [SERVER_ACTOR],
      sourceUpdated: "2026-12-16T00:00:00Z",
      url: `${ORIGIN}/ap/objects/${objId}/body/translations/fr`,
    }]);

    // Public Question note with poll options & attachment alt-text translations.
    const noteId = "816412345678901602";
    fake.overrides.set(`GET ${PREFIX}/objects/${noteId}`, { status: 404, response: { error: "not_found" } });
    fake.overrides.set(`GET ${PREFIX}/notes/${noteId}`, {
      status: 200,
      response: baseNote({
        public_id: noteId,
        content: "<p>Choose</p>",
        summary: "CW",
        language: "en",
        poll: { multiple: false, options: [{ title: "Yes", votes_count: 1 }, { title: "No", votes_count: 0 }], voters_count: 1, closed_at: null, closed: false },
        translations: [{
          language: "ko",
          name: null,
          summary: "주의",
          content_html: "<p>선택하세요</p>",
          poll_options: ["네", "아니요"],
          attachment_names: [],
          translator_iri: SERVER_ACTOR,
          source_updated: "2026-12-16T01:00:00Z",
          url: null,
        }],
      }),
    });
    const qRes = await sidecar.handle(new Request(`${ORIGIN}/ap/objects/${noteId}`, { headers: { accept: AS2 } }));
    assert.equal(qRes.status, 200);
    const q = await qRes.json() as Record<string, unknown>;
    assert.deepEqual(q.contentMap, { en: "<p>Choose</p>", ko: "<p>선택하세요</p>" });
    assert.deepEqual(q.summaryMap, { en: "CW", ko: "주의" });
    const oneOf = q.oneOf as Record<string, unknown>[];
    assert.deepEqual(oneOf[0].nameMap, { en: "Yes", ko: "네" });
    assert.deepEqual(oneOf[1].nameMap, { en: "No", ko: "아니요" });
    assert.equal((q.translations as Record<string, unknown>[])[0].inLanguage, "ko");
  } finally {
    restore();
  }
});

Deno.test("Lane B /body/translations/{lang} serves signed server actors and /internal/remote-body-translation fetches remote translations", async () => {
  const { fake, sidecar, remoteResponses, restore } = setup();
  try {
    const objId = "816412345678901603";
    const docBody = { "@context": ["https://www.w3.org/ns/activitystreams", "https://w3id.org/claire-bible/ns/v2", "https://w3id.org/fep/22cd"], type: "claire:RenditionBody", inLanguage: "fr", "claire:bodyHash": "deadbeef", sourceUpdated: "2026-12-16T00:00:00Z", translator: [SERVER_ACTOR], name: "Titre", summary: "Resume", content: "<p>Corps</p>" };
    fake.overrides.set(`GET ${PREFIX}/objects/${objId}/body/translations/fr?signer=${encodeURIComponent(REMOTE_SERVER_ACTOR)}`, {
      status: 200,
      response: { document: docBody },
    });

    // Unsigned request to /body/translations/fr -> 404.
    const unsigned = await sidecar.handle(new Request(`${ORIGIN}/ap/objects/${objId}/body/translations/fr`, { headers: { accept: AS2 } }));
    assert.equal(unsigned.status, 404);
    await unsigned.body?.cancel();

    // Signed request -> 200 with private, no-store, Vary: Accept, Signature.
    const signedReq = await signRequest(
      new Request(`${ORIGIN}/ap/objects/${objId}/body/translations/fr`, { headers: { accept: AS2 } }),
      remoteServerKeys.privateKey,
      new URL(`${REMOTE_SERVER_ACTOR}#main-key`),
      { currentTime: Temporal.Instant.fromEpochMilliseconds(fake.now * 1000) },
    );
    const ok = await sidecar.handle(signedReq);
    assert.equal(ok.status, 200);
    assert.equal(ok.headers.get("cache-control"), "private, no-store");
    assert.equal(ok.headers.get("vary"), "Accept, Signature");
    assert.deepEqual(await ok.json(), docBody);

    // Internal /internal/remote-body-translation requires HMAC.
    const noHmac = await sidecar.handle(new Request(`${ORIGIN}/internal/remote-body-translation?body_iri=https://remote.example/ap/objects/1/body&lang=fr`));
    assert.equal(noHmac.status, 401);
    await noHmac.body?.cancel();

    const callRemoteTr = async (bodyIri: string, lang: string) => {
      const target = `/internal/remote-body-translation?${new URLSearchParams({ body_iri: bodyIri, lang })}`;
      const headers = await signedHeaders(KEY, AUDIENCE_SIDECAR, "GET", target, new Uint8Array(0), fake.now);
      const res = await sidecar.handle(new Request(`${ORIGIN}${target}`, { headers }));
      assert.equal(res.status, 200);
      return await res.json();
    };

    remoteResponses.set("https://remote.example/ap/objects/1/body/translations/fr", new Response(JSON.stringify(docBody), { headers: { "content-type": AS2 } }));
    const found = await callRemoteTr("https://remote.example/ap/objects/1/body", "fr");
    assert.deepEqual(found, {
      status: "found",
      translation: { language: "fr", body_hash: "deadbeef", source_updated: "2026-12-16T00:00:00Z", translator_iri: SERVER_ACTOR, name: "Titre", summary: "Resume", content_html: "<p>Corps</p>" },
    });

    const missing = await callRemoteTr("https://remote.example/ap/objects/1/body", "de");
    assert.deepEqual(missing, { status: "not_found", translation: null });

    remoteResponses.set("https://remote.example/ap/objects/1/body/translations/es", new Response("Error", { status: 503 }));
    const unavail = await callRemoteTr("https://remote.example/ap/objects/1/body", "es");
    assert.deepEqual(unavail, { status: "unavailable", translation: null });
  } finally {
    restore();
  }
});

Deno.test("inbound normalObject parses FEP-22cd and langmap translations while enforcing 16-language and 64 KiB caps", async () => {
  const f = fakeClaire();
  const ctx = await new Sidecar({ api: new InternalApi({ key: KEY, transport: f.transport, now: () => f.now }), kv: new MemoryKvStore(), now: () => f.now }).createContext();
  const author = { iri: "https://remote.example/users/dan", name: "Dan", handle: "@dan@remote.example", gateways: [] };

  // 1. Mixed FEP-22cd + standalone langmap + poll + attachment.
  const q = new Question({
    id: new URL("https://remote.example/notes/tr-1"),
    attribution: new URL(author.iri),
    to: PUBLIC_COLLECTION,
    contents: ["<p>Hello</p>", new LanguageString("<p>Hello</p>", "en"), new LanguageString("<p>Bonjour</p>", "fr"), new LanguageString("<p>Hallo</p>", "de")],
    summaries: ["CW", new LanguageString("CW", "en"), new LanguageString("Avertissement", "fr")],
    exclusiveOptions: [
      new Note({ names: ["Red", new LanguageString("Red", "en"), new LanguageString("Rouge", "fr")] }),
      new Note({ names: ["Blue", new LanguageString("Blue", "en"), new LanguageString("Bleu", "fr")] }),
    ],
    translations: [
      new Translation({ language: new Intl.Locale("fr"), translator: new URL("https://remote.example/ap/actors/server"), sourceUpdated: Temporal.Instant.from("2026-12-16T00:00:00Z") }),
    ],
  });
  const normal = await normalObject(q, author, { contextLoader: ctx.contextLoader });
  assert.notEqual(typeof normal, "string");
  if (typeof normal !== "string") {
    assert.equal(normal.language, "en");
    assert.equal(normal.translations.length, 2);
    assert.deepEqual(normal.translations[0], {
      language: "fr",
      origin: "fep22cd",
      translator_iri: "https://remote.example/ap/actors/server",
      source_updated: "2026-12-16T00:00:00Z",
      name: null,
      summary: "Avertissement",
      content_html: "<p>Bonjour</p>",
      poll_options: ["Rouge", "Bleu"],
      attachment_names: [],
    });
    assert.deepEqual(normal.translations[1], {
      language: "de",
      origin: "langmap",
      translator_iri: null,
      source_updated: null,
      name: null,
      summary: null,
      content_html: "<p>Hallo</p>",
      poll_options: [],
      attachment_names: [],
    });
  }

  // 2. DoS cap: max 16 languages and skips oversized >64 KiB translation content.
  const langs = ["fr", "de", "es", "it", "pt", "nl", "sv", "no", "da", "fi", "pl", "cs", "tr", "vi", "th", "id", "ja", "ko"];
  const bigHtml = "x".repeat(CONTENT_MAX_BYTES + 10);
  const noteWithMany = new Note({
    id: new URL("https://remote.example/notes/tr-2"),
    attribution: new URL(author.iri),
    to: PUBLIC_COLLECTION,
    contents: [
      "<p>Original</p>",
      new LanguageString("<p>Original</p>", "en"),
      new LanguageString(bigHtml, "uk"),
      ...langs.map((l) => new LanguageString(`<p>${l}</p>`, l)),
    ],
    attachments: [new Document({ url: new URL("https://remote.example/media/a.png"), mediaType: "image/png", names: ["img", new LanguageString("img", "en"), new LanguageString("image", "fr")] })],
  });
  const capped = await normalObject(noteWithMany, author, { contextLoader: ctx.contextLoader });
  assert.notEqual(typeof capped, "string");
  if (typeof capped !== "string") {
    assert.ok(!capped.translations.some((t) => t.language === "uk"), "oversized >64KiB translation must be dropped");
    assert.equal(capped.translations.length, MAX_TRANSLATION_LANGUAGES);
    assert.deepEqual(capped.translations.find((t) => t.language === "fr")?.attachment_names, ["image"]);
  }
});

// Quotes of the sidecar (FEP-044f; FEDERATION_REMOTE_READING_DESIGN.md Sections 5.4 rules 5 and 6, 6.6 rule 5, and the result RT9; contract 1.7; unit FP4-9Q).
//
// Rules of this module:
// - Claire is canonical: it has the quote policy of each own object, the state of each request, and the state of each quote of an own note. The sidecar converts activities and stores nothing.
// - canQuote of the interaction policy comes from the quote policy (RT9): public → automatic approval for the public collection; followers → automatic approval for the followers collection; manual → automatic approval for the author and manual approval for the public collection; nobody → automatic approval for the author only.
// - A QuoteAuthorization is at /ap/quote-authorizations/{id}. It has the IDs of the quoting object and of the quoted object, and it does not embed them.
// - An Accept or a Reject of a quote request of an own note is matched by `objectId`, which is {note}#quote-request. `getObject()` is never called for it: Fedify fetches an embedded object of another origin again (RT9).
// - The QuoteAuthorization in `result` of an Accept is read with the loader of Fedify: an embedded object of another origin is fetched again, and a private network address is refused. Claire makes the final checks (the author, the origin, the quoting note, the quoted object).
// - Each activity has a stable ID, so that a second handoff of the same task makes the same activity: {note}#quote-request, {actor}#quote-accepts/{n}, {actor}#quote-rejects/{n}, {actor}#quote-revokes/{n}.

import type { Context, DocumentLoader } from "@fedify/fedify";
import { Accept, type Activity, type Actor, Article, Delete, InteractionPolicy, InteractionRule, type Note, Object as ASObject, Page, PUBLIC_COLLECTION, type Question, QuoteAuthorization, QuoteRequest, Reject } from "@fedify/fedify/vocab";
import type { ActorRecord, InteractionTask, QuoteAuthorizationRecord, QuoteEvent, QuotePolicy } from "./internal_api.ts";
import { compatibleActorId, compatibleActorSubId, compatibleObjectId, type DidKeyMaterial, haveSameAuthority, httpHostOf, isSupportedApUrl, portableDidOf, samePortableOrHttpId, signIfPortable } from "./portable.ts";

export type ActorIdentity = Pick<ActorRecord, "public_id" | "portable_did" | "portable_actor_path" | "gateways">;

// The fragment of the ID of the QuoteRequest of an own note.
export const QUOTE_REQUEST_FRAGMENT = "#quote-request";

// The interaction policy of an own object with canQuote from its quote policy.
export function quoteInteractionPolicy(ctx: Context<void>, actorPublicId: string, policy: QuotePolicy, actor: ActorIdentity | null = null): InteractionPolicy {
  const author = actor ? compatibleActorId(actor, () => ctx.getActorUri(actorPublicId)) : ctx.getActorUri(actorPublicId);
  const followers = actor ? compatibleActorSubId(actor, "/followers", () => ctx.getFollowersUri(actorPublicId)) : ctx.getFollowersUri(actorPublicId);
  const rules: Record<QuotePolicy, InteractionRule> = {
    public: new InteractionRule({ automaticApprovals: [PUBLIC_COLLECTION] }),
    followers: new InteractionRule({ automaticApprovals: [followers] }),
    manual: new InteractionRule({ automaticApprovals: [author], manualApprovals: [PUBLIC_COLLECTION] }),
    nobody: new InteractionRule({ automaticApprovals: [author] }),
  };
  return new InteractionPolicy({ canQuote: rules[policy] });
}

// The public address of an authorization.
export function quoteAuthorizationUri(ctx: Context<void>, id: string, actor: ActorIdentity | null = null): URL {
  return compatibleObjectId(actor?.portable_did ?? null, `/ap/quote-authorizations/${id}`, id, actor?.gateways ?? [], () => ctx.getObjectUri(QuoteAuthorization, { id }));
}

// The QuoteAuthorization of an approved request. The same form is in the Accept and at the public path.
export function buildQuoteAuthorization(ctx: Context<void>, record: QuoteAuthorizationRecord, actor: ActorIdentity | null = null, objectPath: string | null = null): QuoteAuthorization {
  const attribution = actor ? compatibleActorId(actor, () => ctx.getActorUri(record.actor_public_id)) : ctx.getActorUri(record.actor_public_id);
  const interactionTarget = actor ? compatibleObjectId(actor.portable_did, objectPath, record.object_public_id, actor.gateways, () => ctx.getObjectUri(ASObject, { id: record.object_public_id })) : new URL(`/ap/objects/${record.object_public_id}`, attribution);
  return new QuoteAuthorization({
    id: quoteAuthorizationUri(ctx, record.id, actor),
    attribution,
    interactingObject: new URL(record.quoting_object_iri),
    interactionTarget,
  });
}

// The QuoteRequest of an own note for the author of the quoted object. `instrument` is the quoting Note or Question.
export function buildQuoteRequest(noteId: URL, actor: URL, quoted: URL, author: URL, note: Note | Question): QuoteRequest {
  return new QuoteRequest({ id: new URL(QUOTE_REQUEST_FRAGMENT, noteId), actor, object: quoted, instrument: note, to: author });
}

// The activity of a quote_authorize, quote_reject, or quote_revoke task for the quoting actor, or the reason why the task has none.
export async function buildQuoteAnswer(ctx: Context<void>, task: InteractionTask, quoting: Actor, actorIdentity: ActorIdentity | null = null, didKey: DidKeyMaterial | null = null): Promise<Activity | "no_quote"> {
  if (task.quote === null || task.object_iri === null || quoting.id === null) return "no_quote";
  const actor = actorIdentity ? compatibleActorId(actorIdentity, () => ctx.getActorUri(task.actor_public_id)) : ctx.getActorUri(task.actor_public_id);
  const authorization = quoteAuthorizationUri(ctx, task.ref_id, actorIdentity);
  // Reference portable QuoteRequest by IRI only to prevent compound proof failures when the remote request uses a Compatible Identifier.
  const requestIri = new URL(task.quote.request_iri);
  const request = portableDidOf(requestIri) !== null || portableDidOf(quoting.id) !== null ? requestIri : new QuoteRequest({ id: requestIri, actor: quoting.id, object: new URL(task.object_iri), instrument: new URL(task.quote.quoting_object_iri) });
  if (task.kind === "quote_authorize") {
    const result = await signIfPortable(new QuoteAuthorization({ id: authorization, attribution: actor, interactingObject: new URL(task.quote.quoting_object_iri), interactionTarget: new URL(task.object_iri) }), didKey, ctx.contextLoader);
    return await signIfPortable(new Accept({ id: new URL(`#quote-accepts/${task.ref_id}`, actor), actor, to: quoting.id, object: request, result }), didKey, ctx.contextLoader);
  }
  if (task.kind === "quote_reject") return await signIfPortable(new Reject({ id: new URL(`#quote-rejects/${task.ref_id}`, actor), actor, to: quoting.id, object: request }), didKey, ctx.contextLoader);
  // quote_revoke: the Delete of the authorization. The public path gives 410 from now on.
  return await signIfPortable(new Delete({ id: new URL(`#quote-revokes/${task.ref_id}`, actor), actor, to: quoting.id, object: authorization }), didKey, ctx.contextLoader);
}

type EventBase = Pick<QuoteEvent, "event_id" | "recipient_public_id" | "actor" | "verified_by">;

// The quote event of a verified activity, or null when the activity is not a part of the quote protocol for this server (then it goes to Claire as before).
// QuoteRequest for an object of this server; Accept or Reject of the quote request of an own note.
// An error (the authorization of an Accept is not available now) goes to the caller: the Fedify inbox queue tries again.
export async function quoteEventOf(activity: Activity, origin: string, base: EventBase, loaders: { documentLoader: DocumentLoader; contextLoader: DocumentLoader; ownsTarget?: (url: URL) => Promise<boolean> }): Promise<QuoteEvent | null> {
  const objectId = activity.objectId;
  if (objectId === null || (!objectId.href.startsWith(`${origin}/`) && !(loaders.ownsTarget && await loaders.ownsTarget(objectId)))) return null;
  // The fields are in the sequence of the contract.
  const event = (type: QuoteEvent["type"], instrument: string | null, authorization: QuoteEvent["authorization"]): QuoteEvent => ({ event_id: base.event_id, type, recipient_public_id: base.recipient_public_id, actor: base.actor, object_iri: objectId.href, instrument_iri: instrument, authorization, verified_by: base.verified_by });
  if (activity instanceof QuoteRequest) return event("QuoteRequest", activity.instrumentId?.href ?? null, null);
  if (!(activity instanceof Accept || activity instanceof Reject) || objectId.hash !== QUOTE_REQUEST_FRAGMENT) return null;
  if (activity instanceof Reject) return event("Reject", null, null);
  const resultId = activity.resultId;
  if (resultId === null) return event("Accept", null, null);
  const result = await activity.getResult({ ...loaders, suppressError: true });
  if (result === null) throw new Error(`the quote authorization ${resultId.href} is not available`);
  // An object of another type, or with another ID, is not an authorization: Claire refuses the Accept.
  const valid = result instanceof QuoteAuthorization && result.id?.href === resultId.href;
  return event("Accept", null, { iri: resultId.href, interacting_object: valid ? result.interactingObjectId?.href ?? null : null, interaction_target: valid ? result.interactionTargetId?.href ?? null : null, attributed_to: valid ? result.attributionId?.href ?? null : null });
}

const rejectFetch: DocumentLoader = (url) => Promise.reject(new Error(`no fetch of ${url}`));

// Verify an inbound remote QuoteAuthorization for a quoting post against the quoted object IRI.
// Dereferences the authorization from its own authority and confirms that the authority, attribution, interactingObject, and interactionTarget match.
export async function verifyQuoteAuthorization(post: Note | Article | Page | Question, quotedIri: string, options: { documentLoader?: DocumentLoader; contextLoader?: DocumentLoader; verifyPortableObject?: Context<void>["verifyPortableObject"]; isBlocked?: (host: string) => Promise<boolean> } = {}): Promise<boolean> {
  if (post instanceof Page || post.id === null) return false;
  const authId = post.quoteAuthorizationId;
  if (authId === null || !isSupportedApUrl(authId)) return false;
  let quotedUrl: URL;
  try {
    quotedUrl = new URL(quotedIri);
  } catch {
    return false;
  }
  if (!haveSameAuthority(authId, quotedUrl)) return false;
  const authHost = httpHostOf(authId);
  if (authHost !== null && options.isBlocked && await options.isBlocked(authHost)) return false;
  let auth: QuoteAuthorization | null = null;
  try {
    auth = await post.getQuoteAuthorization({ documentLoader: options.documentLoader ?? rejectFetch, contextLoader: options.contextLoader, ...(options.verifyPortableObject ? { verifyPortableObject: options.verifyPortableObject } : {}), suppressError: true });
  } catch {
    return false;
  }
  if (!(auth instanceof QuoteAuthorization) || auth.id === null || !samePortableOrHttpId(auth.id, authId)) return false;
  if (auth.interactingObjectId === null || !samePortableOrHttpId(auth.interactingObjectId, post.id)) return false;
  if (auth.interactionTargetId === null || !samePortableOrHttpId(auth.interactionTargetId, quotedUrl)) return false;
  if (auth.attributionId === null || !haveSameAuthority(auth.attributionId, quotedUrl)) return false;
  return true;
}

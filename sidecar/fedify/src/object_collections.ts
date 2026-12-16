// Collections of an own published object: standard references on Article/Note (`replies`, `likes`, `shares` served natively via Fedify setOrderedCollectionDispatcher) and Lane B document endpoints (`renditions`, `plus-ones`, `body`, `sources`).

import { OrderedCollection } from "@fedify/fedify/vocab";

export type ObjectCollectionName = "replies" | "likes" | "shares" | "renditions" | "plus-ones";
export type LaneBObjectCollectionName = "renditions" | "plus-ones";

// Lane B collection paths of an own object (renditions and plus-ones stay outside Fedify dispatchers).
export const OBJECT_COLLECTION_PATH = /^\/ap\/objects\/([1-9][0-9]{0,18})\/(renditions|plus-ones)$/;

// The body of a rendition (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.5, phase E4b): only for the server actor of another Claire server, with a valid HTTP signature.
export const RENDITION_BODY_PATH = /^\/ap\/objects\/([1-9][0-9]{0,18})\/body$/;

// A translated rendition body (FNU6 Lane B, contract 1.41): only for the server actor of another Claire server, with a valid HTTP signature.
export const RENDITION_BODY_TRANSLATION_PATH = /^\/ap\/objects\/([1-9][0-9]{0,18})\/body\/translations\/([A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8}){0,3})$/;

// The source index (Section 5.4 rule 3, phase E5a): the published rendition objects of this server for one source key, only for the server actor of another Claire server.
export const SOURCE_INDEX_PATH = /^\/ap\/sources\/([0-9a-f]{64})$/;

// The three properties of an own object. `id` is the object ID. When `referenceOnly` is true, `likes` and `shares` are URLs so outbound portable envelopes avoid unsigned nested maps.
export function objectCollections(id: URL, counts: { likes: number; shares: number }, referenceOnly = false): { replies: URL; likes: OrderedCollection | URL; shares: OrderedCollection | URL } {
  const likesUrl = new URL(`${id.href}/likes`);
  const sharesUrl = new URL(`${id.href}/shares`);
  return {
    replies: new URL(`${id.href}/replies`),
    likes: referenceOnly ? likesUrl : new OrderedCollection({ id: likesUrl, totalItems: counts.likes }),
    shares: referenceOnly ? sharesUrl : new OrderedCollection({ id: sharesUrl, totalItems: counts.shares }),
  };
}

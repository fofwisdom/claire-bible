// Collections of an own published object: standard references on Article/Note (`replies`, `likes`, `shares` served natively via Fedify setOrderedCollectionDispatcher) and Lane B document endpoints (`renditions`, `plus-ones`, `body`, `sources`).

import { OrderedCollection } from "@fedify/fedify/vocab";

export type ObjectCollectionName = "replies" | "likes" | "shares" | "renditions" | "plus-ones";
export type LaneBObjectCollectionName = "renditions" | "plus-ones";

// Lane B collection paths of an own object (renditions and plus-ones stay outside Fedify dispatchers).
export const OBJECT_COLLECTION_PATH = /^\/ap\/objects\/([1-9][0-9]{0,18})\/(renditions|plus-ones)$/;

// The body of a rendition (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.5, phase E4b): only for the server actor of another Claire server, with a valid HTTP signature.
export const RENDITION_BODY_PATH = /^\/ap\/objects\/([1-9][0-9]{0,18})\/body$/;

// The source index (Section 5.4 rule 3, phase E5a): the published rendition objects of this server for one source key, only for the server actor of another Claire server.
export const SOURCE_INDEX_PATH = /^\/ap\/sources\/([0-9a-f]{64})$/;

// The three properties of an own object. `id` is the object ID.
export function objectCollections(id: URL, counts: { likes: number; shares: number }): { replies: URL; likes: OrderedCollection; shares: OrderedCollection } {
  return {
    replies: new URL(`${id.href}/replies`),
    likes: new OrderedCollection({ id: new URL(`${id.href}/likes`), totalItems: counts.likes }),
    shares: new OrderedCollection({ id: new URL(`${id.href}/shares`), totalItems: counts.shares }),
  };
}

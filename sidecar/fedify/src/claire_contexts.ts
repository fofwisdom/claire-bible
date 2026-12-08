// Registers local copies of Claire JSON-LD contexts into Fedify preloadedContexts so loaders do not fetch them from the network.

import { preloadedContexts } from "@fedify/vocab-runtime";
import claireContext from "./claire_context_v1.json" with { type: "json" };
import claireContextV2 from "./claire_context_v2.json" with { type: "json" };
import claireContextV3 from "./claire_context_v3.json" with { type: "json" };

export const CLAIRE_CONTEXT_IRI = "https://w3id.org/claire-bible/ns/v1";
export const CLAIRE_CONTEXT_V2_IRI = "https://w3id.org/claire-bible/ns/v2";
export const CLAIRE_CONTEXT_V3_IRI = "https://w3id.org/claire-bible/ns/v3";

export const CLAIRE_CONTEXT_DOCUMENT: unknown = claireContext;
export const CLAIRE_CONTEXT_V2_DOCUMENT: unknown = claireContextV2;
export const CLAIRE_CONTEXT_V3_DOCUMENT: unknown = claireContextV3;

export function registerClaireContexts(): void {
  const contexts = preloadedContexts as Record<string, unknown>;
  contexts[CLAIRE_CONTEXT_IRI] = CLAIRE_CONTEXT_DOCUMENT;
  contexts[CLAIRE_CONTEXT_V2_IRI] = CLAIRE_CONTEXT_V2_DOCUMENT;
  contexts[CLAIRE_CONTEXT_V3_IRI] = CLAIRE_CONTEXT_V3_DOCUMENT;
}

registerClaireContexts();

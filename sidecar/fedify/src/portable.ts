// Helpers for FEP-ef61 portable DIDs, Compatible Identifiers, Data Integrity Proofs, and FEP-fe34 origin checks (FNU3a, contract 1.36).

import { arePortableUrisEqual, type DocumentLoader, fromCompatibleEf61Id, getFe34Origin, haveSameFe34Origin, signObject, toCompatibleEf61Id } from "@fedify/fedify";
import type { Object as ASObject } from "@fedify/fedify/vocab";
import { encodeMultibase, exportDidKey, parseIri } from "@fedify/vocab-runtime";
import { getRetainedSignedRepresentation, retainSignedRepresentation } from "@fedify/vocab-runtime/internal/signed-representation";
import type { ActorRecord } from "./internal_api.ts";

export interface DidKeyMaterial {
  did: string;
  verificationMethod: URL;
  privateKey: CryptoKey;
  publicKey: CryptoKey;
}

const GATEWAY_PREFIX = "/.well-known/apgateway/";

// Parses HTTP(S) or FEP-ef61 ap:/ap+ef61: IRIs (including unencoded did: authorities).
export function parseApUrl(raw: string): URL | null {
  try {
    return parseIri(raw) ?? new URL(raw);
  } catch {
    return null;
  }
}

// Builds an ap+ef61 URL with a percent-encoded DID authority so the standard URL parser accepts it.
export function portableIdUrl(did: string, path: string): URL {
  const normalized = path.startsWith("/") ? path : `/${path}`;
  return new URL(`ap+ef61://${encodeURIComponent(did)}${normalized}`);
}

// Builds the raw ap+ef61 IRI string before gateway conversion.
export function portableUriString(did: string, path: string): string {
  const normalized = path.startsWith("/") ? path : `/${path}`;
  return `ap+ef61://${did}${normalized}`;
}

// Extracts the DID and relative path from an FEP-ef61 gateway URL pathname, or null when the URL is not a gateway path.
export function parseGatewayPath(pathname: string): { did: string; path: string } | null {
  if (!pathname.startsWith(GATEWAY_PREFIX)) return null;
  const rest = pathname.slice(GATEWAY_PREFIX.length);
  const slash = rest.indexOf("/");
  const rawDid = slash === -1 ? rest : rest.slice(0, slash);
  if (!rawDid) return null;
  let did: string;
  try {
    did = decodeURIComponent(rawDid);
  } catch {
    return null;
  }
  if (!did.startsWith("did:")) return null;
  return { did, path: slash === -1 ? "/" : rest.slice(slash) || "/" };
}

// Extracts the DID from a portable ap/ap+ef61 URL or a Compatible Identifier URL, or null for classic HTTP URLs.
export function portableDidOf(url: URL): string | null {
  if (url.protocol === "ap:" || url.protocol === "ap+ef61:") {
    try {
      const decoded = decodeURIComponent(url.hostname || url.pathname.replace(/^\/\//, "").split("/")[0] || "");
      return decoded.startsWith("did:") ? decoded : null;
    } catch {
      return null;
    }
  }
  return parseGatewayPath(url.pathname)?.did ?? null;
}

// Returns the relative actor path for a local actor, preserving imported paths from external servers.
export function actorPortablePath(publicId: string, customPath?: string | null): string {
  if (customPath === undefined || customPath === null || customPath === "") return `/ap/actors/${publicId}`;
  return customPath.startsWith("/") ? customPath : `/${customPath}`;
}

// Converts an ap+ef61 DID and path into an HTTPS Compatible Identifier on the first gateway, or uses fallbackUrl for classic objects.
export function compatibleId(did: string | null, path: string, gateways: readonly string[], fallbackUrl: () => URL): URL {
  if (did === null || gateways.length === 0) return fallbackUrl();
  return toCompatibleEf61Id(portableUriString(did, path), gateways[0]);
}

// Returns the Compatible Identifier (or classic actor URI) for an actor record.
export function compatibleActorId(record: Pick<ActorRecord, "public_id" | "portable_did" | "portable_actor_path" | "gateways">, fallbackUrl: () => URL): URL {
  return compatibleId(record.portable_did, actorPortablePath(record.public_id, record.portable_actor_path), record.gateways, fallbackUrl);
}

// Returns the Compatible Identifier (or classic sub-resource URI) for an actor collection or inbox.
export function compatibleActorSubId(record: Pick<ActorRecord, "public_id" | "portable_did" | "portable_actor_path" | "gateways">, suffix: string, fallbackUrl: () => URL): URL {
  const base = actorPortablePath(record.public_id, record.portable_actor_path).replace(/\/$/, "");
  const cleanSuffix = suffix.startsWith("/") ? suffix : `/${suffix}`;
  return compatibleId(record.portable_did, `${base}${cleanSuffix}`, record.gateways, fallbackUrl);
}

// Returns the Compatible Identifier (or classic object URI) for a local note or article.
export function compatibleObjectId(did: string | null, objectPath: string | null, publicId: string, gateways: readonly string[], fallbackUrl: () => URL): URL {
  const path = objectPath !== null && objectPath !== "" ? objectPath : `/ap/objects/${publicId}`;
  return compatibleId(did, path, gateways, fallbackUrl);
}

// Returns the FEP-ef61 gateway hashlink URL for portable media when both DID/gateway and digest_multibase exist, or null for classic URLs.
export function compatibleHashlinkUrl(did: string | null, digestMultibase: string | null, gateways: readonly string[]): URL | null {
  if (did === null || digestMultibase === null || gateways.length === 0) return null;
  return new URL(`/.well-known/apgateway/hl:${encodeURIComponent(digestMultibase)}`, gateways[0]);
}

// Builds DidKeyMaterial from a portable_ed25519 key pair so verificationMethod matches the DID.
export async function didKeyMaterialFromPair(privateKey: CryptoKey, publicKey: CryptoKey): Promise<DidKeyMaterial> {
  const did = await exportDidKey(publicKey);
  const multibase = did.startsWith("did:key:") ? did.slice("did:key:".length) : "main";
  return { did, verificationMethod: new URL(`${did}#${multibase}`), privateKey, publicKey };
}

// Signs an ActivityPub object with a DID Data Integrity Proof when didKey is present, preserving the signed JSON-LD bytes on serialization.
export async function signIfPortable<T extends ASObject>(object: T, didKey: DidKeyMaterial | null, contextLoader: DocumentLoader): Promise<T> {
  if (didKey === null) return object;
  const signed = await signObject(object, didKey.privateKey, didKey.verificationMethod, { contextLoader });
  const retained = getRetainedSignedRepresentation(signed);
  if (retained !== undefined) {
    const fallbackToJsonLd = signed.toJsonLd.bind(signed);
    Object.defineProperty(signed, "toJsonLd", {
      value: async (options?: Parameters<T["toJsonLd"]>[0]) => {
        if (options?.format === "expand" || options?.context !== undefined) return await fallbackToJsonLd(options);
        return structuredClone(retained);
      },
      configurable: true,
    });
  }
  return signed;
}

function canonicalJcs(value: unknown): string {
  if (value === null || typeof value !== "object") return JSON.stringify(value);
  if (Array.isArray(value)) return `[${value.map(canonicalJcs).join(",")}]`;
  const record = value as Record<string, unknown>;
  const keys = Object.keys(record).filter((k) => record[k] !== undefined).sort();
  return `{${keys.map((k) => `${JSON.stringify(k)}:${canonicalJcs(record[k])}`).join(",")}}`;
}

// Signs one JSON-LD object map with an eddsa-jcs-2022 DataIntegrityProof using the actor's did:key material.
export async function signJsonLdMap(raw: Record<string, unknown>, didKey: DidKeyMaterial): Promise<Record<string, unknown>> {
  const diContext = "https://w3id.org/security/data-integrity/v1";
  const rawContext = raw["@context"];
  const contextList = Array.isArray(rawContext) ? [...rawContext] : rawContext !== undefined ? [rawContext] : [];
  if (!contextList.includes(diContext)) contextList.push(diContext);
  const { proof: _previous, ...body } = raw;
  const message = { ...body, "@context": contextList };
  const proofConfig = {
    "@context": contextList,
    type: "DataIntegrityProof",
    cryptosuite: "eddsa-jcs-2022",
    verificationMethod: didKey.verificationMethod.href,
    proofPurpose: "assertionMethod",
    created: Temporal.Now.instant().toString(),
  };
  const encoder = new TextEncoder();
  const proofHash = new Uint8Array(await crypto.subtle.digest("SHA-256", encoder.encode(canonicalJcs(proofConfig))));
  const msgHash = new Uint8Array(await crypto.subtle.digest("SHA-256", encoder.encode(canonicalJcs(message))));
  const payload = new Uint8Array(proofHash.length + msgHash.length);
  payload.set(proofHash, 0);
  payload.set(msgHash, proofHash.length);
  const signature = new Uint8Array(await crypto.subtle.sign("Ed25519", didKey.privateKey, payload));
  const proofValue = new TextDecoder().decode(encodeMultibase("base58btc", signature));
  return { ...message, proof: { ...proofConfig, proofValue } };
}

// Signs an ActivityPub object while keeping cached extension JSON-LD fields such as blurhash, focalPoint, and claire:* rendition terms intact.
export async function signWithExtensionJsonLd<T extends ASObject>(
  object: T,
  cls: { fromJsonLd(json: unknown, options?: { contextLoader?: DocumentLoader }): Promise<T> },
  didKey: DidKeyMaterial | null,
  contextLoader: DocumentLoader,
): Promise<T> {
  if (didKey === null) return object;
  const raw = await object.toJsonLd({ contextLoader }) as Record<string, unknown>;
  if (raw === null || typeof raw !== "object" || Array.isArray(raw)) {
    return await signIfPortable(object, didKey, contextLoader);
  }
  const signedDoc = await signJsonLdMap(raw, didKey);
  const signedObj = await cls.fromJsonLd(signedDoc, { contextLoader });
  retainSignedRepresentation(signedObj, signedDoc);
  return signedObj;
}

// Normalizes a Compatible Identifier to its ap+ef61 portable URL so FEP-fe34 origin checks treat gateways for the same DID as equal.
export function canonicalAuthorityUrl(url: URL): URL {
  if (url.protocol === "ap:" || url.protocol === "ap+ef61:") return url;
  return fromCompatibleEf61Id(url) ?? url;
}

// Returns the FEP-fe34 origin string (or normalized ap/ap+ef61 DID authority) for cross-object attribution and collection checks.
export function authorityOrigin(url: URL): string {
  return getFe34Origin(canonicalAuthorityUrl(url));
}

// Checks whether two IRIs share the same FEP-fe34 origin or portable DID authority across gateways.
export function haveSameAuthority(left: URL, right: URL): boolean {
  try {
    return haveSameFe34Origin(canonicalAuthorityUrl(left), canonicalAuthorityUrl(right));
  } catch {
    return false;
  }
}

// Checks whether two IRIs identify the same classic or portable resource across gateways.
export function samePortableOrHttpId(left: URL, right: URL): boolean {
  try {
    return arePortableUrisEqual(canonicalAuthorityUrl(left).href, canonicalAuthorityUrl(right).href);
  } catch {
    return left.href === right.href;
  }
}

// Checks whether a URL uses HTTP, HTTPS, or an FEP-ef61 portable scheme.
export function isSupportedApUrl(url: URL): boolean {
  return url.protocol === "https:" || url.protocol === "http:" || url.protocol === "ap:" || url.protocol === "ap+ef61:";
}

// Returns the network hostname of an HTTP(S) or Compatible Identifier URL, or null for bare ap:/ap+ef61: URLs.
export function httpHostOf(url: URL): string | null {
  return url.protocol === "https:" || url.protocol === "http:" ? url.hostname : null;
}

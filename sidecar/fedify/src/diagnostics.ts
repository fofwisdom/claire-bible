// Diagnostic records of the federation traffic (contract 1.26, updated under FN4): the delivery journal, the inbound signature rejections, and the inbound decisions.
//
// Rules of this module:
// - The records are in memory only, for the last 24 hours, with a fixed number of entries. The sidecar stores no canonical data (FK1). A restart starts with empty records.
// - A record has no body, no key, no token, and no header value. A remote server is its host only: no path of a remote server is in a record.
// - An address (activity ID, actor, object) is in a delivery record only when it is on the origin of the actor of the activity: an address of this server.
// - Standard AP delivery results come natively from Fedify (meterProvider, onOutboxError, circuitBreaker.onActivityDrop) instead of fetch wrapping. Knowledge outbox results come from recordKnowledgeDelivery.
// - Each failed inbound signature and each delivery gets one log line with the host, the reason or the status, and the activity ID.
// - The same records feed the sums of the reports about other servers (contract 1.29, server_reports.ts).

import { classifyError, TRAFFIC_WINDOW_SECONDS } from "./probes.ts";
import type { DeliveryError, DeliveryRecord, Diagnostics, InboundDecisionRecord, InboundRejection, InboundRejectionCount, InboxKind, KnowledgeOutboxTask, SignatureForm } from "./internal_api.ts";
import { logInfo, logWarn } from "./log.ts";
import { ServerReports } from "./server_reports.ts";

export const DELIVERY_RECORDS_MAX = 500;
export const INBOUND_RECORDS_MAX = 200;
export const REJECTION_COUNTS_MAX = 200;
// The largest JSON size of each list in the heartbeat. The internal API takes a body of 1 MiB at most; the other parts of the heartbeat are small.
export const DIAGNOSTICS_BYTES = { deliveries: 384 * 1024, inbound_rejections: 96 * 1024, inbound_rejected_by: 64 * 1024, inbound_decisions: 96 * 1024 } as const;
const ADDRESS_MAX = 512;
const TYPE_MAX = 64;
const HOST_MAX = 255;
// The signature time window of Fedify (createFederation default: one hour).
const TIME_WINDOW_SECONDS = 3600;
const SHARED_INBOXES_MAX = 4096;
const COUNT_KEYS_PER_BUCKET = 500;
const BUCKET_SECONDS = 3600;
// The reason of an inbound decision `blocked` when a suspend rule applies to the host of the sender. The sidecar gives this decision to Claire as a refused contact.
export const SUSPENDED_REASON = "blocked_domain";

// The reason of a failed signature check that Fedify gives (VerifyRequestFailureReason of Fedify 2.4.6).
export type FedifyFailure = { type: "noSignature" } | { type: "invalidSignature"; keyId?: URL } | { type: "keyFetchError"; keyId: URL; result: { status: number } | { error: Error } };

export interface OutboxActivityInfo {
  id: string | null;
  type: string | null;
  actor: string | null;
  object: string | null;
}

export interface DeliverySuccessDetails {
  activityId?: string | null;
  actor?: string | null;
  objectId?: string | null;
  inbox?: "shared" | "personal";
  status?: number;
}

// A short code from a reason text: lowercase letters, digits, `_`, and `:`.
export function reasonCode(text: string): string {
  const code = text.toLowerCase().replace(/[^a-z0-9:]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 64);
  return code || "unknown";
}

function host(url: string | URL | null | undefined): string | null {
  if (url === null || url === undefined) return null;
  if (typeof url === "string" && !url.includes("://")) {
    const name = url.toLowerCase().replace(/\.$/, "");
    return name === "" ? null : name.slice(0, HOST_MAX);
  }
  try {
    const name = (url instanceof URL ? url : new URL(url)).hostname.toLowerCase();
    return name === "" ? null : name.slice(0, HOST_MAX);
  } catch {
    return null;
  }
}

function idOf(value: unknown): string | null {
  if (Array.isArray(value)) value = value[0];
  if (typeof value === "object" && value !== null) value = (value as { id?: unknown }).id;
  return typeof value === "string" ? value : null;
}

function sameOrigin(address: string | null, origin: string | null): string | null {
  if (address === null || origin === null || address.length > ADDRESS_MAX) return null;
  try {
    return new URL(address).origin === origin ? address : null;
  } catch {
    return null;
  }
}

function typeText(value: unknown): string | null {
  if (typeof value !== "string" || value === "") return null;
  const fragment = value.includes("#") ? value.slice(value.lastIndexOf("#") + 1) : value.includes("/") ? value.slice(value.lastIndexOf("/") + 1) : value;
  return (fragment || value).slice(0, TYPE_MAX);
}

// The signature form of a request: RFC 9421 has `Signature-Input`, draft-cavage has only `Signature`.
export function signatureForm(headers: Headers): SignatureForm | null {
  if (headers.has("signature-input")) return "rfc9421";
  return headers.has("signature") ? "draft-cavage" : null;
}

// The host of the key ID in the signature headers of a request, or null.
export function keyIdHost(headers: Headers): string | null {
  const match = /keyid="([^"]+)"/i.exec(headers.get("signature-input") ?? "") ?? /keyId="([^"]+)"/i.exec(headers.get("signature") ?? "");
  return match === null ? null : host(match[1]);
}

// The class of an error of a request that got no answer.
export function deliveryError(error: unknown): DeliveryError {
  const name = (error as { name?: string })?.name ?? "";
  if (name === "PrivateAddressError" || (name === "UrlError" && (error as { reason?: string }).reason !== "dns")) return "not_permitted";
  if (name === "UrlError") return "dns";
  const klass = classifyError(error);
  // A FetchError of Fedify has the error of the runtime as its cause.
  const cause = (error as { cause?: unknown })?.cause;
  return klass === "other" && cause !== undefined && cause !== error && (cause as { cause?: unknown })?.cause === undefined ? deliveryError(cause) : klass;
}

function decodeBase64(text: string): Uint8Array | null {
  try {
    return Uint8Array.from(atob(text), (c) => c.charCodeAt(0));
  } catch {
    return null;
  }
}

// A more exact reason for a signature that did not verify, from the parts that this process can check without the key: the time of the signature and the digest of the body. Null when these parts are correct.
export async function signatureHint(headers: Headers, body: Uint8Array | null, now: number): Promise<"time_window" | "digest_mismatch" | null> {
  const form = signatureForm(headers);
  if (form === null) return null;
  let signedAt: number | null = null;
  if (form === "rfc9421") {
    const created = /;created=([0-9]{1,12})/.exec(headers.get("signature-input") ?? "");
    signedAt = created === null ? null : Number(created[1]);
  } else {
    const date = Date.parse(headers.get("date") ?? "");
    signedAt = Number.isNaN(date) ? null : date / 1000;
  }
  if (signedAt !== null && Math.abs(now - signedAt) > TIME_WINDOW_SECONDS) return "time_window";
  if (body === null) return null;
  const claimed = form === "rfc9421" ? /sha-256=:([A-Za-z0-9+/=]+):/i.exec(headers.get("content-digest") ?? "") : /SHA-256=([A-Za-z0-9+/=]+)/i.exec(headers.get("digest") ?? "");
  if (claimed === null) return null;
  const expected = new Uint8Array(await crypto.subtle.digest("SHA-256", body as Uint8Array<ArrayBuffer>));
  const given = decodeBase64(claimed[1]);
  return given !== null && given.length === expected.length && given.every((b, i) => b === expected[i]) ? null : "digest_mismatch";
}

// The reason code of a key fetch that failed with an error. The address check of Fedify refused the key host: `key_address_refused` (key_address.ts; the operator must repair the DNS of the server, EXTERNAL_ACCESS.md).
export function keyFetchReason(error: unknown): string {
  const klass = deliveryError(error);
  return klass === "not_permitted" ? "key_address_refused" : `key_fetch_failed:${klass}`;
}

// The reason code of a failed signature check of Fedify. `hint` is the result of signatureHint for an invalid signature.
export function fedifyReason(failure: FedifyFailure, hint: string | null): string {
  if (failure.type === "noSignature") return "no_signature";
  if (failure.type === "invalidSignature") return hint ?? "invalid_signature";
  return "status" in failure.result ? `key_fetch_failed:${failure.result.status}` : keyFetchReason(failure.result.error);
}

// The newest items first, as many as `max` and `bytes` (the JSON size) permit.
function bounded<T>(items: T[], max: number, bytes: number): T[] {
  const out: T[] = [];
  let size = 2;
  for (let index = items.length - 1; index >= 0 && out.length < max; index--) {
    size += JSON.stringify(items[index]).length + 1;
    if (size > bytes) break;
    out.push(items[index]);
  }
  return out;
}

function originOf(actor: string | null | undefined): string | null {
  try {
    return actor ? new URL(actor).origin : null;
  } catch {
    return null;
  }
}

export class FederationDiagnostics {
  readonly #now: () => number;
  // Oldest first.
  readonly #deliveries: DeliveryRecord[] = [];
  readonly #rejections: InboundRejection[] = [];
  readonly #decisions: InboundDecisionRecord[] = [];
  // The counts of the rejections by host, reason, and type, in buckets of one hour.
  readonly #rejectedBy = new Map<number, Map<string, InboundRejectionCount>>();
  // The shared inboxes that the sidecar saw in a follower list or in an actor document.
  readonly #sharedInboxes = new Set<string>();
  // The sums for the reports about other servers (design Sections 6.2 and 7.2). The Sidecar sends them to Claire.
  readonly reports: ServerReports;

  constructor(now: () => number) {
    this.#now = now;
    this.reports = new ServerReports(now);
  }

  noteSharedInbox(url: string | null | undefined): void {
    if (!url || this.#sharedInboxes.has(url)) return;
    if (this.#sharedInboxes.size >= SHARED_INBOXES_MAX) this.#sharedInboxes.delete(this.#sharedInboxes.values().next().value!);
    this.#sharedInboxes.add(url);
  }

  #recordDelivery(record: DeliveryRecord, reportToServer: boolean): void {
    this.#push(this.#deliveries, record, DELIVERY_RECORDS_MAX);
    if (reportToServer) this.reports.deliveryOutcome(record.host, record.status, record.error, record.at);
    const result = record.status !== null ? `status ${record.status}` : `error ${record.error}`;
    const line = `delivery ${record.type ?? "unknown"} ${record.activity_id ?? "(no ID)"} to ${record.host ?? "unknown host"} (${record.inbox} inbox, ${record.kind}): ${result}`;
    if (record.status !== null && record.status >= 200 && record.status < 300) logInfo(line);
    else logWarn(line);
  }

  // Records a successful outbound delivery from Fedify's native meterProvider.
  recordDeliverySuccess(rawHost: string | null, activityType: string | null, kind: "account" | "knowledge" = "account", details?: DeliverySuccessDetails): void {
    const now = this.#now();
    const origin = originOf(details?.actor);
    const status = details?.status ?? 202;
    this.#recordDelivery({
      at: now,
      host: host(rawHost),
      inbox: details?.inbox ?? "personal",
      kind,
      type: typeText(activityType),
      activity_id: sameOrigin(details?.activityId ?? null, origin),
      actor: sameOrigin(details?.actor ?? null, origin),
      object_id: sameOrigin(details?.objectId ?? null, origin),
      signature: null,
      status,
      error: null,
      knock: 1,
      attempt: 1,
    }, true);
  }

  // Records a failed delivery from Fedify's onOutboxError or synchronous sendActivity catch.
  outboxError(error: unknown, activity: OutboxActivityInfo | null): void {
    const rawInbox = (error as { inbox?: unknown })?.inbox;
    const rawUrl = (error as { url?: unknown })?.url;
    const target = rawInbox instanceof URL ? rawInbox : rawUrl instanceof URL ? rawUrl : (() => {
      const found = /https?:\/\/[^\s'"<>]+/.exec((error as { message?: string })?.message ?? "");
      try {
        return found === null ? null : new URL(found[0]);
      } catch {
        return null;
      }
    })();
    const rawStatus = (error as { statusCode?: unknown })?.statusCode;
    const status = typeof rawStatus === "number" && rawStatus > 0 ? rawStatus : null;
    const errClass = status !== null ? null : deliveryError(error);
    const origin = originOf(activity?.actor);
    const now = this.#now();
    this.#recordDelivery({
      at: now,
      host: host(target),
      inbox: target !== null && this.#sharedInboxes.has(target.href) ? "shared" : "personal",
      kind: "account",
      type: typeText(activity?.type ?? null),
      activity_id: sameOrigin(activity?.id ?? null, origin),
      actor: sameOrigin(activity?.actor ?? null, origin),
      object_id: sameOrigin(activity?.object ?? null, origin),
      signature: null,
      status,
      error: errClass,
      knock: 1,
      attempt: 1,
    }, true);
  }

  // Records a Knowledge Federation outbox delivery attempt outcome.
  recordKnowledgeDelivery(outcome: { result: string; error: string | null }, task: Pick<KnowledgeOutboxTask, "recipient" | "activity">): void {
    let status: number | null = null;
    let errClass: DeliveryError | null = null;
    if (outcome.result === "delivered") status = 202;
    else if (outcome.error !== null && outcome.error.startsWith("inbox_status_")) status = Number(outcome.error.slice("inbox_status_".length));
    else if (outcome.error === "delivery_timeout") errClass = "timeout";
    else if (outcome.error === "inbox_private_address") errClass = "not_permitted";
    else if (outcome.error === "inbox_unreachable" || outcome.error === "recipient_unavailable") errClass = "other";
    else return;
    const actor = idOf(task.activity.actor);
    const origin = originOf(actor);
    this.#recordDelivery({
      at: this.#now(),
      host: host(task.recipient),
      inbox: "personal",
      kind: "knowledge",
      type: typeText(task.activity.type),
      activity_id: sameOrigin(idOf(task.activity.id), origin),
      actor: sameOrigin(actor, origin),
      object_id: sameOrigin(idOf(task.activity.object), origin),
      signature: null,
      status,
      error: errClass,
      knock: 1,
      attempt: 1,
    }, true);
  }

  // Records an activity dropped by Fedify's circuit breaker after its held TTL expires.
  recordCircuitBreakerDrop(remoteHost: string, activityType: string | null): void {
    this.#recordDelivery({
      at: this.#now(),
      host: host(remoteHost),
      inbox: "personal",
      kind: "account",
      type: typeText(activityType),
      activity_id: null,
      actor: null,
      object_id: null,
      signature: null,
      status: null,
      error: "other",
      knock: 1,
      attempt: 1,
    }, false);
  }

  // One inbound request that failed the signature check. The count of its host, reason, and type goes up too.
  inboundRejected(entry: Omit<InboundRejection, "at">, activityId: string | null = null): void {
    const now = this.#now();
    const record: InboundRejection = { at: now, ...entry, host: entry.host ? entry.host.toLowerCase().slice(0, HOST_MAX) : null, type: typeText(entry.type), reason: reasonCode(entry.reason) };
    this.#push(this.#rejections, record, INBOUND_RECORDS_MAX);
    const index = Math.floor(now / BUCKET_SECONDS);
    this.#prune(now);
    let bucket = this.#rejectedBy.get(index);
    if (bucket === undefined) {
      bucket = new Map();
      this.#rejectedBy.set(index, bucket);
    }
    let key = JSON.stringify([record.host, record.reason, record.type]);
    let count = bucket.get(key);
    if (count === undefined && bucket.size >= COUNT_KEYS_PER_BUCKET) {
      // Too many different hosts in one hour: the rest is counted without its host and type.
      key = JSON.stringify([null, record.reason, null]);
      count = bucket.get(key);
    }
    if (count === undefined) {
      const [keyHost, , keyType] = JSON.parse(key) as [string | null, string, string | null];
      count = { host: keyHost, reason: record.reason, type: keyType, count: 0, last_at: now };
      bucket.set(key, count);
    }
    count.count += 1;
    count.last_at = now;
    // A refused contact for Claire (design Section 6.2): only a request to an inbox. A signed read that failed its check is not a contact.
    if (record.inbox !== null) this.reports.contact(record.host, record.reason, false, now);
    logWarn(`inbound signature rejected from ${record.host ?? "unknown host"} (${record.inbox ?? "no"} inbox, ${record.type ?? "unknown type"}, ${record.signature ?? "unsigned"}): ${record.reason}; activity ${activityId ?? "(no ID)"}`);
  }

  // One verified inbound activity that the sidecar dropped or blocked, or that Claire did not accept. The caller writes the log line.
  inboundDecision(entry: Omit<InboundDecisionRecord, "at">): void {
    const record: InboundDecisionRecord = { at: this.#now(), ...entry, host: entry.host ? entry.host.toLowerCase().slice(0, HOST_MAX) : null, type: typeText(entry.type), reason: entry.reason === null ? null : reasonCode(entry.reason) };
    this.#push(this.#decisions, record, INBOUND_RECORDS_MAX);
    // A refused contact for Claire (design Section 6.2): the signature was valid, and the suspend rule of the domain of the sender refused the activity.
    if (record.decision === "blocked" && record.reason === SUSPENDED_REASON) this.reports.contact(record.host, record.reason, true, record.at);
  }

  #prune(now: number): void {
    const oldest = Math.floor((now - TRAFFIC_WINDOW_SECONDS) / BUCKET_SECONDS);
    for (const key of this.#rejectedBy.keys()) if (key < oldest) this.#rejectedBy.delete(key);
  }

  #push<T extends { at: number }>(ring: T[], record: T, max: number): void {
    ring.push(record);
    const oldest = this.#now() - TRAFFIC_WINDOW_SECONDS;
    while (ring.length > max || (ring.length > 0 && ring[0].at < oldest)) ring.shift();
  }

  // The records of the last 24 hours for the heartbeat, newest first, each list with a limit of entries and of JSON size.
  snapshot(): Diagnostics {
    const now = this.#now();
    const oldest = now - TRAFFIC_WINDOW_SECONDS;
    this.#prune(now);
    const recent = <T extends { at: number }>(ring: T[]) => ring.filter((r) => r.at >= oldest);
    const totals = new Map<string, InboundRejectionCount>();
    for (const bucket of this.#rejectedBy.values()) {
      for (const [key, count] of bucket) {
        const total = totals.get(key);
        if (total === undefined) totals.set(key, { ...count });
        else {
          total.count += count.count;
          total.last_at = Math.max(total.last_at, count.last_at);
        }
      }
    }
    // The largest counts are kept; the list has the newest last, as the rings, so that `bounded` gives the largest first.
    const counts = [...totals.values()].sort((a, b) => a.count - b.count || a.last_at - b.last_at);
    return {
      window_seconds: TRAFFIC_WINDOW_SECONDS,
      deliveries: bounded(recent(this.#deliveries), DELIVERY_RECORDS_MAX, DIAGNOSTICS_BYTES.deliveries),
      inbound_rejections: bounded(recent(this.#rejections), INBOUND_RECORDS_MAX, DIAGNOSTICS_BYTES.inbound_rejections),
      inbound_rejected_by: bounded(counts, REJECTION_COUNTS_MAX, DIAGNOSTICS_BYTES.inbound_rejected_by),
      inbound_decisions: bounded(recent(this.#decisions), INBOUND_RECORDS_MAX, DIAGNOSTICS_BYTES.inbound_decisions),
    };
  }
}

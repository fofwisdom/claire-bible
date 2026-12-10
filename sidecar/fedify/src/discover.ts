// Bounded Related Host Discovery for private-network ActivityPub peers (docs/design/PRIVATE_NETWORK_FEDERATION_DESIGN.md Section 5.3).

import type { PrivateAllowlistRule } from "./internal_api.ts";
import { canResolveNetwork, classifyAddressesForDiscovery, defaultDnsResolver, type DiscoveryIpClass, type DnsResolver, evaluateHostAddresses, hostMatchesAllowlist, normalizeAllowlistHost, validateAllowlistHost } from "./private_network.ts";

export const DISCOVERY_DEADLINE_MS = 15_000;
export const DISCOVERY_REQUEST_TIMEOUT_MS = 5_000;
export const DISCOVERY_MAX_REDIRECTS = 3;
export const DISCOVERY_MAX_BODY_BYTES = 262_144;
export const DISCOVERY_MAX_REQUESTS = 8;
export const DISCOVERY_MAX_CANDIDATES = 32;
export const DISCOVERY_TARGET_MAX = 512;

const NODEINFO_RELS = ["http://nodeinfo.diaspora.software/ns/schema/2.1", "http://nodeinfo.diaspora.software/ns/schema/2.0"] as const;
const MAX_SOFTWARE_LENGTH = 100;
const REDIRECT_STATUSES = new Set([301, 302, 303, 307, 308]);
const CONTROL_OR_SPACE = /[\s\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/u;
const HANDLE_USER_FORBIDDEN = /[:/?#@\\]/;
const ACTIVITY_ACCEPT = 'application/activity+json, application/ld+json; profile="https://www.w3.org/ns/activitystreams"';

export type DiscoveryStepName = "host_meta" | "webfinger" | "nodeinfo" | "actor";
export type DiscoveryStepStatus = "ok" | "skipped" | "not_found" | "blocked" | "error";
export type DiscoverySource = "seed" | "host_meta" | "webfinger" | "nodeinfo" | "actor.id" | "actor.inbox" | "actor.sharedInbox" | "actor.icon" | "actor.image" | "actor.publicKey";

export interface DiscoveryStepResult {
  step: DiscoveryStepName;
  status: DiscoveryStepStatus;
  host: string | null;
}

export interface DiscoveryCandidate {
  host: string;
  sources: DiscoverySource[];
  ip_class: DiscoveryIpClass;
}

export interface DiscoverySoftware {
  name: string;
  version: string;
}

export interface DiscoveryResult {
  target: string;
  seed_host: string;
  software: DiscoverySoftware | null;
  steps: DiscoveryStepResult[];
  candidates: DiscoveryCandidate[];
}

export interface ParsedDiscoveryTarget {
  displayTarget: string;
  seedHost: string;
  acctResource: string | null;
}

export type ParseDiscoveryTargetError = "invalid_target" | "ip_literal_not_allowed" | "own_host_not_allowed";

export interface DiscoverHostsDeps {
  allowlist: readonly PrivateAllowlistRule[];
  fetch?: typeof fetch;
  resolve?: DnsResolver;
  canResolve?: () => boolean;
  signRequest?: (request: Request) => Promise<Request | null>;
  // Production uses "https". Tests can set "http" for local mock servers.
  scheme?: "https" | "http";
  nowMs?: () => number;
  deadlineMs?: number;
  requestTimeoutMs?: number;
  maxRedirects?: number;
  maxBodyBytes?: number;
  maxRequests?: number;
  maxCandidates?: number;
}

function normalizeOwnHost(raw: string): string | null {
  const trimmed = raw.trim().toLowerCase();
  if (trimmed === "") return null;
  try {
    const url = trimmed.includes("://") ? new URL(trimmed) : new URL(`https://${trimmed}`);
    return url.hostname.toLowerCase().replace(/\.$/, "");
  } catch {
    return trimmed.replace(/\.$/, "");
  }
}

// Parses and validates a discovery target (FQDN or @user@fqdn / user@fqdn / acct:user@fqdn).
export function parseDiscoverTarget(raw: string, ownHosts: { canonicalOrigin: string; handleHost: string }): { ok: true; value: ParsedDiscoveryTarget } | { ok: false; error: ParseDiscoveryTargetError } {
  const trimmed = raw.trim();
  if (trimmed.length < 1 || trimmed.length > DISCOVERY_TARGET_MAX || CONTROL_OR_SPACE.test(trimmed)) {
    return { ok: false, error: "invalid_target" };
  }
  const ownOriginHost = normalizeOwnHost(ownHosts.canonicalOrigin);
  const ownHandleHost = normalizeOwnHost(ownHosts.handleHost);

  let username: string | null = null;
  let rawHost = trimmed;
  if (trimmed.toLowerCase().startsWith("acct:")) {
    const rest = trimmed.slice(5);
    const parts = rest.split("@");
    if (parts.length !== 2 || parts[0].length === 0 || HANDLE_USER_FORBIDDEN.test(parts[0])) {
      return { ok: false, error: "invalid_target" };
    }
    username = parts[0];
    rawHost = parts[1];
  } else if (trimmed.startsWith("@")) {
    const rest = trimmed.slice(1);
    const parts = rest.split("@");
    if (parts.length !== 2 || parts[0].length === 0 || HANDLE_USER_FORBIDDEN.test(parts[0])) {
      return { ok: false, error: "invalid_target" };
    }
    username = parts[0];
    rawHost = parts[1];
  } else if (trimmed.includes("@")) {
    const parts = trimmed.split("@");
    if (parts.length !== 2 || parts[0].length === 0 || HANDLE_USER_FORBIDDEN.test(parts[0])) {
      return { ok: false, error: "invalid_target" };
    }
    username = parts[0];
    rawHost = parts[1];
  }

  const hostResult = validateAllowlistHost(rawHost);
  if (!hostResult.ok) {
    return { ok: false, error: hostResult.error === "ip_literal_not_allowed" ? "ip_literal_not_allowed" : "invalid_target" };
  }
  const seedHost = hostResult.host;
  if (seedHost === ownOriginHost || seedHost === ownHandleHost) {
    return { ok: false, error: "own_host_not_allowed" };
  }
  if (username !== null) {
    return { ok: true, value: { displayTarget: `${username}@${seedHost}`, seedHost, acctResource: `acct:${username}@${seedHost}` } };
  }
  return { ok: true, value: { displayTarget: seedHost, seedHost, acctResource: null } };
}

function unescapeXmlAttribute(value: string): string {
  return value.replaceAll("&amp;", "&").replaceAll("&quot;", '"').replaceAll("&apos;", "'").replaceAll("&lt;", "<").replaceAll("&gt;", ">");
}

// Extracts lrdd template URLs from an XRD host-meta document.
function extractLrddTemplates(xml: string): string[] {
  const templates: string[] = [];
  const linkPattern = /<link\b([^>]*)\/?>/gi;
  const attrPattern = /([a-zA-Z_:][a-zA-Z0-9_.:-]*)\s*=\s*(?:"([^"]*)"|'([^']*)')/g;
  for (const match of xml.matchAll(linkPattern)) {
    const attrs = new Map<string, string>();
    for (const attr of match[1].matchAll(attrPattern)) {
      attrs.set(attr[1].toLowerCase(), unescapeXmlAttribute(attr[2] ?? attr[3] ?? ""));
    }
    if (attrs.get("rel")?.toLowerCase() === "lrdd") {
      const template = attrs.get("template");
      if (template !== undefined && template.trim() !== "") templates.push(template.trim());
    }
  }
  return templates;
}

function asRecord(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value) ? value as Record<string, unknown> : null;
}

function extractUrlStrings(value: unknown): string[] {
  if (typeof value === "string") return [value];
  if (Array.isArray(value)) {
    const out: string[] = [];
    for (const item of value) out.push(...extractUrlStrings(item));
    return out;
  }
  const obj = asRecord(value);
  if (obj === null) return [];
  const out: string[] = [];
  if (typeof obj.href === "string") out.push(obj.href);
  if (typeof obj.id === "string") out.push(obj.id);
  if (obj.url !== undefined) out.push(...extractUrlStrings(obj.url));
  return out;
}

async function readBodyLimited(response: Response, maxBytes: number): Promise<string | null> {
  const declared = Number(response.headers.get("content-length") ?? "0");
  if (Number.isFinite(declared) && declared > maxBytes) {
    await response.body?.cancel();
    return null;
  }
  if (response.body === null) return "";
  const reader = response.body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      total += value.byteLength;
      if (total > maxBytes) {
        await reader.cancel();
        return null;
      }
      chunks.push(value);
    }
  } finally {
    reader.releaseLock();
  }
  const combined = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    combined.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return new TextDecoder().decode(combined);
}

type BoundedFetchOutcome =
  | { kind: "ok"; status: number; body: string; finalUrl: URL; visitedHosts: string[] }
  | { kind: "not_found"; status: number; finalUrl: URL; visitedHosts: string[] }
  | { kind: "blocked"; host: string | null }
  | { kind: "error"; status?: number; host: string | null };

// Executes one bounded discovery pass in strict sequence: host_meta -> webfinger -> nodeinfo -> actor (Section 5.3).
export async function discoverHosts(parsed: ParsedDiscoveryTarget, deps: DiscoverHostsDeps): Promise<DiscoveryResult> {
  const scheme = deps.scheme ?? "https";
  const allowedProtocol = `${scheme}:`;
  const fetcher = deps.fetch ?? fetch;
  const resolve = deps.resolve ?? defaultDnsResolver;
  const canResolve = deps.canResolve ?? (deps.resolve !== undefined ? () => true : canResolveNetwork);
  const nowMs = deps.nowMs ?? (() => Date.now());
  const deadlineMs = deps.deadlineMs ?? DISCOVERY_DEADLINE_MS;
  const requestTimeoutMs = deps.requestTimeoutMs ?? DISCOVERY_REQUEST_TIMEOUT_MS;
  const maxRedirects = deps.maxRedirects ?? DISCOVERY_MAX_REDIRECTS;
  const maxBodyBytes = deps.maxBodyBytes ?? DISCOVERY_MAX_BODY_BYTES;
  const maxRequests = deps.maxRequests ?? DISCOVERY_MAX_REQUESTS;
  const maxCandidates = deps.maxCandidates ?? DISCOVERY_MAX_CANDIDATES;
  const deadlineAt = nowMs() + deadlineMs;

  const seedHost = parsed.seedHost;
  let requestCount = 0;

  // Discovery scope: seed_host + *.seed_host + persistent private_allowlist.
  const inScope = (rawHost: string): boolean => {
    const normalized = normalizeAllowlistHost(rawHost);
    if (normalized === null) return false;
    return normalized === seedHost || normalized.endsWith(`.${seedHost}`) || hostMatchesAllowlist(normalized, deps.allowlist);
  };

  const candidateSources = new Map<string, Set<DiscoverySource>>();
  const addCandidateHost = (rawHost: string, source: DiscoverySource) => {
    const normalized = normalizeAllowlistHost(rawHost);
    if (normalized === null) return;
    const existing = candidateSources.get(normalized);
    if (existing !== undefined) {
      existing.add(source);
      return;
    }
    if (candidateSources.size >= maxCandidates) return;
    candidateSources.set(normalized, new Set([source]));
  };
  const addCandidateUrl = (rawUrl: string, source: DiscoverySource) => {
    try {
      const url = new URL(rawUrl);
      if (url.protocol !== "https:" && url.protocol !== "http:") return;
      addCandidateHost(url.hostname, source);
    } catch {
      // Ignore malformed URLs in remote documents.
    }
  };
  addCandidateHost(seedHost, "seed");

  const checkDiscoveryUrl = async (url: URL): Promise<boolean> => {
    if (url.protocol !== allowedProtocol || url.hostname === "") return false;
    const normalized = normalizeAllowlistHost(url.hostname);
    if (normalized === null || !inScope(normalized)) return false;
    if (!canResolve()) return true;
    const verdict = await evaluateHostAddresses(normalized, deps.allowlist, { resolve, allowHost: inScope });
    return verdict.ok;
  };

  const boundedFetch = async (initialUrlStr: string, accept: string, options: { signed?: boolean } = {}): Promise<BoundedFetchOutcome> => {
    let currentUrl: URL;
    try {
      currentUrl = new URL(initialUrlStr);
    } catch {
      return { kind: "error", host: null };
    }
    const visitedHosts: string[] = [];
    for (let hop = 0; hop <= maxRedirects; hop += 1) {
      const normalizedHost = normalizeAllowlistHost(currentUrl.hostname);
      if (!(await checkDiscoveryUrl(currentUrl))) {
        return { kind: "blocked", host: normalizedHost };
      }
      if (normalizedHost !== null) visitedHosts.push(normalizedHost);
      const remaining = deadlineAt - nowMs();
      if (remaining <= 0 || requestCount >= maxRequests) {
        return { kind: "error", host: normalizedHost };
      }
      requestCount += 1;
      const controller = new AbortController();
      const timeout = Math.max(1, Math.min(requestTimeoutMs, remaining));
      const timer = setTimeout(() => controller.abort(new DOMException("discovery timeout", "TimeoutError")), timeout);
      let response: Response;
      try {
        let req = new Request(currentUrl.href, { method: "GET", headers: { accept }, redirect: "manual", signal: controller.signal });
        if (options.signed && deps.signRequest !== undefined) {
          const signedReq = await deps.signRequest(req);
          if (signedReq === null) {
            clearTimeout(timer);
            return { kind: "error", status: 401, host: normalizedHost };
          }
          req = signedReq;
        }
        response = await fetcher(req, { redirect: "manual", signal: controller.signal });
      } catch {
        clearTimeout(timer);
        return { kind: "error", host: normalizedHost };
      }
      if (REDIRECT_STATUSES.has(response.status)) {
        const location = response.headers.get("location");
        await response.body?.cancel().catch(() => undefined);
        clearTimeout(timer);
        if (location === null || hop === maxRedirects) return { kind: "error", status: response.status, host: normalizedHost };
        try {
          currentUrl = new URL(location, currentUrl);
        } catch {
          return { kind: "blocked", host: normalizedHost };
        }
        continue;
      }
      if (response.status === 404 || response.status === 410) {
        await response.body?.cancel().catch(() => undefined);
        clearTimeout(timer);
        return { kind: "not_found", status: response.status, finalUrl: currentUrl, visitedHosts };
      }
      if (response.status < 200 || response.status >= 300) {
        await response.body?.cancel().catch(() => undefined);
        clearTimeout(timer);
        return { kind: "error", status: response.status, host: normalizedHost };
      }
      let body: string | null;
      try {
        body = await readBodyLimited(response, maxBodyBytes);
      } catch {
        clearTimeout(timer);
        return { kind: "error", host: normalizedHost };
      }
      clearTimeout(timer);
      if (body === null) return { kind: "error", host: normalizedHost };
      return { kind: "ok", status: response.status, body, finalUrl: currentUrl, visitedHosts };
    }
    return { kind: "error", host: normalizeAllowlistHost(currentUrl.hostname) };
  };

  const steps: DiscoveryStepResult[] = [];
  let lrddTemplate: string | null = null;
  let selfActorUrl: string | null = null;
  let software: DiscoverySoftware | null = null;

  // Step 1: host_meta
  {
    const url = `${scheme}://${seedHost}/.well-known/host-meta`;
    const outcome = await boundedFetch(url, "application/xrd+xml, application/xml, text/xml");
    if (outcome.kind === "ok") {
      for (const h of outcome.visitedHosts) addCandidateHost(h, "host_meta");
      const templates = extractLrddTemplates(outcome.body);
      for (const template of templates) {
        const sample = template.replaceAll("{uri}", encodeURIComponent(`acct:probe@${seedHost}`));
        addCandidateUrl(sample, "host_meta");
        if (lrddTemplate === null && template.includes("{uri}")) {
          try {
            const parsedTemplate = new URL(sample);
            if (parsedTemplate.protocol === allowedProtocol && inScope(parsedTemplate.hostname)) {
              lrddTemplate = template;
            }
          } catch {
            // Ignore malformed template URL.
          }
        }
      }
      steps.push({ step: "host_meta", status: "ok", host: normalizeAllowlistHost(outcome.finalUrl.hostname) });
    } else if (outcome.kind === "not_found") {
      steps.push({ step: "host_meta", status: "not_found", host: normalizeAllowlistHost(outcome.finalUrl.hostname) });
    } else if (outcome.kind === "blocked") {
      steps.push({ step: "host_meta", status: "blocked", host: outcome.host });
    } else {
      steps.push({ step: "host_meta", status: "error", host: outcome.host });
    }
  }

  // Step 2: webfinger (only when a handle was provided)
  if (parsed.acctResource === null) {
    steps.push({ step: "webfinger", status: "skipped", host: null });
  } else {
    const encoded = encodeURIComponent(parsed.acctResource);
    const wfUrl = lrddTemplate !== null ? lrddTemplate.replaceAll("{uri}", encoded) : `${scheme}://${seedHost}/.well-known/webfinger?resource=${encoded}`;
    const outcome = await boundedFetch(wfUrl, "application/jrd+json, application/json");
    if (outcome.kind === "ok") {
      let jrd: Record<string, unknown> | null = null;
      try {
        jrd = asRecord(JSON.parse(outcome.body));
      } catch {
        jrd = null;
      }
      if (jrd === null) {
        steps.push({ step: "webfinger", status: "error", host: normalizeAllowlistHost(outcome.finalUrl.hostname) });
      } else {
        for (const h of outcome.visitedHosts) addCandidateHost(h, "webfinger");
        const links = Array.isArray(jrd.links) ? jrd.links : [];
        for (const rawLink of links) {
          const link = asRecord(rawLink);
          if (link === null) continue;
          if (typeof link.href === "string") addCandidateUrl(link.href, "webfinger");
          if (typeof link.template === "string") addCandidateUrl(link.template.replaceAll("{uri}", encoded), "webfinger");
          if (selfActorUrl === null && link.rel === "self" && typeof link.href === "string" && typeof link.type === "string") {
            const mediaType = link.type.toLowerCase();
            if (mediaType.includes("application/activity+json") || mediaType.includes("application/ld+json")) {
              selfActorUrl = link.href;
            }
          }
        }
        steps.push({ step: "webfinger", status: "ok", host: normalizeAllowlistHost(outcome.finalUrl.hostname) });
      }
    } else if (outcome.kind === "not_found") {
      steps.push({ step: "webfinger", status: "not_found", host: normalizeAllowlistHost(outcome.finalUrl.hostname) });
    } else if (outcome.kind === "blocked") {
      steps.push({ step: "webfinger", status: "blocked", host: outcome.host });
    } else {
      steps.push({ step: "webfinger", status: "error", host: outcome.host });
    }
  }

  // Step 3: nodeinfo
  {
    const wellKnownUrl = `${scheme}://${seedHost}/.well-known/nodeinfo`;
    const outcome = await boundedFetch(wellKnownUrl, "application/json");
    if (outcome.kind === "ok") {
      let doc: Record<string, unknown> | null = null;
      try {
        doc = asRecord(JSON.parse(outcome.body));
      } catch {
        doc = null;
      }
      const links = doc !== null && Array.isArray(doc.links) ? doc.links.map(asRecord).filter((item): item is Record<string, unknown> => item !== null) : [];
      let matchedHref: string | null = null;
      for (const rel of NODEINFO_RELS) {
        const found = links.find((item) => item.rel === rel && typeof item.href === "string");
        if (found !== undefined) {
          matchedHref = found.href as string;
          break;
        }
      }
      if (matchedHref === null) {
        steps.push({ step: "nodeinfo", status: doc === null ? "error" : "not_found", host: normalizeAllowlistHost(outcome.finalUrl.hostname) });
      } else {
        for (const h of outcome.visitedHosts) addCandidateHost(h, "nodeinfo");
        addCandidateUrl(matchedHref, "nodeinfo");
        let stepHost = normalizeAllowlistHost(outcome.finalUrl.hostname);
        let hrefUrl: URL | null = null;
        try {
          hrefUrl = new URL(matchedHref);
        } catch {
          hrefUrl = null;
        }
        if (hrefUrl !== null && hrefUrl.protocol === allowedProtocol && inScope(hrefUrl.hostname)) {
          const detail = await boundedFetch(hrefUrl.href, "application/json");
          if (detail.kind === "ok") {
            for (const h of detail.visitedHosts) addCandidateHost(h, "nodeinfo");
            stepHost = normalizeAllowlistHost(detail.finalUrl.hostname) ?? stepHost;
            try {
              const info = asRecord(JSON.parse(detail.body));
              const sw = asRecord(info?.software);
              const name = typeof sw?.name === "string" ? sw.name.trim() : "";
              const version = typeof sw?.version === "string" ? sw.version.trim() : "";
              if (name.length > 0 && version.length > 0 && name.length <= MAX_SOFTWARE_LENGTH && version.length <= MAX_SOFTWARE_LENGTH) {
                software = { name, version };
              }
            } catch {
              // Ignore malformed NodeInfo software metadata.
            }
          }
        }
        steps.push({ step: "nodeinfo", status: "ok", host: stepHost });
      }
    } else if (outcome.kind === "not_found") {
      steps.push({ step: "nodeinfo", status: "not_found", host: normalizeAllowlistHost(outcome.finalUrl.hostname) });
    } else if (outcome.kind === "blocked") {
      steps.push({ step: "nodeinfo", status: "blocked", host: outcome.host });
    } else {
      steps.push({ step: "nodeinfo", status: "error", host: outcome.host });
    }
  }

  // Step 4: actor (only when webfinger yielded a self actor URL in discovery scope)
  if (selfActorUrl === null) {
    steps.push({ step: "actor", status: "skipped", host: null });
  } else {
    let actorUrl: URL | null = null;
    try {
      actorUrl = new URL(selfActorUrl);
    } catch {
      actorUrl = null;
    }
    const actorHost = actorUrl !== null ? normalizeAllowlistHost(actorUrl.hostname) : null;
    if (actorUrl === null || actorUrl.protocol !== allowedProtocol || actorHost === null || !inScope(actorHost)) {
      steps.push({ step: "actor", status: "skipped", host: actorHost });
    } else {
      let outcome = await boundedFetch(actorUrl.href, ACTIVITY_ACCEPT, { signed: false });
      // Retry once signed with the server actor key on 401 if request budget allows.
      if (outcome.kind === "error" && outcome.status === 401 && deps.signRequest !== undefined && requestCount < maxRequests && nowMs() < deadlineAt) {
        outcome = await boundedFetch(actorUrl.href, ACTIVITY_ACCEPT, { signed: true });
      }
      if (outcome.kind === "ok") {
        let doc: Record<string, unknown> | null = null;
        try {
          doc = asRecord(JSON.parse(outcome.body));
        } catch {
          doc = null;
        }
        if (doc === null) {
          steps.push({ step: "actor", status: "error", host: normalizeAllowlistHost(outcome.finalUrl.hostname) });
        } else {
          if (typeof doc.id === "string") addCandidateUrl(doc.id, "actor.id");
          if (typeof doc.inbox === "string") addCandidateUrl(doc.inbox, "actor.inbox");
          const endpoints = asRecord(doc.endpoints);
          if (typeof endpoints?.sharedInbox === "string") addCandidateUrl(endpoints.sharedInbox, "actor.sharedInbox");
          for (const url of extractUrlStrings(doc.icon)) addCandidateUrl(url, "actor.icon");
          for (const url of extractUrlStrings(doc.image)) addCandidateUrl(url, "actor.image");
          const publicKeys = Array.isArray(doc.publicKey) ? doc.publicKey : [doc.publicKey];
          for (const rawKey of publicKeys) {
            const keyObj = asRecord(rawKey);
            if (typeof keyObj?.id === "string") addCandidateUrl(keyObj.id, "actor.publicKey");
          }
          steps.push({ step: "actor", status: "ok", host: normalizeAllowlistHost(outcome.finalUrl.hostname) });
        }
      } else if (outcome.kind === "not_found") {
        steps.push({ step: "actor", status: "not_found", host: normalizeAllowlistHost(outcome.finalUrl.hostname) });
      } else if (outcome.kind === "blocked") {
        steps.push({ step: "actor", status: "blocked", host: outcome.host });
      } else {
        steps.push({ step: "actor", status: "error", host: outcome.host });
      }
    }
  }

  // Classify every unique candidate host using DNS only (no HTTP fetch).
  const classifyCandidateHost = async (host: string): Promise<DiscoveryIpClass> => {
    if (!canResolve()) return "unresolved";
    const remaining = deadlineAt - nowMs();
    if (remaining <= 0) return "unresolved";
    let timer: ReturnType<typeof setTimeout> | undefined;
    try {
      const records = await Promise.race([
        resolve(host),
        new Promise<null>((res) => {
          timer = setTimeout(() => res(null), Math.max(1, Math.min(requestTimeoutMs, remaining)));
        }),
      ]);
      return classifyAddressesForDiscovery(records);
    } catch {
      return "unresolved";
    } finally {
      if (timer !== undefined) clearTimeout(timer);
    }
  };

  const entries = [...candidateSources.entries()];
  const classes = await Promise.all(entries.map(([host]) => classifyCandidateHost(host)));
  const candidates: DiscoveryCandidate[] = entries.map(([host, sources], index) => ({
    host,
    sources: [...sources],
    ip_class: classes[index],
  }));

  return {
    target: parsed.displayTarget,
    seed_host: seedHost,
    software,
    steps,
    candidates,
  };
}

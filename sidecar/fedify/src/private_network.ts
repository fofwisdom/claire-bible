// Shared FQDN validation, 3-way IP classification, blocked-subdomain collection, and outbound SSRF guard fetch (docs/design/PRIVATE_NETWORK_FEDERATION_DESIGN.md Sections 3 and 7).

import { lookup as dnsLookup } from "node:dns/promises";
import { isIP } from "node:net";
import { UrlError } from "@fedify/vocab-runtime";
import { PRIVATE_BLOCKED_REPORT_MAX, type PrivateAllowlistRule, type PrivateBlockedContext, type PrivateBlockedItem } from "./internal_api.ts";
import { logWarn } from "./log.ts";

export type IpClass = "strictly_prohibited" | "permitted_private" | "public";
export type DiscoveryIpClass = "private" | "public" | "prohibited" | "unresolved";
export type HostValidationError = "invalid_host" | "ip_literal_not_allowed";

export interface PrivateNetworkPolicy {
  allowAllPrivate: boolean;
  allowlist: readonly PrivateAllowlistRule[];
}

export type DnsAddress = { address: string; family: number };
export type DnsResolver = (hostname: string) => Promise<readonly DnsAddress[]>;

export type HostAddressVerdict =
  | { ok: true; addresses: string[]; ipClass: "public" | "private" }
  | { ok: false; reason: "dns_failure" | "prohibited_ip" | "blocked_private_host"; address?: string; blockedParent: PrivateAllowlistRule | null };

export interface EvaluateHostOptions {
  resolve?: DnsResolver;
  allowHost?: (normalizedHost: string) => boolean;
}

export interface SsrfGuardOptions {
  policy: () => Promise<PrivateNetworkPolicy> | PrivateNetworkPolicy;
  resolve?: DnsResolver;
  canResolve?: () => boolean;
  now?: () => number;
  onBlockedSubdomain?: (host: string, parentHost: string, context: PrivateBlockedContext) => void;
  onWarn?: (message: string) => void;
  maxRedirects?: number;
}

export const PRIVATE_BLOCKED_FLUSH_MS = 5_000;
const PRIVATE_BLOCKED_MAX_COUNT = 100_000;
const WARN_INTERVAL_SECONDS = 3600;
const WARN_MAX_HOSTS = 256;
const DEFAULT_MAX_REDIRECTS = 20;
const REDIRECT_STATUSES = new Set([301, 302, 303, 307, 308]);

// Control characters (Unicode Cc covers ASCII 0..31 and 127..159, plus Cf, Zl, Zp) and whitespace.
const CONTROL_OR_SPACE = /[\s\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/u;
// Characters that cannot appear in an FQDN entry.
const FORBIDDEN_HOST_CHARS = /[:/?#@[\\\]*]/;
const DNS_LABEL = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/;
const DIGITS_ONLY = /^[0-9]+$/;

export function canResolveNetwork(): boolean {
  try {
    return Deno.permissions.querySync({ name: "net" }).state === "granted";
  } catch {
    return false;
  }
}

export function defaultDnsResolver(hostname: string): Promise<readonly DnsAddress[]> {
  return dnsLookup(hostname, { all: true, verbatim: true });
}

// Validates and normalizes an FQDN according to Section 3.1.
export function validateAllowlistHost(raw: string): { ok: true; host: string } | { ok: false; error: HostValidationError } {
  if (typeof raw !== "string") return { ok: false, error: "invalid_host" };
  const trimmed = raw.trim().toLowerCase();
  if (trimmed.length === 0 || CONTROL_OR_SPACE.test(trimmed)) return { ok: false, error: "invalid_host" };
  const unbracketed = trimmed.startsWith("[") && trimmed.endsWith("]") ? trimmed.slice(1, -1) : trimmed;
  if (isIP(unbracketed) !== 0) return { ok: false, error: "ip_literal_not_allowed" };
  const stripped = trimmed.endsWith(".") ? trimmed.slice(0, -1) : trimmed;
  if (stripped.length === 0 || FORBIDDEN_HOST_CHARS.test(stripped)) return { ok: false, error: "invalid_host" };
  if (isIP(stripped) !== 0) return { ok: false, error: "ip_literal_not_allowed" };
  const rawLabels = stripped.split(".");
  if (DIGITS_ONLY.test(rawLabels[rawLabels.length - 1])) return { ok: false, error: "ip_literal_not_allowed" };
  let parsed: URL;
  try {
    parsed = new URL(`https://${stripped}`);
  } catch {
    return { ok: false, error: "invalid_host" };
  }
  if (parsed.username !== "" || parsed.password !== "" || parsed.port !== "" || parsed.pathname !== "/" || parsed.search !== "" || parsed.hash !== "") {
    return { ok: false, error: "invalid_host" };
  }
  const ascii = parsed.hostname.toLowerCase();
  const asciiUnbracketed = ascii.startsWith("[") && ascii.endsWith("]") ? ascii.slice(1, -1) : ascii;
  if (isIP(asciiUnbracketed) !== 0) return { ok: false, error: "ip_literal_not_allowed" };
  if (ascii.length < 1 || ascii.length > 253) return { ok: false, error: "invalid_host" };
  const labels = ascii.split(".");
  if (labels.length < 2) {
    return { ok: false, error: DIGITS_ONLY.test(ascii) ? "ip_literal_not_allowed" : "invalid_host" };
  }
  for (const label of labels) {
    if (!DNS_LABEL.test(label)) return { ok: false, error: "invalid_host" };
  }
  if (DIGITS_ONLY.test(labels[labels.length - 1])) return { ok: false, error: "ip_literal_not_allowed" };
  if (ascii === "localhost" || ascii.endsWith(".localhost")) return { ok: false, error: "invalid_host" };
  return { ok: true, host: ascii };
}

export function normalizeAllowlistHost(raw: string): string | null {
  const result = validateAllowlistHost(raw);
  return result.ok ? result.host : null;
}

// Returns true when `hostname` matches an entry in `entries` (exact match, or strict subdomain when include_subdomains is true).
export function hostMatchesAllowlist(hostname: string, entries: readonly PrivateAllowlistRule[]): boolean {
  const normalized = normalizeAllowlistHost(hostname);
  if (normalized === null) return false;
  for (const entry of entries) {
    const entryHost = entry.host.toLowerCase().replace(/\.$/, "");
    if (normalized === entryHost) return true;
    if (entry.include_subdomains && normalized.endsWith(`.${entryHost}`)) return true;
  }
  return false;
}

// Returns the most specific allowlisted parent entry with include_subdomains=false when `hostname` is a strict subdomain of it and is not otherwise allowed.
export function findBlockedParent(hostname: string, entries: readonly PrivateAllowlistRule[]): PrivateAllowlistRule | null {
  const normalized = normalizeAllowlistHost(hostname);
  if (normalized === null || hostMatchesAllowlist(normalized, entries)) return null;
  let best: PrivateAllowlistRule | null = null;
  for (const entry of entries) {
    if (entry.include_subdomains) continue;
    const entryHost = entry.host.toLowerCase().replace(/\.$/, "");
    if (!normalized.endsWith(`.${entryHost}`)) continue;
    if (best === null || entryHost.length > best.host.length) best = { host: entryHost, include_subdomains: false };
  }
  return best;
}

function parseIpv4Octets(address: string): [number, number, number, number] | null {
  if (isIP(address) !== 4) return null;
  const parts = address.split(".");
  if (parts.length !== 4) return null;
  const octets = parts.map((part) => Number(part));
  if (octets.some((octet) => !Number.isInteger(octet) || octet < 0 || octet > 255)) return null;
  return [octets[0], octets[1], octets[2], octets[3]];
}

function classifyIpv4Octets(a: number, b: number, c: number, d: number): IpClass {
  // Strictly prohibited IPv4 ranges (Section 3.3).
  if (a === 0) return "strictly_prohibited"; // 0.0.0.0/8 Unspecified
  if (a === 127) return "strictly_prohibited"; // 127.0.0.0/8 Loopback
  if (a === 169 && b === 254) return "strictly_prohibited"; // 169.254.0.0/16 Link-Local / IMDS
  if (a === 192 && b === 0 && c === 0) return "strictly_prohibited"; // 192.0.0.0/24 IETF Protocol
  if (a === 192 && b === 0 && c === 2) return "strictly_prohibited"; // 192.0.2.0/24 Documentation
  if (a === 198 && (b === 18 || b === 19)) return "strictly_prohibited"; // 198.18.0.0/15 Benchmarking
  if (a === 198 && b === 51 && c === 100) return "strictly_prohibited"; // 198.51.100.0/24 Documentation
  if (a === 203 && b === 0 && c === 113) return "strictly_prohibited"; // 203.0.113.0/24 Documentation
  if (a >= 224) return "strictly_prohibited"; // 224.0.0.0/4 Multicast and 240.0.0.0/4 Reserved + Broadcast
  if (a === 100 && b === 100 && c === 100 && d === 200) return "strictly_prohibited"; // 100.100.100.200 Alibaba Cloud metadata (inside 100.64.0.0/10)

  // Permitted private IPv4 ranges (Section 3.3).
  if (a === 10) return "permitted_private"; // 10.0.0.0/8 RFC 1918
  if (a === 172 && b >= 16 && b <= 31) return "permitted_private"; // 172.16.0.0/12 RFC 1918
  if (a === 192 && b === 168) return "permitted_private"; // 192.168.0.0/16 RFC 1918
  if (a === 100 && b >= 64 && b <= 127) return "permitted_private"; // 100.64.0.0/10 CGNAT / Tailscale

  return "public";
}

function parseIpv6Groups(address: string): Uint16Array | null {
  if (isIP(address) !== 6) return null;
  const halves = address.split("::");
  if (halves.length > 2) return null;
  const parsePart = (part: string, allowIpv4Tail: boolean): number[] | null => {
    if (part === "") return [];
    const tokens = part.split(":");
    const values: number[] = [];
    for (let i = 0; i < tokens.length; i += 1) {
      const token = tokens[i];
      if (allowIpv4Tail && i === tokens.length - 1 && token.includes(".")) {
        const octets = parseIpv4Octets(token);
        if (octets === null) return null;
        values.push((octets[0] << 8) | octets[1], (octets[2] << 8) | octets[3]);
      } else {
        if (!/^[0-9a-fA-F]{1,4}$/.test(token)) return null;
        values.push(parseInt(token, 16));
      }
    }
    return values;
  };
  const left = parsePart(halves[0], halves.length === 1);
  if (left === null) return null;
  if (halves.length === 1) {
    if (left.length !== 8) return null;
    return Uint16Array.from(left);
  }
  const right = parsePart(halves[1], true);
  if (right === null || left.length + right.length >= 8) return null;
  const groups = new Uint16Array(8);
  for (let i = 0; i < left.length; i += 1) groups[i] = left[i];
  const rightOffset = 8 - right.length;
  for (let i = 0; i < right.length; i += 1) groups[rightOffset + i] = right[i];
  return groups;
}

// Classifies an IPv4 or IPv6 address into strictly_prohibited, permitted_private, or public (Section 3.3).
export function classifyIpAddress(rawAddress: string): IpClass {
  const trimmed = rawAddress.trim();
  const unbracketed = trimmed.startsWith("[") && trimmed.endsWith("]") ? trimmed.slice(1, -1) : trimmed;
  // An address with an IPv6 zone identifier is link-local and strictly prohibited.
  if (unbracketed.includes("%")) return "strictly_prohibited";
  const family = isIP(unbracketed);
  if (family === 4) {
    const octets = parseIpv4Octets(unbracketed);
    return octets === null ? "strictly_prohibited" : classifyIpv4Octets(octets[0], octets[1], octets[2], octets[3]);
  }
  if (family === 6) {
    const g = parseIpv6Groups(unbracketed);
    if (g === null) return "strictly_prohibited";
    // Unwrap IPv4-mapped IPv6 (::ffff:0:0/96) and classify by the IPv4 table.
    if (g[0] === 0 && g[1] === 0 && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0xffff) {
      return classifyIpv4Octets(g[6] >> 8, g[6] & 0xff, g[7] >> 8, g[7] & 0xff);
    }
    // fd00:ec2::254 is the AWS metadata service over IPv6 (inside fc00::/7).
    if (g[0] === 0xfd00 && g[1] === 0x0ec2 && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0 && g[6] === 0 && g[7] === 0x0254) return "strictly_prohibited";
    // IPv6 Unique Local Address (fc00::/7) is permitted_private.
    if ((g[0] & 0xfe00) === 0xfc00) return "permitted_private";
    // All remaining non-global ranges outside 2000::/3 (including ::1, ::, fe80::/10, ff00::/8, 100::/64, fec0::/10, ::/96, 64:ff9b::/96, 64:ff9b:1::/48) are strictly_prohibited.
    if ((g[0] & 0xe000) !== 0x2000) return "strictly_prohibited";
    // Strictly prohibited sub-ranges within 2000::/3.
    if (g[0] === 0x2001 && g[1] === 0x0db8) return "strictly_prohibited"; // 2001:db8::/32 Documentation
    if (g[0] === 0x2001 && g[1] === 0x0002 && g[2] === 0x0000) return "strictly_prohibited"; // 2001:2::/48 Benchmarking
    if (g[0] === 0x2002) return "strictly_prohibited"; // 2002::/16 6to4
    if (g[0] === 0x2001 && g[1] === 0x0000) return "strictly_prohibited"; // 2001::/32 Teredo
    if (g[0] === 0x2001 && (g[1] & 0xfff0) === 0x0010) return "strictly_prohibited"; // 2001:10::/28 ORCHID
    return "public";
  }
  return "strictly_prohibited";
}

// True for the addresses that stay blocked also when the development switch permits all private addresses (allowAllPrivate): link-local (with the IMDS address 169.254.169.254), the unspecified address, multicast, broadcast, NAT64, and the cloud metadata addresses 100.100.100.200 and fd00:ec2::254. Loopback is permitted by the development switch: a development server listens on a loopback address by default (docs/implementation/EXTERNAL_ACCESS.md), and its self-check requests its own public origin. An IPv4-mapped IPv6 address is checked as its IPv4 address; an address that does not parse is blocked.
export function isAlwaysBlockedAddress(rawAddress: string): boolean {
  const trimmed = rawAddress.trim();
  const unbracketed = trimmed.startsWith("[") && trimmed.endsWith("]") ? trimmed.slice(1, -1) : trimmed;
  if (unbracketed.includes("%")) return true;
  let octets: [number, number, number, number] | null = null;
  const family = isIP(unbracketed);
  if (family === 4) {
    octets = parseIpv4Octets(unbracketed);
    if (octets === null) return true;
  } else if (family === 6) {
    const g = parseIpv6Groups(unbracketed);
    if (g === null) return true;
    if (g[0] === 0 && g[1] === 0 && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0xffff) {
      octets = [g[6] >> 8, g[6] & 0xff, g[7] >> 8, g[7] & 0xff];
    } else {
      const unspecified = g[0] === 0 && g[1] === 0 && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0 && g[6] === 0 && g[7] === 0;
      const linkLocal = (g[0] & 0xffc0) === 0xfe80;
      const multicast = (g[0] & 0xff00) === 0xff00;
      const nat64WellKnown = g[0] === 0x0064 && g[1] === 0xff9b && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0;
      const nat64Local = g[0] === 0x0064 && g[1] === 0xff9b && g[2] === 0x0001;
      const awsMetadata = g[0] === 0xfd00 && g[1] === 0x0ec2 && g[2] === 0 && g[3] === 0 && g[4] === 0 && g[5] === 0 && g[6] === 0 && g[7] === 0x0254;
      return unspecified || linkLocal || multicast || nat64WellKnown || nat64Local || awsMetadata;
    }
  } else {
    return true;
  }
  const [a, b, c, d] = octets;
  return a === 0 || (a === 169 && b === 254) || (a === 100 && b === 100 && c === 100 && d === 200) || (a >= 224 && a <= 239) || (a === 255 && b === 255 && c === 255 && d === 255);
}

// The development switch (allowAllPrivate) permits each address (loopback too) except the ones of isAlwaysBlockedAddress. Throws Fedify's UrlError for such an address of `hostname` (an IP literal, or each address that the resolver gives).
async function checkDevelopmentAddresses(hostname: string, resolve: DnsResolver, canResolve: () => boolean): Promise<HostAddressVerdict> {
  const literal = hostname.startsWith("[") && hostname.endsWith("]") ? hostname.slice(1, -1) : hostname;
  if (isIP(literal) !== 0) {
    if (isAlwaysBlockedAddress(literal)) throw new UrlError(`Disallowed link-local or metadata address ${literal}`, { reason: "disallowed" });
    return { ok: true, addresses: [literal], ipClass: "private" };
  }
  if (!canResolve()) return { ok: true, addresses: [], ipClass: "private" };
  let found: readonly DnsAddress[];
  try {
    found = await resolve(literal);
  } catch {
    throw new UrlError(`DNS lookup failed for ${literal}`, { reason: "dns" });
  }
  const addresses = found.map((entry) => entry.address.trim()).filter((address) => address !== "");
  if (addresses.length === 0) throw new UrlError(`DNS lookup failed for ${literal}`, { reason: "dns" });
  const blocked = addresses.find((address) => isAlwaysBlockedAddress(address));
  if (blocked !== undefined) throw new UrlError(`Disallowed link-local or metadata address ${blocked} for ${literal}`, { reason: "disallowed" });
  return { ok: true, addresses, ipClass: "private" };
}

// Summarizes DNS lookup results for Related Host Discovery.
export function classifyAddressesForDiscovery(records: readonly { address: string }[] | null): DiscoveryIpClass {
  if (records === null || records.length === 0) return "unresolved";
  let hasPrivate = false;
  let validCount = 0;
  for (const record of records) {
    const clean = record.address.trim();
    if (clean === "") continue;
    validCount += 1;
    const ipClass = classifyIpAddress(clean);
    if (ipClass === "strictly_prohibited") return "prohibited";
    if (ipClass === "permitted_private") hasPrivate = true;
  }
  if (validCount === 0) return "unresolved";
  return hasPrivate ? "private" : "public";
}

// Evaluates all resolved addresses of `hostname` against the 3-way IP classifier and allowlist (Section 3.4).
export async function evaluateHostAddresses(hostname: string, allowlist: readonly PrivateAllowlistRule[], options: EvaluateHostOptions = {}): Promise<HostAddressVerdict> {
  const literal = hostname.startsWith("[") && hostname.endsWith("]") ? hostname.slice(1, -1) : hostname;
  const literalFamily = isIP(literal);
  if (literalFamily !== 0) {
    const ipClass = classifyIpAddress(literal);
    if (ipClass === "strictly_prohibited") return { ok: false, reason: "prohibited_ip", address: literal, blockedParent: null };
    if (ipClass === "public") return { ok: true, addresses: [literal], ipClass: "public" };
    // IP literals never match the FQDN allowlist.
    return { ok: false, reason: "blocked_private_host", address: literal, blockedParent: null };
  }
  const resolve = options.resolve ?? defaultDnsResolver;
  let found: readonly DnsAddress[];
  try {
    found = await resolve(literal);
  } catch {
    return { ok: false, reason: "dns_failure", blockedParent: null };
  }
  const addresses: string[] = [];
  let firstPrivateAddress: string | undefined = undefined;
  for (const entry of found) {
    const addr = entry.address.trim();
    if (addr === "") continue;
    const ipClass = classifyIpAddress(addr);
    if (ipClass === "strictly_prohibited") {
      return { ok: false, reason: "prohibited_ip", address: addr, blockedParent: null };
    }
    if (ipClass === "permitted_private" && firstPrivateAddress === undefined) {
      firstPrivateAddress = addr;
    }
    addresses.push(addr);
  }
  if (addresses.length === 0) return { ok: false, reason: "dns_failure", blockedParent: null };
  if (firstPrivateAddress === undefined) return { ok: true, addresses, ipClass: "public" };
  const normalized = normalizeAllowlistHost(literal);
  const allowed = normalized !== null && (options.allowHost !== undefined ? options.allowHost(normalized) : hostMatchesAllowlist(normalized, allowlist));
  if (allowed) return { ok: true, addresses, ipClass: "private" };
  return { ok: false, reason: "blocked_private_host", address: firstPrivateAddress, blockedParent: findBlockedParent(literal, allowlist) };
}

// Buffers deduplicated blocked-subdomain events in memory for reporting to Claire (Sections 5.2 and 7.4).
export class PrivateBlockedCollector {
  readonly #items = new Map<string, PrivateBlockedItem>();

  get size(): number {
    return this.#items.size;
  }

  // Records one blocked-subdomain event. Returns true when a new host entry was inserted.
  record(host: string, parentHost: string, context: PrivateBlockedContext, nowSeconds: number): boolean {
    const normalizedHost = normalizeAllowlistHost(host);
    const normalizedParent = normalizeAllowlistHost(parentHost);
    if (normalizedHost === null || normalizedParent === null) return false;
    const existing = this.#items.get(normalizedHost);
    if (existing !== undefined) {
      existing.count = Math.min(PRIVATE_BLOCKED_MAX_COUNT, existing.count + 1);
      existing.last_at = Math.max(existing.last_at, nowSeconds);
      existing.context = context;
      existing.parent_host = normalizedParent;
      return false;
    }
    if (this.#items.size >= PRIVATE_BLOCKED_REPORT_MAX) {
      let oldestKey: string | null = null;
      let oldestAt = Infinity;
      for (const [key, item] of this.#items) {
        if (item.last_at < oldestAt) {
          oldestAt = item.last_at;
          oldestKey = key;
        }
      }
      if (oldestKey !== null) this.#items.delete(oldestKey);
    }
    this.#items.set(normalizedHost, { host: normalizedHost, parent_host: normalizedParent, context, count: 1, last_at: nowSeconds });
    return true;
  }

  take(): PrivateBlockedItem[] {
    const items = [...this.#items.values()];
    this.#items.clear();
    return items;
  }

  restore(items: readonly PrivateBlockedItem[]): void {
    for (const item of items) {
      const existing = this.#items.get(item.host);
      if (existing !== undefined) {
        existing.count = Math.min(PRIVATE_BLOCKED_MAX_COUNT, existing.count + item.count);
        existing.last_at = Math.max(existing.last_at, item.last_at);
      } else if (this.#items.size < PRIVATE_BLOCKED_REPORT_MAX) {
        this.#items.set(item.host, { ...item });
      }
    }
  }
}

function requestUrlString(input: RequestInfo | URL): string {
  if (input instanceof Request) return input.url;
  return input instanceof URL ? input.href : String(input);
}

function requestMethod(input: RequestInfo | URL, init?: RequestInit): string {
  return (init?.method ?? (input instanceof Request ? input.method : "GET")).toUpperCase();
}

function inferContext(url: URL, method: string): PrivateBlockedContext {
  if (url.pathname === "/.well-known/webfinger") return "webfinger";
  if (method === "POST") return "delivery";
  return "fetch";
}

// Throws Fedify's UrlError when `rawUrl` violates the private network policy.
export async function validatePolicyUrl(
  rawUrl: string | URL,
  policy: PrivateNetworkPolicy,
  options: {
    resolve?: DnsResolver;
    canResolve?: () => boolean;
    context?: PrivateBlockedContext;
    onBlockedSubdomain?: (host: string, parentHost: string, context: PrivateBlockedContext) => void;
    onBlockedPrivate?: (host: string, parentHost: string, address: string, context: PrivateBlockedContext) => void;
    allowHost?: (normalizedHost: string) => boolean;
  } = {},
): Promise<HostAddressVerdict> {
  const urlStr = rawUrl instanceof URL ? rawUrl.href : rawUrl;
  let url: URL;
  try {
    url = new URL(urlStr);
  } catch {
    throw new UrlError(`Invalid URL: ${urlStr}`, { reason: "disallowed" });
  }
  if ((url.protocol !== "https:" && url.protocol !== "http:") || url.hostname === "") {
    throw new UrlError(`Disallowed URL scheme or host: ${url.href}`, { reason: "disallowed" });
  }
  const literal = url.hostname.startsWith("[") && url.hostname.endsWith("]") ? url.hostname.slice(1, -1) : url.hostname;
  const canResolve = options.canResolve ?? (options.resolve !== undefined ? () => true : canResolveNetwork);
  // The development switch permits private and loopback addresses, but link-local and the metadata addresses stay blocked.
  if (policy.allowAllPrivate) return await checkDevelopmentAddresses(url.hostname, options.resolve ?? defaultDnsResolver, canResolve);
  if (isIP(literal) === 0 && !canResolve()) {
    return { ok: true, addresses: [], ipClass: "public" };
  }
  const verdict = await evaluateHostAddresses(url.hostname, policy.allowlist, { resolve: options.resolve, allowHost: options.allowHost });
  if (verdict.ok) return verdict;
  if (verdict.reason === "dns_failure") {
    throw new UrlError(`DNS lookup failed for ${url.hostname}`, { reason: "dns" });
  }
  if (verdict.reason === "prohibited_ip") {
    throw new UrlError(`Disallowed prohibited address ${verdict.address ?? ""} for ${url.hostname}`, { reason: "disallowed" });
  }
  if (verdict.blockedParent !== null) {
    const normalizedHost = normalizeAllowlistHost(url.hostname);
    const context = options.context ?? "fetch";
    if (normalizedHost !== null) {
      options.onBlockedSubdomain?.(normalizedHost, verdict.blockedParent.host, context);
      options.onBlockedPrivate?.(normalizedHost, verdict.blockedParent.host, verdict.address ?? "", context);
    }
  }
  throw new UrlError(`Disallowed private address ${verdict.address ?? ""} for ${url.hostname}`, { reason: "disallowed" });
}

// Wraps `innerFetch` to enforce the 3-way IP classifier and FQDN allowlist on every request and redirect hop (Section 7.1).
export function ssrfGuardFetch(innerFetch: typeof fetch, options: SsrfGuardOptions): typeof fetch {
  const now = options.now ?? (() => Date.now() / 1000);
  const onWarn = options.onWarn ?? logWarn;
  const maxRedirects = options.maxRedirects ?? DEFAULT_MAX_REDIRECTS;
  const warned = new Map<string, number>();

  const warnBlockedSubdomain = (host: string, parentHost: string, address: string) => {
    const current = now();
    const last = warned.get(host);
    if (last !== undefined && current - last < WARN_INTERVAL_SECONDS) return;
    if (warned.size >= WARN_MAX_HOSTS) warned.clear();
    warned.set(host, current);
    onWarn(`private network request refused: ${host} resolved to ${address} and is a subdomain of allowlisted host ${parentHost} (include_subdomains is off)`);
  };

  return (async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const initialUrlStr = requestUrlString(input);
    let currentUrl: URL;
    try {
      currentUrl = new URL(initialUrlStr);
    } catch {
      throw new UrlError(`Invalid URL: ${initialUrlStr}`, { reason: "disallowed" });
    }
    if ((currentUrl.protocol !== "https:" && currentUrl.protocol !== "http:") || currentUrl.hostname === "") {
      throw new UrlError(`Disallowed URL scheme or host: ${currentUrl.href}`, { reason: "disallowed" });
    }

    // The development switch (allowAllPrivate) does not skip the guard: validatePolicyUrl still blocks link-local and the metadata addresses on each hop.
    const policy = await options.policy();

    const method = requestMethod(input, init);
    const checkUrl = async (target: URL, targetMethod: string) => {
      await validatePolicyUrl(target, policy, {
        resolve: options.resolve,
        canResolve: options.canResolve,
        context: inferContext(target, targetMethod),
        onBlockedSubdomain: options.onBlockedSubdomain,
        onBlockedPrivate: (host, parentHost, address) => warnBlockedSubdomain(host, parentHost, address),
      });
    };

    await checkUrl(currentUrl, method);

    const redirectMode = init?.redirect ?? (input instanceof Request ? input.redirect : "follow");
    if (redirectMode !== "follow") {
      return await innerFetch(input, init);
    }

    // Follow redirects manually so every redirect hop passes through the SSRF guard.
    let currentRequest = new Request(input, { ...init, redirect: "manual" });
    for (let hop = 0; hop <= maxRedirects; hop += 1) {
      const response = await innerFetch(currentRequest, { redirect: "manual" });
      if (!REDIRECT_STATUSES.has(response.status)) return response;
      const location = response.headers.get("location");
      if (location === null) return response;
      await response.body?.cancel();
      if (hop === maxRedirects) throw new TypeError("too many redirects");
      let nextUrl: URL;
      try {
        nextUrl = new URL(location, currentUrl);
      } catch {
        throw new UrlError(`Invalid redirect URL: ${location}`, { reason: "disallowed" });
      }
      const downgradeToGet = response.status === 303 || ((response.status === 301 || response.status === 302) && currentRequest.method === "POST");
      const nextMethod = downgradeToGet ? "GET" : currentRequest.method;
      await checkUrl(nextUrl, nextMethod);
      const nextHeaders = new Headers(currentRequest.headers);
      if (nextUrl.origin !== currentUrl.origin) {
        nextHeaders.delete("authorization");
        nextHeaders.delete("cookie");
      }
      if (downgradeToGet) {
        nextHeaders.delete("content-type");
        nextHeaders.delete("content-length");
      }
      currentUrl = nextUrl;
      currentRequest = new Request(nextUrl, {
        method: nextMethod,
        headers: nextHeaders,
        body: downgradeToGet || nextMethod === "GET" || nextMethod === "HEAD" ? null : currentRequest.body,
        redirect: "manual",
        signal: init?.signal ?? currentRequest.signal,
      });
    }
    throw new TypeError("too many redirects");
  }) as typeof fetch;
}

// The cause of a 401 that only the operator can repair: the key of a signed inbox request is at an address that is not permitted (FEDERATION.md Section 4.3, PRIVATE_NETWORK_FEDERATION_DESIGN.md Section 7.3).

import { isIP } from "node:net";
import { UrlError, validatePublicUrl } from "@fedify/vocab-runtime";
import type { PrivateAllowlistRule, PrivateBlockedContext } from "./internal_api.ts";
import { canResolveNetwork, type DnsResolver, evaluateHostAddresses, normalizeAllowlistHost, type PrivateNetworkPolicy } from "./private_network.ts";

// The keyId parameter of the Signature header (draft-cavage) or the keyid parameter of Signature-Input (RFC 9421).
const KEY_ID = /(?:^|[\s,;])keyid="([^"]+)"/i;
// The time in seconds before the warning for the same host is written again.
const NOTICE_INTERVAL_SECONDS = 3600;
// The largest number of hosts that the notice keeps. When the list is full, it starts again.
const NOTICE_HOSTS = 256;

export type KeyAddressRefusalKind = "prohibited" | "blocked_subdomain" | "private";

export class KeyAddressPolicyError extends UrlError {
  readonly kind: KeyAddressRefusalKind;
  readonly blockedHost: string | null;
  readonly blockedParent: PrivateAllowlistRule | null;

  constructor(message: string, kind: KeyAddressRefusalKind, blockedHost: string | null = null, blockedParent: PrivateAllowlistRule | null = null) {
    super(message, { reason: "disallowed" });
    this.kind = kind;
    this.blockedHost = blockedHost;
    this.blockedParent = blockedParent;
  }
}

// Creates a policy-aware checker for KeyAddressNotice (Section 7.3).
export function createKeyAddressCheck(
  policyProvider: () => Promise<PrivateNetworkPolicy> | PrivateNetworkPolicy,
  options: {
    resolve?: DnsResolver;
    canResolve?: () => boolean;
    onBlockedSubdomain?: (host: string, parentHost: string, context: PrivateBlockedContext) => void;
  } = {},
): (url: string) => Promise<void> {
  const canResolve = options.canResolve ?? (options.resolve !== undefined ? () => true : canResolveNetwork);
  return async (rawUrl: string): Promise<void> => {
    const policy = await policyProvider();
    if (policy.allowAllPrivate) return;
    let url: URL;
    try {
      url = new URL(rawUrl);
    } catch {
      throw new UrlError(`Invalid URL: ${rawUrl}`, { reason: "disallowed" });
    }
    if ((url.protocol !== "https:" && url.protocol !== "http:") || url.hostname === "") {
      throw new UrlError(`Disallowed URL: ${rawUrl}`, { reason: "disallowed" });
    }
    const literal = url.hostname.startsWith("[") && url.hostname.endsWith("]") ? url.hostname.slice(1, -1) : url.hostname;
    if (isIP(literal) === 0 && !canResolve()) return;
    const verdict = await evaluateHostAddresses(url.hostname, policy.allowlist, { resolve: options.resolve });
    if (verdict.ok) return;
    if (verdict.reason === "dns_failure") {
      throw new UrlError(`DNS lookup failed for ${url.hostname}`, { reason: "dns" });
    }
    if (verdict.reason === "prohibited_ip") {
      throw new KeyAddressPolicyError(`Prohibited address: ${verdict.address ?? "unknown"}`, "prohibited");
    }
    if (verdict.blockedParent !== null) {
      const normalized = normalizeAllowlistHost(url.hostname);
      if (normalized !== null) {
        options.onBlockedSubdomain?.(normalized, verdict.blockedParent.host, "key_fetch");
      }
      throw new KeyAddressPolicyError(`Private address: ${verdict.address ?? "unknown"}`, "blocked_subdomain", normalized, verdict.blockedParent);
    }
    throw new KeyAddressPolicyError(`Invalid or private address: ${verdict.address ?? "unknown"}`, "private");
  };
}

// The key ID of a signed request: the first one of Signature-Input (RFC 9421), else the one of Signature (draft-cavage). Null when there is none, or when it is not a URL.
export function signatureKeyId(headers: Headers): URL | null {
  const match = KEY_ID.exec(headers.get("signature-input") ?? "") ?? KEY_ID.exec(headers.get("signature") ?? "");
  if (match === null) return null;
  try {
    return new URL(match[1]);
  } catch {
    return null;
  }
}

// Gives one warning for each key host that the address check refuses, at most one time in NOTICE_INTERVAL_SECONDS for each host.
export class KeyAddressNotice {
  readonly #now: () => number;
  readonly #check: (url: string) => Promise<void>;
  readonly #written = new Map<string, number>();

  // `now` gives Unix time in seconds. `check` is the address check; tests can replace it.
  constructor(now: () => number, check: (url: string) => Promise<void> = validatePublicUrl) {
    this.#now = now;
    this.#check = check;
  }

  // The text of the warning for a signed request that got 401, or null: no key ID, the address check accepts the key URL or cannot resolve its host, or the warning for this host was written recently. Only the host and the refused address go into the text: the request can come from any client.
  async notice(headers: Headers): Promise<string | null> {
    const keyId = signatureKeyId(headers);
    if (keyId === null) return null;
    const last = this.#written.get(keyId.host);
    if (last !== undefined && this.#now() - last < NOTICE_INTERVAL_SECONDS) return null;
    let refusal: string;
    let policyError: KeyAddressPolicyError | null = null;
    try {
      await this.#check(keyId.href);
      return null;
    } catch (error) {
      // A failed DNS lookup (reason "dns") is not this case: the name has no address, and the warning would give the wrong repair.
      if (!(error instanceof UrlError) || error.reason !== "disallowed") return null;
      refusal = error.message;
      if (error instanceof KeyAddressPolicyError) policyError = error;
    }
    if (this.#written.size >= NOTICE_HOSTS) this.#written.clear();
    this.#written.set(keyId.host, this.#now());
    if (policyError?.kind === "prohibited") {
      return `signed inbox request refused: the address check refused the key host ${keyId.host} (${refusal}); loopback, link-local, and metadata addresses are never allowed`;
    }
    if (policyError?.kind === "blocked_subdomain" && policyError.blockedHost !== null && policyError.blockedParent !== null) {
      return `signed inbox request refused: the address check refused the key host ${keyId.host} (${refusal}); add ${policyError.blockedHost} or enable include_subdomains on ${policyError.blockedParent.host} in the private network allowlist`;
    }
    return `signed inbox request refused: the address check refused the key host ${keyId.host} (${refusal}), so the key cannot be read. If the DNS of this server gives a private address for a public name (split-horizon DNS), make it give the public address (docs/implementation/EXTERNAL_ACCESS.md)`;
  }
}

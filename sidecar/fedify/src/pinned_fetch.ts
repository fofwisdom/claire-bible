// The POST of a delivery of the knowledge federation with a pinned address (KNOWLEDGE_FEDERATION.md Section 14.5, PRIVATE_NETWORK_FEDERATION_DESIGN.md Section 7.3).
//
// This module resolves the host once, evaluates every resolved IP through private_network.ts (permitting RFC 1918, CGNAT, and IPv6 ULA only for allowlisted FQDNs while always blocking loopback and IMDS), connects to the first address (Deno.connect), starts TLS with the URL hostname (Deno.startTls), and sends one HTTP/1.1 request with "Connection: close".

import { lookup as dnsLookup } from "node:dns/promises";
import { isIP } from "node:net";
import type { PrivateBlockedContext } from "./internal_api.ts";
import { evaluateHostAddresses, isAlwaysBlockedAddress, normalizeAllowlistHost, type PrivateNetworkPolicy } from "./private_network.ts";

// A connection: Deno.Conn and Deno.TlsConn have these functions.
export interface ByteConn {
  read(buffer: Uint8Array): Promise<number | null>;
  write(data: Uint8Array): Promise<number>;
  close(): void;
}

export interface PinnedTransport {
  // True when the process has the permission net without a host list (the sidecar in production: FEDERATION.md Section 9.3). Without it the name cannot be resolved, and fetch can connect only to the hosts of the permission; then the request uses the global fetch, as openPublicFetch of Fedify does.
  canResolve(): boolean;
  // All addresses of a name (node:dns lookup with all: true, as the check of Fedify).
  lookup(hostname: string): Promise<readonly { address: string; family: number }[]>;
  connect(address: string, port: number): Promise<ByteConn>;
  startTls(conn: ByteConn, hostname: string): Promise<ByteConn>;
}

// An address of the request is not permitted: the delivery is refused (inbox_private_address), as the check before it.
export class PrivateAddressError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "PrivateAddressError";
  }
}

// The largest status line and header block that the function reads before the status of the answer.
const MAX_HEAD_BYTES = 16 * 1024;

export const denoTransport: PinnedTransport = {
  canResolve: () => Deno.permissions.querySync({ name: "net" }).state === "granted",
  lookup: (hostname) => dnsLookup(hostname, { all: true, verbatim: true }),
  connect: (address, port) => Deno.connect({ hostname: address, port }),
  startTls: (conn, hostname) => Deno.startTls(conn as Deno.TcpConn, { hostname }),
};

const EMPTY_POLICY: PrivateNetworkPolicy = { allowAllPrivate: false, allowlist: [] };

// Resolves `hostname` and checks every IP against the 3-way classifier and private allowlist. Throws PrivateAddressError on strictly_prohibited, unallowed permitted_private, or empty DNS results.
export async function allowedAddresses(
  transport: PinnedTransport,
  hostname: string,
  policy: PrivateNetworkPolicy = EMPTY_POLICY,
  onBlockedSubdomain?: (host: string, parentHost: string, context: PrivateBlockedContext) => void,
): Promise<string[]> {
  const literal = hostname.startsWith("[") && hostname.endsWith("]") ? hostname.slice(1, -1) : hostname;
  if (policy.allowAllPrivate) {
    const literalFamily = isIP(literal);
    const found = literalFamily !== 0 ? [{ address: literal, family: literalFamily }] : await transport.lookup(literal);
    const addresses = found.filter((entry) => isIP(entry.address) !== 0).map((entry) => entry.address);
    if (addresses.length === 0) throw new PrivateAddressError(`${literal} has no address`);
    // The development switch permits private and loopback addresses, but link-local and the metadata addresses stay blocked.
    const blocked = addresses.find((address) => isAlwaysBlockedAddress(address));
    if (blocked !== undefined) throw new PrivateAddressError(`the address ${blocked} of ${literal} is not permitted`);
    return addresses;
  }
  const verdict = await evaluateHostAddresses(literal, policy.allowlist, { resolve: (host) => transport.lookup(host) });
  if (verdict.ok) return verdict.addresses;
  if (verdict.reason === "blocked_private_host" && verdict.blockedParent !== null) {
    const normalized = normalizeAllowlistHost(literal);
    if (normalized !== null) onBlockedSubdomain?.(normalized, verdict.blockedParent.host, "delivery");
  }
  if (verdict.reason === "dns_failure") throw new PrivateAddressError(`${literal} has no address`);
  throw new PrivateAddressError(`the address ${verdict.address ?? "unknown"} of ${literal} is not permitted`);
}

async function writeAll(conn: ByteConn, data: Uint8Array): Promise<void> {
  let offset = 0;
  while (offset < data.length) offset += await conn.write(data.subarray(offset));
}

// The status of the final answer: a 1xx answer (for example 103) comes before it and is skipped.
async function readStatus(conn: ByteConn): Promise<number> {
  const decoder = new TextDecoder();
  let text = "";
  const buffer = new Uint8Array(4096);
  while (text.length <= MAX_HEAD_BYTES) {
    const end = text.indexOf("\r\n\r\n");
    if (end !== -1) {
      const match = /^HTTP\/1\.[01] (\d{3})[ \r]/.exec(text);
      if (match === null) throw new TypeError("the answer has no HTTP/1.1 status line");
      const status = Number(match[1]);
      if (status >= 200) return status;
      text = text.slice(end + 4);
      continue;
    }
    const count = await conn.read(buffer);
    if (count === null) throw new TypeError("the connection closed before the status of the answer");
    text += decoder.decode(buffer.subarray(0, count), { stream: true });
  }
  throw new TypeError("the head of the answer is too large");
}

// A fetch for the POST of a delivery that connects only to an address that it checked. The result is a Response with the status of the answer and no body. Throws PrivateAddressError for a disallowed address; each other failure is an error of the request (the caller tries again later). The signal closes the connection.
export function pinnedFetch(
  transport: PinnedTransport = denoTransport,
  policyProvider?: () => Promise<PrivateNetworkPolicy> | PrivateNetworkPolicy,
  onBlockedSubdomain?: (host: string, parentHost: string, context: PrivateBlockedContext) => void,
): typeof fetch {
  return (async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
    const request = new Request(input, init);
    if (!transport.canResolve()) return await globalThis.fetch(request, init);
    const signal = init?.signal ?? request.signal;
    signal?.throwIfAborted();
    const url = new URL(request.url);
    if (url.protocol !== "https:" && url.protocol !== "http:") throw new TypeError(`the scheme ${url.protocol} is not supported`);
    const policy = policyProvider !== undefined ? await policyProvider() : EMPTY_POLICY;
    const addresses = await allowedAddresses(transport, url.hostname, policy, onBlockedSubdomain);
    const body = new Uint8Array(await request.arrayBuffer());
    const port = url.port !== "" ? Number(url.port) : url.protocol === "https:" ? 443 : 80;
    let conn: ByteConn | null = null;
    const abort = () => conn?.close();
    signal?.addEventListener("abort", abort, { once: true });
    try {
      conn = await transport.connect(addresses[0], port);
      signal?.throwIfAborted();
      if (url.protocol === "https:") conn = await transport.startTls(conn, url.hostname);
      signal?.throwIfAborted();
      // The Host header is the one that the HTTP Signature covers: the host of the URL.
      const lines = [`${request.method} ${url.pathname}${url.search} HTTP/1.1`, `Host: ${request.headers.get("host") ?? url.host}`];
      for (const [name, value] of request.headers) {
        if (!["host", "content-length", "connection", "transfer-encoding"].includes(name)) lines.push(`${name}: ${value}`);
      }
      lines.push(`Content-Length: ${body.length}`, "Connection: close", "", "");
      await writeAll(conn, new TextEncoder().encode(lines.join("\r\n")));
      await writeAll(conn, body);
      return new Response(null, { status: await readStatus(conn) });
    } catch (error) {
      signal?.throwIfAborted();
      throw error;
    } finally {
      signal?.removeEventListener("abort", abort);
      try {
        conn?.close();
      } catch {
        // The connection is closed already (the signal closed it).
      }
    }
  }) as typeof fetch;
}

// Unit tests for the Private Network Federation Allowlist in the sidecar (docs/design/PRIVATE_NETWORK_FEDERATION_DESIGN.md Sections 3, 5, and 7).

import assert from "node:assert/strict";
import { MemoryKvStore, type MessageQueue } from "@fedify/fedify";
import { UrlError } from "@fedify/vocab-runtime";
import { discoverHosts, parseDiscoverTarget } from "../src/discover.ts";
import { InternalApi, type PrivateAllowlistRule, type PrivateBlockedContext, SIGNATURE_HEADER, signRequest, TIMESTAMP_HEADER } from "../src/internal_api.ts";
import { createKeyAddressCheck, KeyAddressNotice } from "../src/key_address.ts";
import { privateNetworkAddressCheck } from "../src/knowledge.ts";
import { type ByteConn, pinnedFetch, type PinnedTransport, PrivateAddressError } from "../src/pinned_fetch.ts";
import { classifyIpAddress, evaluateHostAddresses, findBlockedParent, hostMatchesAllowlist, normalizeAllowlistHost, PrivateBlockedCollector, ssrfGuardFetch, validateAllowlistHost } from "../src/private_network.ts";
import { Sidecar } from "../src/sidecar.ts";
import { fakeClaire, KEY, NOW } from "./fixtures.ts";

const PREFIX = "/internal/federation/v1";

function rulesResponse(privateAllowlist: PrivateAllowlistRule[]) {
  return { status: 200, response: { suspended: ["blocked.example"], unavailable: [], reject_media: [], purged: [], private_allowlist: privateAllowlist } };
}

class FakeConn implements ByteConn {
  written: Uint8Array[] = [];
  closed = false;
  #parts: Uint8Array[];

  constructor(answer: string[]) {
    this.#parts = answer.map((part) => new TextEncoder().encode(part));
  }

  read(buffer: Uint8Array): Promise<number | null> {
    const part = this.#parts.shift();
    if (part === undefined) return Promise.resolve(null);
    buffer.set(part);
    return Promise.resolve(part.length);
  }

  write(data: Uint8Array): Promise<number> {
    this.written.push(data.slice());
    return Promise.resolve(data.length);
  }

  close(): void {
    this.closed = true;
  }
}

Deno.test("classifyIpAddress implements the 3-way IP table including IPv4-mapped IPv6 and zone IDs", () => {
  // Permitted private IPv4 and IPv6 ULA ranges.
  for (const ip of ["10.0.0.1", "10.255.255.254", "172.16.0.1", "172.31.255.254", "192.168.0.1", "192.168.255.254", "100.64.0.1", "100.127.255.254", "fc00::1", "fd12:3456:789a::1", "::ffff:10.0.0.5", "::ffff:172.16.1.2", "::ffff:192.168.1.9", "::ffff:100.64.0.9"]) {
    assert.equal(classifyIpAddress(ip), "permitted_private", ip);
  }
  // Strictly prohibited IPv4, IPv6, IPv4-mapped IPv6, and zone IDs.
  for (const ip of [
    "127.0.0.1",
    "127.255.255.254",
    "169.254.169.254",
    "169.254.0.1",
    "0.0.0.0",
    "0.1.2.3",
    "224.0.0.1",
    "239.255.255.255",
    "240.0.0.1",
    "255.255.255.255",
    "192.0.0.1",
    "192.0.2.1",
    "198.51.100.1",
    "203.0.113.1",
    "198.18.0.1",
    "198.19.255.255",
    "::1",
    "::",
    "fe80::1",
    "fe80::1%eth0",
    "ff02::1",
    "100::1",
    "2001:db8::1",
    "2001:2::1",
    "fec0::1",
    "::10.0.0.1",
    "64:ff9b::10.0.0.1",
    "64:ff9b:1::1",
    "2002:c000:0201::1",
    "2001::1",
    "::ffff:127.0.0.1",
    "::ffff:169.254.169.254",
    "::ffff:0.0.0.0",
    "::ffff:224.0.0.1",
    "not-an-ip",
  ]) {
    assert.equal(classifyIpAddress(ip), "strictly_prohibited", ip);
  }
  // Globally routable public IPv4 and IPv6 addresses.
  for (const ip of ["93.184.216.34", "1.1.1.1", "8.8.8.8", "172.15.255.255", "172.32.0.1", "100.63.255.255", "100.128.0.1", "::ffff:93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946"]) {
    assert.equal(classifyIpAddress(ip), "public", ip);
  }
});

Deno.test("FQDN normalization, allowlist matching, and findBlockedParent enforce exact and subdomain rules", () => {
  assert.equal(normalizeAllowlistHost("  AP.Internal.Example. "), "ap.internal.example");
  assert.equal(normalizeAllowlistHost("bücher.internal"), "xn--bcher-kva.internal");
  assert.deepEqual(validateAllowlistHost("10.0.0.1"), { ok: false, error: "ip_literal_not_allowed" });
  assert.deepEqual(validateAllowlistHost("::1"), { ok: false, error: "ip_literal_not_allowed" });
  assert.deepEqual(validateAllowlistHost("[fc00::1]"), { ok: false, error: "ip_literal_not_allowed" });
  assert.deepEqual(validateAllowlistHost("2130706433"), { ok: false, error: "ip_literal_not_allowed" });
  assert.deepEqual(validateAllowlistHost("foo.123"), { ok: false, error: "ip_literal_not_allowed" });
  for (const bad of ["", "localhost", "sub.localhost", "singlelabel", "*.ap.internal.example", "https://ap.internal.example", "ap.internal.example:8443", "ap.internal.example/path", "user@ap.internal.example", "ap.internal.example..", "-bad.example", "bad-.example", "has space.example", "bad\u0000.example"]) {
    assert.deepEqual(validateAllowlistHost(bad), { ok: false, error: "invalid_host" }, bad);
  }

  const rules: PrivateAllowlistRule[] = [
    { host: "corp.local", include_subdomains: false },
    { host: "ap.corp.local", include_subdomains: false },
    { host: "fedi.vpn.local", include_subdomains: true },
  ];
  assert.equal(hostMatchesAllowlist("ap.corp.local", rules), true);
  assert.equal(hostMatchesAllowlist("media.ap.corp.local", rules), false);
  assert.equal(hostMatchesAllowlist("fedi.vpn.local", rules), true);
  assert.equal(hostMatchesAllowlist("media.fedi.vpn.local", rules), true);
  assert.equal(hostMatchesAllowlist("10.0.0.1", rules), false);

  // Most specific include_subdomains=false parent wins.
  assert.deepEqual(findBlockedParent("media.ap.corp.local", rules), { host: "ap.corp.local", include_subdomains: false });
  assert.deepEqual(findBlockedParent("other.corp.local", rules), { host: "corp.local", include_subdomains: false });
  // Already allowed hosts and unrelated hosts return null.
  assert.equal(findBlockedParent("ap.corp.local", rules), null);
  assert.equal(findBlockedParent("media.fedi.vpn.local", rules), null);
  assert.equal(findBlockedParent("other.example", rules), null);
});

Deno.test("evaluateHostAddresses fails closed on mixed DNS records and prohibited IPs", async () => {
  const allowlist: PrivateAllowlistRule[] = [{ host: "ap.internal.example", include_subdomains: false }];
  // Mixed public + IMDS must be denied even for allowlisted FQDN.
  const mixedImds = await evaluateHostAddresses("ap.internal.example", allowlist, {
    resolve: () => Promise.resolve([{ address: "93.184.216.34", family: 4 }, { address: "169.254.169.254", family: 4 }]),
  });
  assert.equal(mixedImds.ok, false);
  if (!mixedImds.ok) {
    assert.equal(mixedImds.reason, "prohibited_ip");
    assert.equal(mixedImds.blockedParent, null);
  }
  // Mixed public + private allowed for allowlisted FQDN, blocked for non-allowlisted FQDN.
  const mixedAllowed = await evaluateHostAddresses("ap.internal.example", allowlist, {
    resolve: () => Promise.resolve([{ address: "93.184.216.34", family: 4 }, { address: "10.0.0.5", family: 4 }]),
  });
  assert.equal(mixedAllowed.ok, true);

  const mixedBlocked = await evaluateHostAddresses("media.ap.internal.example", allowlist, {
    resolve: () => Promise.resolve([{ address: "93.184.216.34", family: 4 }, { address: "10.0.0.5", family: 4 }]),
  });
  assert.equal(mixedBlocked.ok, false);
  if (!mixedBlocked.ok) {
    assert.equal(mixedBlocked.reason, "blocked_private_host");
    assert.deepEqual(mixedBlocked.blockedParent, { host: "ap.internal.example", include_subdomains: false });
  }
});

Deno.test("ssrfGuardFetch enforces allowlist, blocks loopback/IMDS and bad redirects, and records blocked subdomains", async () => {
  const allowlist: PrivateAllowlistRule[] = [{ host: "ap.internal.example", include_subdomains: false }];
  const dnsMap: Record<string, { address: string; family: number }[]> = {
    "ap.internal.example": [{ address: "10.0.1.5", family: 4 }],
    "media.ap.internal.example": [{ address: "10.0.1.6", family: 4 }],
    "evil-loopback.internal.example": [{ address: "127.0.0.1", family: 4 }],
    "imds.ap.internal.example": [{ address: "169.254.169.254", family: 4 }],
    "public.example": [{ address: "93.184.216.34", family: 4 }],
  };
  const blocked: { host: string; parentHost: string; context: PrivateBlockedContext }[] = [];
  const warnings: string[] = [];
  const fetched: string[] = [];
  let now = 1_800_000_000;

  const innerFetch = ((input: RequestInfo | URL) => {
    const url = input instanceof Request ? input.url : String(input);
    fetched.push(url);
    if (url === "https://ap.internal.example/redir-private") {
      return Promise.resolve(new Response(null, { status: 302, headers: { location: "https://media.ap.internal.example/secret.png" } }));
    }
    if (url === "https://ap.internal.example/redir-imds") {
      return Promise.resolve(new Response(null, { status: 302, headers: { location: "http://169.254.169.254/latest/meta-data/" } }));
    }
    return Promise.resolve(new Response("ok", { status: 200 }));
  }) as typeof fetch;

  const guarded = ssrfGuardFetch(innerFetch, {
    policy: () => ({ allowAllPrivate: false, allowlist }),
    resolve: (hostname) => {
      const records = dnsMap[hostname];
      return records ? Promise.resolve(records) : Promise.reject(new Error("ENOTFOUND"));
    },
    now: () => now,
    onBlockedSubdomain: (host, parentHost, context) => blocked.push({ host, parentHost, context }),
    onWarn: (message) => warnings.push(message),
  });

  // Allowlisted private host succeeds.
  assert.equal((await guarded("https://ap.internal.example/actor")).status, 200);
  // Public host succeeds.
  assert.equal((await guarded("https://public.example/actor")).status, 200);
  // Unallowed subdomain resolving to private IP throws UrlError and records blocked subdomain + rate-limited warning.
  await assert.rejects(() => guarded("https://media.ap.internal.example/avatar.png"), (err: unknown) => err instanceof UrlError && err.reason === "disallowed");
  await assert.rejects(() => guarded("https://media.ap.internal.example/.well-known/webfinger?resource=acct:a@b"), (err: unknown) => err instanceof UrlError && err.reason === "disallowed");
  assert.equal(blocked.length, 2);
  assert.deepEqual(blocked[0], { host: "media.ap.internal.example", parentHost: "ap.internal.example", context: "fetch" });
  assert.deepEqual(blocked[1], { host: "media.ap.internal.example", parentHost: "ap.internal.example", context: "webfinger" });
  assert.equal(warnings.length, 1);
  now += 3600;
  await assert.rejects(() => guarded("https://media.ap.internal.example/inbox", { method: "POST" }), UrlError);
  assert.equal(blocked[2].context, "delivery");
  assert.equal(warnings.length, 2);

  // Redirect from allowlisted host to unallowed private host is blocked on the redirect hop.
  await assert.rejects(() => guarded("https://ap.internal.example/redir-private"), (err: unknown) => err instanceof UrlError && err.reason === "disallowed");
  assert.ok(!fetched.includes("https://media.ap.internal.example/secret.png"));
  // Redirect from allowlisted host to IMDS is blocked on the redirect hop and never triggers blocked-subdomain notice.
  const blockedBeforeImds = blocked.length;
  await assert.rejects(() => guarded("https://ap.internal.example/redir-imds"), (err: unknown) => err instanceof UrlError && err.reason === "disallowed");
  assert.ok(!fetched.includes("http://169.254.169.254/latest/meta-data/"));
  assert.equal(blocked.length, blockedBeforeImds);

  // Loopback and IMDS are ALWAYS blocked even if the FQDN itself is in the allowlist.
  const guardedLoopback = ssrfGuardFetch(innerFetch, {
    policy: () => ({ allowAllPrivate: false, allowlist: [{ host: "evil-loopback.internal.example", include_subdomains: false }, { host: "imds.ap.internal.example", include_subdomains: false }] }),
    resolve: (hostname) => Promise.resolve(dnsMap[hostname] ?? []),
    onBlockedSubdomain: (host, parentHost, context) => blocked.push({ host, parentHost, context }),
  });
  await assert.rejects(() => guardedLoopback("https://evil-loopback.internal.example/x"), (err: unknown) => err instanceof UrlError && err.reason === "disallowed");
  await assert.rejects(() => guardedLoopback("https://imds.ap.internal.example/x"), (err: unknown) => err instanceof UrlError && err.reason === "disallowed");
  assert.equal(blocked.length, blockedBeforeImds);
});

Deno.test("pinnedFetch and privateNetworkAddressCheck allow allowlisted private FQDNs while blocking loopback, IMDS, and unallowed private hosts", async () => {
  const allowlist: PrivateAllowlistRule[] = [{ host: "kb.internal.example", include_subdomains: false }];
  const blocked: { host: string; parentHost: string; context: PrivateBlockedContext }[] = [];

  const makeTransport = (addresses: { address: string; family: number }[]) => {
    const calls: string[] = [];
    const tcp = new FakeConn(["HTTP/1.1 202 Accepted\r\nContent-Length: 0\r\n\r\n"]);
    const tls = new FakeConn(["HTTP/1.1 202 Accepted\r\nContent-Length: 0\r\n\r\n"]);
    const transport: PinnedTransport = {
      canResolve: () => true,
      lookup: (hostname) => {
        calls.push(`lookup ${hostname}`);
        return Promise.resolve(addresses);
      },
      connect: (address, port) => {
        calls.push(`connect ${address}:${port}`);
        return Promise.resolve(tcp);
      },
      startTls: (_conn, hostname) => {
        calls.push(`tls ${hostname}`);
        return Promise.resolve(tls);
      },
    };
    return { transport, calls };
  };

  // Allowlisted private FQDN succeeds with TCP + TLS SNI pinning.
  const allowed = makeTransport([{ address: "10.20.30.40", family: 4 }]);
  const fetcher = pinnedFetch(allowed.transport, () => ({ allowAllPrivate: false, allowlist }), (h, p, c) => blocked.push({ host: h, parentHost: p, context: c }));
  assert.equal((await fetcher(new Request("https://kb.internal.example/ap/inbox", { method: "POST", body: "{}" }))).status, 202);
  assert.deepEqual(allowed.calls, ["lookup kb.internal.example", "connect 10.20.30.40:443", "tls kb.internal.example"]);

  // Unallowed subdomain resolving to private IP throws PrivateAddressError and records blocked subdomain with context="delivery".
  const sub = makeTransport([{ address: "10.20.30.41", family: 4 }]);
  const subFetcher = pinnedFetch(sub.transport, () => ({ allowAllPrivate: false, allowlist }), (h, p, c) => blocked.push({ host: h, parentHost: p, context: c }));
  await assert.rejects(() => subFetcher(new Request("https://sub.kb.internal.example/ap/inbox", { method: "POST", body: "{}" })), PrivateAddressError);
  assert.deepEqual(blocked, [{ host: "sub.kb.internal.example", parentHost: "kb.internal.example", context: "delivery" }]);

  // Loopback and IMDS fail even for allowlisted FQDN and never record blocked subdomain.
  for (const addr of ["127.0.0.1", "169.254.169.254", "::ffff:127.0.0.1"]) {
    const prohib = makeTransport([{ address: addr, family: addr.includes(":") ? 6 : 4 }]);
    const prohibFetcher = pinnedFetch(prohib.transport, () => ({ allowAllPrivate: false, allowlist }), (h, p, c) => blocked.push({ host: h, parentHost: p, context: c }));
    await assert.rejects(() => prohibFetcher(new Request("https://kb.internal.example/ap/inbox", { method: "POST", body: "{}" })), PrivateAddressError);
  }
  assert.equal(blocked.length, 1);

  // privateNetworkAddressCheck aligns with pinnedFetch.
  const check = privateNetworkAddressCheck(() => ({ allowAllPrivate: false, allowlist }), {
    resolve: (host) => Promise.resolve(host === "kb.internal.example" ? [{ address: "10.20.30.40", family: 4 }] : [{ address: "10.20.30.41", family: 4 }]),
    onBlockedSubdomain: (h, p, c) => blocked.push({ host: h, parentHost: p, context: c }),
  });
  await check(new URL("https://kb.internal.example/ap/inbox"));
  await assert.rejects(() => check(new URL("https://sub.kb.internal.example/ap/inbox")), UrlError);
  assert.equal(blocked.length, 2);
});

Deno.test("KeyAddressNotice handles allowlisted hosts, blocked subdomains, and prohibited addresses accurately", async () => {
  const allowlist: PrivateAllowlistRule[] = [{ host: "ap.internal.example", include_subdomains: false }];
  const blocked: { host: string; parentHost: string; context: PrivateBlockedContext }[] = [];
  const dnsMap: Record<string, { address: string; family: number }[]> = {
    "ap.internal.example": [{ address: "10.0.1.5", family: 4 }],
    "keys.ap.internal.example": [{ address: "10.0.1.9", family: 4 }],
    "loop.ap.internal.example": [{ address: "127.0.0.1", family: 4 }],
  };
  const notice = new KeyAddressNotice(
    () => NOW,
    createKeyAddressCheck(() => ({ allowAllPrivate: false, allowlist }), {
      resolve: (host) => Promise.resolve(dnsMap[host] ?? []),
      onBlockedSubdomain: (h, p, c) => blocked.push({ host: h, parentHost: p, context: c }),
    }),
  );
  const sig = (host: string) => new Headers({ signature: `keyId="https://${host}/users/alice#main-key",algorithm="rsa-sha256",headers="host date",signature="x"` });

  // Allowlisted host produces no false warning.
  assert.equal(await notice.notice(sig("ap.internal.example")), null);
  // Blocked subdomain produces actionable warning and records context="key_fetch".
  const subWarning = await notice.notice(sig("keys.ap.internal.example"));
  assert.match(subWarning ?? "", /add keys\.ap\.internal\.example or enable include_subdomains on ap\.internal\.example/);
  assert.deepEqual(blocked, [{ host: "keys.ap.internal.example", parentHost: "ap.internal.example", context: "key_fetch" }]);
  // Loopback key host logs prohibited-address warning and NEVER records blocked subdomain.
  const loopWarning = await notice.notice(sig("loop.ap.internal.example"));
  assert.match(loopWarning ?? "", /loopback, link-local, and metadata addresses are never allowed/);
  assert.equal(blocked.length, 1);
});

Deno.test("discoverHosts runs host_meta -> webfinger -> nodeinfo -> actor with 401 signed retry, scope checks, and caps", async () => {
  // Target parsing checks.
  const own = { canonicalOrigin: "https://claire.example.com", handleHost: "claire.example.com" };
  assert.deepEqual(parseDiscoverTarget("ap.internal.example", own), { ok: true, value: { displayTarget: "ap.internal.example", seedHost: "ap.internal.example", acctResource: null } });
  assert.deepEqual(parseDiscoverTarget("@alice@AP.internal.example.", own), { ok: true, value: { displayTarget: "alice@ap.internal.example", seedHost: "ap.internal.example", acctResource: "acct:alice@ap.internal.example" } });
  assert.deepEqual(parseDiscoverTarget("acct:alice@ap.internal.example", own), { ok: true, value: { displayTarget: "alice@ap.internal.example", seedHost: "ap.internal.example", acctResource: "acct:alice@ap.internal.example" } });
  assert.deepEqual(parseDiscoverTarget("10.0.0.1", own), { ok: false, error: "ip_literal_not_allowed" });
  assert.deepEqual(parseDiscoverTarget("claire.example.com", own), { ok: false, error: "own_host_not_allowed" });
  assert.deepEqual(parseDiscoverTarget("localhost", own), { ok: false, error: "invalid_target" });

  // Full 4-step pipeline with 401 signed retry and out-of-scope private candidate NOT fetched.
  const fetchedUrls: string[] = [];
  let actorAttempts = 0;
  const dnsMap: Record<string, { address: string; family: number }[]> = {
    "ap.internal.example": [{ address: "10.0.1.5", family: 4 }],
    "wf.ap.internal.example": [{ address: "10.0.1.6", family: 4 }],
    "media.ap.internal.example": [{ address: "10.0.1.7", family: 4 }],
    "thirdparty.corp.local": [{ address: "10.0.2.8", family: 4 }],
    "cdn.public.example": [{ address: "93.184.216.34", family: 4 }],
    "imds.ap.internal.example": [{ address: "169.254.169.254", family: 4 }],
  };

  const mockFetch = ((input: RequestInfo | URL) => {
    const req = input instanceof Request ? input : new Request(input);
    fetchedUrls.push(req.url);
    if (req.url === "https://ap.internal.example/.well-known/host-meta") {
      return Promise.resolve(new Response('<?xml version="1.0"?><XRD><Link rel="lrdd" template="https://wf.ap.internal.example/.well-known/webfinger?resource={uri}"/></XRD>', { status: 200 }));
    }
    if (req.url === "https://wf.ap.internal.example/.well-known/webfinger?resource=acct%3Aalice%40ap.internal.example") {
      return Promise.resolve(
        Response.json({
          subject: "acct:alice@ap.internal.example",
          links: [
            { rel: "self", type: "application/activity+json", href: "https://ap.internal.example/users/alice" },
            { rel: "http://webfinger.net/rel/profile-page", href: "https://thirdparty.corp.local/@alice" },
          ],
        }),
      );
    }
    if (req.url === "https://ap.internal.example/.well-known/nodeinfo") {
      return Promise.resolve(Response.json({ links: [{ rel: "http://nodeinfo.diaspora.software/ns/schema/2.1", href: "https://ap.internal.example/nodeinfo/2.1" }] }));
    }
    if (req.url === "https://ap.internal.example/nodeinfo/2.1") {
      return Promise.resolve(Response.json({ version: "2.1", software: { name: "mastodon", version: "4.3.0" } }));
    }
    if (req.url === "https://ap.internal.example/users/alice") {
      actorAttempts += 1;
      if (!req.headers.has("signature")) {
        return Promise.resolve(new Response("Unauthorized", { status: 401 }));
      }
      return Promise.resolve(
        Response.json({
          id: "https://ap.internal.example/users/alice",
          inbox: "https://ap.internal.example/users/alice/inbox",
          endpoints: { sharedInbox: "https://ap.internal.example/inbox" },
          icon: { type: "Image", url: "https://media.ap.internal.example/avatar.png" },
          image: { type: "Image", url: "https://cdn.public.example/banner.png" },
          publicKey: { id: "https://imds.ap.internal.example/users/alice#main-key" },
        }),
      );
    }
    return Promise.resolve(new Response("Not Found", { status: 404 }));
  }) as typeof fetch;

  const parsed = parseDiscoverTarget("@alice@ap.internal.example", own);
  assert.equal(parsed.ok, true);
  if (!parsed.ok) return;

  const result = await discoverHosts(parsed.value, {
    allowlist: [],
    fetch: mockFetch,
    resolve: (host) => {
      const records = dnsMap[host];
      return records ? Promise.resolve(records) : Promise.reject(new Error("ENOTFOUND"));
    },
    signRequest: (req) => {
      const headers = new Headers(req.headers);
      headers.set("signature", 'keyId="https://claire.example.com/ap/actors/server#main-key"');
      return Promise.resolve(new Request(req, { headers }));
    },
  });

  assert.equal(actorAttempts, 2);
  assert.deepEqual(result.software, { name: "mastodon", version: "4.3.0" });
  assert.deepEqual(result.steps.map((s) => `${s.step}:${s.status}`), ["host_meta:ok", "webfinger:ok", "nodeinfo:ok", "actor:ok"]);
  // Out-of-scope private host was NEVER fetched over HTTP, only classified via DNS.
  assert.ok(!fetchedUrls.some((url) => url.includes("thirdparty.corp.local")));
  assert.ok(!fetchedUrls.some((url) => url.includes("imds.ap.internal.example")));
  const byHost = new Map(result.candidates.map((c) => [c.host, c]));
  assert.equal(byHost.get("ap.internal.example")?.ip_class, "private");
  assert.equal(byHost.get("wf.ap.internal.example")?.ip_class, "private");
  assert.equal(byHost.get("media.ap.internal.example")?.ip_class, "private");
  assert.deepEqual(byHost.get("media.ap.internal.example")?.sources, ["actor.icon"]);
  assert.equal(byHost.get("thirdparty.corp.local")?.ip_class, "private");
  assert.equal(byHost.get("cdn.public.example")?.ip_class, "public");
  assert.equal(byHost.get("imds.ap.internal.example")?.ip_class, "prohibited");

  // Caps: body size > maxBodyBytes and redirect to out-of-scope private host are refused.
  const capFetch = ((input: RequestInfo | URL) => {
    const req = input instanceof Request ? input : new Request(input);
    if (req.url.endsWith("/.well-known/host-meta")) {
      return Promise.resolve(new Response("x".repeat(300_000), { status: 200 }));
    }
    if (req.url.endsWith("/.well-known/nodeinfo")) {
      return Promise.resolve(new Response(null, { status: 302, headers: { location: "https://thirdparty.corp.local/.well-known/nodeinfo" } }));
    }
    return Promise.resolve(new Response("Not Found", { status: 404 }));
  }) as typeof fetch;
  const bareParsed = parseDiscoverTarget("ap.internal.example", own);
  assert.equal(bareParsed.ok, true);
  if (!bareParsed.ok) return;
  const capResult = await discoverHosts(bareParsed.value, {
    allowlist: [],
    fetch: capFetch,
    resolve: (host) => Promise.resolve(dnsMap[host] ?? []),
  });
  assert.deepEqual(capResult.steps.map((s) => `${s.step}:${s.status}`), ["host_meta:error", "webfinger:skipped", "nodeinfo:blocked", "actor:skipped"]);
});

Deno.test("Sidecar #federationFor interlock, /internal/discover-hosts auth, and blocked-subdomain reporting", async () => {
  const fake = fakeClaire();
  const api = new InternalApi({ key: KEY, transport: fake.transport, now: () => fake.now });

  // 1. Interlock: ssrfGuardInstalled=false keeps allowPrivateEnabled false even with non-empty private_allowlist.
  fake.config = { server_rules_etag: '"with-private"' };
  fake.overrides.set(`GET ${PREFIX}/server-rules`, rulesResponse([{ host: "ap.internal.example", include_subdomains: false }]));
  const unguarded = new Sidecar({ api, kv: new MemoryKvStore(), serviceKey: KEY, ssrfGuardInstalled: false, now: () => fake.now });
  await unguarded.createContext();
  assert.equal(unguarded.allowPrivateEnabled, false);
  unguarded.close();

  // 2. ssrfGuardInstalled=true enables allowPrivate ONLY when allowlist is non-empty and does NOT rebuild when hosts change while non-empty.
  let queueStarts = 0;
  const dummyQueue: MessageQueue = {
    enqueue: () => Promise.resolve(),
    enqueueMany: () => Promise.resolve(),
    listen: (_handler, options) => {
      queueStarts += 1;
      return new Promise<void>((resolve) => {
        if (options?.signal?.aborted) return resolve();
        options?.signal?.addEventListener("abort", () => resolve(), { once: true });
      });
    },
  };
  fake.config = { server_rules_etag: '"empty"' };
  fake.overrides.set(`GET ${PREFIX}/server-rules`, rulesResponse([]));
  const guarded = new Sidecar({
    api,
    kv: new MemoryKvStore(),
    queue: dummyQueue,
    serviceKey: KEY,
    ssrfGuardInstalled: true,
    now: () => fake.now,
    discoveryFetch: (() => Promise.resolve(new Response("Not Found", { status: 404 }))) as typeof fetch,
    discoveryResolve: () => Promise.resolve([{ address: "10.0.1.5", family: 4 }]),
  });

  await guarded.createContext();
  assert.equal(guarded.allowPrivateEnabled, false);
  assert.equal(queueStarts, 1);

  // Add first host -> flips allowPrivate false -> true (rebuilds Federation once).
  fake.config = { server_rules_etag: '"one-host"' };
  fake.overrides.set(`GET ${PREFIX}/server-rules`, rulesResponse([{ host: "ap.internal.example", include_subdomains: false }]));
  fake.now += 10;
  await guarded.createContext();
  assert.equal(guarded.allowPrivateEnabled, true);
  assert.equal(queueStarts, 2);

  // Add second host while non-empty -> updates #rules in place without rebuilding Federation.
  fake.config = { server_rules_etag: '"two-hosts"' };
  fake.overrides.set(`GET ${PREFIX}/server-rules`, rulesResponse([{ host: "ap.internal.example", include_subdomains: false }, { host: "media.ap.internal.example", include_subdomains: false }]));
  fake.now += 10;
  await guarded.createContext();
  assert.equal(guarded.allowPrivateEnabled, true);
  assert.equal(queueStarts, 2);
  assert.equal((await guarded.privateNetworkPolicy()).allowlist.length, 2);

  // 3. GET /internal/discover-hosts verifies method, HMAC signature, and target validation.
  assert.equal((await guarded.handle(new Request("http://127.0.0.1:8790/internal/discover-hosts?target=ap.internal.example", { method: "POST" }))).status, 405);
  assert.equal((await guarded.handle(new Request("http://127.0.0.1:8790/internal/discover-hosts?target=ap.internal.example"))).status, 401);

  const signedGet = async (targetQuery: string) => {
    const path = `/internal/discover-hosts?target=${encodeURIComponent(targetQuery)}`;
    const ts = String(Math.floor(fake.now));
    const sig = await signRequest(KEY, "GET", path, ts, new Uint8Array(0));
    return await guarded.handle(new Request(`http://127.0.0.1:8790${path}`, { headers: { [TIMESTAMP_HEADER]: ts, [SIGNATURE_HEADER]: sig } }));
  };
  assert.equal((await signedGet("claire.example.com")).status, 400);
  const okResp = await signedGet("ap.internal.example");
  assert.equal(okResp.status, 200);
  const okBody = await okResp.json() as { seed_host: string; candidates: { host: string; ip_class: string }[] };
  assert.equal(okBody.seed_host, "ap.internal.example");
  assert.equal(okBody.candidates[0].ip_class, "private");

  // 4. PrivateBlockedCollector reports via runServerReports() and cancels debounce timer in close().
  fake.overrides.set(`POST ${PREFIX}/private-blocked`, { status: 200, response: { stored: 1, skipped: 0 } });
  guarded.recordBlockedSubdomain("sub.ap.internal.example", "ap.internal.example", "fetch");
  guarded.recordBlockedSubdomain("sub.ap.internal.example", "ap.internal.example", "fetch");
  await guarded.runServerReports();
  const reports = fake.serverReports.filter((r) => r.path === "/private-blocked");
  assert.equal(reports.length, 1);
  assert.deepEqual(reports[0].body, {
    events: [{ host: "sub.ap.internal.example", parent_host: "ap.internal.example", context: "fetch", count: 2, last_at: fake.now }],
  });

  // Schedule another debounced flush and close immediately to confirm no timer leak.
  guarded.recordBlockedSubdomain("other.ap.internal.example", "ap.internal.example", "delivery");
  guarded.close();
});

Deno.test("PrivateBlockedCollector evicts oldest host when cap of 50 is exceeded and merges restored items", () => {
  const collector = new PrivateBlockedCollector();
  for (let i = 0; i < 55; i += 1) {
    collector.record(`h${i}.ap.internal.example`, "ap.internal.example", "fetch", 1000 + i);
  }
  assert.equal(collector.size, 50);
  const drained = collector.take();
  assert.equal(drained.length, 50);
  assert.ok(!drained.some((item) => item.host === "h0.ap.internal.example"));
  assert.ok(drained.some((item) => item.host === "h54.ap.internal.example"));
  collector.record("h54.ap.internal.example", "ap.internal.example", "fetch", 2000);
  collector.restore([drained[drained.length - 1]]);
  const merged = collector.take();
  assert.equal(merged.length, 1);
  assert.equal(merged[0].count, 2);
  assert.equal(merged[0].last_at, 2000);
});

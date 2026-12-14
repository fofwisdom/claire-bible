// The development switch (allowAllPrivate, CLAIRE_ENVIRONMENT=development and CLAIRE_ALLOW_PRIVATE_NETWORKS=true) permits private and loopback addresses, but link-local and the cloud metadata addresses stay blocked (SSRF-5). No network: the resolver and the transport are fakes.

import { strict as assert } from "node:assert";
import { UrlError } from "@fedify/vocab-runtime";
import { type ByteConn, pinnedFetch, type PinnedTransport, PrivateAddressError } from "../src/pinned_fetch.ts";
import { classifyIpAddress, isAlwaysBlockedAddress, ssrfGuardFetch, validatePolicyUrl } from "../src/private_network.ts";

const DEV = { allowAllPrivate: true, allowlist: [] } as const;

const DNS: Record<string, { address: string; family: number }[]> = {
  "peer.devnet.example": [{ address: "172.20.0.5", family: 4 }],
  "loop.devnet.example": [{ address: "127.0.0.1", family: 4 }],
  "mapped.devnet.example": [{ address: "::ffff:169.254.169.254", family: 6 }],
  "aws6.devnet.example": [{ address: "fd00:ec2::254", family: 6 }],
  "nat64.devnet.example": [{ address: "64:ff9b::169.254.169.254", family: 6 }],
  "nat64loop.devnet.example": [{ address: "64:ff9b::127.0.0.1", family: 6 }],
  "alibaba.devnet.example": [{ address: "100.100.100.200", family: 4 }],
  "mixed.devnet.example": [{ address: "10.0.0.8", family: 4 }, { address: "::1", family: 6 }],
};

const resolve = (hostname: string) => {
  const records = DNS[hostname];
  return records ? Promise.resolve(records) : Promise.reject(new Error("ENOTFOUND"));
};

Deno.test("isAlwaysBlockedAddress: link-local, unspecified, multicast, broadcast, NAT64, and metadata addresses, also as IPv4-mapped IPv6; loopback is permitted", () => {
  for (const address of ["169.254.169.254", "::ffff:169.254.169.254", "fe80::1", "0.0.0.0", "::", "100.100.100.200", "::ffff:100.100.100.200", "fd00:ec2::254", "224.0.0.1", "239.255.255.250", "::ffff:224.0.0.1", "ff02::1", "255.255.255.255", "::ffff:255.255.255.255", "64:ff9b::169.254.169.254", "64:ff9b::127.0.0.1", "64:ff9b:1::1", "fe80::1%eth0", "not-an-ip"]) {
    assert.equal(isAlwaysBlockedAddress(address), true, address);
  }
  for (const address of ["127.0.0.1", "127.9.9.9", "::1", "::ffff:127.0.0.1", "10.0.0.1", "172.20.0.5", "192.168.1.1", "100.64.0.1", "fd00::1", "::ffff:10.0.0.1", "93.184.216.34", "2606:2800:220:1::1"]) {
    assert.equal(isAlwaysBlockedAddress(address), false, address);
  }
  // The metadata addresses inside permitted ranges are strictly prohibited for the allowlist rule too.
  assert.equal(classifyIpAddress("100.100.100.200"), "strictly_prohibited");
  assert.equal(classifyIpAddress("fd00:ec2::254"), "strictly_prohibited");
  assert.equal(classifyIpAddress("100.100.100.201"), "permitted_private");
  assert.equal(classifyIpAddress("fd00:ec2::253"), "permitted_private");
});

Deno.test("validatePolicyUrl with the development switch permits private and loopback peers and refuses link-local and metadata", async () => {
  for (const url of ["https://peer.devnet.example/actor", "https://loop.devnet.example/", "https://mixed.devnet.example/", "http://127.0.0.1:8080/", "http://[::1]/"]) {
    assert.equal((await validatePolicyUrl(url, DEV, { resolve })).ok, true, url);
  }
  for (const url of ["https://mapped.devnet.example/", "https://aws6.devnet.example/", "https://alibaba.devnet.example/", "http://169.254.169.254/latest/meta-data/", "http://[::ffff:169.254.169.254]/"]) {
    await assert.rejects(() => validatePolicyUrl(url, DEV, { resolve }), (err: unknown) => err instanceof UrlError && err.reason === "disallowed", url);
  }
  await assert.rejects(() => validatePolicyUrl("https://unknown.devnet.example/", DEV, { resolve }), (err: unknown) => err instanceof UrlError && err.reason === "dns");
});

Deno.test("ssrfGuardFetch with the development switch checks each hop: a redirect to metadata is refused", async () => {
  const fetched: string[] = [];
  const innerFetch = ((input: RequestInfo | URL) => {
    const url = input instanceof Request ? input.url : String(input);
    fetched.push(url);
    if (url === "https://peer.devnet.example/to-link-local") return Promise.resolve(new Response(null, { status: 302, headers: { location: "http://169.254.10.1:9000/admin" } }));
    if (url === "https://peer.devnet.example/to-imds") return Promise.resolve(new Response(null, { status: 302, headers: { location: "https://mapped.devnet.example/latest" } }));
    return Promise.resolve(new Response("ok", { status: 200 }));
  }) as typeof fetch;
  const guarded = ssrfGuardFetch(innerFetch, { policy: () => DEV, resolve });
  assert.equal((await guarded("https://peer.devnet.example/actor")).status, 200);
  assert.equal((await guarded("https://loop.devnet.example/actor")).status, 200);
  await assert.rejects(() => guarded("https://peer.devnet.example/to-link-local"), UrlError);
  await assert.rejects(() => guarded("https://peer.devnet.example/to-imds"), UrlError);
  assert.deepEqual(fetched, ["https://peer.devnet.example/actor", "https://loop.devnet.example/actor", "https://peer.devnet.example/to-link-local", "https://peer.devnet.example/to-imds"]);
});

Deno.test("pinnedFetch with the development switch refuses link-local and metadata before it connects", async () => {
  const connects: string[] = [];
  const conn: ByteConn = {
    read: (buffer) => {
      buffer.set(new TextEncoder().encode("HTTP/1.1 202 Accepted\r\n\r\n"));
      return Promise.resolve(25);
    },
    write: (data) => Promise.resolve(data.length),
    close: () => {},
  };
  const transport: PinnedTransport = {
    canResolve: () => true,
    lookup: (hostname) => resolve(hostname),
    connect: (address, port) => {
      connects.push(`${address}:${port}`);
      return Promise.resolve(conn);
    },
    startTls: (tcp) => Promise.resolve(tcp),
  };
  const post = pinnedFetch(transport, () => DEV);
  assert.equal((await post(new Request("http://peer.devnet.example/inbox", { method: "POST", body: "{}" }))).status, 202);
  for (const url of ["http://aws6.devnet.example/inbox", "http://nat64.devnet.example/inbox", "http://nat64loop.devnet.example/inbox", "http://alibaba.devnet.example/inbox", "http://169.254.169.254/inbox", "http://[::ffff:169.254.169.254]/inbox", "http://224.0.0.1/inbox", "http://255.255.255.255/inbox", "http://[ff02::1]/inbox"]) {
    await assert.rejects(() => post(new Request(url, { method: "POST", body: "{}" })), PrivateAddressError, url);
  }
  assert.deepEqual(connects, ["172.20.0.5:80"]);
});

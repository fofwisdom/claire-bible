// Removal of the data of a purged server from the store of Fedify (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Section 9, contract 1.29).
//
// Rules of this module:
// - Claire gives the purged hosts in the answer of GET /server-rules. The sidecar deletes, for each host, the entries of the key-value store of Fedify that have the host in their key: the circuit state, the cached public keys, the cached documents, and the remembered signature form.
// - Fedify 2.4.6 has no function that deletes the entries of one host. Its KvStore interface has `list(prefix)` (required since Fedify 2.0.0), and the breaker of Fedify reads its own states with it. This module reads the keys below the four prefixes and deletes the keys of the purged hosts.
// - A purge of a host is an exact host: a subdomain is another host.
// - The delete of a key that does not exist changes nothing, so a second purge of the same host is safe.
// - `SqliteKvStore.list` of Fedify 2.4.6 reads all rows of one prefix in one query. The store has cache entries only, and a purge is a rare action of an administrator. One scan handles all hosts that wait, and it gives the event loop back after each YIELD_EVERY entries.

import type { FederationKvPrefixes, KvKey, KvStore } from "@fedify/fedify";

// The four host-scoped key prefixes that purgeHosts scans when an administrator purges a remote server.
export const HOST_KV_PREFIXES = {
  // [...prefix, host] with the host of the inbox URL (a port that is not the default is in the host).
  circuitBreaker: ["_fedify", "circuit"],
  // [...prefix, generation, key ID], [...prefix, "__fetchError", key ID], and [...prefix, "__compatible", scope, key ID].
  publicKey: ["_fedify", "publicKey"],
  // [...prefix, document URL].
  remoteDocument: ["_fedify", "remoteDocument"],
  // [...prefix, origin].
  httpMessageSignaturesSpec: ["_fedify", "httpMessageSignaturesSpec"],
} as const satisfies Record<string, KvKey>;

// All eight explicit KV prefixes used by Fedify 2.4.6 so no namespace relies on implicit defaults.
export const ALL_KV_PREFIXES: FederationKvPrefixes = {
  ...HOST_KV_PREFIXES,
  activityIdempotence: ["_fedify", "activityIdempotence"],
  acceptSignatureNonce: ["_fedify", "acceptSignatureNonce"],
  taskDeduplication: ["_fedify", "taskDeduplication"],
  portableInboxForwarding: ["_fedify", "portableInboxForwarding"],
};

const YIELD_EVERY = 500;

// The host name in the last part of a key: a URL, an origin, or a host with an optional port. Null when the text is not one of them.
export function hostOfKeyPart(text: string): string | null {
  try {
    const name = new URL(/^[a-z][a-z0-9+.-]*:\/\//i.test(text) ? text : `http://${text}`).hostname.toLowerCase().replace(/\.$/, "");
    return name === "" ? null : name;
  } catch {
    return null;
  }
}

// Deletes the entries of the hosts from the store of Fedify. Returns the number of deleted entries.
export async function purgeHosts(kv: KvStore, hosts: ReadonlySet<string>): Promise<number> {
  if (hosts.size === 0) return 0;
  let seen = 0;
  let deleted = 0;
  for (const [name, prefix] of Object.entries(HOST_KV_PREFIXES)) {
    const found: KvKey[] = [];
    for await (const { key } of kv.list(prefix)) {
      seen += 1;
      if (seen % YIELD_EVERY === 0) await new Promise((resolve) => setTimeout(resolve, 0));
      // A circuit state has one part after the prefix. A longer key is a record of Fedify about its own maintenance.
      if (name === "circuitBreaker" && key.length !== prefix.length + 1) continue;
      const last = key[key.length - 1];
      const host = typeof last === "string" ? hostOfKeyPart(last) : null;
      if (host !== null && hosts.has(host)) found.push(key);
    }
    for (const key of found) {
      await kv.delete(key);
      deleted += 1;
    }
  }
  return deleted;
}

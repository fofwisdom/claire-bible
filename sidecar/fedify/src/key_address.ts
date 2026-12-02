// The cause of a 401 that only the operator can repair: the key of a signed inbox request is at an address that is not public (FEDERATION.md Section 4.3).
//
// While allow_private_addresses is off, Fedify refuses each document address that is not public, also the address of a key. When the DNS of the host of this server gives a private address for the name of another server (split-horizon DNS), each key fetch of that server fails, and each signed request of that server gets 401. Fedify writes only `Disallowed private URL: {key URL}` (level error, category fedify.utils.docloader), without the address that the DNS gave. This module does the same check of Fedify again (validatePublicUrl), so that the sidecar can write the address and the repair in one warning.

import { UrlError, validatePublicUrl } from "jsr:@fedify/vocab-runtime@^2.4.6";

// The keyId parameter of the Signature header (draft-cavage) or the keyid parameter of Signature-Input (RFC 9421).
const KEY_ID = /(?:^|[\s,;])keyid="([^"]+)"/i;
// The time in seconds before the warning for the same host is written again.
const NOTICE_INTERVAL_SECONDS = 3600;
// The largest number of hosts that the notice keeps. When the list is full, it starts again.
const NOTICE_HOSTS = 256;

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

  // `now` gives Unix time in seconds. `check` is the address check of Fedify; tests can replace it.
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
    try {
      await this.#check(keyId.href);
      return null;
    } catch (error) {
      // A failed DNS lookup (reason "dns") is not this case: the name has no address, and the warning would give the wrong repair.
      if (!(error instanceof UrlError) || error.reason !== "disallowed") return null;
      refusal = error.message;
    }
    if (this.#written.size >= NOTICE_HOSTS) this.#written.clear();
    this.#written.set(keyId.host, this.#now());
    return `signed inbox request refused: the address check refused the key host ${keyId.host} (${refusal}), so the key cannot be read. If the DNS of this server gives a private address for a public name (split-horizon DNS), make it give the public address (docs/implementation/EXTERNAL_ACCESS.md)`;
  }
}

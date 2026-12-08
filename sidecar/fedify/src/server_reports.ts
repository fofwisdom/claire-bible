// Sums for the reports about other servers (FEDERATED_SERVER_MANAGEMENT_DESIGN.md Sections 6.2 and 7.2, contract 1.29): the outcomes of the delivery attempts and the refused inbound requests, for each host, since the last report.
//
// Rules of this module:
// - The sums are in memory only (FK1). A stop without a report loses the sums since the last report.
// - One delivery attempt has one outcome. Fedify sends a second request (the second knock) after a first answer with an HTTP error: the answer of the second request is the outcome, and the first answer is not counted. A first answer with an HTTP error that gets no second request in KNOCK_SECONDS is the outcome.
// - A redirect answer is not an outcome: Fedify follows it, and the answer of the last request is counted for the host of that request.
// - A failed attempt is an attempt that did not end with HTTP 2xx (design decision A2).
// - A report that Claire did not get keeps its sums: `restoreDeliveryResults` and `restoreContacts` add them again.
// - The host of this server is not in a report: a delivery to an account of this server goes through the loopback (loopback.ts).

import type { DeliveryError, DeliveryResult, ServerContact } from "./internal_api.ts";

// One attempt of Fedify ends in 30 seconds (SEND_ACTIVITY_TIMEOUT_MS of Fedify 2.4.6). A second knock comes in this time after a first knock that got an HTTP error.
export const KNOCK_SECONDS = 35;
// The largest number of hosts with a delivery sum, and of contact sums, between two reports. A result over the limit is counted in `lost` and is not kept.
export const REPORT_HOSTS_MAX = 2000;
export const REPORT_CONTACTS_MAX = 2000;
const PENDING_MAX = 4096;

// The result of one outbound inbox POST (one knock), from the delivery journal (diagnostics.ts).
export interface KnockResult {
  // The activity and the inbox URL: the two knocks of one attempt have the same key.
  key: string;
  host: string | null;
  knock: 1 | 2;
  // The HTTP status, or null with `error` when no answer came.
  status: number | null;
  error: DeliveryError | null;
  // The answer is a redirect that Fedify follows.
  redirect: boolean;
  at: number;
}

interface PendingKnock {
  host: string;
  status: number;
  at: number;
}

function hostName(host: string): string {
  return host.toLowerCase().replace(/\.$/, "");
}

// The text of `last_error` for an attempt without an answer. An address that the sidecar did not permit has no class of its own in the contract.
function errorText(error: DeliveryError | null): string {
  return error === null || error === "not_permitted" ? "other" : error;
}

export class ServerReports {
  readonly #now: () => number;
  #ownHost: string | null = null;
  readonly #deliveries = new Map<string, DeliveryResult>();
  // The first knocks with an HTTP error that wait for their second knock.
  readonly #pending = new Map<string, PendingKnock>();
  readonly #contacts = new Map<string, ServerContact>();
  // The numbers of results that were not kept because a limit was full, since the last read of `takeLost`.
  #lost = { deliveries: 0, contacts: 0 };

  constructor(now: () => number) {
    this.#now = now;
  }

  // The host of this server. Without a value, no host is left out.
  setOwnHost(host: string | null): void {
    this.#ownHost = host === null ? null : hostName(host);
  }

  // One knock of a delivery attempt.
  delivery(result: KnockResult): void {
    if (result.host === null) return;
    const host = hostName(result.host);
    if (host === this.#ownHost) return;
    const earlier = this.#pending.get(result.key);
    if (earlier !== undefined) {
      this.#pending.delete(result.key);
      // A new attempt for the same activity and inbox: the earlier first knock got no second knock, so its answer was the outcome.
      if (result.knock === 1) this.#count(earlier.host, earlier.status, null, earlier.at);
    }
    if (result.redirect) return;
    if (result.knock === 1 && result.status !== null && result.status >= 400) {
      if (this.#pending.size >= PENDING_MAX) {
        const [oldestKey, oldest] = this.#pending.entries().next().value!;
        this.#pending.delete(oldestKey);
        this.#count(oldest.host, oldest.status, null, oldest.at);
      }
      this.#pending.set(result.key, { host, status: result.status, at: result.at });
      return;
    }
    this.#count(host, result.status, result.error, result.at);
  }

  #count(host: string, status: number | null, error: DeliveryError | null, at: number): void {
    let sum = this.#deliveries.get(host);
    if (sum === undefined) {
      if (this.#deliveries.size >= REPORT_HOSTS_MAX) {
        this.#lost.deliveries += 1;
        return;
      }
      sum = { host, succeeded: 0, failed: 0, last_success_at: null, last_failure_at: null, last_error: null };
      this.#deliveries.set(host, sum);
    }
    if (status !== null && status >= 200 && status < 300) {
      sum.succeeded += 1;
      if (sum.last_success_at === null || at >= sum.last_success_at) sum.last_success_at = at;
      return;
    }
    sum.failed += 1;
    if (sum.last_failure_at === null || at >= sum.last_failure_at) {
      sum.last_failure_at = at;
      sum.last_error = status !== null ? String(status) : errorText(error);
    }
  }

  // The first knocks that got no second knock in KNOCK_SECONDS become outcomes.
  #settle(): void {
    const oldest = this.#now() - KNOCK_SECONDS;
    for (const [key, knock] of this.#pending) {
      if (knock.at > oldest) continue;
      this.#pending.delete(key);
      this.#count(knock.host, knock.status, null, knock.at);
    }
  }

  // The sums of the delivery attempts since the last call, in the order of the host. The sums start at zero again. A first knock that still waits for its second knock is not in the result.
  takeDeliveryResults(): DeliveryResult[] {
    this.#settle();
    const results = [...this.#deliveries.values()].sort((a, b) => (a.host < b.host ? -1 : a.host > b.host ? 1 : 0));
    this.#deliveries.clear();
    return results;
  }

  // Adds the sums of a report that Claire did not get to the sums again.
  restoreDeliveryResults(results: DeliveryResult[]): void {
    for (const result of results) {
      const sum = this.#deliveries.get(result.host);
      if (sum === undefined) {
        if (this.#deliveries.size >= REPORT_HOSTS_MAX) {
          this.#lost.deliveries += result.succeeded + result.failed;
          continue;
        }
        this.#deliveries.set(result.host, { ...result });
        continue;
      }
      sum.succeeded += result.succeeded;
      sum.failed += result.failed;
      if (result.last_success_at !== null && (sum.last_success_at === null || result.last_success_at > sum.last_success_at)) sum.last_success_at = result.last_success_at;
      if (result.last_failure_at !== null && (sum.last_failure_at === null || result.last_failure_at > sum.last_failure_at)) {
        sum.last_failure_at = result.last_failure_at;
        sum.last_error = result.last_error;
      }
    }
  }

  // One inbound request that the sidecar refused. verified: the signature was valid, and a rule refused the request. A request without a usable host makes no contact.
  contact(host: string | null, reason: string, verified: boolean, at: number): void {
    if (host === null || host === "") return;
    const name = hostName(host);
    if (name === this.#ownHost) return;
    const key = JSON.stringify([name, reason, verified]);
    let sum = this.#contacts.get(key);
    if (sum === undefined) {
      if (this.#contacts.size >= REPORT_CONTACTS_MAX) {
        this.#lost.contacts += 1;
        return;
      }
      sum = { host: name, reason, verified, count: 0, last_at: at };
      this.#contacts.set(key, sum);
    }
    sum.count += 1;
    if (at > sum.last_at) sum.last_at = at;
  }

  // The sums of the refused inbound requests since the last call, in the order of the host and the reason. The sums start at zero again.
  takeContacts(): ServerContact[] {
    const contacts = [...this.#contacts.values()].sort((a, b) => (a.host !== b.host ? (a.host < b.host ? -1 : 1) : a.reason !== b.reason ? (a.reason < b.reason ? -1 : 1) : Number(a.verified) - Number(b.verified)));
    this.#contacts.clear();
    return contacts;
  }

  // Adds the sums of a report that Claire did not get to the sums again.
  restoreContacts(contacts: ServerContact[]): void {
    for (const contact of contacts) {
      const key = JSON.stringify([contact.host, contact.reason, contact.verified]);
      const sum = this.#contacts.get(key);
      if (sum === undefined) {
        if (this.#contacts.size >= REPORT_CONTACTS_MAX) {
          this.#lost.contacts += contact.count;
          continue;
        }
        this.#contacts.set(key, { ...contact });
        continue;
      }
      sum.count += contact.count;
      if (contact.last_at > sum.last_at) sum.last_at = contact.last_at;
    }
  }

  // The numbers of results that a full limit refused since the last call.
  takeLost(): { deliveries: number; contacts: number } {
    const lost = this.#lost;
    this.#lost = { deliveries: 0, contacts: 0 };
    return lost;
  }

  // Removes the sums of hosts that an administrator purged: a report after the purge must not make the server known again from old results.
  forget(hosts: ReadonlySet<string>): void {
    for (const host of this.#deliveries.keys()) if (hosts.has(host)) this.#deliveries.delete(host);
    for (const [key, knock] of this.#pending) if (hosts.has(knock.host)) this.#pending.delete(key);
    for (const [key, contact] of this.#contacts) if (hosts.has(contact.host)) this.#contacts.delete(key);
  }
}

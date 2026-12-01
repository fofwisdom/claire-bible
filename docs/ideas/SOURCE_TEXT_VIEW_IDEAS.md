# Ideas: View of the Collected Source Text

- **Status**: Ideas only. They have no design for implementation. Do not implement from this document. A design starts only after an owner decision.
- **Date**: 2026-12-01
- **Source**: Owner change list for `/syndication` (2026-12-01).

---

- The reader of `/syndication` had a switch "수집 원문 ⇄ 적재 본문" and a setting for its first tab. An agent made this view with no owner decision. `GET /document` sends no source text, thus the view showed the summary under the name "수집 원문".
- The owner sealed the view on 2026-12-01: the switch, the key `v`, and the setting are removed ([`FEDERATION.md`](../implementation/FEDERATION.md) Section 19.3).
- Later the owner will think about a view of the collected source text through a Google Drive connection. There is no design for it.

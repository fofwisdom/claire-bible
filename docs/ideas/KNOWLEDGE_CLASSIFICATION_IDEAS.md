# Ideas: Knowledge Classification That the Unit Worldview Design Does Not Fill

- **Status**: Ideas only. They have no design for implementation. Do not implement from this document. A design starts only after an owner decision.
- **Date**: 2026-12-13
- **Source**: The comparison with expert sources in [`KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md`](../design/KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md) Section 3 (owner request 6 of that design). The agent wrote these ideas; the owner did not review them.

---

## Promoted to Design

The following items moved to [`WORLDVIEW_INTEGRITY_AND_CURATION_UX_DESIGN.md`](../design/WORLDVIEW_INTEGRITY_AND_CURATION_UX_DESIGN.md) (`SCHEMA_VERSION = 88`):

- **Manual correction of the worldview of one unit.** Moved to [`WORLDVIEW_INTEGRITY_AND_CURATION_UX_DESIGN.md`](../design/WORLDVIEW_INTEGRITY_AND_CURATION_UX_DESIGN.md): sticky `worldview_source = 'human_curated'` across `entities`, `propositions`, and `proposition_evidence`, extraction JSON sync, `I2` `same_as` stripping, and `PATCH` endpoints for entities and propositions.
- **Narrative-work inference guard (`appears_in`-scoped transitive inference).** Moved to [`WORLDVIEW_INTEGRITY_AND_CURATION_UX_DESIGN.md`](../design/WORLDVIEW_INTEGRITY_AND_CURATION_UX_DESIGN.md): blocks cross-fiction 2-hop and 3-hop `fictional` transitive derivations when endpoints belong to disjoint `appears_in` works and share no common premise document. (Per-statement `P1080`/`P1441` narrative-universe tagging remains in the unpromoted ideas below.)
- **Dispute visibility (`worldview_disputed`).** Moved to [`WORLDVIEW_INTEGRITY_AND_CURATION_UX_DESIGN.md`](../design/WORLDVIEW_INTEGRITY_AND_CURATION_UX_DESIGN.md): tracks mixed `real` + `fictional` evidence rows on `propositions.worldview_disputed`, surfaces `[worldview disputed]` in personal KB QA context, and exposes a UI conflict badge (`충돌`).

---

## Unpromoted Ideas

- **Epistemic status of a statement.** A statement can be an established fact, a claim of one party, a hypothesis, a forecast, or an opinion. Wikidata has "nature of statement" (P5102) and "sourcing circumstances" (P1480) for this. Claire stores a confidence and a provisional flag, which tell how sure the extraction is, not what kind of statement the source made. A value per evidence row would let a view separate "the document states this as a fact" from "the document reports a claim".
- **Narrative universe of a fictional statement.** The worldview `fictional` tells that a statement is true only in a fiction. It does not tell in which fiction. Wikidata has "from narrative universe" (P1080) and "present in work" (P1441). Two fictions can then contradict each other without a contradiction in the store. The relation `appears_in` of `tbox-v2` gives a part of this for an entity (and now guards transitive inference in [`WORLDVIEW_INTEGRITY_AND_CURATION_UX_DESIGN.md`](../design/WORLDVIEW_INTEGRITY_AND_CURATION_UX_DESIGN.md)); a statement still has no per-evidence work link.
- **Rank of a statement.** Wikidata ranks statements (preferred, normal, deprecated). A deprecated rank keeps a statement that is known to be wrong, with its sources, and keeps it out of answers. Claire supersedes or removes a proposition; it has no state "kept as wrong".
- **Worldview of a unit on the federation wire.** A JSON-LD context term for the worldview of an entity and of a statement lets a receiving server keep the judgement of the sender. It needs a new context document, which the owner hosts.
- **Automatic judgement of all documents after an upgrade.** The judgement of documents that were ingested before the unit worldview design starts on a user action, because each call uses provider tokens. A server setting could let the server judge all such documents in the background.
- **More classes.** Candidates that the comparison showed and that `tbox-v2` does not add: a class for a living species or a taxon (schema.org `Taxon`), a class for a period of time (CIDOC CRM E52 Time-Span, E4 Period), a class for a group that is not an organization (a family, a people), and a class for a quantity or a measurement.

# Ideas: Knowledge Classification That the Unit Worldview Design Does Not Fill

- **Status**: Ideas only. They have no design for implementation. Do not implement from this document. A design starts only after an owner decision.
- **Date**: 2026-12-13
- **Source**: The comparison with expert sources in [`KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md`](../design/KNOWLEDGE_UNIT_WORLDVIEW_DESIGN.md) Section 3 (owner request 6 of that design). The agent wrote these ideas; the owner did not review them.

---

- **Epistemic status of a statement.** A statement can be an established fact, a claim of one party, a hypothesis, a forecast, or an opinion. Wikidata has "nature of statement" (P5102) and "sourcing circumstances" (P1480) for this. Claire stores a confidence and a provisional flag, which tell how sure the extraction is, not what kind of statement the source made. A value per evidence row would let a view separate "the document states this as a fact" from "the document reports a claim".
- **Narrative universe of a fictional statement.** The worldview `fictional` tells that a statement is true only in a fiction. It does not tell in which fiction. Wikidata has "from narrative universe" (P1080) and "present in work" (P1441). Two fictions can then contradict each other without a contradiction in the store. The relation `appears_in` of `tbox-v2` gives a part of this for an entity; a statement has no such link.
- **Rank of a statement.** Wikidata ranks statements (preferred, normal, deprecated). A deprecated rank keeps a statement that is known to be wrong, with its sources, and keeps it out of answers. Claire supersedes or removes a proposition; it has no state "kept as wrong".
- **Manual correction of the worldview of one unit.** The owner of a personal knowledge base changes the worldview of one entity or of one statement. The correction must go into the stored judgement of each document that states the unit (design rule U6), and a later automatic judgement must not undo it. Today the remedy for a wrong judgement is a regeneration of the document.
- **Worldview of a unit on the federation wire.** A JSON-LD context term for the worldview of an entity and of a statement lets a receiving server keep the judgement of the sender. It needs a new context document, which the owner hosts.
- **Automatic judgement of all documents after an upgrade.** The judgement of documents that were ingested before the unit worldview design starts on a user action, because each call uses provider tokens. A server setting could let the server judge all such documents in the background.
- **More classes.** Candidates that the comparison showed and that `tbox-v2` does not add: a class for a living species or a taxon (schema.org `Taxon`), a class for a period of time (CIDOC CRM E52 Time-Span, E4 Period), a class for a group that is not an organization (a family, a people), and a class for a quantity or a measurement.

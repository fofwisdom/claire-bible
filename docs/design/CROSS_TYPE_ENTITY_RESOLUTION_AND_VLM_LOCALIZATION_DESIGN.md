# Cross-Type Entity Resolution and VLM Language

- **Status**: Implemented. Design principles only. Current behavior: [`EXTRACTION.md`](../implementation/EXTRACTION.md) §4 (entity resolution) and §2.3 (content languages).
- **Date**: 2026-10-16 · condensed 2026-11-16
- **Related Amendments**: [`WORLDVIEW_ISOLATION_AND_CONTAMINATION_CONTROL_DESIGN.md`](WORLDVIEW_ISOLATION_AND_CONTAMINATION_CONTROL_DESIGN.md) (Phase 1 `SCHEMA_VERSION = 65`), [`DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md`](DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md) (Phase 2 `SCHEMA_VERSION = 66`)

## Goal / problem

The extraction model often gives a narrative or abstract name the generic type `Concept`, while the graph already has the same name as `Person`, `Org`, or `Tool`. The old resolver rejected every candidate with a different type, also on an exact name match or an alias match. Thus the same subject became two isolated nodes, and the ingest report showed "new N / linked 0". The same-entity judge prompt also had a software-tool bias, so it called translated names (for example `Aha` and `아하`, `Trailblazer` and `개척자`) DIFFERENT. A separate VLM language setting existed next to the project-wide preferred languages and could disagree with it.

## Decisions in force

1. **An exact normalized name match merges, whatever the types.** In one theme, two entities with the same normalized name are one subject. A type difference from the model is noise, not a different subject. The version and two-letter acronym checks still apply. *(Phase 1 & Phase 2 amendment: `fictional` KBs block `same_as` merges and store `based_on`. In Phase 2, exact `norm_name` matches MUST NOT merge `disjoint_with` TBox classes.)*
2. **Generic types are compatible with all types.** `Concept` and `Note` can merge with any specific type through an alias, a vector score, or the judge. Reason: the generic types are the usual escape of the model, and they must not block a merge. *(Phase 2 amendment [`DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md`](DECLARATIVE_TBOX_AND_RULE_INFERENCE_DESIGN.md) §2.1: declarative TBox `subClassOf` generic classes and `disjoint_with` axioms replace flat `GENERIC_ENTITY_TYPES`.)*
3. **A merge refines a generic type to the specific type, and the rollback restores it.** The graph keeps the more precise type. The rollback payload keeps the previous type, so a wrong merge can be undone without loss. *(Phase 2 extends this refinement to TBox superclass -> subclass refinement while blocking merges between `disjoint_with` classes.)*
4. **The acronym gate requires the same type.** The deterministic match of an acronym and a full name (for example `MCP` and `Model Context Protocol`) has no model check. A type match is the only guard against collisions, so it stays strict.
5. **The same-entity judge is domain-neutral.** Its rules and examples cover translations, transliterations, localized names, honorific variants, and short names of organizations, and also items of one category that are different. Reason: the knowledge base holds narrative, game, and multilingual content, not only software. *(Phase 1 amendment: `judge_same_entity_prompt` accepts KB worldview so fictional characters modeled on real figures stay `DIFFERENT`.)*
6. **One source of truth for the VLM language.** The VLM target language is the first project-wide preferred language. There is no separate VLM language setting. See [PREFERRED_LANGUAGES_DESIGN.md](PREFERRED_LANGUAGES_DESIGN.md).

## Rejected alternatives

- **Keep the strict type check on name and alias matches.** It caused the duplicate nodes above.
- **Make all types compatible.** Specific types such as `Person` and `Tool` with different names are usually different subjects. Only the generic types are open.
- **Keep `CLAIRE_VLM_LANGUAGE`.** Two settings for one intent can disagree and add maintenance work.

## Limits for later changes

- A change that makes the gates more permissive must keep the rollback complete, including the type.
- New generic types must be added on purpose, because each one opens merges across all types. *(Phase 2 moves generic compatibility and class disjointness into the declarative TBox registry.)*

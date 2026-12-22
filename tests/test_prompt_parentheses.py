"""Interface of the parentheses rules that the prompt builders share (owner decision, 2026-12-10).

Each prompt that writes Korean text, other than the abstract (초록), has the rule "one space before an explanatory parenthesis". The abstract has the rule "no parenthetical expressions".
"""

from __future__ import annotations

import pytest

from claire.extract import prompts
from claire.extract.provider import ExtractionResult, RelationCandidate
from claire.ontology.base import Document


def _doc() -> Document:
    return Document(id="doc-1", title="제목", url="https://example.org/a", source_type="web", raw_text="본문")


def test_the_extraction_prompt_has_both_rules() -> None:
    built = prompts.extract_system_prompt("ONTOLOGY")
    assert f"  * NO parentheses: {prompts.ABSTRACT_NO_PARENTHESES_EN}\n" in built
    assert f"- PARENTHESES (every `observations` and `fictional_observations` item and `key_claims`; not `summary`, and not an entity `name` or `aliases`): {prompts.PARENTHESES_RULE_EN}\n" in built
    assert "{" not in built.replace("ONTOLOGY", "")


def test_the_abstract_prompts_forbid_parentheses_and_have_no_spacing_rule() -> None:
    summary = prompts.summarize_document_prompt(_doc())
    assert prompts.ABSTRACT_NO_PARENTHESES_EN in summary
    assert prompts.PARENTHESES_RULE_EN not in summary
    condensed = prompts.condense_summary_prompt("초록 원문이다.")
    assert prompts.ABSTRACT_NO_PARENTHESES_EN in condensed
    assert prompts.PARENTHESES_RULE_EN not in condensed
    assert "or parentheses)" in prompts.extract_fallback_prompt("SYS", "BODY")
    assert "Do NOT use parenthetical expressions." in (ExtractionResult.model_fields["summary"].description or "")


def test_the_prose_prompts_have_the_spacing_rule() -> None:
    for worldview in ("real", "fictional", None):
        assert prompts.PARENTHESES_RULE_EN in prompts.summarize_search_prompt("질의", "맥락", worldview=worldview)
        assert prompts.PARENTHESES_RULE_KO in prompts.research_prompt("대상", "맥락", worldview=worldview)
    assert prompts.PARENTHESES_RULE_KO in prompts.compose_presentation_prompt_adoc("제목", "= 제목\n\n본문", "초록")
    assert prompts.PARENTHESES_RULE_KO in prompts.render_detail_prompt("본문", [], merged=False, template="standard")


def test_the_reason_fields_have_the_short_rule() -> None:
    assert prompts.PARENTHESES_RULE_SHORT_KO in prompts.classify_watch_prompt("본문")
    assert prompts.judge_gate_prompt("대상", "맥락", "보고서").count(prompts.PARENTHESES_RULE_SHORT_KO) == 2
    assert prompts.PARENTHESES_RULE_SHORT_KO in prompts.classify_paper_prompt("제목", "도입부")
    candidate = RelationCandidate(entity_a_name="A", entity_a_type="Tool", entity_a_aliases=[], entity_a_observations=[], entity_b_name="B", entity_b_type="Tool", entity_b_aliases=[], entity_b_observations=[], context="")
    assert prompts.PARENTHESES_RULE_SHORT_EN in prompts.judge_relationship_prompt(candidate)

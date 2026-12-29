"""Interface of the rendition template set (DOCUMENT_RENDITIONS_AND_PUBLICATION_DESIGN.md Section 5.2).

The body render and the agent client task (phase E3) read the templates through this interface. The structure: core rules (공통 원칙), fixed rules that no template replaces, traits (특성), and the changes of each template.
"""

from __future__ import annotations

import pytest

from claire.extract.rendition_templates import (
    ADDITIONAL_RENDITION_TEMPLATES,
    CORE_RULES,
    DEFAULT_FIRST_SECTION,
    FIXED_RULES,
    PRIMARY_RENDITION_TEMPLATE,
    RENDITION_TEMPLATE_IDS,
    SLOT_ORDER,
    TRAITS,
    RenditionTemplate,
    UnknownRenditionTemplate,
    rendition_template,
)

IMAGES = [{"url": "https://example.org/figure.png", "alt": "figure", "caption": "caption"}]
CASES = [(None, False, 1), (IMAGES, False, 1), (None, True, 2), (IMAGES, True, 2)]


def test_the_set_has_the_three_owner_templates_with_versions() -> None:
    assert RENDITION_TEMPLATE_IDS == ("standard", "concise", "academic")
    assert [rendition_template(template_id).version for template_id in RENDITION_TEMPLATE_IDS] == ["standard-v6", "concise-v7", "academic-v6"]
    assert {"abbreviations", "non_body", "no_summary", "parentheses"} <= FIXED_RULES
    assert "appendix" not in FIXED_RULES
    assert SLOT_ORDER.index("non_body") < SLOT_ORDER.index("truncation")
    assert SLOT_ORDER.index("appendix") < SLOT_ORDER.index("truncation")
    assert SLOT_ORDER[-1] == "parentheses"
    for template_id in RENDITION_TEMPLATE_IDS:
        template = rendition_template(template_id)
        assert template.id == template_id
        assert template.version.startswith(f"{template_id}-v")
        assert "정식 명칭 (이하 약어)" in template.build_instructions(images=None, merged=False, scale=1)


def test_an_unknown_identifier_has_no_default() -> None:
    with pytest.raises(UnknownRenditionTemplate):
        rendition_template("default")


def test_the_primary_template_is_standard_and_the_others_can_be_added() -> None:
    assert PRIMARY_RENDITION_TEMPLATE == "standard"
    assert ADDITIONAL_RENDITION_TEMPLATES == ("concise", "academic")


@pytest.mark.parametrize(("images", "merged", "scale"), CASES)
def test_the_template_academic_is_the_core_rules_without_changes(images: list[dict] | None, merged: bool, scale: int) -> None:
    academic = rendition_template("academic").build_instructions(images=images, merged=merged, scale=scale)
    for slot in CORE_RULES:
        assert CORE_RULES[slot].replace("<<FIRST_SECTION>>", DEFAULT_FIRST_SECTION) in academic, slot


@pytest.mark.parametrize("template_id", RENDITION_TEMPLATE_IDS)
def test_each_template_keeps_the_fixed_core_rules(template_id: str) -> None:
    template = rendition_template(template_id)
    built = template.build_instructions(images=IMAGES, merged=False, scale=1)
    for slot in FIXED_RULES:
        assert CORE_RULES[slot].replace("<<FIRST_SECTION>>", template.first_section) in built, slot
    assert "https://example.org/figure.png" in built
    assert "https://example.org/figure.png" not in template.build_instructions(images=None, merged=False, scale=1)


@pytest.mark.parametrize(("images", "merged", "scale"), CASES)
def test_no_two_templates_build_the_same_instructions(images: list[dict] | None, merged: bool, scale: int) -> None:
    built = {template_id: rendition_template(template_id).build_instructions(images=images, merged=merged, scale=scale) for template_id in RENDITION_TEMPLATE_IDS}
    assert len(set(built.values())) == len(built)


def test_a_template_cannot_replace_or_omit_a_fixed_rule() -> None:
    with pytest.raises(ValueError):
        RenditionTemplate(id="x", version="x-v1", intro=lambda merged, scale: "", replace={"asciidoc": "other"})
    with pytest.raises(ValueError):
        RenditionTemplate(id="x", version="x-v1", intro=lambda merged, scale: "", omit=frozenset({"truncation"}))
    with pytest.raises(ValueError):
        RenditionTemplate(id="x", version="x-v1", intro=lambda merged, scale: "", append={"no_such_slot": "text"})


def test_rules_are_numbered_in_order_without_gaps() -> None:
    concise = rendition_template("concise")
    built = concise.build_instructions(images=None, merged=False, scale=1)
    for number in range(1, len(concise.rules()) + 1):
        assert f"\n{number}. " in built
    assert f"\n{len(concise.rules()) + 1}. " not in built
    assert DEFAULT_FIRST_SECTION not in built


def test_concise_template_rules_v4() -> None:
    built = rendition_template("concise").build_instructions(images=IMAGES, merged=False, scale=1)
    assert "원문의 결론과 가장 중요한 주장을 `* ` 불릿으로 쓴다. 불릿 하나는 한 문장이다." in built
    assert "3~5개를" not in built
    assert "실험 결과, 벤치마크, 비교 수치가 원문에 있을 때 테이블로 작성한다." in built
    assert "결과와 수치 테이블:" in built
    assert "원문 테이블 미사용:" not in built
    assert "간결 정리본에서 `[quote]` 블록은 핵심과 일치할 때 한 곳 이내로만 쓴다." in built
    assert "[간결 정리본의 그림 규칙] 아래 후보 중 핵심과 일치할 때 그림을 최대 두 개까지만 넣는다." in built


@pytest.mark.parametrize("template_id", RENDITION_TEMPLATE_IDS)
def test_each_template_has_the_shared_parentheses_rule_and_follows_it(template_id: str) -> None:
    import re

    from claire.extract.prompts import PARENTHESES_RULE_KO

    template = rendition_template(template_id)
    assert template.rules()[-1] == ("parentheses", PARENTHESES_RULE_KO)
    built = template.build_instructions(images=IMAGES, merged=True, scale=2, focus="초점")
    assert "'정식 명칭 (이하 약어)'" in built
    # The rule texts follow their own rule: no explanatory parenthesis touches a Korean word. A parenthesis inside a syntax sample (backticks) is not an explanation.
    without_samples = re.sub(r"`[^`\n]*`", "`…`", built)
    assert re.findall(r"[가-힣]\(", without_samples) == []


def test_non_body_and_appendix_rules_across_templates() -> None:
    for template_id in RENDITION_TEMPLATE_IDS:
        built = rendition_template(template_id).build_instructions(images=None, merged=False, scale=1)
        assert CORE_RULES["non_body"] in built
        for marker in ("참고문헌 목록", "감사의 글·펀딩 고지", "저자 약력", "면책 조항", "원시 로그 나열"):
            assert marker in built

    standard_built = rendition_template("standard").build_instructions(images=None, merged=False, scale=1)
    concise_built = rendition_template("concise").build_instructions(images=None, merged=False, scale=1)
    academic_built = rendition_template("academic").build_instructions(images=None, merged=False, scale=1)

    assert TRAITS["no_raw_appendix"] in standard_built
    assert TRAITS["no_raw_appendix"] in concise_built
    assert CORE_RULES["appendix"] not in standard_built
    assert CORE_RULES["appendix"] not in concise_built
    assert CORE_RULES["appendix"] in academic_built
    assert TRAITS["no_raw_appendix"] not in academic_built

    with pytest.raises(ValueError):
        RenditionTemplate(id="x", version="x-v1", intro=lambda merged, scale: "", replace={"non_body": "other"})
    with pytest.raises(ValueError):
        RenditionTemplate(id="x", version="x-v1", intro=lambda merged, scale: "", omit=frozenset({"non_body"}))


def test_v6_prose_craft_and_korean_formatting_rules() -> None:
    for template_id in RENDITION_TEMPLATE_IDS:
        built = rendition_template(template_id).build_instructions(images=None, merged=False, scale=1)
        assert "일관된 3인칭 객관 서술" in built
        assert "한국어 조사는 띄어 쓰지 말고 바로 붙여 쓴다" in built
        assert "모든 섹션 앞에 구분선을 습관적으로 넣지 말고" in built
        assert "영문 원어를 습관적으로 병기하지 마라" in built
        assert "2회 이상 반복 언급되는 약어에만" in built
        assert "편집부 연재 안내·시리즈 소개 문구" in built
        assert "즉시 3인칭 객관 서술로 복귀하라" in built

    for template_id in ("standard", "academic"):
        built = rendition_template(template_id).build_instructions(images=None, merged=False, scale=1)
        assert "축어 번역 (직역)하지 말고" in built
        assert "억지로 `* 소제목: 문장` 형태로 쪼개지 않는다" in built

"""The AsciiDoc renderer does not let a value leave its attribute, and its output passes the nh3 allow list (security review 2026-12-14, XSS-2)."""

from __future__ import annotations

import re

import pytest

from bible.adoc.aot import _sanitize_rendered_html, render_to_html

# Each payload tries to put an event handler into an attribute through a link, a cross reference, or an anchor.
ATTRIBUTE_PAYLOADS = [
    'see https://x.test/"onmouseover="alert(1)"[label] end',
    "see https://x.test/'onmouseover='alert(1)'[label] end",
    'see <<a"onmouseover="alert(1)>> end',
    'see <<a"onmouseover="alert(1), label>> end',
    'see xref:a"onfocus="alert(1)"autofocus="[x] end',
    '[[a"onmouseover="alert(1)]]text',
    "|===\n|cell https://x.test/\"onmouseover=\"alert(1)\"[go]\n|===",
]


def _event_attributes(rendered: str) -> list[str]:
    """Attributes named on* inside a tag of ``rendered``."""
    found: list[str] = []
    for tag in re.findall(r"<[a-zA-Z][^>]*>", rendered):
        found.extend(re.findall(r"""[\s"'/]on[a-z]+\s*=""", tag))
        found.extend(re.findall(r"\sautofocus", tag))
    return found


@pytest.mark.parametrize("payload", ATTRIBUTE_PAYLOADS)
def test_payload_does_not_add_an_attribute(payload: str) -> None:
    rendered = render_to_html(payload)
    assert _event_attributes(rendered) == [], rendered


def test_valid_links_and_anchors_stay() -> None:
    rendered = render_to_html("[[good-id]]text https://example.com/a?b=1&c=2[ex] <<sec-1, Section one>> xref:sec-2[Two]")
    assert '<a id="good-id" class="anchor"></a>' in rendered
    assert '<a href="https://example.com/a?b=1&amp;c=2" target="_blank" rel="noopener">ex</a>' in rendered
    assert '<a href="#sec-1" class="xref">Section one</a>' in rendered
    assert '<a href="#sec-2" class="xref">Two</a>' in rendered


def test_image_with_script_scheme_loses_its_source() -> None:
    rendered = render_to_html("image::javascript:alert(1)[alt]")
    assert "javascript" not in rendered
    assert render_to_html("image::images/a.png[alt]").count('src="images/a.png"') == 1


@pytest.mark.parametrize(
    ("dirty", "absent"),
    [
        ('<p onclick="alert(1)">x</p>', "onclick"),
        ("<script>alert(1)</script><p>x</p>", "<script"),
        ('<a href="javascript:alert(1)">x</a>', "javascript:"),
        ('<a href="data:text/html,x">x</a>', "data:"),
        ('<iframe src="https://x.test/"></iframe>', "<iframe"),
        ('<svg><script>alert(1)</script></svg>', "<svg"),
        ('<base href="https://x.test/">', "<base"),
        ('<td style="text-align:center;background:url(https://x.test/)">x</td>', "background"),
    ],
)
def test_nh3_step_removes_what_the_renderer_does_not_write(dirty: str, absent: str) -> None:
    assert absent not in _sanitize_rendered_html(dirty)


def test_nh3_step_keeps_the_renderer_output() -> None:
    source = (
        "== Title\n\n"
        "Text with *bold*, _em_, #mark#, `code`, x^2^, H~2~O and $a+b$.\n\n"
        "[cols=\"1,1\"]\n|===\n^|a |b\n|c |d\n|===\n\n"
        "* one\n* two\n\n"
        "[source,python]\n----\nprint(1)\n----\n\n"
        "NOTE: Note text.\n"
    )
    from bible.adoc.aot import render_adoc_to_html

    raw = render_adoc_to_html(source)
    assert _sanitize_rendered_html(raw) == raw

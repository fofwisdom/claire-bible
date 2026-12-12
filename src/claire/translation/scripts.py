"""The script rule (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md FNU4, item TR6): what the writing system of a text tells about its language.

The rule gives facts only. A text whose letters are Hangul is not English; a text whose letters are Latin can be English, French, or one of many other languages. Thus the rule can tell "this text is not in language X", and it cannot tell "this text is in language X". No function of this module gives a language for a text.

The rule has three uses:

- A post without a language (``language`` is NULL): the automatic translation starts only when the text cannot be in a language that the reader reads.
- A post with a language that its text cannot have (a wrong label of the author): the translation service detects the language.
- A new note without a selected language: the default language is the first preferred language of the author that the text can have.
"""

from __future__ import annotations

import unicodedata
from typing import Final

# The start of a Unicode character name gives the script. Characters with other names (digits, punctuation, emoji) are not letters of a script here.
_NAME_PREFIX_SCRIPT: Final[tuple[tuple[str, str], ...]] = (
    ("LATIN ", "Latn"),
    ("HANGUL ", "Hang"),
    ("HIRAGANA ", "Hira"),
    ("KATAKANA ", "Kana"),
    ("KATAKANA-HIRAGANA ", "Kana"),
    ("CJK UNIFIED IDEOGRAPH", "Hani"),
    ("CJK COMPATIBILITY IDEOGRAPH", "Hani"),
    ("CYRILLIC ", "Cyrl"),
    ("GREEK ", "Grek"),
    ("ARABIC ", "Arab"),
    ("HEBREW ", "Hebr"),
    ("THAI ", "Thai"),
    ("DEVANAGARI ", "Deva"),
    ("BENGALI ", "Beng"),
    ("TAMIL ", "Taml"),
    ("TELUGU ", "Telu"),
    ("KANNADA ", "Knda"),
    ("MALAYALAM ", "Mlym"),
    ("GUJARATI ", "Gujr"),
    ("GURMUKHI ", "Guru"),
    ("GEORGIAN ", "Geor"),
    ("ARMENIAN ", "Armn"),
    ("KHMER ", "Khmr"),
    ("LAO ", "Laoo"),
    ("MYANMAR ", "Mymr"),
    ("SINHALA ", "Sinh"),
    ("ETHIOPIC ", "Ethi"),
    ("TIBETAN ", "Tibt"),
)

_LATIN: Final = frozenset({"Latn"})
_CYRILLIC: Final = frozenset({"Cyrl"})
_ARABIC: Final = frozenset({"Arab"})

# The scripts of a language, by its primary subtag. A language that is not here has no rule: the answer for it is "not known".
_LANGUAGE_SCRIPTS: Final[dict[str, frozenset[str]]] = {
    **{
        tag: _LATIN
        for tag in (
            "af", "br", "ca", "cs", "cy", "da", "de", "en", "eo", "es", "et", "eu", "fi", "fil", "fo", "fr", "fy", "ga", "gd", "gl", "hr", "hu", "id", "is", "it", "la", "lb", "lt", "lv", "ms", "mt", "nb", "nl", "nn", "no", "oc", "pl", "pt", "ro", "sk", "sl", "sq", "sv", "sw", "tl", "tr", "vi",
        )
    },
    **{tag: _CYRILLIC for tag in ("be", "bg", "kk", "ky", "mk", "mn", "ru", "tg", "uk")},
    **{tag: _ARABIC for tag in ("ar", "fa", "ps", "ur")},
    "sr": frozenset({"Cyrl", "Latn"}),
    "bs": frozenset({"Cyrl", "Latn"}),
    "az": frozenset({"Latn", "Cyrl", "Arab"}),
    "uz": frozenset({"Latn", "Cyrl"}),
    "ko": frozenset({"Hang"}),
    "ja": frozenset({"Hira", "Kana", "Hani"}),
    "zh": frozenset({"Hani"}),
    "yue": frozenset({"Hani"}),
    "el": frozenset({"Grek"}),
    "he": frozenset({"Hebr"}),
    "yi": frozenset({"Hebr"}),
    "th": frozenset({"Thai"}),
    "hi": frozenset({"Deva"}),
    "mr": frozenset({"Deva"}),
    "ne": frozenset({"Deva"}),
    "bn": frozenset({"Beng"}),
    "ta": frozenset({"Taml"}),
    "te": frozenset({"Telu"}),
    "kn": frozenset({"Knda"}),
    "ml": frozenset({"Mlym"}),
    "gu": frozenset({"Gujr"}),
    "pa": frozenset({"Guru"}),
    "ka": frozenset({"Geor"}),
    "hy": frozenset({"Armn"}),
    "km": frozenset({"Khmr"}),
    "lo": frozenset({"Laoo"}),
    "my": frozenset({"Mymr"}),
    "si": frozenset({"Sinh"}),
    "am": frozenset({"Ethi"}),
    "bo": frozenset({"Tibt"}),
}

# A script subtag of a language tag (``sr-latn``, ``zh-hant``) gives the scripts directly.
_SUBTAG_SCRIPTS: Final[dict[str, frozenset[str]]] = {
    "latn": _LATIN,
    "cyrl": _CYRILLIC,
    "arab": _ARABIC,
    "hans": frozenset({"Hani"}),
    "hant": frozenset({"Hani"}),
    "hang": frozenset({"Hang"}),
    "kore": frozenset({"Hang", "Hani"}),
    "jpan": frozenset({"Hira", "Kana", "Hani"}),
}

# The letters of a text that the rule reads. A post is short; a long text gives the same answer from its start.
MAX_LETTERS: Final = 4000
# A text can be in a language when this share of its letters, or more, is in the scripts of the language. A Korean text with some English names stays Korean; a Japanese text (kana and Han characters) is not Chinese.
MIN_SHARE: Final = 0.5


def _script_of(ch: str) -> str | None:
    if not ch.isalpha():
        return None
    name = unicodedata.name(ch, "")
    for prefix, script in _NAME_PREFIX_SCRIPT:
        if name.startswith(prefix):
            return script
    return "Zzzz"


def script_counts(text: str) -> dict[str, int]:
    """The number of letters of each script in the start of ``text``. ``Zzzz`` is a letter of a script that this module does not know."""
    counts: dict[str, int] = {}
    seen = 0
    for ch in text:
        script = _script_of(ch)
        if script is None:
            continue
        counts[script] = counts.get(script, 0) + 1
        seen += 1
        if seen >= MAX_LETTERS:
            break
    return counts


def language_scripts(language: str) -> frozenset[str] | None:
    """The scripts of a language tag, or ``None`` when this module has no rule for the language."""
    parts = language.strip().lower().replace("_", "-").split("-")
    for part in parts[1:]:
        if part in _SUBTAG_SCRIPTS:
            return _SUBTAG_SCRIPTS[part]
    return _LANGUAGE_SCRIPTS.get(parts[0])


def can_be(text: str, language: str) -> bool | None:
    """Tell if ``text`` can be in ``language``: ``False`` when it cannot, ``True`` when the scripts agree, ``None`` when the rule cannot tell (no rule for the language, or a text without letters)."""
    scripts = language_scripts(language)
    if scripts is None:
        return None
    counts = script_counts(text)
    total = sum(counts.values())
    if total == 0:
        return None
    return sum(n for script, n in counts.items() if script in scripts) / total >= MIN_SHARE


def has_letters(text: str) -> bool:
    """True when the text has one letter or more: a text of numbers, signs, and emoji has nothing to translate."""
    return any(ch.isalpha() for ch in text)


def outside_all(text: str, languages: tuple[str, ...] | list[str]) -> bool:
    """True only when the rule tells for each language of ``languages`` that the text cannot be in it. One language without an answer makes the result ``False``: then nothing is known."""
    if not languages:
        return False
    return all(can_be(text, language) is False for language in languages)


def first_possible(text: str, languages: tuple[str, ...] | list[str]) -> str | None:
    """The first language of ``languages`` that the text can have by the rule (``can_be`` is ``True``), or ``None``."""
    for language in languages:
        if can_be(text, language) is True:
            return language
    return None

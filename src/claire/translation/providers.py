"""Adapters of the translation services (FEDIFY_NATIVE_ACTIVITYPUB_CONVERGENCE_DESIGN.md FNU4, item TR2).

Each adapter sends HTML texts to one service and gives the translations in the order of the request, each with the source language that the service reports. An adapter keeps no state and stores nothing.

- ``deepl``: DeepL API v2 (``POST /v2/translate``, the header ``Authorization: DeepL-Auth-Key``). A key that ends with ``:fx`` uses the host of the free plan.
- ``google``: Google Cloud Translation Basic v2 (an API key). Google Cloud Translation Advanced v3 does not accept an API key and is not used.
- ``azure``: Azure Translator, API version 2026-06-06 (a key, and a region for a regional resource).
- ``libretranslate``: a LibreTranslate server at an address that the administrator gives (an API key only when that server requires one). LibreTranslate 1.10 reads the tags and the attributes of HTML when it detects the language, and then gives a wrong language (measured 2026-12-13). Thus, for a text without a known language, the adapter asks ``POST /detect`` with the plain text first and sends that language with the texts.

The request and response shapes come from the public documentation of each service (2026-12-13). Rules for all adapters: the texts are HTML (``tag_handling`` / ``format`` / ``textType`` = HTML), an element with ``translate="no"`` stays as it is where the service supports that, a request never follows a redirect, and an error text never has the key.
"""

from __future__ import annotations

import asyncio
import ipaddress
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Final
from urllib.parse import urlsplit

import httpx

from ..core.secret_scrub import register_secret, scrub_text

PROVIDERS: Final[tuple[str, ...]] = ("deepl", "google", "azure", "libretranslate")

DEEPL_HOST: Final = "https://api.deepl.com"
DEEPL_FREE_HOST: Final = "https://api-free.deepl.com"
GOOGLE_URL: Final = "https://translation.googleapis.com/language/translate/v2"
AZURE_URL: Final = "https://api.cognitive.microsofttranslator.com/translate"
AZURE_API_VERSION: Final = "2026-06-06"

REQUEST_TIMEOUT_SECONDS: Final = 20.0
# The largest plain text that goes to the language detection of a LibreTranslate server.
DETECT_MAX_CHARS: Final = 1000
# One more attempt after "too many requests" or a server error, after a short wait (the reader waits for the answer).
RETRY_STATUS: Final[frozenset[int]] = frozenset({429, 500, 502, 503, 504, 529})
RETRY_WAIT_SECONDS: Final = 1.0
MAX_RETRY_WAIT_SECONDS: Final = 3.0

# The codes of ``TranslationError``.
ERROR_CODES: Final[tuple[str, ...]] = ("auth_failed", "quota_exceeded", "rate_limited", "too_large", "rejected", "service_error", "network", "bad_response")


class TranslationError(RuntimeError):
    """A call of a translation service failed. ``code`` is one of ``ERROR_CODES``; ``detail`` is the message of the service without the key."""

    def __init__(self, code: str, detail: str = "", *, status: int | None = None) -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail
        self.status = status


@dataclass(frozen=True, slots=True)
class Translated:
    """One translated text. ``source_language`` is the language that the service reports for the source (a lowercase tag), or ``None`` when the service gives none."""

    text: str
    source_language: str | None


@dataclass(frozen=True, slots=True)
class ProviderConfig:
    """The settings of the selected service (``store.translation_settings``). ``endpoint`` is for ``libretranslate`` only; ``region`` is for ``azure`` only."""

    provider: str
    api_key: str
    endpoint: str = ""
    region: str = ""


@dataclass(frozen=True, slots=True)
class _Limits:
    # The largest number of texts and the largest sum of characters in one request.
    texts: int
    characters: int


# DeepL: 50 texts and 128 KiB for each request. Google v2: 128 texts and 100,000 bytes. Azure: 1,000 texts and 50,000 characters. LibreTranslate: the operator of the server sets the limits; the values here are low.
_LIMITS: Final[dict[str, _Limits]] = {
    "deepl": _Limits(texts=50, characters=30_000),
    "google": _Limits(texts=100, characters=25_000),
    "azure": _Limits(texts=100, characters=40_000),
    "libretranslate": _Limits(texts=20, characters=20_000),
}


def _primary(tag: str) -> str:
    return tag.strip().lower().replace("_", "-").split("-", 1)[0]


def _is_traditional_chinese(tag: str) -> bool:
    parts = tag.strip().lower().replace("_", "-").split("-")
    return parts[0] in ("zh", "yue") and any(part in ("hant", "tw", "hk", "mo") for part in parts[1:])


def deepl_target(tag: str) -> str:
    """The DeepL target code of a language tag. DeepL needs a variant for English, Portuguese, and Chinese."""
    lowered = tag.strip().lower().replace("_", "-")
    primary = _primary(lowered)
    if primary == "en":
        return "EN-GB" if lowered in ("en-gb", "en-au", "en-nz", "en-ie", "en-in", "en-za") else "EN-US"
    if primary == "pt":
        return "PT-BR" if lowered == "pt-br" else "PT-PT"
    if primary == "zh":
        return "ZH-HANT" if _is_traditional_chinese(lowered) else "ZH-HANS"
    if primary in ("no", "nn"):
        return "NB"
    return primary.upper()


def deepl_source(tag: str) -> str:
    primary = _primary(tag)
    return "NB" if primary in ("no", "nn") else primary.upper()


def google_code(tag: str) -> str:
    lowered = tag.strip().lower().replace("_", "-")
    primary = _primary(lowered)
    if primary == "zh":
        return "zh-TW" if _is_traditional_chinese(lowered) else "zh-CN"
    if lowered in ("pt-br", "pt-pt"):
        return "pt-BR" if lowered == "pt-br" else "pt-PT"
    return "no" if primary in ("nb", "nn") else primary


def azure_code(tag: str) -> str:
    lowered = tag.strip().lower().replace("_", "-")
    primary = _primary(lowered)
    if primary == "zh":
        return "zh-Hant" if _is_traditional_chinese(lowered) else "zh-Hans"
    if lowered == "pt-pt":
        return "pt-PT"
    return "nb" if primary in ("no", "nn") else primary


def libretranslate_code(tag: str) -> str:
    lowered = tag.strip().lower().replace("_", "-")
    primary = _primary(lowered)
    if primary == "zh":
        return "zh-Hant" if _is_traditional_chinese(lowered) else "zh-Hans"
    return "nb" if primary in ("no", "nn") else primary


def _normal_language(value: Any) -> str | None:
    """A language code of a service as a lowercase tag, or ``None``."""
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip().lower().replace("_", "-")[:35]


def check_endpoint(value: str) -> str:
    """Check the address of a LibreTranslate server and give it without a last ``/``. ``https`` is possible for each host. ``http`` is possible only for a host that is not public: ``localhost``, a private or loopback address, or a host name without a dot (a container name). ``ValueError`` when the address is not valid."""
    try:
        parts = urlsplit(value.strip())
        host = parts.hostname
        _port = parts.port
    except ValueError as exc:
        raise ValueError("endpoint is not a URL") from exc
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not host or parts.query or parts.fragment or parts.username or parts.password:
        raise ValueError("endpoint must be an http or https URL without a query, a fragment, or a credential")
    if scheme == "http" and not _is_local_host(host):
        raise ValueError("endpoint must use https (http is possible only for localhost, a private address, or a host name without a dot)")
    return value.strip().rstrip("/")


def _is_local_host(host: str) -> bool:
    lowered = host.lower()
    if lowered == "localhost" or lowered.endswith(".localhost") or "." not in lowered and ":" not in lowered:
        return True
    try:
        address = ipaddress.ip_address(lowered)
    except ValueError:
        return False
    return address.is_private or address.is_loopback


def _batches(texts: Sequence[str], limits: _Limits) -> list[list[str]]:
    """The texts in groups that agree with the limits of a request, in the same order. One text that is larger than the limit is a group of its own: the service then gives its error."""
    groups: list[list[str]] = []
    current: list[str] = []
    size = 0
    for text in texts:
        if current and (len(current) >= limits.texts or size + len(text) > limits.characters):
            groups.append(current)
            current, size = [], 0
        current.append(text)
        size += len(text)
    if current:
        groups.append(current)
    return groups


def _detail(response: httpx.Response, api_key: str) -> str:
    """The message of an error response, without the key, 300 characters at most."""
    message = ""
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            message = str(error.get("message") or error.get("code") or "")
        elif isinstance(error, str):
            message = error
        if not message:
            message = str(body.get("message") or body.get("detail") or "")
    if not message:
        message = response.text
    return scrub_text(" ".join(message.split()), extra=(api_key,))[:300]


def _error_code(provider: str, response: httpx.Response) -> str:
    status = response.status_code
    if status == 429 or (provider == "deepl" and status == 529):
        return "rate_limited"
    if status == 456 and provider == "deepl":
        return "quota_exceeded"
    if status == 413:
        return "too_large"
    if status == 401:
        return "auth_failed"
    if status == 403:
        # Google and Azure give 403 for a used-up quota too. DeepL and LibreTranslate give 403 only for a key that is not valid or not permitted.
        text = response.text.lower()
        if provider in ("google", "azure") and ("quota" in text or "limit" in text):
            return "quota_exceeded"
        return "auth_failed"
    if 400 <= status < 500:
        return "rejected"
    return "service_error"


class TranslationClient:
    """Sends the texts to the selected service. ``transport`` is for tests."""

    def __init__(self, config: ProviderConfig, *, transport: httpx.AsyncBaseTransport | None = None, retry_wait: float = RETRY_WAIT_SECONDS) -> None:
        if config.provider not in PROVIDERS:
            raise ValueError(f"unknown translation provider: {config.provider!r}")
        self.config = config
        self._transport = transport
        self._retry_wait = retry_wait
        if config.api_key:
            register_secret(config.api_key)

    async def translate(self, texts: Sequence[str], *, target: str, source: str | None, plain_text: str | None = None) -> list[Translated]:
        """Translate HTML texts into ``target``. ``source`` is the language of the texts, or ``None``: then the service detects it. ``plain_text`` is the text of the same object without tags, for a service that cannot detect the language of HTML. The result has one item for each text, in the same order. ``TranslationError`` when a request fails."""
        if not texts:
            return []
        out: list[Translated] = []
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS, follow_redirects=False, transport=self._transport) as client:
            if source is None and plain_text and self.config.provider == "libretranslate":
                source = await self._detect_libretranslate(client, plain_text)
            for group in _batches(texts, _LIMITS[self.config.provider]):
                out.extend(await self._translate_group(client, group, target=target, source=source))
        return out

    async def _translate_group(self, client: httpx.AsyncClient, texts: list[str], *, target: str, source: str | None) -> list[Translated]:
        url, headers, body = self._request(texts, target=target, source=source)
        response = await self._post(client, url, headers, body)
        if response.status_code != 200:
            raise TranslationError(_error_code(self.config.provider, response), _detail(response, self.config.api_key), status=response.status_code)
        try:
            data = response.json()
        except ValueError as exc:
            raise TranslationError("bad_response", "the response is not JSON", status=200) from exc
        result = self._parse(data, source=source)
        if len(result) != len(texts):
            raise TranslationError("bad_response", f"{len(texts)} texts were sent and {len(result)} translations came back", status=200)
        return result

    async def _detect_libretranslate(self, client: httpx.AsyncClient, plain_text: str) -> str | None:
        """The language that the LibreTranslate server detects for a plain text, or ``None`` when it gives none."""
        body: dict[str, Any] = {"q": plain_text[:DETECT_MAX_CHARS]}
        if self.config.api_key:
            body["api_key"] = self.config.api_key
        response = await self._post(client, f"{self.config.endpoint}/detect", {}, body)
        if response.status_code != 200:
            raise TranslationError(_error_code(self.config.provider, response), _detail(response, self.config.api_key), status=response.status_code)
        try:
            found = response.json()
        except ValueError as exc:
            raise TranslationError("bad_response", "the response is not JSON", status=200) from exc
        first = found[0] if isinstance(found, list) and found and isinstance(found[0], dict) else None
        return None if first is None else _normal_language(first.get("language"))

    async def _post(self, client: httpx.AsyncClient, url: str, headers: dict[str, str], body: dict[str, Any]) -> httpx.Response:
        response: httpx.Response | None = None
        for attempt in range(2):
            try:
                response = await client.post(url, headers=headers, json=body)
            except httpx.HTTPError as exc:
                raise TranslationError("network", scrub_text(f"{type(exc).__name__}: {exc}", extra=(self.config.api_key,))[:300]) from None
            if attempt == 0 and response.status_code in RETRY_STATUS:
                await asyncio.sleep(_retry_wait(response, self._retry_wait))
                continue
            break
        assert response is not None
        return response

    def _request(self, texts: list[str], *, target: str, source: str | None) -> tuple[str, dict[str, str], dict[str, Any]]:
        config = self.config
        if config.provider == "deepl":
            host = DEEPL_FREE_HOST if config.api_key.endswith(":fx") else DEEPL_HOST
            body: dict[str, Any] = {"text": texts, "target_lang": deepl_target(target), "tag_handling": "html"}
            if source is not None:
                body["source_lang"] = deepl_source(source)
            return f"{host}/v2/translate", {"Authorization": f"DeepL-Auth-Key {config.api_key}"}, body
        if config.provider == "google":
            body = {"q": texts, "target": google_code(target), "format": "html"}
            if source is not None:
                body["source"] = google_code(source)
            return GOOGLE_URL, {"X-Goog-Api-Key": config.api_key}, body
        if config.provider == "azure":
            inputs = []
            for text in texts:
                item: dict[str, Any] = {"text": text, "textType": "html", "targets": [{"language": azure_code(target)}]}
                if source is not None:
                    item["language"] = azure_code(source)
                inputs.append(item)
            headers = {"Ocp-Apim-Subscription-Key": config.api_key}
            if config.region:
                headers["Ocp-Apim-Subscription-Region"] = config.region
            return f"{AZURE_URL}?api-version={AZURE_API_VERSION}", headers, {"inputs": inputs}
        body = {"q": texts, "source": "auto" if source is None else libretranslate_code(source), "target": libretranslate_code(target), "format": "html"}
        if config.api_key:
            body["api_key"] = config.api_key
        return f"{config.endpoint}/translate", {}, body

    def _parse(self, data: Any, *, source: str | None) -> list[Translated]:
        provider = self.config.provider
        given = None if source is None else _normal_language(source)
        try:
            if provider == "deepl":
                return [Translated(str(item["text"]), _normal_language(item.get("detected_source_language")) or given) for item in data["translations"]]
            if provider == "google":
                return [Translated(str(item["translatedText"]), _normal_language(item.get("detectedSourceLanguage")) or given) for item in data["data"]["translations"]]
            if provider == "azure":
                return [Translated(str(item["translations"][0]["text"]), _normal_language((item.get("detectedLanguage") or {}).get("language")) or given) for item in data["value"]]
            # One text gives a string and one object; several texts give a list and a list (or one object for all).
            translated = data["translatedText"]
            if isinstance(translated, str):
                translated = [translated]
            detected = data.get("detectedLanguage")
            found = detected if isinstance(detected, list) else [detected] * len(translated)
            languages = [item.get("language") if isinstance(item, dict) else None for item in found] + [None] * len(translated)
            return [Translated(str(text), _normal_language(language) or given) for text, language in zip(translated, languages, strict=False)]
        except (KeyError, IndexError, TypeError, AttributeError) as exc:
            raise TranslationError("bad_response", f"the response of {provider} does not have the documented shape ({type(exc).__name__})", status=200) from None


def _retry_wait(response: httpx.Response, default: float) -> float:
    raw = response.headers.get("retry-after", "")
    try:
        return min(max(float(raw), 0.0), MAX_RETRY_WAIT_SECONDS)
    except ValueError:
        return default

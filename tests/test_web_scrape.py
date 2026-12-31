"""웹 fetcher fallback 체인 + thin-guard (네트워크 없이). Discourse 어댑터 자체는 project plugin claire.discourse의 시험."""

from __future__ import annotations

import pytest

from claire.ingest.fetchers import web
from claire.ingest.fetchers.base import FetchError

# --- fetch_web fallback 체인 + thin-guard ---

def _fake_adapter(name, result):
    """A web adapter that gives ``result`` = (title, text, links[, anchors, images]) or None."""
    from claire.ingest.fetchers.base import BaseWebAdapter, WebAdapterResult

    class _Adapter(BaseWebAdapter):
        @classmethod
        def name(cls):
            return name

        @classmethod
        def try_fetch(cls, url, **kwargs):
            if result is None:
                return None
            title, text, links, *rest = result
            return WebAdapterResult(title=title, text=text, links=links, anchors=rest[0] if rest else {}, images=rest[1] if len(rest) > 1 else [])

    return _Adapter


def _patch_chain(monkeypatch, *, static=("T", "", [], {}, None, None, []),
                 law=None, discourse=None, scrapling=(None, "", [], {}, []),
                 cdp=(None, "", [], {}, [])):
    """The web chain with fake adapter entries: a site adapter for law.go.kr (priority 20) and a general adapter "discourse" (priority 30)."""
    from claire.ingest.registry import Entry, registry

    monkeypatch.setattr(web, "_fetch_static", lambda url: static)
    monkeypatch.setattr(web, "_fetch_scrapling", lambda url: scrapling)
    monkeypatch.setattr(web, "_fetch_cdp", lambda url: cdp)
    entries = [
        Entry("web_adapter", "law", 20, ("law.go.kr", "*.law.go.kr"), _fake_adapter("law", law), "claire.law_go_kr"),
        Entry("web_adapter", "discourse", 30, ("*",), _fake_adapter("discourse", discourse), "claire.discourse"),
    ]
    monkeypatch.setattr(registry, "_core", [])
    monkeypatch.setattr(registry, "_plugin_entries_fn", lambda: entries)


def test_static_rich_used_directly(monkeypatch):
    body = "x" * 500
    _patch_chain(monkeypatch, static=("Title", body, ["https://a"], {}, None, None, []))
    doc = web.fetch_web("https://example.com/post")
    assert doc.title == "Title"
    assert len(doc.raw_text) == 500
    assert doc.meta["fetch_via"] == "static"


def test_canonical_uses_effective_url(monkeypatch):
    """dedup 핵심: 서버 redirect 이후 도달 URL(resp.url)로 canonical 을 잡는다.

    입력은 추적파라미터·www 가 붙은 형태지만 effective 가 깨끗한 정규형이면
    그쪽으로 수렴 → 다른 입구로 들어온 같은 글이 같은 canonical 을 얻는다.
    """
    body = "x" * 500
    eff = "https://example.com/real-article"
    _patch_chain(monkeypatch, static=("T", body, [], {}, None, eff, []))
    doc = web.fetch_web("https://www.example.com/r?utm_source=tw&fbclid=123")
    assert doc.canonical_url == "https://example.com/real-article"
    assert doc.meta["effective_url"] == eff


def test_canonical_falls_back_to_input_when_no_effective(monkeypatch):
    """static 이 effective 를 못 주면(scrapling 으로 본문 확보 등) 입력 url 로 폴백."""
    rich = "y" * 400
    _patch_chain(monkeypatch,
                 static=(None, "", [], {}, "http 403", None, []),
                 scrapling=("스텔스 제목", rich, [], {}, []))
    doc = web.fetch_web("https://openai.com/index/foo/")
    assert doc.meta["fetch_via"] == "scrapling"
    # 입력 url 폴백이되 canonicalize 는 적용(끝슬래시 제거).
    assert doc.canonical_url == "https://openai.com/index/foo"


def test_law_escalation_when_static_thin(monkeypatch):
    rich = "제1조(목적) 이 법은 인공지능의 발전을 규정한다. " * 30  # >300
    _patch_chain(monkeypatch,
                 static=("인공지능기본법", "짧음", [], {}, None, None, []),
                 law=("인공지능 발전과 신뢰 기반 조성 등에 관한 기본법", rich, ["https://ref.go.kr"], {}, []))
    doc = web.fetch_web("https://www.law.go.kr/법령/인공지능발전과신뢰기반조성등에관한기본법")
    assert doc.meta["fetch_via"] == "law"
    assert doc.title == "인공지능 발전과 신뢰 기반 조성 등에 관한 기본법"
    assert len(doc.raw_text) >= 300
    assert "ref.go.kr" in doc.meta["links"][0]


def test_discourse_escalation_when_static_thin(monkeypatch):
    rich = "본문 " * 200  # >300
    _patch_chain(monkeypatch,
                 static=("제목만", "짧음", [], {}, None, None, []),
                 discourse=("디스코스 제목", rich, ["https://ref"]))
    doc = web.fetch_web("https://discuss.pytorch.kr/t/foo/1")
    assert doc.meta["fetch_via"] == "discourse"
    assert len(doc.raw_text) >= 300
    assert "ref" in doc.meta["links"][0]


def test_cdp_escalation_when_others_thin(monkeypatch):
    rich = "y" * 400
    _patch_chain(monkeypatch,
                 static=("t", "tiny", [], {}, None, None, []),
                 discourse=None,
                 cdp=("cdp title", rich, [], {}, []))
    doc = web.fetch_web("https://js-only.example/app")
    assert doc.meta["fetch_via"] == "cdp"
    assert len(doc.raw_text) == 400


def test_thin_guard_raises_when_all_fail(monkeypatch):
    # static 빈약 + discourse 없음 + cdp 빈 → 실패(제목만 적재 방지)
    _patch_chain(monkeypatch,
                 static=("제목만 있음", "73자정도의짧은본문", [], {}, None, None, []),
                 discourse=None, cdp=(None, "", [], {}, []))
    with pytest.raises(FetchError):
        web.fetch_web("https://discuss.pytorch.kr/t/thin/999")


def test_static_bot_challenge_escalates_to_scrapling(monkeypatch):
    """static 이 300자 이상의 Cloudflare 챌린지 텍스트를 받아와도 가드가 거절하고 scrapling 으로 에스컬레이션."""
    cf_challenge = "Just a moment... Checking your browser before accessing. DDoS protection by Cloudflare. " * 5
    rich_content = "실제 스텔스로 가져온 유익한 본문 콘텐츠입니다. " * 30
    _patch_chain(monkeypatch,
                 static=("Just a moment...", cf_challenge, [], {}, None, None, []),
                 scrapling=("정상 기사 제목", rich_content, [], {}, []))
    doc = web.fetch_web("https://protected-site.example/article")
    assert doc.meta["fetch_via"] == "scrapling"
    assert doc.title == "정상 기사 제목"
    assert "유익한 본문 콘텐츠" in doc.raw_text


def test_content_guard_raises_when_all_fail_challenge(monkeypatch):
    """모든 단계에서 봇 챌린지 또는 차단 페이지가 반환되면 FetchError 로 실패 처리."""
    cf_challenge = "Just a moment... DDoS protection by Cloudflare. " * 10
    _patch_chain(monkeypatch,
                 static=("Just a moment...", cf_challenge, [], {}, None, None, []),
                 discourse=None,
                 scrapling=("Just a moment...", cf_challenge, [], {}, []),
                 cdp=("Just a moment...", cf_challenge, [], {}, []))
    with pytest.raises(FetchError) as exc_info:
        web.fetch_web("https://blocked.example/post")
    assert "blocked: bot_challenge" in str(exc_info.value)


def test_min_content_threshold_separates_measured_data():
    # 측정 근거: 정상 최소 ~1296, 실패 73~111 → 300 이 그 사이
    assert 111 < web.MIN_CONTENT < 1296


# --- 본문 이미지 수집(휴리스틱) ---

def test_extract_images_keeps_content_drops_noise():
    """다이어그램/스크린샷 같은 콘텐츠 이미지는 남기고 로고·아이콘·아바타·1x1 추적픽셀은 거른다."""
    html = (
        '<html><head>'
        '<meta property="og:image" content="https://cdn.example.com/hero.png">'
        '</head><body>'
        '<nav><img src="https://cdn.example.com/logo.svg" alt="logo"></nav>'
        '<article>'
        '<p>본문</p>'
        '<figure><img src="/img/diagram.png" alt="아키텍처 다이어그램">'
        '<figcaption>그림 1. 전체 구조</figcaption></figure>'
        '<img src="https://cdn.example.com/avatar.jpg" alt="user avatar">'
        '<img src="https://t.example.com/pixel.gif" width="1" height="1">'
        '<img src="https://cdn.example.com/icon-share.png" alt="share">'
        '<img src="https://cdn.example.com/screenshot.png" alt="실행 화면" '
        'width="800" height="600">'
        '</article></body></html>'
    )
    _, _, _, _, _, images = web._extract_html(html, base_url="https://example.com/post")
    urls = [im["url"] for im in images]
    # 상대경로는 절대경로화 + 콘텐츠 이미지 보존
    assert "https://example.com/img/diagram.png" in urls
    assert "https://cdn.example.com/screenshot.png" in urls
    assert "https://cdn.example.com/hero.png" in urls          # og:image 대표
    # 잡음 제거
    assert all("logo" not in u for u in urls)        # nav 안(제거) + logo 패턴
    assert all("avatar" not in u for u in urls)
    assert all("pixel" not in u for u in urls)       # 1x1 추적픽셀
    assert all("icon" not in u for u in urls)
    # 캡션/alt 보존(LLM 배치 단서)
    diagram = next(im for im in images if im["url"].endswith("diagram.png"))
    assert diagram["alt"] == "아키텍처 다이어그램"
    assert "전체 구조" in diagram["caption"]


def test_fetch_web_carries_images_into_meta(monkeypatch):
    body = "본문 " * 200
    imgs = [{"url": "https://x/d.png", "alt": "도식", "caption": ""}]
    _patch_chain(monkeypatch, static=("T", body, [], {}, None, None, imgs))
    doc = web.fetch_web("https://example.com/post")
    assert doc.meta["images"] == imgs


def test_fetch_web_delegates_to_fetch_video_on_media_response(monkeypatch):
    from unittest.mock import MagicMock
    from claire.ingest.fetchers.web import FetchStaticResult
    from claire.ontology.base import Document
    import claire.ingest.fetchers.video as videomod

    mock_doc = Document(
        url="https://example.com/api/get-recording?id=123",
        title="Recorded Video",
        raw_text="[영상 자막]\n녹화본 전사 내용",
        source_type="video",
    )
    mock_fetch_video = MagicMock(return_value=mock_doc)
    monkeypatch.setattr(videomod, "fetch_video", mock_fetch_video)

    static_res = FetchStaticResult(None, "", [], {}, None, "https://example.com/api/get-recording?id=123", [], False, {}, doc_type="video")
    monkeypatch.setattr(web, "_fetch_static", lambda _u: static_res)

    doc = web.fetch_web("https://example.com/api/get-recording?id=123")
    assert doc.source_type == "video"
    assert doc.title == "Recorded Video"
    mock_fetch_video.assert_called_once_with("https://example.com/api/get-recording?id=123", full_content=False)



# --- page data of web frameworks (Next.js, Nuxt, Apollo, Redux, JSON-LD) ---

_FRAME = "이 사이트의 평가 제도와 신고 절차를 설명하는 안내문입니다. " * 12
_TITLE = "빈의 건축 이야기"
_SENTENCE = "오토 바그너는 빈 분리파의 스승이다. "
_ARTICLE = "<p>" + _SENTENCE * 30 + '</p><img src="https://img.example.com/photo/wagner.jpg" width="1200" height="800"/><p><a href="https://museum.example.org/wagner">박물관</a> 끝 문장.</p>'
_OTHER = "<p>" + "다른 기사의 본문은 이 페이지의 본문이 아니다. " * 40 + "</p>"


def _json(value) -> str:
    import json

    return json.dumps(value, ensure_ascii=False).replace("<", "\\u003c")


def _page(scripts: str, *, dom_body: str = "") -> str:
    return (
        f'<html><head><title>사이트 : 리뷰</title><meta property="og:title" content="{_TITLE}"/></head>'
        f'<body><div id="app"><section class="pop-wrap">{_FRAME}</section>{dom_body}</div>{scripts}</body></html>'
    )


def _next_pages_router() -> str:
    data = {"props": {"pageProps": {"data": {"review": {"id": 1, "title": _TITLE, "contents": _ARTICLE}}, "related": [{"title": "다른 기사", "contents": _OTHER}]}}, "page": "/review/[id]"}
    return f'<script id="__NEXT_DATA__" type="application/json">{_json(data)}</script>'


def _next_app_router() -> str:
    """The stream of the App Router: the long text is a text row (`T` with its byte length), the object refers to it."""
    stream = f'0:{{"post":{{"title":"{_TITLE}","html":"$1a"}},"related":[{{"title":"다른 기사","html":"$1b"}}]}}\n1a:T{len(_ARTICLE.encode()):x},{_ARTICLE}1b:T{len(_OTHER.encode()):x},{_OTHER}'
    half = len(stream) // 2
    return "".join(f"<script>self.__next_f.push([1,{_json(part)}])</script>" for part in (stream[:half], stream[half:]))


def _nuxt3() -> str:
    """devalue form: each value refers to other items by index."""
    data = [["ShallowReactive", 1], {"data": 2}, {"post": 3, "related": 7}, {"title": 4, "body": 5}, _TITLE, {"html": 6}, _ARTICLE, [8], {"title": 9, "body": 10}, "다른 기사", {"html": 11}, _OTHER]
    return f'<script type="application/json" id="__NUXT_DATA__">{_json(data)}</script><script>window.__NUXT__={{}};window.__NUXT__.config={{public:{{}}}}</script>'


def _nuxt2() -> str:
    """A function call with JavaScript literals: bare keys, parameters, `void 0`."""
    return f"<script>window.__NUXT__=(function(a,b,c){{return {{layout:\"default\",data:[{{detail:{{title:b,content:c,image:a,count:3}},related:[{{title:\"다른 기사\",content:{_json(_OTHER)}}}]}}],error:a,serverRendered:true}}}}(void 0,{_json(_TITLE)},{_json(_ARTICLE)}));</script>"


def _apollo() -> str:
    state = {"ROOT_QUERY": {"post": {"__ref": "Post:1"}}, "Post:1": {"__typename": "Post", "title": _TITLE, "body": _ARTICLE}, "Post:2": {"__typename": "Post", "title": "다른 기사", "body": _OTHER}}
    return f"<script>window.__APOLLO_STATE__={_json(state)};</script>"


def _redux_json_parse() -> str:
    state = {"article": {"current": {"headline": _TITLE, "content": _ARTICLE}}}
    return f"<script>window.__PRELOADED_STATE__ = JSON.parse({_json(_json(state))});</script>"


def _json_ld() -> str:
    """Only `articleBody` is a body: the long `description` of the same object is not."""
    data = {"@context": "https://schema.org", "@type": "NewsArticle", "headline": _TITLE, "description": "요약문은 본문이 아니다. " * 200, "articleBody": _ARTICLE}
    return f'<script type="application/ld+json">{_json(data)}</script>'


def _static_only(monkeypatch, html: str) -> None:
    """The web chain with the HTTP response ``html`` and no later step: only the static step can give the text."""
    from types import SimpleNamespace

    from claire.ingest.registry import registry

    response = SimpleNamespace(status_code=200, headers={"content-type": "text/html; charset=utf-8"}, content=html.encode(), text=html, url="https://news.example.com/review/1")
    monkeypatch.setattr("claire.ingest.fetchers.http.SafeHttpClient.get", lambda self, url, **kwargs: response)
    monkeypatch.setattr(web, "_fetch_scrapling", lambda url: (None, "", [], {}, []))
    monkeypatch.setattr(web, "_fetch_cdp", lambda url: (None, "", [], {}, []))
    monkeypatch.setattr(registry, "_core", [])
    monkeypatch.setattr(registry, "_plugin_entries_fn", lambda: [])


@pytest.mark.parametrize("scripts", [_next_pages_router, _next_app_router, _nuxt3, _nuxt2, _apollo, _redux_json_parse, _json_ld])
def test_fetch_web_reads_body_from_page_data(monkeypatch, scripts):
    """A page that has the article only in its page data: the static step gives the article, its image, and its link, and no other item."""
    _static_only(monkeypatch, _page(scripts()))

    doc = web.fetch_web("https://news.example.com/review/1", full_content=True)

    assert doc.meta["fetch_via"] == "static"
    assert doc.title == _TITLE
    assert doc.raw_text.startswith(_SENTENCE.strip())
    assert "끝 문장." in doc.raw_text
    assert "다른 기사의 본문" not in doc.raw_text
    assert "요약문은 본문이 아니다" not in doc.raw_text
    assert "https://museum.example.org/wagner" in doc.meta["links"]
    assert "https://img.example.com/photo/wagner.jpg" in [image["url"] for image in doc.meta["images"]]


def test_fetch_web_keeps_dom_body_of_page_with_page_data(monkeypatch):
    """A page that also has the article in the server HTML: the page data adds nothing."""
    _static_only(monkeypatch, _page(_next_pages_router(), dom_body=f"<article>{_ARTICLE}</article>"))

    doc = web.fetch_web("https://news.example.com/review/1", full_content=True)

    assert doc.raw_text.count(_SENTENCE.strip()) == 30


# --- lazy-load image placeholders, 1-hop same-origin iframe follow, CDP child-frame fallback ---


def test_collect_images_prefers_lazy_attr_over_placeholder_src():
    html = (
        "<html><body><article>"
        '<img src="https://postfiles.pstatic.net/img1.jpg?type=w80_blur" '
        'data-lazy-src="https://postfiles.pstatic.net/img1.jpg?type=w966" alt="main photo">'
        '<img src="data:image/gif;base64,R0lGODlhAQABAAAAACw=" '
        'data-src="https://cdn.example.com/diagram.png" alt="diagram">'
        '<img src="https://cdn.example.com/loading.gif" '
        'data-original="https://cdn.example.com/chart.png" alt="chart">'
        '<img src="https://cdn.example.com/real.png" '
        'data-lazy-src="https://cdn.example.com/ignored-lazy.png" alt="real">'
        '<img src="https://cdn.example.com/spacer.png" '
        'data-lazy-src="https://cdn.example.com/img2.jpg?type=w80_blur" '
        'data-original="https://cdn.example.com/fallback-real.png" alt="fallback">'
        "</article></body></html>"
    )
    _, _, _, _, _, images = web._extract_html(html, base_url="https://blog.example.com/post")
    urls = [im["url"] for im in images]
    assert "https://postfiles.pstatic.net/img1.jpg?type=w966" in urls
    assert all("w80_blur" not in u for u in urls)
    assert "https://cdn.example.com/diagram.png" in urls
    assert "https://cdn.example.com/chart.png" in urls
    assert "https://cdn.example.com/real.png" in urls
    assert "https://cdn.example.com/ignored-lazy.png" not in urls
    assert "https://cdn.example.com/fallback-real.png" in urls


def test_fetch_static_follows_single_same_origin_iframe_and_keeps_effective_url(monkeypatch):
    from types import SimpleNamespace

    landing_url = "https://blog.example.com/user/123"
    iframe_url = "https://blog.example.com/PostView.nhn?blogId=user&logNo=123"
    outer_html = (
        "<html><head><title>Outer Blog Title</title></head>"
        '<body><iframe id="mainFrame" src="/PostView.nhn?blogId=user&logNo=123"></iframe>'
        '<iframe id="adBox" src="https://ads.example.net/banner"></iframe></body></html>'
    )
    rich_body = "Actual article content inside iframe. " * 20
    iframe_html = (
        "<html><head><title>Short</title></head>"
        f'<body><article><p>{rich_body}</p><a href="https://ref.example.org/doc">Ref</a>'
        '<img src="https://cdn.example.com/figure.png" width="800" height="600"></article></body></html>'
    )
    responses = {
        landing_url: SimpleNamespace(status_code=200, headers={"content-type": "text/html"}, content=outer_html.encode(), text=outer_html, url=landing_url),
        iframe_url: SimpleNamespace(status_code=200, headers={"content-type": "text/html"}, content=iframe_html.encode(), text=iframe_html, url=iframe_url),
    }
    calls: list[str] = []

    def fake_get(self, url, **kwargs):
        calls.append(url)
        return responses[url]

    monkeypatch.setattr("claire.ingest.fetchers.http.SafeHttpClient.get", fake_get)

    res = web._fetch_static(landing_url)
    title, text, links, anchors, err, effective_url, images, is_pdf = res
    assert calls == [landing_url, iframe_url]
    assert effective_url == landing_url
    assert title == "Outer Blog Title"
    assert "Actual article content inside iframe." in text
    assert "https://ref.example.org/doc" in links
    assert anchors["https://ref.example.org/doc"] == "Ref"
    assert any(im["url"] == "https://cdn.example.com/figure.png" for im in images)
    assert err is None
    assert is_pdf is False


def test_fetch_static_ignores_cross_origin_iframe(monkeypatch):
    from types import SimpleNamespace

    landing_url = "https://blog.example.com/post/1"
    outer_html = (
        "<html><head><title>Shell</title></head>"
        '<body><iframe id="mainFrame" src="https://other.example.org/embed/1"></iframe></body></html>'
    )
    calls: list[str] = []

    def fake_get(self, url, **kwargs):
        calls.append(url)
        return SimpleNamespace(status_code=200, headers={"content-type": "text/html"}, content=outer_html.encode(), text=outer_html, url=landing_url)

    monkeypatch.setattr("claire.ingest.fetchers.http.SafeHttpClient.get", fake_get)

    res = web._fetch_static(landing_url)
    assert calls == [landing_url]
    assert res[5] == landing_url
    assert res[0] == "Shell"


def test_fetch_static_reraises_blocked_address_from_iframe(monkeypatch):
    from types import SimpleNamespace

    from claire.ingest.fetchers.http import BlockedAddressError

    landing_url = "https://blog.example.com/post/1"
    iframe_url = "https://blog.example.com/internal-redirect"
    outer_html = (
        "<html><head><title>Shell</title></head>"
        '<body><iframe src="/internal-redirect"></iframe></body></html>'
    )

    def fake_get(self, url, **kwargs):
        if url == iframe_url:
            raise BlockedAddressError("SSRF policy violation: blocked")
        return SimpleNamespace(status_code=200, headers={"content-type": "text/html"}, content=outer_html.encode(), text=outer_html, url=landing_url)

    monkeypatch.setattr("claire.ingest.fetchers.http.SafeHttpClient.get", fake_get)

    with pytest.raises(BlockedAddressError, match="SSRF policy violation"):
        web._fetch_static(landing_url)


def test_render_html_cdp_uses_best_child_frame_fallback(monkeypatch):
    from types import SimpleNamespace

    patchright_sync = pytest.importorskip("patchright.sync_api")
    from claire.ingest.fetchers import http as http_mod

    monkeypatch.setattr(http_mod, "_policy_from_settings", lambda *_a, **_k: (False, []))
    monkeypatch.setattr(http_mod, "check_url_safety", lambda *a, **k: None)
    monkeypatch.setattr(web, "_system_chromium_executable", lambda: None)

    main_html = "<html><head><title>Main Frame Title</title></head><body><div>tiny</div></body></html>"
    ad_html = "<html><body>" + ("Ad tracker noise. " * 200) + "</body></html>"
    cross_html = "<html><body>" + ("Cross origin embed text. " * 150) + "</body></html>"
    same_origin_html = "<html><head></head><body><article>" + ("Same origin article body. " * 40) + "</article></body></html>"

    class _FakeFrame:
        def __init__(self, url: str, html: str) -> None:
            self.url = url
            self._html = html

        def content(self) -> str:
            return self._html

    main_frame = _FakeFrame("https://blog.naver.com/user/1", main_html)
    frames = [
        main_frame,
        _FakeFrame("about:blank", "<html><body>" + ("blank " * 200) + "</body></html>"),
        _FakeFrame("https://googleads.g.doubleclick.net/pagead/ads", ad_html),
        _FakeFrame("https://other.example.org/widget", cross_html),
        _FakeFrame("https://blog.naver.com/PostView.naver?blogId=user&logNo=1", same_origin_html),
    ]

    class _FakePage:
        def __init__(self) -> None:
            self.main_frame = main_frame
            self.frames = frames

        def route(self, pattern, handler) -> None:
            return None

        def goto(self, url, **kwargs) -> None:
            return None

        def wait_for_timeout(self, ms) -> None:
            return None

        def content(self) -> str:
            return main_html

    class _FakeContext:
        def route(self, pattern, handler) -> None:
            return None

        def new_page(self) -> _FakePage:
            return _FakePage()

        def close(self) -> None:
            return None

    class _FakeBrowser:
        def new_context(self, **kwargs) -> _FakeContext:
            return _FakeContext()

        def close(self) -> None:
            return None

    class _FakePlaywrightCtx:
        def __enter__(self):
            return SimpleNamespace(chromium=SimpleNamespace(launch=lambda **kw: _FakeBrowser()))

        def __exit__(self, *args) -> bool:
            return False

    monkeypatch.setattr(patchright_sync, "sync_playwright", lambda: _FakePlaywrightCtx())

    rendered = web.render_html_cdp("https://blog.naver.com/user/1", wait_seconds=0)
    title, text = web._extract_html(rendered, base_url="https://blog.naver.com/user/1")[:2]
    assert "Same origin article body." in text
    assert "Cross origin embed text." not in text
    assert "Ad tracker noise." not in text
    assert title == "Main Frame Title"

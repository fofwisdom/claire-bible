"""SSRF 방지 및 온프레미스 사설망 접근 제어 단위 테스트."""

from __future__ import annotations

import socket
import pytest

from claire.ingest.fetchers.base import FetchError
from claire.ingest.fetchers.http import (
    SafeHttpClient,
    check_ip_safety,
    is_safe_ip,
)


def test_public_ip_is_allowed_by_default():
    # 공인 IP: Cloudflare DNS (1.1.1.1), Google DNS (8.8.8.8)
    safe, reason = check_ip_safety("1.1.1.1", allow_private=False)
    assert safe is True
    assert reason is None

    safe, reason = check_ip_safety("8.8.8.8", allow_private=False)
    assert safe is True
    assert is_safe_ip("8.8.8.8") is True


def test_private_ips_blocked_by_default():
    # 기본 모드: 사설 IP 대역 차단
    for private_ip in ("10.0.0.1", "172.16.5.10", "192.168.1.1", "127.0.0.1", "100.64.0.1"):
        safe, reason = check_ip_safety(private_ip, allow_private=False)
        assert safe is False
        assert "blocked" in reason
        assert is_safe_ip(private_ip) is False


def test_private_ips_allowed_in_onpremise_mode():
    # 온프레미스 모드 (allow_private=True): 사설 IP 수집 허용
    for private_ip in ("10.10.20.5", "172.20.1.50", "192.168.0.100", "100.64.1.2", "fd00::5"):
        safe, reason = check_ip_safety(private_ip, allow_private=True)
        assert safe is True
        assert reason is None


def test_loopback_needs_an_allowlist_entry_also_in_onpremise_mode():
    # SSRF-5: CLAIRE_ALLOW_PRIVATE_NETWORKS=true does not permit loopback; an explicit allowlist entry does.
    for loopback in ("127.0.0.1", "127.8.9.10", "::1", "::ffff:127.0.0.1"):
        safe, reason = check_ip_safety(loopback, allow_private=True)
        assert safe is False and reason is not None and "Loopback" in reason, loopback
    assert check_ip_safety("127.0.0.1", allow_private=True, allowlist=["127.0.0.1"]) == (True, None)
    assert check_ip_safety("127.0.0.1", allow_private=False, allowlist=["localhost"], hostname="localhost") == (True, None)


def test_mapped_ipv6_and_cloud_metadata_are_blocked_in_every_mode():
    # SSRF-5: IPv4-mapped IPv6 is checked as its IPv4 address; metadata addresses stay blocked also with an allowlist entry.
    for address in ("::ffff:169.254.169.254", "fd00:ec2::254", "100.100.100.200", "::ffff:100.100.100.200"):
        for allowlist in ([], ["fd00::/8", "100.64.0.0/10", "0.0.0.0/0", "::/0"]):
            safe, reason = check_ip_safety(address, allow_private=True, allowlist=allowlist)
            assert safe is False and reason is not None and "strictly denied" in reason, (address, allowlist)
    safe, reason = check_ip_safety("::ffff:10.0.0.1", allow_private=False)
    assert safe is False and reason is not None and "blocked" in reason
    assert check_ip_safety("::ffff:10.0.0.1", allow_private=True) == (True, None)


def test_cloud_metadata_imds_strictly_blocked_even_in_onpremise_mode():
    # AWS/GCP/Azure/OpenStack IMDS 및 링크로컬: allow_private=True 여도 절대 차단
    for prohibited in ("169.254.169.254", "169.254.1.1", "224.0.0.1", "255.255.255.255", "0.0.0.0"):
        safe, reason = check_ip_safety(prohibited, allow_private=True)
        assert safe is False
        assert "strictly denied" in reason


def test_allowlist_permits_specific_cidr_only():
    # allow_private=False 이지만 특정 사내망 CIDR(10.20.0.0/16)만 화이트리스트 지정
    allowlist = ["10.20.0.0/16", "192.168.100.5"]
    
    # allowlist 범위 내 IP -> 허용
    safe, _ = check_ip_safety("10.20.1.5", allow_private=False, allowlist=allowlist)
    assert safe is True
    safe, _ = check_ip_safety("192.168.100.5", allow_private=False, allowlist=allowlist)
    assert safe is True

    # allowlist 외의 다른 사설망 IP -> 차단
    safe, reason = check_ip_safety("10.30.1.5", allow_private=False, allowlist=allowlist)
    assert safe is False
    assert "blocked" in reason

    safe, reason = check_ip_safety("192.168.1.1", allow_private=False, allowlist=allowlist)
    assert safe is False


def test_allowlist_permits_specific_domain_name():
    allowlist = ["wiki.internal.corp", "*.corp.local"]

    # 도메인 일치 시 허용
    safe, _ = check_ip_safety("10.5.5.5", allow_private=False, allowlist=allowlist, hostname="wiki.internal.corp")
    assert safe is True

    safe, _ = check_ip_safety("10.5.5.5", allow_private=False, allowlist=allowlist, hostname="jira.corp.local")
    assert safe is True

    # 미등록 도메인의 사설 IP -> 차단
    safe, reason = check_ip_safety("10.5.5.5", allow_private=False, allowlist=allowlist, hostname="other.corp")
    assert safe is False


def test_safe_http_client_blocks_imds_with_fetch_error(monkeypatch):
    client = SafeHttpClient(allow_private_networks=True)
    
    # 169.254.169.254 로 해석되도록 getaddrinfo 모의
    monkeypatch.setattr(
        socket, "getaddrinfo",
        lambda host, port: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 80))]
    )
    
    with pytest.raises(FetchError) as exc_info:
        client.get("http://169.254.169.254/latest/meta-data/")
    assert "strictly denied" in str(exc_info.value)


def test_safe_http_client_allows_private_ip_when_enabled(monkeypatch):
    client = SafeHttpClient(allow_private_networks=True)
    
    # 10.10.20.5 로 해석
    monkeypatch.setattr(
        socket, "getaddrinfo",
        lambda host, port: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.10.20.5", 80))]
    )
    
    # _resolve_and_check 가 FetchError 를 던지지 않고 정상 통과하는지 검증
    client._resolve_and_check("http://internal-wiki.corp/page")


# Redirect hops: each hop gets the private network check (guarded_client).

_ADDRESSES = {"public.example": "93.184.216.34", "internal.example": "10.0.0.7", "metadata.example": "169.254.169.254"}


def _fake_getaddrinfo(host, port, *args, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (_ADDRESSES[host], 80))]


def _redirecting_transport(seen: list[str], target: str):
    import httpx

    def handler(request):
        seen.append(str(request.url))
        if request.url.host == "public.example":
            return httpx.Response(302, headers={"Location": target})
        return httpx.Response(200, text="internal data")

    return httpx.MockTransport(handler)


def test_guarded_client_refuses_redirect_to_private_address(monkeypatch):
    from claire.ingest.fetchers.http import guarded_client

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)
    seen: list[str] = []
    with guarded_client(follow_redirects=True, allow_private_networks=False, private_network_allowlist="", transport=_redirecting_transport(seen, "http://internal.example/secret")) as client:
        with pytest.raises(FetchError, match="SSRF policy violation"):
            client.get("http://public.example/start")
    assert seen == ["http://public.example/start"]


def test_guarded_client_follows_redirect_to_private_address_when_allowed(monkeypatch):
    from claire.ingest.fetchers.http import guarded_client

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)
    seen: list[str] = []
    with guarded_client(follow_redirects=True, allow_private_networks=True, private_network_allowlist="", transport=_redirecting_transport(seen, "http://internal.example/page")) as client:
        resp = client.get("http://public.example/start")
    assert resp.text == "internal data"
    assert seen == ["http://public.example/start", "http://internal.example/page"]


def test_guarded_client_refuses_metadata_redirect_even_when_private_allowed(monkeypatch):
    from claire.ingest.fetchers.http import guarded_client

    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)
    seen: list[str] = []
    with guarded_client(follow_redirects=True, allow_private_networks=True, private_network_allowlist="", transport=_redirecting_transport(seen, "http://metadata.example/latest/meta-data/")) as client:
        with pytest.raises(FetchError, match="strictly denied"):
            client.get("http://public.example/start")
    assert seen == ["http://public.example/start"]


def test_safe_http_client_checks_each_redirect_hop(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo)
    seen: list[str] = []
    client = SafeHttpClient(allow_private_networks=False, private_network_allowlist="")
    with pytest.raises(FetchError, match="SSRF policy violation"):
        client.get("http://public.example/start", transport=_redirecting_transport(seen, "http://internal.example/secret"))
    assert seen == ["http://public.example/start"]


@pytest.mark.parametrize(
    "prohibited_ip",
    [
        "64:ff9b::169.254.169.254",
        "64:ff9b::127.0.0.1",
        "64:ff9b:1::1",
        "::169.254.169.254",
        "::ffff:0:169.254.169.254",
        "2002:a9fe:a9fe::1",
        "2001::1",
        "fec0::1",
        "100::1",
        "198.18.0.1",
        "2001:2::1",
        "192.0.0.1",
        "240.0.0.1",
        "2001:db8::1",
    ],
)
def test_nat64_and_special_prohibited_networks_blocked(prohibited_ip: str):
    for allow_private in (False, True):
        safe, reason = check_ip_safety(prohibited_ip, allow_private=allow_private)
        assert safe is False and reason is not None and "strictly denied" in reason, (prohibited_ip, allow_private)

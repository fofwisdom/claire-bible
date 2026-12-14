"""The in-memory limit of the public registration paths (``oauth._check_public_rate_limit``: ``/oauth/register``, ``/oauth/device_authorization``, ``/api/v1/apps``).

Security review RATE-2 and RATE-3: an IPv6 client counts as its /64, an expired key goes, and the map has a bound.
"""

from __future__ import annotations

from collections import OrderedDict

import pytest

from claire.api import server  # noqa: F401  (load the API modules in the order of the server: oauth alone has an import cycle with accounts_routes)
from claire.api import oauth


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    fake = _Clock()
    monkeypatch.setattr(oauth, "_PUBLIC_ENDPOINT_WINDOWS", OrderedDict())
    monkeypatch.setattr(oauth, "_public_endpoint_last_sweep", fake.now)
    monkeypatch.setattr(oauth.time, "monotonic", fake)
    return fake


def test_ipv6_addresses_of_one_64_share_one_window(clock: _Clock) -> None:
    assert oauth._check_public_rate_limit("dcr", "2001:db8:5:6::1", 2)
    assert oauth._check_public_rate_limit("dcr", "2001:db8:5:6:ffff::2", 2)
    assert not oauth._check_public_rate_limit("dcr", "2001:db8:5:6::3", 2)
    assert oauth._check_public_rate_limit("dcr", "2001:db8:5:7::1", 2)
    # Another bucket has its own window.
    assert oauth._check_public_rate_limit("device_auth", "2001:db8:5:6::1", 2)
    assert set(oauth._PUBLIC_ENDPOINT_WINDOWS) == {"dcr:2001:db8:5:6::/64", "dcr:2001:db8:5:7::/64", "device_auth:2001:db8:5:6::/64"}


def test_expired_keys_are_removed(clock: _Clock) -> None:
    for i in range(50):
        assert oauth._check_public_rate_limit("mastodon_apps", f"198.51.100.{i}", 60)
    assert len(oauth._PUBLIC_ENDPOINT_WINDOWS) == 50
    clock.now += oauth._DCR_RATE_LIMIT_WINDOW_SECONDS + 1
    assert oauth._check_public_rate_limit("mastodon_apps", "203.0.113.1", 60)
    assert list(oauth._PUBLIC_ENDPOINT_WINDOWS) == ["mastodon_apps:203.0.113.1"]


def test_the_map_has_a_bound_and_drops_the_least_recently_used_key(clock: _Clock, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(oauth, "_PUBLIC_ENDPOINT_MAX_KEYS", 3)
    for i in range(3):
        assert oauth._check_public_rate_limit("dcr", f"198.51.100.{i}", 1)
    # The first key is used again (and refused), so it becomes the most recently used key.
    assert not oauth._check_public_rate_limit("dcr", "198.51.100.0", 1)
    assert oauth._check_public_rate_limit("dcr", "198.51.100.3", 1)
    assert list(oauth._PUBLIC_ENDPOINT_WINDOWS) == ["dcr:198.51.100.2", "dcr:198.51.100.0", "dcr:198.51.100.3"]
    for i in range(4, 6):
        assert oauth._check_public_rate_limit("dcr", f"198.51.100.{i}", 1)
        assert len(oauth._PUBLIC_ENDPOINT_WINDOWS) == 3
    assert list(oauth._PUBLIC_ENDPOINT_WINDOWS) == ["dcr:198.51.100.3", "dcr:198.51.100.4", "dcr:198.51.100.5"]

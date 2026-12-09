"""Shared fixtures for Python end-to-end tests in e2e/."""

from __future__ import annotations

import os

import pytest

import claire_bible.bootstrap

os.environ.setdefault("CLAIRE_IGNORE_DOTENV", "1")
claire_bible.bootstrap.configure()


@pytest.fixture(autouse=True)
def _ignore_checkout_dotenv(monkeypatch: pytest.MonkeyPatch) -> None:
    """Prevent tests from reading the checkout .env file unless a test opts out."""
    monkeypatch.setenv("CLAIRE_IGNORE_DOTENV", "1")


@pytest.fixture(autouse=True)
def _configure_claire_bible_ports() -> None:
    """Configure renderer ports before each test."""
    claire_bible.bootstrap.configure(force=True)

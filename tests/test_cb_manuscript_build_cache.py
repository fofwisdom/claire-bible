"""Build cache selection of `cb-manuscript clean`.

- The parse and selection tests use the output format of `docker system df -v --format '{{json .BuildCache}}'`.
- The BuildKit test builds a small image two times with the real Docker daemon, runs the cleanup, and checks that only the records of the first build go. It needs Docker and CB_BUILD_CACHE_TEST=1.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
from pathlib import Path

import pytest

from ops import cb_manuscript as cb

DOCKER = shutil.which("docker")


def _item(record_id: str, parent: str, description: str, created: str, last_used: str, *, size: str = "1MB", in_use: str = "false", cache_type: str = "regular") -> dict[str, str]:
    return {
        "ID": record_id,
        "Parent": parent,
        "Description": description,
        "CacheType": cache_type,
        "InUse": in_use,
        "CreatedAt": f"2026-12-{created}.123456789 +0000 UTC",
        "LastUsedAt": f"2026-12-{last_used}.987654321 +0000 UTC",
        "Size": size,
    }


STEPS = cb.parse_dockerfile_steps(
    [
        "FROM python:3.15.2-slim\n"
        "WORKDIR /app\n"
        "COPY pyproject.toml uv.lock ./\n"
        "RUN uv sync --locked \\\n"
        "    # a comment line in the continuation\n"
        "    && uv cache clean\n"
        "COPY src/ ./src/\n"
    ]
)

SYNC = "mount / from exec /bin/sh -c uv sync --locked     && uv cache clean"


def _ids(records: list[cb.BuildCacheRecord]) -> list[str]:
    return [record.id for record in records]


def test_parse_dockerfile_steps_reads_continuations_stages_and_images():
    steps = cb.parse_dockerfile_steps(
        [
            "# syntax comment\n"
            "FROM --platform=linux/amd64 python:3.15.2-slim AS builder\n"
            "RUN apt-get update \\\n"
            "    && apt-get install -y curl\n"
            "RUN [\"echo\", \"exec form\"]\n"
            "FROM builder\n"
            "FROM ghcr.io/example/tool:1.2@sha256:abc\n"
            "FROM denoland/deno\n"
            "copy --chmod=0755 a.sh /a.sh\n"
            "WORKDIR /build\n",
        ]
    )

    assert steps.images == frozenset({"docker.io/library/python:3.15.2-slim", "ghcr.io/example/tool:1.2", "docker.io/denoland/deno:latest"})
    assert steps.steps == frozenset(
        {
            "mount / from exec /bin/sh -c apt-get update && apt-get install -y curl",
            "COPY --chmod=0755 a.sh /a.sh",
            "WORKDIR /build",
        }
    )


def test_parse_build_cache_records_reads_docker_cli_output():
    records = cb.parse_build_cache_records(json.dumps([_item("a", "p1, p2", "[ 2/5] WORKDIR /app", "01 10:00:00", "02 11:00:00", size="1.35GB", in_use="true")]))

    assert len(records) == 1
    record = records[0]
    assert record.parents == ("p1", "p2")
    assert record.in_use is True
    assert record.size == 1_350_000_000
    assert record.created_at.isoformat() == "2026-12-01T10:00:00.123456+00:00"
    assert cb.parse_build_cache_records("null") == []
    with pytest.raises(ValueError):
        cb.parse_build_cache_records(json.dumps({"ID": "x"}))


def test_selection_removes_old_versions_and_their_descendants_leaves_first():
    records = cb.parse_build_cache_records(
        json.dumps(
            [
                _item("base", "", "", "01 00:00:00", "01 00:00:00"),
                _item("wd", "base", "[ 2/5] WORKDIR /app", "01 00:00:01", "01 00:00:01"),
                _item("lock1", "wd", "[ 3/5] COPY pyproject.toml uv.lock ./", "01 01:00:00", "01 01:00:01"),
                _item("sync1", "lock1", SYNC, "01 01:00:01", "01 05:00:00", size="935MB"),
                _item("src1a", "sync1", "[ 5/5] COPY src/ ./src/", "01 02:00:00", "01 02:00:01"),
                _item("src1b", "sync1", "[api 5/5] COPY src/ ./src/", "01 05:00:00", "01 05:00:01"),
                _item("lock2", "wd", "[bot 3/5] COPY pyproject.toml uv.lock ./", "02 01:00:00", "02 01:00:01"),
                _item("sync2", "lock2", SYNC, "02 01:00:01", "02 01:00:02", size="961MB"),
                _item("src2", "sync2", "[ 5/5] COPY src/ ./src/", "02 01:00:02", "02 01:00:03"),
                _item("ctx", "", "local source for context", "01 00:00:00", "02 01:00:00", cache_type="source.local"),
            ]
        )
    )

    targets = cb.superseded_build_cache_records(records, STEPS)

    # lock1 is the old version of its step. Its subtree goes, children before parents. src1a is also an old version of src1b.
    assert set(_ids(targets)) == {"lock1", "sync1", "src1a", "src1b"}
    order = _ids(targets)
    assert order.index("src1a") < order.index("sync1") < order.index("lock1")
    assert order.index("src1b") < order.index("sync1")


def test_selection_keeps_old_version_whose_descendant_was_used_after_replacement():
    # The parent shows an old last use, but a build used its child after the new version was made. BuildKit does not always update the parent on a cache hit.
    records = cb.parse_build_cache_records(
        json.dumps(
            [
                _item("wd", "", "[ 2/5] WORKDIR /app", "01 00:00:01", "01 00:00:01"),
                _item("lock1", "wd", "[ 3/5] COPY pyproject.toml uv.lock ./", "01 01:00:00", "01 01:00:01"),
                _item("sync1", "lock1", SYNC, "01 01:00:01", "01 01:00:02"),
                _item("src1", "sync1", "[ 5/5] COPY src/ ./src/", "03 09:00:00", "03 09:00:05"),
                _item("lock2", "wd", "[ 3/5] COPY pyproject.toml uv.lock ./", "02 01:00:00", "02 01:00:01"),
            ]
        )
    )

    assert cb.superseded_build_cache_records(records, STEPS) == []


def test_selection_keeps_records_of_other_projects_and_records_with_a_kept_child():
    records = cb.parse_build_cache_records(
        json.dumps(
            [
                # Another project: the same steps on a base image that is not in the project's Dockerfiles.
                _item("other-base", "", "pulled from docker.io/library/ruby:4.0@sha256:abc", "01 00:00:00", "01 00:00:00"),
                _item("other1", "other-base", "[ 2/5] WORKDIR /app", "01 00:00:01", "01 00:00:01"),
                _item("other-src1", "other1", "[ 5/5] COPY src/ ./src/", "01 01:00:00", "01 01:00:01"),
                _item("other-src2", "other1", "[ 5/5] COPY src/ ./src/", "02 01:00:00", "02 01:00:01"),
                # This project: lock1 is old, but a step of another Dockerfile and a record in use are on it.
                _item("wd", "", "[ 2/5] WORKDIR /app", "01 00:00:01", "01 00:00:01"),
                _item("lock1", "wd", "[ 3/5] COPY pyproject.toml uv.lock ./", "01 01:00:00", "01 01:00:01"),
                _item("foreign", "lock1", "mount / from exec /bin/sh -c bundle install", "01 01:00:01", "01 01:00:02"),
                _item("sync1", "lock1", SYNC, "01 01:00:01", "01 01:00:02"),
                _item("src1", "sync1", "[ 5/5] COPY src/ ./src/", "01 01:00:02", "01 01:00:03", in_use="true"),
                _item("lock2", "wd", "[ 3/5] COPY pyproject.toml uv.lock ./", "02 01:00:00", "02 01:00:01"),
            ]
        )
    )

    # Nothing goes: other-src1 is not a record of this project, `foreign` is not a project step, and src1 is in use. A parent with a child that stays also stays.
    assert cb.superseded_build_cache_records(records, STEPS) == []


def _docker(*args: str, cwd: Path | None = None) -> str:
    return subprocess.run(["docker", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout


@pytest.mark.skipif(DOCKER is None or os.environ.get("CB_BUILD_CACHE_TEST") != "1", reason="needs docker and CB_BUILD_CACHE_TEST=1")
def test_clean_build_cache_with_real_buildkit(tmp_path, capsys):
    """Build two versions of a small image, then remove only the records of the first version."""

    token = secrets.token_hex(6)
    root = tmp_path / "repo"
    root.mkdir()
    # A unique WORKDIR keeps the records of this test apart from all other builds of the Docker host.
    (root / "Dockerfile").write_text(f"FROM alpine:latest\nWORKDIR /cb-clean-{token}\nCOPY a.txt ./\nRUN cat a.txt > b.txt \\\n    && cat b.txt\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "Dockerfile"], cwd=root, check=True)
    tag = f"cb-clean-test:{token}"

    own_steps = cb.parse_dockerfile_steps([(root / "Dockerfile").read_text(encoding="utf-8")])

    def own_records() -> list[cb.BuildCacheRecord]:
        records = cb._read_build_cache_records(root)
        assert records is not None
        return [record for record in records if record.description and cb._build_cache_step_key(record.description) in own_steps.steps]

    def test_records() -> set[str]:
        """The COPY and RUN records. The WORKDIR record is the same for both builds."""

        return {record.id for record in own_records() if not cb._build_cache_step_key(record.description).startswith("WORKDIR")}

    try:
        (root / "a.txt").write_text(f"first {token}\n", encoding="utf-8")
        _docker("build", "-q", "-t", tag, ".", cwd=root)
        first = set(test_records())
        assert len(first) == 2, first
        (root / "a.txt").write_text(f"second {token}\n", encoding="utf-8")
        _docker("build", "-q", "-t", tag, ".", cwd=root)
        second = set(test_records()) - first
        assert len(second) == 2, second

        cb._clean_build_cache(root, dry_run=False)

        remaining = set(test_records())
        assert first.isdisjoint(remaining), "the records of the first build must go"
        assert second <= remaining, "the records of the latest build must stay"
        assert "Build cache: removed 2 of 2 records." in capsys.readouterr().out
    finally:
        # The image first: BuildKit does not remove a record that backs an image. Then children before parents: BuildKit does not remove a record that has a child.
        subprocess.run(["docker", "image", "rm", "-f", tag], check=False, capture_output=True)
        for record in sorted(own_records(), key=lambda item: item.created_at, reverse=True):
            subprocess.run(["docker", "builder", "prune", "-f", "--filter", f"id={record.id}"], check=False, capture_output=True)
        assert own_records() == [], "the test must leave no build cache record"

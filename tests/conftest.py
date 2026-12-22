"""Split the suite across CI jobs: FLEET_TEST_SHARD=i/n runs the i-th of n parts.

Unset, every test runs. A malformed value stops the run instead of skipping tests.
"""

from __future__ import annotations

import os
import re

import pytest


SHARD_VARIABLE = "FLEET_TEST_SHARD"


def shard_of(node_ids: list[str], spec: str) -> set[str]:
    """Return one part, chosen by sorted id so every job agrees on the split."""
    match = re.fullmatch(r"([1-9][0-9]*)/([1-9][0-9]*)", spec)
    if match is None or int(match[1]) > int(match[2]):
        raise pytest.UsageError(
            f"{SHARD_VARIABLE} must be i/n with 1 <= i <= n, got {spec!r}"
        )
    return set(sorted(node_ids)[int(match[1]) - 1 :: int(match[2])])


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    spec = os.environ.get(SHARD_VARIABLE)
    if spec is None:
        return
    chosen = shard_of([item.nodeid for item in items], spec)
    config.hook.pytest_deselected(
        items=[item for item in items if item.nodeid not in chosen]
    )
    items[:] = [item for item in items if item.nodeid in chosen]

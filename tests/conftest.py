"""Shared test setup.

Every test runs against an empty data folder of its own (FTNA_DATA_DIR is set before ftna is imported,
so all module-level paths point under it), without network access, and with ftna's in-memory state reset.
"""

import os
import shutil
import tempfile
from pathlib import Path

_DATA = Path(tempfile.mkdtemp(prefix="ftna-tests-"))
os.environ["FTNA_DATA_DIR"] = str(_DATA)
os.environ["FTNA_DB_PATH"] = str(_DATA / "boxscores.duckdb")

import pytest  # noqa: E402
import requests  # noqa: E402

from ftna import stattracker  # noqa: E402

FIXTURES = Path(__file__).parent / "fixtures"
REAL_RAW = Path(__file__).resolve().parents[1] / "data" / "raw"  # the developer's own downloads, if any


@pytest.fixture(autouse=True)
def data_dir() -> Path:
    """The test's data folder (emptied before each test)."""
    shutil.rmtree(_DATA, ignore_errors=True)
    _DATA.mkdir(parents=True)
    return _DATA


@pytest.fixture(autouse=True)
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Any real HTTP request fails the test; patch the module's fetch function instead."""
    def blocked(*args, **kwargs):
        raise AssertionError(f"test tried to reach the network: {args[:2]}")

    monkeypatch.setattr(requests.Session, "request", blocked)


@pytest.fixture(autouse=True)
def reset_state() -> None:
    """Module-level caches and queues start empty in every test."""
    stattracker._pending.clear()
    stattracker._live.clear()
    stattracker._boards.clear()
    stattracker._logs_asked.clear()


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")

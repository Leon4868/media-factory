from __future__ import annotations

from pathlib import Path

import pytest

from publish.tests.helpers import default_cfg


@pytest.fixture
def cfg() -> dict:
    return default_cfg()


@pytest.fixture
def ws(tmp_path: Path) -> dict[str, Path]:
    ready = tmp_path / "03_ready"
    ready.mkdir()
    return {"root": tmp_path, "ready": ready, "published": tmp_path / "04_published"}

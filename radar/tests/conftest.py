"""公共测试夹具：固定 now，所有测试不访问外网。"""
from datetime import datetime, timezone

import pytest

from radar.config import EXAMPLE_CONFIG, load_config


@pytest.fixture
def now():
    return datetime(2026, 6, 15, 12, 0, 0, tzinfo=timezone.utc)


@pytest.fixture
def cfg():
    # 只读 config.example.yaml：用户本地 config.yaml 的改动不应影响单测结果
    return load_config(EXAMPLE_CONFIG)

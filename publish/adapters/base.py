"""适配器基类与统一的结果/异常类型。"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from publish.models import PublishContext


class PublishError(Exception):
    """发布失败的基类；error_type 写入日志便于分类统计。"""

    error_type = "error"


class AuthError(PublishError):
    """凭证缺失 / 过期 / 被撤销，需要用户重新授权或登录。"""

    error_type = "auth"


class QuotaError(PublishError):
    """平台配额 / 频率限制。"""

    error_type = "quota"


class NotImplementedPlatform(PublishError):
    """占位适配器：接口已预留，功能未实现（记为 skipped）。"""

    error_type = "not_implemented"


@dataclass
class PublishResult:
    """适配器返回的成功结果。"""

    video_id: str | None = None
    url: str | None = None
    ai_declaration: str | None = None     # confirmed | unconfirmed | not_needed | manual_required | n/a
    extra: dict[str, Any] = field(default_factory=dict)


class Adapter(ABC):
    """一个平台的发布适配器。

    约定：
      - check()   不触网，只做本地环境检查（凭证文件在不在等），返回 (errors, warnings)
      - describe() 给 --dry-run 用，返回「将要执行的动作」文本行，不得触网/启动浏览器
      - publish() 真正执行；失败抛 PublishError 子类
    """

    platform: str = ""

    def __init__(self, cfg: dict):
        self.cfg = cfg

    def check(self, ctx: PublishContext) -> tuple[list[str], list[str]]:
        return [], []

    @abstractmethod
    def describe(self, ctx: PublishContext) -> list[str]: ...

    @abstractmethod
    def publish(self, ctx: PublishContext) -> PublishResult: ...

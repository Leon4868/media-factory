"""Media Factory 本地 Web 控制台模块。"""
from __future__ import annotations

__version__ = "0.1.0"

from console.config import ConsoleConfig, load_console_config
from console.services import ConsoleService
from console.validators import (
    PathSecurityError,
    ValidationError,
    atomic_write_text,
    is_sensitive_path,
    safe_resolve_under,
    strip_ansi,
    validate_candidates,
    validate_inbox_content,
    validate_meta_dict,
    validate_safe_id,
)

__all__ = [
    "__version__",
    "ConsoleConfig",
    "ConsoleService",
    "PathSecurityError",
    "ValidationError",
    "atomic_write_text",
    "is_sensitive_path",
    "load_console_config",
    "safe_resolve_under",
    "strip_ansi",
    "validate_candidates",
    "validate_inbox_content",
    "validate_meta_dict",
    "validate_safe_id",
]

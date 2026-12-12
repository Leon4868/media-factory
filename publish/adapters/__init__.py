"""适配器注册表：platform -> Adapter 实例。"""
from __future__ import annotations

from publish.adapters.base import Adapter
from publish.models import DOMESTIC_PLATFORMS, PLATFORMS


def get_adapter(platform: str, cfg: dict) -> Adapter:
    if platform not in PLATFORMS:
        raise ValueError(f"未知平台 {platform!r}，可选: {', '.join(PLATFORMS)}")
    if platform == "youtube":
        from publish.adapters.youtube import YouTubeAdapter
        return YouTubeAdapter(cfg)
    if platform == "x":
        from publish.adapters.x import XAdapter
        return XAdapter(cfg)
    if platform == "wechat":
        from publish.adapters.wechat import WechatAdapter
        return WechatAdapter(cfg)
    if platform == "bilibili":
        backend = (((cfg.get("domestic") or {}).get("bilibili")) or {}).get("backend", "sau")
        if backend == "biliup":
            from publish.adapters.biliup_adapter import BiliupAdapter
            return BiliupAdapter(cfg)
        if backend != "sau":
            raise ValueError(f"domestic.bilibili.backend 只能是 sau 或 biliup，当前: {backend!r}")
    assert platform in DOMESTIC_PLATFORMS
    from publish.adapters.domestic import DomesticAdapter
    return DomesticAdapter(cfg, platform)

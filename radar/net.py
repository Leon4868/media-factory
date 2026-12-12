"""HTTP 工具：统一 User-Agent、按主机限速、失败重试（指数退避，遵守 Retry-After）、按主机选择代理。

代理规则（配置 http.proxy_rules，主机后缀 -> 模式）：
- "system"：沿用系统/环境代理（requests 默认行为，Windows 会读取系统代理设置）
- "direct"：强制直连（忽略系统代理），例如国内站点 B 站
- "http://host:port" 等：显式代理 URL
未命中规则的主机使用 http.proxy（留空 = system）。
"""
from __future__ import annotations

import logging
import time
from urllib.parse import urlparse

import requests

log = logging.getLogger("radar.net")

DEFAULT_UA = "windows:media-factory-radar:0.1 (by /u/yourname)"


class HttpError(RuntimeError):
    """请求最终失败（含状态码，便于上层记录原因）。"""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class Http:
    def __init__(self, user_agent: str = DEFAULT_UA, min_interval: float = 2.0,
                 retries: int = 3, timeout: float = 20.0, backoff: float = 2.0,
                 session: requests.Session | None = None, sleep=time.sleep,
                 proxy: str = "", proxy_rules: dict | None = None):
        self.session = session or requests.Session()
        self.session.headers.update({"User-Agent": user_agent})
        self.min_interval = min_interval
        self.retries = max(1, retries)
        self.timeout = timeout
        self.backoff = backoff
        self._sleep = sleep
        self._last: dict[str, float] = {}
        self.proxy = (proxy or "").strip()
        # 规则按后缀长度降序匹配（更具体的优先）
        self.proxy_rules = sorted(((k.lower().lstrip("."), str(v or "").strip())
                                   for k, v in (proxy_rules or {}).items()),
                                  key=lambda kv: -len(kv[0]))
        self._direct: requests.Session | None = None

    @classmethod
    def from_config(cls, cfg: dict) -> "Http":
        h = cfg.get("http") or {}
        return cls(user_agent=h.get("user_agent", DEFAULT_UA),
                   min_interval=float(h.get("min_interval_sec", 2.0)),
                   retries=int(h.get("retries", 3)),
                   timeout=float(h.get("timeout_sec", 20)),
                   backoff=float(h.get("backoff_sec", 2.0)),
                   proxy=h.get("proxy") or "",
                   proxy_rules=h.get("proxy_rules") or {})

    # ------------------------------------------------------------ 代理选择
    def proxy_mode(self, host: str) -> str:
        """返回该主机的代理模式：system / direct / 显式 URL。"""
        host = (host or "").lower().split(":")[0]
        for suffix, mode in self.proxy_rules:
            if host == suffix or host.endswith("." + suffix):
                return mode or "system"
        return self.proxy or "system"

    def _session_and_proxies(self, host: str) -> tuple[requests.Session, dict | None]:
        mode = self.proxy_mode(host)
        if mode == "direct":
            if self._direct is None:
                # 独立会话：trust_env=False 才能真正忽略系统代理；共享 cookie 与请求头
                self._direct = requests.Session()
                self._direct.trust_env = False
                self._direct.headers.update(self.session.headers)
                self._direct.cookies = self.session.cookies
            return self._direct, None
        if mode == "system":
            return self.session, None
        return self.session, {"http": mode, "https": mode}

    def _throttle(self, host: str) -> None:
        last = self._last.get(host)
        if last is not None:
            wait = self.min_interval - (time.monotonic() - last)
            if wait > 0:
                self._sleep(wait)
        self._last[host] = time.monotonic()

    def get(self, url: str, params: dict | None = None, headers: dict | None = None) -> requests.Response:
        host = urlparse(url).netloc
        last_err = "未知错误"
        status = None
        for attempt in range(1, self.retries + 1):
            self._throttle(host)
            try:
                sess, proxies = self._session_and_proxies(host)
                kw = {"proxies": proxies} if proxies else {}
                r = sess.get(url, params=params, headers=headers, timeout=self.timeout, **kw)
            except requests.RequestException as e:
                last_err = f"{type(e).__name__}: {e}"
                status = None
                log.warning("请求异常(%d/%d) %s: %s", attempt, self.retries, url, last_err)
            else:
                status = r.status_code
                if r.status_code == 200:
                    return r
                last_err = f"HTTP {r.status_code}"
                # 只对限流/服务端错误重试；403/404 等重试无意义
                if r.status_code not in (429, 500, 502, 503, 504):
                    raise HttpError(f"{url} -> {last_err}", status)
                ra = r.headers.get("Retry-After", "")
                if ra.isdigit() and attempt < self.retries:
                    self._sleep(min(int(ra), 30))
                log.warning("请求失败(%d/%d) %s: %s", attempt, self.retries, url, last_err)
            if attempt < self.retries:
                self._sleep(self.backoff * (2 ** (attempt - 1)))
        raise HttpError(f"{url} 重试 {self.retries} 次仍失败：{last_err}", status)

    def get_json(self, url: str, params: dict | None = None, headers: dict | None = None):
        r = self.get(url, params=params, headers=headers)
        try:
            return r.json()
        except ValueError as e:
            raise HttpError(f"{url} 返回的不是 JSON：{e}", r.status_code)

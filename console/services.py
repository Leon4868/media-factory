"""控制台核心数据读写服务层（只读聚合、契约写回、round-trip 保真与并发锁）。"""
from __future__ import annotations

import asyncio
import copy
import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from console.config import ConsoleConfig
from console.validators import (
    CANDIDATE_ROUTES,
    PathSecurityError,
    ValidationError,
    atomic_write_text,
    safe_resolve_under,
    strip_ansi,
    validate_candidates,
    validate_inbox_content,
    validate_meta_dict,
    validate_safe_id,
)

ALL_ACCOUNT_PLATFORMS = ("youtube", "douyin", "xiaohongshu", "bilibili", "kuaishou", "tencent")
RESOLVED_LOG_STATUSES = frozenset({"success", "skipped"})
_CHAPTER_EP_RE = re.compile(r"^ep(\d+)\.md$", re.IGNORECASE)
_SB_EP_RE = re.compile(r"^ep(\d+)_storyboard\.json$", re.IGNORECASE)
_CLIP_EP_DIR_RE = re.compile(r"^ep(\d+)$", re.IGNORECASE)
_ARCHIVE_SUFFIX_RE = re.compile(r"__(\d{8}T\d{6})$")


def _read_json(path: Path, default: Any = None) -> Any:
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return default


def _read_text(path: Path, default: str | None = None) -> str | None:
    if not path.is_file():
        return default
    try:
        return path.read_text(encoding="utf-8-sig")
    except OSError:
        return default


def _iso_mtime(path: Path) -> str:
    try:
        ts = path.stat().st_mtime
        return datetime.fromtimestamp(ts, tz=timezone.utc).replace(microsecond=0).isoformat()
    except OSError:
        return ""


def _sanitize_extra(extra: Any) -> Any:
    """递归清洗日志 extra 字段中的 ANSI 转义序列。"""
    if isinstance(extra, str):
        return strip_ansi(extra)
    if isinstance(extra, list):
        return [_sanitize_extra(item) for item in extra]
    if isinstance(extra, dict):
        return {k: _sanitize_extra(v) for k, v in extra.items()}
    return extra


class ConsoleService:
    """面向 Web API 与任务预检的核心数据服务。"""

    def __init__(self, cfg: ConsoleConfig) -> None:
        self.cfg = cfg
        self._locks_guard = threading.Lock()
        self._file_locks: dict[Path, threading.RLock] = {}
        self._async_locks: dict[Path, asyncio.Lock] = {}

    def _file_lock(self, path: Path) -> threading.RLock:
        key = Path(path).resolve()
        with self._locks_guard:
            lock = self._file_locks.get(key)
            if lock is None:
                lock = threading.RLock()
                self._file_locks[key] = lock
            return lock

    def get_async_lock(self, path: Path) -> asyncio.Lock:
        """为异步协程调用方提供每文件协程锁。"""
        key = Path(path).resolve()
        with self._locks_guard:
            lock = self._async_locks.get(key)
            if lock is None:
                lock = asyncio.Lock()
                self._async_locks[key] = lock
            return lock

    def _read_json_locked(
        self,
        path: Path,
        default: Any = None,
        *,
        ignore_decode_error: bool = True,
    ) -> Any:
        """在每文件可重入锁保护下读取 JSON；仅文件不存在时返回 default。"""
        with self._file_lock(path):
            if not path.exists() or not path.is_file():
                return default
            text = path.read_text(encoding="utf-8-sig")
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                if ignore_decode_error:
                    return default
                raise

    def _read_text_locked(self, path: Path, default: str | None = None) -> str | None:
        """在每文件可重入锁保护下读取 UTF-8 文本；仅文件不存在时返回 default。"""
        with self._file_lock(path):
            if not path.exists() or not path.is_file():
                return default
            return path.read_text(encoding="utf-8-sig")

    def _workspace_url(self, path: Path) -> str | None:
        try:
            rel = path.resolve().relative_to(self.cfg.workspace_dir.resolve())
        except ValueError:
            return None
        return "/api/media/workspace/" + rel.as_posix()

    def _assets_url(self, path: Path) -> str | None:
        try:
            rel = path.resolve().relative_to(self.cfg.assets_dir.resolve())
        except ValueError:
            return None
        return "/api/media/assets/" + rel.as_posix()

    def _safe_job_media_url(self, job_dir: Path, rel_val: Any) -> str | None:
        if not isinstance(rel_val, str) or not rel_val.strip():
            return None
        try:
            resolved = safe_resolve_under(job_dir, rel_val)
        except PathSecurityError:
            return None
        if not resolved.is_file():
            return None
        return self._workspace_url(resolved)

    def _collect_variants(self, job_dir: Path, meta: dict[str, Any] | None) -> list[dict[str, Any]]:
        variants: list[dict[str, Any]] = []
        meta = meta or {}
        for lang in ("en", "zh"):
            vp_rel = meta.get(f"video_path_{lang}")
            cp_rel = meta.get(f"cover_path_{lang}")
            v_url = self._safe_job_media_url(job_dir, vp_rel)
            c_url = self._safe_job_media_url(job_dir, cp_rel)
            # 兼容归档目录下存在 video_zh.mp4 / cover_zh.jpg 但 meta 未写 *_zh 字段的情况
            if v_url is None and lang == "zh" and (job_dir / "video_zh.mp4").is_file():
                v_url = self._workspace_url(job_dir / "video_zh.mp4")
            if c_url is None and lang == "zh" and (job_dir / "cover_zh.jpg").is_file():
                c_url = self._workspace_url(job_dir / "cover_zh.jpg")
            if v_url is not None or c_url is not None:
                variants.append({"lang": lang, "video_url": v_url, "cover_url": c_url})
        return variants

    def _scan_accounts(self) -> dict[str, list[str]]:
        """仅扫描账号别名（文件名提取），绝不读取 cookie/secret/token 文件内容。"""
        accounts: dict[str, list[str]] = {plat: [] for plat in ALL_ACCOUNT_PLATFORMS}
        cookies_dir = self.cfg.cookies_dir
        if not cookies_dir.is_dir():
            return accounts

        yt_dir = cookies_dir / "youtube"
        if yt_dir.is_dir():
            yt_names = sorted(
                p.stem[6:]
                for p in yt_dir.glob("token_*.json")
                if p.is_file() and len(p.stem) > 6
            )
            accounts["youtube"] = yt_names

        for plat in ("douyin", "xiaohongshu", "bilibili", "kuaishou", "tencent"):
            pdir = cookies_dir / plat
            if pdir.is_dir():
                accounts[plat] = sorted(p.stem for p in pdir.glob("*.json") if p.is_file())

        return accounts

    def _read_inbox_state(self) -> dict[str, Any]:
        inbox_path = self.cfg.inbox_dir / "inbox.txt"
        with self._file_lock(inbox_path):
            if not inbox_path.exists() or not inbox_path.is_file():
                return {"exists": False, "content": "", "url_count": 0, "urls": []}
            content = inbox_path.read_text(encoding="utf-8-sig")
        urls: list[str] = []
        for line in content.splitlines():
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            urls.append(s)
        return {
            "exists": True,
            "content": content,
            "url_count": len(urls),
            "urls": urls,
        }

    def _read_candidates_raw(self) -> list[dict[str, Any]]:
        cpath = self.cfg.inbox_dir / "candidates.json"
        with self._file_lock(cpath):
            if not cpath.exists():
                return []
            data = self._read_json_locked(cpath, default=[], ignore_decode_error=False)
            return data if isinstance(data, list) else []

    def _read_publish_logs_raw(self) -> list[dict[str, Any]]:
        lpath = self.cfg.published_dir / "publish_log.jsonl"
        with self._file_lock(lpath):
            if not lpath.exists() or not lpath.is_file():
                return []
            content = lpath.read_text(encoding="utf-8-sig")
        records: list[dict[str, Any]] = []
        for line in content.splitlines():
            s = line.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
            except json.JSONDecodeError:
                continue
            if isinstance(obj, dict):
                records.append(obj)
        return records

    def _clean_log_record(self, rec: dict[str, Any]) -> dict[str, Any]:
        cleaned = dict(rec)
        if isinstance(cleaned.get("error"), str):
            cleaned["error"] = strip_ansi(cleaned["error"])
        if "extra" in cleaned and cleaned["extra"] is not None:
            cleaned["extra"] = _sanitize_extra(cleaned["extra"])
        return cleaned

    def _load_niches(self) -> list[dict[str, Any]]:
        npath = self.cfg.tracka_niches_path
        if not npath.is_file():
            return []
        try:
            parsed = yaml.safe_load(npath.read_text(encoding="utf-8"))
        except (OSError, yaml.YAMLError):
            return []
        raw_niches = parsed.get("niches") if isinstance(parsed, dict) else None
        if not isinstance(raw_niches, list):
            return []
        out: list[dict[str, Any]] = []
        for item in raw_niches:
            if not isinstance(item, dict) or not item.get("id"):
                continue
            hooks = item.get("hook_formulas") or []
            hook_zh = str(hooks[0]) if isinstance(hooks, list) and hooks else ""
            out.append(
                {
                    "id": str(item["id"]),
                    "name_zh": str(item.get("name_zh") or item["id"]),
                    "name_en": str(item.get("name_en") or item["id"]),
                    "hook_zh": hook_zh,
                }
            )
        return out

    # ------------------------------------------------------------------
    # 7.3 总览与品牌接口
    # ------------------------------------------------------------------
    def get_health(self) -> dict[str, Any]:
        return {
            "status": "ok",
            "version": self.cfg.version,
            "workspace_dir": str(self.cfg.workspace_dir),
            "assets_dir": str(self.cfg.assets_dir),
            "ffmpeg_ready": self.cfg.is_ffmpeg_ready(),
        }

    def get_overview(self, recent_tasks: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        candidates = self._read_candidates_raw()
        selected_count = sum(1 for c in candidates if isinstance(c, dict) and c.get("selected") is True)
        inbox = self._read_inbox_state()
        batches_data = self.list_tracka_batches()
        novel_data = self.list_novel_series()
        novel_episodes = sum(int(s.get("chapter_count") or 0) for s in novel_data["series"])

        processing_count = (
            sum(1 for p in self.cfg.processing_dir.iterdir() if p.is_dir())
            if self.cfg.processing_dir.is_dir()
            else 0
        )
        ready_count = (
            sum(1 for p in self.cfg.ready_dir.iterdir() if p.is_dir() and (p / "meta.json").is_file())
            if self.cfg.ready_dir.is_dir()
            else 0
        )
        published_count = (
            sum(1 for p in self.cfg.published_dir.iterdir() if p.is_dir())
            if self.cfg.published_dir.is_dir()
            else 0
        )

        raw_logs = self._read_publish_logs_raw()
        log_success = sum(1 for r in raw_logs if r.get("success") is True)
        log_failed = sum(1 for r in raw_logs if r.get("status") == "failed")
        recent_logs = [self._clean_log_record(r) for r in reversed(raw_logs[-10:])]

        brand_dir = self.cfg.assets_dir / "brand" / "dreamlet_verse"
        rec_avatar = brand_dir / "avatar_dreamlet_2.png"
        banner_file = brand_dir / "banner.png"

        return {
            "counts": {
                "candidates_total": len(candidates),
                "candidates_selected": selected_count,
                "inbox_urls": inbox["url_count"],
                "tracka_batches": len(batches_data["batches"]),
                "novel_series": len(novel_data["series"]),
                "novel_episodes": novel_episodes,
                "processing_jobs": processing_count,
                "ready_jobs": ready_count,
                "published_jobs": published_count,
                "publish_log_total": len(raw_logs),
                "publish_log_success": log_success,
                "publish_log_failed": log_failed,
            },
            "accounts": self._scan_accounts(),
            "brand": {
                "active_channel": "dreamlet_verse",
                "channel_handle": "@dreamletverse",
                "recommended_avatar_url": self._assets_url(rec_avatar) if rec_avatar.is_file() else None,
                "banner_url": self._assets_url(banner_file) if banner_file.is_file() else None,
            },
            "recent_tasks": list(recent_tasks or []),
            "recent_publish_logs": recent_logs,
        }

    def get_brand_assets(self) -> dict[str, Any]:
        brand_root = self.cfg.assets_dir / "brand"
        readme_text = self._read_text_locked(brand_root / "README.md", default="") or ""
        groups: list[dict[str, Any]] = []

        if brand_root.is_dir():
            known_meta = {
                "dreamlet_verse": ("Dreamlet Verse（当前主力品牌）", False),
                "archive_wonderloop": ("Wonderloop（已弃用归档）", True),
            }
            ordered_dirs: list[Path] = []
            for key in ("dreamlet_verse", "archive_wonderloop"):
                d = brand_root / key
                if d.is_dir():
                    ordered_dirs.append(d)
            for d in sorted(brand_root.iterdir()):
                if d.is_dir() and d.name not in known_meta:
                    ordered_dirs.append(d)

            for gdir in ordered_dirs:
                gid = gdir.name
                title, archived = known_meta.get(gid, (gid, gid.startswith("archive_")))
                assets: list[dict[str, Any]] = []
                for f in sorted(gdir.iterdir()):
                    if not f.is_file():
                        continue
                    rel_path = f"brand/{gid}/{f.name}"
                    assets.append(
                        {
                            "name": f.name,
                            "rel_path": rel_path,
                            "url": self._assets_url(f),
                            "size_bytes": f.stat().st_size,
                            "recommended": gid == "dreamlet_verse" and f.name == "avatar_dreamlet_2.png",
                        }
                    )
                groups.append(
                    {
                        "id": gid,
                        "title": title,
                        "archived": archived,
                        "assets": assets,
                    }
                )

        return {"readme": readme_text, "groups": groups}

    # ------------------------------------------------------------------
    # 7.4 爆款雷达（radar）接口
    # ------------------------------------------------------------------
    def get_radar_data(
        self,
        source: str | None = None,
        route: str | None = None,
        selected: bool | str | None = None,
        q: str | None = None,
    ) -> dict[str, Any]:
        all_items = self._read_candidates_raw()
        selected_count = sum(1 for c in all_items if isinstance(c, dict) and c.get("selected") is True)

        filtered = all_items
        if source:
            src_low = source.strip().lower()
            filtered = [c for c in filtered if str(c.get("source", "")).lower() == src_low]
        if route:
            route_low = route.strip()
            filtered = [c for c in filtered if c.get("route") == route_low]
        if selected is not None and selected != "":
            if isinstance(selected, bool):
                want_sel = selected
            else:
                s_low = str(selected).strip().lower()
                if s_low in ("true", "1", "yes"):
                    want_sel = True
                elif s_low in ("false", "0", "no"):
                    want_sel = False
                else:
                    want_sel = None
            if want_sel is not None:
                filtered = [c for c in filtered if c.get("selected") is want_sel]
        if q and q.strip():
            kw = q.strip().lower()
            filtered = [
                c
                for c in filtered
                if kw in str(c.get("title", "")).lower()
                or kw in str(c.get("author", "")).lower()
                or kw in str(c.get("id", "")).lower()
                or kw in str(c.get("url", "")).lower()
                or any(kw in str(t).lower() for t in (c.get("tags") or []))
            ]

        last_run = self._read_json_locked(self.cfg.inbox_dir / "radar_last_run.json", default=None)
        seen_data = self._read_json_locked(self.cfg.inbox_dir / "seen.json", default=None)
        if isinstance(seen_data, dict):
            if isinstance(seen_data.get("items"), dict):
                seen_count = len(seen_data["items"])
            else:
                seen_count = len(seen_data)
        elif isinstance(seen_data, list):
            seen_count = len(seen_data)
        else:
            seen_count = 0

        radar_html = self.cfg.inbox_dir / "radar.html"
        radar_html_url = self._workspace_url(radar_html) if radar_html.is_file() else None

        return {
            "candidates": filtered,
            "total": len(all_items),
            "selected_count": selected_count,
            "last_run": last_run if isinstance(last_run, dict) else None,
            "seen_count": seen_count,
            "radar_html_url": radar_html_url,
            "inbox": self._read_inbox_state(),
        }

    def patch_candidates(self, updates: Any) -> dict[str, Any]:
        if not isinstance(updates, list) or not updates:
            raise ValidationError("updates 必须为非空数组")

        cpath = self.cfg.inbox_dir / "candidates.json"
        with self._file_lock(cpath):
            if not cpath.is_file():
                raise ValidationError("candidates.json 不存在，无法执行局部更新")
            raw = self._read_json_locked(cpath, default=None)
            if not isinstance(raw, list):
                raise ValidationError("磁盘 candidates.json 格式损坏，无法更新")

            items = copy.deepcopy(raw)
            by_id = {
                item["id"]: item
                for item in items
                if isinstance(item, dict) and isinstance(item.get("id"), str)
            }

            errors: list[str] = []
            updated_ids: set[str] = set()
            for idx, patch in enumerate(updates):
                if not isinstance(patch, dict):
                    errors.append(f"updates[{idx}] 必须为对象")
                    continue
                cid = patch.get("id")
                if not isinstance(cid, str) or not cid:
                    errors.append(f"updates[{idx}] 缺少有效 id")
                    continue
                target = by_id.get(cid)
                if target is None:
                    errors.append(f"updates[{idx}]: 未找到候选 id={cid!r}")
                    continue

                has_sel = "selected" in patch
                has_route = "route" in patch
                if not has_sel and not has_route:
                    errors.append(f"updates[{idx}] (id={cid}): 至少提供 selected 或 route 之一")
                    continue

                if has_sel:
                    sel = patch["selected"]
                    if not isinstance(sel, bool):
                        errors.append(f"updates[{idx}] (id={cid}): selected 必须为布尔值 true/false")
                    else:
                        target["selected"] = sel

                if has_route:
                    rt = patch["route"]
                    if rt not in CANDIDATE_ROUTES:
                        errors.append(
                            f"updates[{idx}] (id={cid}): route 非法 ({rt!r})，可选: {sorted(CANDIDATE_ROUTES)}"
                        )
                    else:
                        target["route"] = rt

                updated_ids.add(cid)

            if errors:
                raise ValidationError("candidates 局部更新校验失败", details=errors)

            contract_errors = validate_candidates(items)
            if contract_errors:
                raise ValidationError("合并后的 candidates 数据未通过契约校验", details=contract_errors)

            atomic_write_text(cpath, json.dumps(items, ensure_ascii=False, indent=2) + "\n")
            selected_count = sum(1 for c in items if c.get("selected") is True)
            return {
                "ok": True,
                "updated": len(updated_ids),
                "selected_count": selected_count,
            }

    def put_candidates(self, items: Any) -> dict[str, Any]:
        errors = validate_candidates(items)
        if errors:
            raise ValidationError("candidates 数据未通过契约校验", details=errors)
        cpath = self.cfg.inbox_dir / "candidates.json"
        with self._file_lock(cpath):
            atomic_write_text(cpath, json.dumps(items, ensure_ascii=False, indent=2) + "\n")
        selected_count = sum(1 for c in items if c.get("selected") is True)
        return {
            "ok": True,
            "count": len(items),
            "selected_count": selected_count,
        }

    def put_inbox(self, content: Any) -> dict[str, Any]:
        errors, urls = validate_inbox_content(content)
        if errors:
            raise ValidationError("inbox.txt 校验失败", details=errors)
        normalized = content.replace("\r\n", "\n").replace("\r", "\n")
        if normalized and not normalized.endswith("\n"):
            normalized += "\n"
        ipath = self.cfg.inbox_dir / "inbox.txt"
        with self._file_lock(ipath):
            atomic_write_text(ipath, normalized)
        return {
            "ok": True,
            "url_count": len(urls),
            "urls": urls,
        }

    # ------------------------------------------------------------------
    # 7.5 轨道 A（trackA）接口
    # ------------------------------------------------------------------
    def list_tracka_batches(self) -> dict[str, Any]:
        prompts_dir = self.cfg.veo_prompts_dir
        clips_dir = self.cfg.veo_clips_dir

        batch_names: set[str] = set()
        if prompts_dir.is_dir():
            for p in prompts_dir.glob("*.json"):
                if p.is_file():
                    batch_names.add(p.stem)
        if clips_dir.is_dir():
            for d in clips_dir.iterdir():
                if d.is_dir():
                    batch_names.add(d.name)

        batches: list[dict[str, Any]] = []
        for bname in sorted(batch_names):
            pack_path = prompts_dir / f"{bname}.json"
            b_clips_dir = clips_dir / bname
            plan_path = b_clips_dir / "plan.json"

            pack = self._read_json_locked(pack_path, default=None)
            plan = self._read_json_locked(plan_path, default=None)
            has_prompts = pack_path.is_file() or (prompts_dir / f"{bname}.md").is_file()
            has_clips = b_clips_dir.is_dir()

            niche = ""
            if isinstance(plan, dict) and plan.get("niche"):
                niche = str(plan["niche"])
            elif isinstance(pack, dict) and pack.get("niche"):
                niche = str(pack["niche"])

            plan_ideas = plan.get("ideas") if isinstance(plan, dict) and isinstance(plan.get("ideas"), list) else []
            pack_ideas = pack.get("ideas") if isinstance(pack, dict) and isinstance(pack.get("ideas"), list) else []
            idea_count = len(plan_ideas) if plan_ideas else len(pack_ideas)

            complete_count = sum(
                1 for item in plan_ideas if isinstance(item, dict) and item.get("status") == "complete"
            )
            partial_count = sum(
                1 for item in plan_ideas if isinstance(item, dict) and item.get("status") == "partial"
            )

            batches.append(
                {
                    "batch": bname,
                    "has_prompts": has_prompts,
                    "has_clips": has_clips,
                    "niche": niche,
                    "idea_count": idea_count,
                    "complete_count": complete_count,
                    "partial_count": partial_count,
                }
            )

        return {
            "batches": batches,
            "niches": self._load_niches(),
        }

    def get_tracka_batch(self, batch: str) -> dict[str, Any]:
        safe_batch = validate_safe_id(batch, "batch")
        prompts_dir = self.cfg.veo_prompts_dir
        b_clips_dir = self.cfg.veo_clips_dir / safe_batch

        pack_path = prompts_dir / f"{safe_batch}.json"
        md_path = prompts_dir / f"{safe_batch}.md"
        helper_path = prompts_dir / f"{safe_batch}_helper.html"
        plan_path = b_clips_dir / "plan.json"
        preview_path = b_clips_dir / "preview.html"
        handoff_path = b_clips_dir / "handoff_commands.ps1"

        if not any(p.exists() for p in (pack_path, md_path, b_clips_dir)):
            raise FileNotFoundError(f"未找到轨道 A 批次: {safe_batch}")

        prompt_pack = self._read_json_locked(pack_path, default=None)
        plan = self._read_json_locked(plan_path, default=None)

        pack_ideas_by_id: dict[str, dict[str, Any]] = {}
        pack_ideas_list: list[dict[str, Any]] = []
        if isinstance(prompt_pack, dict) and isinstance(prompt_pack.get("ideas"), list):
            for it in prompt_pack["ideas"]:
                if isinstance(it, dict) and it.get("id"):
                    pack_ideas_by_id[str(it["id"])] = it
                    pack_ideas_list.append(it)

        plan_ideas_by_id: dict[str, dict[str, Any]] = {}
        plan_ideas_list: list[dict[str, Any]] = []
        if isinstance(plan, dict) and isinstance(plan.get("ideas"), list):
            for it in plan["ideas"]:
                if isinstance(it, dict) and it.get("idea_id"):
                    plan_ideas_by_id[str(it["idea_id"])] = it
                    plan_ideas_list.append(it)

        ordered_ids: list[str] = []
        seen_ids: set[str] = set()
        for src_list, key_name in ((plan_ideas_list, "idea_id"), (pack_ideas_list, "id")):
            for it in src_list:
                iid = str(it[key_name])
                if iid not in seen_ids:
                    seen_ids.add(iid)
                    ordered_ids.append(iid)

        thumbs_dir = b_clips_dir / "_thumbs"
        ideas: list[dict[str, Any]] = []
        for iid in ordered_ids:
            p_item = pack_ideas_by_id.get(iid, {})
            pl_item = plan_ideas_by_id.get(iid, {})

            idea_dir = b_clips_dir / iid
            meta_hint = self._read_json_locked(idea_dir / "meta_hint.json", default=None)

            thumb_url: str | None = None
            if thumbs_dir.is_dir():
                for ext in (".jpg", ".jpeg", ".png", ".webp"):
                    cand = thumbs_dir / f"{iid}{ext}"
                    if cand.is_file():
                        thumb_url = self._workspace_url(cand)
                        break

            # 合并镜头提示词与已入库视频片段
            pack_shots = p_item.get("shots") if isinstance(p_item.get("shots"), list) else []
            plan_clips = pl_item.get("clips") if isinstance(pl_item.get("clips"), list) else []

            clip_by_shot: dict[int, dict[str, Any]] = {}
            for c in plan_clips:
                if isinstance(c, dict) and isinstance(c.get("shot"), int):
                    clip_by_shot[c["shot"]] = c

            shots: list[dict[str, Any]] = []
            used_shots: set[int] = set()
            for sh in pack_shots:
                if not isinstance(sh, dict):
                    continue
                s_num = int(sh.get("n") or (len(shots) + 1))
                used_shots.add(s_num)
                clip_entry = clip_by_shot.get(s_num)
                file_name = str(sh.get("file") or "")
                clip_url: str | None = None
                if clip_entry and isinstance(clip_entry.get("file"), str):
                    try:
                        cpath = safe_resolve_under(b_clips_dir, clip_entry["file"])
                        if cpath.is_file():
                            clip_url = self._workspace_url(cpath)
                    except PathSecurityError:
                        clip_url = None
                elif file_name and idea_dir.is_dir():
                    cand_clip = idea_dir / file_name
                    if cand_clip.is_file():
                        clip_url = self._workspace_url(cand_clip)

                shots.append(
                    {
                        "n": s_num,
                        "role": str(sh.get("role") or ""),
                        "file": file_name,
                        "prompt": str(sh.get("prompt") or ""),
                        "clip_url": clip_url,
                    }
                )

            # 若仅有 plan.clips 而无 prompt_pack.shots，也完整补齐
            for c in plan_clips:
                if not isinstance(c, dict):
                    continue
                s_num = int(c.get("shot") or (len(shots) + 1))
                if s_num in used_shots:
                    continue
                used_shots.add(s_num)
                rel_file = str(c.get("file") or "")
                clip_url = None
                if rel_file:
                    try:
                        cpath = safe_resolve_under(b_clips_dir, rel_file)
                        if cpath.is_file():
                            clip_url = self._workspace_url(cpath)
                    except PathSecurityError:
                        clip_url = None
                shots.append(
                    {
                        "n": s_num,
                        "role": str(c.get("role") or ""),
                        "file": Path(rel_file).name if rel_file else "",
                        "prompt": "",
                        "clip_url": clip_url,
                    }
                )

            shots_expected = int(pl_item.get("shots_expected") or len(pack_shots) or len(shots))
            status = pl_item.get("status")
            if status not in ("complete", "partial", "empty"):
                ready_clips = sum(1 for s in shots if s.get("clip_url"))
                if ready_clips == 0:
                    status = "empty"
                elif shots_expected and ready_clips >= shots_expected:
                    status = "complete"
                else:
                    status = "partial"

            ideas.append(
                {
                    "idea_id": iid,
                    "job_id": str(pl_item.get("job_id") or f"A_{safe_batch}_{iid}"),
                    "niche": str(pl_item.get("niche") or p_item.get("niche") or ""),
                    "title_zh": str(pl_item.get("title_zh") or p_item.get("title_zh") or ""),
                    "title_en": str(pl_item.get("title_en") or p_item.get("title_en") or ""),
                    "bgm": str(pl_item.get("bgm") or p_item.get("bgm") or ""),
                    "prefix": str(p_item.get("prefix") or ""),
                    "status": status,
                    "shots_expected": shots_expected,
                    "thumb_url": thumb_url,
                    "meta_hint": meta_hint if isinstance(meta_hint, dict) else None,
                    "shots": shots,
                }
            )

        return {
            "batch": safe_batch,
            "prompt_pack": prompt_pack if isinstance(prompt_pack, dict) else None,
            "plan": plan if isinstance(plan, dict) else None,
            "helper_html_url": self._workspace_url(helper_path) if helper_path.is_file() else None,
            "md_url": self._workspace_url(md_path) if md_path.is_file() else None,
            "preview_html_url": self._workspace_url(preview_path) if preview_path.is_file() else None,
            "handoff_commands": self._read_text_locked(handoff_path, default=None),
            "ideas": ideas,
        }

    # ------------------------------------------------------------------
    # 7.6 规则怪谈小说与 AI 漫剧（novel）接口
    # ------------------------------------------------------------------
    def list_novel_series(self) -> dict[str, Any]:
        novels_root = self.cfg.novels_dir
        series_list: list[dict[str, Any]] = []
        if not novels_root.is_dir():
            return {"series": series_list}

        for sdir in sorted(novels_root.iterdir()):
            if not sdir.is_dir():
                continue
            bible = self._read_json_locked(sdir / "bible.json", default={})
            if not isinstance(bible, dict):
                bible = {}
            chapters_dir = sdir / "chapters"
            chapter_count = (
                sum(1 for p in chapters_dir.iterdir() if p.is_file() and _CHAPTER_EP_RE.match(p.name))
                if chapters_dir.is_dir()
                else 0
            )
            sb_dir = sdir / "storyboards"
            sb_count = (
                sum(1 for p in sb_dir.iterdir() if p.is_file() and _SB_EP_RE.match(p.name))
                if sb_dir.is_dir()
                else 0
            )
            clips_root = sdir / "clips"
            clips_episodes: list[int] = []
            if clips_root.is_dir():
                for cdir in sorted(clips_root.iterdir()):
                    m = _CLIP_EP_DIR_RE.match(cdir.name) if cdir.is_dir() else None
                    if m and any(f.is_file() and f.suffix.lower() == ".mp4" for f in cdir.iterdir()):
                        clips_episodes.append(int(m.group(1)))

            series_list.append(
                {
                    "series_id": str(bible.get("series_id") or sdir.name),
                    "title_zh": str(bible.get("title_zh") or sdir.name),
                    "title_en": str(bible.get("title_en") or sdir.name),
                    "planned_episodes": int(bible.get("planned_episodes") or 0),
                    "chapter_count": chapter_count,
                    "storyboard_count": sb_count,
                    "clips_episodes": sorted(clips_episodes),
                }
            )
        return {"series": series_list}

    def get_novel_series(self, series_id: str) -> dict[str, Any]:
        safe_sid = validate_safe_id(series_id, "series_id")
        sdir = self.cfg.novels_dir / safe_sid
        if not sdir.is_dir():
            raise FileNotFoundError(f"未找到小说系列: {safe_sid}")

        bible = self._read_json_locked(sdir / "bible.json", default={})
        if not isinstance(bible, dict):
            bible = {}
        outline = self._read_json_locked(sdir / "outline.json", default=[])
        if not isinstance(outline, list):
            outline = []

        chapters: list[dict[str, Any]] = []
        chapters_dir = sdir / "chapters"
        if chapters_dir.is_dir():
            for f in sorted(chapters_dir.iterdir()):
                m = _CHAPTER_EP_RE.match(f.name) if f.is_file() else None
                if not m:
                    continue
                text = self._read_text_locked(f, default="") or ""
                chapters.append(
                    {
                        "ep": int(m.group(1)),
                        "filename": f.name,
                        "char_count": len(text),
                        "content": text,
                    }
                )
        chapters.sort(key=lambda x: x["ep"])

        storyboards: list[dict[str, Any]] = []
        sb_dir = sdir / "storyboards"
        clips_root = sdir / "clips"
        if sb_dir.is_dir():
            for f in sorted(sb_dir.iterdir()):
                m = _SB_EP_RE.match(f.name) if f.is_file() else None
                if not m:
                    continue
                ep_num = int(m.group(1))
                sb_data = self._read_json_locked(f, default={})
                if isinstance(sb_data, dict) and isinstance(sb_data.get("ep"), int):
                    ep_num = sb_data["ep"]
                ep_tag = f"ep{ep_num:02d}"
                helper_path = sb_dir / f"{ep_tag}_helper.html"
                if not helper_path.is_file():
                    # 兼容非补零命名
                    alt_helper = sb_dir / f"ep{m.group(1)}_helper.html"
                    if alt_helper.is_file():
                        helper_path = alt_helper

                ep_clips: list[dict[str, str]] = []
                ep_clips_dir = clips_root / ep_tag
                if not ep_clips_dir.is_dir():
                    alt_dir = clips_root / f"ep{m.group(1)}"
                    if alt_dir.is_dir():
                        ep_clips_dir = alt_dir
                if ep_clips_dir.is_dir():
                    for cf in sorted(ep_clips_dir.iterdir()):
                        if cf.is_file() and cf.suffix.lower() in (".mp4", ".webm", ".mov"):
                            curl = self._workspace_url(cf)
                            if curl:
                                ep_clips.append({"filename": cf.name, "url": curl})

                storyboards.append(
                    {
                        "ep": ep_num,
                        "filename": f.name,
                        "data": sb_data if isinstance(sb_data, dict) else {},
                        "helper_html_url": self._workspace_url(helper_path) if helper_path.is_file() else None,
                        "clips": ep_clips,
                    }
                )
        storyboards.sort(key=lambda x: x["ep"])

        return {
            "series_id": safe_sid,
            "bible": bible,
            "outline": outline,
            "chapters": chapters,
            "storyboards": storyboards,
        }

    # ------------------------------------------------------------------
    # 7.7 成片渲染（render）接口
    # ------------------------------------------------------------------
    def get_render_jobs(self) -> dict[str, Any]:
        ready_jobs: list[dict[str, Any]] = []
        ready_dir = self.cfg.ready_dir
        review_html_urls: list[str] = []

        if ready_dir.is_dir():
            for hfile in sorted(ready_dir.glob("*.html")):
                if hfile.is_file():
                    hurl = self._workspace_url(hfile)
                    if hurl:
                        review_html_urls.append(hurl)

            for jdir in sorted(ready_dir.iterdir()):
                if not jdir.is_dir():
                    continue
                meta_path = jdir / "meta.json"
                with self._file_lock(meta_path):
                    meta_obj = self._read_json_locked(meta_path, default=None)
                    if not isinstance(meta_obj, dict):
                        meta_obj = {}
                        c_errors = ["缺少或无法解析 meta.json"]
                        c_warnings: list[str] = []
                    else:
                        c_errors, c_warnings = validate_meta_dict(meta_obj, job_dir=jdir)
                    updated_at = _iso_mtime(meta_path if meta_path.is_file() else jdir)

                video_url = self._safe_job_media_url(jdir, meta_obj.get("video_path") or "video.mp4")
                cover_url = self._safe_job_media_url(jdir, meta_obj.get("cover_path") or "cover.jpg")
                variants = self._collect_variants(jdir, meta_obj)

                file_size_mb = 0.0
                vp_rel = meta_obj.get("video_path") or "video.mp4"
                if isinstance(vp_rel, str) and vp_rel.strip():
                    try:
                        vfile = safe_resolve_under(jdir, vp_rel)
                        if vfile.is_file():
                            file_size_mb = round(vfile.stat().st_size / (1024 * 1024), 2)
                    except PathSecurityError:
                        pass

                ready_jobs.append(
                    {
                        "job_id": jdir.name,
                        "meta": meta_obj,
                        "contract_errors": c_errors,
                        "contract_warnings": c_warnings,
                        "video_url": video_url,
                        "cover_url": cover_url,
                        "variants": variants,
                        "file_size_mb": file_size_mb,
                        "updated_at": updated_at,
                    }
                )

        processing_jobs: list[dict[str, Any]] = []
        proc_dir = self.cfg.processing_dir
        if proc_dir.is_dir():
            for pdir in sorted(proc_dir.iterdir()):
                if not pdir.is_dir():
                    continue
                files = sorted(item.name for item in pdir.iterdir())
                render_info = self._read_json_locked(pdir / "render_info.json", default=None)
                copy_data = self._read_json_locked(pdir / "copy.json", default=None)
                subs_text = self._read_text_locked(pdir / "subs.ass", default=None)
                subs_preview = subs_text[:4000] if isinstance(subs_text, str) else None
                processing_jobs.append(
                    {
                        "job_id": pdir.name,
                        "files": files,
                        "render_info": render_info if isinstance(render_info, dict) else None,
                        "copy": copy_data if isinstance(copy_data, dict) else None,
                        "subs_preview": subs_preview,
                    }
                )

        return {
            "ready_jobs": ready_jobs,
            "processing_jobs": processing_jobs,
            "review_html_urls": review_html_urls,
        }

    def update_ready_meta(self, job_id: str, meta_payload: Any) -> dict[str, Any]:
        safe_jid = validate_safe_id(job_id, "job_id")
        if not isinstance(meta_payload, dict):
            raise ValidationError("请求体中的 meta 必须为 JSON 对象 (dict)")

        job_dir = self.cfg.ready_dir / safe_jid
        meta_path = job_dir / "meta.json"
        if not job_dir.is_dir() or not meta_path.is_file():
            raise FileNotFoundError(f"未找到待发布任务或 meta.json: {safe_jid}")

        with self._file_lock(meta_path):
            original = self._read_json_locked(meta_path, default=None)
            if not isinstance(original, dict):
                raise ValidationError(f"磁盘上的 {safe_jid}/meta.json 损坏，无法合并保存")

            # 1) 顶层 round-trip 合并：以原 meta 为底保留所有未出现在提交中的扩展字段
            merged: dict[str, Any] = copy.deepcopy(original)
            for k, v in meta_payload.items():
                if k != "targets":
                    merged[k] = copy.deepcopy(v)

            # 2) targets 数组 round-trip 合并：按 (platform, account, lang) 继承原 target 未知字段
            if "targets" in meta_payload:
                new_targets = meta_payload["targets"]
                if not isinstance(new_targets, list):
                    raise ValidationError("targets 必须为数组", details=["targets 必须为数组"])
                orig_targets = original.get("targets") if isinstance(original.get("targets"), list) else []
                lookup: dict[tuple[Any, Any, Any], dict[str, Any]] = {}
                for ot in orig_targets:
                    if isinstance(ot, dict):
                        key = (ot.get("platform"), ot.get("account"), ot.get("lang"))
                        if key not in lookup:
                            lookup[key] = ot

                merged_targets: list[Any] = []
                for nt in new_targets:
                    if not isinstance(nt, dict):
                        merged_targets.append(nt)
                        continue
                    key = (nt.get("platform"), nt.get("account"), nt.get("lang"))
                    base_t = lookup.get(key)
                    if base_t is not None:
                        t_merged = copy.deepcopy(base_t)
                        t_merged.update(copy.deepcopy(nt))
                        merged_targets.append(t_merged)
                    else:
                        merged_targets.append(copy.deepcopy(nt))
                merged["targets"] = merged_targets

            errors, warnings = validate_meta_dict(merged, job_dir=job_dir)
            if errors:
                raise ValidationError("meta.json 契约校验失败", details=errors)

            atomic_write_text(meta_path, json.dumps(merged, ensure_ascii=False, indent=2) + "\n")
            return {
                "ok": True,
                "meta": merged,
                "warnings": warnings,
            }

    # ------------------------------------------------------------------
    # 7.8 多平台发布（publish）接口与二次确认预览
    # ------------------------------------------------------------------
    def _build_queue_and_logs(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        raw_logs = self._read_publish_logs_raw()
        cleaned_logs = [self._clean_log_record(r) for r in raw_logs]

        # 每个 job_id 下每个 (platform, account) 最近一条记录
        last_by_job: dict[str, dict[tuple[str, str], dict[str, Any]]] = {}
        for rec in cleaned_logs:
            jid = str(rec.get("job_id") or "")
            key = (str(rec.get("platform")), str(rec.get("account")))
            last_by_job.setdefault(jid, {})[key] = rec

        queue: list[dict[str, Any]] = []
        ready_dir = self.cfg.ready_dir
        if ready_dir.is_dir():
            for jdir in sorted(ready_dir.iterdir()):
                if not jdir.is_dir() or not (jdir / "meta.json").is_file():
                    continue
                meta = self._read_json_locked(jdir / "meta.json", default=None)
                if not isinstance(meta, dict):
                    queue.append(
                        {
                            "job_id": jdir.name,
                            "platform": "-",
                            "account": "-",
                            "lang": "-",
                            "publish_at": None,
                            "state": "meta 错误",
                            "error": "meta.json 无法解析",
                            "error_type": "meta_error",
                        }
                    )
                    continue

                jid = str(meta.get("job_id") or jdir.name)
                last_map = last_by_job.get(jid, {})
                targets = meta.get("targets") if isinstance(meta.get("targets"), list) else []
                for tgt in targets:
                    if not isinstance(tgt, dict):
                        continue
                    plat = tgt.get("platform")
                    acc = tgt.get("account")
                    rec = last_map.get((str(plat), str(acc)))
                    state = "pending"
                    err_msg: str | None = None
                    err_type: str | None = None
                    if rec:
                        st = str(rec.get("status") or "pending")
                        err_type = rec.get("error_type") if isinstance(rec.get("error_type"), str) else None
                        err_msg = rec.get("error") if isinstance(rec.get("error"), str) else None
                        if st == "failed" and err_type:
                            state = f"failed ({err_type})"
                        else:
                            state = st
                    queue.append(
                        {
                            "job_id": jid,
                            "platform": plat,
                            "account": acc,
                            "lang": tgt.get("lang"),
                            "publish_at": tgt.get("publish_at"),
                            "state": state,
                            "error": err_msg,
                            "error_type": err_type,
                        }
                    )

        return queue, cleaned_logs

    def get_publish_state(
        self,
        limit: int = 100,
        status: str | None = None,
        platform: str | None = None,
        job_id: str | None = None,
    ) -> dict[str, Any]:
        queue, cleaned_logs = self._build_queue_and_logs()

        # 已归档任务扫描（兼容 <job_id>__YYYYMMDDTHHMMSS 目录命名）
        published_jobs: list[dict[str, Any]] = []
        pub_dir = self.cfg.published_dir
        if pub_dir.is_dir():
            for pdir in sorted(pub_dir.iterdir()):
                if not pdir.is_dir():
                    continue
                meta = self._read_json_locked(pdir / "meta.json", default=None)
                meta_dict = meta if isinstance(meta, dict) else {}
                stripped_name = _ARCHIVE_SUFFIX_RE.sub("", pdir.name)
                real_job_id = str(meta_dict.get("job_id") or stripped_name)
                video_url = self._safe_job_media_url(pdir, meta_dict.get("video_path") or "video.mp4")
                cover_url = self._safe_job_media_url(pdir, meta_dict.get("cover_path") or "cover.jpg")
                variants = self._collect_variants(pdir, meta_dict)
                published_jobs.append(
                    {
                        "dir_name": pdir.name,
                        "job_id": real_job_id,
                        "meta": meta_dict,
                        "video_url": video_url,
                        "cover_url": cover_url,
                        "variants": variants,
                    }
                )

        # 统计全量指标
        log_total = len(cleaned_logs)
        log_success = sum(1 for r in cleaned_logs if r.get("success") is True)
        log_failed = sum(1 for r in cleaned_logs if r.get("status") == "failed")

        # 过滤并倒序切片返回 logs
        filtered_logs = list(reversed(cleaned_logs))
        if status:
            st_low = status.strip().lower()
            filtered_logs = [r for r in filtered_logs if str(r.get("status", "")).lower() == st_low]
        if platform:
            pl_low = platform.strip().lower()
            filtered_logs = [r for r in filtered_logs if str(r.get("platform", "")).lower() == pl_low]
        if job_id:
            jid_low = job_id.strip().lower()
            filtered_logs = [r for r in filtered_logs if jid_low in str(r.get("job_id", "")).lower()]

        if isinstance(limit, int) and limit >= 0:
            filtered_logs = filtered_logs[:limit]

        # queue 也支持可选过滤（如果传了 platform/job_id）
        filtered_queue = queue
        if platform:
            pl_low = platform.strip().lower()
            filtered_queue = [q for q in filtered_queue if str(q.get("platform", "")).lower() == pl_low]
        if job_id:
            jid_low = job_id.strip().lower()
            filtered_queue = [q for q in filtered_queue if jid_low in str(q.get("job_id", "")).lower()]

        return {
            "queue": filtered_queue,
            "accounts": self._scan_accounts(),
            "published_jobs": published_jobs,
            "logs": filtered_logs,
            "stats": {
                "queue_total": len(queue),
                "published_count": len(published_jobs),
                "log_total": log_total,
                "log_success": log_success,
                "log_failed": log_failed,
            },
        }

    def preview_publish_targets(self, filters: dict[str, Any] | None = None) -> dict[str, Any]:
        """根据筛选参数预估真实 publish.run 将触发的目标清单与风险警告（供二次确认使用）。"""
        flt = filters or {}
        if not isinstance(flt, dict):
            raise ValidationError("筛选参数必须为对象 (dict)")

        raw_platforms = flt.get("platform")
        platform_set: set[str] | None = None
        if raw_platforms is not None:
            if not isinstance(raw_platforms, list) or not all(isinstance(p, str) for p in raw_platforms):
                raise ValidationError("platform 必须为字符串数组或 null")
            cleaned_p = {p.strip() for p in raw_platforms if p.strip()}
            if cleaned_p:
                platform_set = cleaned_p

        raw_jobs = flt.get("job")
        job_set: set[str] | None = None
        if raw_jobs is not None:
            if not isinstance(raw_jobs, list):
                raise ValidationError("job 必须为字符串数组或 null")
            cleaned_j = {validate_safe_id(j, "job") for j in raw_jobs}
            if cleaned_j:
                job_set = cleaned_j

        limit = flt.get("limit")
        if limit is not None:
            if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1 or limit > 100:
                raise ValidationError("limit 必须为 1..100 的整数或 null")

        no_move = bool(flt.get("no_move", False))
        force = bool(flt.get("force", False))

        ready_dir = self.cfg.ready_dir
        job_dirs = (
            sorted(p for p in ready_dir.iterdir() if p.is_dir() and (p / "meta.json").is_file())
            if ready_dir.is_dir()
            else []
        )
        if job_set is not None:
            job_dirs = [d for d in job_dirs if d.name in job_set]
        if limit is not None:
            job_dirs = job_dirs[:limit]

        # 建立已完成 (job_id, platform, account) 集合，与 publish/publog.resolved_keys 一致
        records = self._read_publish_logs_raw()
        resolved_by_job: dict[str, set[tuple[str, str]]] = {}
        for rec in records:
            if rec.get("status") in RESOLVED_LOG_STATUSES:
                jid = str(rec.get("job_id") or "")
                resolved_by_job.setdefault(jid, set()).add(
                    (str(rec.get("platform")), str(rec.get("account")))
                )

        accounts_map = self._scan_accounts()
        targets_out: list[dict[str, Any]] = []
        matched_jobs: set[str] = set()
        authorized_hits: list[str] = []

        for jdir in job_dirs:
            meta = _read_json(jdir / "meta.json", default=None)
            if not isinstance(meta, dict):
                continue
            jid = str(meta.get("job_id") or jdir.name)
            done_keys = resolved_by_job.get(jid, set())
            raw_targets = meta.get("targets") if isinstance(meta.get("targets"), list) else []
            for tgt in raw_targets:
                if not isinstance(tgt, dict):
                    continue
                plat = tgt.get("platform")
                acc = tgt.get("account")
                if platform_set is not None and plat not in platform_set:
                    continue
                if not force and (str(plat), str(acc)) in done_keys:
                    continue

                matched_jobs.add(jid)
                targets_out.append(
                    {
                        "job_id": jid,
                        "platform": plat,
                        "account": acc,
                        "lang": tgt.get("lang"),
                        "publish_at": tgt.get("publish_at"),
                    }
                )
                if isinstance(plat, str) and isinstance(acc, str) and acc in accounts_map.get(plat, []):
                    pair_label = f"{plat}/{acc}"
                    if pair_label not in authorized_hits:
                        authorized_hits.append(pair_label)

        warnings: list[str] = []
        if authorized_hits:
            warnings.append(
                f"本次包含已授权账号 {', '.join(authorized_hits)}，提交后将执行真实网络上传。"
            )
        if force:
            warnings.append("已开启 force=true：将忽略历史成功记录并强制重发，可能产生重复作品。")
        if no_move:
            warnings.append("已开启 no_move=true：发布成功后不会将 job 归档移动到 04_published/。")
        if not targets_out:
            warnings.append("当前筛选条件下没有可触发的待发布 target。")

        return {
            "job_count": len(matched_jobs),
            "target_count": len(targets_out),
            "targets": targets_out,
            "warnings": warnings,
        }

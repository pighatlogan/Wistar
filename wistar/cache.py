from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import shutil


DEFAULT_MAX_CACHE_MB = 2048.0
DEFAULT_MAX_UNWATCHED_DAYS = 14.0


def utc_now_iso(now_utc: datetime | None = None) -> str:
    cur = now_utc if now_utc is not None else datetime.now(timezone.utc)
    return cur.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_iso_utc(raw: str) -> datetime | None:
    cleaned = str(raw or "").strip()
    if not cleaned:
        return None
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(cleaned)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def dir_size_bytes(path: Path) -> int:
    if not path.exists():
        return 0
    total = 0
    for item in path.rglob("*"):
        if item.is_file():
            try:
                total += item.stat().st_size
            except OSError:
                continue
    return total


def is_run_protected(report: dict) -> bool:
    if bool(report.get("pinned", False)):
        return True
    for f in report.get("findings", []):
        if isinstance(f, dict) and str(f.get("promoted_ticket", "")).strip():
            return True
    return False


def _load_report(run_dir: Path) -> dict:
    rep_path = run_dir / "report.json"
    if not rep_path.is_file():
        return {}
    try:
        data = json.loads(rep_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_report(run_dir: Path, report: dict) -> None:
    rep_path = run_dir / "report.json"
    rep_path.write_text(json.dumps(report, indent=2), encoding="utf-8")


def touch_run_viewed(run_dir: Path, now_utc: datetime | None = None) -> str:
    report = _load_report(run_dir)
    if not report:
        return ""
    now_str = utc_now_iso(now_utc)
    if not report.get("created_at"):
        report["created_at"] = now_str
    report["last_viewed_at"] = now_str
    _save_report(run_dir, report)
    return now_str


def set_run_pinned(run_dir: Path, pinned: bool) -> bool:
    report = _load_report(run_dir)
    if not report:
        raise FileNotFoundError(f"Missing report.json in {run_dir}")
    report["pinned"] = bool(pinned)
    _save_report(run_dir, report)
    return bool(pinned)


def get_cache_policy(cfg: dict | None = None) -> tuple[float, float]:
    cache_cfg = (cfg or {}).get("cache", {})
    if not isinstance(cache_cfg, dict):
        return DEFAULT_MAX_CACHE_MB, DEFAULT_MAX_UNWATCHED_DAYS
    max_mb = float(cache_cfg.get("max_mb", DEFAULT_MAX_CACHE_MB) or DEFAULT_MAX_CACHE_MB)
    days = float(cache_cfg.get("unwatched_days", DEFAULT_MAX_UNWATCHED_DAYS) or DEFAULT_MAX_UNWATCHED_DAYS)
    return max(16.0, max_mb), max(1.0, days)


def get_cache_stats(project_dir: Path, cfg: dict | None = None) -> dict:
    runs_dir = project_dir.resolve() / ".wistar" / "runs"
    max_mb, unwatched_days = get_cache_policy(cfg)
    total_bytes = dir_size_bytes(runs_dir)
    run_count = len([p for p in runs_dir.iterdir() if p.is_dir()]) if runs_dir.is_dir() else 0
    return {
        "total_bytes": total_bytes,
        "total_mb": round(total_bytes / (1024.0 * 1024.0), 2),
        "max_mb": round(max_mb, 1),
        "unwatched_days": round(unwatched_days, 1),
        "run_count": run_count,
    }


def _effective_viewed_dt(run_dir: Path, report: dict) -> datetime:
    for key in ("last_viewed_at", "created_at"):
        dt = parse_iso_utc(str(report.get(key, "")))
        if dt is not None:
            return dt
    rep_path = run_dir / "report.json"
    target = rep_path if rep_path.is_file() else run_dir
    return datetime.fromtimestamp(target.stat().st_mtime, tz=timezone.utc)


def prune_runs_cache(
    project_dir: Path,
    max_cache_mb: float = DEFAULT_MAX_CACHE_MB,
    max_unwatched_days: float = DEFAULT_MAX_UNWATCHED_DAYS,
    keep_run_ids: set[str] | None = None,
    now_utc: datetime | None = None,
) -> dict:
    runs_dir = project_dir.resolve() / ".wistar" / "runs"
    if not runs_dir.is_dir():
        return {"deleted_runs": [], "freed_bytes": 0, "total_bytes": 0}

    cur_utc = now_utc if now_utc is not None else datetime.now(timezone.utc)
    cutoff = cur_utc - timedelta(days=max_unwatched_days)
    keep_ids = set(keep_run_ids or set())
    max_bytes = int(max_cache_mb * 1024.0 * 1024.0)

    entries: list[dict] = []
    for rdir in runs_dir.iterdir():
        if not rdir.is_dir():
            continue
        rep = _load_report(rdir)
        run_id = str(rep.get("run_id") or rdir.name)
        size_b = dir_size_bytes(rdir)
        entries.append(
            {
                "run_id": run_id,
                "dir": rdir,
                "size_bytes": size_b,
                "viewed_dt": _effective_viewed_dt(rdir, rep),
                "protected": is_run_protected(rep) or (run_id in keep_ids) or (rdir.name in keep_ids),
            }
        )

    deleted_runs: list[str] = []
    freed_bytes = 0
    remaining: list[dict] = []
    for item in entries:
        if not item["protected"] and item["viewed_dt"] < cutoff:
            shutil.rmtree(item["dir"], ignore_errors=True)
            deleted_runs.append(item["run_id"])
            freed_bytes += item["size_bytes"]
        else:
            remaining.append(item)

    total_bytes = sum(e["size_bytes"] for e in remaining)
    if total_bytes > max_bytes:
        evictable = sorted((e for e in remaining if not e["protected"]), key=lambda e: e["viewed_dt"])
        for item in evictable:
            if total_bytes <= max_bytes:
                break
            shutil.rmtree(item["dir"], ignore_errors=True)
            deleted_runs.append(item["run_id"])
            freed_bytes += item["size_bytes"]
            total_bytes -= item["size_bytes"]

    return {
        "deleted_runs": deleted_runs,
        "freed_bytes": freed_bytes,
        "total_bytes": total_bytes,
    }

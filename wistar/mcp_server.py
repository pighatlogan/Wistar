import argparse
import base64
from datetime import datetime, timezone
import json
import mimetypes
import os
from pathlib import Path
import subprocess
import sys
import threading
import uuid

from .cache import (
    dir_size_bytes,
    get_cache_policy,
    get_cache_stats,
    is_run_protected,
    prune_runs_cache,
    set_run_pinned,
    touch_run_viewed,
)
from .cli import execute_full_video, execute_repro, execute_trial
from .config import load_project_config, resolve_dailies_root, resolve_godot_executable
from .gborde_bridge import post_digest_to_george_borde

APP_URI = "ui://wistar/lab.html"
APP_MIME = "text/html;profile=mcp-app"
WISTAR_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_HTML_PATH = WISTAR_ROOT / "ui" / "wistar_lab.html"
LOGO_PATH = WISTAR_ROOT / "ui" / "logo.png"
ICON_PLACEHOLDER = "__WISTAR_ICON_DATA_URL__"
MAX_MCP_RAW_BYTES = 2_900_000
MAX_RUNS_LISTED = 30

_JOB_LOCK = threading.Lock()
_JOB_STATE: dict = {
    "active_job": None,
    "last_job": None,
}


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _default_project_dir(override: Path | None = None) -> Path:
    if override is not None:
        return override.resolve()
    env_proj = os.environ.get("WISTAR_PROJECT_DIR", "").strip()
    if env_proj:
        return Path(env_proj).expanduser().resolve()
    return Path.cwd().resolve()


def render_app_html(html_path: Path | None = None) -> str:
    target = (html_path or DEFAULT_HTML_PATH).resolve()
    if not target.is_file():
        return "<!DOCTYPE html><html><body><h3>Wistar Lab UI missing</h3></body></html>"
    html_text = target.read_text(encoding="utf-8")
    if LOGO_PATH.is_file():
        b64 = base64.b64encode(LOGO_PATH.read_bytes()).decode("ascii")
        html_text = html_text.replace(ICON_PLACEHOLDER, f"data:image/png;base64,{b64}")
    else:
        html_text = html_text.replace(ICON_PLACEHOLDER, "")
    return html_text


def _scan_runs(project_dir: Path) -> list[dict]:
    runs_dir = project_dir / ".wistar" / "runs"
    if not runs_dir.is_dir():
        return []
    items: list[dict] = []
    run_dirs = sorted(
        (p for p in runs_dir.iterdir() if p.is_dir()),
        key=lambda p: p.name,
        reverse=True,
    )
    for rdir in run_dirs[:MAX_RUNS_LISTED]:
        rep_path = rdir / "report.json"
        if not rep_path.is_file():
            continue
        try:
            rep = json.loads(rep_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(rep, dict):
            continue

        run_id = str(rep.get("run_id") or rdir.name)
        map_file = rdir / "coverage_map.png"
        map_rel = f"{run_id}/coverage_map.png" if map_file.is_file() else ""
        video_file = rdir / "full_run.mp4"
        video_rel = f"{run_id}/full_run.mp4" if video_file.is_file() else ""
        digest_file = rdir / "digest.txt"
        digest_text = digest_file.read_text(encoding="utf-8") if digest_file.is_file() else ""

        compact_findings: list[dict] = []
        for f in rep.get("findings", []):
            if not isinstance(f, dict):
                continue
            fid = str(f.get("id", ""))
            gif_rel = ""
            raw_gif = str(f.get("repro_gif", "")).strip()
            if raw_gif:
                gp = Path(raw_gif)
                if gp.is_file() and gp.is_relative_to(runs_dir):
                    gif_rel = gp.relative_to(runs_dir).as_posix()
            if not gif_rel and fid:
                cand_gif = rdir / "repros" / f"{fid}.gif"
                if cand_gif.is_file():
                    gif_rel = cand_gif.relative_to(runs_dir).as_posix()

            cf = dict(f)
            cf["repro_gif_rel"] = gif_rel
            if "time_sec" not in cf:
                cf["time_sec"] = round(int(cf.get("tick", 0) or 0) / 60.0, 2)
            if "intent" not in cf:
                meta = cf.get("meta") if isinstance(cf.get("meta"), dict) else {}
                cf["intent"] = str(meta.get("intent") or "navigate")
            compact_findings.append(cf)

        items.append(
            {
                "run_id": run_id,
                "scene_key": str(rep.get("scene_key", "")),
                "scene_path": str(rep.get("scene_path", "")),
                "mode": str(rep.get("mode", "quick")),
                "zone": str(rep.get("zone", "default")),
                "verdict": str(rep.get("verdict", "pass")),
                "summary": str(rep.get("summary", "")),
                "ticks_simulated": int(rep.get("ticks_simulated", 0)),
                "simulated_sec": float(rep.get("simulated_sec", 0.0)),
                "visited_voxels": int(rep.get("visited_voxels", 0)),
                "hard_fail_count": int(rep.get("hard_fail_count", 0)),
                "soft_warn_count": int(rep.get("soft_warn_count", 0)),
                "findings": compact_findings,
                "coverage_map_rel": map_rel,
                "full_video_rel": video_rel,
                "last_viewed_at": str(rep.get("last_viewed_at") or rep.get("created_at") or ""),
                "pinned": bool(rep.get("pinned", False)),
                "protected": is_run_protected(rep),
                "size_bytes": dir_size_bytes(rdir),
                "digest_text": digest_text,
                "digest_posted": bool(rep.get("digest_posted", False)),
                "mtime": rep_path.stat().st_mtime,
            }
        )
    return items


def build_state_payload(project_dir: Path) -> dict:
    resolved = project_dir.resolve()
    try:
        cfg = load_project_config(resolved)
    except Exception:
        cfg = {"project_name": resolved.name, "scenes": {}}
    with _JOB_LOCK:
        active_job = dict(_JOB_STATE["active_job"]) if _JOB_STATE["active_job"] else None
        last_job = dict(_JOB_STATE["last_job"]) if _JOB_STATE["last_job"] else None
    return {
        "project_name": str(cfg.get("project_name", resolved.name)),
        "project_dir": resolved.as_posix(),
        "scenes": cfg.get("scenes", {}),
        "cache": get_cache_stats(resolved, cfg),
        "active_job": active_job,
        "last_job": last_job,
        "runs": _scan_runs(resolved),
    }


def tool_definitions() -> list[dict]:
    app_only_meta = {"ui": {"visibility": ["app"]}}
    return [
        {
            "name": "open_wistar_lab",
            "title": "Wistar Lab",
            "description": "Open the standalone Wistar Lab control panel to launch Mazerunners, inspect coverage maps and flagged MP4 replays, and promote defects to George Borde.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "run_id": {"type": "string", "description": "Optional run ID to focus on."},
                    "scene": {"type": "string", "description": "Optional scene key to preselect."},
                },
            },
            "_meta": {
                "ui": {"resourceUri": APP_URI},
                "ui/resourceUri": APP_URI,
                "com.google.antigravity/ui": {
                    "entrypoints": [
                        {
                            "type": "aux_pane",
                            "title": "Wistar Lab",
                            "hideFloatingComposer": True,
                        },
                        {
                            "type": "global",
                            "title": "Wistar Lab",
                        },
                    ]
                },
            },
        },
        {
            "name": "wistar_run_trial",
            "description": "Run a fast Wistar Quick Trial on a small scene or zone (Option A: returns bounce details on hard fails or George Borde payload on pass/warn).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_dir": {"type": "string"},
                    "scene": {"type": "string"},
                    "zone": {"type": "string"},
                    "duration_sec": {"type": "number"},
                    "capture_repros": {"type": "boolean"},
                },
                "required": ["scene"],
            },
        },
        {
            "name": "wistar_run_soak",
            "description": "Run an extended Wistar Overnight Soak on a large world and produce a Morning Lab Digest (Option B).",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_dir": {"type": "string"},
                    "scene": {"type": "string"},
                    "zone": {"type": "string"},
                    "duration_sec": {"type": "number"},
                    "capture_repros": {"type": "boolean"},
                    "post_digest": {"type": "boolean"},
                },
                "required": ["scene"],
            },
        },
        {
            "name": "wistar_repro_finding",
            "description": "Replay a specific finding in windowed mode to render a 3-4s looping GIF.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_dir": {"type": "string"},
                    "run_dir": {"type": "string"},
                    "finding_id": {"type": "string"},
                },
                "required": ["run_dir"],
            },
        },
        {
            "name": "wistar_last_report",
            "description": "Read the latest Wistar run report.json for a project.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "project_dir": {"type": "string"},
                },
            },
        },
        {
            "name": "app_get_state",
            "title": "Get Wistar Lab State",
            "description": "Fetch configured scenes, active background job status, and recent Wistar patrol runs.",
            "inputSchema": {"type": "object", "properties": {}},
            "_meta": app_only_meta,
        },
        {
            "name": "app_start_run",
            "title": "Start Wistar Patrol",
            "description": "Launch a Mazerunner quick trial or soak asynchronously in a background thread.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "scene": {"type": "string"},
                    "mode": {"type": "string"},
                    "zone": {"type": "string"},
                    "duration_sec": {"type": "number"},
                    "capture_repros": {"type": "boolean"},
                    "record_video": {"type": "boolean"},
                },
                "required": ["scene"],
            },
            "_meta": app_only_meta,
        },
        {
            "name": "app_start_repro",
            "title": "Start Repro GIF Capture",
            "description": "Capture a windowed 3-4s repro GIF for a finding asynchronously.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "run_id": {"type": "string"},
                    "finding_id": {"type": "string"},
                },
                "required": ["run_id", "finding_id"],
            },
            "_meta": app_only_meta,
        },
        {
            "name": "app_start_full_video",
            "title": "Render Full Run Video",
            "description": "Render full_run.mp4 from replay.json asynchronously.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "run_id": {"type": "string"},
                    "fps": {"type": "number"},
                },
                "required": ["run_id"],
            },
            "_meta": app_only_meta,
        },
        {
            "name": "app_get_media",
            "title": "Get Wistar Run Media",
            "description": "Load a coverage map PNG, repro GIF, or chunked MP4 video from .wistar/runs.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "rel_path": {"type": "string"},
                    "chunked": {"type": "boolean"},
                    "offset": {"type": "number"},
                    "chunk_bytes": {"type": "number"},
                },
                "required": ["rel_path"],
            },
            "_meta": app_only_meta,
        },
        {
            "name": "app_mark_viewed",
            "title": "Mark Run Viewed",
            "description": "Update last_viewed_at timestamp for cache expiry.",
            "inputSchema": {
                "type": "object",
                "properties": {"run_id": {"type": "string"}},
                "required": ["run_id"],
            },
            "_meta": app_only_meta,
        },
        {
            "name": "app_toggle_pin",
            "title": "Pin or Unpin Run",
            "description": "Protect or unprotect a run from auto-expiry pruning.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "run_id": {"type": "string"},
                    "pinned": {"type": "boolean"},
                },
                "required": ["run_id", "pinned"],
            },
            "_meta": app_only_meta,
        },
        {
            "name": "app_prune_cache",
            "title": "Prune Run Cache",
            "description": "Prune expired (>14d unwatched) or over-quota (>2GB) runs.",
            "inputSchema": {"type": "object", "properties": {}},
            "_meta": app_only_meta,
        },
        {
            "name": "app_promote_to_gborde",
            "title": "Promote Finding or Digest to George Borde",
            "description": "Create a George Borde department ticket for a finding or post a Morning Lab Digest request.",
            "inputSchema": {
                "type": "object",
                "properties": {
                    "run_id": {"type": "string"},
                    "finding_id": {"type": "string"},
                    "action": {"type": "string"},
                    "department": {"type": "string"},
                    "dailies_root_override": {"type": "string"},
                    "no_github": {"type": "boolean"},
                },
                "required": ["run_id"],
            },
            "_meta": app_only_meta,
        },
        {
            "name": "app_launch_godot_scene",
            "title": "Launch Scene in Godot",
            "description": "Launch a Godot scene windowed so the director can playtest it manually.",
            "inputSchema": {
                "type": "object",
                "properties": {"scene_path": {"type": "string"}},
                "required": ["scene_path"],
            },
            "_meta": app_only_meta,
        },
    ]


def _make_result(text: str, structured: dict, is_error: bool = False) -> dict:
    return {
        "content": [{"type": "text", "text": text}],
        "structuredContent": structured,
        "isError": is_error,
    }


def resolve_safe_run_media(project_dir: Path, rel_path: str) -> Path:
    runs_root = (project_dir.resolve() / ".wistar" / "runs").resolve()
    cleaned = rel_path.strip().lstrip("/\\")
    if not cleaned:
        raise ValueError("rel_path cannot be empty.")
    candidate = (runs_root / cleaned).resolve()
    if candidate == runs_root or not candidate.is_relative_to(runs_root):
        raise ValueError("Media path escapes .wistar/runs root.")
    if not candidate.is_file():
        raise FileNotFoundError(f"Media file not found: {rel_path}")
    return candidate


def _start_background_run(project_dir: Path, args: dict) -> dict:
    scene = str(args.get("scene") or "").strip()
    if not scene:
        return _make_result("scene is required.", {"ok": False}, is_error=True)
    mode = str(args.get("mode") or "").strip()
    zone = str(args.get("zone") or "").strip()
    raw_dur = args.get("duration_sec")
    duration = float(raw_dur) if raw_dur not in (None, "") else None
    capture_repros = bool(args.get("capture_repros", False))
    record_video = bool(args.get("record_video", False))

    with _JOB_LOCK:
        active = _JOB_STATE.get("active_job")
        if active and active.get("status") == "running":
            return _make_result(
                "A Wistar job is already running.",
                {"ok": False, "active_job": active},
                is_error=True,
            )
        job_id = f"job_{uuid.uuid4().hex[:8]}"
        job = {
            "id": job_id,
            "kind": "patrol",
            "status": "running",
            "scene": scene,
            "mode": mode or "auto",
            "zone": zone or "default",
            "started_at": _utc_now_iso(),
            "finished_at": "",
            "error": "",
            "result_run_id": "",
        }
        _JOB_STATE["active_job"] = job

    def _worker() -> None:
        try:
            res = execute_trial(
                project_dir=project_dir,
                scene=scene,
                mode=mode,
                zone=zone,
                duration=duration,
                capture_repros=capture_repros,
                record_video=record_video,
            )
            with _JOB_LOCK:
                done_job = dict(_JOB_STATE["active_job"] or job)
                done_job["status"] = "done"
                done_job["finished_at"] = _utc_now_iso()
                done_job["result_run_id"] = str(res.get("run_id", ""))
                _JOB_STATE["active_job"] = None
                _JOB_STATE["last_job"] = done_job
        except Exception as exc:
            with _JOB_LOCK:
                err_job = dict(_JOB_STATE["active_job"] or job)
                err_job["status"] = "error"
                err_job["finished_at"] = _utc_now_iso()
                err_job["error"] = str(exc)
                _JOB_STATE["active_job"] = None
                _JOB_STATE["last_job"] = err_job

    threading.Thread(target=_worker, daemon=True).start()
    return _make_result(f"Started Wistar patrol on {scene}.", {"ok": True, "job": job})


def _start_background_repro(project_dir: Path, args: dict) -> dict:
    run_id = str(args.get("run_id") or "").strip()
    finding_id = str(args.get("finding_id") or "").strip()
    if not run_id or not finding_id:
        return _make_result("run_id and finding_id are required.", {"ok": False}, is_error=True)
    run_dir = (project_dir / ".wistar" / "runs" / run_id).resolve()
    if not (run_dir / "report.json").is_file():
        return _make_result(f"Run not found: {run_id}", {"ok": False}, is_error=True)

    with _JOB_LOCK:
        active = _JOB_STATE.get("active_job")
        if active and active.get("status") == "running":
            return _make_result(
                "A Wistar job is already running.",
                {"ok": False, "active_job": active},
                is_error=True,
            )
        job = {
            "id": f"repro_{uuid.uuid4().hex[:8]}",
            "kind": "repro",
            "status": "running",
            "run_id": run_id,
            "finding_id": finding_id,
            "started_at": _utc_now_iso(),
            "finished_at": "",
            "error": "",
            "result_run_id": run_id,
        }
        _JOB_STATE["active_job"] = job

    def _worker() -> None:
        try:
            execute_repro(project_dir=project_dir, run_dir=run_dir, finding_id=finding_id)
            with _JOB_LOCK:
                done_job = dict(_JOB_STATE["active_job"] or job)
                done_job["status"] = "done"
                done_job["finished_at"] = _utc_now_iso()
                _JOB_STATE["active_job"] = None
                _JOB_STATE["last_job"] = done_job
        except Exception as exc:
            with _JOB_LOCK:
                err_job = dict(_JOB_STATE["active_job"] or job)
                err_job["status"] = "error"
                err_job["finished_at"] = _utc_now_iso()
                err_job["error"] = str(exc)
                _JOB_STATE["active_job"] = None
                _JOB_STATE["last_job"] = err_job

    threading.Thread(target=_worker, daemon=True).start()
    return _make_result(f"Capturing repro GIF for {finding_id}.", {"ok": True, "job": job})


def _start_background_video(project_dir: Path, args: dict) -> dict:
    run_id = str(args.get("run_id") or "").strip()
    if not run_id:
        return _make_result("run_id is required.", {"ok": False}, is_error=True)
    run_dir = (project_dir / ".wistar" / "runs" / run_id).resolve()
    if not (run_dir / "replay.json").is_file():
        return _make_result(f"Replay log not found for run: {run_id}", {"ok": False}, is_error=True)
    fps = int(args.get("fps") or 12)

    with _JOB_LOCK:
        active = _JOB_STATE.get("active_job")
        if active and active.get("status") == "running":
            return _make_result(
                "A Wistar job is already running.",
                {"ok": False, "active_job": active},
                is_error=True,
            )
        job = {
            "id": f"video_{uuid.uuid4().hex[:8]}",
            "kind": "video",
            "status": "running",
            "run_id": run_id,
            "started_at": _utc_now_iso(),
            "finished_at": "",
            "error": "",
            "result_run_id": run_id,
        }
        _JOB_STATE["active_job"] = job

    def _worker() -> None:
        try:
            execute_full_video(project_dir=project_dir, run_dir=run_dir, fps=fps)
            with _JOB_LOCK:
                done_job = dict(_JOB_STATE["active_job"] or job)
                done_job["status"] = "done"
                done_job["finished_at"] = _utc_now_iso()
                _JOB_STATE["active_job"] = None
                _JOB_STATE["last_job"] = done_job
        except Exception as exc:
            with _JOB_LOCK:
                err_job = dict(_JOB_STATE["active_job"] or job)
                err_job["status"] = "error"
                err_job["finished_at"] = _utc_now_iso()
                err_job["error"] = str(exc)
                _JOB_STATE["active_job"] = None
                _JOB_STATE["last_job"] = err_job

    threading.Thread(target=_worker, daemon=True).start()
    return _make_result(f"Rendering full video for {run_id}.", {"ok": True, "job": job})


def promote_to_george_borde(project_dir: Path, args: dict) -> dict:
    run_id = str(args.get("run_id") or "").strip()
    finding_id = str(args.get("finding_id") or "").strip()
    action = str(args.get("action") or ("ticket" if finding_id else "digest")).strip()
    department = str(args.get("department") or "world_levels").strip()
    no_github = bool(args.get("no_github", False))

    cfg = load_project_config(project_dir)
    override_root = str(args.get("dailies_root_override") or "").strip()
    dailies_root = Path(override_root).resolve() if override_root else resolve_dailies_root(cfg)
    if dailies_root is None:
        raise FileNotFoundError("Could not resolve George Borde .dailies directory.")

    run_dir = (project_dir / ".wistar" / "runs" / run_id).resolve()
    report_path = run_dir / "report.json"
    if not report_path.is_file():
        raise FileNotFoundError(f"Wistar run not found: {run_id}")
    report = json.loads(report_path.read_text(encoding="utf-8"))

    if action == "digest":
        digest_file = run_dir / "digest.txt"
        digest_text = (
            digest_file.read_text(encoding="utf-8")
            if digest_file.is_file()
            else str(report.get("summary", ""))
        )
        ok, msg = post_digest_to_george_borde(cfg, dailies_root, digest_text)
        if not ok:
            raise RuntimeError(msg)
        report["digest_posted"] = True
        report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        return {
            "ok": True,
            "action": "digest",
            "message": msg or "Posted Morning Lab Digest to George Borde.",
            "state": build_state_payload(project_dir),
        }

    findings = report.get("findings", [])
    target = next((f for f in findings if str(f.get("id")) == finding_id), None)
    if target is None:
        raise ValueError(f"Finding '{finding_id}' not found in run '{run_id}'.")

    cli_path = Path(str(cfg.get("george_borde_cli", ""))).expanduser()
    if not cli_path.is_file():
        raise FileNotFoundError(f"George Borde CLI not found: {cli_path}")

    gb_proj_cfg = dailies_root / "project.json"
    if gb_proj_cfg.is_file():
        try:
            gb_depts = json.loads(gb_proj_cfg.read_text(encoding="utf-8")).get("departments", {})
            if isinstance(gb_depts, dict) and gb_depts and department not in gb_depts:
                department = "qa" if "qa" in gb_depts else next(iter(gb_depts.keys()))
        except Exception:
            pass
    elif department == "world_levels":
        department = "qa"

    pos = target.get("pos", [0.0, 0.0, 0.0])
    pos_str = f"({pos[0]}, {pos[1]}, {pos[2]})" if isinstance(pos, list) and len(pos) >= 3 else ""
    scene_key = str(report.get("scene_key", ""))
    kind = str(target.get("kind", ""))
    title = f"[Wistar] {scene_key}: {kind} ({finding_id})"
    brief = (
        f"Promoted from Wistar run `{run_id}` ({report.get('zone', 'default')}).\n"
        f"- **Severity:** `{target.get('severity')}`\n"
        f"- **Position:** `{pos_str}`\n"
        f"- **Detail:** {target.get('detail', '')}\n"
        f"- **Repro:** `python C:/Users/logan/Documents/Wistar/scripts/wistar_cli.py repro --project {project_dir.as_posix()} --run {run_dir.as_posix()} --finding {finding_id}`"
    )
    cmd = [
        sys.executable,
        str(cli_path),
        "--root",
        str(dailies_root),
        "add-ticket",
        "--dept",
        department,
        "--title",
        title,
        "--brief",
        brief,
        "--scene",
        str(report.get("scene_path", "")),
    ]
    if no_github:
        cmd.append("--no-github")
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "add-ticket failed").strip())
    created = json.loads(proc.stdout)
    ticket_id = str(created.get("id", ""))
    target["promoted_ticket"] = ticket_id
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return {
        "ok": True,
        "action": "ticket",
        "ticket_id": ticket_id,
        "state": build_state_payload(project_dir),
    }


def handle_tool_call(name: str, args: dict, default_project_dir: Path | None = None) -> dict:
    proj_dir = (
        Path(str(args["project_dir"])).expanduser().resolve()
        if args.get("project_dir")
        else _default_project_dir(default_project_dir)
    )

    if name == "open_wistar_lab":
        state = build_state_payload(proj_dir)
        runs = state.get("runs", [])
        focus_run = str(args.get("run_id") or "").strip() or (runs[0]["run_id"] if runs else "")
        focus_scene = str(args.get("scene") or "").strip()
        summary = f"Opened Wistar Lab for {state['project_name']}: {len(runs)} recorded run(s)."
        return _make_result(
            summary,
            {
                "project_name": state["project_name"],
                "focus_run_id": focus_run,
                "focus_scene": focus_scene,
                "run_count": len(runs),
            },
        )

    if name == "app_get_state":
        return _make_result("Loaded Wistar Lab state.", build_state_payload(proj_dir))

    if name == "app_start_run":
        return _start_background_run(proj_dir, args)

    if name == "app_start_repro":
        return _start_background_repro(proj_dir, args)

    if name == "app_start_full_video":
        return _start_background_video(proj_dir, args)

    if name == "app_mark_viewed":
        run_id = str(args.get("run_id") or "").strip()
        run_dir = (proj_dir / ".wistar" / "runs" / run_id).resolve()
        ts = touch_run_viewed(run_dir)
        return _make_result("Updated last_viewed_at.", {"ok": bool(ts), "last_viewed_at": ts})

    if name == "app_toggle_pin":
        run_id = str(args.get("run_id") or "").strip()
        pinned = bool(args.get("pinned", True))
        run_dir = (proj_dir / ".wistar" / "runs" / run_id).resolve()
        set_run_pinned(run_dir, pinned)
        return _make_result("Updated pin.", {"ok": True, "pinned": pinned, "state": build_state_payload(proj_dir)})

    if name == "app_prune_cache":
        cfg = load_project_config(proj_dir)
        max_mb, unwatched_days = get_cache_policy(cfg)
        res = prune_runs_cache(proj_dir, max_cache_mb=max_mb, max_unwatched_days=unwatched_days)
        res["state"] = build_state_payload(proj_dir)
        return _make_result("Pruned run cache.", res)

    if name == "app_get_media":
        rel_path = str(args.get("rel_path") or "")
        media_path = resolve_safe_run_media(proj_dir, rel_path)
        size = media_path.stat().st_size
        guessed, _ = mimetypes.guess_type(str(media_path))
        mime_type = guessed or ("video/mp4" if media_path.suffix.lower() == ".mp4" else "application/octet-stream")
        if bool(args.get("chunked", False)):
            offset = max(0, int(args.get("offset") or 0))
            chunk_bytes = min(2_000_000, max(65_536, int(args.get("chunk_bytes") or 1_500_000)))
            with media_path.open("rb") as fh:
                fh.seek(offset)
                raw_chunk = fh.read(chunk_bytes)
            next_offset = offset + len(raw_chunk)
            return _make_result(
                f"Chunk {offset}-{next_offset} of {rel_path}",
                {
                    "chunk_b64": base64.b64encode(raw_chunk).decode("ascii"),
                    "offset": offset,
                    "next_offset": next_offset,
                    "total_bytes": size,
                    "done": next_offset >= size,
                    "mime_type": mime_type,
                },
            )
        if size > MAX_MCP_RAW_BYTES:
            return _make_result(
                f"Media too large for single MCP frame ({size} bytes); use chunked=true: {rel_path}",
                {"ok": False},
                is_error=True,
            )
        b64 = base64.b64encode(media_path.read_bytes()).decode("ascii")
        return _make_result(
            f"Loaded {rel_path}",
            {"data_url": f"data:{mime_type};base64,{b64}", "mime_type": mime_type, "size_bytes": size},
        )

    if name == "app_promote_to_gborde":
        res = promote_to_george_borde(proj_dir, args)
        return _make_result("Promoted to George Borde.", res)

    if name == "app_launch_godot_scene":
        scene_path = str(args.get("scene_path") or "").strip()
        if not scene_path.startswith("res://"):
            return _make_result("scene_path must start with res://", {"ok": False}, is_error=True)
        godot_exe = resolve_godot_executable("godot")
        subprocess.Popen(
            [godot_exe, "--path", str(proj_dir), scene_path],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return _make_result(f"Launched Godot on {scene_path}.", {"ok": True, "scene_path": scene_path})

    if name in ("wistar_run_trial", "wistar_run_soak"):
        mode = "quick" if name == "wistar_run_trial" else "soak"
        result = execute_trial(
            project_dir=proj_dir,
            scene=str(args["scene"]),
            mode=mode,
            zone=str(args.get("zone", "")),
            duration=args.get("duration_sec"),
            capture_repros=bool(args.get("capture_repros", mode == "quick")),
            post_digest=bool(args.get("post_digest", False)),
        )
        return _make_result(json.dumps(result, indent=2), result)

    if name == "wistar_repro_finding":
        result = execute_repro(
            project_dir=proj_dir,
            run_dir=Path(str(args["run_dir"])),
            finding_id=str(args.get("finding_id", "")),
        )
        return _make_result(json.dumps(result, indent=2), result)

    if name == "wistar_last_report":
        runs_dir = proj_dir / ".wistar" / "runs"
        candidates = sorted(runs_dir.glob("*/report.json")) if runs_dir.is_dir() else []
        if not candidates:
            return _make_result(json.dumps({"error": "No Wistar runs found"}), {}, is_error=True)
        data = json.loads(candidates[-1].read_text(encoding="utf-8"))
        return _make_result(json.dumps(data, indent=2), data)

    return _make_result(f"Unknown tool: {name}", {}, is_error=True)


def handle_rpc_request(
    req: dict,
    default_project_dir: Path | None = None,
    html_path: Path | None = None,
) -> dict | None:
    req_id = req.get("id")
    method = str(req.get("method", ""))
    params = req.get("params", {}) or {}

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}, "resources": {}},
                "serverInfo": {"name": "wistar", "version": "0.2.0"},
            },
        }
    if method == "notifications/initialized":
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "resources/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "resources": [
                    {
                        "uri": APP_URI,
                        "name": "Wistar Lab",
                        "description": "Interactive Project Wistar Playtest Lab",
                        "mimeType": APP_MIME,
                        "_meta": {"ui": {"prefersBorder": False}},
                    }
                ]
            },
        }
    if method == "resources/read":
        uri = str(params.get("uri", ""))
        if uri != APP_URI:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32602, "message": f"Unknown resource URI: {uri}"},
            }
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "contents": [
                    {
                        "uri": APP_URI,
                        "mimeType": APP_MIME,
                        "text": render_app_html(html_path),
                        "_meta": {"ui": {"prefersBorder": False}},
                    }
                ]
            },
        }
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": tool_definitions()}}
    if method == "tools/call":
        try:
            res = handle_tool_call(
                str(params.get("name", "")),
                dict(params.get("arguments", {}) or {}),
                default_project_dir=default_project_dir,
            )
            return {"jsonrpc": "2.0", "id": req_id, "result": res}
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": _make_result(str(exc), {"ok": False}, is_error=True),
            }
    if req_id is None:
        return None
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def serve_stdio(
    default_project_dir: Path | None = None,
    html_path: Path | None = None,
) -> None:
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")

    for line in sys.stdin:
        stripped = line.strip()
        if not stripped:
            continue
        try:
            req = json.loads(stripped)
        except json.JSONDecodeError as exc:
            err = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": f"Parse error: {exc}"},
            }
            sys.stdout.write(json.dumps(err) + "\n")
            sys.stdout.flush()
            continue
        if not isinstance(req, dict):
            continue
        resp = handle_rpc_request(
            req,
            default_project_dir=default_project_dir,
            html_path=html_path,
        )
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="wistar_mcp")
    parser.add_argument("--project", default="")
    parser.add_argument("--html", default="")
    args = parser.parse_args(argv)
    proj = Path(args.project).resolve() if args.project else None
    html = Path(args.html).resolve() if args.html else None
    serve_stdio(default_project_dir=proj, html_path=html)
    return 0

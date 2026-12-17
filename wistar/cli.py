import argparse
from datetime import datetime
import json
from pathlib import Path
import shutil

from .analyzer import analyze_run
from .cache import get_cache_policy, prune_runs_cache, touch_run_viewed, utc_now_iso
from .config import load_project_config, resolve_dailies_root, resolve_scene_spec
from .gborde_bridge import (
    build_bounce_message,
    build_gborde_publish_payload,
    build_morning_lab_digest,
    post_digest_to_george_borde,
)
from .godot_runner import run_headless_patrol, run_windowed_replay
from .renderer import encode_repro_gif, encode_video_mp4, render_coverage_map


def _build_replay_slice(replay_data: dict, target_tick: int, lead_ticks: int = 180, tail_ticks: int = 60) -> dict:
    frames = replay_data.get("frames", [])
    trail = replay_data.get("trail", [])
    start_tick = max(0, target_tick - lead_ticks)
    end_tick = target_tick + tail_ticks
    sliced = [f for f in frames if start_tick <= int(f.get("tick", 0)) <= end_tick]
    if not sliced and frames:
        sliced = frames[: min(len(frames), 180)]

    start_pos: list[float] = []
    if trail:
        sample_idx = min(len(trail) - 1, max(0, start_tick // 12))
        pt = trail[sample_idx]
        if isinstance(pt, list) and len(pt) >= 3:
            start_pos = [float(pt[0]), float(pt[1]) + 0.1, float(pt[2])]

    return {
        "runner_mode": "replay",
        "scene_path": str(replay_data.get("scene_path", "")),
        "start_pos": start_pos,
        "replay_frames": sliced,
        "capture_stride": 5,
    }


def execute_repro(
    project_dir: Path,
    run_dir: Path,
    finding_id: str = "",
    godot_arg: str = "godot",
    slot: int = 1,
    rendering_driver: str = "",
) -> dict:
    report_path = run_dir / "report.json"
    replay_path = run_dir / "replay.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    replay_data = json.loads(replay_path.read_text(encoding="utf-8"))
    findings = report.get("findings", [])

    targets = [f for f in findings if not finding_id or f.get("id") == finding_id]
    if not targets:
        raise ValueError(f"Finding '{finding_id}' not found in {report_path}")

    cfg = load_project_config(project_dir)
    created_gifs: list[str] = []
    for f in targets:
        fid = str(f.get("id", "W-001"))
        slice_cfg = _build_replay_slice(replay_data, int(f.get("tick", 0)))
        slice_cfg["player_group"] = str(cfg.get("player_group", "player"))
        slice_cfg["actions"] = dict(cfg.get("actions", {}))
        repro_work = run_dir / "repros" / f"_{fid}_tmp"
        try:
            code, frames_dir, _log = run_windowed_replay(
                project_dir=project_dir,
                replay_cfg=slice_cfg,
                out_dir=repro_work,
                godot_arg=godot_arg,
                slot=slot,
                rendering_driver=rendering_driver,
            )
            out_gif = run_dir / "repros" / f"{fid}.gif"
            if code == 0:
                saved = encode_repro_gif(frames_dir, out_gif)
                if saved is not None:
                    f["repro_gif"] = saved.resolve().as_posix()
                    created_gifs.append(f["repro_gif"])
        finally:
            if repro_work.exists():
                shutil.rmtree(repro_work, ignore_errors=True)

    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    return {"run_dir": str(run_dir), "gifs": created_gifs}


def execute_full_video(
    project_dir: Path,
    run_dir: Path,
    godot_arg: str = "godot",
    slot: int = 1,
    rendering_driver: str = "",
    fps: int = 12,
) -> dict:
    resolved_project = project_dir.resolve()
    report_path = run_dir / "report.json"
    replay_path = run_dir / "replay.json"
    report = json.loads(report_path.read_text(encoding="utf-8"))
    replay_data = json.loads(replay_path.read_text(encoding="utf-8"))
    cfg = load_project_config(resolved_project)

    frames = replay_data.get("frames", [])
    trail = replay_data.get("trail", [])
    start_pos: list[float] = []
    if trail and isinstance(trail[0], list) and len(trail[0]) >= 3:
        start_pos = [float(trail[0][0]), float(trail[0][1]) + 0.1, float(trail[0][2])]

    stride = max(1, round(60 / max(1, fps)))
    replay_cfg = {
        "runner_mode": "replay",
        "scene_path": str(replay_data.get("scene_path") or report.get("scene_path", "")),
        "start_pos": start_pos,
        "replay_frames": frames,
        "capture_stride": stride,
        "player_group": str(cfg.get("player_group", "player")),
        "actions": dict(cfg.get("actions", {})),
    }

    video_work = run_dir / "_full_video_tmp"
    out_mp4 = run_dir / "full_run.mp4"
    timeout_sec = max(60.0, (len(frames) / 15.0) + 45.0)
    saved_path: Path | None = None
    try:
        code, frames_dir, log_txt = run_windowed_replay(
            project_dir=resolved_project,
            replay_cfg=replay_cfg,
            out_dir=video_work,
            godot_arg=godot_arg,
            slot=slot,
            rendering_driver=rendering_driver,
            timeout_sec=timeout_sec,
        )
        if code != 0:
            raise RuntimeError(f"Windowed full-run replay exited with {code}: {log_txt[-400:]}")
        saved_path = encode_video_mp4(frames_dir, out_mp4, fps=fps)
    finally:
        if video_work.exists():
            shutil.rmtree(video_work, ignore_errors=True)

    if saved_path is None:
        raise RuntimeError("No frames captured for full_run.mp4.")

    report["full_video"] = saved_path.resolve().as_posix()
    report["last_viewed_at"] = utc_now_iso()
    if not report.get("created_at"):
        report["created_at"] = report["last_viewed_at"]
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    max_mb, unwatched_days = get_cache_policy(cfg)
    prune_runs_cache(
        resolved_project,
        max_cache_mb=max_mb,
        max_unwatched_days=unwatched_days,
        keep_run_ids={str(report.get("run_id") or run_dir.name)},
    )
    return {
        "run_dir": str(run_dir),
        "video": saved_path.resolve().as_posix(),
        "size_bytes": saved_path.stat().st_size,
    }


def execute_trial(
    project_dir: Path,
    scene: str,
    mode: str = "",
    zone: str = "",
    duration: float | None = None,
    seed: int = 1337,
    godot_arg: str = "godot",
    capture_repros: bool = False,
    record_video: bool = False,
    post_digest: bool = False,
    rendering_driver: str = "",
) -> dict:
    resolved_project = project_dir.resolve()
    cfg = load_project_config(resolved_project)
    harness_cfg = resolve_scene_spec(
        cfg=cfg,
        scene_arg=scene,
        mode=mode,
        zone_name=zone,
        duration_override=duration,
        seed=seed,
    )

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    run_id = f"{stamp}_{harness_cfg['scene_key']}_{harness_cfg['trial_mode']}"
    run_dir = resolved_project / ".wistar" / "runs" / run_id
    run_dir.mkdir(parents=True, exist_ok=True)

    exit_code, raw_report, runtime_errors, _log = run_headless_patrol(
        project_dir=resolved_project,
        harness_cfg=harness_cfg,
        out_dir=run_dir,
        godot_arg=godot_arg,
    )
    if exit_code != 0 and not raw_report:
        runtime_errors.append(f"Godot exited with code {exit_code} without producing raw_report.json")

    report = analyze_run(
        raw_report=raw_report,
        runtime_errors=runtime_errors,
        run_id=run_id,
        scene_key=harness_cfg["scene_key"],
    )
    now_iso = utc_now_iso()
    report["created_at"] = now_iso
    report["last_viewed_at"] = now_iso

    report_path = run_dir / "report.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")

    if capture_repros and report.get("findings"):
        hard_or_first = [f for f in report["findings"] if f.get("severity") == "hard_fail"] or report["findings"][:2]
        for idx, target in enumerate(hard_or_first[:3], start=1):
            execute_repro(
                project_dir=resolved_project,
                run_dir=run_dir,
                finding_id=str(target.get("id", "")),
                godot_arg=godot_arg,
                slot=min(idx, 3),
                rendering_driver=rendering_driver,
            )
        report = json.loads(report_path.read_text(encoding="utf-8"))

    video_path = ""
    if record_video:
        vid_res = execute_full_video(
            project_dir=resolved_project,
            run_dir=run_dir,
            godot_arg=godot_arg,
            slot=1,
            rendering_driver=rendering_driver,
        )
        video_path = str(vid_res.get("video", ""))
        report = json.loads(report_path.read_text(encoding="utf-8"))

    map_path = render_coverage_map(report, run_dir / "coverage_map.png")
    gborde_payload = build_gborde_publish_payload(report, map_path)
    (run_dir / "gborde_payload.json").write_text(json.dumps(gborde_payload, indent=2), encoding="utf-8")

    digest_text = build_morning_lab_digest(report, run_dir, map_path)
    (run_dir / "digest.txt").write_text(digest_text, encoding="utf-8")

    bounce_text = build_bounce_message(report, run_dir) if report["verdict"] == "fail" else ""
    digest_posted = False
    digest_note = ""
    if post_digest and harness_cfg["trial_mode"] == "soak":
        dailies_root = resolve_dailies_root(cfg)
        if dailies_root is not None:
            digest_posted, digest_note = post_digest_to_george_borde(cfg, dailies_root, digest_text)

    max_mb, unwatched_days = get_cache_policy(cfg)
    prune_info = prune_runs_cache(
        resolved_project,
        max_cache_mb=max_mb,
        max_unwatched_days=unwatched_days,
        keep_run_ids={run_id},
    )

    return {
        "run_id": run_id,
        "run_dir": str(run_dir),
        "report_path": str(report_path),
        "coverage_map": str(map_path),
        "full_video": video_path,
        "report": report,
        "gborde_payload": gborde_payload,
        "bounce_message": bounce_text,
        "digest_text": digest_text,
        "digest_posted": digest_posted,
        "digest_note": digest_note,
        "prune": prune_info,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="wistar", description="Project Wistar — Godot 4 Mazerunner playtest harness")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="Run a quick trial or overnight soak")
    p_run.add_argument("--project", default=".")
    p_run.add_argument("--scene", required=True)
    p_run.add_argument("--mode", default="", choices=["", "quick", "soak"])
    p_run.add_argument("--zone", default="")
    p_run.add_argument("--duration", type=float, default=None)
    p_run.add_argument("--seed", type=int, default=1337)
    p_run.add_argument("--godot", default="godot")
    p_run.add_argument("--capture-repros", action="store_true")
    p_run.add_argument("--record-video", action="store_true")
    p_run.add_argument("--post-digest", action="store_true")
    p_run.add_argument("--rendering-driver", default="")
    p_run.add_argument("--json", action="store_true")

    p_repro = sub.add_parser("repro", help="Capture windowed 3-4s GIF for a finding")
    p_repro.add_argument("--project", default=".")
    p_repro.add_argument("--run", required=True)
    p_repro.add_argument("--finding", default="")
    p_repro.add_argument("--godot", default="godot")
    p_repro.add_argument("--slot", type=int, choices=[1, 2, 3], default=1)
    p_repro.add_argument("--rendering-driver", default="")

    p_vid = sub.add_parser("video", help="Render full-run H.264 MP4 video from replay.json")
    p_vid.add_argument("--project", default=".")
    p_vid.add_argument("--run", required=True)
    p_vid.add_argument("--fps", type=int, default=12)
    p_vid.add_argument("--godot", default="godot")
    p_vid.add_argument("--slot", type=int, choices=[1, 2, 3], default=1)
    p_vid.add_argument("--rendering-driver", default="")

    p_prune = sub.add_parser("prune", help="Prune expired (>14d unwatched) or over-quota (>2GB) runs")
    p_prune.add_argument("--project", default=".")

    p_list = sub.add_parser("list-scenes", help="List scenes configured in .wistar/project.json")
    p_list.add_argument("--project", default=".")

    p_rep = sub.add_parser("report", help="Show the latest Wistar report")
    p_rep.add_argument("--project", default=".")
    p_rep.add_argument("--run", default="")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "list-scenes":
        cfg = load_project_config(Path(args.project))
        print(json.dumps(cfg.get("scenes", {}), indent=2))
        return 0

    if args.command == "report":
        proj = Path(args.project).resolve()
        if args.run:
            rep_file = Path(args.run) / "report.json"
        else:
            runs_dir = proj / ".wistar" / "runs"
            candidates = sorted(runs_dir.glob("*/report.json")) if runs_dir.is_dir() else []
            if not candidates:
                print(json.dumps({"error": "No Wistar runs found"}))
                return 1
            rep_file = candidates[-1]
        print(rep_file.read_text(encoding="utf-8"))
        return 0

    if args.command == "repro":
        res = execute_repro(
            project_dir=Path(args.project),
            run_dir=Path(args.run),
            finding_id=args.finding,
            godot_arg=args.godot,
            slot=args.slot,
            rendering_driver=args.rendering_driver,
        )
        print(json.dumps(res, indent=2))
        return 0

    if args.command == "video":
        res = execute_full_video(
            project_dir=Path(args.project),
            run_dir=Path(args.run),
            godot_arg=args.godot,
            slot=args.slot,
            rendering_driver=args.rendering_driver,
            fps=args.fps,
        )
        print(json.dumps(res, indent=2))
        return 0

    if args.command == "prune":
        proj = Path(args.project).resolve()
        cfg = load_project_config(proj)
        max_mb, unwatched_days = get_cache_policy(cfg)
        res = prune_runs_cache(proj, max_cache_mb=max_mb, max_unwatched_days=unwatched_days)
        print(json.dumps(res, indent=2))
        return 0

    if args.command == "run":
        res = execute_trial(
            project_dir=Path(args.project),
            scene=args.scene,
            mode=args.mode,
            zone=args.zone,
            duration=args.duration,
            seed=args.seed,
            godot_arg=args.godot,
            capture_repros=args.capture_repros,
            record_video=args.record_video,
            post_digest=args.post_digest,
            rendering_driver=args.rendering_driver,
        )
        if args.json:
            print(json.dumps(res, indent=2))
        else:
            rep = res["report"]
            print(f"[{rep['verdict'].upper()}] {rep['summary']}")
            print(f"Map: {res['coverage_map']}")
            if res["bounce_message"]:
                print(res["bounce_message"])
        verdict = res["report"]["verdict"]
        return 2 if verdict == "fail" else 0
    return 0

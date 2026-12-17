import json
import os
from pathlib import Path
import re
import shutil


def load_project_config(project_dir: Path) -> dict:
    resolved = project_dir.resolve()
    cfg_path = resolved / ".wistar" / "project.json"
    if not cfg_path.is_file():
        raise FileNotFoundError(f"Missing Wistar config: {cfg_path}")
    data = json.loads(cfg_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError(f"Invalid Wistar config JSON object: {cfg_path}")
    data["_project_dir"] = str(resolved)
    return data


def resolve_scene_spec(
    cfg: dict,
    scene_arg: str,
    mode: str = "",
    zone_name: str = "",
    duration_override: float | None = None,
    seed: int = 1337,
) -> dict:
    scenes = cfg.get("scenes", {})
    scene_key = scene_arg.strip()
    scene_entry: dict = {}
    if scene_key in scenes and isinstance(scenes[scene_key], dict):
        scene_entry = dict(scenes[scene_key])
    elif scene_key.startswith("res://"):
        for k, v in scenes.items():
            if isinstance(v, dict) and str(v.get("path", "")) == scene_key:
                scene_key = k
                scene_entry = dict(v)
                break
        if not scene_entry:
            scene_entry = {"path": scene_key}
    else:
        available = ", ".join(sorted(scenes.keys()))
        raise ValueError(f"Unknown scene '{scene_arg}'. Available: {available}")

    scene_path = str(scene_entry.get("path", "")).strip()
    if not scene_path:
        raise ValueError(f"Scene '{scene_key}' has no 'path' configured")

    trial_mode = mode.strip() or str(scene_entry.get("default_mode", "quick"))
    if trial_mode not in ("quick", "soak"):
        raise ValueError(f"Invalid mode '{trial_mode}'; expected 'quick' or 'soak'")

    zones = scene_entry.get("zones", {})
    zone_cfg: dict = {}
    effective_zone = zone_name.strip() or "default"
    if zone_name.strip():
        if not isinstance(zones, dict) or zone_name.strip() not in zones:
            avail_z = ", ".join(sorted(zones.keys())) if isinstance(zones, dict) else "none"
            raise ValueError(f"Unknown zone '{zone_name}' for scene '{scene_key}' (available: {avail_z})")
        zone_cfg = dict(zones[zone_name.strip()])

    default_dur = float(scene_entry.get("duration_sec", 18.0 if trial_mode == "quick" else 180.0))
    if duration_override is not None and duration_override > 0.0:
        duration_sec = float(duration_override)
    elif "duration_sec" in zone_cfg:
        duration_sec = float(zone_cfg["duration_sec"])
    else:
        duration_sec = default_dur

    radius = float(zone_cfg.get("radius", scene_entry.get("radius", 30.0)))
    airlock_test = bool(zone_cfg.get("airlock_test", scene_entry.get("airlock_test", False)))
    airlock_entry = zone_cfg.get("airlock_entry", scene_entry.get("airlock_entry", []))
    spawn = zone_cfg.get("spawn", scene_entry.get("spawn", []))

    return {
        "runner_mode": "patrol",
        "trial_mode": trial_mode,
        "scene_key": scene_key,
        "scene_path": scene_path,
        "zone": effective_zone,
        "duration_sec": duration_sec,
        "radius": radius,
        "spawn": spawn if isinstance(spawn, list) else [],
        "airlock_test": airlock_test,
        "airlock_entry": airlock_entry if isinstance(airlock_entry, list) else [],
        "kill_y": float(scene_entry.get("kill_y", cfg.get("kill_y", -25.0))),
        "expected_walk_speed": float(cfg.get("expected_walk_speed", 6.5)),
        "player_group": str(cfg.get("player_group", "player")),
        "actions": dict(cfg.get("actions", {})),
        "seed": int(seed),
        "time_scale": 3.0 if trial_mode == "quick" else 4.0,
    }


def resolve_godot_executable(godot_arg: str = "godot") -> str:
    resolved = shutil.which(godot_arg) or godot_arg
    if resolved.lower().endswith((".cmd", ".bat")) and os.path.isfile(resolved):
        try:
            text = Path(resolved).read_text(encoding="utf-8", errors="ignore")
            match = re.search(r'"([^"]+\.exe)"\s+%\*', text, re.IGNORECASE)
            if match and os.path.isfile(match.group(1)):
                return match.group(1)
        except OSError:
            pass
    return resolved


def resolve_dailies_root(cfg: dict) -> Path | None:
    project_dir = Path(str(cfg.get("_project_dir", "."))).resolve()
    rel = str(cfg.get("dailies_root", ".dailies")).strip()
    if not rel:
        return None
    cand = (project_dir / rel).resolve()
    return cand if cand.is_dir() else None

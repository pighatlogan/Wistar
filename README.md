# Project Wistar

Automated Godot 4 **Mazerunner** playtest agents, level-geometry & streaming probe suite, and **Wistar Lab** MCP App control panel.

## Features
- **Quick Trial vs. Overnight Soak:** Fast ~12–30s headless geometry checks on small scenes/zones, or multi-minute world & airlock soaks with Morning Lab Digests.
- **Whisker Steering & Intent-Aware Probes:** 5-ray obstacle avoidance for pathing (`navigate`), paired with deliberate `wall_probe_push` and `wall_probe_scrape` checks plus `hard_snag`, `capsule_pinch`, `wall_clip`, `void_fall`, `softlock`, `airlock_failure`, `stair_jitter`, `tight_squeeze`, and `camera_snap` classification.
- **Visual Reports & Flagged MP4 Replays:** Generates `960×960` top-down coverage maps (`coverage_map.png`), looping bug-repro GIFs, and full-run H.264 `.mp4` videos (`imageio-ffmpeg` / `ffmpeg`) with click-to-seek timestamp flags inside **Wistar Lab**.
- **Self-Cleaning Cache:** Tracks `last_viewed_at` and automatically prunes unpinned/unpromoted runs unwatched for >14 days or exceeding a 2 GB cap.
- **George Borde Integration:** Feeds `wistar` check badges & coverage maps into George Borde takes, posts Morning Lab Digests, and promotes individual findings into department tickets.

## Quick CLI Usage
```powershell
python scripts/wistar_cli.py run --project <godot_project> --scene <scene_key> --mode quick --capture-repros
python scripts/wistar_cli.py run --project <godot_project> --scene <scene_key> --mode soak --record-video --post-digest
python scripts/wistar_cli.py video --project <godot_project> --run <run_dir>
python scripts/wistar_cli.py prune --project <godot_project>
```

## Testing
```powershell
python -m unittest discover -s tests -v
```

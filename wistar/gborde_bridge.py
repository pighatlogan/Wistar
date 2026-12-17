from pathlib import Path
import subprocess
import sys


def build_gborde_publish_payload(report: dict, map_path: Path | None = None) -> dict:
    verdict = str(report.get("verdict", "pass"))
    findings = report.get("findings", [])
    compact_findings = [
        {
            "id": str(f.get("id", "")),
            "severity": str(f.get("severity", "soft_warn")),
            "kind": str(f.get("kind", "")),
            "pos": f.get("pos", [0.0, 0.0, 0.0]),
            "detail": str(f.get("detail", "")),
            "occurrences": int(f.get("occurrences", 1)),
            "repro_gif": str(f.get("repro_gif", "")),
        }
        for f in findings
    ]
    return {
        "check_status": verdict,
        "wistar_report": {
            "run_id": str(report.get("run_id", "")),
            "scene_key": str(report.get("scene_key", "")),
            "mode": str(report.get("mode", "quick")),
            "zone": str(report.get("zone", "default")),
            "verdict": verdict,
            "summary": str(report.get("summary", "")),
            "visited_voxels": int(report.get("visited_voxels", 0)),
            "simulated_sec": float(report.get("simulated_sec", 0.0)),
            "hard_fail_count": int(report.get("hard_fail_count", 0)),
            "soft_warn_count": int(report.get("soft_warn_count", 0)),
            "findings": compact_findings,
        },
        "wistar_map": str(map_path.resolve()) if map_path and map_path.is_file() else "",
    }


def build_bounce_message(report: dict, run_dir: Path) -> str:
    hard_fails = [f for f in report.get("findings", []) if f.get("severity") == "hard_fail"]
    lines = [
        f"WISTAR QUICK TRIAL FAILED ({report.get('scene_key', '')} / {report.get('zone', 'default')}):",
        report.get("summary", ""),
    ]
    for f in hard_fails:
        pos = f.get("pos", [0.0, 0.0, 0.0])
        gif = f.get("repro_gif", "")
        gif_note = f" | gif={gif}" if gif else ""
        lines.append(
            f"- [{f.get('id')}] {f.get('kind')} at ({pos[0]}, {pos[1]}, {pos[2]}): {f.get('detail')}{gif_note}"
        )
    lines.append(f"Run dir: {run_dir.resolve().as_posix()}")
    return "\n".join(lines)


def build_morning_lab_digest(report: dict, run_dir: Path, map_path: Path | None = None) -> str:
    findings = report.get("findings", [])
    verdict = str(report.get("verdict", "pass")).upper()
    lines = [
        f"Wistar Overnight Lab Digest — {report.get('scene_key', '')} ({report.get('zone', 'default')}) [{verdict}]",
        f"Summary: {report.get('summary', '')}",
        f"Coverage Map: {map_path.resolve().as_posix() if map_path else ''}",
    ]
    if not findings:
        lines.append("No geometry snags, softlocks, airlock issues, or warnings detected.")
    else:
        lines.append("Findings:")
        for f in findings:
            pos = f.get("pos", [0.0, 0.0, 0.0])
            sev = "FAIL" if f.get("severity") == "hard_fail" else "WARN"
            occ = int(f.get("occurrences", 1))
            occ_str = f" x{occ}" if occ > 1 else ""
            gif = f.get("repro_gif", "")
            gif_str = f" | GIF: {gif}" if gif else ""
            lines.append(
                f"- [{sev}] {f.get('id')} {f.get('kind')}{occ_str} @ ({pos[0]}, {pos[1]}, {pos[2]}): "
                f"{f.get('detail')}{gif_str}"
            )
            lines.append(
                f"  Repro: python wistar_cli.py repro --run {run_dir.resolve().as_posix()} --finding {f.get('id')}"
            )
    return "\n".join(lines)


def post_digest_to_george_borde(
    cfg: dict,
    dailies_root: Path,
    digest_text: str,
) -> tuple[bool, str]:
    cli_path = Path(str(cfg.get("george_borde_cli", ""))).expanduser()
    if not cli_path.is_file():
        return False, f"George Borde CLI not found: {cli_path}"
    cmd = [
        sys.executable,
        str(cli_path),
        "--root",
        str(dailies_root),
        "add-request",
        "--text",
        digest_text,
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        return False, (proc.stderr or proc.stdout or "Failed to post digest").strip()
    return True, (proc.stdout or "").strip()

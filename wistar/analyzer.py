import math


def _dist_xz(p1: list[float], p2: list[float]) -> float:
    dx = float(p1[0]) - float(p2[0])
    dz = float(p1[2]) - float(p2[2])
    return math.hypot(dx, dz)


def deduplicate_findings(raw_findings: list[dict], merge_radius: float = 1.5) -> list[dict]:
    merged: list[dict] = []
    for item in raw_findings:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind", "unknown"))
        severity = str(item.get("severity", "soft_warn"))
        pos = item.get("pos", [0.0, 0.0, 0.0])
        if not isinstance(pos, list) or len(pos) < 3:
            pos = [0.0, 0.0, 0.0]

        matched = None
        for existing in merged:
            if existing["kind"] == kind and existing["severity"] == severity:
                if _dist_xz(existing["pos"], pos) <= merge_radius:
                    matched = existing
                    break

        if matched is not None:
            matched["occurrences"] = int(matched.get("occurrences", 1)) + 1
        else:
            copy_item = dict(item)
            copy_item["pos"] = [round(float(pos[0]), 2), round(float(pos[1]), 2), round(float(pos[2]), 2)]
            copy_item["occurrences"] = int(copy_item.get("occurrences", 1))
            copy_item["time_sec"] = round(int(copy_item.get("tick", 0) or 0) / 60.0, 2)
            meta = copy_item.get("meta") if isinstance(copy_item.get("meta"), dict) else {}
            if "intent" not in copy_item:
                copy_item["intent"] = str(meta.get("intent") or "navigate")
            merged.append(copy_item)

    for idx, entry in enumerate(merged, start=1):
        entry["id"] = f"W-{idx:03d}"
    return merged


def grade_findings(findings: list[dict]) -> str:
    has_fail = any(str(f.get("severity")) == "hard_fail" for f in findings)
    if has_fail:
        return "fail"
    has_warn = any(str(f.get("severity")) == "soft_warn" for f in findings)
    if has_warn:
        return "warn"
    return "pass"


def analyze_run(
    raw_report: dict,
    runtime_errors: list[str] | None = None,
    run_id: str = "",
    scene_key: str = "",
) -> dict:
    raw_findings = list(raw_report.get("findings", []))
    for idx, err_line in enumerate(runtime_errors or [], start=1):
        raw_findings.append(
            {
                "id": f"ERR-{idx:03d}",
                "severity": "hard_fail",
                "kind": "runtime_error",
                "tick": 0,
                "pos": [0.0, 0.0, 0.0],
                "detail": err_line,
                "meta": {},
            }
        )

    findings = deduplicate_findings(raw_findings)
    verdict = grade_findings(findings)
    hard_fails = [f for f in findings if f.get("severity") == "hard_fail"]
    soft_warns = [f for f in findings if f.get("severity") == "soft_warn"]

    mode = str(raw_report.get("mode", "quick"))
    mode_label = "Quick Trial" if mode == "quick" else "Overnight Soak"
    voxels = int(raw_report.get("visited_voxels", 0))
    sim_sec = float(raw_report.get("simulated_sec", 0.0))

    warn_kinds = sorted({str(w.get("kind", "")) for w in soft_warns if w.get("kind")})
    fail_kinds = sorted({str(f.get("kind", "")) for f in hard_fails if f.get("kind")})

    parts = [
        mode_label,
        f"{voxels} voxels",
        f"{sim_sec:.1f}s sim",
        f"{len(hard_fails)} fails",
        f"{len(soft_warns)} warns",
    ]
    summary = " · ".join(parts)
    if fail_kinds:
        summary += f" ({', '.join(fail_kinds)})"
    elif warn_kinds:
        summary += f" ({', '.join(warn_kinds)})"

    return {
        "run_id": run_id,
        "scene_key": scene_key,
        "scene_path": str(raw_report.get("scene_path", "")),
        "mode": mode,
        "zone": str(raw_report.get("zone", "default")),
        "verdict": verdict,
        "summary": summary,
        "ticks_simulated": int(raw_report.get("ticks_simulated", 0)),
        "simulated_sec": sim_sec,
        "visited_voxels": voxels,
        "hard_fail_count": len(hard_fails),
        "soft_warn_count": len(soft_warns),
        "findings": findings,
        "trail": list(raw_report.get("trail", [])),
        "seed": int(raw_report.get("seed", 1337)),
        "runtime_errors": list(runtime_errors or []),
    }

import base64
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from PIL import Image

WISTAR_ROOT = Path(__file__).resolve().parent.parent
if str(WISTAR_ROOT) not in sys.path:
    sys.path.insert(0, str(WISTAR_ROOT))

from wistar.analyzer import analyze_run, deduplicate_findings, grade_findings
from wistar.cache import prune_runs_cache, set_run_pinned, touch_run_viewed
from wistar.config import load_project_config, resolve_scene_spec
from wistar.gborde_bridge import build_bounce_message, build_gborde_publish_payload, build_morning_lab_digest
from wistar.mcp_server import APP_MIME, APP_URI, ICON_PLACEHOLDER, handle_rpc_request
from wistar.renderer import encode_repro_gif, encode_video_mp4, render_coverage_map


class WistarCoreTests(unittest.TestCase):
    def test_blockgame_config_and_zone_resolution(self) -> None:
        bg_dir = Path("c:/Users/logan/Documents/BlockGame")
        cfg = load_project_config(bg_dir)
        self.assertEqual(cfg["project_name"], "BlockGame")

        quick_spec = resolve_scene_spec(cfg, "test_playground")
        self.assertEqual(quick_spec["trial_mode"], "quick")
        self.assertEqual(quick_spec["scene_path"], "res://levels/test_playground/test_playground.tscn")

        soak_spec = resolve_scene_spec(cfg, "loch1_world", zone_name="airlock_vestibule")
        self.assertEqual(soak_spec["trial_mode"], "soak")
        self.assertTrue(soak_spec["airlock_test"])
        self.assertEqual(soak_spec["spawn"], [106.0, 23.65, 128.0])

    def test_dedup_and_verdict_grading(self) -> None:
        raw = [
            {"severity": "soft_warn", "kind": "stair_jitter", "tick": 10, "pos": [1.0, 0.0, 1.0], "detail": "a"},
            {"severity": "soft_warn", "kind": "stair_jitter", "tick": 20, "pos": [1.4, 0.0, 1.2], "detail": "b"},
            {"severity": "hard_fail", "kind": "hard_snag", "tick": 40, "pos": [8.0, 0.0, 4.0], "detail": "snag"},
        ]
        deduped = deduplicate_findings(raw, merge_radius=1.5)
        self.assertEqual(len(deduped), 2)
        self.assertEqual(deduped[0]["occurrences"], 2)
        self.assertEqual(grade_findings(deduped), "fail")
        self.assertEqual(grade_findings([deduped[0]]), "warn")
        self.assertEqual(grade_findings([]), "pass")

    def test_render_map_and_gif_and_bridges(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            raw_report = {
                "scene_path": "res://levels/test_playground/test_playground.tscn",
                "mode": "quick",
                "zone": "default",
                "ticks_simulated": 600,
                "simulated_sec": 10.0,
                "visited_voxels": 22,
                "trail": [[0.0, 0.0, 0.0, True], [2.0, 0.0, 1.0, True], [4.0, 0.5, 2.0, False]],
                "findings": [
                    {"severity": "soft_warn", "kind": "stair_jitter", "tick": 120, "pos": [2.0, 0.0, 1.0], "detail": "jitter"}
                ],
                "seed": 42,
            }
            report = analyze_run(raw_report, run_id="test_run", scene_key="test_playground")
            self.assertEqual(report["verdict"], "warn")
            self.assertEqual(report["findings"][0]["time_sec"], 2.0)

            raw_report["findings"].append(
                {"severity": "hard_fail", "kind": "hard_snag", "tick": 122, "pos": [2.1, 0.0, 1.1], "detail": "snag"}
            )
            map_png = render_coverage_map(report, tmp_path / "coverage_map.png")
            self.assertTrue(map_png.is_file())
            with Image.open(map_png) as im:
                self.assertEqual(im.size, (960, 960))

            frames_dir = tmp_path / "frames"
            frames_dir.mkdir()
            for i in range(4):
                Image.new("RGB", (120, 80), (i * 50, 90, 160)).save(frames_dir / f"frame_{i:04d}.png")
            gif_path = encode_repro_gif(frames_dir, tmp_path / "repro.gif", fps=10)
            self.assertIsNotNone(gif_path)
            with Image.open(gif_path) as gim:
                self.assertEqual(gim.info.get("loop"), 0)

            gb_payload = build_gborde_publish_payload(report, map_png)
            self.assertEqual(gb_payload["check_status"], "warn")
            self.assertEqual(gb_payload["wistar_report"]["soft_warn_count"], 1)

            digest = build_morning_lab_digest(report, tmp_path, map_png)
            self.assertIn("Wistar Overnight Lab Digest", digest)

            bounce = build_bounce_message(report, tmp_path)
            self.assertIn("WISTAR QUICK TRIAL FAILED", bounce)

    def test_mcp_tools_list(self) -> None:
        resp = handle_rpc_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
        self.assertIsNotNone(resp)
        tools = {t["name"]: t for t in resp["result"]["tools"]}
        self.assertIn("open_wistar_lab", tools)
        self.assertIn("wistar_run_trial", tools)
        self.assertIn("wistar_run_soak", tools)
        open_meta = tools["open_wistar_lab"]["_meta"]
        self.assertEqual(open_meta["ui"]["resourceUri"], APP_URI)
        ep_types = {e["type"] for e in open_meta["com.google.antigravity/ui"]["entrypoints"]}
        self.assertEqual(ep_types, {"aux_pane", "global"})
        self.assertEqual(tools["app_get_state"]["_meta"]["ui"]["visibility"], ["app"])

    def test_mcp_resources_and_open_and_media(self) -> None:
        bg_dir = Path("c:/Users/logan/Documents/BlockGame")
        init_resp = handle_rpc_request({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertIn("resources", init_resp["result"]["capabilities"])
        self.assertIn("tools", init_resp["result"]["capabilities"])

        res_list = handle_rpc_request({"jsonrpc": "2.0", "id": 2, "method": "resources/list", "params": {}})
        resources = res_list["result"]["resources"]
        self.assertEqual(resources[0]["uri"], APP_URI)
        self.assertEqual(resources[0]["mimeType"], APP_MIME)

        res_read = handle_rpc_request(
            {"jsonrpc": "2.0", "id": 3, "method": "resources/read", "params": {"uri": APP_URI}}
        )
        html = res_read["result"]["contents"][0]["text"]
        self.assertLess(len(html.encode("utf-8")), 10 * 1024 * 1024)
        self.assertNotIn(ICON_PLACEHOLDER, html)
        self.assertIn("data:image/png;base64,", html)

        open_resp = handle_rpc_request(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "open_wistar_lab", "arguments": {}},
            },
            default_project_dir=bg_dir,
        )
        self.assertFalse(open_resp["result"].get("isError", False))

        state_resp = handle_rpc_request(
            {
                "jsonrpc": "2.0",
                "id": 5,
                "method": "tools/call",
                "params": {"name": "app_get_state", "arguments": {}},
            },
            default_project_dir=bg_dir,
        )
        sc = state_resp["result"]["structuredContent"]
        self.assertIn("test_playground", sc["scenes"])
        self.assertGreaterEqual(len(sc["runs"]), 1)
        for r in sc["runs"]:
            for f in r.get("findings", []):
                self.assertIn("time_sec", f)

        first_map = sc["runs"][0]["coverage_map_rel"]
        media_resp = handle_rpc_request(
            {
                "jsonrpc": "2.0",
                "id": 6,
                "method": "tools/call",
                "params": {"name": "app_get_media", "arguments": {"rel_path": first_map}},
            },
            default_project_dir=bg_dir,
        )
        self.assertTrue(media_resp["result"]["structuredContent"]["data_url"].startswith("data:image/png;base64,"))

        bad_media = handle_rpc_request(
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {"name": "app_get_media", "arguments": {"rel_path": "../project.json"}},
            },
            default_project_dir=bg_dir,
        )
        self.assertTrue(bad_media["result"]["isError"])

    def test_promote_to_temp_gborde(self) -> None:
        gb_cli = Path("C:/Users/logan/Documents/GeorgeBorde/scripts/dailies_cli.py")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            proj_dir = tmp_path / "proj"
            (proj_dir / ".wistar" / "runs" / "run_001").mkdir(parents=True)
            (proj_dir / ".wistar" / "project.json").write_text(
                json.dumps(
                    {
                        "project_name": "TmpProj",
                        "george_borde_cli": str(gb_cli),
                        "scenes": {"demo": {"path": "res://demo.tscn"}},
                    }
                ),
                encoding="utf-8",
            )
            rep_path = proj_dir / ".wistar" / "runs" / "run_001" / "report.json"
            rep_path.write_text(
                json.dumps(
                    {
                        "run_id": "run_001",
                        "scene_key": "demo",
                        "scene_path": "res://demo.tscn",
                        "zone": "default",
                        "verdict": "fail",
                        "summary": "Quick Trial · 10 voxels · 5.0s sim · 1 fails · 0 warns",
                        "findings": [
                            {
                                "id": "W-001",
                                "severity": "hard_fail",
                                "kind": "hard_snag",
                                "pos": [1.0, 2.0, 3.0],
                                "detail": "Snagged on corner",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            dailies_root = tmp_path / ".dailies"
            subprocess.run([sys.executable, str(gb_cli), "--root", str(dailies_root), "init"], check=True, capture_output=True)

            prom_resp = handle_rpc_request(
                {
                    "jsonrpc": "2.0",
                    "id": 8,
                    "method": "tools/call",
                    "params": {
                        "name": "app_promote_to_gborde",
                        "arguments": {
                            "run_id": "run_001",
                            "finding_id": "W-001",
                            "action": "ticket",
                            "department": "world_levels",
                            "dailies_root_override": str(dailies_root),
                            "no_github": True,
                        },
                    },
                },
                default_project_dir=proj_dir,
            )
            sc = prom_resp["result"]["structuredContent"]
            self.assertTrue(sc["ok"])
            self.assertTrue(sc["ticket_id"].startswith(("LVL-", "QA-")))
            saved_rep = json.loads(rep_path.read_text(encoding="utf-8"))
            self.assertEqual(saved_rep["findings"][0]["promoted_ticket"], sc["ticket_id"])

    def test_video_encode_chunked_media_and_cache_pruning(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            proj = Path(tmp) / "proj"
            runs = proj / ".wistar" / "runs"
            (proj / ".wistar").mkdir(parents=True)
            (proj / ".wistar" / "project.json").write_text(
                json.dumps({"project_name": "CacheTest", "cache": {"max_mb": 2048, "unwatched_days": 14}}),
                encoding="utf-8",
            )

            now = datetime(2026, 12, 17, 18, 0, 0, tzinfo=timezone.utc)
            old_ts = (now - timedelta(days=16)).isoformat().replace("+00:00", "Z")
            fresh_ts = (now - timedelta(days=3)).isoformat().replace("+00:00", "Z")

            def make_run(rid: str, viewed_at: str, blob_bytes: int, pinned: bool = False, promoted: bool = False) -> Path:
                rdir = runs / rid
                rdir.mkdir(parents=True)
                findings = [{"id": "W-001", "promoted_ticket": "LVL-01"}] if promoted else []
                (rdir / "report.json").write_text(
                    json.dumps(
                        {
                            "run_id": rid,
                            "created_at": old_ts,
                            "last_viewed_at": viewed_at,
                            "pinned": pinned,
                            "findings": findings,
                        }
                    ),
                    encoding="utf-8",
                )
                (rdir / "payload.bin").write_bytes(b"x" * blob_bytes)
                return rdir

            r_expired = make_run("run_expired", old_ts, 400_000)
            r_pinned = make_run("run_pinned", old_ts, 400_000, pinned=True)
            r_promoted = make_run("run_promoted", old_ts, 400_000, promoted=True)
            r_fresh_older = make_run("run_fresh_older", (now - timedelta(days=5)).isoformat().replace("+00:00", "Z"), 700_000)
            r_fresh_newer = make_run("run_fresh_newer", fresh_ts, 700_000)

            touch_run_viewed(r_fresh_newer, now_utc=now)
            set_run_pinned(r_pinned, True)

            res = prune_runs_cache(proj, max_cache_mb=1.6, max_unwatched_days=14, now_utc=now)
            self.assertIn("run_expired", res["deleted_runs"])
            self.assertIn("run_fresh_older", res["deleted_runs"])
            self.assertFalse(r_expired.exists())
            self.assertFalse(r_fresh_older.exists())
            self.assertTrue(r_pinned.exists())
            self.assertTrue(r_promoted.exists())
            self.assertTrue(r_fresh_newer.exists())

            frames_dir = r_fresh_newer / "_frames"
            frames_dir.mkdir()
            for idx in range(6):
                Image.new("RGB", (120, 80), (idx * 30, 120, 200)).save(frames_dir / f"frame_{idx:04d}.png")
            mp4 = encode_video_mp4(frames_dir, r_fresh_newer / "full_run.mp4", fps=12)
            self.assertIsNotNone(mp4)
            self.assertTrue(mp4.is_file())
            self.assertGreater(mp4.stat().st_size, 200)

            c1 = handle_rpc_request(
                {
                    "jsonrpc": "2.0",
                    "id": 9,
                    "method": "tools/call",
                    "params": {
                        "name": "app_get_media",
                        "arguments": {
                            "rel_path": "run_fresh_newer/full_run.mp4",
                            "chunked": True,
                            "offset": 0,
                            "chunk_bytes": 65536,
                        },
                    },
                },
                default_project_dir=proj,
            )["result"]["structuredContent"]
            self.assertEqual(c1["mime_type"], "video/mp4")
            self.assertTrue(c1["done"])
            self.assertEqual(len(base64.b64decode(c1["chunk_b64"])), mp4.stat().st_size)

            mark = handle_rpc_request(
                {"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "app_mark_viewed", "arguments": {"run_id": "run_fresh_newer"}}},
                default_project_dir=proj,
            )["result"]["structuredContent"]
            self.assertTrue(mark["ok"])

            pin = handle_rpc_request(
                {"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {"name": "app_toggle_pin", "arguments": {"run_id": "run_fresh_newer", "pinned": True}}},
                default_project_dir=proj,
            )["result"]["structuredContent"]
            self.assertTrue(pin["pinned"])


if __name__ == "__main__":
    unittest.main()

import ctypes
from ctypes import wintypes
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import uuid

from .config import resolve_godot_executable


WISTAR_ROOT = Path(__file__).resolve().parent.parent
BRIDGE_DIR = WISTAR_ROOT / "godot_bridge"

SLOT_POSITIONS = {
    1: "40,40",
    2: "620,40",
    3: "1200,40",
}

SW_SHOWNOACTIVATE = 4
GWL_EXSTYLE = -20
WS_EX_NOACTIVATE = 0x08000000
HWND_BOTTOM = wintypes.HWND(1)
SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOACTIVATE = 0x0010
TH32CS_SNAPPROCESS = 0x00000002
INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", wintypes.WCHAR * 260),
    ]


def _stage_bridge(project_dir: Path, run_id: str) -> tuple[Path, str]:
    tmp_name = f"_wistar_tmp_{run_id}"
    tmp_dir = project_dir / tmp_name
    tmp_dir.mkdir(parents=True, exist_ok=True)
    for gd_file in BRIDGE_DIR.glob("*.gd"):
        shutil.copy2(gd_file, tmp_dir / gd_file.name)
    harness_tscn = tmp_dir / "harness.tscn"
    harness_tscn.write_text(
        "[gd_scene format=3]\n\n"
        f'[ext_resource type="Script" path="res://{tmp_name}/wistar_harness.gd" id="1_harness"]\n'
        f'[ext_resource type="Script" path="res://{tmp_name}/wistar_input_driver.gd" id="2_driver"]\n'
        f'[ext_resource type="Script" path="res://{tmp_name}/wistar_probes.gd" id="3_probes"]\n'
        f'[ext_resource type="Script" path="res://{tmp_name}/wistar_explorer.gd" id="4_explorer"]\n\n'
        '[node name="WistarHarness" type="Node"]\n'
        'script = ExtResource("1_harness")\n\n'
        '[node name="InputDriver" type="Node" parent="."]\n'
        'script = ExtResource("2_driver")\n\n'
        '[node name="Probes" type="Node" parent="."]\n'
        'script = ExtResource("3_probes")\n\n'
        '[node name="Explorer" type="Node" parent="."]\n'
        'script = ExtResource("4_explorer")\n',
        encoding="utf-8",
    )
    return tmp_dir, f"res://{tmp_name}/harness.tscn"


def _cleanup_staged(tmp_dir: Path) -> None:
    if tmp_dir.exists():
        shutil.rmtree(tmp_dir, ignore_errors=True)


def extract_runtime_errors(output_text: str) -> list[str]:
    errors: list[str] = []
    seen: set[str] = set()
    for raw_line in output_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        is_script_err = (
            line.startswith("SCRIPT ERROR:")
            or "Parse Error:" in line
            or "Compile Error:" in line
            or "WistarHarness" in line and ("failed" in line or "could not find" in line)
        )
        if is_script_err and line not in seen:
            seen.add(line)
            errors.append(line)
    return errors


def _run_windows_backgrounded(
    cmd: list[str], env: dict[str, str], timeout_sec: float, log_path: Path
) -> tuple[int, str]:
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    enum_proc_type = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32FirstW.restype = wintypes.BOOL
    kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    kernel32.Process32NextW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.GetWindowLongW.restype = wintypes.LONG
    user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.LONG]
    user32.SetWindowLongW.restype = wintypes.LONG
    user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint,
    ]
    user32.SetWindowPos.restype = wintypes.BOOL
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]
    user32.SetForegroundWindow.restype = wintypes.BOOL
    user32.EnumWindows.argtypes = [enum_proc_type, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL

    prev_hwnd = user32.GetForegroundWindow()
    startupinfo = subprocess.STARTUPINFO()
    startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startupinfo.wShowWindow = SW_SHOWNOACTIVATE

    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_handle = log_path.open("w", encoding="utf-8", errors="replace")
    proc = subprocess.Popen(
        cmd,
        env=env,
        startupinfo=startupinfo,
        stdout=log_handle,
        stderr=subprocess.STDOUT,
    )
    seen_hwnds: set[int] = set()
    active_pids: set[int] = {proc.pid}
    deadline = time.monotonic() + timeout_sec

    def collect_tree_pids(root_pid: int) -> set[int]:
        snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if snap == INVALID_HANDLE_VALUE:
            return {root_pid}
        children_map: dict[int, list[int]] = {}
        try:
            entry = PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                children_map.setdefault(int(entry.th32ParentProcessID), []).append(int(entry.th32ProcessID))
                ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            kernel32.CloseHandle(snap)
        pids: set[int] = {root_pid}
        queue = [root_pid]
        while queue:
            cur = queue.pop()
            for child in children_map.get(cur, []):
                if child not in pids:
                    pids.add(child)
                    queue.append(child)
        return pids

    def hwnd_pid(hwnd: wintypes.HWND) -> int:
        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value)

    def push_back(hwnd: wintypes.HWND) -> None:
        ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        if (ex_style & WS_EX_NOACTIVATE) == 0:
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex_style | WS_EX_NOACTIVATE)
        user32.SetWindowPos(hwnd, HWND_BOTTOM, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)

    def enum_cb(hwnd: wintypes.HWND, _lparam: wintypes.LPARAM) -> bool:
        if hwnd_pid(hwnd) in active_pids and user32.IsWindowVisible(hwnd):
            hv = int(hwnd)
            if hv not in seen_hwnds:
                seen_hwnds.add(hv)
                push_back(hwnd)
        return True

    callback = enum_proc_type(enum_cb)
    while proc.poll() is None:
        if time.monotonic() > deadline:
            proc.kill()
            break
        active_pids = collect_tree_pids(proc.pid)
        user32.EnumWindows(callback, 0)
        fg_hwnd = user32.GetForegroundWindow()
        if fg_hwnd and hwnd_pid(fg_hwnd) in active_pids:
            push_back(fg_hwnd)
            if prev_hwnd and int(prev_hwnd) != int(fg_hwnd) and user32.IsWindow(prev_hwnd):
                user32.SetForegroundWindow(prev_hwnd)
        time.sleep(0.025)

    proc.wait(timeout=5)
    log_handle.close()
    log_txt = log_path.read_text(encoding="utf-8", errors="replace") if log_path.is_file() else ""
    return int(proc.returncode or 0), log_txt


def run_headless_patrol(
    project_dir: Path,
    harness_cfg: dict,
    out_dir: Path,
    godot_arg: str = "godot",
    timeout_sec: float = 180.0,
) -> tuple[int, dict, list[str], str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    cfg_path = out_dir / "harness_config.json"
    cfg_path.write_text(json.dumps(harness_cfg, indent=2), encoding="utf-8")

    run_id = uuid.uuid4().hex[:8]
    godot_exe = resolve_godot_executable(godot_arg)
    env = dict(os.environ)
    env["BLOCKGAME_NO_MOUSE_CAPTURE"] = "1"

    tmp_dir, scene_res = _stage_bridge(project_dir, run_id)
    try:
        dur = float(harness_cfg.get("duration_sec", 18.0))
        quit_after = max(900, int(dur * 60) + 600)
        cmd = [
            godot_exe,
            "--headless",
            "--fixed-fps",
            "60",
            "--quit-after",
            str(quit_after),
            "--path",
            str(project_dir),
            scene_res,
            "--",
            f"--config={cfg_path.as_posix()}",
            f"--out={out_dir.as_posix()}",
            "--no-mouse-capture",
        ]
        proc = subprocess.run(
            cmd,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_sec,
            check=False,
        )
        combined_log = (proc.stdout or "") + "\n" + (proc.stderr or "")
        (out_dir / "godot_patrol.log").write_text(combined_log, encoding="utf-8")
        raw_path = out_dir / "raw_report.json"
        raw_report = (
            json.loads(raw_path.read_text(encoding="utf-8")) if raw_path.is_file() else {}
        )
        runtime_errors = extract_runtime_errors(combined_log)
        return int(proc.returncode), raw_report, runtime_errors, combined_log
    finally:
        _cleanup_staged(tmp_dir)


def run_windowed_replay(
    project_dir: Path,
    replay_cfg: dict,
    out_dir: Path,
    godot_arg: str = "godot",
    slot: int = 1,
    resolution: str = "560x360",
    rendering_driver: str = "",
    timeout_sec: float = 60.0,
) -> tuple[int, Path, str]:
    out_dir.mkdir(parents=True, exist_ok=True)
    cfg_path = out_dir / "replay_config.json"
    cfg_path.write_text(json.dumps(replay_cfg, indent=2), encoding="utf-8")

    run_id = uuid.uuid4().hex[:8]
    godot_exe = resolve_godot_executable(godot_arg)
    env = dict(os.environ)
    env["BLOCKGAME_NO_MOUSE_CAPTURE"] = "1"
    pos = SLOT_POSITIONS.get(slot, "40,40")

    tmp_dir, scene_res = _stage_bridge(project_dir, run_id)
    try:
        replay_count = len(replay_cfg.get("replay_frames", []))
        quit_after = max(400, replay_count + 300)
        cmd = [
            godot_exe,
            "--quit-after",
            str(quit_after),
            "--path",
            str(project_dir),
            "--windowed",
            "--resolution",
            resolution,
            "--position",
            pos,
        ]
        if rendering_driver:
            cmd.extend(["--rendering-driver", rendering_driver])
        cmd.extend(
            [
                scene_res,
                "--",
                f"--config={cfg_path.as_posix()}",
                f"--out={out_dir.as_posix()}",
                "--no-mouse-capture",
            ]
        )
        if sys.platform == "win32":
            code, log_txt = _run_windows_backgrounded(
                cmd, env, timeout_sec, out_dir / "godot_replay.log"
            )
        else:
            proc = subprocess.run(
                cmd,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_sec,
                check=False,
            )
            code = int(proc.returncode)
            log_txt = (proc.stdout or "") + "\n" + (proc.stderr or "")
            (out_dir / "godot_replay.log").write_text(log_txt, encoding="utf-8")
        return code, out_dir / "frames", log_txt
    finally:
        _cleanup_staged(tmp_dir)

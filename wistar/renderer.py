import math
from pathlib import Path
import shutil
import subprocess
from PIL import Image, ImageDraw, ImageFont


BG_COLOR = (13, 18, 28)
PANEL_COLOR = (20, 27, 40)
GRID_COLOR = (36, 49, 71)
TEXT_COLOR = (238, 242, 248)
MUTED_COLOR = (203, 213, 225)
PATH_COLOR = (45, 212, 191)
VOXEL_COLOR = (23, 88, 86)
AIR_PATH_COLOR = (96, 165, 250)
WARN_COLOR = (245, 184, 65)
FAIL_COLOR = (255, 76, 94)
START_COLOR = (56, 189, 248)
PILL_BG = (11, 17, 32)


def _load_font(size: int, bold: bool = False, mono: bool = False) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    if mono:
        candidates = (
            ["C:/Windows/Fonts/consolab.ttf", "C:/Windows/Fonts/consola.ttf"]
            if bold
            else ["C:/Windows/Fonts/consola.ttf", "C:/Windows/Fonts/consolab.ttf"]
        )
    else:
        candidates = (
            ["C:/Windows/Fonts/segoeuib.ttf", "C:/Windows/Fonts/arialbd.ttf"]
            if bold
            else ["C:/Windows/Fonts/segoeui.ttf", "C:/Windows/Fonts/arial.ttf"]
        )
    for cand in candidates:
        p = Path(cand)
        if p.is_file():
            try:
                return ImageFont.truetype(str(p), size=size)
            except OSError:
                continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _text_size(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont | ImageFont.FreeTypeFont) -> tuple[int, int]:
    box = draw.textbbox((0, 0), text, font=font)
    return int(box[2] - box[0]), int(box[3] - box[1])


def _rects_overlap(a: tuple[int, int, int, int], b: tuple[int, int, int, int], margin: int = 6) -> bool:
    return not (
        a[2] + margin <= b[0]
        or b[2] + margin <= a[0]
        or a[3] + margin <= b[1]
        or b[3] + margin <= a[1]
    )


def _place_pill(
    fx: int,
    fy: int,
    pw: int,
    ph: int,
    bounds: tuple[int, int, int, int],
    placed: list[tuple[int, int, int, int]],
) -> tuple[int, int, int, int]:
    left_b, top_b, right_b, bottom_b = bounds
    pad_in = 10
    min_x = left_b + pad_in
    max_x = max(min_x, right_b - pw - pad_in)
    min_y = top_b + pad_in
    max_y = max(min_y, bottom_b - ph - pad_in)

    offsets = [
        (20, -ph // 2),
        (-pw - 20, -ph // 2),
        (-pw // 2, -ph - 22),
        (-pw // 2, 22),
        (20, -ph - 14),
        (20, 14),
        (-pw - 20, -ph - 14),
        (-pw - 20, 14),
    ]
    for dx, dy in offsets:
        x0 = max(min_x, min(max_x, fx + dx))
        y0 = max(min_y, min(max_y, fy + dy))
        cand = (x0, y0, x0 + pw, y0 + ph)
        if not any(_rects_overlap(cand, existing) for existing in placed):
            return cand

    base_x = max(min_x, min(max_x, fx + 20))
    for step in range(1, 14):
        for sign in (-1, 1):
            y0 = max(min_y, min(max_y, fy - ph // 2 + sign * step * (ph + 8)))
            cand = (base_x, y0, base_x + pw, y0 + ph)
            if not any(_rects_overlap(cand, existing) for existing in placed):
                return cand

    x0 = max(min_x, min(max_x, fx + 20))
    y0 = max(min_y, min(max_y, fy - ph // 2))
    return (x0, y0, x0 + pw, y0 + ph)


def render_coverage_map(report: dict, out_png: Path, size: int = 960) -> Path:
    out_png.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (size, size), BG_COLOR)
    draw = ImageDraw.Draw(img)

    font_title = _load_font(26, bold=True)
    font_sub = _load_font(19, bold=False)
    font_badge = _load_font(18, bold=True, mono=True)
    font_pill = _load_font(18, bold=True, mono=True)
    font_foot = _load_font(17, bold=False)

    header_h = 98
    footer_h = 62
    pad = 36
    plot_left = pad
    plot_top = header_h + 10
    plot_right = size - pad
    plot_bottom = size - footer_h - 6
    plot_w = plot_right - plot_left
    plot_h = plot_bottom - plot_top

    draw.rounded_rectangle(
        [plot_left, plot_top, plot_right, plot_bottom],
        radius=10,
        fill=PANEL_COLOR,
        outline=GRID_COLOR,
        width=2,
    )

    trail = report.get("trail", [])
    findings = report.get("findings", [])

    xs: list[float] = []
    zs: list[float] = []
    for pt in trail:
        if isinstance(pt, (list, tuple)) and len(pt) >= 3:
            xs.append(float(pt[0]))
            zs.append(float(pt[2]))
    for f in findings:
        pos = f.get("pos", [])
        if isinstance(pos, (list, tuple)) and len(pos) >= 3:
            xs.append(float(pos[0]))
            zs.append(float(pos[2]))

    if not xs:
        xs = [-10.0, 10.0]
        zs = [-10.0, 10.0]

    min_x, max_x = min(xs), max(xs)
    min_z, max_z = min(zs), max(zs)
    span_x = max(max_x - min_x, 12.0)
    span_z = max(max_z - min_z, 12.0)
    span = max(span_x, span_z) * 1.24
    cx = (min_x + max_x) * 0.5
    cz = (min_z + max_z) * 0.5

    def to_px(wx: float, wz: float) -> tuple[int, int]:
        nx = (wx - (cx - span * 0.5)) / span
        nz = (wz - (cz - span * 0.5)) / span
        px = int(plot_left + nx * plot_w)
        py = int(plot_top + nz * plot_h)
        return px, py

    for step in range(1, 6):
        gx = int(plot_left + (plot_w * step) / 6)
        gy = int(plot_top + (plot_h * step) / 6)
        draw.line([(gx, plot_top + 2), (gx, plot_bottom - 2)], fill=GRID_COLOR, width=1)
        draw.line([(plot_left + 2, gy), (plot_right - 2, gy)], fill=GRID_COLOR, width=1)

    cell_px = max(5, int((2.0 / span) * plot_w * 0.45))
    for pt in trail:
        if isinstance(pt, (list, tuple)) and len(pt) >= 3:
            px, py = to_px(float(pt[0]), float(pt[2]))
            draw.rectangle([px - cell_px, py - cell_px, px + cell_px, py + cell_px], fill=VOXEL_COLOR)

    for idx in range(1, len(trail)):
        p0 = trail[idx - 1]
        p1 = trail[idx]
        if len(p0) >= 4 and len(p1) >= 4:
            a = to_px(float(p0[0]), float(p0[2]))
            b = to_px(float(p1[0]), float(p1[2]))
            color = PATH_COLOR if bool(p1[3]) else AIR_PATH_COLOR
            draw.line([a, b], fill=color, width=4)

    if trail:
        sx, sy = to_px(float(trail[0][0]), float(trail[0][2]))
        draw.ellipse([sx - 8, sy - 8, sx + 8, sy + 8], fill=START_COLOR, outline=TEXT_COLOR, width=2)

    clusters: list[dict] = []
    for f in findings:
        pos = f.get("pos", [0.0, 0.0, 0.0])
        if not isinstance(pos, (list, tuple)) or len(pos) < 3:
            continue
        fx, fy = to_px(float(pos[0]), float(pos[2]))
        sev = str(f.get("severity", "soft_warn"))
        fid = str(f.get("id", ""))
        matched = None
        for cl in clusters:
            if math.hypot(cl["fx"] - fx, cl["fy"] - fy) <= 18.0:
                matched = cl
                break
        if matched is not None:
            matched["ids"].append(fid)
            if sev == "hard_fail":
                matched["severity"] = "hard_fail"
        else:
            clusters.append(
                {
                    "fx": fx,
                    "fy": fy,
                    "pos": pos,
                    "ids": [fid],
                    "severity": sev,
                }
            )

    placed_pills: list[tuple[int, int, int, int]] = []
    marker_boxes: list[tuple[int, int, int, int]] = [
        (int(cl["fx"]) - 18, int(cl["fy"]) - 18, int(cl["fx"]) + 18, int(cl["fy"]) + 18)
        for cl in clusters
    ]
    bounds = (plot_left, plot_top, plot_right, plot_bottom)
    for cl in clusters:
        fx = int(cl["fx"])
        fy = int(cl["fy"])
        sev = str(cl["severity"])
        pos = cl["pos"]
        is_fail = sev == "hard_fail"
        col = FAIL_COLOR if is_fail else WARN_COLOR

        if is_fail:
            r = 13
            draw.line([(fx - r, fy - r), (fx + r, fy + r)], fill=PILL_BG, width=8)
            draw.line([(fx - r, fy + r), (fx + r, fy - r)], fill=PILL_BG, width=8)
            draw.line([(fx - r, fy - r), (fx + r, fy + r)], fill=FAIL_COLOR, width=5)
            draw.line([(fx - r, fy + r), (fx + r, fy - r)], fill=FAIL_COLOR, width=5)
            label_txt = f"{', '.join(cl['ids'])} ({pos[0]:.0f},{pos[2]:.0f})"
        else:
            r = 11
            pts = [(fx, fy - r), (fx - r, fy + r), (fx + r, fy + r)]
            draw.polygon(pts, fill=WARN_COLOR, outline=PILL_BG, width=2)
            label_txt = ", ".join(cl["ids"])

        tw, th = _text_size(draw, label_txt, font_pill)
        pw = tw + 18
        ph = th + 12
        pill_box = _place_pill(fx, fy, pw, ph, bounds, placed_pills + marker_boxes)
        placed_pills.append(pill_box)

        cx_p = (pill_box[0] + pill_box[2]) // 2
        cy_p = (pill_box[1] + pill_box[3]) // 2
        draw.line([(fx, fy), (cx_p, cy_p)], fill=col, width=2)
        draw.rounded_rectangle(pill_box, radius=7, fill=PILL_BG, outline=col, width=2)
        draw.text((pill_box[0] + 9, pill_box[1] + 5), label_txt, fill=TEXT_COLOR, font=font_pill)

    verdict = str(report.get("verdict", "pass")).upper()
    v_color = PATH_COLOR if verdict == "PASS" else WARN_COLOR if verdict == "WARN" else FAIL_COLOR
    title_prefix = "WISTAR LAB MAP"
    draw.text((pad, 16), title_prefix, fill=TEXT_COLOR, font=font_title)
    pref_w, _ = _text_size(draw, title_prefix, font_title)

    badge_txt = f" {verdict} "
    bw, bh = _text_size(draw, badge_txt, font_badge)
    bx0 = pad + pref_w + 14
    by0 = 17
    bx1 = bx0 + bw + 12
    by1 = by0 + bh + 10
    badge_fill = (185, 28, 44) if verdict == "FAIL" else (92, 66, 16) if verdict == "WARN" else (15, 76, 68)
    draw.rounded_rectangle([bx0, by0, bx1, by1], radius=6, fill=badge_fill, outline=v_color, width=2)
    draw.text((bx0 + 6, by0 + 4), badge_txt, fill=TEXT_COLOR if verdict == "FAIL" else v_color, font=font_badge)

    scene_label = f"{report.get('scene_key', '')} ({report.get('zone', 'default')})"
    draw.text((bx1 + 14, 18), scene_label, fill=MUTED_COLOR, font=font_title)
    draw.text((pad, 56), str(report.get("summary", "")), fill=TEXT_COLOR, font=font_sub)

    foot_y = plot_bottom + 18
    left_foot = f"Span: {span:.1f}m x {span:.1f}m   Center: ({cx:.1f}, {cz:.1f})"
    draw.text((plot_left, foot_y), left_foot, fill=MUTED_COLOR, font=font_foot)

    legend_items = [
        ("Start", START_COLOR, "dot"),
        ("Walk", PATH_COLOR, "line"),
        ("Warn", WARN_COLOR, "tri"),
        ("Fail", FAIL_COLOR, "x"),
    ]
    lx = plot_right
    for lbl, col, kind in reversed(legend_items):
        lw, _ = _text_size(draw, lbl, font_foot)
        lx -= lw + 16
        draw.text((lx + 16, foot_y), lbl, fill=MUTED_COLOR, font=font_foot)
        sx = lx
        sy = foot_y + 10
        if kind == "dot":
            draw.ellipse([sx - 5, sy - 5, sx + 5, sy + 5], fill=col)
        elif kind == "line":
            draw.line([(sx - 7, sy), (sx + 7, sy)], fill=col, width=4)
        elif kind == "tri":
            draw.polygon([(sx, sy - 6), (sx - 6, sy + 5), (sx + 6, sy + 5)], fill=col)
        elif kind == "x":
            draw.line([(sx - 5, sy - 5), (sx + 5, sy + 5)], fill=col, width=3)
            draw.line([(sx - 5, sy + 5), (sx + 5, sy - 5)], fill=col, width=3)
        lx -= 18

    img.save(out_png, format="PNG")
    return out_png


def encode_repro_gif(frames_dir: Path, out_gif: Path, fps: int = 12) -> Path | None:
    if not frames_dir.is_dir():
        return None
    pngs = sorted(frames_dir.glob("frame_*.png"))
    if not pngs:
        return None

    frames: list[Image.Image] = []
    for p in pngs:
        with Image.open(p) as im:
            frames.append(im.convert("P", palette=Image.Palette.ADAPTIVE, colors=128))

    out_gif.parent.mkdir(parents=True, exist_ok=True)
    duration_ms = max(40, int(1000 / max(1, fps)))
    frames[0].save(
        out_gif,
        save_all=True,
        append_images=frames[1:],
        duration=duration_ms,
        loop=0,
        optimize=True,
    )
    for im in frames:
        im.close()
    return out_gif


def resolve_ffmpeg_executable() -> str:
    sys_ffmpeg = shutil.which("ffmpeg")
    if sys_ffmpeg:
        return sys_ffmpeg
    try:
        import imageio_ffmpeg

        return str(imageio_ffmpeg.get_ffmpeg_exe())
    except Exception:
        return ""


def encode_video_mp4(frames_dir: Path, out_mp4: Path, fps: int = 12) -> Path | None:
    if not frames_dir.is_dir():
        return None
    pngs = sorted(frames_dir.glob("frame_*.png"))
    if not pngs:
        return None
    ffmpeg_exe = resolve_ffmpeg_executable()
    if not ffmpeg_exe:
        raise RuntimeError("No ffmpeg executable found (install imageio-ffmpeg or ffmpeg).")

    out_mp4.parent.mkdir(parents=True, exist_ok=True)
    pattern = str((frames_dir / "frame_%04d.png").resolve())
    cmd = [
        ffmpeg_exe,
        "-y",
        "-framerate",
        str(max(1, fps)),
        "-i",
        pattern,
        "-vf",
        "scale=trunc(iw/2)*2:trunc(ih/2)*2",
        "-c:v",
        "libx264",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        "-preset",
        "fast",
        "-crf",
        "26",
        str(out_mp4.resolve()),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0 or not out_mp4.is_file():
        raise RuntimeError((proc.stderr or proc.stdout or "ffmpeg encode failed").strip())
    return out_mp4

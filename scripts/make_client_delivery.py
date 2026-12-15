"""Make a synthetic client delivery to test the intake workflow without real footage.

    uv run --with pillow python scripts/make_client_delivery.py <out folder> [--shots 5] [--prefix SH] [--seq SEQ900]

Writes <out folder>/CLIENT_DELIVERY_<YYYYMMDD>/ with:
- edit_ref.mov: one movie of the whole edit, 1280x720 24fps H.264. Each shot is a different colour with its shot
  code, frame number and a timecode burned in, so a cut in the wrong place is obvious when you look at it.
- cut_list.csv: one row per shot: shot, sequence, cut_in, cut_out, record_in, record_out (timecode), frames,
  description. Frame numbers are edit frames counted from 0; cut_in/cut_out are the shot's own frame range (1001...).
- edit_ref.edl: the same cuts as a CMX3600 EDL, which is what editorial usually sends.
- README.txt: a short client note, like a real delivery.

Needs ffmpeg on PATH and Pillow (frames are drawn with Pillow, so any ffmpeg build works). Deterministic: the same arguments give the same files.
"""

from __future__ import annotations

import argparse
import csv
import shutil
import subprocess
import sys
import tempfile
from datetime import date
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FPS = 24
COLOURS = ["#2a78d6", "#eb6834", "#1baf7a", "#6250d6", "#e34948", "#eda100", "#008300", "#e87ba4"]
DESCRIPTIONS = [
    "Wide establishing, sky replacement",
    "Medium on hero, remove rig",
    "Close-up, screen insert",
    "Over-the-shoulder, add crowd",
    "Insert, practical light flicker fix",
    "Wide, set extension",
    "Two-shot, beauty pass",
    "Tracking shot, add vehicle",
]


def timecode(frame: int, fps: int = FPS, start_hour: int = 1) -> str:
    frames = frame % fps
    seconds = frame // fps
    return f"{start_hour + seconds // 3600:02d}:{(seconds // 60) % 60:02d}:{seconds % 60:02d}:{frames:02d}"


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for name in ("Helvetica.ttc", "Arial.ttf", "DejaVuSans.ttf", "/System/Library/Fonts/Helvetica.ttc"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def _centred(draw: ImageDraw.ImageDraw, text: str, y: int, font) -> None:
    draw.text((640, y), text, fill="white", font=font, anchor="mm")


def build(out: Path, shots: int, prefix: str, sequence: str) -> Path:
    if not shutil.which("ffmpeg"):
        sys.exit("ffmpeg isn't on PATH")
    folder = out / f"CLIENT_DELIVERY_{date.today():%Y%m%d}"
    folder.mkdir(parents=True, exist_ok=True)
    lengths = [48 + (i * 17) % 40 for i in range(shots)]  # 48-87 frames, varied but repeatable

    clips, rows, record = [], [], 0
    font_big, font_mid, font_small = _font(96), _font(40), _font(28)
    for i, frames in enumerate(lengths):
        code = f"{prefix}{(i + 1) * 10:03d}"
        clip = folder / f".part_{i:02d}.mov"
        colour = COLOURS[i % len(COLOURS)]
        with tempfile.TemporaryDirectory() as tmp:
            # Draw every frame: shot code, the shot's own frame number (1001...), and the edit timecode.
            for n in range(frames):
                img = Image.new("RGB", (1280, 720), colour)
                draw = ImageDraw.Draw(img)
                _centred(draw, code, 300, font_big)
                _centred(draw, f"frame {1001 + n}", 420, font_mid)
                draw.text((24, 672), timecode(record + n), fill="white", font=font_small, anchor="ls")
                img.save(Path(tmp) / f"{n:04d}.png")
            subprocess.run(
                [
                    "ffmpeg",
                    "-loglevel",
                    "error",
                    "-y",
                    "-framerate",
                    str(FPS),
                    "-i",
                    str(Path(tmp) / "%04d.png"),
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    "-preset",
                    "veryfast",
                    str(clip),
                ],
                check=True,
            )
        clips.append(clip)
        rows.append(
            {
                "shot": code,
                "sequence": sequence,
                "cut_in": 1001,
                "cut_out": 1000 + frames,
                "record_in": timecode(record),
                "record_out": timecode(record + frames),
                "edit_in": record,
                "edit_out": record + frames - 1,
                "frames": frames,
                "description": DESCRIPTIONS[i % len(DESCRIPTIONS)],
            }
        )
        record += frames

    concat = folder / ".parts.txt"
    concat.write_text("".join(f"file '{c.name}'\n" for c in clips))
    subprocess.run(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "concat",
            "-safe",
            "0",
            "-i",
            str(concat),
            "-c",
            "copy",
            str(folder / "edit_ref.mov"),
        ],
        check=True,
    )
    for c in [*clips, concat]:
        c.unlink()

    with (folder / "cut_list.csv").open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)

    edl = [f"TITLE: {sequence} EDIT REF", "FCM: NON-DROP FRAME", ""]
    for n, r in enumerate(rows, 1):
        src_in, src_out = timecode(r["edit_in"]), timecode(r["edit_out"] + 1)
        edl += [
            f"{n:03d}  {r['shot']:<8} V     C        {src_in} {src_out} {r['record_in']} {r['record_out']}",
            f"* FROM CLIP NAME: {r['shot']}",
            f"* COMMENT: {r['description']}",
            "",
        ]
    (folder / "edit_ref.edl").write_text("\n".join(edl))
    (folder / "README.txt").write_text(
        f"Hi team,\n\nAttached is the {sequence} turnover: {shots} shots, edit reference and cut list.\n"
        "Handles are not included; frame ranges start at 1001.\nPlease turn these over to the artists this week.\n\n"
        "Thanks,\nThe client\n"
    )
    return folder


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("out", type=Path)
    parser.add_argument("--shots", type=int, default=5)
    parser.add_argument("--prefix", default="SH")
    parser.add_argument("--seq", default="SEQ900")
    args = parser.parse_args()
    print(build(args.out, args.shots, args.prefix, args.seq))


if __name__ == "__main__":
    main()

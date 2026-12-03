#!/usr/bin/env python3
"""Detect speech segments in an audio file using ffmpeg silencedetect and optionally emit a skeleton SRT."""
import argparse
import json
import re
import subprocess
from pathlib import Path


def format_srt_time(sec: float) -> str:
    ms_total = max(0, round(sec * 1000))
    h = ms_total // 3_600_000
    rem = ms_total % 3_600_000
    m = rem // 60_000
    rem %= 60_000
    s = rem // 1000
    ms = rem % 1000
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def detect_segments(audio_path: Path, noise_db: str = "-40dB", min_silence: float = 0.08):
    probe = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(audio_path)],
        text=True,
    ).strip()
    total_dur = float(probe)

    proc = subprocess.run(
        ["ffmpeg", "-i", str(audio_path),
         "-af", f"silencedetect=noise={noise_db}:d={min_silence}",
         "-f", "null", "-"],
        stderr=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        text=True,
        check=True,
    )
    stderr = proc.stderr
    starts = [float(x) for x in re.findall(r"silence_start: ([0-9.]+)", stderr)]
    ends = [float(x) for x in re.findall(r"silence_end: ([0-9.]+)", stderr)]
    durs = [float(x) for x in re.findall(r"silence_duration: ([0-9.]+)", stderr)]

    segments = []
    # Handle case where audio starts with speech (no initial silence_start: 0)
    if starts and ends and starts[0] > 0.05:
        segments.append({
            "idx": 1,
            "start": 0.0,
            "end": round(starts[0], 3),
            "duration": round(starts[0], 3),
            "gap_after": round(durs[0], 3) if durs else 0.0,
        })
        offset = 0
    else:
        offset = 0

    for i in range(len(ends)):
        sp_start = ends[i]
        if i + 1 < len(starts):
            sp_end = starts[i + 1]
            gap_after = durs[i + 1] if i + 1 < len(durs) else 0.0
        else:
            sp_end = total_dur
            gap_after = 0.0
        if sp_end - sp_start < 0.05:
            continue
        segments.append({
            "idx": len(segments) + 1,
            "start": round(sp_start, 3),
            "end": round(sp_end, 3),
            "duration": round(sp_end - sp_start, 3),
            "gap_after": round(gap_after, 3),
        })

    return total_dur, segments


def main():
    ap = argparse.ArgumentParser(description="Detect speech segments via ffmpeg silencedetect.")
    ap.add_argument("--audio", required=True, type=Path, help="Input audio file (mp3/wav/m4a)")
    ap.add_argument("--noise", default="-40dB", help="Silence noise threshold (default: -40dB)")
    ap.add_argument("--min-silence", type=float, default=0.08, help="Min silence duration in sec (default: 0.08)")
    ap.add_argument("--out-srt", type=Path, help="Optional path to write skeleton SRT")
    ap.add_argument("--out-json", type=Path, help="Optional path to write JSON segments")
    args = ap.parse_args()

    total_dur, segments = detect_segments(args.audio, args.noise, args.min_silence)

    if args.out_srt:
        args.out_srt.parent.mkdir(parents=True, exist_ok=True)
        lines = []
        for s in segments:
            lines.append(
                f"{s['idx']}\n{format_srt_time(s['start'])} --> {format_srt_time(s['end'])}\n[seg {s['idx']:02d}]\n"
            )
        args.out_srt.write_text("\n".join(lines), encoding="utf-8")

    if args.out_json:
        args.out_json.parent.mkdir(parents=True, exist_ok=True)
        args.out_json.write_text(
            json.dumps({"durationSec": round(total_dur, 3), "segments": segments}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    print(f"Duration: {total_dur:.3f}s | Segments: {len(segments)}")
    for s in segments:
        print(f"{s['idx']:02d}: {s['start']:7.3f} -> {s['end']:7.3f} (dur {s['duration']:5.3f}s) | gap_after={s['gap_after']:5.3f}s")


if __name__ == "__main__":
    main()

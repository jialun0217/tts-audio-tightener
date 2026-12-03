#!/usr/bin/env python3
"""Tighten TTS/voiceover audio with 48kHz PCM boundary protection, 5-tier rhythm pauses, loudnorm, and SRT/Remotion sync."""
import argparse
import array
import json
import math
import re
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path

SAMPLE_RATE = 48000

DEFAULT_CONFIG = {
    "fps": 30,
    "tiers": {
        "tier1": 0.10,
        "tier2": 0.22,
        "tier_para": 0.30,
        "tier3": 0.45,
        "tier4": 0.50,
        "head": 0.10,
        "tail": 0.40,
    },
    "tier3_cues": [],
    "tier4_cues": [],
    "scenes": [],
}


def parse_srt_time(ts: str) -> float:
    h, m, s_ms = ts.strip().split(":")
    s, ms = s_ms.replace(".", ",").split(",")
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000.0


def format_srt_time(sec: float) -> str:
    ms_total = max(0, round(sec * 1000))
    h = ms_total // 3_600_000
    rem = ms_total % 3_600_000
    m = rem // 60_000
    rem %= 60_000
    s = rem // 1000
    ms = rem % 1000
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def parse_srt(path: Path):
    text = path.read_text(encoding="utf-8-sig").strip()
    blocks = re.split(r"\r?\n\r?\n+", text)
    cues = []
    for block in blocks:
        lines = [ln.strip() for ln in block.splitlines() if ln.strip()]
        if len(lines) < 3:
            continue
        idx = int(lines[0])
        start_str, end_str = lines[1].split("-->")
        cues.append({
            "idx": idx,
            "start": parse_srt_time(start_str),
            "end": parse_srt_time(end_str),
            "text": "\n".join(lines[2:]),
        })
    return cues


def write_srt(path: Path, cues: list):
    lines = [
        f"{c['idx']}\n{format_srt_time(c['start'])} --> {format_srt_time(c['end'])}\n{c['text']}\n"
        for c in cues
    ]
    path.write_text("\n".join(lines), encoding="utf-8")


def read_wav_mono_s16(path: Path) -> array.array:
    with wave.open(str(path), "rb") as wf:
        assert wf.getnchannels() == 1
        assert wf.getsampwidth() == 2
        assert wf.getframerate() == SAMPLE_RATE
        frames = wf.readframes(wf.getnframes())
    arr = array.array("h")
    arr.frombytes(frames)
    return arr


def write_wav_mono_s16(path: Path, samples: array.array):
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(samples.tobytes())


def window_rms_dbfs(samples: array.array, start: int, end: int) -> float:
    if end <= start:
        return -120.0
    s2 = 0
    for v in samples[start:end]:
        s2 += v * v
    rms = math.sqrt(s2 / (end - start))
    if rms < 1.0:
        return -120.0
    return 20.0 * math.log10(rms / 32768.0)


def apply_fades(seg: array.array, fade_in_ms: int = 15, fade_out_ms: int = 25) -> array.array:
    out = array.array("h", seg)
    n = len(out)
    fi = min(int(SAMPLE_RATE * fade_in_ms / 1000), n // 2)
    fo = min(int(SAMPLE_RATE * fade_out_ms / 1000), n // 2)
    for i in range(fi):
        out[i] = int(round(out[i] * (i / fi)))
    for i in range(fo):
        idx = n - 1 - i
        out[idx] = int(round(out[idx] * (i / fo)))
    return out


def compute_cue_bounds(cues, samples: array.array):
    total = len(samples)
    max_expand = int(0.080 * SAMPLE_RATE)
    win = int(0.010 * SAMPLE_RATE)
    pad = int(0.015 * SAMPLE_RATE)
    thresh_db = -42.0

    bounds = []
    for i, cue in enumerate(cues):
        s_nom = max(0, min(total, int(round(cue["start"] * SAMPLE_RATE))))
        e_nom = max(0, min(total, int(round(cue["end"] * SAMPLE_RATE))))

        prev_mid = 0 if i == 0 else int(round(((cues[i - 1]["end"] + cue["start"]) / 2.0) * SAMPLE_RATE))
        next_mid = total if i == len(cues) - 1 else int(round(((cue["end"] + cues[i + 1]["start"]) / 2.0) * SAMPLE_RATE))

        left_limit = max(prev_mid, s_nom - max_expand)
        right_limit = min(next_mid, e_nom + max_expand)

        s = s_nom
        while s - win >= left_limit:
            if window_rms_dbfs(samples, s - win, s) > thresh_db:
                s -= win
            else:
                break

        e = e_nom
        while e + win <= right_limit:
            if window_rms_dbfs(samples, e, e + win) > thresh_db:
                e += win
            else:
                break

        s = max(prev_mid, s - pad)
        e = min(next_mid, e + pad)
        bounds.append((s, e))
    return bounds


def pause_duration(cue_idx: int, orig_gap: float, tiers: dict, tier3_cues: set, tier4_cues: set) -> float:
    if cue_idx in tier3_cues:
        return tiers["tier3"]
    if cue_idx in tier4_cues:
        return tiers["tier4"]
    if orig_gap >= 0.70:
        return tiers["tier_para"]
    if orig_gap >= 0.38:
        return tiers["tier2"]
    return tiers["tier1"]


def build_tightened(
    name: str,
    out_dir: Path,
    cues: list,
    bounds: list,
    samples: array.array,
    tempo: float,
    tiers: dict,
    tier3_cues: set,
    tier4_cues: set,
    scenes_cfg: list,
    fps: int,
    tmp_dir: Path,
):
    out_samples = array.array("h", [0] * int(round(tiers["head"] * SAMPLE_RATE)))
    cursor_samples = len(out_samples)
    new_cues = []

    for i, (cue, (s, e)) in enumerate(zip(cues, bounds)):
        raw_seg = array.array("h", samples[s:e])
        if abs(tempo - 1.0) > 1e-6:
            seg_in = tmp_dir / f"seg_{i+1:03d}_in.wav"
            seg_out = tmp_dir / f"seg_{i+1:03d}_out.wav"
            write_wav_mono_s16(seg_in, raw_seg)
            subprocess.run(
                ["ffmpeg", "-y", "-loglevel", "error", "-i", str(seg_in),
                 "-filter:a", f"atempo={tempo}", "-ar", str(SAMPLE_RATE), "-ac", "1",
                 "-c:a", "pcm_s16le", str(seg_out)],
                check=True,
            )
            seg = read_wav_mono_s16(seg_out)
        else:
            seg = raw_seg

        seg = apply_fades(seg, 15, 25)
        seg_start_sec = cursor_samples / SAMPLE_RATE
        out_samples.extend(seg)
        cursor_samples += len(seg)
        seg_end_sec = cursor_samples / SAMPLE_RATE

        new_cues.append({
            "idx": cue["idx"],
            "start": seg_start_sec,
            "end": seg_end_sec,
            "text": cue["text"],
        })

        if i < len(cues) - 1:
            orig_gap = cues[i + 1]["start"] - cue["end"]
            p_sec = pause_duration(cue["idx"], orig_gap, tiers, tier3_cues, tier4_cues)
            p_samples = int(round(p_sec * SAMPLE_RATE))
            out_samples.extend([0] * p_samples)
            cursor_samples += p_samples

    out_samples.extend([0] * int(round(tiers["tail"] * SAMPLE_RATE)))

    raw_wav = tmp_dir / f"{name}_raw.wav"
    write_wav_mono_s16(raw_wav, out_samples)

    mp3_out = out_dir / f"{name}.mp3"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(raw_wav),
         "-af", "loudnorm=I=-16:TP=-1.5:LRA=11",
         "-ar", str(SAMPLE_RATE), "-ac", "1", "-b:a", "192k", str(mp3_out)],
        check=True,
    )

    srt_out = out_dir / f"{name}.srt"
    write_srt(srt_out, new_cues)

    probe = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(mp3_out)],
        text=True,
    ).strip()
    actual_dur = float(probe)

    cue_map = {c["idx"]: c for c in new_cues}
    scenes_json = []
    for scene in scenes_cfg:
        sid = scene["sceneId"]
        title = scene["title"]
        c_start, c_end = scene["cueRange"]
        s_sec = round(cue_map[c_start]["start"], 3)
        e_sec = round(cue_map[c_end]["end"], 3)
        s_frame = round(s_sec * fps)
        e_frame = round(e_sec * fps)
        scenes_json.append({
            "sceneId": sid,
            "title": title,
            "cueRange": [c_start, c_end],
            "startSec": s_sec,
            "endSec": e_sec,
            "durationSec": round(e_sec - s_sec, 3),
            "startFrame": s_frame,
            "endFrame": e_frame,
            "durationFrames": e_frame - s_frame,
            "cues": [
                {
                    "idx": k,
                    "startSec": round(cue_map[k]["start"], 3),
                    "endSec": round(cue_map[k]["end"], 3),
                    "text": cue_map[k]["text"],
                }
                for k in range(c_start, c_end + 1)
                if k in cue_map
            ],
        })

    return {
        "mp3": str(mp3_out),
        "srt": str(srt_out),
        "tempo": tempo,
        "durationSec": round(actual_dur, 3),
        "totalFrames": round(actual_dur * fps),
        "cueCount": len(new_cues),
        "scenes": scenes_json,
    }


def main():
    ap = argparse.ArgumentParser(description="Tighten TTS audio and align SRT / Remotion segments.")
    ap.add_argument("--audio", required=True, type=Path, help="Input raw MP3/WAV")
    ap.add_argument("--srt", required=True, type=Path, help="Input raw SRT aligned to --audio")
    ap.add_argument("--out-dir", required=True, type=Path, help="Output directory")
    ap.add_argument("--name", required=True, help="Output base filename (without extension)")
    ap.add_argument("--tempo", type=float, default=1.0, help="Speed multiplier (default: 1.0)")
    ap.add_argument("--config", type=Path, help="Optional JSON config for tiers, tier3/4 cues, and scenes")
    ap.add_argument("--json-out", type=Path, help="Optional path for Remotion segment JSON")
    args = ap.parse_args()

    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    if args.config:
        user_cfg = json.loads(args.config.read_text(encoding="utf-8"))
        if "fps" in user_cfg:
            cfg["fps"] = user_cfg["fps"]
        if "tiers" in user_cfg:
            cfg["tiers"].update(user_cfg["tiers"])
        if "tier3_cues" in user_cfg:
            cfg["tier3_cues"] = user_cfg["tier3_cues"]
        if "tier4_cues" in user_cfg:
            cfg["tier4_cues"] = user_cfg["tier4_cues"]
        if "scenes" in user_cfg:
            cfg["scenes"] = user_cfg["scenes"]

    args.out_dir.mkdir(parents=True, exist_ok=True)
    cues = parse_srt(args.srt)
    assert cues, f"No cues parsed from {args.srt}"

    tmp_dir = Path(tempfile.mkdtemp(prefix="tts_tighten_"))
    try:
        src_wav = tmp_dir / "source_48k.wav"
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-i", str(args.audio),
             "-ar", str(SAMPLE_RATE), "-ac", "1", "-c:a", "pcm_s16le", str(src_wav)],
            check=True,
        )
        samples = read_wav_mono_s16(src_wav)
        bounds = compute_cue_bounds(cues, samples)

        res = build_tightened(
            name=args.name,
            out_dir=args.out_dir,
            cues=cues,
            bounds=bounds,
            samples=samples,
            tempo=args.tempo,
            tiers=cfg["tiers"],
            tier3_cues=set(cfg["tier3_cues"]),
            tier4_cues=set(cfg["tier4_cues"]),
            scenes_cfg=cfg["scenes"],
            fps=cfg["fps"],
            tmp_dir=tmp_dir,
        )

        if args.json_out:
            args.json_out.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "fps": cfg["fps"],
                "sourceAudio": str(args.audio),
                "sourceSrt": str(args.srt),
                "result": res,
            }
            args.json_out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

        print(json.dumps({
            "mp3": res["mp3"],
            "srt": res["srt"],
            "durationSec": res["durationSec"],
            "totalFrames": res["totalFrames"],
            "cueCount": res["cueCount"],
            "json_out": str(args.json_out) if args.json_out else None,
        }, ensure_ascii=False, indent=2))
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()

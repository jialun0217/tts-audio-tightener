---
name: tts-audio-tightener
description: >-
  外号「口播快剪手」（原 tts-audio-tightener）。口播/TTS 配音音频“原速紧剪 + 同步 SRT + Remotion 时间轴”自动化工作流。支持两类输入：(1) 只有原始 MP3/WAV（无 SRT）时，用 ffmpeg silencedetect 切分语段并结合多模态听音生成精准原始 SRT；(2) 已有音频 + SRT 时，按 48kHz PCM -42 dBFS 边界扩展、15ms/25ms 淡入淡出防爆音、五级语言节奏气口压缩、-16 LUFS 响度标准化，输出原速紧剪音频、同步 SRT 及 Remotion 分段 JSON。当用户提到“口播快剪手”、要求处理配音、紧剪口播节奏、给 MP3 生成 SRT 并对齐、或按原有音频生产流程重制时使用。
---

# 口播快剪手（`tts-audio-tightener`）

把带有机械长停顿的 TTS / 口播配音，在不吞字、不破音的前提下，按**语言节奏**紧剪为紧凑自然的版本，并同步生成精准对齐的 `.srt` 字幕与 Remotion 分段时间戳 JSON。

## 核心原理与标准（怎么做的）

1. **语音边界精准切分（不依赖 Whisper）**：
   - 使用 `ffmpeg -af silencedetect=noise=-40dB:d=0.08` 扫出所有语音段起止点与句间停顿时长（`gap_after`）。
   - 若用户**没有提供 SRT**，先通过多模态 `read_file` 完整听一遍原始音频，再将听写文本与 `silencedetect` 的时间戳 1 对 1 绑定，生成原始 `.srt`。
2. **48kHz PCM 无损级气口边界保护**：
   - 将原音频转为 `48kHz / 16-bit / mono` PCM WAV。
   - 对每条字幕的标称起止点做 `-42 dBFS` RMS 能量向外扩展（最多扩展 `80ms`，步长 `10ms`，不越过相邻字幕中点），并额外保留 `15ms` 安全缓冲（safety pad），彻底杜绝吞字、切尾音。
   - 每段语音首尾施加 `15ms` 淡入 + `25ms` 淡出，消除拼接爆音（click/pop）。
3. **五级语言节奏停顿压缩**：
   根据原停顿长度及语义角色（`tiers.json`）动态决定保留的气口时长，而不是一刀切：
   - `tier1`（句内短气口，`orig_gap < 0.38s`）：`0.10s` — 保持短语连贯不断气
   - `tier2`（普通句尾，`0.38s <= orig_gap < 0.70s`）：`0.22s` — 清晰断句
   - `tier_para`（段落/小标题/人名牌后，`orig_gap >= 0.70s`）：`0.30s` — 给信息切换留呼吸感
   - `tier3`（倒计时/大榜单转场，需在 `tier3_cues` 指定）：`0.45s` — 留出翻页/卡点节奏
   - `tier4`（情绪高潮/核心反转前，需在 `tier4_cues` 指定）：`0.50s` — 制造戏剧性停顿
4. **母带响度标准化与 Remotion 对齐**：
   - 拼接后用 `ffmpeg loudnorm=I=-16:TP=-1.5:LRA=11` 输出 `48kHz / 192kbps` MP3。
   - 同步计算每条字幕在紧剪音频中的新时间戳（`.srt`），以及各叙事分段的 `startSec / endSec / startFrame / durationFrames`（`remotion_audio_segments.json`）。
5. **听音验收（必做）**：
   - 用 `read_file` 试听输出 MP3 全片，确认无吞字、无卡顿、节奏自然。

---

## 快速使用流程

### 场景 A：只有原始 MP3（无 SRT）

1. **提取语音段时间戳与骨架 SRT**：
   ```bash
   python3 /Users/jialun/.gemini/config/skills/tts-audio-tightener/scripts/detect_speech_segments.py \
     --audio "/path/to/raw.mp3" \
     --out-srt "/path/to/raw_skeleton.srt"
   ```
2. **多模态听音校对文本**：
   用 `read_file` 读取 `/path/to/raw.mp3` 听写全文，将每句台词填入 `raw_skeleton.srt` 对应序号，保存为 `raw.srt`。
   > 若已有旧版文案参考，可对比修改点，确保与实际发音逐字一致。
3. **执行紧剪与对齐**：
   见场景 B。

### 场景 B：已有音频 + 原始 SRT

运行 `tighten_audio.py`（仅依赖 Python 标准库 + `ffmpeg`/`ffprobe`）：

```bash
python3 /Users/jialun/.gemini/config/skills/tts-audio-tightener/scripts/tighten_audio.py \
  --audio "/path/to/raw.mp3" \
  --srt "/path/to/raw.srt" \
  --out-dir "/path/to/audio_out" \
  --name "物理排行榜V8_原速紧剪" \
  --tempo 1.0
```

如需自定义转场停顿或输出 Remotion 分段 JSON，可传入 `--config`（格式见 `examples/tiers_ranking_example.json`）：

```bash
python3 /Users/jialun/.gemini/config/skills/tts-audio-tightener/scripts/tighten_audio.py \
  --audio "/path/to/raw.mp3" \
  --srt "/path/to/raw.srt" \
  --out-dir "/path/to/audio_out" \
  --name "物理排行榜V8_原速紧剪" \
  --tempo 1.0 \
  --config "/path/to/config.json" \
  --json-out "/path/to/audio_out/remotion_audio_segments_v8.json"
```

---

## 目录结构

- `SKILL.md`：本工作流说明
- `scripts/detect_speech_segments.py`：基于 `ffmpeg silencedetect` 的语音段切分与骨架 SRT 生成器
- `scripts/tighten_audio.py`：48kHz PCM 边界保护 + 五级节奏紧剪 + `-16 LUFS` 标准化 + SRT/JSON 对齐工具
- `examples/tiers_ranking_example.json`：五级节奏停顿与 Remotion 分段配置示例

# 口播快剪手（`tts-audio-tightener`）

面向短视频口播 / TTS 配音的**原速紧剪 + 同步 SRT + Remotion 时间轴**自动化 Skill 与 CLI 工具集（纯 Python 标准库 + FFmpeg，零第三方 pip 依赖，无需 Whisper）。

## 核心能力

1. **语段自动切分（`scripts/detect_speech_segments.py`）**
   - 基于 `ffmpeg silencedetect` 扫描语音起止点与句间停顿时长，可一键输出骨架 `.srt` 或 `.json`。
2. **48kHz PCM 防吞字紧剪（`scripts/tighten_audio.py`）**
   - 48kHz 单声道 PCM `-42 dBFS` 能量边界向外扩展（最多 `80ms`）+ `15ms` 安全缓冲，彻底杜绝吞字、切尾音。
   - 每段首尾 `15ms/25ms` 淡入淡出，消除拼接爆音。
3. **五级语言节奏停顿控制**
   - 句内短气口 `0.10s` / 普通句尾 `0.22s` / 段落与名牌后 `0.30s` / 榜单转场 `0.45s` / 高潮反转 `0.50s`（可通过 `--config` 自定义）。
4. **母带标准化与时间轴对齐**
   - `-16 LUFS` 响度标准化输出 `48kHz / 192kbps` MP3，同步输出紧剪 `.srt` 与 Remotion 帧数映射 JSON。

## 快速开始

### 1. 安装到全局 Skill 目录
```bash
git clone https://github.com/jialun0217/tts-audio-tightener.git ~/.gemini/config/skills/tts-audio-tightener
```

### 2. 单独使用 CLI 脚本

```bash
# 提取语音段与骨架 SRT
python3 scripts/detect_speech_segments.py --audio raw.mp3 --out-srt raw_skeleton.srt

# 执行原速紧剪 + 同步 SRT + Remotion JSON
python3 scripts/tighten_audio.py \
  --audio raw.mp3 \
  --srt raw.srt \
  --out-dir ./out \
  --name output_tightened \
  --tempo 1.0 \
  --config examples/tiers_ranking_example.json \
  --json-out ./out/remotion_audio_segments.json
```

详细工作流与触发说明见 [SKILL.md](./SKILL.md)。

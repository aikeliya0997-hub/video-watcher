# video-watcher：让 AI 看视频，也能看直播

> An Agent Skill (SKILL.md) that lets Claude Code, Codex and other agents **watch videos and live streams**:
> timestamped transcript + keyframes (+ optional Gemini), then write study notes. Live streams are recorded
> in slices and processed while the stream is still going.

一个通用的 Agent Skill（SKILL.md 格式）。装进 Claude Code、Codex、Antigravity 等支持技能的 AI 工具后，
它们就能“看”视频和**正在进行的直播**，并整理出学习心得。

![video-watcher 演示：运行技能 → AI 拿到逐字稿和关键画面 → 写出学习心得](docs/demo.png)

> 真实案例：让 AI 看一个 2 分钟的 B站小红书封面教程，1 分 25 秒拿到材料，AI 读完写出的心得见
> [examples/xiaohongshu-cover/notes.md](examples/xiaohongshu-cover/notes.md)。关键画面里的“封面大小 3:4”
> 口播里一句没提，只听字幕的工具会漏掉。

## 亮点：边录边看直播

大多数“让 AI 看视频”的工具都要等视频下载完才能处理，直播没法用。`live.py` 的做法是：

- 直播流按固定时长（默认 5 分钟）切片
- 每录完一片，立刻转写、抽关键画面（可选交给 Gemini 总结）
- 结果持续追加到 `transcript.md`、`frames.md`，直播还没结束，前面的内容 AI 就已经能读了
- 直播结束、达到最长时长或手动停止时自动收尾

适合“晚上让 AI 替你蹲行业直播，第二天早上看笔记”这类场景。

## 原理

AI 不能直接播放视频，所以先把视频变成 AI 能读的材料：

```
视频/直播 ──yt-dlp──▶ 视频文件（直播则按时间切片）+ 字幕
                      ├─ 字幕 / Whisper 转写 ─▶ 带时间戳的逐字稿
                      ├─ ffmpeg 场景检测     ─▶ 关键画面截图
                      └─ Gemini（可选）      ─▶ 直接理解画面+声音的笔记
                                              ▼
                                   AI 阅读材料 → 写 notes.md
```

## 安装

1. 准备环境：[uv](https://docs.astral.sh/uv/) 和 `ffmpeg`
2. 把整个仓库文件夹复制（或 `git clone`）到对应工具的技能目录，例如：
   - Claude Code：`~/.claude/skills/video-watcher/`
   - Codex：`~/.codex/skills/video-watcher/`
   - Antigravity：项目里的 `.agents/skills/video-watcher/`
   （各工具的技能目录可能随版本变化，以官方文档为准）
3. （可选）设置 `GEMINI_API_KEY` 以启用 Gemini 引擎

首次运行会自动安装依赖（yt-dlp、faster-whisper、google-genai）并下载 Whisper 模型。

## 直接用命令行

```bash
# 看直播：最多录 2 小时，每 5 分钟处理一次
uv run scripts/live.py "https://live.bilibili.com/123456" --lang zh --max-minutes 120

# 看 B站 / YouTube 视频（本地免费模式）
uv run scripts/watch.py "https://www.bilibili.com/video/BVxxxx" --lang zh

# 本地视频 + Gemini 双引擎
uv run scripts/watch.py ./课程.mp4 --engine both --focus "配色和排版"
```

## 在 AI 工具里用

直接说：“帮我看一下这个直播 / 视频 <链接>，整理学习心得，重点关注配色技巧”。
AI 会调用这个技能，跑完脚本后阅读逐字稿和截图，按 [心得模板](references/notes_template.md) 写出 `notes.md`。

## 输出目录

```
<output_dir>/
├── manifest.json        # 标题、时长、来源、进度（直播时含 status / segments_done）
├── transcript.md        # 带时间戳的逐字稿
├── transcript_parts/    # 逐字稿过长时的分段
├── frames.md            # 关键画面索引（时间戳 → 图片）
├── frames/*.jpg         # 关键画面截图
└── gemini_notes.md      # Gemini 观看笔记（如果用了 gemini 引擎）
```

## 已知限制

- Whisper 转写中文会有错别字，默认 `small` 模型；追求准确可用 `--whisper-model large-v3`
- 关键画面是抽样，不是逐帧，可能漏掉演示细节；可调小 `--scene` 多抽一些，或加 `--engine gemini`
- YouTube 可能要求登录验证；部分平台（如抖音）反爬严格，可能无法下载
- 只看普通视频的话，也可以考虑更成熟的 [claude-video](https://github.com/bradautomates/claude-video)

## 使用须知

- 只用于你有权观看的内容，不绕过付费墙、DRM、验证码等限制
- `--cookies-from-browser` 只使用你自己浏览器的登录状态
- 转写和截图仅供个人学习；做成商品对外分发，需要内容作者授权

## License

MIT

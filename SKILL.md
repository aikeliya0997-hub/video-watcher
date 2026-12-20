---
name: video-watcher
description: >-
  让 AI "看"视频和直播并整理学习心得。当用户要求观看、学习、总结一个视频、课程、教程或直播
  （YouTube、B站、本地视频文件等），或要把视频内容沉淀成笔记、行业知识包、技能包时使用。
  Watch videos / livestreams (YouTube, Bilibili, local files) via transcripts, keyframes and
  optional Gemini video understanding, then write structured study notes.
---

# Video Watcher：让 AI 看视频、看直播

AI 编程工具本身不能播放视频，这个技能用脚本把视频变成 AI 能读的材料：

- **逐字稿**：优先用平台字幕，没有字幕就用本地 Whisper 语音转写（带时间戳）
- **关键画面**：按画面切换抽取截图（PPT、演示、作品案例），AI 可以直接看图
- **Gemini 笔记（可选）**：调用 Gemini 直接理解视频的画面和声音

然后由你（AI）阅读这些材料，写出学习心得。

下文中 `<SKILL_DIR>` 指本 SKILL.md 所在目录。

## 前置条件

- 已安装 `uv` 和 `ffmpeg`（`ffmpeg -version`、`uv --version` 检查）
- 首次运行会自动安装 Python 依赖并下载 Whisper 模型，需要联网
- 使用 Gemini 引擎需要环境变量 `GEMINI_API_KEY`

## 一、看视频（课程、教程、录播）

```bash
uv run <SKILL_DIR>/scripts/watch.py "<视频链接或本地文件>" -o ./video_notes --lang zh --focus "用户关心的重点"
```

常用参数：

| 参数 | 作用 |
|---|---|
| `--engine local\|gemini\|both` | local 免费（字幕/Whisper + 抽帧）；gemini 让 Gemini 直接看；both 两者都做，效果最好 |
| `--lang zh` | 中文内容建议加上，转写为简体中文 |
| `--focus "..."` | 告诉 Gemini 重点关注什么 |
| `--whisper-model small` | tiny/base/small/medium/large-v3，越大越准越慢 |
| `--max-frames 40` / `--scene 0.3` | 关键画面数量 / 切换灵敏度（设计、PPT 类可调小 scene 多抽一些） |
| `--cookies-from-browser chrome` | 使用用户自己浏览器的登录状态（仅限用户本人有权观看的内容，先征得同意） |

长视频处理需要几分钟，建议在后台运行。完成后脚本在 stdout 输出 JSON，含 `output_dir`。

## 二、看直播

```bash
uv run <SKILL_DIR>/scripts/live.py "<直播链接>" -o ./video_notes --lang zh --max-minutes 120 --segment-minutes 5
```

- 边录边处理：每录完一个切片就转写、抽帧，结果持续追加到 `transcript.md`、`frames.md`
- 直播结束、达到 `--max-minutes`、或收到 Ctrl+C / SIGTERM 时自动收尾
- 这是长时间任务，**必须在后台运行**；进行中可随时读取 `manifest.json` 查看进度（`status`、`segments_done`）

## 三、读材料并写心得（AI 的工作）

输出目录结构：

```
<output_dir>/
├── manifest.json        # 标题、时长、来源、文件清单
├── transcript.md        # 带时间戳的逐字稿
├── transcript_parts/    # 逐字稿过长时的分段（按顺序读）
├── frames.md            # 关键画面索引（时间戳 → 图片）
├── frames/*.jpg         # 关键画面截图
└── gemini_notes.md      # Gemini 观看笔记（如果用了 gemini 引擎）
```

步骤：

1. 读 `manifest.json`，了解视频是什么、有哪些材料
2. 按顺序读完逐字稿（有 `transcript_parts/` 就逐个读）。Whisper 转写会有错别字，结合上下文理解
3. 打开 `frames.md`，**查看关键画面图片**。设计、软件操作、PPT 类内容的价值大多在画面里，不要只读文字；画面很多时优先看讲到关键概念的时间点附近的图
4. 如有 `gemini_notes.md`，与自己的理解交叉核对
5. 按 [references/notes_template.md](references/notes_template.md) 在输出目录写 `notes.md`
6. 用户想沉淀为行业知识包时，把"可沉淀的规则"整理成新技能的 SKILL.md（规则要具体、可执行、可检查）

## 定时学习（例如每晚自动看）

可以用系统定时任务（cron / launchd）或 AI 工具自带的定时功能，每晚运行 `watch.py` 处理当天的视频清单，第二天再让 AI 读材料写心得。

## 边界与合规

- 只处理用户本人有权观看的内容；不破解付费墙、DRM、验证码或平台的反爬限制
- `--cookies-from-browser` 只用用户自己的登录状态，并先征得同意
- 转写和截图仅供用户个人学习；要对外分发或做成商品，必须取得内容作者授权
- 下载失败（需要登录、地区限制、平台不支持）时如实告诉用户，不要尝试绕过

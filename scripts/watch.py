#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["yt-dlp", "faster-whisper", "google-genai"]
# ///
"""看视频：下载或读取视频 → 字幕 / 语音转写 → 抽取关键画面 →（可选）Gemini 直接理解视频。

用法示例：
  uv run scripts/watch.py "https://www.bilibili.com/video/BVxxxx" -o ./video_notes
  uv run scripts/watch.py ./课程.mp4 --lang zh --focus "配色和排版技巧"
  uv run scripts/watch.py "https://youtu.be/xxxx" --engine both
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as C  # noqa: E402

SUB_LANG_PREF = ["zh-Hans", "zh-CN", "zh", "ai-zh", "zh-Hant", "zh-TW", "en", "en-US", "en-GB"]
SKIP_SUB_LANGS = ("danmaku", "live_chat")


def is_youtube(url: str) -> bool:
    return any(h in url for h in ("youtube.com/", "youtu.be/"))


def download(url: str, work: Path, cookies_browser: str | None, want_video: bool = True):
    """用 yt-dlp 下载视频和字幕。字幕失败时自动退回只下载视频。"""
    import yt_dlp

    base = {
        "outtmpl": str(work / "source.%(ext)s"),
        "format": "bv*[height<=720]+ba/b[height<=720]/bv*+ba/b",
        "merge_output_format": "mp4",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "skip_download": not want_video,
    }
    if cookies_browser:
        base["cookiesfrombrowser"] = (cookies_browser,)
    with_subs = dict(base, writesubtitles=True, writeautomaticsub=True,
                     subtitleslangs=SUB_LANG_PREF, subtitlesformat="vtt/srt/best")
    try:
        with yt_dlp.YoutubeDL(with_subs) as ydl:
            info = ydl.extract_info(url, download=True)
    except yt_dlp.utils.DownloadError as e:
        if "subtitle" not in str(e).lower():
            raise
        C.log(f"字幕下载失败（{e}），改为只下载视频 ...")
        with yt_dlp.YoutubeDL(base) as ydl:
            info = ydl.extract_info(url, download=True)

    video = next((p for p in sorted(work.glob("source.*")) if p.suffix.lower() in C.VIDEO_EXTS), None)
    subs = [p for p in work.glob("source.*")
            if p.suffix.lower() in C.SUB_EXTS and not any(k in p.name for k in SKIP_SUB_LANGS)]
    return info or {}, video, subs


def pick_subtitle(subs: list[Path]) -> Path | None:
    def rank(p: Path) -> int:
        lang = p.name[len("source."):-len(p.suffix)]
        return SUB_LANG_PREF.index(lang) if lang in SUB_LANG_PREF else len(SUB_LANG_PREF)
    return min(subs, key=rank) if subs else None


def main() -> None:
    ap = argparse.ArgumentParser(description="让 AI 看视频：生成逐字稿 + 关键画面 +（可选）Gemini 笔记")
    ap.add_argument("source", help="视频链接（YouTube / B站等 yt-dlp 支持的网站）或本地视频文件")
    ap.add_argument("-o", "--out", default="./video_notes", help="输出根目录（默认 ./video_notes）")
    ap.add_argument("--engine", choices=["local", "gemini", "both"], default="local",
                    help="local=本地字幕/Whisper+抽帧（免费）；gemini=Gemini 直接看视频；both=两者都做")
    ap.add_argument("--whisper-model", default="small",
                    help="Whisper 模型：tiny/base/small/medium/large-v3（越大越准越慢，默认 small）")
    ap.add_argument("--lang", default=None, help="语音语言，如 zh / en；不填自动识别（中文建议填 zh）")
    ap.add_argument("--force-asr", action="store_true", help="即使有字幕也用 Whisper 重新转写")
    ap.add_argument("--max-frames", type=int, default=40, help="最多抽取多少张关键画面（默认 40）")
    ap.add_argument("--scene", type=float, default=0.3, help="画面切换灵敏度 0~1，越小抽得越多（默认 0.3）")
    ap.add_argument("--no-frames", action="store_true", help="不抽关键画面")
    ap.add_argument("--focus", default="", help="希望重点关注的内容，例如“配色和排版技巧”")
    ap.add_argument("--gemini-model", default=None, help=f"Gemini 模型（默认 {C.DEFAULT_GEMINI_MODEL}）")
    ap.add_argument("--cookies-from-browser", default=None,
                    help="使用你自己浏览器的登录状态（chrome / safari / edge / firefox），仅用于你本人有权观看的内容")
    ap.add_argument("--keep-video", action="store_true", help="保留下载的视频文件（默认处理完删除）")
    args = ap.parse_args()

    C.require_ffmpeg()
    is_url = args.source.startswith(("http://", "https://"))
    use_local = args.engine in ("local", "both")
    use_gemini = args.engine in ("gemini", "both")

    out_root = Path(args.out).expanduser().resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    work = out_root / f"_work_{stamp}"
    work.mkdir()

    info: dict = {}
    video: Path | None = None
    subs: list[Path] = []
    gemini_direct_url = is_url and is_youtube(args.source) and not use_local

    if gemini_direct_url:  # YouTube + 仅 Gemini：直接把链接交给 Gemini，无需下载
        title = "youtube_" + C.slugify(args.source.rstrip("/").split("/")[-1].replace("watch?v=", ""))
    elif is_url:
        C.log("下载视频和字幕 ...")
        try:
            info, video, subs = download(args.source, work, args.cookies_from_browser)
        except Exception as e:  # noqa: BLE001
            shutil.rmtree(work, ignore_errors=True)
            msg = str(e)
            hint = ""
            if "not a bot" in msg or "Sign in" in msg or "login" in msg.lower():
                hint = ("\n该平台要求登录验证。可以：①在你自己的浏览器登录后加 --cookies-from-browser chrome；"
                        "② YouTube 视频可改用 --engine gemini，由 Gemini 直接看链接；③自己下载视频后传本地文件。")
            sys.exit(f"下载失败：{msg}{hint}")
        if video is None:
            shutil.rmtree(work, ignore_errors=True)
            sys.exit("下载失败：没有拿到视频文件。可能需要登录（试试 --cookies-from-browser chrome），或该网站不受支持。")
        title = info.get("title") or "video"
    else:
        video = Path(args.source).expanduser().resolve()
        if not video.exists():
            sys.exit(f"找不到文件：{video}")
        title = video.stem

    out_dir = out_root / f"{stamp}_{C.slugify(title)}"
    work.rename(out_dir)
    if video is not None and is_url:
        video = out_dir / video.name
    subs = [out_dir / s.name for s in subs]

    manifest: dict = {
        "title": title,
        "source": args.source,
        "uploader": info.get("uploader"),
        "duration_sec": info.get("duration") or (C.probe_duration(video) if video else None),
        "description": (info.get("description") or "")[:2000],
        "engine": args.engine,
        "focus": args.focus,
        "created_at": dt.datetime.now().isoformat(timespec="seconds"),
        "transcript_source": None,
        "transcript_files": [],
        "frames_index": None,
        "frames_count": 0,
        "gemini_notes": None,
        "notes_file": "notes.md（由 AI 根据以上材料撰写）",
    }

    if use_local and video is not None:
        segs: list[dict] = []
        sub = pick_subtitle(subs)
        if sub and not args.force_asr:
            segs = C.parse_subtitle_file(sub)
            manifest["transcript_source"] = f"字幕文件 {sub.name}"
            C.log(f"使用字幕：{sub.name}（{len(segs)} 句）")
        if not segs:
            C.log("没有可用字幕，用 Whisper 语音转写 ...")
            segs, lang = C.transcribe_whisper(video, args.whisper_model, args.lang)
            manifest["transcript_source"] = f"Whisper {args.whisper_model}（识别语言：{lang}）"
            C.log(f"转写完成：{len(segs)} 句")
        manifest["transcript_files"] = C.write_transcript(segs, out_dir)

        if not args.no_frames:
            C.log("抽取关键画面 ...")
            frames = C.extract_frames(video, out_dir / "frames", args.max_frames, args.scene)
            C.write_frames_index(frames, out_dir)
            manifest["frames_index"] = "frames.md"
            manifest["frames_count"] = len(frames)
            C.log(f"抽取了 {len(frames)} 张关键画面")

    if use_gemini:
        try:
            if gemini_direct_url:
                notes = C.gemini_analyze(args.source, args.focus, args.gemini_model, is_url=True)
            else:
                notes = C.gemini_analyze(str(video), args.focus, args.gemini_model)
            (out_dir / "gemini_notes.md").write_text(f"# Gemini 观看笔记：{title}\n\n{notes}\n",
                                                     encoding="utf-8")
            manifest["gemini_notes"] = "gemini_notes.md"
        except Exception as e:  # noqa: BLE001 - Gemini 失败时保留本地结果
            C.log(f"Gemini 分析失败：{e}")
            manifest["gemini_error"] = str(e)

    if is_url and video is not None and video.exists() and not args.keep_video:
        video.unlink()
    for s in subs:
        if s.exists():
            shutil.move(str(s), str(out_dir / f"subtitle_{s.name[len('source.'):]}"))

    C.write_json(out_dir / "manifest.json", manifest)
    print(json.dumps({"ok": True, "output_dir": str(out_dir), **{k: manifest[k] for k in (
        "title", "transcript_files", "frames_index", "frames_count", "gemini_notes")}},
        ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

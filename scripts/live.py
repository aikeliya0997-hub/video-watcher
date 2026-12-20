#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.10"
# dependencies = ["yt-dlp", "faster-whisper", "google-genai"]
# ///
"""看直播：边录边看。直播流按固定时长切片，每片录完立刻转写、抽帧（可选 Gemini 总结），
结果持续追加到输出目录，直播结束或达到最长时长后自动收尾。

用法示例：
  uv run scripts/live.py "https://live.bilibili.com/123456" --max-minutes 120 --lang zh
  uv run scripts/live.py "https://www.youtube.com/watch?v=LIVE_ID" --engine both --segment-minutes 10
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common as C  # noqa: E402


def get_title(url: str, cookies_browser: str | None) -> str:
    import yt_dlp

    opts = {"quiet": True, "no_warnings": True, "skip_download": True}
    if cookies_browser:
        opts["cookiesfrombrowser"] = (cookies_browser,)
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False) or {}
        if info.get("is_live") is False:
            C.log("提示：这个链接看起来不是正在进行的直播，录制可能马上结束。普通视频请用 watch.py。")
        return info.get("title") or "live"
    except Exception as e:  # noqa: BLE001
        C.log(f"读取直播信息失败（{e}），继续尝试录制 ...")
        return "live"


def start_recorder(url: str, seg_dir: Path, seg_sec: int, cookies_browser: str | None, log_file):
    ytdlp = [sys.executable, "-m", "yt_dlp", "--no-warnings", "--no-part",
             "-f", "best[height<=720][vcodec^=avc]/best[height<=720]/bv*[height<=720][vcodec^=avc]+ba/"
             "bv*[height<=720]+ba/best", "-o", "-", url]
    if cookies_browser:
        ytdlp[3:3] = ["--cookies-from-browser", cookies_browser]
    ffmpeg = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-i", "pipe:0",
              "-map", "0:v?", "-map", "0:a?", "-c", "copy", "-f", "segment", "-segment_time", str(seg_sec),
              "-reset_timestamps", "1", str(seg_dir / "seg_%04d.mkv")]
    rec = subprocess.Popen(ytdlp, stdout=subprocess.PIPE, stderr=log_file)
    ff = subprocess.Popen(ffmpeg, stdin=rec.stdout, stderr=log_file)
    rec.stdout.close()  # 让 ffmpeg 独占管道，yt-dlp 退出时 ffmpeg 能收到 EOF
    return rec, ff


def stop_recorder(rec: subprocess.Popen, ff: subprocess.Popen) -> None:
    if rec.poll() is None:
        rec.send_signal(signal.SIGINT)
        try:
            rec.wait(timeout=15)
        except subprocess.TimeoutExpired:
            rec.kill()
    try:
        ff.wait(timeout=30)  # 管道关闭后 ffmpeg 会写完最后一个切片
    except subprocess.TimeoutExpired:
        ff.terminate()


def append(path: Path, text: str) -> None:
    with path.open("a", encoding="utf-8") as f:
        f.write(text)


def main() -> None:
    ap = argparse.ArgumentParser(description="让 AI 看直播：边录边转写、抽帧、总结")
    ap.add_argument("url", help="直播链接（YouTube / B站直播等 yt-dlp 支持的平台）")
    ap.add_argument("-o", "--out", default="./video_notes", help="输出根目录（默认 ./video_notes）")
    ap.add_argument("--engine", choices=["local", "gemini", "both"], default="local",
                    help="local=Whisper 转写+抽帧（免费）；gemini=每个切片交给 Gemini 看；both=两者都做")
    ap.add_argument("--segment-minutes", type=float, default=5, help="每个切片多少分钟（默认 5）")
    ap.add_argument("--max-minutes", type=float, default=120, help="最长录多少分钟（默认 120）")
    ap.add_argument("--whisper-model", default="small", help="Whisper 模型（默认 small）")
    ap.add_argument("--lang", default=None, help="语音语言，如 zh / en（中文直播建议填 zh）")
    ap.add_argument("--frames-per-segment", type=int, default=6, help="每个切片最多抽几张画面（默认 6）")
    ap.add_argument("--focus", default="", help="希望重点关注的内容")
    ap.add_argument("--gemini-model", default=None)
    ap.add_argument("--cookies-from-browser", default=None,
                    help="使用你自己浏览器的登录状态（chrome / safari / edge / firefox）")
    ap.add_argument("--keep-segments", action="store_true", help="保留录下来的视频切片（默认处理完删除）")
    args = ap.parse_args()

    C.require_ffmpeg()
    use_local = args.engine in ("local", "both")
    use_gemini = args.engine in ("gemini", "both")
    seg_sec = max(30, int(args.segment_minutes * 60))
    max_sec = args.max_minutes * 60

    title = get_title(args.url, args.cookies_from_browser)
    started = dt.datetime.now()
    out_dir = Path(args.out).expanduser().resolve() / f"{started:%Y%m%d-%H%M%S}_LIVE_{C.slugify(title)}"
    seg_dir = out_dir / "_segments"
    frames_dir = out_dir / "frames"
    seg_dir.mkdir(parents=True)
    transcript = out_dir / "transcript.md"
    frames_md = out_dir / "frames.md"
    gemini_md = out_dir / "gemini_notes.md"
    transcript.write_text(f"# 直播逐字稿：{title}\n\n开始录制：{started:%Y-%m-%d %H:%M:%S}\n"
                          "（时间戳为相对录制开始的时间）\n\n", encoding="utf-8")
    frames_md.write_text("# 关键画面索引\n\n", encoding="utf-8")
    if use_gemini:
        gemini_md.write_text(f"# Gemini 直播观看笔记：{title}\n\n", encoding="utf-8")

    manifest = {
        "title": title, "source": args.url, "type": "live", "engine": args.engine,
        "focus": args.focus, "started_at": started.isoformat(timespec="seconds"),
        "status": "recording", "segments_done": 0, "recorded_sec": 0,
        "transcript_files": ["transcript.md"], "frames_index": "frames.md", "frames_count": 0,
        "gemini_notes": "gemini_notes.md" if use_gemini else None,
        "notes_file": "notes.md（由 AI 根据以上材料撰写）",
    }
    C.write_json(out_dir / "manifest.json", manifest)

    log_file = (out_dir / "recorder.log").open("w")
    C.log(f"开始录制：{title}（切片 {seg_sec}s，最长 {args.max_minutes} 分钟）→ {out_dir}")
    rec, ff = start_recorder(args.url, seg_dir, seg_sec, args.cookies_from_browser, log_file)

    t0 = time.time()
    processed, offset, frames_total = 0, 0.0, 0
    done: set[str] = set()
    stopping = False

    def handle_sigint(*_):
        nonlocal stopping
        stopping = True
    signal.signal(signal.SIGINT, handle_sigint)
    signal.signal(signal.SIGTERM, handle_sigint)

    while True:
        ended = ff.poll() is not None
        if not ended and (stopping or time.time() - t0 > max_sec):
            C.log("停止录制（手动停止或达到最长时长），处理剩余切片 ...")
            stop_recorder(rec, ff)
            ended = True

        segs = sorted(seg_dir.glob("seg_*.mkv"))
        ready = segs if ended else segs[:-1]  # 最后一个还在写，先不处理
        for seg in ready:
            if seg.name in done:
                continue
            done.add(seg.name)
            dur = C.probe_duration(seg)
            if dur < 1:
                seg.unlink(missing_ok=True)
                continue
            label = f"{C.fmt_ts(offset)} - {C.fmt_ts(offset + dur)}"
            C.log(f"处理切片 {processed + 1}：{label}")
            if use_local:
                segs_txt, _ = C.transcribe_whisper(seg, args.whisper_model, args.lang, offset)
                append(transcript, f"\n## 片段 {processed + 1}（{label}）\n\n"
                       + "\n".join(C.transcript_lines(segs_txt)) + "\n")
                frames = C.extract_frames(seg, frames_dir, args.frames_per_segment, 0.3,
                                          offset, prefix=f"s{processed + 1:03d}_")
                frames_total += len(frames)
                append(frames_md, "".join(f"- [{C.fmt_ts(f['time'])}] frames/{f['file']}\n"
                                          for f in frames))
            if use_gemini:
                try:
                    note = C.gemini_analyze(str(seg), args.focus, args.gemini_model)
                    append(gemini_md, f"\n## 片段 {processed + 1}（{label}）\n\n"
                           "（以下时间戳相对本片段开头）\n\n" + note + "\n")
                except Exception as e:  # noqa: BLE001
                    C.log(f"Gemini 分析失败：{e}")
            if not args.keep_segments:
                seg.unlink(missing_ok=True)
            processed += 1
            offset += dur
            manifest.update(segments_done=processed, recorded_sec=round(offset),
                            frames_count=frames_total)
            C.write_json(out_dir / "manifest.json", manifest)

        if ended:  # 录制已结束，上面已把所有切片处理完
            break
        time.sleep(5)

    log_file.close()
    if processed == 0:
        manifest["status"] = "failed"
        C.write_json(out_dir / "manifest.json", manifest)
        tail = (out_dir / "recorder.log").read_text(errors="ignore")[-1500:]
        sys.exit(f"没有录到任何内容。可能直播未开始、需要登录（--cookies-from-browser）或平台不支持。\n{tail}")

    manifest["status"] = "finished"
    manifest["ended_at"] = dt.datetime.now().isoformat(timespec="seconds")
    C.write_json(out_dir / "manifest.json", manifest)
    if not args.keep_segments:
        try:
            seg_dir.rmdir()
        except OSError:
            pass
    print(json.dumps({"ok": True, "output_dir": str(out_dir), "title": title,
                      "segments": processed, "recorded_sec": round(offset),
                      "frames_count": frames_total}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

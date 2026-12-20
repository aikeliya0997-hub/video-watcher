"""video-watcher 共享工具：字幕解析、Whisper 转写、关键帧抽取、Gemini 视频理解、结果写入。"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".flv", ".avi", ".m4v", ".ts"}
SUB_EXTS = {".vtt", ".srt"}

DEFAULT_GEMINI_MODEL = "gemini-flash-latest"

# 部分静态编译的 ffmpeg 找不到系统根证书，HTTPS 拉流会报 certificate verify failed。
# 若用户没有自行设置，就用 certifi 的证书包（子进程 ffmpeg 会继承这个环境变量）。
if not os.environ.get("SSL_CERT_FILE"):
    try:
        import certifi

        os.environ["SSL_CERT_FILE"] = certifi.where()
    except ImportError:
        pass

GEMINI_PROMPT = """你是一名认真听课的学员，请完整观看这段视频（同时理解画面和声音），用简体中文输出结构化学习笔记：

1. 一句话概括：这段内容讲了什么
2. 核心知识点：按时间顺序列出，每条带时间戳 [HH:MM:SS]
3. 关键画面：画面里出现的重要内容（演示步骤、案例作品、PPT 要点、软件操作等），带时间戳
4. 可直接照做的方法 / 步骤 / 清单
5. 讲者强调的易错点和注意事项
6. 值得沉淀为“行业知识包”的规则（写成可执行的规则，例如“标题字号不小于画面高度的 1/8”）
{focus}
只写视频里真实出现的内容，不要编造。"""


def log(msg: str) -> None:
    print(f"[video-watcher] {msg}", file=sys.stderr, flush=True)


def require_ffmpeg() -> None:
    for binary in ("ffmpeg", "ffprobe"):
        if not shutil.which(binary):
            sys.exit(f"缺少 {binary}。请先安装 ffmpeg（macOS 可用 `brew install ffmpeg`）。")


def fmt_ts(sec: float) -> str:
    sec = int(max(sec, 0))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


def slugify(text: str, maxlen: int = 60) -> str:
    text = re.sub(r"[\\/:*?\"<>|\s]+", "_", text or "").strip("_.")
    return text[:maxlen] or "video"


def probe_duration(path: Path) -> float:
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", str(path)],
        capture_output=True, text=True,
    )
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


# ---------------------------------------------------------------- 字幕

def _to_sec(stamp: str) -> float:
    parts = [float(p) for p in stamp.replace(",", ".").split(":")]
    while len(parts) < 3:
        parts.insert(0, 0.0)
    return parts[0] * 3600 + parts[1] * 60 + parts[2]


def parse_subtitle_file(path: Path) -> list[dict]:
    """解析 vtt / srt，返回 [{start, text}]，并去掉滚动字幕造成的重复。"""
    text = Path(path).read_text(encoding="utf-8", errors="ignore").replace("\r", "")
    segs: list[dict] = []
    for block in re.split(r"\n\s*\n", text):
        lines = [ln for ln in block.strip().split("\n") if ln.strip()]
        for i, line in enumerate(lines):
            if "-->" not in line:
                continue
            start = line.split("-->")[0].strip().split(" ")[0]
            body = re.sub(r"<[^>]+>", "", " ".join(lines[i + 1:])).strip()
            if body:
                try:
                    segs.append({"start": _to_sec(start), "text": body})
                except ValueError:
                    pass
            break
    out: list[dict] = []
    for s in segs:
        if out and (s["text"] == out[-1]["text"] or s["text"] in out[-1]["text"]):
            continue
        if out and out[-1]["text"] in s["text"]:
            out[-1]["text"] = s["text"]
            continue
        out.append(s)
    return out


# ---------------------------------------------------------------- Whisper

_WHISPER: dict = {}


def load_whisper(model_size: str):
    if model_size not in _WHISPER:
        from faster_whisper import WhisperModel

        log(f"加载 Whisper 模型 {model_size}（首次使用会自动下载）...")
        _WHISPER[model_size] = WhisperModel(model_size, device="cpu", compute_type="int8")
    return _WHISPER[model_size]


def decode_audio(path: Path, sr: int = 16000):
    """用 ffmpeg 解码成 16kHz 单声道 float32（不依赖 PyAV，兼容性更好）。"""
    import numpy as np

    r = subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-i", str(path),
         "-vn", "-ac", "1", "-ar", str(sr), "-f", "f32le", "-"],
        capture_output=True,
    )
    if r.returncode != 0:
        raise RuntimeError(f"音频解码失败：{r.stderr.decode(errors='ignore')[-500:]}")
    return np.frombuffer(r.stdout, dtype=np.float32)


def transcribe_whisper(path: Path, model_size: str = "small", language: str | None = None,
                       offset: float = 0.0) -> tuple[list[dict], str | None]:
    audio = decode_audio(path)
    if audio.size == 0:
        return [], None
    model = load_whisper(model_size)
    prompt = "以下是普通话的句子，使用简体中文。" if (language or "").startswith("zh") else None
    segments, info = model.transcribe(audio, language=language, vad_filter=True,
                                      initial_prompt=prompt)
    out = [{"start": s.start + offset, "text": s.text.strip()} for s in segments if s.text.strip()]
    if not out:  # VAD 可能把音乐、低音量人声当成静音，关掉再试一次
        segments, info = model.transcribe(audio, language=language, vad_filter=False,
                                          initial_prompt=prompt)
        out = [{"start": s.start + offset, "text": s.text.strip()} for s in segments if s.text.strip()]
    return out, getattr(info, "language", None)


# ---------------------------------------------------------------- 关键帧

def _grab_frame(video: Path, t: float, dest: Path) -> bool:
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-ss", f"{t:.2f}",
         "-i", str(video), "-frames:v", "1", "-vf", "scale='min(1280,iw)':-2",
         "-q:v", "4", "-y", str(dest)],
        check=False,
    )
    return dest.exists()


def extract_frames(video: Path, out_dir: Path, max_frames: int = 40, scene: float = 0.3,
                   offset: float = 0.0, prefix: str = "f") -> list[dict]:
    """先按画面切换（场景变化）抽帧，太少就改为均匀抽帧；返回 [{time, file}]。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    duration = probe_duration(video)
    tmp = out_dir / f"_tmp_{prefix}"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir()

    r = subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostdin", "-skip_frame", "nokey", "-i", str(video),
         "-vf", f"select='gt(scene,{scene})',showinfo,scale='min(1280,iw)':-2",
         "-fps_mode", "vfr", "-q:v", "4", str(tmp / "%05d.jpg")],
        capture_output=True, text=True,
    )
    times = [float(x) for x in re.findall(r"pts_time:([\d.]+)", r.stderr)]
    pairs = list(zip(times, sorted(tmp.glob("*.jpg"))))

    min_needed = max(3, min(max_frames, int(duration // 60) + 3))
    if len(pairs) < min_needed and duration > 0:
        for _, f in pairs:
            f.unlink(missing_ok=True)
        n = min(max_frames, max(3, int(duration // 20)))
        step = duration / (n + 1)
        pairs = []
        for i in range(1, n + 1):
            dest = tmp / f"i{i:05d}.jpg"
            if _grab_frame(video, step * i, dest):
                pairs.append((step * i, dest))

    if len(pairs) > max_frames:
        keep_idx = {round(i * (len(pairs) - 1) / (max_frames - 1)) for i in range(max_frames)}
        for i, (_, f) in enumerate(pairs):
            if i not in keep_idx:
                f.unlink(missing_ok=True)
        pairs = [p for i, p in enumerate(pairs) if i in keep_idx]

    result = []
    for i, (t, f) in enumerate(pairs, 1):
        ts = t + offset
        dest = out_dir / f"{prefix}{i:03d}_{fmt_ts(ts).replace(':', '-')}.jpg"
        f.replace(dest)
        result.append({"time": round(ts, 2), "file": dest.name})
    shutil.rmtree(tmp, ignore_errors=True)
    return result


# ---------------------------------------------------------------- Gemini

def gemini_analyze(source: str, focus: str = "", model: str | None = None,
                   is_url: bool = False) -> str:
    """让 Gemini 直接“看”视频。YouTube 链接可直传；其他情况上传本地文件。"""
    from google import genai
    from google.genai import types

    key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
    if not key:
        raise RuntimeError("未设置 GEMINI_API_KEY 环境变量，无法使用 Gemini 引擎")
    client = genai.Client(api_key=key)
    model = model or os.environ.get("GEMINI_MODEL", DEFAULT_GEMINI_MODEL)
    prompt = GEMINI_PROMPT.format(focus=f"7. 请特别关注：{focus}" if focus else "")

    uploaded = None
    if is_url:
        part = types.Part(file_data=types.FileData(file_uri=source))
    else:
        log("上传视频到 Gemini ...")
        uploaded = client.files.upload(file=source)
        while uploaded.state and uploaded.state.name == "PROCESSING":
            time.sleep(5)
            uploaded = client.files.get(name=uploaded.name)
        if uploaded.state and uploaded.state.name == "FAILED":
            raise RuntimeError("Gemini 处理视频失败")
        part = uploaded
    log(f"Gemini（{model}）正在看视频 ...")
    try:
        resp = client.models.generate_content(model=model, contents=[part, prompt])
        return resp.text or ""
    finally:
        if uploaded is not None:
            try:
                client.files.delete(name=uploaded.name)
            except Exception:  # noqa: BLE001 - 清理失败不影响结果
                pass


# ---------------------------------------------------------------- 输出

def transcript_lines(segs: list[dict]) -> list[str]:
    return [f"[{fmt_ts(s['start'])}] {s['text']}" for s in segs]


def write_transcript(segs: list[dict], out_dir: Path, chunk_chars: int = 12000) -> list[str]:
    """写 transcript.md；内容较长时再切成 transcript_parts/partNN.md 便于 AI 分段阅读。"""
    lines = transcript_lines(segs)
    (out_dir / "transcript.md").write_text("# 逐字稿\n\n" + "\n".join(lines) + "\n", encoding="utf-8")
    parts, cur, size = [], [], 0
    for ln in lines:
        if size + len(ln) > chunk_chars and cur:
            parts.append(cur)
            cur, size = [], 0
        cur.append(ln)
        size += len(ln) + 1
    if cur:
        parts.append(cur)
    if len(parts) <= 1:
        return ["transcript.md"] if lines else []
    pdir = out_dir / "transcript_parts"
    pdir.mkdir(exist_ok=True)
    files = []
    for i, p in enumerate(parts, 1):
        fp = pdir / f"part{i:02d}.md"
        fp.write_text("\n".join(p) + "\n", encoding="utf-8")
        files.append(str(fp.relative_to(out_dir)))
    return files


def write_frames_index(frames: list[dict], out_dir: Path, title: str = "关键画面索引") -> None:
    lines = [f"# {title}", ""] + [f"- [{fmt_ts(f['time'])}] frames/{f['file']}" for f in frames]
    (out_dir / "frames.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def write_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

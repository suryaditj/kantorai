import datetime
import os
import re
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import config as cfg

FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
VOICE = os.getenv("TTS_VOICE", "id-ID-ArdiNeural")
RANGE_RE = re.compile(r"(\d+(?::\d{2}){1,2})\s*-\s*(\d+(?::\d{2}){1,2})")


def _now_jakarta_iso() -> str:
    tz = datetime.timezone(datetime.timedelta(hours=7))
    return datetime.datetime.now(tz).isoformat(timespec="seconds")


def _get_output_dir() -> Path:
    for attr in ("OUTPUT_DIR", "OUT_DIR", "OUTPUT_PATH"):
        val = getattr(cfg, attr, None)
        if val:
            return Path(val)
    return Path("output")


def _ensure_output_dir(out_dir: Path) -> None:
    ensure_fn = getattr(cfg, "ensure_dirs", None)
    if callable(ensure_fn):
        try:
            ensure_fn()
        except TypeError:
            pass
    out_dir.mkdir(parents=True, exist_ok=True)


def _to_sec(token: str) -> int:
    sec = 0
    for part in token.split(":"):
        sec = sec * 60 + int(part)
    return sec


def _parse_window(window: str) -> Optional[Tuple[int, int]]:
    m = RANGE_RE.search(window or "")
    if not m:
        return None
    start, end = _to_sec(m.group(1)), _to_sec(m.group(2))
    return (start, end) if end > start else None


def _run(cmd, timeout: int = 900) -> Tuple[bool, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except Exception as e:
        return False, str(e)[:200]
    err = p.stderr or p.stdout or ""
    i = err.find("ERROR:")
    tail = (err[i:] if i != -1 else err[-300:]).replace("\n", " ")[:300]
    return p.returncode == 0, tail


def _download(url: str, start: int, end: int, out_dir: Path) -> Tuple[Optional[Path], str]:
    for old in out_dir.glob("source_clip.*"):
        old.unlink()
    base = [
        "--no-playlist", "--retries", "3",
        "-f", "bv*[height<=1080]+ba/b[height<=1080]/b",
        "--download-sections", f"*{start}-{end}",
        "--force-keyframes-at-cuts",
        "--merge-output-format", "mp4",
        "-o", str(out_dir / "source_clip.%(ext)s"),
        url,
    ]
    js = ["--js-runtimes", "node", "--remote-components", "ejs:github"]
    alt = ["--extractor-args", "youtube:player_client=tv,mweb"]
    cookies = os.getenv("YT_COOKIES_FILE", "").strip()
    has_cookies = bool(cookies and Path(cookies).exists())

    variants = []
    if has_cookies:
        variants.append(js + ["--cookies", cookies])
        variants.append(js + ["--cookies", cookies] + alt)
        variants.append(["--cookies", cookies])
    variants += [js, js + alt, []]

    first_err = ""
    for idx, extra in enumerate(variants):
        ok, tail = _run(["yt-dlp"] + extra + base)
        if idx == 0:
            first_err = tail
        if ok:
            files = sorted(out_dir.glob("source_clip.*"))
            if files:
                return files[0], ""
    prefix = "" if has_cookies else "(cookies tidak terbaca) "
    return None, prefix + first_err


def _cut_local(src_file: Path, start: int, dur: int, out_dir: Path) -> Tuple[Optional[Path], str]:
    for old in out_dir.glob("source_clip.*"):
        old.unlink()
    out = out_dir / "source_clip.mp4"
    ok, tail = _run([
        "ffmpeg", "-y", "-ss", str(start), "-i", str(src_file), "-t", str(dur),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-c:a", "aac", str(out),
    ], 900)
    if ok and out.exists():
        return out, ""
    return None, tail


def _has_audio(path: Path) -> bool:
    try:
        p = subprocess.run([
            "ffprobe", "-v", "error", "-select_streams", "a",
            "-show_entries", "stream=index", "-of", "csv=p=0", str(path),
        ], capture_output=True, text=True, timeout=60)
    except Exception:
        return False
    return p.returncode == 0 and bool((p.stdout or "").strip())


def _make_vo(text: str, out_path: Path) -> bool:
    if not text.strip():
        return False
    if out_path.exists():
        out_path.unlink()
    ok, _ = _run([
        sys.executable, "-m", "edge_tts",
        "--voice", VOICE, "--text", text, "--write-media", str(out_path),
    ], 120)
    return ok and out_path.exists()


def _render(src: Path, vo: Optional[Path], hook: str, out_path: Path,
            max_sec: int, with_text: bool, out_dir: Path) -> Tuple[bool, str]:
    has_a = _has_audio(src)
    vf = (
        "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,"
        "crop=1080:1920,boxblur=25:5[bg];"
        "[0:v]scale=1080:-2[fg];"
        "[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1"
    )
    if with_text and hook.strip():
        txt = out_dir / "hook.txt"
        txt.write_text(textwrap.fill(hook.strip(), 24), encoding="utf-8")
        vf += (
            f",drawtext=fontfile={FONT}:textfile={txt.as_posix()}"
            ":fontcolor=white:fontsize=60:line_spacing=10:box=1"
            ":boxcolor=black@0.55:boxborderw=24:x=(w-text_w)/2:y=150"
            ":enable='between(t,0,6)'"
        )
    vf += "[v]"

    cmd = ["ffmpeg", "-y", "-i", str(src)]
    if vo:
        cmd += ["-i", str(vo)]

    if has_a and vo:
        fc = vf + (";[0:a]volume=0.6[oa];[1:a]volume=1.5[va];"
                   "[oa][va]amix=inputs=2:duration=first:normalize=0[a]")
        amap = ["-map", "[a]"]
    else:
        fc = vf
        amap = ["-map", "0:a"] if has_a else (["-map", "1:a"] if vo else [])

    cmd += ["-filter_complex", fc, "-map", "[v]"] + amap + [
        "-t", str(max_sec),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
        "-movflags", "+faststart", str(out_path),
    ]
    if out_path.exists():
        out_path.unlink()
    return _run(cmd, 900)


def run_approved_pipeline(state: Dict[str, Any]) -> Dict[str, Any]:
    out_dir = _get_output_dir()
    _ensure_output_dir(out_dir)
    now_iso = _now_jakarta_iso()

    pending = state.setdefault("pending_approval", {})
    bounds = state.get("clip_bounds_sec") or {"min": 60, "max": 90}
    min_sec = int(bounds.get("min", 60))
    max_sec = int(bounds.get("max", 90))

    title = str(pending.get("title") or "Klip Gaming Terpilih")
    hook = str(pending.get("hook") or "")
    intro = str(pending.get("intro_vo") or "")
    window = str(pending.get("source_window") or "")
    source_url = str(pending.get("source_url") or "").strip()
    source_file = str(pending.get("source_file") or "").strip()
    privacy = str(state.get("upload_privacy") or "private")

    parsed = _parse_window(window)
    ok_all = False
    msg = ""
    dur = 0

    if not source_url and not source_file:
        msg = "isi source_url atau source_file dulu"
    elif not parsed:
        msg = "source_window harus format 00:14:10 - 00:15:18"
    else:
        start, end = parsed
        dur = max(min_sec, min(max_sec, end - start))
        end = start + dur

        if source_file:
            if Path(source_file).exists():
                src, err = _cut_local(Path(source_file), start, dur, out_dir)
            else:
                src, err = None, f"file tidak ditemukan: {source_file}"
        else:
            src, err = _download(source_url, start, end, out_dir)

        if not src:
            msg = f"Sumber gagal: {err}"
        else:
            vo_path = out_dir / "intro_vo.mp3"
            vo = vo_path if _make_vo(intro, vo_path) else None
            final = out_dir / "final_916_short.mp4"
            ok, err = _render(src, vo, hook, final, max_sec, True, out_dir)
            if not ok:
                ok, err = _render(src, vo, hook, final, max_sec, False, out_dir)
            if ok and final.exists():
                ok_all = True
                msg = "Render 9:16 selesai"
                src.unlink(missing_ok=True)
            else:
                msg = f"Render gagal: {err}"

    rooms = state.setdefault("rooms", {})
    rooms["GM"] = {"status": "ACTIVE", "note": f"ACC diproses: {title[:48]}"}
    rooms["INTELIJEN"] = {"status": "ACTIVE", "note": f"Window {window[:40]}"}
    rooms["KURATOR"] = {"status": "ACTIVE", "note": f"Potongan {dur}s" if dur else "Menunggu sumber & window"}
    rooms["EDITOR"] = {"status": "ACTIVE", "note": msg[:120]}
    rooms["QA_PUB"] = {
        "status": "ACTIVE",
        "note": f"Upload manual ({privacy})" if ok_all else "Belum ada video",
    }
    rooms["CUAN"] = {"status": "ACTIVE", "note": "Pantau retensi & estimasi RPM"}

    if ok_all:
        tasks = state.get("tasks")
        if isinstance(tasks, list):
            for t in tasks:
                if isinstance(t, dict) and t.get("status") != "Selesai":
                    t["status"] = "Selesai"
        prefix = out_dir.as_posix().rstrip("/")
        state["last_output"] = {
            "final_video": f"{prefix}/final_916_short.mp4",
            "voiceover": f"{prefix}/intro_vo.mp3",
            "duration_sec": dur,
            "rendered_at": now_iso,
        }
        manual = {"ok": False, "mode": "manual_upload", "privacy": privacy,
                  "detail": "Belum ada auto-upload; unduh video dari Artifacts lalu upload manual"}
        state["last_publish"] = {"published_at": now_iso, "youtube": manual, "tiktok": dict(manual)}

    state["pipeline_result"] = {"ok": ok_all, "msg": msg}
    return state


def main() -> None:
    sample: Dict[str, Any] = {
        "upload_privacy": "private",
        "clip_bounds_sec": {"min": 60, "max": 90},
        "pending_approval": {"title": "Tes", "source_window": "00:10:00 - 00:11:08", "source_url": ""},
        "tasks": [],
    }
    print(run_approved_pipeline(sample).get("pipeline_result"))


if __name__ == "__main__":
    main()

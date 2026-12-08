import datetime
import os
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import config as cfg
from moment_finder import fit_windows, fmt_hms, parse_windows

FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
VOICE = os.getenv("TTS_VOICE", "id-ID-ArdiNeural")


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


def _run(cmd, timeout: int = 900) -> Tuple[bool, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except Exception as e:
        return False, str(e)[:200]
    err = p.stderr or p.stdout or ""
    i = err.find("ERROR:")
    tail = (err[i:] if i != -1 else err[-300:]).replace("\n", " ")[:300]
    return p.returncode == 0, tail


def _build_variants() -> Tuple[List[List[str]], bool]:
    js = ["--js-runtimes", "node", "--remote-components", "ejs:github"]
    alt = ["--extractor-args", "youtube:player_client=tv,mweb"]
    cookies = os.getenv("YT_COOKIES_FILE", "").strip()
    has_cookies = bool(cookies and Path(cookies).exists())

    variants: List[List[str]] = []
    if has_cookies:
        variants.append(js + ["--cookies", cookies])
        variants.append(js + ["--cookies", cookies] + alt)
        variants.append(["--cookies", cookies])
    variants += [js, js + alt, []]
    return variants, has_cookies


def _download_segment(url: str, start: int, end: int, out_dir: Path, tag: str,
                      variants: List[List[str]], has_cookies: bool) -> Tuple[Optional[Path], str]:
    for old in out_dir.glob(f"{tag}.*"):
        old.unlink()
    base = [
        "--no-playlist", "--retries", "3",
        "-f", "bv*[height<=1080]+ba/b[height<=1080]/b",
        "--download-sections", f"*{start}-{end}",
        "--force-keyframes-at-cuts",
        "--merge-output-format", "mp4",
        "-o", str(out_dir / f"{tag}.%(ext)s"),
        url,
    ]
    first_err = ""
    for idx, extra in enumerate(list(variants)):
        ok, tail = _run(["yt-dlp"] + extra + base)
        if idx == 0:
            first_err = tail
        if ok:
            mp4 = out_dir / f"{tag}.mp4"
            files = [mp4] if mp4.exists() else sorted(out_dir.glob(f"{tag}.*"))
            if files:
                # varian yang berhasil dicoba duluan untuk segmen berikutnya
                variants.remove(extra)
                variants.insert(0, extra)
                return files[0], ""
    prefix = "" if has_cookies else "(cookies tidak terbaca) "
    return None, prefix + first_err


def _cut_local(src_file: Path, start: int, dur: int, out_dir: Path, tag: str) -> Tuple[Optional[Path], str]:
    out = out_dir / f"{tag}.mp4"
    if out.exists():
        out.unlink()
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


def _probe_duration(path: Path) -> float:
    try:
        p = subprocess.run([
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "csv=p=0", str(path),
        ], capture_output=True, text=True, timeout=60)
        return float((p.stdout or "0").strip() or 0)
    except Exception:
        return 0.0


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


def _make_part(src: Path, out_path: Path) -> Tuple[bool, str]:
    """Satu segmen -> 9:16 (1080x1920, latar blur), 30 fps, audio stereo 44.1k.
    Semua segmen dibuat dengan parameter sama supaya bisa digabung tanpa render ulang."""
    has_a = _has_audio(src)
    fc = (
        "[0:v]scale=1080:1920:force_original_aspect_ratio=increase,"
        "crop=1080:1920,boxblur=25:5[bg];"
        "[0:v]scale=1080:-2[fg];"
        "[bg][fg]overlay=(W-w)/2:(H-h)/2,setsar=1,fps=30,format=yuv420p[v]"
    )
    cmd = ["ffmpeg", "-y", "-i", str(src)]
    if has_a:
        cmd += ["-filter_complex", fc, "-map", "[v]", "-map", "0:a:0"]
    else:
        cmd += ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo",
                "-filter_complex", fc, "-map", "[v]", "-map", "1:a", "-shortest"]
    cmd += [
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", "-r", "30",
        "-c:a", "aac", "-b:a", "160k", "-ar", "44100", "-ac", "2",
        str(out_path),
    ]
    if out_path.exists():
        out_path.unlink()
    return _run(cmd, 900)


def _concat(parts: List[Path], out_path: Path, work_dir: Path) -> Tuple[bool, str]:
    lst = work_dir / "list.txt"
    lst.write_text("".join(f"file '{p.resolve().as_posix()}'\n" for p in parts), encoding="utf-8")
    if out_path.exists():
        out_path.unlink()
    return _run(["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
                 "-c", "copy", str(out_path)], 600)


def _finalize(src: Path, vo: Optional[Path], hook: str, out_path: Path,
              max_sec: int, with_text: bool, work_dir: Path) -> Tuple[bool, str]:
    """Video gabungan (sudah 9:16) + teks hook + suara intro -> file akhir."""
    has_a = _has_audio(src)
    vf = "[0:v]setsar=1"
    if with_text and hook.strip():
        txt = work_dir / "hook.txt"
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
    video_duration = float(pending.get("video_duration") or 0)
    privacy = str(state.get("upload_privacy") or "private")

    wins = parse_windows(window)
    ok_all = False
    msg = ""
    dur = 0
    plan_total = 0
    n_segs = 0

    if not source_url and not source_file:
        msg = "isi source_url atau source_file dulu"
    elif not wins:
        msg = "source_window harus format 00:14:10 - 00:14:25 (banyak segmen dipisah tanda |)"
    else:
        segs = fit_windows(wins, video_duration, min_sec, max_sec)
        plan_total = sum(e - s for s, e in segs)
        n_segs = len(segs)

        work = out_dir / "_tmp"
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True, exist_ok=True)
        try:
            variants, has_cookies = _build_variants()
            parts: List[Path] = []
            errors: List[str] = []
            for i, (s, e) in enumerate(segs):
                tag = f"seg{i:02d}"
                if source_file:
                    if Path(source_file).exists():
                        src, err = _cut_local(Path(source_file), s, e - s, work, tag)
                    else:
                        src, err = None, f"file tidak ditemukan: {source_file}"
                else:
                    src, err = _download_segment(source_url, s, e, work, tag, variants, has_cookies)
                if not src:
                    errors.append(f"seg{i + 1} {fmt_hms(s)}: {err}")
                    continue
                part = work / f"part{i:02d}.mp4"
                ok, err = _make_part(src, part)
                src.unlink(missing_ok=True)
                if not ok or not part.exists():
                    errors.append(f"seg{i + 1} render: {err}")
                    continue
                parts.append(part)

            if not parts:
                msg = f"Sumber gagal: {errors[0] if errors else 'tidak ada segmen'}"
            else:
                merged = work / "merged.mp4"
                ok, err = _concat(parts, merged, work)
                if not ok or not merged.exists():
                    msg = f"Gabung gagal: {err}"
                else:
                    vo_path = out_dir / "intro_vo.mp3"
                    vo = vo_path if _make_vo(intro, vo_path) else None
                    final = out_dir / "final_916_short.mp4"
                    ok, err = _finalize(merged, vo, hook, final, max_sec, True, work)
                    if not ok:
                        ok, err = _finalize(merged, vo, hook, final, max_sec, False, work)
                    if ok and final.exists():
                        ok_all = True
                        dur = int(round(_probe_duration(final))) or plan_total
                        msg = f"Render 9:16 selesai ({len(parts)} segmen, {dur}s)"
                        if errors:
                            msg += f"; {len(errors)} segmen gagal dilewati"
                    else:
                        msg = f"Render gagal: {err}"
        finally:
            shutil.rmtree(work, ignore_errors=True)

    rooms = state.setdefault("rooms", {})
    rooms["GM"] = {"status": "ACTIVE", "note": f"ACC diproses: {title[:48]}"}
    rooms["INTELIJEN"] = {"status": "ACTIVE", "note": f"{n_segs} segmen" if n_segs else "Menunggu window"}
    rooms["KURATOR"] = {
        "status": "ACTIVE",
        "note": f"Kompilasi {n_segs} momen, {plan_total}s" if plan_total else "Menunggu sumber & window",
    }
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
        "pending_approval": {
            "title": "Tes",
            "source_window": "00:10:00 - 00:10:15 | 00:20:00 - 00:20:15 | 00:30:00 - 00:30:15 | 00:40:00 - 00:40:15",
            "source_url": "",
        },
        "tasks": [],
    }
    print(run_approved_pipeline(sample).get("pipeline_result"))


if __name__ == "__main__":
    main()

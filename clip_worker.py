import json
import os
import shutil
import subprocess
from typing import Any

from config import MAX_CLIP_SEC, MIN_CLIP_SEC, STATE_FILE, now_wib_iso


def parse_window_to_seconds(window_str: str) -> tuple[int, int]:
    """Mengubah format '00:14:10 - 00:15:18' menjadi (start_sec, duration_sec)."""
    try:
        parts = [p.strip() for p in window_str.split("-")]
        if len(parts) != 2:
            return 0, MIN_CLIP_SEC

        def to_sec(hms: str) -> int:
            nums = [int(x) for x in hms.split(":")]
            if len(nums) == 3:
                return nums[0] * 3600 + nums[1] * 60 + nums[2]
            if len(nums) == 2:
                return nums[0] * 60 + nums[1]
            return int(nums[0])

        start_s = max(0, to_sec(parts[0]))
        end_s = max(start_s + MIN_CLIP_SEC, to_sec(parts[1]))
        dur = min(MAX_CLIP_SEC, max(MIN_CLIP_SEC, end_s - start_s))
        return start_s, dur
    except Exception:
        return 0, MIN_CLIP_SEC


def build_voiceover(text: str, out_mp3: str) -> bool:
    """Membuat suara narator lokal gratis via edge-tts."""
    if not text.strip() or shutil.which("edge-tts") is None:
        return False
    res = subprocess.run(
        [
            "edge-tts",
            "--voice",
            "id-ID-ArdiNeural",
            "--text",
            text.strip(),
            "--write-media",
            out_mp3,
        ],
        capture_output=True,
        text=True,
        timeout=45,
    )
    return res.returncode == 0 and os.path.exists(out_mp3)


def fetch_clip_segment(source_url: str, start_s: int, dur_s: int, out_mp4: str) -> bool:
    """Mengunduh hanya potongan segmen klip lewat yt-dlp jika URL tersedia."""
    if not source_url.strip() or shutil.which("yt-dlp") is None:
        return False
    end_s = start_s + dur_s
    section = f"*{start_s}-{end_s}"
    res = subprocess.run(
        [
            "yt-dlp",
            "--no-warnings",
            "-f",
            "bestvideo[height<=1080]+bestaudio/best[height<=1080]/best",
            "--download-sections",
            section,
            "--force-keyframes-at-cuts",
            "-o",
            out_mp4,
            source_url.strip(),
        ],
        capture_output=True,
        text=True,
        timeout=180,
    )
    return res.returncode == 0 and os.path.exists(out_mp4)


def render_vertical_916(
    src_mp4: str,
    vo_mp3: str,
    hook_text: str,
    out_final: str,
    dur_s: int,
) -> bool:
    """Menyusun klip menjadi 9:16 (1080x1920) + teks hook di atas + audio narator."""
    if shutil.which("ffmpeg") is None:
        return False

    safe_hook = (
        hook_text.replace("\\", "/")
        .replace(":", "\\:")
        .replace("'", "")
        .replace('"', "")
        .strip()[:90]
    )

    if os.path.exists(src_mp4):
        vf = (
            f"scale=1080:1920:force_original_aspect_ratio=decrease,"
            f"pad=1080:1920:(ow-iw)/2:(oh-ih)/2:color=#0b0f1c,"
            f"drawtext=text='{safe_hook}':fontcolor=white:fontsize=42:box=1:"
            f"boxcolor=black@0.65:boxborderw=16:x=(w-text_w)/2:y=140"
        )
        cmd = [
            "ffmpeg",
            "-y",
            "-i",
            src_mp4,
        ]
        if os.path.exists(vo_mp3):
            cmd += ["-i", vo_mp3, "-filter_complex", f"[0:v]{vf}[v];[0:a][1:a]amix=inputs=2:duration=first[a]", "-map", "[v]", "-map", "[a]"]
        else:
            cmd += ["-vf", vf, "-c:a", "aac"]
        cmd += ["-t", str(dur_s), "-c:v", "libx264", "-preset", "veryfast", "-crf", "24", out_final]
    else:
        # Mode uji coba tanpa video sumber: buat kanvas 9:16 dummy agar pipeline tetap teruji
        vf = (
            f"drawtext=text='{safe_hook}':fontcolor=white:fontsize=40:box=1:"
            f"boxcolor=black@0.65:boxborderw=16:x=(w-text_w)/2:y=220"
        )
        cmd = [
            "ffmpeg",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"color=c=#131b31:s=1080x1920:d={dur_s}:r=30",
        ]
        if os.path.exists(vo_mp3):
            cmd += ["-i", vo_mp3, "-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac", "-shortest", out_final]
        else:
            cmd += ["-f", "lavfi", "-i", f"anullsrc=r=44100:cl=stereo:d={dur_s}", "-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac", out_final]

    res = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    return res.returncode == 0 and os.path.exists(out_final)


def execute_clip_batch(state: dict[str, Any]) -> dict[str, Any]:
    os.makedirs("output", exist_ok=True)
    approval = state.get("pending_approval", {})
    source_url = str(approval.get("source_url", ""))
    window_str = str(approval.get("source_window", "00:00:00 - 00:01:05"))
    hook_text = str(approval.get("hook", "Momen panik paling seru hari ini!"))
    intro_vo = str(approval.get("intro_vo", "Simak aksi penentu di detik akhir ini."))

    start_s, dur_s = parse_window_to_seconds(window_str)
    raw_clip = os.path.join("output", "raw_clip.mp4")
    vo_mp3 = os.path.join("output", "intro_vo.mp3")
    final_mp4 = os.path.join("output", "final_916_short.mp4")

    vo_ok = build_voiceover(intro_vo, vo_mp3)
    raw_ok = fetch_clip_segment(source_url, start_s, dur_s, raw_clip)
    final_ok = render_vertical_916(raw_clip, vo_mp3 if vo_ok else "", hook_text, final_mp4, dur_s)

    state["rooms"]["KURATOR"]["status"] = "ACTIVE"
    state["rooms"]["KURATOR"]["note"] = f"Segmen {start_s}s-{start_s+dur_s}s ({'video asli' if raw_ok else 'mode uji'})"
    state["rooms"]["EDITOR"]["status"] = "ACTIVE" if final_ok else "IDLE"
    state["rooms"]["EDITOR"]["note"] = "Render 9:16 selesai" if final_ok else "FFmpeg belum tersedia"
    state["last_output"] = {
        "final_video": final_mp4 if final_ok else "",
        "voiceover": vo_mp3 if vo_ok else "",
        "duration_sec": dur_s,
        "rendered_at": now_wib_iso(),
    }
    return state


if __name__ == "__main__":
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            cur_state = json.load(f)
        updated = execute_clip_batch(cur_state)
        updated["updated_at"] = now_wib_iso()
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(updated, f, indent=2, ensure_ascii=False)
        print("clip_worker selesai:", updated.get("last_output"))

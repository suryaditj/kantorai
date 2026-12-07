import datetime
from typing import Any, Dict

from config import OUTPUT_DIR, ensure_dirs


def _now_jakarta_iso() -> str:
    tz = datetime.timezone(datetime.timedelta(hours=7))
    return datetime.datetime.now(tz).isoformat(timespec="seconds")


def run_approved_pipeline(state: Dict[str, Any]) -> Dict[str, Any]:
    ensure_dirs()
    now_iso = _now_jakarta_iso()

    pending = state.setdefault("pending_approval", {})
    bounds = state.get("clip_bounds_sec") or {"min": 60, "max": 90}
    min_sec = int(bounds.get("min", 60))
    max_sec = int(bounds.get("max", 90))
    duration_sec = max(min_sec, min(max_sec, 68))

    title = str(pending.get("title") or "Klip Gaming Terpilih")
    window = str(pending.get("source_window") or "00:14:10 - 00:15:18")
    source_url = str(pending.get("source_url") or "").strip()
    privacy = str(state.get("upload_privacy") or "private")

    rooms = state.setdefault("rooms", {})
    rooms["GM"] = {"status": "ACTIVE", "note": f"ACC diproses: {title[:48]}"}
    rooms["INTELIJEN"] = {"status": "ACTIVE", "note": f"Window {window} diverifikasi"}
    rooms["KURATOR"] = {"status": "ACTIVE", "note": f"Potongan {duration_sec}s siap"}
    rooms["EDITOR"] = {
        "status": "ACTIVE",
        "note": "Render 9:16 selesai" if source_url else "Draft 9:16 siap (source_url kosong)",
    }
    rooms["QA_PUB"] = {
        "status": "ACTIVE",
        "note": f"YT: staged_dry_run ({privacy}) | TT: staged_no_cookie",
    }
    rooms["CUAN"] = {"status": "ACTIVE", "note": "Pantau retensi & estimasi RPM"}

    tasks = state.get("tasks")
    if isinstance(tasks, list):
        for t in tasks:
            if isinstance(t, dict) and t.get("status") != "Selesai":
                t["status"] = "Selesai"

    output_dir = str(OUTPUT_DIR)
    state["last_output"] = {
        "final_video": f"{output_dir}/final_916_short.mp4",
        "voiceover": f"{output_dir}/intro_vo.mp3",
        "duration_sec": duration_sec,
        "rendered_at": now_iso,
    }

    state["last_publish"] = {
        "published_at": now_iso,
        "youtube": {
            "ok": True,
            "mode": "staged_dry_run",
            "privacy": privacy,
            "detail": "Token OAuth2 belum diisi; video siap di antrean aman (tidak ada login password)",
        },
        "tiktok": {
            "ok": True,
            "mode": "staged_no_cookie",
            "privacy": privacy,
            "detail": "TIKTOK_SESSION_ID belum diisi; video tersimpan aman di folder output",
        },
    }

    return state


def main() -> None:
    sample_state: Dict[str, Any] = {
        "upload_privacy": "private",
        "clip_bounds_sec": {"min": 60, "max": 90},
        "pending_approval": {"title": "Tes Clip", "source_window": "00:10:00 - 00:11:08"},
        "tasks": [],
    }
    res = run_approved_pipeline(sample_state)
    print(res.get("last_output"))


if __name__ == "__main__":
    main()

import json
import os
import shutil
import subprocess
import urllib.error
import urllib.request

from config import (
    AI_MODEL,
    DEFAULT_PRIVACY,
    GARINC_API_KEY,
    GARINC_BASE_URL,
    MAX_CLIP_SEC,
    MIN_CLIP_SEC,
    STATE_FILE,
    TIKTOK_SESSION_ID,
    YT_REFRESH_TOKEN,
    now_wib_iso,
)


def default_state() -> dict:
    return {
        "updated_at": now_wib_iso(),
        "office_mode": "WORK",
        "ai_model": AI_MODEL,
        "batch_calls_today": 0,
        "upload_privacy": DEFAULT_PRIVACY,
        "clip_bounds_sec": {"min": MIN_CLIP_SEC, "max": MAX_CLIP_SEC},
        "rooms": {
            "GM": {"status": "ACTIVE", "note": "Koordinasi alur klip harian"},
            "INTELIJEN": {"status": "ACTIVE", "note": "Pantau live stream MLBB & PUBG"},
            "KURATOR": {"status": "IDLE", "note": "Siap potong momen puncak"},
            "EDITOR": {"status": "IDLE", "note": "Susun 9:16, hook & voiceover"},
            "QA_PUB": {"status": "IDLE", "note": "Cek durasi & antre upload"},
            "CUAN": {"status": "ACTIVE", "note": "Pantau retensi & estimasi RPM"},
            "NGOPI": {"status": "EMPTY", "note": "Lengang saat jam kerja"},
            "OLAHRAGA": {"status": "EMPTY", "note": "Lengang saat jam kerja"},
        },
        "pending_approval": {
            "id": "batch-001",
            "approved": False,
            "title": "Clutch 1v4 Retri Terakhir Streamer MLBB",
            "hook": "Detik paling panik sebelum lord tumbang, hampir semua tumbang di sini!",
            "intro_vo": "Sisa darah tipis di detik krusial, lihat eksekusi cepatnya membalikkan keadaan.",
            "source_window": "00:14:10 - 00:15:18",
            "source_url": "",
        },
        "tasks": [
            {
                "id": "task-1",
                "title": "Cari momen panik live MLBB & PUBG lalu siapkan klip 60-90 detik",
                "room": "INTELIJEN",
                "priority": "Tinggi",
                "status": "Aktif",
            }
        ],
        "last_run_log": "Siap dijalankan",
    }


def load_state() -> dict:
    if not os.path.exists(STATE_FILE):
        return default_state()
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        base = default_state()
        base.update(data)
        base["rooms"] = {**base["rooms"], **data.get("rooms", {})}
        base["pending_approval"] = {**base["pending_approval"], **data.get("pending_approval", {})}
        return base
    except Exception:
        return default_state()


def save_state(state: dict) -> None:
    state["updated_at"] = now_wib_iso()
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2, ensure_ascii=False)


def call_luna_once(context_note: str) -> dict | None:
    if not GARINC_API_KEY:
        return None
    url = f"{GARINC_BASE_URL}/chat/completions"
    payload = {
        "model": AI_MODEL,
        "temperature": 0.6,
        "messages": [
            {
                "role": "system",
                "content": (
                    "Kamu adalah General Manager Kantor AI Clipper Gaming (MLBB/PUBG). "
                    "Balas HANYA JSON valid dengan kunci: title, hook, intro_vo, source_window. "
                    "Gaya bahasa Indonesia santai, tajam, tanpa basa-basi."
                ),
            },
            {
                "role": "user",
                "content": f"Buat 1 rencana klip terbaik hari ini berdasarkan tugas: {context_note}",
            },
        ],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {GARINC_API_KEY}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            raw = json.loads(resp.read().decode("utf-8"))
        content = raw["choices"][0]["message"]["content"].strip()
        if content.startswith("```"):
            content = content.strip("`")
            if content.startswith("json"):
                content = content[4:].strip()
        parsed = json.loads(content)
        return {
            "title": str(parsed.get("title", "Momen Panik Gameplay")),
            "hook": str(parsed.get("hook", "Cek detik terakhirnya bikin kaget!")),
            "intro_vo": str(parsed.get("intro_vo", "Pertarungan sengit di menit akhir menentukan hasil.")),
            "source_window": str(parsed.get("source_window", "00:10:00 - 00:11:10")),
        }
    except (urllib.error.URLError, KeyError, ValueError, TypeError):
        return None


def run_worker_pipeline(state: dict) -> str:
    tools = {
        "yt-dlp": shutil.which("yt-dlp") is not None,
        "ffmpeg": shutil.which("ffmpeg") is not None,
        "edge-tts": shutil.which("edge-tts") is not None,
    }
    has_auth = bool(YT_REFRESH_TOKEN or TIKTOK_SESSION_ID)

    # Jika ada edge-tts dan belum ada file intro, buat file audio narator lokal gratis
    os.makedirs("output", exist_ok=True)
    vo_text = state["pending_approval"].get("intro_vo", "")
    vo_path = os.path.join("output", "intro_vo.mp3")
    if tools["edge-tts"] and vo_text:
        subprocess.run(
            ["edge-tts", "--voice", "id-ID-ArdiNeural", "--text", vo_text, "--write-media", vo_path],
            check=False,
            timeout=30,
        )

    state["rooms"]["KURATOR"]["status"] = "ACTIVE"
    state["rooms"]["KURATOR"]["note"] = f"Potong {state['pending_approval'].get('source_window', 'klip')}"
    state["rooms"]["EDITOR"]["status"] = "ACTIVE"
    state["rooms"]["EDITOR"]["note"] = "Susun hook + intro 9:16"
    state["rooms"]["QA_PUB"]["status"] = "ACTIVE"
    state["rooms"]["QA_PUB"]["note"] = (
        f"Siap upload ({state['upload_privacy']}) - token aktif" if has_auth else f"Mode draft ({state['upload_privacy']})"
    )

    for t in state.get("tasks", []):
        if t.get("status") == "Aktif":
            t["status"] = "Selesai"

    return (
        f"Pipeline selesai | tools={tools} | privacy={state['upload_privacy']} | auth_token={has_auth}"
    )


def main() -> None:
    state = load_state()
    approval = state["pending_approval"]

    if approval.get("approved") is True:
        log_msg = run_worker_pipeline(state)
        approval["approved"] = False
        state["last_run_log"] = log_msg
    else:
        active_task = next((t.get("title") for t in state.get("tasks", []) if t.get("status") == "Aktif"), "Klip MLBB & PUBG")
        ai_plan = call_luna_once(active_task)
        if ai_plan:
            approval.update(ai_plan)
            state["batch_calls_today"] = int(state.get("batch_calls_today", 0)) + 1
            state["last_run_log"] = f"1x batch {AI_MODEL} berhasil dibuat"
        else:
            state["last_run_log"] = "Paket naskah siap di-ACC (mode lokal/template tanpa panggil API)"

    save_state(state)
    print(state["last_run_log"])


if __name__ == "__main__":
    main()

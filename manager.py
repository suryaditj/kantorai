import datetime
import json
import os
import socket
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List

import config as cfg
from clip_worker import run_approved_pipeline

MODEL_NAME = os.getenv("AI_MODEL") or "gpt-6-luna"


def now_jakarta_iso() -> str:
    tz = datetime.timezone(datetime.timedelta(hours=7))
    return datetime.datetime.now(tz).isoformat(timespec="seconds")


def _clean_text(raw: str) -> str:
    cleaned = str(raw or "").strip()
    while cleaned and cleaned[0] in "[ '\"`":
        cleaned = cleaned[1:].strip()
    while cleaned and cleaned[-1] in "] '\"`":
        cleaned = cleaned[:-1].strip()
    return cleaned


def _get_state_file() -> Path:
    env_state = _clean_text(os.getenv("STATE_FILE") or "")
    if env_state:
        return Path(env_state)
    for attr in ("STATE_FILE", "STATE_PATH", "JSON_STATE_FILE"):
        val = getattr(cfg, attr, None)
        if val:
            return Path(val)
    return Path("state.json")


def _get_base_url() -> str:
    env_url = _clean_text(os.getenv("GARINC_BASE_URL") or "")
    if env_url.startswith("http"):
        return env_url.rstrip("/")
    for attr in ("GARINC_BASE_URL", "BASE_URL", "API_BASE_URL", "OPENAI_BASE_URL"):
        val = getattr(cfg, attr, None)
        if isinstance(val, str):
            cleaned_val = _clean_text(val)
            if cleaned_val.startswith("http"):
                return cleaned_val.rstrip("/")
    return "https://garinc.my.id/v1"


def _ensure_dirs() -> None:
    fn = getattr(cfg, "ensure_dirs", None)
    if callable(fn):
        try:
            fn()
        except TypeError:
            pass
    Path("output").mkdir(parents=True, exist_ok=True)


def load_state(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {
            "updated_at": now_jakarta_iso(),
            "office_mode": "WORK",
            "ai_model": MODEL_NAME,
            "batch_calls_today": 0,
            "upload_privacy": os.getenv("DEFAULT_PRIVACY") or "private",
            "clip_bounds_sec": {"min": 60, "max": 90},
            "rooms": {
                "GM": {"status": "ACTIVE", "note": "Koordinasi alur klip harian"},
                "INTELIJEN": {"status": "ACTIVE", "note": "Pantau live stream MLBB & PUBG"},
                "KURATOR": {"status": "ACTIVE", "note": "Siap deteksi momen viral"},
                "EDITOR": {"status": "ACTIVE", "note": "Siap susun format 9:16"},
                "QA_PUB": {"status": "ACTIVE", "note": "Cek durasi & jadwal upload"},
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
            "last_run_log": "Siap",
        }
    with path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    data["ai_model"] = MODEL_NAME
    return data


def save_state(path: Path, state: Dict[str, Any]) -> None:
    state["updated_at"] = now_jakarta_iso()
    state["ai_model"] = MODEL_NAME
    with path.open("w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def _extract_json_object(text: str) -> Dict[str, Any]:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end > start:
        cleaned = cleaned[start : end + 1]
    return json.loads(cleaned)


def call_luna_once(state: Dict[str, Any]) -> Dict[str, Any]:
    api_key = _clean_text(os.getenv("GARINC_API_KEY") or "")
    if not api_key:
        return {
            "ok": False,
            "reason": "GARINC_API_KEY kosong di environment/Secrets",
        }

    base_url = _get_base_url()
    if not base_url.endswith("/v1"):
        base_url = f"{base_url}/v1"
    endpoint = f"{base_url}/chat/completions"

    active_tasks: List[str] = [
        t.get("title", "") for t in (state.get("tasks") or []) if isinstance(t, dict) and t.get("title")
    ]
    task_summary = "; ".join(active_tasks[:3]) or "Cari momen panik live gaming 60-90 detik"

    payload = {
        "model": MODEL_NAME,
        "temperature": 0.7,
        "max_tokens": 350,
        "messages": [
            {
                "role": "system",
                "content": (
                    "Kamu adalah General Manager tim AI Clipper Gaming (YouTube Shorts & TikTok). "
                    "Balas HANYA dalam JSON valid tanpa markdown dengan kunci: "
                    '{"title":"...","hook":"...","intro_vo":"...","source_window":"...","gm_note":"..."}. '
                    "Bahasa Indonesia santai, tajam, cocok untuk klip gaming 60-90 detik."
                ),
            },
            {
                "role": "user",
                "content": f"Tugas aktif: {task_summary}. Buat 1 paket ide klip gaming terbaik hari ini.",
            },
        ],
    }

    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "User-Agent": "KantorAIClipper/1.0",
        },
        method="POST",
    )

    timeout_sec = 90
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            raw_body = resp.read().decode("utf-8", errors="replace")
            parsed = json.loads(raw_body)
            content = (
                parsed.get("choices", [{}])[0]
                .get("message", {})
                .get("content", "")
            )
            if not content:
                return {"ok": False, "reason": "Respons API kosong tanpa content"}
            draft = _extract_json_object(content)
            return {"ok": True, "draft": draft}
    except urllib.error.HTTPError as e:
        err_detail = e.read().decode("utf-8", errors="replace")[:130].replace("\n", " ")
        return {"ok": False, "reason": f"HTTP {e.code} ({MODEL_NAME}): {err_detail}"}
    except (TimeoutError, socket.timeout):
        return {"ok": False, "reason": f"Timeout baca respons API ({timeout_sec}s)"}
    except urllib.error.URLError as e:
        reason_str = str(e.reason)
        if "timed out" in reason_str.lower():
            return {"ok": False, "reason": f"Timeout koneksi/baca API ({timeout_sec}s)"}
        return {"ok": False, "reason": f"Koneksi gagal: {reason_str}"}
    except Exception as e:
        msg = str(e)
        if "timed out" in msg.lower():
            return {"ok": False, "reason": f"Timeout baca respons API ({timeout_sec}s)"}
        return {"ok": False, "reason": f"Error: {msg[:110]}"}


def main() -> None:
    _ensure_dirs()
    state_path = _get_state_file()
    state = load_state(state_path)

    pending = state.get("pending_approval") or {}
    rooms = state.setdefault("rooms", {})

    if pending.get("approved") is True:
        state = run_approved_pipeline(state)
        state["pending_approval"]["approved"] = False
        state["last_run_log"] = f"ACC diproses & reset ke false ({MODEL_NAME})"
        save_state(state_path, state)
        print(state["last_run_log"])
        return

    res = call_luna_once(state)
    if res.get("ok"):
        draft = res.get("draft") or {}
        current_id = pending.get("id") or "batch-001"
        state["pending_approval"] = {
            "id": current_id,
            "approved": False,
            "title": str(draft.get("title") or pending.get("title") or "Klip Gaming Viral"),
            "hook": str(draft.get("hook") or pending.get("hook") or "Detik panik yang bikin semua kaget!"),
            "intro_vo": str(draft.get("intro_vo") or pending.get("intro_vo") or "Lihat momen penentu ini sampai habis."),
            "source_window": str(draft.get("source_window") or pending.get("source_window") or "00:12:00 - 00:13:05"),
            "source_url": str(pending.get("source_url") or ""),
        }
        state["batch_calls_today"] = int(state.get("batch_calls_today") or 0) + 1
        if draft.get("gm_note"):
            rooms.setdefault("GM", {"status": "ACTIVE", "note": ""})["note"] = str(draft["gm_note"])[:140]
        state["last_run_log"] = f"Naskah baru siap di-ACC via {MODEL_NAME}"
    else:
        reason = str(res.get("reason", "gagal panggil API")).replace("\n", " ")
        state["last_run_log"] = f"Fallback template ({MODEL_NAME}): {reason}"

    save_state(state_path, state)
    print(state["last_run_log"])


if __name__ == "__main__":
    main()

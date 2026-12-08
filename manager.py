import datetime
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Tuple

import config as cfg
from clip_worker import run_approved_pipeline
from moment_finder import analyze_video, fit_windows, fmt_hms, format_windows, parse_windows

MODEL_NAME = os.getenv("AI_MODEL") or "gpt-6-luna"

URL_PATTERN = re.compile(r"https?://[^\s\]\)\"'`]+")
TIME_RANGE = re.compile(r"\d+(?::\d{2}){1,2}\s*-\s*\d+(?::\d{2}){1,2}")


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


def _find_url(raw: Any) -> str:
    if not isinstance(raw, str):
        return ""
    m = URL_PATTERN.search(raw)
    return m.group(0).rstrip("/") if m else ""


def _draft_windows(draft: Dict[str, Any]) -> List[Tuple[int, int]]:
    """Ambil daftar segmen dari jawaban AI (kunci 'segments', cadangan 'source_window')."""
    raw = draft.get("segments")
    parts: List[str] = []
    if isinstance(raw, list):
        for x in raw:
            if isinstance(x, dict):
                x = f"{x.get('start', '')} - {x.get('end', '')}"
            parts.append(str(x))
    elif isinstance(raw, str):
        parts.append(raw)
    if not parts:
        parts.append(str(draft.get("source_window") or ""))
    return parse_windows(" | ".join(parts))


def _fallback_windows(info: Dict[str, Any], half: int = 7) -> List[Tuple[int, int]]:
    """Cadangan: potongan 14 detik di pusat tiap kandidat teratas."""
    out: List[Tuple[int, int]] = []
    for c in (info.get("candidates") or [])[:6]:
        mid = int((c["lo"] + c["hi"]) / 2)
        out.append((max(0, mid - half), mid + half))
    return out


def _get_state_file() -> Path:
    for attr in ("STATE_FILE", "STATE_PATH", "JSON_STATE_FILE"):
        val = getattr(cfg, attr, None)
        if val:
            return Path(val)
    return Path("state.json")


def _get_base_url() -> str:
    env_url = _find_url(os.getenv("GARINC_BASE_URL") or "")
    if env_url:
        return env_url
    for attr in ("GARINC_BASE_URL", "BASE_URL", "API_BASE_URL", "OPENAI_BASE_URL"):
        cfg_url = _find_url(getattr(cfg, attr, None))
        if cfg_url:
            return cfg_url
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
            "upload_privacy": "private",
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


def _chat_json(system_text: str, user_text: str, max_tokens: int = 400) -> Dict[str, Any]:
    api_key = _clean_text(os.getenv("GARINC_API_KEY") or "")
    if not api_key:
        return {"ok": False, "reason": "GARINC_API_KEY kosong di environment/Secrets"}

    base_url = _get_base_url()
    if not base_url.endswith("/v1"):
        base_url = f"{base_url}/v1"
    endpoint = f"{base_url}/chat/completions"

    payload = {
        "model": MODEL_NAME,
        "temperature": 0.7,
        "max_tokens": max_tokens,
        "messages": [
            {"role": "system", "content": system_text},
            {"role": "user", "content": user_text},
        ],
    }
    body = json.dumps(payload).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
        "User-Agent": "KantorAIClipper/1.0",
    }

    last_reason = "gagal panggil API"
    for attempt in range(1, 4):
        req = urllib.request.Request(endpoint, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                parsed = json.loads(resp.read().decode("utf-8", errors="replace"))
                content = parsed.get("choices", [{}])[0].get("message", {}).get("content", "")
                if not content:
                    last_reason = "Respons API kosong tanpa content"
                else:
                    return {"ok": True, "draft": _extract_json_object(content)}
        except urllib.error.HTTPError as e:
            err_detail = e.read().decode("utf-8", errors="replace")[:130].replace("\n", " ")
            last_reason = f"HTTP {e.code} ({MODEL_NAME}): {err_detail}"
            if e.code in (400, 401, 403, 404):
                break
        except urllib.error.URLError as e:
            last_reason = f"Koneksi gagal: {e.reason}"
        except Exception as e:
            last_reason = f"Percobaan {attempt}: {str(e)[:100]}"
        time.sleep(3)
    return {"ok": False, "reason": last_reason}


def call_luna_once(state: Dict[str, Any]) -> Dict[str, Any]:
    active_tasks: List[str] = [
        t.get("title", "") for t in (state.get("tasks") or []) if isinstance(t, dict) and t.get("title")
    ]
    task_summary = "; ".join(active_tasks[:3]) or "Cari momen panik live gaming 60-90 detik"
    system_text = (
        "Kamu adalah General Manager tim AI Clipper Gaming (YouTube Shorts & TikTok). "
        "Balas HANYA dalam JSON valid tanpa markdown dengan kunci: "
        '{"title":"...","hook":"...","intro_vo":"...","source_window":"...","gm_note":"..."}. '
        "source_window WAJIB format 'HH:MM:SS - HH:MM:SS' saja, tanpa kalimat. "
        "gm_note maksimal 100 karakter. "
        "Bahasa Indonesia santai, tajam, cocok untuk klip gaming 60-90 detik. "
        "Jawab singkat, tiap nilai maksimal 1-2 kalimat."
    )
    user_text = f"Tugas aktif: {task_summary}. Buat 1 paket ide klip gaming terbaik hari ini."
    return _chat_json(system_text, user_text)


def call_luna_pick(info: Dict[str, Any], min_sec: int, max_sec: int) -> Dict[str, Any]:
    target = (min_sec + max_sec) // 2
    system_text = (
        "Kamu adalah General Manager tim AI Clipper Gaming (YouTube Shorts & TikTok). "
        "Kamu diberi beberapa kandidat bagian dari satu video live yang panjang, lengkap dengan transkrip otomatis "
        "(tanpa tanda baca; momen seru biasanya ditandai teriakan, kata kaget, dialog cepat dan ramai). "
        "Skor 'suara keras' yang tinggi berarti banyak teriakan/aksi di bagian itu. "
        "Susun SATU klip kompilasi dari 3-6 momen paling seru (panik, teriak, kaget, clutch, lucu) "
        "yang diambil dari kandidat BERBEDA, supaya penonton tidak bosan. "
        "ABAIKAN bagian yang hanya obrolan santai, lobby, menunggu, atau intro/outro; hanya ambil momen aksi di dalam game. "
        "Lebih baik 3 momen yang kuat daripada 6 momen yang lemah. "
        "Balas HANYA JSON valid tanpa markdown dengan kunci: "
        '{"title":"...","hook":"...","intro_vo":"...","segments":["HH:MM:SS - HH:MM:SS","..."],"gm_note":"..."}. '
        "Tiap segmen berdurasi 8-20 detik, berada di dalam salah satu kandidat, dan tidak saling tumpang tindih. "
        f"Total durasi semua segmen {min_sec}-{max_sec} detik (target sekitar {target} detik). "
        "Segmen pertama = momen paling seru sebagai pancingan; segmen berikutnya urut sesuai waktu video. "
        "Hook (judul teks di layar) dan intro_vo (maksimal 2 kalimat pendek) harus sesuai isi transkrip, "
        "jangan mengarang kejadian. "
        "gm_note maksimal 100 karakter. Bahasa Indonesia santai dan singkat."
    )
    lines = [f"Judul video: {info.get('title', '')}", f"Durasi: {fmt_hms(info.get('duration', 0))}", ""]
    for i, c in enumerate(info.get("candidates", []), 1):
        heat = f", skor putar ulang {int(c['heat'] * 100)}%" if c.get("heat") else ""
        loud = f", suara keras {int(c['loud'] * 100)}%" if c.get("loud") else ""
        lines.append(f"Kandidat {i}: {fmt_hms(c['lo'])} - {fmt_hms(c['hi'])}{heat}{loud}")
        lines.append(c.get("text") or "(tanpa transkrip)")
        lines.append("")
    lines.append("Susun klip kompilasi dari kandidat di atas.")
    return _chat_json(system_text, "\n".join(lines), max_tokens=700)


def _render_now(state: Dict[str, Any], state_path: Path) -> None:
    state = run_approved_pipeline(state)
    p = state["pending_approval"]
    p["approved"] = False
    pr = state.get("pipeline_result") or {}
    if pr.get("ok"):
        state["last_source"] = p.get("source_url") or p.get("source_file") or ""
        p["source_url"] = ""
        p["source_file"] = ""
        p["analyzed_url"] = ""
        if "search_range" in p:
            p["search_range"] = ""
        state["last_run_log"] = f"Render sukses ({MODEL_NAME}): {pr.get('msg', '')}"[:200]
    else:
        state["last_run_log"] = f"Render gagal: {pr.get('msg', '')}"[:200]
    save_state(state_path, state)
    print(state["last_run_log"])


def main() -> None:
    _ensure_dirs()
    state_path = _get_state_file()
    state = load_state(state_path)

    pending = state.setdefault("pending_approval", {})
    rooms = state.setdefault("rooms", {})

    # link dari input workflow (opsional, env SOURCE_URL): dianggap perintah baru
    env_url = _find_url(os.getenv("SOURCE_URL") or "")
    if env_url and env_url != str(pending.get("source_url") or "").strip():
        pending.update({
            "source_url": env_url, "source_file": "", "analyzed_url": "",
            "search_range": "", "approved": False,

    # kata kunci dari input workflow: AI cari video sendiri
    query = (os.getenv("SEARCH_QUERY") or "").strip()
    if query and not env_url and not str(pending.get("source_url") or "").strip():
        found = None
        try:
            from video_search import find_video
            found = find_video(query, skip=state.get("used_urls", []))
        except Exception as e:
            state["last_run_log"] = f"Cari video gagal: {str(e)[:150]}"
        if not found:
            if not str(state.get("last_run_log", "")).startswith("Cari video gagal"):
                state["last_run_log"] = f"Tidak ada video cocok untuk '{query}'"[:200]
            save_state(state_path, state)
            print(state["last_run_log"])
            return
        pending.update({
            "source_url": found["url"], "source_file": "", "analyzed_url": "",
            "search_range": "", "approved": False,
        })
        used = state.setdefault("used_urls", [])
        used.append(found["url"])
        state["used_urls"] = used[-50:]
        print(f"Video ditemukan: {found['title']} ({found['url']})")
            
        })
    # mode otomatis (default nyala): setelah AI memilih momen, langsung render tanpa ACC manual
    auto = state.get("auto_mode", True) is not False
    bounds = state.get("clip_bounds_sec") or {"min": 60, "max": 90}
    min_sec = int(bounds.get("min", 60))
    max_sec = int(bounds.get("max", 90))

    # 1) Sudah di-ACC: render video
    if pending.get("approved") is True:
        _render_now(state, state_path)
        return

    # 2) Ada link video: AI memilih beberapa momen sendiri
    source_url = str(pending.get("source_url") or "").strip()
    if source_url and not pending.get("source_file"):
        if pending.get("analyzed_url") == source_url:
            if auto:
                pending["approved"] = True
                _render_now(state, state_path)
                return
            state["last_run_log"] = "Naskah untuk link ini sudah siap, tunggu ACC (kosongkan analyzed_url untuk analisis ulang)"
            save_state(state_path, state)
            print(state["last_run_log"])
            return

        search_range = str(pending.get("search_range") or "").strip()
        info = analyze_video(source_url, Path("output"), min_sec, max_sec, search_range)
        if not info.get("ok"):
            state["last_run_log"] = f"Analisis video gagal: {info.get('reason')}"[:200]
            save_state(state_path, state)
            print(state["last_run_log"])
            return

        res = call_luna_pick(info, min_sec, max_sec)
        if not res.get("ok"):
            state["last_run_log"] = f"Pilih momen gagal ({MODEL_NAME}): {res.get('reason')}"[:200]
            save_state(state_path, state)
            print(state["last_run_log"])
            return

        draft = res.get("draft") or {}
        duration = float(info.get("duration") or 0)
        ai_wins = _draft_windows(draft)
        # kalau AI hanya memberi <3 segmen, tambah dari kandidat teratas supaya tetap kompilasi
        wins = ai_wins if len(ai_wins) >= 3 else ai_wins + _fallback_windows(info)
        segs = fit_windows(wins, duration, min_sec, max_sec)
        if not segs:
            state["last_run_log"] = "Susun momen gagal: jawaban AI tanpa waktu valid; isi source_window manual"
            save_state(state_path, state)
            print(state["last_run_log"])
            return

        total = sum(e - s for s, e in segs)
        window_str = format_windows(segs)
        new_p = dict(pending)
        new_p.update({
            "id": pending.get("id") or "batch-001",
            "approved": False,
            "title": str(draft.get("title") or pending.get("title") or "Klip Gaming Viral"),
            "hook": str(draft.get("hook") or pending.get("hook") or "Detik panik yang bikin semua kaget!"),
            "intro_vo": str(draft.get("intro_vo") or pending.get("intro_vo") or "Lihat momen penentu ini sampai habis."),
            "source_window": window_str,
            "video_duration": int(duration),
            "source_url": source_url,
            "analyzed_url": source_url,
        })
        state["pending_approval"] = new_p
        state["batch_calls_today"] = int(state.get("batch_calls_today") or 0) + 1
        rooms.setdefault("INTELIJEN", {"status": "ACTIVE", "note": ""})["note"] = (
            f"Video {fmt_hms(info.get('duration', 0))} dianalisis ({info.get('source')})"
        )
        rooms.setdefault("KURATOR", {"status": "ACTIVE", "note": ""})["note"] = (
            f"{len(segs)} momen terpilih, total {total}s"
        )
        if draft.get("gm_note"):
            rooms.setdefault("GM", {"status": "ACTIVE", "note": ""})["note"] = str(draft["gm_note"])[:140]
        state["last_run_log"] = f"Momen dipilih AI: {len(segs)} segmen, total {total}s. Cek lalu set approved true"
        if auto:
            print(state["last_run_log"])
            state["pending_approval"]["approved"] = True
            _render_now(state, state_path)
            return
        save_state(state_path, state)
        print(state["last_run_log"])
        return

    # 3) Tanpa link: AI hanya membuat naskah umum
    res = call_luna_once(state)
    if res.get("ok"):
        draft = res.get("draft") or {}
        old_window = str(pending.get("source_window") or "00:12:00 - 00:13:05")
        drafted = str(draft.get("source_window") or "").strip()
        if pending.get("source_file"):
            window = old_window
        elif TIME_RANGE.fullmatch(drafted):
            window = drafted
        else:
            window = old_window

        new_p = dict(pending)
        new_p.update({
            "id": pending.get("id") or "batch-001",
            "approved": False,
            "title": str(draft.get("title") or pending.get("title") or "Klip Gaming Viral"),
            "hook": str(draft.get("hook") or pending.get("hook") or "Detik panik yang bikin semua kaget!"),
            "intro_vo": str(draft.get("intro_vo") or pending.get("intro_vo") or "Lihat momen penentu ini sampai habis."),
            "source_window": window,
            "source_url": str(pending.get("source_url") or ""),
        })
        state["pending_approval"] = new_p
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

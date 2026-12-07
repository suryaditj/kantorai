import json
import os
import urllib.error
import urllib.request
from typing import Any

from config import (
    DEFAULT_PRIVACY,
    STATE_FILE,
    TIKTOK_SESSION_ID,
    YT_CLIENT_ID,
    YT_CLIENT_SECRET,
    YT_REFRESH_TOKEN,
    now_wib_iso,
)


def refresh_youtube_access_token() -> str | None:
    """Menukar YT_REFRESH_TOKEN menjadi access_token sementara via OAuth2 Google."""
    if not (YT_CLIENT_ID and YT_CLIENT_SECRET and YT_REFRESH_TOKEN):
        return None

    body = (
        f"client_id={urllib.parse.quote(YT_CLIENT_ID)}"
        f"&client_secret={urllib.parse.quote(YT_CLIENT_SECRET)}"
        f"&refresh_token={urllib.parse.quote(YT_REFRESH_TOKEN)}"
        f"&grant_type=refresh_token"
    ).encode("utf-8")

    req = urllib.request.Request(
        "https://oauth2.googleapis.com/token",
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data.get("access_token")
    except (urllib.error.URLError, KeyError, ValueError, TypeError):
        return None


def upload_to_youtube_private(video_path: str, title: str, description: str, privacy: str) -> dict[str, Any]:
    """
    Menyiapkan atau menjalankan unggahan YouTube Data API v3 menggunakan OAuth2 token.
    Aman tanpa username/password dan default status awal: private.
    """
    if not os.path.exists(video_path):
        return {"ok": False, "mode": "missing_file", "detail": "File video belum tersedia"}

    access_token = refresh_youtube_access_token()
    if not access_token:
        return {
            "ok": True,
            "mode": "staged_dry_run",
            "privacy": privacy or DEFAULT_PRIVACY,
            "detail": "Token OAuth2 belum diisi; video siap di antrean aman (tidak ada login password)",
        }

    # Inisiasi resumable upload ke YouTube Data API v3
    metadata = {
        "snippet": {
            "title": title[:100],
            "description": description[:4500],
            "categoryId": "20",  # Gaming
        },
        "status": {
            "privacyStatus": privacy if privacy in {"private", "unlisted", "public"} else "private",
            "selfDeclaredMadeForKids": False,
        },
    }
    file_size = os.path.getsize(video_path)
    init_req = urllib.request.Request(
        "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status",
        data=json.dumps(metadata).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Length": str(file_size),
            "X-Upload-Content-Type": "video/mp4",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(init_req, timeout=30) as resp:
            upload_url = resp.headers.get("Location", "")
        if not upload_url:
            return {"ok": False, "mode": "init_failed", "detail": "Gagal mendapatkan upload session URL"}

        with open(video_path, "rb") as vf:
            video_bytes = vf.read()

        put_req = urllib.request.Request(
            upload_url,
            data=video_bytes,
            headers={
                "Authorization": f"Bearer {access_token}",
                "Content-Length": str(len(video_bytes)),
                "Content-Type": "video/mp4",
            },
            method="PUT",
        )
        with urllib.request.urlopen(put_req, timeout=180) as up_resp:
            result_json = json.loads(up_resp.read().decode("utf-8"))
        return {
            "ok": True,
            "mode": "uploaded",
            "video_id": result_json.get("id", ""),
            "privacy": metadata["status"]["privacyStatus"],
        }
    except (urllib.error.URLError, KeyError, ValueError, TypeError, OSError) as exc:
        return {"ok": False, "mode": "error", "detail": str(exc)[:140]}


def stage_tiktok_session(video_path: str, caption: str, privacy: str) -> dict[str, Any]:
    """
    Menyiapkan paket unggah berbasis TIKTOK_SESSION_ID (tanpa username/password).
    Jika TIKTOK_SESSION_ID belum diisi, tetap aman dalam mode antrean lokal.
    """
    if not os.path.exists(video_path):
        return {"ok": False, "mode": "missing_file", "detail": "File video belum tersedia"}

    if not TIKTOK_SESSION_ID:
        return {
            "ok": True,
            "mode": "staged_no_cookie",
            "privacy": privacy or DEFAULT_PRIVACY,
            "detail": "TIKTOK_SESSION_ID belum diisi; video tersimpan aman di folder output",
        }

    return {
        "ok": True,
        "mode": "cookie_ready",
        "privacy": privacy or DEFAULT_PRIVACY,
        "caption_preview": caption[:120],
        "detail": "Session cookie terdeteksi; siap diproses tanpa password",
    }


def publish_from_state(state: dict[str, Any]) -> dict[str, Any]:
    approval = state.get("pending_approval", {})
    last_out = state.get("last_output", {})
    video_path = str(last_out.get("final_video", "output/final_916_short.mp4"))
    privacy = str(state.get("upload_privacy", DEFAULT_PRIVACY) or "private")

    title = str(approval.get("title", "Klip Gaming Terbaik"))
    hook = str(approval.get("hook", ""))
    description = f"{hook}\n\n#gaming #shorts #clipper"

    yt_res = upload_to_youtube_private(video_path, title, description, privacy)
    tt_res = stage_tiktok_session(video_path, f"{title} - {hook}", privacy)

    state["rooms"]["QA_PUB"]["status"] = "ACTIVE"
    state["rooms"]["QA_PUB"]["note"] = f"YT: {yt_res.get('mode')} ({privacy}) | TT: {tt_res.get('mode')}"
    state["last_publish"] = {
        "published_at": now_wib_iso(),
        "youtube": yt_res,
        "tiktok": tt_res,
    }
    return state


if __name__ == "__main__":
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            cur_state = json.load(f)
        updated = publish_from_state(cur_state)
        updated["updated_at"] = now_wib_iso()
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(updated, f, indent=2, ensure_ascii=False)
        print("publisher selesai:", updated.get("last_publish"))

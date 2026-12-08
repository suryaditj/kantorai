import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Tuple

PAIR_RE = re.compile(r"(\d+(?::\d{2}){1,2})\s*-\s*(\d+(?::\d{2}){1,2})")
CAND_COUNT = 8      # jumlah kandidat bagian video yang dikirim ke AI
CAND_GAP_SEC = 90   # jarak minimal antar kandidat
CAND_HALF_SEC = 60  # tiap kandidat = pusat +/- 60 detik


def fmt_hms(sec: float) -> str:
    sec = int(max(0, sec))
    return f"{sec // 3600:02d}:{(sec % 3600) // 60:02d}:{sec % 60:02d}"


def to_sec(token: str) -> int:
    sec = 0
    for part in token.split(":"):
        sec = sec * 60 + int(part)
    return sec


def parse_windows(text: Any) -> List[Tuple[int, int]]:
    """Ambil semua pasangan 'HH:MM:SS - HH:MM:SS' dari teks (boleh banyak)."""
    out: List[Tuple[int, int]] = []
    for a, b in PAIR_RE.findall(str(text or "")):
        s, e = to_sec(a), to_sec(b)
        if e > s:
            out.append((s, e))
    return out


def format_windows(wins: List[Tuple[int, int]]) -> str:
    return " | ".join(f"{fmt_hms(s)} - {fmt_hms(e)}" for s, e in wins)


def _total(segs: List[List[int]]) -> int:
    return sum(e - s for s, e in segs)


def fit_windows(
    wins: List[Tuple[int, int]],
    duration: float,
    min_total: int,
    max_total: int,
    seg_min: int = 6,
    seg_max: int = 22,
    max_segs: int = 6,
) -> List[Tuple[int, int]]:
    """Rapikan daftar segmen: batasi panjang tiap segmen, buang yang tumpang tindih,
    lalu pastikan total durasi ada di rentang min_total..max_total."""
    limit = int(duration) if duration else 10 ** 9
    if len(wins) == 1:
        seg_max = max_total  # satu jendela manual boleh sepanjang klip penuh

    kept: List[List[int]] = []
    for s, e in wins:
        s = max(0, int(s))
        e = int(e)
        if e <= s:
            continue
        length = max(seg_min, min(seg_max, e - s))
        e = s + length
        if e > limit:
            e = limit
            s = max(0, e - length)
        if e - s < 3:
            continue
        if any(s < ke and e > ks for ks, ke in kept):
            continue
        kept.append([s, e])
        if len(kept) >= max_segs:
            break
    if not kept:
        return []

    total = _total(kept)

    # terlalu panjang: buang segmen paling akhir, lalu pangkas sisanya
    while total > max_total and len(kept) > 1 and total - (kept[-1][1] - kept[-1][0]) >= min_total:
        kept.pop()
        total = _total(kept)
    if total > max_total:
        excess = total - max_total
        kept[-1][1] = max(kept[-1][0] + 3, kept[-1][1] - excess)
        total = _total(kept)

    # terlalu pendek: perpanjang tiap segmen secara merata (tanpa menabrak segmen lain)
    cap = max_total if len(kept) == 1 else seg_max + 8
    for _ in range(3):
        deficit = min_total - total
        if deficit <= 0:
            break
        n = len(kept)
        for seg in kept:
            add = -(-deficit // n)
            nxt = min([k[0] for k in kept if k[0] >= seg[1]] + [limit])
            prv = max([k[1] for k in kept if k[1] <= seg[0]] + [0])
            g_end = max(0, min(add, nxt - seg[1], cap - (seg[1] - seg[0])))
            seg[1] += g_end
            g_start = max(0, min(add - g_end, seg[0] - prv, cap - (seg[1] - seg[0])))
            seg[0] -= g_start
        total = _total(kept)

    return [(s, e) for s, e in kept]


def _run(cmd, timeout: int = 240) -> Tuple[bool, str, str]:
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except Exception as e:
        return False, "", str(e)[:200]
    err = p.stderr or ""
    i = err.find("ERROR:")
    tail = (err[i:] if i != -1 else err[-300:]).replace("\n", " ")[:300]
    return p.returncode == 0, p.stdout or "", tail


def _ytdlp(args: List[str], timeout: int = 240) -> Tuple[bool, str, str]:
    cookies = os.getenv("YT_COOKIES_FILE", "").strip()
    has_cookies = bool(cookies and Path(cookies).exists())
    variants: List[List[str]] = []
    if has_cookies:
        variants.append(["--js-runtimes", "node", "--remote-components", "ejs:github", "--cookies", cookies])
        variants.append(["--js-runtimes", "node", "--cookies", cookies])
        variants.append(["--cookies", cookies])
    variants += [["--js-runtimes", "node"], []]
    errors: List[str] = []
    for extra in variants:
        ok, out, tail = _run(["yt-dlp"] + extra + args, timeout)
        if ok:
            return True, out, ""
        errors.append(tail)
    prefix = "" if has_cookies else "(cookies tidak terbaca) "
    return False, "", prefix + errors[0]


def _parse_json3(path: Path) -> List[Tuple[float, float, str]]:
    segs: List[Tuple[float, float, str]] = []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return segs
    for ev in data.get("events", []):
        parts = ev.get("segs")
        if not parts:
            continue
        text = "".join(s.get("utf8", "") for s in parts).replace("\n", " ").strip()
        if not text:
            continue
        st = ev.get("tStartMs", 0) / 1000.0
        du = ev.get("dDurationMs", 0) / 1000.0
        segs.append((st, st + du, text))
    return segs


def _fetch_subs(url: str, out_dir: Path) -> List[Tuple[float, float, str]]:
    sub_dir = out_dir / "subs"
    sub_dir.mkdir(parents=True, exist_ok=True)
    for old in sub_dir.glob("*"):
        old.unlink()
    _ytdlp([
        "--skip-download", "--no-playlist",
        "--ignore-no-formats-error",
        "--write-subs", "--write-auto-subs",
        "--sub-langs", "id-orig,id,en-orig,en",
        "--sub-format", "json3",
        "-o", str(sub_dir / "sub"),
        url,
    ], 240)
    for lang in ("id-orig", "id", "en-orig", "en"):
        for f in sub_dir.glob(f"*.{lang}.json3"):
            segs = _parse_json3(f)
            if segs:
                return segs
    return []


def _pick_centers(heatmap: List[Dict[str, Any]], segs, n: int = CAND_COUNT) -> List[Tuple[float, float]]:
    centers: List[Tuple[float, float]] = []
    if heatmap:
        peaks = sorted(heatmap, key=lambda h: h.get("value", 0), reverse=True)
        for h in peaks:
            c = (float(h["start_time"]) + float(h["end_time"])) / 2
            if all(abs(c - x[0]) > CAND_GAP_SEC for x in centers):
                centers.append((c, float(h.get("value", 0))))
            if len(centers) >= n:
                break
    if len(centers) < n and segs:
        buckets: Dict[int, int] = {}
        for st, _en, tx in segs:
            b = int(st // 60)
            buckets[b] = buckets.get(b, 0) + len(tx.split()) + 3 * tx.count("!")
        for b, _sc in sorted(buckets.items(), key=lambda kv: kv[1], reverse=True):
            c = b * 60 + 30
            if all(abs(c - x[0]) > CAND_GAP_SEC for x in centers):
                centers.append((float(c), 0.0))
            if len(centers) >= n:
                break
    return centers


def _text_between(segs, lo: float, hi: float) -> str:
    lines: Dict[int, List[str]] = {}
    for st, _en, tx in segs:
        if lo <= st < hi:
            lines.setdefault(int(st // 10) * 10, []).append(tx)
    out = []
    for k in sorted(lines):
        out.append(f"[{fmt_hms(k)}] " + " ".join(lines[k]))
    return "\n".join(out)[:1200]


def analyze_video(url: str, out_dir: Path, min_sec: int, max_sec: int) -> Dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)

    ok, out, err = _ytdlp(["-J", "--no-playlist", "--skip-download", "--ignore-no-formats-error", url], 180)
    if not ok:
        return {"ok": False, "reason": f"Info video gagal: {err}"}
    try:
        info = json.loads(out)
    except Exception:
        return {"ok": False, "reason": "Info video tidak terbaca"}

    if info.get("is_live"):
        return {"ok": False, "reason": "Video masih live; tunggu rekaman (VOD) selesai"}

    duration = float(info.get("duration") or 0)
    if duration and duration < min_sec:
        return {"ok": False, "reason": f"Video {int(duration)}s lebih pendek dari batas min {min_sec}s"}

    heatmap = info.get("heatmap") or []
    segs = _fetch_subs(url, out_dir)
    centers = _pick_centers(heatmap, segs)
    if not centers:
        return {"ok": False, "reason": "Tidak ada subtitle/heatmap; isi source_window manual"}

    candidates = []
    for c, heat in centers:
        lo = max(0.0, c - CAND_HALF_SEC)
        hi = min(duration, c + CAND_HALF_SEC) if duration else c + CAND_HALF_SEC
        candidates.append({"lo": lo, "hi": hi, "heat": heat, "text": _text_between(segs, lo, hi)})

    src = "+".join(x for x, has in (("heatmap", bool(heatmap)), ("subtitle", bool(segs))) if has)
    return {
        "ok": True,
        "title": str(info.get("title") or ""),
        "duration": duration,
        "source": src,
        "candidates": candidates,
    }

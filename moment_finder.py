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

# Kata yang sering muncul saat momen panik/teriak/clutch (untuk menilai transkrip)
HOT_WORDS = {
    "anjir", "anjay", "anjrit", "njir", "waduh", "aduh", "gila", "sumpah", "mati", "tolong",
    "bahaya", "cepat", "cepetan", "kena", "habis", "kalah", "menang", "sikat", "musuh", "zona",
    "panik", "kejang", "woi", "woy", "lari", "kabur", "revive", "knock", "down", "snipe",
    "granat", "clutch", "retri", "lord", "rotasi", "tembak", "lawan", "bantu", "help", "wah",
}


def _score_text(tx: str) -> int:
    words = re.findall(r"[a-zA-Z']+", tx.lower())
    hot = sum(1 for w in words if w in HOT_WORDS)
    return len(words) + 3 * tx.count("!") + 4 * hot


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


def _pick_centers(heatmap: List[Dict[str, Any]], segs, n: int = CAND_COUNT,
                  gap: int = CAND_GAP_SEC, rng=None) -> List[Tuple[float, float]]:
    lo_r, hi_r = rng if rng else (0.0, float("inf"))
    centers: List[Tuple[float, float]] = []
    if heatmap:
        peaks = sorted(heatmap, key=lambda h: h.get("value", 0), reverse=True)
        for h in peaks:
            c = (float(h["start_time"]) + float(h["end_time"])) / 2
            if not (lo_r <= c <= hi_r):
                continue
            if all(abs(c - x[0]) > gap for x in centers):
                centers.append((c, float(h.get("value", 0))))
            if len(centers) >= n:
                break
    if len(centers) < n and segs:
        buckets: Dict[int, int] = {}
        for st, _en, tx in segs:
            if not (lo_r <= st < hi_r):
                continue
            b = int(st // 20)
            buckets[b] = buckets.get(b, 0) + _score_text(tx)
        for b, _sc in sorted(buckets.items(), key=lambda kv: kv[1], reverse=True):
            c = b * 20 + 10
            if all(abs(c - x[0]) > gap for x in centers):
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


def _measure_levels(path: Path, offset: float = 0.0) -> List[Tuple[float, float]]:
    """Ukur kerasnya suara per 2 detik dengan ffmpeg -> [(detik, dB)]."""
    af = (
        "aformat=sample_rates=8000:channel_layouts=mono,asetnsamples=n=16000:p=0,"
        "astats=metadata=1:reset=1,"
        "ametadata=mode=print:key=lavfi.astats.Overall.RMS_level:file=-"
    )
    try:
        p = subprocess.run(
            ["ffmpeg", "-v", "error", "-i", str(path), "-vn", "-af", af, "-f", "null", "-"],
            capture_output=True, text=True, timeout=1500,
        )
    except Exception:
        return []
    out: List[Tuple[float, float]] = []
    t = None
    for line in (p.stdout or "").splitlines():
        if line.startswith("frame:"):
            m = re.search(r"pts_time:([\d.]+)", line)
            t = float(m.group(1)) if m else None
        elif "RMS_level=" in line and t is not None:
            v = line.split("=", 1)[1].strip()
            try:
                db = float(v)
            except ValueError:
                db = -90.0
            out.append((t + offset, max(db, -90.0)))
    return out


def _audio_levels(url: str, out_dir: Path, rng=None) -> List[Tuple[float, float]]:
    """Unduh audio kualitas terendah (kecil) lalu ukur kerasnya suara."""
    for old in out_dir.glob("aud.*"):
        old.unlink()
    args = ["--no-playlist", "--retries", "3", "-f", "worstaudio/bestaudio",
            "-o", str(out_dir / "aud.%(ext)s")]
    offset = 0.0
    if rng:
        args += ["--download-sections", f"*{int(rng[0])}-{int(rng[1])}"]
        offset = float(rng[0])
    ok, _out, _err = _ytdlp(args + [url], 900)
    files = sorted(out_dir.glob("aud.*")) if ok else []
    if not files:
        return []
    levels = _measure_levels(files[0], offset)
    for f in out_dir.glob("aud.*"):
        f.unlink()
    return levels


def _audio_centers(levels: List[Tuple[float, float]], segs, n: int, gap: int,
                   rng=None) -> List[Tuple[float, float]]:
    """Pilih pusat kandidat dari suara paling keras (+ bonus kata panik di transkrip).
    Mengembalikan [(detik, skor_keras 0..1)]."""
    buckets: Dict[int, List[float]] = {}
    for t, db in levels:
        if rng and not (rng[0] <= t < rng[1]):
            continue
        buckets.setdefault(int(t // 20), []).append(db)
    if not buckets:
        return []
    all_db = sorted(db for v in buckets.values() for db in v)
    med = all_db[len(all_db) // 2]
    p95 = all_db[min(len(all_db) - 1, int(len(all_db) * 0.95))]
    span = max(p95 - med, 3.0)

    tx: Dict[int, int] = {}
    for st, _en, text in segs:
        b = int(st // 20)
        if b in buckets:
            tx[b] = tx.get(b, 0) + _score_text(text)
    tmax = max(tx.values()) if tx else 0

    scored = []
    for b, v in buckets.items():
        top = sorted(v, reverse=True)[:3]
        a = (sum(top) / len(top) - med) / span
        s = (tx.get(b, 0) / tmax) if tmax else 0.0
        scored.append((a + 0.5 * s, b, a))
    scored.sort(reverse=True)

    centers: List[Tuple[float, float]] = []
    for _total, b, a in scored:
        c = b * 20 + 10
        if all(abs(c - x[0]) > gap for x in centers):
            centers.append((float(c), float(max(0.0, min(1.0, a)))))
        if len(centers) >= n:
            break
    return centers


def analyze_video(url: str, out_dir: Path, min_sec: int, max_sec: int, search_range: str = "") -> Dict[str, Any]:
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

    # batas area pencarian (opsional): hanya cari momen di rentang ini, mis. bagian yang ada game-nya
    rng = None
    sr = parse_windows(search_range)
    if sr:
        r_lo = float(sr[0][0])
        r_hi = float(min(sr[0][1], duration) if duration else sr[0][1])
        if r_hi - r_lo >= min_sec:
            rng = (r_lo, r_hi)

    heatmap = info.get("heatmap") or []
    segs = _fetch_subs(url, out_dir)
    # utama: suara paling keras (teriakan, game ramai) -> tidak perlu search_range
    levels = _audio_levels(url, out_dir, rng)
    loud_mode = bool(levels)
    if loud_mode:
        centers = [(c, 0.0, loud) for c, loud in _audio_centers(levels, segs, n=8, gap=60, rng=rng)]
        half = 40
    else:
        # cadangan: grafik putar ulang / transkrip
        if rng:
            raw = _pick_centers(heatmap, segs, n=10, gap=40, rng=rng)
            half = 40
        else:
            raw = _pick_centers(heatmap, segs)
            half = CAND_HALF_SEC
        centers = [(c, heat, 0.0) for c, heat in raw]
    if not centers:
        return {"ok": False, "reason": "Tidak ada audio/subtitle/heatmap yang terbaca; isi source_window manual"}

    lo_lim, hi_lim = rng if rng else (0.0, duration if duration else float("inf"))
    candidates = []
    for c, heat, loud in centers:
        lo = max(lo_lim, c - half)
        hi = min(hi_lim, c + half)
        candidates.append({"lo": lo, "hi": hi, "heat": heat, "loud": loud, "text": _text_between(segs, lo, hi)})

    src = "+".join(x for x, has in (
        ("audio", loud_mode), ("heatmap", bool(heatmap)), ("subtitle", bool(segs))) if has)
    return {
        "ok": True,
        "title": str(info.get("title") or ""),
        "duration": duration,
        "source": src,
        "candidates": candidates,
    }

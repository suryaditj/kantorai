import os, json, re, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone

API = "https://www.googleapis.com/youtube/v3"

def _get(path, **params):
    params["key"] = os.environ["YT_API_KEY"]
    url = f"{API}/{path}?{urllib.parse.urlencode(params)}"
    with urllib.request.urlopen(url, timeout=30) as r:
        return json.load(r)

def _secs(iso):
    m = re.fullmatch(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso or "")
    if not m:
        return 0
    h, mi, s = (int(x or 0) for x in m.groups())
    return h * 3600 + mi * 60 + s

def find_video(query, days=14, min_min=10, max_min=300, skip=()):
    """Cari rekaman paling ramai. Return dict url/title/duration, atau None."""
    after = (datetime.now(timezone.utc) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    res = _get("search", part="snippet", q=query, type="video",
               order="viewCount", maxResults=25, publishedAfter=after,
               relevanceLanguage="id", regionCode="ID")
    ids = [i["id"]["videoId"] for i in res.get("items", [])]
    if not ids:
        return None
    det = _get("videos", part="contentDetails,snippet", id=",".join(ids))
    for v in det.get("items", []):
        dur = _secs(v["contentDetails"]["duration"])
        url = f"https://www.youtube.com/watch?v={v['id']}"
        if v["snippet"].get("liveBroadcastContent") != "none":
            continue  # lewati live yang masih berjalan
        if not (min_min * 60 <= dur <= max_min * 60):
            continue
        if url in skip:
            continue
        return {"url": url, "title": v["snippet"]["title"], "duration": dur}
    return None

"""
Turn the public YouTube channel feed into videos.json for the Videos section on https://duckomo.com.

The feed needs no API key: https://www.youtube.com/feeds/videos.xml?channel_id=<id>
Each video gets tags from its title and description so the site can filter by
Simulation, Real duck and Pipeline.

    python scripts/youtube_feed.py --channel UCYi-wWy34wNPwgPDG8qZdRA --out live/videos.json
    python scripts/youtube_feed.py --feed-file feed.xml --out videos.json   # offline, for tests
"""

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

NS = {
    "a": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
    "media": "http://search.yahoo.com/mrss/",
}
TAGS = [
    ("simulation", re.compile(r"simulat|digital twin|mujoco", re.I)),
    ("real", re.compile(r"real duck|unbox|first real|real robot", re.I)),
    ("pipeline", re.compile(r"lakehouse|pipeline|fabric|eventstream|kafka|dashboard", re.I)),
]


def parse(xml_text):
    root = ET.fromstring(xml_text)
    videos = []
    for e in root.findall("a:entry", NS):
        vid = e.findtext("yt:videoId", default="", namespaces=NS)
        title = e.findtext("a:title", default="", namespaces=NS)
        group = e.find("media:group", NS)
        desc = group.findtext("media:description", default="", namespaces=NS) if group is not None else ""
        stats = group.find("media:community/media:statistics", NS) if group is not None else None
        link = e.find("a:link", NS)
        url = link.get("href") if link is not None else f"https://www.youtube.com/watch?v={vid}"
        clean = re.sub(r"\s*#\w+", "", title).strip()
        text = f"{title} {desc}"
        videos.append(
            {
                "id": vid,
                "title": clean,
                "url": url,
                "short": "/shorts/" in url,
                "published": e.findtext("a:published", default="", namespaces=NS),
                "views": int(stats.get("views")) if stats is not None and stats.get("views", "").isdigit() else None,
                "thumb": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
                "tags": [name for name, rx in TAGS if rx.search(text)],
            }
        )
    videos.sort(key=lambda v: v["published"], reverse=True)
    return videos


def download(url, tries=4, wait=10.0, sleep=time.sleep):
    """Read the feed, trying again when YouTube briefly refuses (it sometimes answers 503 to CI servers)."""
    for attempt in range(1, tries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (duckomo.com video list)"})
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.read().decode("utf-8")
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            code = getattr(e, "code", None)
            if attempt == tries or (code is not None and code < 500 and code != 429):
                raise
            sys.stderr.write(f"[videos] try {attempt} failed ({e}), trying again in {wait * attempt:.0f}s\n")
            sleep(wait * attempt)
    raise RuntimeError("unreachable")


def main(argv=None):
    ap = argparse.ArgumentParser(description="YouTube channel feed to videos.json")
    ap.add_argument("--channel", default="UCYi-wWy34wNPwgPDG8qZdRA")
    ap.add_argument("--feed-file", default=None, help="read a saved feed instead of downloading it")
    ap.add_argument("--out", default="live/videos.json")
    args = ap.parse_args(argv)
    try:
        if args.feed_file:
            with open(args.feed_file, encoding="utf-8") as f:
                xml_text = f.read()
        else:
            url = f"https://www.youtube.com/feeds/videos.xml?channel_id={args.channel}"
            xml_text = download(url)
        videos = parse(xml_text)
    except Exception as e:  # noqa: BLE001 - keep the previous file when the feed is down
        sys.stderr.write(f"[videos] feed not read: {e}\n")
        return 0
    os.makedirs(os.path.dirname(args.out) or ".", exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump({"channel": args.channel, "videos": videos}, f, indent=1)
        f.write("\n")
    print(f"[videos] {len(videos)} videos")
    return 0


if __name__ == "__main__":
    sys.exit(main())

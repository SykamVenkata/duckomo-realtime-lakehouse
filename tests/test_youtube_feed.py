"""videos.json for duckomo.com: titles cleaned, tags from the text, newest first."""

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))

from youtube_feed import main, parse  # noqa: E402

FEED = """<feed xmlns:yt="http://www.youtube.com/xml/schemas/2015" xmlns:media="http://search.yahoo.com/mrss/"
 xmlns="http://www.w3.org/2005/Atom">
<entry><yt:videoId>aaa</yt:videoId><title>Back up after a fall (in simulation) #shorts</title>
<link rel="alternate" href="https://www.youtube.com/shorts/aaa"/><published>2026-12-18T03:46:05+00:00</published>
<media:group><media:description>Streams into a Fabric Lakehouse</media:description>
<media:community><media:statistics views="117"/></media:community></media:group></entry>
<entry><yt:videoId>bbb</yt:videoId><title>Unboxing the real duck</title>
<link rel="alternate" href="https://www.youtube.com/watch?v=bbb"/><published>2026-12-11T13:53:35+00:00</published>
<media:group><media:description>First look</media:description></media:group></entry>
</feed>"""


def test_parse_feed():
    v = parse(FEED)
    assert [x["id"] for x in v] == ["aaa", "bbb"]
    assert v[0]["title"] == "Back up after a fall (in simulation)"
    assert v[0]["short"] is True and v[1]["short"] is False
    assert v[0]["views"] == 117 and v[1]["views"] is None
    assert v[0]["tags"] == ["simulation", "pipeline"]
    assert v[1]["tags"] == ["real"]


def test_main_writes_file_and_survives_bad_feed(tmp_path):
    feed = tmp_path / "feed.xml"
    feed.write_text(FEED, encoding="utf-8")
    out = tmp_path / "videos.json"
    assert main(["--feed-file", str(feed), "--out", str(out)]) == 0
    assert len(json.loads(out.read_text(encoding="utf-8"))["videos"]) == 2
    bad = tmp_path / "bad.xml"
    bad.write_text("not xml", encoding="utf-8")
    assert main(["--feed-file", str(bad), "--out", str(out)]) == 0
    assert len(json.loads(out.read_text(encoding="utf-8"))["videos"]) == 2  # previous file kept


def test_download_retries_on_503_then_succeeds(monkeypatch):
    import io
    import urllib.error

    import youtube_feed as yf

    calls = []

    def fake_urlopen(req, timeout=20):
        calls.append(1)
        if len(calls) < 3:
            raise urllib.error.HTTPError(req.full_url, 503, "Service Unavailable", None, None)
        return io.BytesIO(b"<feed/>")

    monkeypatch.setattr(yf.urllib.request, "urlopen", fake_urlopen)
    assert yf.download("https://example.invalid/feed", sleep=lambda s: None) == "<feed/>"
    assert len(calls) == 3


def test_download_gives_up_on_404(monkeypatch):
    import urllib.error

    import pytest

    import youtube_feed as yf

    def fake_urlopen(req, timeout=20):
        raise urllib.error.HTTPError(req.full_url, 404, "Not Found", None, None)

    monkeypatch.setattr(yf.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(urllib.error.HTTPError):
        yf.download("https://example.invalid/feed", sleep=lambda s: None)

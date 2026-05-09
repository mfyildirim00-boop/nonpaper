"""
NonPaper veri çekme pipeline'ı (yt-dlp tabanlı).

Çalıştırma:
    python fetcher.py            # video listesi + transkriptler
    python fetcher.py videos     # sadece video listesi
    python fetcher.py subs       # sadece transkriptler
    python fetcher.py stats      # durum raporu
"""
import os
import sys
import time
import logging
from pathlib import Path

from dotenv import load_dotenv
load_dotenv()

from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError
import webvtt

from database import get_db, init_db

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger(__name__)
logging.getLogger("yt_dlp").setLevel(logging.ERROR)

CHANNEL_URL = "https://www.youtube.com/@non_paper"
SUBS_DIR = Path("subs")
SUBS_DIR.mkdir(exist_ok=True)

# Cookie kaynağı: önce cookies.txt dosyası, yoksa Chrome tarayıcısı
COOKIES_FILE = Path("cookies.txt")
if COOKIES_FILE.exists():
    COOKIE_OPTS = {"cookiefile": str(COOKIES_FILE)}
    log.info("cookies.txt bulundu, oradan kullanılacak.")
else:
    COOKIE_OPTS = {"cookiesfrombrowser": ("chrome",)}
    log.info("cookies.txt yok, Chrome tarayıcısı denenecek (Chrome kapalı olmalı).")


# ── Kanal Tarama ──────────────────────────────────────────────────────────────

def list_channel_videos() -> list[dict]:
    """Kanaldaki tüm videoları listeler: regular + shorts + streams."""
    log.info(f"Kanal taranıyor: {CHANNEL_URL}")

    base_opts = {
        "quiet": True,
        "no_warnings": True,
        "ignoreerrors": True,
        "extract_flat": True,
        **COOKIE_OPTS,
    }

    all_videos = []

    for tab in ["videos", "shorts", "streams"]:
        url = f"{CHANNEL_URL}/{tab}"
        log.info(f"  → /{tab} taranıyor...")
        try:
            with YoutubeDL(base_opts) as ydl:
                info = ydl.extract_info(url, download=False)
        except DownloadError as e:
            log.warning(f"    {tab} alınamadı: {e}")
            continue

        if not info:
            continue

        entries = info.get("entries") or []
        count_in_tab = 0
        for entry in entries:
            if not entry or not entry.get("id"):
                continue
            all_videos.append(
                {
                    "id": entry["id"],
                    "title": entry.get("title", "") or "",
                    "thumbnail_url": _best_thumb(entry),
                    "published_at": "",  # detaylı çekmek pahalı; gerekirse sonra alınır
                }
            )
            count_in_tab += 1
        log.info(f"    {count_in_tab} adet bulundu")

    # Dedupe
    seen = set()
    unique = []
    for v in all_videos:
        if v["id"] in seen:
            continue
        seen.add(v["id"])
        unique.append(v)

    log.info(f"Toplam tekil video: {len(unique)}")
    return unique


def _best_thumb(entry: dict) -> str:
    thumbs = entry.get("thumbnails") or []
    if thumbs:
        # En yüksek çözünürlüklü olanı seç
        return sorted(thumbs, key=lambda t: t.get("height", 0))[-1].get("url", "")
    if entry.get("id"):
        return f"https://i.ytimg.com/vi/{entry['id']}/mqdefault.jpg"
    return ""


def save_videos(videos: list[dict]) -> int:
    conn = get_db()
    cur = conn.cursor()
    new_count = 0
    for v in videos:
        cur.execute("SELECT 1 FROM videos WHERE id = ?", (v["id"],))
        if cur.fetchone():
            continue
        cur.execute(
            """
            INSERT INTO videos (id, title, description, published_at, thumbnail_url)
            VALUES (?, ?, '', ?, ?)
            """,
            (v["id"], v["title"], v["published_at"], v["thumbnail_url"]),
        )
        cur.execute(
            "INSERT INTO videos_fts (video_id, title, description) VALUES (?, ?, '')",
            (v["id"], v["title"]),
        )
        new_count += 1
    conn.commit()
    conn.close()
    log.info(f"{new_count} yeni video kaydedildi.")
    return new_count


# ── Altyazı İndirme ───────────────────────────────────────────────────────────

_LANG_PRIORITY = ("tr", "tr-TR", "tr-orig", "en", "en-orig", "a.tr")


def _vtt_path(video_id: str) -> Path | None:
    """video_id'ye ait herhangi bir VTT dosyasını bulur, dil önceliğine göre."""
    candidates = list(SUBS_DIR.glob(f"{video_id}.*.vtt"))
    if not candidates:
        return None

    def lang_score(path: Path) -> int:
        # "abc.tr.vtt" → "tr"
        parts = path.name.split(".")
        lang = parts[-2] if len(parts) >= 3 else ""
        for i, pref in enumerate(_LANG_PRIORITY):
            if lang == pref:
                return i
        return 999

    return min(candidates, key=lang_score)


def download_subtitle(video_id: str) -> Path | None:
    """Bir videonun otomatik Türkçe altyazısını indirir."""
    existing = _vtt_path(video_id)
    if existing:
        return existing

    opts = {
        "quiet": True,
        "no_warnings": True,
        "ignoreerrors": True,
        "writeautomaticsub": True,
        "writesubtitles": True,
        "subtitleslangs": ["tr", "tr-TR", "tr-orig", "en", "en-orig"],
        "subtitlesformat": "vtt",
        "skip_download": True,
        "ignore_no_formats_error": True,   # video formatı bulamasa da altyazı indirsin
        "outtmpl": str(SUBS_DIR / "%(id)s.%(ext)s"),
        **COOKIE_OPTS,
    }

    try:
        with YoutubeDL(opts) as ydl:
            ydl.download([f"https://www.youtube.com/watch?v={video_id}"])
    except Exception as e:
        log.error(f"İndirme hatası: {e}")
        return None

    return _vtt_path(video_id)


def parse_vtt(vtt_path: Path) -> list[dict]:
    """VTT dosyasını okur ve segmentlere ayırır."""
    segments = []
    seen_text = set()
    for caption in webvtt.read(str(vtt_path)):
        text = " ".join(caption.text.split()).strip()
        if not text or text in seen_text:
            continue
        seen_text.add(text)

        # "00:00:30.500" → saniye
        h, m, s = caption.start.split(":")
        start_sec = float(s) + 60 * int(m) + 3600 * int(h)
        segments.append({"text": text, "start": start_sec})
    return segments


def fetch_transcripts(limit: int = 0):
    """Transkripti olmayan videolar için altyazı indirir ve veritabanına yazar."""
    conn = get_db()
    cur = conn.cursor()
    query = """
        SELECT id, title FROM videos
        WHERE transcript_fetched = 0 AND transcript_error = 0
        ORDER BY published_at DESC
    """
    if limit:
        query += f" LIMIT {limit}"
    cur.execute(query)
    pending = cur.fetchall()
    conn.close()

    log.info(f"{len(pending)} video için altyazı indirilecek.")

    success = 0
    fail = 0
    for i, row in enumerate(pending, 1):
        vid, title = row["id"], row["title"]

        if i % 25 == 0:
            log.info(f"--- İlerleme: {i}/{len(pending)}  [✓{success}  ✗{fail}] ---")

        vtt = download_subtitle(vid)
        if not vtt:
            log.warning(f"✗ [{vid}] {title[:50]} — altyazı yok")
            _mark_error(vid)
            fail += 1
            time.sleep(0.5)
            continue

        try:
            segments = parse_vtt(vtt)
        except Exception as e:
            log.error(f"! [{vid}] VTT parse hatası: {e}")
            _mark_error(vid)
            fail += 1
            continue

        if not segments:
            _mark_error(vid)
            fail += 1
            continue

        _save_segments(vid, segments)
        success += 1
        log.info(f"✓ [{vid}] {title[:60]} — {len(segments)} segment")
        time.sleep(0.4)  # YouTube'a nazik ol

    log.info(f"Altyazı indirme tamamlandı: ✓{success}  ✗{fail}")


def _save_segments(video_id: str, segments: list[dict]):
    conn = get_db()
    cur = conn.cursor()
    for seg in segments:
        cur.execute(
            "INSERT INTO segments (video_id, text, start_time) VALUES (?, ?, ?)",
            (video_id, seg["text"], seg["start"]),
        )
        cur.execute(
            "INSERT INTO segments_fts (video_id, start_time, text) VALUES (?, ?, ?)",
            (video_id, str(seg["start"]), seg["text"]),
        )
    cur.execute("UPDATE videos SET transcript_fetched = 1 WHERE id = ?", (video_id,))
    conn.commit()
    conn.close()


def _mark_error(video_id: str):
    conn = get_db()
    conn.execute("UPDATE videos SET transcript_error = 1 WHERE id = ?", (video_id,))
    conn.commit()
    conn.close()


# ── Stats ─────────────────────────────────────────────────────────────────────

def get_stats() -> dict:
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM videos")
    total = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM videos WHERE transcript_fetched=1")
    transcribed = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM videos WHERE transcript_error=1")
    errors = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM segments")
    segments = cur.fetchone()[0]
    conn.close()
    return {
        "total_videos": total,
        "transcribed": transcribed,
        "errors": errors,
        "pending": total - transcribed - errors,
        "total_segments": segments,
    }


# ── CLI ───────────────────────────────────────────────────────────────────────

def main():
    init_db()
    cmd = sys.argv[1] if len(sys.argv) > 1 else "all"

    if cmd in ("all", "videos"):
        videos = list_channel_videos()
        save_videos(videos)
        if cmd == "videos":
            return

    if cmd in ("all", "subs"):
        fetch_transcripts()

    if cmd == "stats":
        pass

    print("\n=== Durum ===")
    for k, v in get_stats().items():
        print(f"  {k}: {v}")


if __name__ == "__main__":
    main()

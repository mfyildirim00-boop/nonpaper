import os
import re
import json
from pathlib import Path
from contextlib import asynccontextmanager
from dotenv import load_dotenv
load_dotenv()
from fastapi import FastAPI, Query, HTTPException, BackgroundTasks
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from database import init_db, get_db
from fetcher import list_channel_videos, save_videos, fetch_transcripts, get_stats


# ── Pydantic models ─────────────────────────────────────────────────────────

class ClaimCreate(BaseModel):
    claim_text: str = Field(..., min_length=4, max_length=2000)
    quote_text: str = ""
    video_id: str | None = None
    timecode: float | None = None
    claim_date: str = ""
    category: str = ""
    status: str = "pending"
    outcome_text: str = ""
    outcome_date: str = ""


class ClaimUpdate(BaseModel):
    claim_text: str | None = None
    quote_text: str | None = None
    video_id: str | None = None
    timecode: float | None = None
    claim_date: str | None = None
    category: str | None = None
    status: str | None = None
    outcome_text: str | None = None
    outcome_date: str | None = None


VALID_STATUSES = {"pending", "realized", "failed", "partial"}


class DraftRequest(BaseModel):
    video_id: str
    timecode: float


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(title="NonPaper Arama", lifespan=lifespan)


# ── Yardımcılar ─────────────────────────────────────────────────────────────

def format_time(seconds: float) -> str:
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    return f"{h:02d}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def safe_fts_query(q: str) -> str:
    """Kullanıcı girdisini FTS5 MATCH sorgusuna dönüştürür."""
    q = q.strip()
    q = re.sub(r'[^\w\sÀ-ɏ]', ' ', q, flags=re.UNICODE)
    words = q.split()
    if not words:
        raise HTTPException(status_code=400, detail="Geçersiz arama terimi.")
    return " ".join(f'"{w}"*' for w in words)


# ── API Endpoints ─────────────────────────────────────────────────────────────

@app.get("/api/search/title")
def search_title(q: str = Query(..., min_length=2, max_length=200)):
    fts_q = safe_fts_query(q)
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT
            f.video_id              AS id,
            v.title,
            v.published_at,
            v.thumbnail_url,
            v.transcript_fetched
        FROM videos_fts f
        JOIN videos v ON f.video_id = v.id
        WHERE videos_fts MATCH ?
        ORDER BY rank
        LIMIT 30
        """,
        (fts_q,),
    )
    results = [dict(r) for r in cur.fetchall()]
    conn.close()
    for r in results:
        r["youtube_url"] = f"https://www.youtube.com/watch?v={r['id']}"
    return {"results": results, "count": len(results)}


@app.get("/api/search/transcript")
def search_transcript(q: str = Query(..., min_length=2, max_length=200)):
    fts_q = safe_fts_query(q)
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT
            f.video_id,
            CAST(f.start_time AS REAL)  AS start_time,
            f.text                      AS segment_text,
            v.title,
            v.thumbnail_url,
            v.published_at
        FROM segments_fts f
        JOIN videos v ON f.video_id = v.id
        WHERE segments_fts MATCH ?
        ORDER BY rank
        LIMIT 200
        """,
        (fts_q,),
    )
    raw = [dict(r) for r in cur.fetchall()]

    # Video başına grupla; videodaki birbirine yakın eşleşmeleri (60 sn içinde) tek hit say
    grouped: dict[str, dict] = {}
    seen_buckets: set[tuple[str, int]] = set()

    for r in raw:
        vid = r["video_id"]
        bucket = (vid, int(r["start_time"]) // 60)
        if bucket in seen_buckets:
            continue
        seen_buckets.add(bucket)

        if vid not in grouped:
            grouped[vid] = {
                "video_id":      vid,
                "title":         r["title"],
                "thumbnail_url": r["thumbnail_url"],
                "published_at":  r["published_at"],
                "youtube_url":   f"https://www.youtube.com/watch?v={vid}",
                "matches":       [],
            }

        if len(grouped[vid]["matches"]) >= 5:
            continue
        grouped[vid]["matches"].append(
            {"start_time": r["start_time"], "match_text": r["segment_text"]}
        )

    # Her video için: ilk 3 timecode'a bağlam metni ekle
    results = []
    for entry in list(grouped.values())[:25]:
        for i, m in enumerate(entry["matches"]):
            t = m["start_time"]
            m["timecode"] = format_time(t)
            m["youtube_url"] = f"https://www.youtube.com/watch?v={entry['video_id']}&t={int(t)}s"

            if i < 3:
                cur.execute(
                    """
                    SELECT text FROM segments
                    WHERE video_id = ?
                      AND start_time BETWEEN ? AND ?
                    ORDER BY start_time
                    """,
                    (entry["video_id"], t - 4, t + 35),
                )
                seen_lines: set[str] = set()
                cleaned = []
                for c in cur.fetchall():
                    txt = " ".join(c["text"].split())
                    if not txt or txt in seen_lines:
                        continue
                    seen_lines.add(txt)
                    cleaned.append(txt)
                m["excerpt"] = " ".join(cleaned).strip() or m["match_text"]
            else:
                m["excerpt"] = ""

        entry["match_count"] = len(entry["matches"])
        results.append(entry)

    conn.close()
    return {"results": results, "count": len(results)}


@app.get("/api/videos")
def list_videos(
    page: int = Query(1, ge=1),
    limit: int = Query(24, ge=1, le=100),
    q: str = Query("", max_length=200),
):
    offset = (page - 1) * limit
    conn = get_db()
    cur = conn.cursor()

    if q.strip():
        fts_q = safe_fts_query(q)
        cur.execute(
            """
            SELECT COUNT(*) FROM videos_fts WHERE videos_fts MATCH ?
            """,
            (fts_q,),
        )
        total = cur.fetchone()[0]
        cur.execute(
            """
            SELECT f.video_id AS id, v.title, v.published_at,
                   v.thumbnail_url, v.transcript_fetched
            FROM videos_fts f
            JOIN videos v ON f.video_id = v.id
            WHERE videos_fts MATCH ?
            ORDER BY rank
            LIMIT ? OFFSET ?
            """,
            (fts_q, limit, offset),
        )
    else:
        cur.execute("SELECT COUNT(*) FROM videos")
        total = cur.fetchone()[0]
        cur.execute(
            """
            SELECT id, title, published_at, thumbnail_url, transcript_fetched
            FROM videos
            ORDER BY published_at DESC
            LIMIT ? OFFSET ?
            """,
            (limit, offset),
        )

    videos = [dict(r) for r in cur.fetchall()]
    conn.close()
    for v in videos:
        v["youtube_url"] = f"https://www.youtube.com/watch?v={v['id']}"
    return {"videos": videos, "total": total, "page": page, "limit": limit}


@app.get("/api/stats")
def api_stats():
    return get_stats()


# ── Admin Endpoints (pipeline tetikleyiciler) ─────────────────────────────────

@app.post("/api/admin/sync")
def admin_sync(background_tasks: BackgroundTasks, api_key: str = Query(...)):
    if api_key != os.getenv("ADMIN_KEY", "nonpaper-admin"):
        raise HTTPException(status_code=403, detail="Yetkisiz.")

    def run():
        videos = list_channel_videos()
        save_videos(videos)
        fetch_transcripts()

    background_tasks.add_task(run)
    return {"status": "Senkronizasyon başladı. Bu arka planda çalışacak."}


@app.post("/api/admin/fetch-videos")
def admin_fetch_videos(background_tasks: BackgroundTasks, api_key: str = Query(...)):
    if api_key != os.getenv("ADMIN_KEY", "nonpaper-admin"):
        raise HTTPException(status_code=403, detail="Yetkisiz.")

    def run():
        videos = list_channel_videos()
        save_videos(videos)

    background_tasks.add_task(run)
    return {"status": "Video listesi çekiliyor."}


@app.post("/api/admin/fetch-transcripts")
def admin_fetch_transcripts(
    background_tasks: BackgroundTasks,
    api_key: str = Query(...),
    limit: int = Query(0),
):
    if api_key != os.getenv("ADMIN_KEY", "nonpaper-admin"):
        raise HTTPException(status_code=403, detail="Yetkisiz.")

    background_tasks.add_task(fetch_transcripts, limit)
    return {"status": f"Transkript indirme başladı (limit={limit or 'tümü'})."}


# ── İddialar / Tahmin Takipçisi ────────────────────────────────────────────

def _claim_to_dict(row) -> dict:
    d = dict(row)
    if d.get("timecode") is not None and d.get("video_id"):
        d["youtube_url"] = f"https://www.youtube.com/watch?v={d['video_id']}&t={int(d['timecode'])}s"
        d["timecode_str"] = (
            f"{int(d['timecode']//3600):02d}:{int((d['timecode']%3600)//60):02d}:{int(d['timecode']%60):02d}"
            if d["timecode"] >= 3600
            else f"{int(d['timecode']//60):02d}:{int(d['timecode']%60):02d}"
        )
    elif d.get("video_id"):
        d["youtube_url"] = f"https://www.youtube.com/watch?v={d['video_id']}"
        d["timecode_str"] = ""
    else:
        d["youtube_url"] = ""
        d["timecode_str"] = ""
    return d


@app.get("/api/claims")
def list_claims(
    status: str = Query("", regex="^(|pending|realized|failed|partial)$"),
    category: str = Query("", max_length=50),
    year: str = Query("", regex="^(|\\d{4})$"),
):
    conn = get_db()
    cur = conn.cursor()

    sql = """
        SELECT c.*, v.title AS video_title, v.thumbnail_url
        FROM claims c
        LEFT JOIN videos v ON c.video_id = v.id
        WHERE 1=1
    """
    params: list = []
    if status:
        sql += " AND c.status = ?"
        params.append(status)
    if category:
        sql += " AND c.category = ?"
        params.append(category)
    if year:
        sql += " AND substr(c.claim_date, 1, 4) = ?"
        params.append(year)
    sql += " ORDER BY c.claim_date DESC, c.created_at DESC LIMIT 500"

    cur.execute(sql, params)
    items = [_claim_to_dict(r) for r in cur.fetchall()]
    conn.close()
    return {"claims": items, "count": len(items)}


@app.get("/api/claims/stats")
def claims_stats():
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT status, COUNT(*) FROM claims GROUP BY status")
    counts = {s: 0 for s in VALID_STATUSES}
    counts["total"] = 0
    for row in cur.fetchall():
        counts[row[0]] = row[1]
        counts["total"] += row[1]

    cur.execute(
        """
        SELECT category, COUNT(*) FROM claims
        WHERE category != ''
        GROUP BY category ORDER BY 2 DESC
        """
    )
    categories = [{"name": r[0], "count": r[1]} for r in cur.fetchall()]
    conn.close()
    return {"counts": counts, "categories": categories}


@app.get("/api/claims/{claim_id}")
def get_claim(claim_id: int):
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT c.*, v.title AS video_title, v.thumbnail_url
        FROM claims c LEFT JOIN videos v ON c.video_id = v.id
        WHERE c.id = ?
        """,
        (claim_id,),
    )
    row = cur.fetchone()
    conn.close()
    if not row:
        raise HTTPException(404, "İddia bulunamadı.")
    return _claim_to_dict(row)


@app.post("/api/claims/draft")
def draft_claim(req: DraftRequest):
    """AI ile bir transkript kesitinden iddia taslağı çıkartır (kullanıcı tıkladığında)."""
    api_key = os.getenv("OPENAI_API_KEY")
    if not api_key:
        raise HTTPException(500, "OPENAI_API_KEY .env'de tanımlı değil.")

    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT text FROM segments
        WHERE video_id = ? AND start_time BETWEEN ? AND ?
        ORDER BY start_time
        """,
        (req.video_id, req.timecode - 30, req.timecode + 90),
    )
    segs = [r["text"] for r in cur.fetchall()]
    cur.execute(
        "SELECT title, published_at FROM videos WHERE id = ?", (req.video_id,)
    )
    video = cur.fetchone()
    conn.close()

    if not segs:
        raise HTTPException(404, "Bu zaman dilimi için transkript yok.")

    # Tekrar eden satırları temizle
    seen, cleaned = set(), []
    for s in segs:
        s = " ".join(s.split())
        if s and s not in seen:
            seen.add(s)
            cleaned.append(s)
    context = " ".join(cleaned)[:3000]

    sys_prompt = """Kullanıcı bir YouTube konuşmasından iddia çıkarmak istiyor.
Bu kesitten somut bir öngörü/tahmin çıkar.

JSON yanıt:
{
  "claim_text": "Net, kısa, gelecek zaman. Max 100 karakter. Konuşmacının öngörüsü.",
  "category": "ekonomi|siyaset|dış|sosyal|diğer",
  "status": "pending|realized|failed|partial",
  "outcome_text": "konuşmacı 'oldu/çıktı' diyorsa kısa açıklama, yoksa boş",
  "is_clear": true|false
}

Kurallar:
- claim_text gelecek zaman ("yenecek", "olacak", "devrilecek")
- Konuşmada geçmeyen tarih/isim/yer EKLEME
- "biz/ben/dedik" yerine 3. kişi
- Net iddia yoksa is_clear: false ve claim_text'e boş ya da öneri koy
- Konuşmacı "demiştim, oldu" diyorsa status: realized
- Geleceğe ait ve henüz olmamışsa pending"""

    user_msg = f"""Video: {video['title'] if video else ''}
Yayın tarihi: {(video['published_at'] or '')[:10] if video else ''}

Konuşma kesiti:
{context}"""

    try:
        from openai import OpenAI
        client = OpenAI(api_key=api_key)
        resp = client.chat.completions.create(
            model=os.getenv("OPENAI_MODEL", "gpt-4o-mini"),
            messages=[
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_msg},
            ],
            response_format={"type": "json_object"},
            max_completion_tokens=400,
        )
        import json as _json
        result = _json.loads(resp.choices[0].message.content.strip())
    except Exception as e:
        raise HTTPException(500, f"AI hatası: {e}")

    # Video tarihini iddia tarihi olarak öner
    if video and video["published_at"]:
        result["claim_date"] = video["published_at"][:10]

    return result


def _check_admin(api_key: str):
    if api_key != os.getenv("ADMIN_KEY", "nonpaper-admin"):
        raise HTTPException(status_code=403, detail="Yetkisiz.")


@app.post("/api/claims")
def create_claim(body: ClaimCreate, api_key: str = Query(...)):
    _check_admin(api_key)
    if body.status not in VALID_STATUSES:
        raise HTTPException(400, "Geçersiz durum.")

    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        """
        INSERT INTO claims
        (claim_text, quote_text, video_id, timecode, claim_date, category,
         status, outcome_text, outcome_date)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            body.claim_text.strip(),
            body.quote_text.strip(),
            body.video_id or None,
            body.timecode,
            body.claim_date,
            body.category,
            body.status,
            body.outcome_text,
            body.outcome_date,
        ),
    )
    conn.commit()
    new_id = cur.lastrowid
    conn.close()
    return {"id": new_id, "status": "ok"}


@app.put("/api/claims/{claim_id}")
def update_claim(claim_id: int, body: ClaimUpdate, api_key: str = Query(...)):
    _check_admin(api_key)
    fields = body.dict(exclude_unset=True)
    if not fields:
        raise HTTPException(400, "Güncellenecek alan yok.")
    if "status" in fields and fields["status"] not in VALID_STATUSES:
        raise HTTPException(400, "Geçersiz durum.")

    sets = ", ".join(f"{k} = ?" for k in fields)
    sets += ", updated_at = CURRENT_TIMESTAMP"
    params = list(fields.values()) + [claim_id]

    conn = get_db()
    cur = conn.cursor()
    cur.execute(f"UPDATE claims SET {sets} WHERE id = ?", params)
    if cur.rowcount == 0:
        conn.close()
        raise HTTPException(404, "İddia bulunamadı.")
    conn.commit()
    conn.close()
    return {"status": "ok"}


@app.delete("/api/claims/{claim_id}")
def delete_claim(claim_id: int, api_key: str = Query(...)):
    _check_admin(api_key)
    conn = get_db()
    cur = conn.cursor()
    cur.execute("DELETE FROM claims WHERE id = ?", (claim_id,))
    if cur.rowcount == 0:
        conn.close()
        raise HTTPException(404, "İddia bulunamadı.")
    conn.commit()
    conn.close()
    return {"status": "ok"}


# ── Sözlük & Yol Haritası (JSON dosyaları) ─────────────────────────────────

DATA_DIR = Path("data")


def _load_json(name: str, default):
    path = DATA_DIR / name
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


@app.get("/api/glossary")
def get_glossary():
    items = _load_json("glossary.json", [])
    if not items:
        return {"items": [], "count": 0}

    # Her terim için transkriptlerde kaç kez ve kaç videoda geçtiğini bul
    conn = get_db()
    cur = conn.cursor()
    for it in items:
        term = (it.get("search_term") or it.get("term") or "").strip()
        if not term:
            it["mention_count"] = 0
            it["video_count"] = 0
            continue
        words = term.split()
        fts_q = " ".join(f'"{w}"*' for w in words)
        try:
            cur.execute(
                "SELECT COUNT(*), COUNT(DISTINCT video_id) "
                "FROM segments_fts WHERE segments_fts MATCH ?",
                (fts_q,),
            )
            row = cur.fetchone()
            it["mention_count"] = row[0] if row else 0
            it["video_count"] = row[1] if row else 0
        except Exception:
            it["mention_count"] = 0
            it["video_count"] = 0
    conn.close()
    return {"items": items, "count": len(items)}


@app.get("/api/roadmap")
def get_roadmap():
    sections = _load_json("roadmap.json", [])

    # Her section'taki video_id'leri zenginleştir (başlık + thumbnail)
    if sections:
        all_ids = [
            v["video_id"]
            for s in sections
            for v in s.get("videos", [])
            if v.get("video_id")
        ]
        if all_ids:
            conn = get_db()
            cur = conn.cursor()
            placeholders = ",".join("?" * len(all_ids))
            cur.execute(
                f"SELECT id, title, thumbnail_url FROM videos WHERE id IN ({placeholders})",
                all_ids,
            )
            video_map = {r["id"]: dict(r) for r in cur.fetchall()}
            conn.close()

            for s in sections:
                for v in s.get("videos", []):
                    info = video_map.get(v.get("video_id"))
                    if info:
                        v["title"] = info["title"]
                        v["thumbnail_url"] = info["thumbnail_url"]
                        v["youtube_url"] = f"https://www.youtube.com/watch?v={v['video_id']}"

    return {"sections": sections}


# ── Static Dosyaları ──────────────────────────────────────────────────────────

app.mount("/", StaticFiles(directory="static", html=True), name="static")

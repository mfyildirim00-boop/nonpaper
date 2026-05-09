"""
AI İddia Çıkarıcı — non paper kanalı için (OpenAI / ChatGPT).

Transkriptlerde "dedik çıktı / demiştim / öngörü" türü cümleleri arar,
ChatGPT'ye yollar, yapısal iddia verisine dönüştürüp claims tablosuna ekler.

Kullanım:
    python extract_claims_ai.py            # tüm anahtar kelimelerle ara
    python extract_claims_ai.py --dry      # API'ye yollamadan adayları göster
    python extract_claims_ai.py --limit 20 # sadece ilk 20 adayı işle (test)

Gereksinim: pip install openai
.env dosyasına: OPENAI_API_KEY=sk-...
"""
import os
import sys
import json
import time
import logging
from datetime import date
from dotenv import load_dotenv

load_dotenv()

from openai import OpenAI
from database import get_db, init_db

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger(__name__)

# Aday bulmak için aranan anahtar kelimeler — 3 grup:
HUNT_QUERIES = [
    # Geriye dönük "dedik çıktı" türü doğrulamalar
    "dedik çıkt",
    "demiştim",
    "dediğim gibi",
    "söylemiştim",
    "haklı çıkt",
    "ne dediys",
    "biz demiştik",
    "kanalımız demiş",
    "söylediğimiz gibi",
    "bildiğiniz gibi söyledik",

    # Doğrudan tahmin/öngörü ifadeleri
    "öngörüyorum",
    "öngörüyoruz",
    "tahmin ediyorum",
    "tahmin ediyoruz",
    "bekliyorum",
    "bekliyoruz",
    "olacak",
    "olacaktır",
    "kazanacak",
    "kaybedecek",
    "düşecek",
    "yıkılacak",
    "devrilec",
    "büyük ihtimalle",
    "muhtemelen",

    # Sonuç teyitleri
    "gerçekleşti",
    "çıktı",
    "oldu zaten",
]

# Aynı videoda yakın dakikalardaki adayları birleştir (saniye)
DEDUPE_WINDOW = 180

# Her aday için ne kadarlık bağlam göndereceğiz (saniye)
CONTEXT_BEFORE = 30
CONTEXT_AFTER  = 90

# Modeli .env üzerinden değiştir: OPENAI_MODEL=gpt-4o
MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")


# ─── Aday bulma ──────────────────────────────────────────────────────────────

def find_candidates() -> list[dict]:
    conn = get_db()
    cur = conn.cursor()

    seen = set()
    candidates = []

    for q in HUNT_QUERIES:
        words = q.strip().split()
        fts_q = " ".join(f'"{w}"*' for w in words)
        try:
            cur.execute(
                """
                SELECT
                    f.video_id,
                    CAST(f.start_time AS REAL) AS start_time,
                    f.text,
                    v.title
                FROM segments_fts f
                JOIN videos v ON f.video_id = v.id
                WHERE segments_fts MATCH ?
                ORDER BY rank
                LIMIT 200
                """,
                (fts_q,),
            )
            rows = cur.fetchall()
        except Exception as e:
            log.warning(f"FTS hatası {q!r}: {e}")
            continue

        for r in rows:
            bucket = (r["video_id"], int(r["start_time"]) // DEDUPE_WINDOW)
            if bucket in seen:
                continue
            seen.add(bucket)
            candidates.append(dict(r))

        log.info(f"  '{q}' → şu ana kadar toplam {len(candidates)} aday")

    conn.close()
    return candidates


def get_context(video_id: str, start_time: float) -> str:
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT text FROM segments
        WHERE video_id = ?
          AND start_time BETWEEN ? AND ?
        ORDER BY start_time
        """,
        (video_id, start_time - CONTEXT_BEFORE, start_time + CONTEXT_AFTER),
    )
    seen = set()
    cleaned = []
    for r in cur.fetchall():
        txt = " ".join(r["text"].split())
        if txt and txt not in seen:
            seen.add(txt)
            cleaned.append(txt)
    conn.close()
    return " ".join(cleaned)


# ─── AI çağrısı ──────────────────────────────────────────────────────────────

SYSTEM_PROMPT = """Görev: Bir non paper YouTube kanalı transkript kesiti veriliyor. Konuşmacı bir TAHMİN yapıyor mu?

TAHMİN = Konuşmacının kendi ağzından bir öngörü. İki şekilde olur:
  (a) GELECEĞE BAKAN: "X olacak" / "X kazanacak" / "X düşecek"
  (b) GEÇMİŞE DOĞRULAYAN: "X olacak demiştim, oldu" / "biz dedik X, çıktı"

ÖRNEKLER (kaydet):
- "Magyar Orban'ı yenecek" (gelecek) → claim_text: "Magyar, Orban'ı yenecek", status: pending
- "Magyar Orban'ı yener demiştim, yendi" (geçmişe doğrulayan) → claim_text: "Magyar, Orban'ı yenecek", status: realized
- "Esad devrilir dedik, devrildi" → claim_text: "Esad rejimi devrilecek", status: realized
- "Önümüzdeki seçimde AKP kaybeder" → claim_text: "AKP, önümüzdeki seçimde kaybedecek", status: pending

ATLAR (is_claim: false):
- Konuşmacı sadece tarih anlatıyor ve "demiştim" demiyor (örn. 1978 Begin-Sedat anlaşması)
- Konuşmacı yorum/eleştiri yapıyor (örn. "ACM cahildir")
- Genel kanaat (örn. "Türkiye iyi olur")
- Çok kısa, belirsiz veya bozuk metin
- "Demiştim/dedik" diyor ama TAM OLARAK NE'yi öngördüğü belli değil

KRİTİK KURALLAR:
1. claim_text **gelecek zaman** ile yaz: "yenecek", "olacak", "devrilecek"
2. Konuşmada **GEÇMEYEN** tarih, yer, kişi adı **EKLEME** (hayal gücü yasak)
3. claim_text 100 karakteri geçmesin, somut özne + yüklem
4. "biz", "ben", "dedik" gibi 1. tekil/çoğul ifade KULLANMA — 3. kişi ile yaz
5. Tek emin değilsen confidence düşük ver, is_claim=false dön

YANIT FORMATI (sadece JSON, markdown YOK):
{
  "is_claim": true|false,
  "claim_text": "...",
  "category": "ekonomi|siyaset|dış|sosyal|diğer",
  "status": "pending|realized|failed|partial",
  "outcome_text": "konuşmacı 'oldu/çıktı' diyorsa 1 cümle açıklama, yoksa boş",
  "confidence": 1-5
}

confidence < 3 ise is_claim: false dön."""


def extract_with_ai(client: OpenAI, candidate: dict, context: str) -> dict | None:
    # Video tarihi — bunu AI'ya verirsek tarihsel anlatımları ayırt edebilir
    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT published_at FROM videos WHERE id = ?", (candidate["video_id"],))
    row = cur.fetchone()
    video_date = (row["published_at"] or "")[:10] if row else ""
    conn.close()

    user_msg = f"""Video başlığı: {candidate['title']}
Video yayın tarihi: {video_date or 'bilinmiyor'}

Konuşma kesiti:
{context}"""

    try:
        resp = client.chat.completions.create(
            model=MODEL,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_msg},
            ],
            response_format={"type": "json_object"},
            max_completion_tokens=400,
        )
        text = resp.choices[0].message.content.strip()
        return json.loads(text)
    except json.JSONDecodeError as e:
        log.warning(f"JSON parse hatası: {e}")
        return None
    except Exception as e:
        log.error(f"AI çağrı hatası: {e}")
        return None


def is_duplicate(candidate: dict, claim_text: str = "") -> bool:
    conn = get_db()
    cur = conn.cursor()
    # Aynı timecode penceresinde mi?
    cur.execute(
        """
        SELECT 1 FROM claims
        WHERE video_id = ? AND ABS(timecode - ?) < ?
        LIMIT 1
        """,
        (candidate["video_id"], candidate["start_time"], DEDUPE_WINDOW),
    )
    if cur.fetchone():
        conn.close()
        return True

    # Aynı video, çok benzer iddia metni mi? (ilk 40 karakter eşleşmesi)
    if claim_text:
        prefix = claim_text[:40].lower()
        cur.execute(
            """
            SELECT 1 FROM claims
            WHERE video_id = ? AND lower(substr(claim_text, 1, 40)) = ?
            LIMIT 1
            """,
            (candidate["video_id"], prefix),
        )
        if cur.fetchone():
            conn.close()
            return True
    conn.close()
    return False


def auto_verify(client: OpenAI, claim_id: int, claim_text: str, claim_date: str, category: str):
    """Yeni eklenen iddiayı hemen AI ile doğrulamayı dene."""
    today = date.today().strftime("%Y-%m-%d")
    sys_prompt = """Bugün: """ + today + """

Aşağıdaki iddia bugüne göre gerçekleşmiş mi? Genel kamuoyu bilgini KULLAN.

YANIT SADECE JSON:
{"verdict":"realized|failed|partial|pending|unknown","outcome_text":"Tam olarak ne oldu, ne zaman, açıkça anlat. 2-3 cümle.","outcome_date":"YYYY-MM-DD veya boş","confidence":1-5}

KURALLAR:
- realized: iddia tarihinden SONRA gerçekleşti (ör. Esad'ın devrilmesi 2024-12, iddia 2024-09 → realized)
- failed: süresi doldu ve gerçekleşmedi
- partial: kısmen gerçekleşti
- pending: süresi belirli ve henüz dolmadı
- unknown: SADECE bilgin gerçekten yoksa

⚠️ ÖNEMLİ: Eğer "iddia"daki olay iddia tarihinden ÖNCE olmuşsa, bu bir öngörü değil tarih anlatımıdır. Bu durumda unknown dön ve outcome_text'te "tarihsel olay, öngörü değil" yaz.

Örnek: İddia "Begin Sedat'la anlaşma yapacak" + iddia tarihi 2024 → 1978'de oldu, iddia tarihinden ÖNCE → unknown

ÖRNEKLER:
- "Esad rejimi devrilecek" + 2024 → realized (8 Aralık 2024'te HTŞ liderliğinde devrildi)
- "Magyar Orban'ı yenecek" → BUGÜNE göre — eğer geleceğe ait bir Macaristan seçimiyse pending; geçmişteyse mevcut bilgine bak
- "2023'te Erdoğan kazanacak" → realized (28 Mayıs 2023, %52 ile)
- "Trump 2024'te kazanacak" → realized
- "AKP 2024'te belediyeleri kaybedecek" → realized (CHP birinci parti)
- "İsrail'in Filistin'e harekatı yıllarca sürecek" → 2023 Ekim'de başladı, hala sürüyor → realized
- "Türkiye 2030'da süper güç olur" → pending

Bilmediğin yıldızsız bir Macar siyasetçi gibi konularda unknown dön."""
    user_msg = f"İddia: {claim_text}\nİddia tarihi: {claim_date or 'bilinmiyor'}\nKategori: {category}"

    try:
        resp = client.chat.completions.create(
            model=MODEL,
            messages=[
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_msg},
            ],
            response_format={"type": "json_object"},
            max_completion_tokens=300,
        )
        v = json.loads(resp.choices[0].message.content.strip())
    except Exception as e:
        print(f"    (verify hatası: {e})")
        return None

    verdict = v.get("verdict", "unknown")
    if verdict in ("pending", "unknown") or v.get("confidence", 0) < 2:
        return None

    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        """
        UPDATE claims SET status=?, outcome_text=?, outcome_date=?, updated_at=CURRENT_TIMESTAMP
        WHERE id=?
        """,
        (verdict, v.get("outcome_text", "")[:500], v.get("outcome_date", ""), claim_id),
    )
    conn.commit()
    conn.close()
    return verdict


def save_claim(candidate: dict, claim_data: dict):
    """Başarılıysa yeni claim id'sini, başarısızsa None döner."""
    if not claim_data or not claim_data.get("is_claim"):
        return None
    if claim_data.get("confidence", 0) < 3:
        return None  # Düşük güveni eler ama orta-yüksek tümü geçer
    if is_duplicate(candidate, claim_data.get("claim_text", "")):
        return None

    conn = get_db()
    cur = conn.cursor()
    cur.execute("SELECT published_at FROM videos WHERE id = ?", (candidate["video_id"],))
    row = cur.fetchone()
    claim_date = (row["published_at"] or "")[:10] if row else ""

    category = claim_data.get("category", "diğer")
    claim_text = (claim_data.get("claim_text") or "")[:300]
    cur.execute(
        """
        INSERT INTO claims
        (claim_text, video_id, timecode, claim_date, category,
         status, outcome_text, outcome_date)
        VALUES (?, ?, ?, ?, ?, ?, ?, '')
        """,
        (
            claim_text,
            candidate["video_id"],
            candidate["start_time"],
            claim_date,
            f"ai-taslak-{category}",
            claim_data.get("status", "pending"),
            claim_data.get("outcome_text", ""),
        ),
    )
    new_id = cur.lastrowid
    conn.commit()
    conn.close()
    return new_id


# ─── Main ────────────────────────────────────────────────────────────────────

def main():
    init_db()

    dry = "--dry" in sys.argv
    limit = 0
    if "--limit" in sys.argv:
        idx = sys.argv.index("--limit")
        try:
            limit = int(sys.argv[idx + 1])
        except (IndexError, ValueError):
            print("HATA: --limit sayı bekliyor")
            return

    api_key = os.getenv("OPENAI_API_KEY")
    if not dry and not api_key:
        print("HATA: .env dosyasına OPENAI_API_KEY ekle.")
        print("API anahtarı için: https://platform.openai.com/api-keys")
        return

    log.info("Aday segmentler aranıyor...")
    candidates = find_candidates()
    if limit:
        candidates = candidates[:limit]
    log.info(f"\n→ {len(candidates)} aday işlenecek.\n")

    if dry:
        for c in candidates[:30]:
            print(f"[{c['video_id']} @ {int(c['start_time'])}s] {c['title'][:50]}")
            print(f"    ...{c['text'][:140]}...\n")
        print(f"\n(--dry modu: API çağrısı yapılmadı)")
        return

    client = OpenAI(api_key=api_key)
    saved = 0
    skipped = 0
    rejected = 0

    for i, c in enumerate(candidates, 1):
        title = c["title"][:55]
        ctx = get_context(c["video_id"], c["start_time"])
        if not ctx.strip():
            print(f"[{i}/{len(candidates)}] - {title} — context yok")
            skipped += 1
            continue

        result = extract_with_ai(client, c, ctx)
        if result is None:
            print(f"[{i}/{len(candidates)}] ! {title}")
            continue

        if not result.get("is_claim"):
            rejected += 1
            print(f"[{i}/{len(candidates)}] · {title} — iddia değil")
            continue

        new_id = save_claim(c, result)
        if new_id:
            saved += 1
            print(f"[{i}/{len(candidates)}] ✓ {title}")
            print(f"    → {result.get('claim_text', '')[:100]}")

            # Hemen doğrulamayı dene
            conn = get_db()
            cur = conn.cursor()
            cur.execute("SELECT claim_date, category FROM claims WHERE id=?", (new_id,))
            row = cur.fetchone()
            conn.close()

            verdict = auto_verify(
                client, new_id,
                result.get("claim_text", ""),
                row["claim_date"] if row else "",
                row["category"] if row else "",
            )
            if verdict:
                sym = {"realized": "✓ gerçekleşti", "failed": "✗ yanlış", "partial": "◐ kısmen"}.get(verdict, verdict)
                print(f"    ⮕ Doğrulandı: {sym}")
        else:
            skipped += 1
            print(f"[{i}/{len(candidates)}] - {title} — duplicate/düşük güven")

        time.sleep(0.2)

    print(f"\n=== Özet ===")
    print(f"  Adaylar:    {len(candidates)}")
    print(f"  Eklenen:    {saved}")
    print(f"  Atlanan:    {skipped}")
    print(f"  Reddedilen: {rejected}")


if __name__ == "__main__":
    main()

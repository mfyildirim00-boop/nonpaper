"""
Bekleyen iddiaları AI ile değerlendirip gerçekleşip gerçekleşmediğini günceller.

Çalıştırma:
    python verify_claims_ai.py            # tüm bekleyen iddialara bak
    python verify_claims_ai.py --limit 5  # sadece ilk 5
    python verify_claims_ai.py --dry      # API çağrısı yapmadan adayları göster

İddia tarihinden BUGÜNE kadar geçen sürede gerçekleşmiş mi diye AI bilgisini kullanır.
AI emin değilse "pending" bırakır.
"""
import os
import sys
import json
import time
from datetime import datetime, date
from dotenv import load_dotenv

load_dotenv()

from openai import OpenAI
from database import get_db, init_db

MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
TODAY = date.today().strftime("%Y-%m-%d")


VERIFIER_PROMPT = f"""Sen bir olay doğrulama uzmanısın.
BUGÜNÜN TARİHİ: {TODAY}

Sana bir iddia ve yapıldığı tarih verilecek.
Görevin: Bu iddia gerçekleşmiş mi yoksa hâlâ beklemekte mi karar ver.

YANIT SADECE bu JSON formatında:
{{
  "verdict": "realized|failed|partial|pending|unknown",
  "outcome_text": "1-2 cümlelik açıklama: ne oldu, ne zaman, kısa.",
  "outcome_date": "YYYY-MM-DD veya boş",
  "confidence": 1-5
}}

Verdict kuralları:
- realized = iddia tarihinden SONRA kesinlikle gerçekleşti
- failed   = iddia tarihinden sonra süresi doldu ve gerçekleşmedi
- partial  = kısmen gerçekleşti
- pending  = süresi henüz dolmadı
- unknown  = bilgin yetersiz VEYA olay iddia tarihinden ÖNCE olmuş (tarih anlatımı, gerçek iddia değil)

⚠️ Eğer "iddia"daki olay iddia tarihinden ÖNCE olmuşsa (ör. Begin-Sedat 1978 anlaşması, CHP 1950 seçimi gibi tarihsel olay), bu bir öngörü değildir. unknown dön.

ÇOK ÖNEMLİ:
- Confidence 4'ten düşükse mutlaka "unknown" dön. Tahmin yürütme.
- Sadece kamuoyunda bilinen, doğrulanmış olaylarda "realized/failed" de.
- Genel/belirsiz iddialarda ("Türkiye iyi olacak" gibi) "unknown" dön.

ÖRNEKLER:
- "Esad devrilecek" + 2024-09-08 → BUGÜN 2026 → realized (Aralık 2024'te devrildi), confidence: 5
- "2023 seçimlerinde Erdoğan kazanacak" + 2023-04 → realized (Mayıs 2023, 2. tur), confidence: 5
- "Türkiye 2030'da süper güç olacak" + 2024 → pending (süre dolmadı)
- "PKK 3 günde silah bırakacak" + 2024-12 → failed (1 yıl geçti)
- "Macaristan'da Magyar, Orban'ı yenecek" + 2024 → BUGÜN için hâlâ belirsiz → unknown
- "Bir kişi Allah'a inanır" → unknown (test edilemez)
"""


def list_pending() -> list[dict]:
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        """
        SELECT id, claim_text, claim_date, category
        FROM claims
        WHERE status = 'pending'
        ORDER BY claim_date ASC
        """
    )
    items = [dict(r) for r in cur.fetchall()]
    conn.close()
    return items


def verify(client: OpenAI, claim: dict) -> dict | None:
    user_msg = f"""İddia: {claim['claim_text']}
İddia tarihi: {claim['claim_date'] or 'bilinmiyor'}
Kategori: {claim['category']}"""

    try:
        resp = client.chat.completions.create(
            model=MODEL,
            messages=[
                {"role": "system", "content": VERIFIER_PROMPT},
                {"role": "user", "content": user_msg},
            ],
            response_format={"type": "json_object"},
            max_completion_tokens=300,
        )
        return json.loads(resp.choices[0].message.content.strip())
    except Exception as e:
        print(f"  ! AI hatası: {e}")
        return None


def update_claim(claim_id: int, verdict: dict):
    conn = get_db()
    cur = conn.cursor()
    cur.execute(
        """
        UPDATE claims SET
            status = ?,
            outcome_text = ?,
            outcome_date = ?,
            updated_at = CURRENT_TIMESTAMP
        WHERE id = ?
        """,
        (
            verdict["verdict"],
            verdict.get("outcome_text", "")[:1000],
            verdict.get("outcome_date", ""),
            claim_id,
        ),
    )
    conn.commit()
    conn.close()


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
        return

    pending = list_pending()
    if limit:
        pending = pending[:limit]

    print(f"BUGÜN: {TODAY}")
    print(f"{len(pending)} bekleyen iddia kontrol edilecek.\n")

    if dry:
        for c in pending[:30]:
            print(f"[{c['claim_date'] or '?'}] {c['claim_text'][:80]}")
        return

    client = OpenAI(api_key=api_key)
    realized = failed = partial = unknown_kept = 0

    for i, c in enumerate(pending, 1):
        v = verify(client, c)
        if not v:
            continue

        verdict = v.get("verdict", "unknown")
        confidence = v.get("confidence", 0)

        if confidence < 3 or verdict in ("pending", "unknown"):
            print(f"[{i}/{len(pending)}] · {c['claim_text'][:60]} → bekliyor ({verdict})")
            unknown_kept += 1
            time.sleep(0.2)
            continue

        update_claim(c["id"], v)
        sym = {"realized": "✓", "failed": "✗", "partial": "◐"}.get(verdict, "?")
        if verdict == "realized":   realized += 1
        elif verdict == "failed":   failed += 1
        elif verdict == "partial":  partial += 1

        print(f"[{i}/{len(pending)}] {sym} {c['claim_text'][:60]}")
        print(f"    → {v.get('outcome_text', '')[:90]}")
        time.sleep(0.2)

    print(f"\n=== Özet ===")
    print(f"  ✓ Gerçekleşen:  {realized}")
    print(f"  ✗ Yanlış:       {failed}")
    print(f"  ◐ Kısmen:       {partial}")
    print(f"  · Bekleyen:     {unknown_kept}")


if __name__ == "__main__":
    main()

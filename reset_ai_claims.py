"""AI taslak iddialarını siler."""
from database import get_db

conn = get_db()
cur = conn.cursor()
cur.execute("DELETE FROM claims WHERE category LIKE 'ai-taslak-%'")
deleted = cur.rowcount
conn.commit()
conn.close()
print(f"{deleted} AI taslak iddia silindi.")

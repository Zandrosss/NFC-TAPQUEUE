import app
from datetime import datetime, UTC

conn = app.get_db()
business_id = conn.execute("SELECT id FROM businesses WHERE slug = ?", ("demo-business",)).fetchone()["id"]
cursor = conn.execute(
    "INSERT INTO queue (business_id, name, phone, joined_at, status) VALUES (?, ?, ?, ?, ?)",
    (business_id, "Live Test", "+15551234567", datetime.now(UTC).isoformat(), "waiting"),
)
conn.commit()
customer_id = cursor.lastrowid
conn.close()

client = app.app.test_client()
response = client.get(f"/status/{customer_id}")
print("STATUS", response.status_code)
print(response.get_data(as_text=True)[:500])

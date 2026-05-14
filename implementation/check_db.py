import sqlite3
import pathlib

DB = pathlib.Path(__file__).with_name("lab.db")
print("DB path:", DB)
print("Exists:", DB.exists())
if not DB.exists():
    raise SystemExit(0)

conn = sqlite3.connect(DB)
cur = conn.cursor()
cur.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")
print("Tables:", [r[0] for r in cur.fetchall()])
try:
    cur.execute('SELECT count(*) FROM students')
    print('Students count:', cur.fetchone()[0])
except Exception as e:
    print('Students check failed:', e)

conn.close()

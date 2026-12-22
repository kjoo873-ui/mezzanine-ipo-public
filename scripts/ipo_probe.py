"""임시: 새 공모주 수집을 받아 둔 원문으로 실제로 돌리고 결과를 로그로 내보낸다."""
import base64, json, lzma, os, sys
sys.path.insert(0, os.path.dirname(__file__))
import collect_dart as c, dart_document as doc, collect_ipo as ipo
real = doc.requests.get
import time, threading
T0 = time.time()
class Saved:
    ok = True
    def __init__(self, b): self.content = b
def get(url, **k):
    p = f"probe/docs/{(k.get('params') or {}).get('rcept_no')}.zip"
    if url == doc.URL and os.path.exists(p): return Saved(open(p, "rb").read())
    t = time.time()
    try: return real(url, **k)
    finally: print("받기", os.path.basename(p) if url == doc.URL else url.split("/")[-1], round(time.time() - t, 1), "초, 누적", round(time.time() - T0), flush=True)
doc.requests.get = get
rows = json.load(open("probe/list.json", encoding="utf-8"))
live = c.listing
c.listing = lambda a, b, ty, m: [r for r in rows if m(r)]
try: print("결과", ipo.main())
except BaseException as e: print("오류", type(e).__name__, str(e)[:80])
import collect_krx as k
try: k.run()
except BaseException as e: print("krx", type(e).__name__)
out = {}
for n in ("site/data/ipo", "site/data/ipo_history", "site/data/ipo_firstday", "site/data/prices", "state/ipo_filings"):
    if os.path.exists(n + ".json"): out[n] = json.load(open(n + ".json", encoding="utf-8"))
b = base64.b64encode(lzma.compress(json.dumps(out, ensure_ascii=False).encode())).decode()
for i in range(0, len(b), 8000): print("@@" + b[i:i + 8000])

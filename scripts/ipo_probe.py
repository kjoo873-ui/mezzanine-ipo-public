"""임시: 받아 둔 공시 원문에서 공모주 관련 표·문단만 추려 로그로 내보낸다."""
import base64, glob, io, json, lzma, os, re, sys, zipfile
from bs4 import BeautifulSoup
sys.path.insert(0, os.path.dirname(__file__))
import dart_document as d
KEY = re.compile(r"수요예측|희망공모|공모희망|청약기일|청약일|경쟁률|의무보유|확약|상장예정|매매개시|상장일|상장\(예정\)|배정비율|기업인수목적|모집총액")
out = {"docs": {}}
for n in ("list", "estk", "company"): out[n] = json.load(open(f"probe/{n}.json", encoding="utf-8"))
for p in sorted(glob.glob("probe/docs/*.zip")):
    no = os.path.basename(p)[:-4]; raw = open(p, "rb").read()
    if raw[:2] != b"PK": out["docs"][no] = ["ERR " + raw[:200].decode("utf-8", "ignore")]; continue
    z = zipfile.ZipFile(io.BytesIO(raw)); text = ""
    for n in sorted(z.namelist()):
        b = z.read(n)
        for e in ("utf-8", "cp949"):
            try: text += b.decode(e); break
            except UnicodeDecodeError: pass
    s = BeautifulSoup(text, "lxml" if False else "html.parser"); bl = []
    for t in s.find_all(["table", "p", "title"]):
        if t.name != "table" and t.find_parent("table"): continue
        if t.name == "table" and t.find_parent("table"): continue
        x = "\n".join(" | ".join(r) for r in d.rows_of(t)) if t.name == "table" else d.clean(t.get_text(" "))
        if KEY.search(x): bl.append(("T " if t.name == "table" else "P ") + x[:3500])
        if len(bl) >= 90: break
    out["docs"][no] = bl; print(no, len(text), len(bl))
b = base64.b85encode(lzma.compress(json.dumps(out, ensure_ascii=False).encode())).decode()
b = base64.b64encode(lzma.compress(json.dumps(out, ensure_ascii=False).encode())).decode()
for i in range(0, len(b), 8000): print("@@" + b[i:i + 8000])
print("END", len(b))

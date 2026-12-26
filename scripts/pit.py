"""Point-in-time 기록: '그때 알 수 있었던 값'을 처음 본 시각과 함께 남긴다.

나중에 "확약률이 높았던 종목의 상장일 성과" 같은 검증을 할 때, 이후에 바뀐 최종값을 섞지 않으려는 장치다.
- state/pit/<source>-<YYYY>.jsonl 에 한 줄씩 추가만 한다 (지우거나 고치지 않음).
- 같은 key의 값이 직전 기록과 같으면 다시 쓰지 않는다. 그래서 각 줄의 seen_at = 그 값이 처음 확인된 시각.
- source 예: deal(거래 조건), investors(거래별 인수자 배정), ipo_forecast, ipo_sub, ipo_listing, price(이벤트 전후 종가)
"""
import glob, json, os, datetime as dt

ROOT = os.path.join(os.path.dirname(__file__), "..", "state", "pit")
KST = dt.timezone(dt.timedelta(hours=9))
_cache = {}


def _now():
    return dt.datetime.now(KST).isoformat(timespec="seconds")


def _load(source):
    if source not in _cache:
        rows = {}
        for p in sorted(glob.glob(os.path.join(ROOT, f"{source}-*.jsonl"))):
            with open(p, encoding="utf-8") as f:
                for line in f:
                    if line.strip():
                        r = json.loads(line)
                        rows.setdefault(r["key"], []).append(r)
        _cache[source] = rows
    return _cache[source]


def history(source, key):
    return _load(source).get(key, [])


def first_seen(source, key):
    h = history(source, key)
    return h[0]["seen_at"] if h else None


def record(source, key, values, seen_at=None):
    """값이 바뀌었을 때만 한 줄 추가. 추가했으면 True."""
    h = _load(source).setdefault(key, [])
    if h and h[-1]["values"] == values:
        return False
    r = dict(key=key, seen_at=seen_at or _now(), values=values)
    h.append(r)
    os.makedirs(ROOT, exist_ok=True)
    with open(os.path.join(ROOT, f"{source}-{r['seen_at'][:4]}.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")
    return True


def reset_cache():
    _cache.clear()

"""수집 상태 기록: site/data/status.json 에 소스별 마지막 시도·마지막 정상 수집 시각을 남긴다.
화면은 이 값을 보고 '오늘 공시 없음'과 '오늘 수집 실패'를 구분해 보여 준다."""
import json, os, re, datetime as dt

PATH = os.path.join(os.path.dirname(__file__), "..", "site", "data", "status.json")
KST = dt.timezone(dt.timedelta(hours=9))


def safe_message(ok, message):
    # Only publish predictable summaries. URLs and exception text can contain secrets.
    if not ok:
        return "수집 실패"
    if re.fullmatch(r"(?:확인된 종목 [0-9]+|[0-9]{4}-[0-9]{2}-[0-9]{2} 종가 [0-9]+종목)", str(message)):
        return message
    return ""


def mark(source, ok, message=""):
    try:
        with open(PATH, encoding="utf-8") as f:
            s = json.load(f)
    except (OSError, ValueError):
        s = {}
    for entry in s.values():
        entry["message"] = safe_message(entry.get("ok"), entry.get("message"))
    now = dt.datetime.now(KST).isoformat(timespec="seconds")
    e = s.get(source, {})
    e.update(last_attempt=now, ok=ok, message=safe_message(ok, message))
    if ok:
        e["last_success"] = now
    s[source] = e
    with open(PATH, "w", encoding="utf-8") as f:
        json.dump(s, f, ensure_ascii=False, indent=1)

"""Build a separate source tree with no git history, raw evidence, or private state."""
import json
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def export(dest):
    if dest.exists() or ROOT in dest.parents:
        raise SystemExit("저장소 밖의 새 폴더를 지정하세요.")
    subprocess.run(['node', 'scripts/build-site.mjs'], cwd=ROOT, check=True)
    dest.mkdir()
    shutil.copytree(ROOT / 'dist', dest / 'site')
    from stage_data import public_ipo_history
    history = ROOT / 'site/data/ipo_history.json'
    if history.exists():
        clean = public_ipo_history(json.loads(history.read_text()))
        (dest / 'site/data/ipo_history.json').write_text(json.dumps(clean, ensure_ascii=False, sort_keys=True, indent=1))
    for path in subprocess.check_output(['git','ls-files','-z'],cwd=ROOT).decode().split('\0'):
        if not path:
            continue
        p = Path(path)
        if (path in ('requirements.txt','wrangler.jsonc') or
            (p.parent in (Path('scripts'),Path('tests')) and p.suffix in ('.py','.mjs')) or
            path in ('.github/workflows/collect.yml','.github/workflows/backfill.yml')):
            (dest / p.parent).mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / p, dest / p)
    (dest / 'PUBLIC_ONLY').write_text('기관 표시명만 저장하는 공개본입니다.\n')
    (dest / '.gitignore').write_text('__pycache__/\n.env*\n.dev.vars*\n/dist/\n/.wrangler/\n/state/*\n!/state/telegram_sent.json\n/site/data/evidence/\n')
    (dest / 'README.md').write_text("""# 딜스코프 공개본

개인 분류, 미분류 인수자, 원문 표, 원본 수집 이력을 제외한 별도 사본입니다.
기존 저장소를 공개하거나 기존 Git 이력을 병합하지 마세요.

- Node 22와 Python 3.12에서 실행합니다. 필요한 패키지는 requirements.txt에 있습니다.
- GitHub Actions Secrets에 DART_API_KEY를 등록합니다. KRX_API_KEY는 선택 사항입니다.
- 알림은 TELEGRAM_BOT_TOKEN과 TELEGRAM_CHAT_ID를 등록할 때만 전송합니다.
- 새 저장소에서 자동 수집이 정상 작동하는지 확인한 뒤 기존 예약 작업을 중지하세요.
- 원문 명의가 필요한 기관명 전용 재수집은 비공개본에서만 사용할 수 있습니다.
- 공개본은 처음부터 개인 배정 및 원문 분석 이력이 빠져 있어 정정 전후 분석에 한계가 있습니다.
- 원문을 재조회하려면 과거 데이터 백필의 refresh와 docs=1을 사용합니다.
- 배포 시 node scripts/build-site.mjs로 만든 dist만 사용합니다. 로컬 수집 직후 원본 폴더를 직접 올리지 마세요.
- 기존 Cloudflare Workers 연결은 자동 이전되지 않습니다.
""")
    rows = json.loads((dest/'site/data/investors.json').read_text())['rows']
    if any(v.get('type') in ('개인','기타') or v['name'] != v['institution'] for v in rows):
        raise SystemExit("공개본 검증 실패")


if __name__ == '__main__':
    export(Path(sys.argv[1]).resolve())

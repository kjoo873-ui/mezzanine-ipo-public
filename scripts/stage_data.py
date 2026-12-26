"""Prepare collector commits. Only an explicitly private original may store raw rows."""
import json
import os
from pathlib import Path
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]
DATASETS = ('deals', 'investors', 'monthly', 'status', 'ipo', 'ipo_firstday',
            'issues', 'lockups', 'news', 'prices')


def public_ipo_history(history):
    """Keep the public IPO series needed for monthly totals and lockups."""
    fields = ('date', 'name', 'spac', 'band_low', 'band_high', 'final_price',
              'amount_mil', 'inst_ratio', 'lockup_pct', 'offer', 'price', 'open',
              'vs_offer_pct', 'open_vs_offer_pct', 'first_close', 'seen_at')
    result = {}
    for group in ('forecasts', 'listings'):
        result[group] = {}
        for row in history.get(group, {}).values():
            if not isinstance(row.get('name'), str) or not row['name']:
                raise ValueError('IPO 종목명 누락')
            result[group][row['name']] = {k: row[k] for k in fields if k in row}
    return result


def stage():
    private = (os.getenv('REPO_VISIBILITY') == 'private'
               and os.getenv('GITHUB_REPOSITORY') == 'kjoo873-ui/mezzanine-ipo-site'
               and not Path('PUBLIC_ONLY').exists())
    subprocess.run(['node', 'scripts/build-site.mjs'], check=True)
    if private:
        paths = ['site/data', 'state']
    else:
        if not Path('PUBLIC_ONLY').is_file():
            raise SystemExit('공개 전용 저장소 설정이 없습니다. 원본 저장을 중단합니다.')
        paths = []
        for key in DATASETS:
            dest = Path('site/data') / (key + '.json')
            shutil.copyfile(Path('dist/data') / dest.name, dest)
            paths.append(str(dest))
        history = Path('site/data/ipo_history.json')
        if history.exists():
            clean = public_ipo_history(json.loads(history.read_text()))
            history.write_text(json.dumps(clean, ensure_ascii=False, sort_keys=True, indent=1))
            paths.append(str(history))
        # Parsed values of public IPO filings, so each document is read only once.
        if Path('state/ipo_filings.json').is_file():
            paths.append('state/ipo_filings.json')
        # Telegram deduplication keys contain event dates, issuer names and filing IDs.
        if Path('state/telegram_sent.json').is_file():
            paths.append('state/telegram_sent.json')
    subprocess.run(['git', 'add', '--', *paths], check=True)
    if not private:
        staged = subprocess.check_output(['git', 'diff', '--cached', '--name-only', '-z'])
        if set(staged.decode().split('\0')) - set(paths) - {''}:
            raise SystemExit('공개 허용 목록 외 파일 발견')


if __name__ == '__main__':
    os.chdir(ROOT)
    stage()

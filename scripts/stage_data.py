"""Prepare collector commits. Only an explicitly private original may store raw rows."""
import os
from pathlib import Path
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]
DATASETS = ('deals', 'investors', 'monthly', 'status', 'ipo', 'ipo_firstday',
            'issues', 'lockups', 'news', 'prices')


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

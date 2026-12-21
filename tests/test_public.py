import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import collect_dart
import dart_document
import status


class PublicData(unittest.TestCase):
    def test_public_ipo_history(self):
        from stage_data import public_ipo_history
        from collect_ipo import accumulate
        old = {'listings': {'A': {'name': 'A', 'offer': 1000, 'raw': 'private'}}}
        merged = accumulate(old, {'listings': [{'name': 'B', 'offer': 2000}]})
        cleaned = public_ipo_history(merged)
        self.assertEqual(cleaned['listings']['A'], {'name': 'A', 'offer': 1000})
        self.assertEqual(cleaned['listings']['B']['offer'], 2000)
        self.assertEqual(public_ipo_history(cleaned), cleaned)

    def test_http_errors_do_not_include_url(self):
        response = requests.Response()
        response.status_code = 500
        response.url = 'https://example.invalid/api?crtfc_key=TEST_MARKER'
        with patch.object(requests, 'get', return_value=response), patch('time.sleep'):
            for call in [lambda: collect_dart.get('list'), lambda: dart_document.fetch_text('TEST_MARKER','123')]:
                with self.assertRaises(RuntimeError) as result:
                    call()
                self.assertNotIn('TEST_MARKER', str(result.exception))

    def test_status_cleans_existing_and_new_errors(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'status.json'
            path.write_text('{"dart":{"ok":false,"message":"TEST_MARKER"}}')
            with patch.object(status, 'PATH', path):
                status.mark('krx', False, 'https://example.invalid/TEST_MARKER')
            self.assertNotIn('TEST_MARKER', path.read_text())

    def test_export_omits_raw_data_and_legacy_errors(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            data = base / 'site/data'
            data.mkdir(parents=True)
            (base / 'site/fonts').mkdir()
            (base / 'scripts').mkdir()
            shutil.copy(ROOT / 'scripts/build-site.mjs', base / 'scripts')
            for file in ['index.html','dashboard.css','deal-popup.js','fonts/PretendardVariable.woff2','fonts/LICENSE.txt']:
                (base / 'site' / file).touch()
            def save(key, obj):
                (data / (key + '.json')).write_text(json.dumps(obj, ensure_ascii=False))
            for key in ['ipo','ipo_firstday','issues','lockups','news','prices']:
                save(key, {})
            save('monthly', {'official':{'briefs':{'paid':{'2026-01':{
                'participants':{'top':[]},'events':[{'kind':'인수자 교체','text':'TEST_MARKER'}]}}}}})
            save('status', {'dart':{'ok':False,'message':'TEST_MARKER','last_success':'TEST_MARKER'}})
            save('investors', {'rows':[
                {'type':'개인','name':'TEST_MARKER','institution':'TEST_MARKER'},
                {'type':'기타','name':'TEST_MARKER','institution':'TEST_MARKER'},
                {'type':'운용사','name':'TEST_MARKER','institution':'가자산운용','amount':123}]})
            save('deals', {'deals':[{'investors_first':['TEST_MARKER'],'investors':['TEST_MARKER'],
                'filings':[{'investor_changes':[{'name':'TEST_MARKER2'}]}]}]})
            subprocess.run(['node','scripts/build-site.mjs'],cwd=base,check=True)
            out = base / 'dist/data'
            for path in out.glob('*.json'):
                self.assertNotIn('TEST_MARKER', path.read_text())
            rows = json.loads((out / 'investors.json').read_text())['rows']
            self.assertEqual([(v['name'],v['amount']) for v in rows], [('가자산운용',123)])

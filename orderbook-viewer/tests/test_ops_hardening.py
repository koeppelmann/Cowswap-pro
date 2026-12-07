"""Tests for cache lock-release ordering, orphan cleanup, cowapi backoff reset, HTTP headers, and asset pruning."""
from functools import partial
from http.server import ThreadingHTTPServer
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
import urllib.error
import urllib.request

import cowapi
from cache import SnapshotCache
from http_server import ReportHandler
import service
from tests.test_cache import book


class QuietHandler(ReportHandler):
    def log_message(self, *_):
        pass


class OpsHardeningTests(unittest.TestCase):
    def test_snapshot_cache_cleans_orphaned_work_dirs_and_records_generated_at(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            orphan = root / 'work-deadbeef'
            orphan.mkdir()
            (orphan / 'stale.txt').write_text('leftover')
            payload = book(1)
            payload['generated_at'] = 1796000123.5
            cache = SnapshotCache(lambda work: payload, root=root, refresh_seconds=300)
            self.assertFalse(orphan.exists())
            self.assertTrue(cache.refresh())
            self.assertEqual(cache.status()['generated_at'], 1796000123.5)

    def test_cowapi_backoff_resets_after_success_and_recovers_corrupt_state(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {'COW_API_CACHE': tmp}):
            now = [1000.0]
            with patch.object(cowapi.time, 'time', lambda: now[0]), \
                 patch.object(cowapi.time, 'monotonic', lambda: now[0]), \
                 patch.object(cowapi.time, 'sleep', lambda d: now.__setitem__(0, now[0] + d)):
                (Path(tmp) / 'limiter.json').write_text('{corrupt')
                cowapi.cooldown({})
                cowapi.cooldown({})
                state = json.loads((Path(tmp) / 'limiter.json').read_text())
                self.assertEqual(state['backoff_seconds'], 120)
                now[0] += 500
                with patch.object(cowapi.urllib.request, 'urlopen', return_value=io.BytesIO(b'{"ok":true}')):
                    self.assertEqual(cowapi.get_json('https://api.cow.fi/example', deadline=now[0] + 10), {'ok': True})
                state = json.loads((Path(tmp) / 'limiter.json').read_text())
                self.assertEqual(state['backoff_seconds'], 30)
                self.assertEqual(state['cooldown_until'], 0)

    def test_http_headers_and_disabled_directory_listing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'sub').mkdir()
            (root / 'sub' / 'status.json').write_text('{"ok":true}')
            (root / 'depth.0123456789ab.js').write_text('console.log(1);')
            handler = partial(QuietHandler, directory=str(root), refresh_root=root / 'cache')
            with ThreadingHTTPServer(('127.0.0.1', 0), handler) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    base = f'http://127.0.0.1:{server.server_port}'
                    with urllib.request.urlopen(base + '/depth.0123456789ab.js') as r:
                        self.assertIn('immutable', r.headers.get('Cache-Control', ''))
                        self.assertEqual(r.headers.get('X-Content-Type-Options'), 'nosniff')
                    with urllib.request.urlopen(base + '/sub/status.json') as r:
                        self.assertEqual(r.headers.get('Cache-Control'), 'no-cache')
                        self.assertEqual(r.headers.get('X-Content-Type-Options'), 'nosniff')
                    with self.assertRaises(urllib.error.HTTPError) as err:
                        urllib.request.urlopen(base + '/sub/')
                    self.assertEqual(err.exception.code, 404)
                    err.exception.close()
                    req = urllib.request.Request(base + '/pro/refresh', data=b'', headers={'Origin': f'javascript://127.0.0.1:{server.server_port}'}, method='POST')
                    with self.assertRaises(urllib.error.HTTPError) as err:
                        urllib.request.urlopen(req)
                    self.assertEqual(err.exception.code, 403)
                    err.exception.close()
                finally:
                    server.shutdown()
                    thread.join(2)

    def test_install_assets_prunes_stale_hashed_bundles(self):
        with tempfile.TemporaryDirectory() as tmp:
            public = Path(tmp)
            stale = public / 'depth.000000000000.js'
            stale.write_text('old bundle')
            service.install_assets(public)
            self.assertFalse(stale.exists())
            self.assertEqual(len(list(public.glob('depth.*.js'))), 1)


if __name__ == '__main__':
    unittest.main()

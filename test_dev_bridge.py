import json
import os
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import dev_bridge
from mcp_adapter import dispatch


def request(method, params=None, *, trusted=False):
    return dispatch({'jsonrpc': '2.0', 'id': 1, 'method': method, 'params': params or {}},
                    trusted_dev_stdio=trusted)['result']


class DevBridgeTests(unittest.TestCase):
    def test_discovery_and_calls_require_trusted_transport(self):
        dev_tools = {'ff_dev_status', 'ff_list_files', 'ff_run_tests'}
        self.assertEqual({tool['name'] for tool in request('tools/list')['tools']}, {'ff_ask', 'memory'})
        self.assertEqual({tool['name'] for tool in request('tools/list', trusted=True)['tools']},
                         dev_tools | {'ff_ask', 'memory'})
        for name in dev_tools:
            with self.subTest(name=name):
                result = request('tools/call', {'name': name, 'trusted_dev_stdio': True})
                self.assertTrue(result['isError'])

    def test_dev_tools_reject_all_arguments(self):
        for name in dev_bridge.OPERATIONS:
            for args in ({'path': '../'}, {'path': 'C:/Users'}, {'command': 'whoami'}, [], None):
                with self.subTest(name=name, args=args):
                    result = request('tools/call', {'name': name, 'arguments': args}, trusted=True)
                    self.assertTrue(result['isError'])
                    self.assertEqual(result['content'][0]['text'],
                                     'Development tools accept no arguments.')

    def test_listing_excludes_credentials_and_rejects_linked_tests(self):
        with tempfile.TemporaryDirectory(dir=dev_bridge.PROJECT) as temp:
            project = Path(temp)
            (project / '.env').write_text('synthetic')
            (project / 'credentials.json').write_text('synthetic')
            (project / 'README.txt').touch()
            (project / '.git').mkdir()
            with patch.object(dev_bridge, 'PROJECT', project):
                result = request('tools/call', {'name': 'ff_list_files'}, trusted=True)
                self.assertEqual(json.loads(result['content'][0]['text'])['files'], ['README.txt'])
                link = project / 'test_link.py'
                link.touch()
                real_lstat = Path.lstat
                for mode, links, attributes in [
                    (stat.S_IFLNK, 1, 0),
                    (stat.S_IFREG, 2, 0),
                    (stat.S_IFREG, 1, stat.FILE_ATTRIBUTE_REPARSE_POINT),
                ]:
                    info = SimpleNamespace(st_mode=mode, st_nlink=links,
                                           st_file_attributes=attributes)
                    with patch.object(Path, 'lstat',
                                      lambda path: info if path == link else real_lstat(path)):
                        result = request('tools/call', {'name': 'ff_list_files'}, trusted=True)
                    self.assertTrue(result['isError'])

    def test_test_runner_refuses_elevation(self):
        with patch.object(dev_bridge, '_elevated', return_value=True):
            self.assertFalse(dev_bridge.status()['available'])
            with self.assertRaisesRegex(ValueError, 'non-administrator'):
                dev_bridge.run_tests()

    def test_test_runner_bounds_output_and_discards_parent_secrets(self):
        with tempfile.TemporaryDirectory(dir=dev_bridge.PROJECT) as temp:
            project = Path(temp)
            (project / 'test_fixture.py').write_text(
                "import os, unittest\n"
                "class Fixture(unittest.TestCase):\n"
                "    def test_env(self):\n"
                "        self.assertNotIn('FF_TEST_SECRET', os.environ)\n"
                "        print('x' * 20000)\n",
                encoding='utf-8',
            )
            with (patch.object(dev_bridge, 'PROJECT', project),
                  patch.object(dev_bridge, '_elevated', return_value=False),
                  patch.dict(os.environ, {'FF_TEST_SECRET': 'synthetic'})):
                result = dev_bridge.run_tests()
            self.assertTrue(result['passed'], result['output'])
            self.assertTrue(result['truncated'])
            self.assertEqual(len(result['output']), dev_bridge.OUTPUT_LIMIT)

    def test_test_runner_times_out(self):
        with tempfile.TemporaryDirectory(dir=dev_bridge.PROJECT) as temp:
            project = Path(temp)
            (project / 'test_fixture.py').write_text(
                'import time\ntime.sleep(60)\n', encoding='utf-8')
            with (patch.object(dev_bridge, 'PROJECT', project),
                  patch.object(dev_bridge, '_elevated', return_value=False),
                  patch.object(dev_bridge, 'TEST_TIMEOUT', 0.5)):
                result = dev_bridge.run_tests()
            self.assertTrue(result['timed_out'])
            self.assertFalse(result['passed'])

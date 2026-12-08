import unittest
import threading
import uuid
import urllib.error
from bus import make_server, ask, post_json, MODELS
from mcp_adapter import dispatch

class BusTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        def fixture(model, prompt):
            self.calls.append((model, prompt))
            if prompt == 'error':
                raise RuntimeError('fixture failure')
            return 'fixture response'
        self.server = make_server(port=0, adapter=fixture, log=lambda *a, **k: None)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
    def test_qwen(self):
        r = ask('qwen', 'hello', self.port)
        self.assertEqual(r['message'], 'fixture response')
        self.assertEqual(self.calls, [(MODELS['qwen'], 'hello')])
        self.assertEqual(str(uuid.UUID(r['id'])), r['id'])
    def test_gemma(self):
        ask('gemma', 'hello', self.port)
        self.assertEqual(self.calls, [(MODELS['gemma'], 'hello')])
    def test_bad_target(self):
        with self.assertRaises(RuntimeError):
            ask('unknown', 'hello', self.port)
        self.assertEqual(self.calls, [])
    def test_upstream_failure(self):
        with self.assertRaisesRegex(RuntimeError, 'fixture failure'):
            ask('qwen', 'error', self.port)
    def test_mcp_tool_discovery(self):
        response = dispatch({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'})
        self.assertEqual(response['result']['tools'][0]['name'], 'ff_ask')

if __name__ == '__main__':
    unittest.main(verbosity=2)

import json
import os
import tempfile
import threading
import unittest
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import a1_context
from a1_context import A1Context, MARKER, HEADER_PREFIX, git_blob_sha
from bus import make_server, ask, MODELS

QUIET = lambda *a, **k: None


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class Fetcher:
    def __init__(self, *results):
        self.results = list(results)
        self.calls = []

    def __call__(self, repo, path, ref, token, timeout):
        self.calls.append((repo, path, ref, timeout))
        result = self.results.pop(0) if len(self.results) > 1 else self.results[0]
        if isinstance(result, Exception):
            raise result
        return result


def make(fetcher, tmp, clock=None, **kw):
    return A1Context(fetcher=fetcher, token_source=lambda: 'test-token', log=QUIET,
                     cache_file=Path(tmp) / '.a1_cache.md', clock=clock or Clock(), **kw)


class A1ContextTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def tearDown(self):
        for name in os.listdir(self.tmp):
            os.remove(os.path.join(self.tmp, name))
        os.rmdir(self.tmp)

    def test_injects_new_system_message(self):
        a1 = make(Fetcher(b'# A1 title\nhello'), self.tmp)
        out, state = a1.inject([{'role': 'user', 'content': 'hi'}])
        self.assertEqual(state, 'injected')
        self.assertEqual(out[0]['role'], 'system')
        self.assertTrue(out[0]['content'].startswith(HEADER_PREFIX + ' (solodevrico/a1-context A1.md)'))
        self.assertIn(MARKER, out[0]['content'])
        self.assertIn('# A1 title', out[0]['content'])
        self.assertEqual(out[1], {'role': 'user', 'content': 'hi'})

    def test_prepends_to_existing_system_message(self):
        a1 = make(Fetcher(b'A1 body'), self.tmp)
        original = [{'role': 'system', 'content': 'Be brief.'}, {'role': 'user', 'content': 'hi'}]
        out, state = a1.inject(original)
        self.assertEqual(state, 'injected')
        self.assertEqual(len(out), 2)
        self.assertTrue(out[0]['content'].startswith(HEADER_PREFIX))
        self.assertTrue(out[0]['content'].endswith('Be brief.'))
        self.assertEqual(original[0]['content'], 'Be brief.')

    def test_content_parts_system_message(self):
        a1 = make(Fetcher(b'A1 body'), self.tmp)
        out, _ = a1.inject([{'role': 'system', 'content': [{'type': 'text', 'text': 'x'}]}])
        self.assertEqual(len(out[0]['content']), 2)
        self.assertIn(MARKER, out[0]['content'][0]['text'])

    def test_no_double_injection(self):
        a1 = make(Fetcher(b'A1 body'), self.tmp)
        once, _ = a1.inject([{'role': 'user', 'content': 'hi'}])
        twice, state = a1.inject(once)
        self.assertEqual(state, 'present')
        self.assertEqual(twice, once)
        self.assertEqual(sum(MARKER in m['content'] for m in twice), 1)
        self.assertEqual(a1.injections, 1)

    def test_ttl_cache_and_background_refresh(self):
        clock = Clock()
        gate = threading.Event()
        calls = []

        def fetcher(repo, path, ref, token, timeout):
            calls.append(ref)
            if len(calls) == 1:
                return b'v1'
            gate.wait(5)
            return b'v2'
        a1 = make(fetcher, self.tmp, clock=clock, ttl=60)
        self.assertEqual(a1.text(), 'v1')
        clock.now += 30
        self.assertEqual(a1.text(), 'v1')
        self.assertEqual(len(calls), 1)
        clock.now += 31
        self.assertEqual(a1.text(), 'v1')  # stale copy served while refreshing
        self.assertEqual(a1.text(), 'v1')  # no second refresh started meanwhile
        gate.set()
        self.assertTrue(a1._done.wait(5))
        self.assertEqual(len(calls), 2)
        self.assertEqual(a1.text(), 'v2')

    def test_failure_uses_last_good_copy(self):
        clock = Clock()
        fetcher = Fetcher(b'good', OSError('offline'))
        a1 = make(fetcher, self.tmp, clock=clock, ttl=1)
        self.assertEqual(a1.text(), 'good')
        clock.now += 5
        self.assertFalse(a1.refresh())
        self.assertEqual(a1.text(), 'good')
        out, state = a1.inject([{'role': 'user', 'content': 'hi'}])
        self.assertEqual(state, 'injected')
        self.assertIn('good', out[0]['content'])
        self.assertIn('offline', a1.status()['last_error'])

    def test_failure_falls_back_to_cache_file(self):
        make(Fetcher(b'from disk'), self.tmp).refresh()
        a1 = make(Fetcher(OSError('offline')), self.tmp)
        self.assertEqual(a1.status()['source'], 'cache_file')
        out, state = a1.inject([{'role': 'user', 'content': 'hi'}])
        self.assertEqual(state, 'injected')
        self.assertIn('from disk', out[0]['content'])

    def test_nothing_cached_continues_without_injection(self):
        logs = []
        a1 = A1Context(fetcher=Fetcher(OSError('offline')), token_source=lambda: 'test-token',
                       log=lambda *a, **k: logs.append(a[0]), cache_file=None, clock=Clock())
        msgs = [{'role': 'user', 'content': 'hi'}]
        out, state = a1.inject(msgs)
        self.assertEqual(state, 'unavailable')
        self.assertEqual(out, msgs)
        self.assertTrue(any('WARNING' in line for line in logs))

    def test_missing_token_never_fetches(self):
        fetcher = Fetcher(b'x')
        a1 = A1Context(fetcher=fetcher, token_source=lambda: '', log=QUIET, cache_file=None)
        self.assertIsNone(a1.text())
        self.assertEqual(fetcher.calls, [])
        self.assertIn('A1_GITHUB_TOKEN', a1.status()['last_error'])

    def test_disabled(self):
        fetcher = Fetcher(b'x')
        a1 = make(fetcher, self.tmp, enabled=False)
        msgs = [{'role': 'user', 'content': 'hi'}]
        self.assertEqual(a1.inject(msgs), (msgs, 'off'))
        self.assertEqual(fetcher.calls, [])

    def test_status_has_no_content_or_token(self):
        a1 = make(Fetcher(b'secret body'), self.tmp)
        a1.refresh()
        s = a1.status()
        self.assertTrue(s['loaded'])
        self.assertEqual(s['bytes'], 11)
        self.assertEqual(s['sha'], git_blob_sha(b'secret body'))
        self.assertEqual(s['age_seconds'], 0.0)
        self.assertNotIn('secret body', json.dumps(s))
        self.assertNotIn('test-token', json.dumps(s))

    def test_github_request_shape(self):
        seen = {}

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n):
                return b'body'

        def fake_urlopen(request, timeout):
            seen['url'], seen['headers'], seen['timeout'] = request.full_url, dict(request.header_items()), timeout
            return Response()

        with mock.patch.object(a1_context.urllib.request, 'urlopen', fake_urlopen):
            data = a1_context.github_fetch('solodevrico/a1-context', 'A1.md', 'main', 'tok', 3)
        self.assertEqual(data, b'body')
        self.assertEqual(seen['url'], 'https://api.github.com/repos/solodevrico/a1-context/contents/A1.md?ref=main')
        self.assertEqual(seen['headers']['Accept'], 'application/vnd.github.raw')
        self.assertEqual(seen['headers']['Authorization'], 'Bearer tok')
        self.assertEqual(seen['headers']['X-github-api-version'], '2022-11-28')
        self.assertEqual(seen['timeout'], 3)

    def test_from_env(self):
        env = {'FFBUS_A1': '0', 'FFBUS_A1_TTL': '5', 'FFBUS_A1_REF': 'dev'}
        with mock.patch.dict(os.environ, env):
            a1 = A1Context.from_env(cache_file=None)
        self.assertFalse(a1.enabled)
        self.assertEqual(a1.ttl, 5)
        self.assertEqual(a1.ref, 'dev')


class FakeLMStudio:
    def __init__(self):
        self.bodies = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                outer.bodies.append(body)
                if body.get('stream'):
                    raw = b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n'
                    ctype = 'text/event-stream'
                else:
                    raw = json.dumps({'choices': [{'message': {'content': 'fake answer'}}]}).encode()
                    ctype = 'application/json'
                self.send_response(200)
                self.send_header('Content-Type', ctype)
                self.send_header('Content-Length', str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.base = f'http://127.0.0.1:{self.server.server_address[1]}'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class BusA1Tests(unittest.TestCase):
    def setUp(self):
        self.lm = FakeLMStudio()
        self.a1 = A1Context(fetcher=Fetcher(b'# A1 test heading'), token_source=lambda: 't',
                            log=QUIET, cache_file=None)
        self.server = make_server(port=0, log=QUIET, a1=self.a1, lm_base=self.lm.base)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.lm.close()

    def chat(self, body):
        req = urllib.request.Request(f'http://127.0.0.1:{self.port}/v1/chat/completions',
                                     json.dumps(body).encode(), {'Content-Type': 'application/json'})
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.headers.get('X-FF-Bus-A1'), r.read()

    def test_chat_completions_injected_once(self):
        state, raw = self.chat({'model': 'qwen', 'messages': [{'role': 'user', 'content': 'hi'}]})
        self.assertEqual(state, 'injected')
        self.assertEqual(json.loads(raw)['choices'][0]['message']['content'], 'fake answer')
        sent = self.lm.bodies[-1]
        self.assertEqual(sent['model'], MODELS['qwen'])
        self.assertEqual(sent['messages'][0]['role'], 'system')
        self.assertIn('# A1 test heading', sent['messages'][0]['content'])
        state, _ = self.chat({'model': 'qwen', 'messages': sent['messages']})
        self.assertEqual(state, 'present')
        self.assertEqual(sum(MARKER in m['content'] for m in self.lm.bodies[-1]['messages']), 1)

    def test_streaming_chat_injected(self):
        state, raw = self.chat({'model': 'gemma', 'stream': True,
                                'messages': [{'role': 'user', 'content': 'hi'}]})
        self.assertEqual(state, 'injected')
        self.assertIn(b'data: [DONE]', raw)
        self.assertIn(MARKER, self.lm.bodies[-1]['messages'][0]['content'])

    def test_ask_route_injected(self):
        r = ask('qwen', 'hello', self.port)
        self.assertEqual(r['message'], 'fake answer')
        sent = self.lm.bodies[-1]['messages']
        self.assertEqual(sent[0]['role'], 'system')
        self.assertIn(MARKER, sent[0]['content'])
        self.assertTrue(sent[-1]['content'].endswith('hello'))

    def test_status_endpoints(self):
        self.a1.refresh()
        with urllib.request.urlopen(f'http://127.0.0.1:{self.port}/a1', timeout=5) as r:
            status = json.load(r)
        self.assertTrue(status['loaded'])
        self.assertEqual(status['bytes'], len(b'# A1 test heading'))
        self.assertNotIn('heading', json.dumps(status))
        with urllib.request.urlopen(f'http://127.0.0.1:{self.port}/health', timeout=5) as r:
            self.assertEqual(json.load(r)['a1'], {'enabled': True, 'loaded': True})


if __name__ == '__main__':
    unittest.main(verbosity=2)

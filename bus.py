"""Local FF Bus: explicit routing, correlation, and LM Studio adapter."""
import argparse
import json
import threading
import time
import urllib.request
import urllib.error
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from a1_context import A1Context

HOST = '127.0.0.1'
PORT = 8765
LM_BASE = 'http://127.0.0.1:1234'
LM_URL = LM_BASE + '/v1/chat/completions'
MODELS = {'qwen': 'qwen2.5-1.5b-instruct', 'gemma': 'google/gemma-4-e4b'}
MAX_BODY = 65536
MAX_CHAT_BODY = 8 * 1024 * 1024


def post_json(url, data, timeout=240):
    req = urllib.request.Request(url, json.dumps(data).encode('utf-8'),
                                 {'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return json.load(response)


def load_notes():
    try:
        import memory
        data = memory.memory_read()
        if not data.get("notes"):
            return ""
        lines = [f"- {n['key']}: {n['content']}" for n in data["notes"]]
        return "Shared notes:\n" + "\n".join(lines) + "\n\n"
    except Exception:
        return ""


def lm_adapter(model, message, url=LM_URL, a1=None, log=print):
    notes = load_notes()
    print("NOTES:", notes[:100] if notes else "NONE", flush=True)
    full = notes + message if notes else message
    messages = [{'role': 'user', 'content': full}]
    if a1 is not None:
        messages, state = a1.inject(messages)
        log(f'[BUS] A1 {state} (/ask)', flush=True)
    result = post_json(url, {'model': model, 'messages': messages, 'stream': False,
        'temperature': 0.2, 'max_tokens': 2048}, timeout=220)
    answer = result['choices'][0]['message'].get('content')
    if not isinstance(answer, str) or not answer.strip():
        raise RuntimeError('Model returned no final answer; inspect LM Studio logs.')
    return answer


def make_server(port=PORT, adapter=None, log=print, a1=None, lm_base=LM_BASE):
    if adapter is None:
        def adapter(model, message):
            return lm_adapter(model, message, url=lm_base + '/v1/chat/completions',
                              a1=a1, log=log)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def send_json(self, status, data, extra=None):
            raw = json.dumps(data, ensure_ascii=False).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(raw)))
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.path == '/health':
                health = {'status': 'ready', 'models': MODELS}
                if a1 is not None:
                    s = a1.status()
                    health['a1'] = {'enabled': s['enabled'], 'loaded': s['loaded']}
                self.send_json(200, health)
            elif self.path == '/a1':
                self.send_json(200, a1.status() if a1 is not None else {'enabled': False})
            elif self.path == '/v1/models':
                self.proxy('GET', None, {})
            else:
                self.send_json(404, {'error': 'Unknown route'})

        def proxy(self, method, raw, extra):
            req = urllib.request.Request(lm_base + self.path, data=raw, method=method,
                                         headers={'Content-Type': 'application/json'})
            try:
                upstream = urllib.request.urlopen(req, timeout=600)
            except urllib.error.HTTPError as e:
                upstream = e
            except Exception as e:
                self.send_json(502, {'error': {'message': f'LM Studio unreachable: {e}',
                                               'type': 'bus_error'}}, extra)
                return
            with upstream:
                self.send_response(upstream.status)
                self.send_header('Content-Type',
                                 upstream.headers.get('Content-Type', 'application/json'))
                for k, v in extra.items():
                    self.send_header(k, v)
                self.send_header('Connection', 'close')
                self.end_headers()
                self.close_connection = True
                while True:
                    chunk = upstream.read1(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()

        def chat_completions(self):
            started = time.perf_counter()
            try:
                n = int(self.headers.get('Content-Length', '0'))
                if not 0 < n <= MAX_CHAT_BODY:
                    raise ValueError('Invalid request length')
                body = json.loads(self.rfile.read(n))
                if not isinstance(body, dict) or not isinstance(body.get('messages'), list):
                    raise ValueError('Expected a JSON object with a messages list')
            except (ValueError, TypeError, UnicodeError) as e:
                self.send_json(400, {'error': {'message': str(e), 'type': 'invalid_request'}})
                return
            if body.get('model') in MODELS:
                body['model'] = MODELS[body['model']]
            state = 'off'
            if a1 is not None:
                try:
                    body['messages'], state = a1.inject(body['messages'])
                except Exception as e:
                    state = 'error'
                    log(f'[BUS] A1 WARNING injection skipped: {e}', flush=True)
            ms = (time.perf_counter() - started) * 1000
            log(f'[BUS] CHAT -> {body.get("model")} stream={bool(body.get("stream"))} '
                f'A1 {state} ({ms:.1f} ms bus overhead)', flush=True)
            self.proxy('POST', json.dumps(body).encode('utf-8'), {'X-FF-Bus-A1': state})

        def do_POST(self):
            if self.path == '/v1/chat/completions':
                self.chat_completions()
                return
            if self.path != '/ask':
                self.send_json(404, {'error': 'Unknown route'})
                return
            rid = None
            try:
                n = int(self.headers.get('Content-Length', '0'))
                if not 0 < n <= MAX_BODY:
                    raise ValueError('Invalid request length')
                body = json.loads(self.rfile.read(n))
                if not isinstance(body, dict):
                    raise ValueError('Expected a JSON object')
                rid, model, prompt = (body.get(k) for k in ('id', 'target', 'message'))
                if not isinstance(rid, str) or str(uuid.UUID(rid)) != rid:
                    raise ValueError('Request ID must be a canonical UUID')
                if not isinstance(model, str) or model not in MODELS:
                    raise ValueError('Explicit target must be qwen or gemma')
                if not isinstance(prompt, str) or not prompt.strip():
                    raise ValueError('Message must not be empty')
            except (ValueError, TypeError, UnicodeError) as e:
                self.send_json(400, {'id': rid, 'status': 'error', 'error': str(e)})
                return
            log(f'[BUS] REQUEST {rid} -> {model}', flush=True)
            try:
                answer = adapter(MODELS[model], prompt)
                self.send_json(200, {'id': rid, 'status': 'ok', 'target': model,
                                     'model': MODELS[model], 'message': answer})
                log(f'[BUS] RESPONSE {rid} <- {model}', flush=True)
            except Exception as e:
                log(f'[BUS] ERROR {rid}: {e}', flush=True)
                self.send_json(502, {'id': rid, 'status': 'error', 'error': str(e)})
    return ThreadingHTTPServer((HOST, port), Handler)


def ask(target, message, port=PORT):
    rid = str(uuid.uuid4())
    envelope = {'id': rid, 'target': target, 'message': message}
    try:
        result = post_json(f'http://{HOST}:{port}/ask', envelope)
    except urllib.error.HTTPError as e:
        try:
            detail = json.load(e).get('error', str(e))
        except Exception:
            detail = str(e)
        raise RuntimeError(detail) from e
    if (result.get('id') != rid or result.get('status') != 'ok'
            or result.get('target') != target or result.get('model') != MODELS[target]
            or not isinstance(result.get('message'), str) or not result['message'].strip()):
        raise RuntimeError('Invalid or unmatched response envelope')
    return result


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--server-only', action='store_true')
    parser.add_argument('--no-a1', action='store_true',
                        help='Do not inject the A1 shared working context (same as FFBUS_A1=0).')
    parser.add_argument('--a1-repo', help='GitHub owner/repo holding the A1 file.')
    parser.add_argument('--a1-path', help='Path of the A1 file in the repo.')
    parser.add_argument('--a1-ref', help='Branch, tag or commit to read.')
    parser.add_argument('--a1-ttl', type=float, help='Seconds before a background refresh.')
    args = parser.parse_args()
    a1 = A1Context.from_env(repo=args.a1_repo, path=args.a1_path, ref=args.a1_ref,
                            ttl=args.a1_ttl, enabled=False if args.no_a1 else None)
    if a1.enabled:
        a1.refresh_in_background()
    else:
        print('[A1] injection disabled', flush=True)
    server = make_server(a1=a1)
    print(f'FF BUS READY at http://{HOST}:{PORT}', flush=True)
    if args.server_only:
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
        return
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        print('Targets: qwen, gemma. Type exit to stop.')
        while True:
            target = input('\nTarget [qwen]: ').strip().lower() or 'qwen'
            if target == 'exit':
                break
            if target not in MODELS:
                print('Unknown target. Choose qwen or gemma.')
                continue
            message = input('Question: ').strip()
            if not message:
                continue
            try:
                print('Sending through bus...', flush=True)
                result = ask(target, message)
                print('\nAI ANSWER:\n' + result['message'])
                print('\nPASS: correlated live response via Bus -> LM Studio -> Bus.')
            except Exception as e:
                print(f'FAIL: {e}')
    except (KeyboardInterrupt, EOFError):
        pass
    finally:
        server.shutdown()
        server.server_close()

if __name__ == '__main__':
    main()

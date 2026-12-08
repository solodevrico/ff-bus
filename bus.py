"""Local FF Bus: explicit routing, correlation, and LM Studio adapter."""
import argparse
import json
import threading
import urllib.request
import urllib.error
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST = '127.0.0.1'
PORT = 8765
LM_URL = 'http://127.0.0.1:1234/v1/chat/completions'
MODELS = {'qwen': 'qwen2.5-1.5b-instruct', 'gemma': 'google/gemma-4-e4b'}
MAX_BODY = 65536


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


def lm_adapter(model, message, url=LM_URL):
    notes = load_notes()
    print("NOTES:", notes[:100] if notes else "NONE", flush=True)
    full = notes + message if notes else message
    result = post_json(url, {'model': model, 'messages': [
        {'role': 'user', 'content': full}], 'stream': False,
        'temperature': 0.2, 'max_tokens': 2048}, timeout=220)
    answer = result['choices'][0]['message'].get('content')
    if not isinstance(answer, str) or not answer.strip():
        raise RuntimeError('Model returned no final answer; inspect LM Studio logs.')
    return answer


def make_server(port=PORT, adapter=lm_adapter, log=print):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def send_json(self, status, data):
            raw = json.dumps(data, ensure_ascii=False).encode('utf-8')
            self.send_response(status)
            self.send_header('Content-Type', 'application/json; charset=utf-8')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.path == '/health':
                self.send_json(200, {'status': 'ready', 'models': MODELS})
            else:
                self.send_json(404, {'error': 'Unknown route'})

        def do_POST(self):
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
    args = parser.parse_args()
    server = make_server()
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

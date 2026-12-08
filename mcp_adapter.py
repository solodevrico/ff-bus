"""Minimal MCP stdio bridge; requires bus.py running separately. No public endpoint."""
import argparse
import json
import os
import stat
import sys
from bus import ask, MODELS
from dev_bridge import OPERATIONS
import memory

TOOL = {'name': 'ff_ask', 'description': 'Send one message through the local FF Bus to an explicitly selected AI.',
        'inputSchema': {'type': 'object', 'properties': {'target': {'type': 'string', 'enum': list(MODELS)},
        'message': {'type': 'string'}}, 'required': ['target', 'message'], 'additionalProperties': False}}
MEMORY_TOOL = {'name': 'memory', 'description': 'Read or write shared notes that both ChatGPT and the local model can use.',
               'inputSchema': {'type': 'object', 'properties': {'action': {'type': 'string', 'enum': ['read', 'write']},
               'key': {'type': 'string'}, 'content': {'type': 'string'}}, 'required': ['action'], 'additionalProperties': False}}
VERSIONS = {'2024-11-05', '2025-03-26', '2025-06-18', '2025-11-25'}
DEV_TOOLS = [
    {'name': name, 'description': description,
     'inputSchema': {'type': 'object', 'properties': {}, 'additionalProperties': False}}
    for name, (_, description) in OPERATIONS.items()
]


def dispatch(req, *, trusted_dev_stdio=False):
    if not isinstance(req, dict) or req.get('jsonrpc') != '2.0':
        return {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32600, 'message': 'Invalid request'}}
    if 'id' not in req:
        return None
    out = {'jsonrpc': '2.0', 'id': req['id']}
    method = req.get('method')
    p = req.get('params', {})
    if not isinstance(p, dict):
        return dict(out, error={'code': -32602, 'message': 'Invalid params'})
    if method == 'initialize':
        version = p.get('protocolVersion')
        out['result'] = {'protocolVersion': version if version in VERSIONS else '2025-06-18',
                         'capabilities': {'tools': {}}, 'serverInfo': {'name': 'ff-bus', 'version': '0.1.0'}}
    elif method == 'ping':
        out['result'] = {}
    elif method == 'tools/list':
        out['result'] = {'tools': [TOOL, MEMORY_TOOL, *DEV_TOOLS] if trusted_dev_stdio else [TOOL, MEMORY_TOOL]}
    elif method == 'tools/call':
        try:
            name = p.get('name')
            args = p.get('arguments', {})
            if name == 'ff_ask':
                if not isinstance(args, dict) or args.get('target') not in MODELS or not isinstance(args.get('message'), str):
                    raise ValueError('Explicit target and message required')
                result = ask(args['target'], args['message'])
            elif name == 'memory':
                action = args.get('action')
                if action == 'write':
                    if not args.get('key') or not isinstance(args.get('content'), str):
                        raise ValueError('key and content required for write')
                    result = memory.memory_write(args['key'], args['content'])
                elif action == 'read':
                    result = memory.memory_read(args.get('key'))
                else:
                    raise ValueError('action must be read or write')
            elif trusted_dev_stdio and isinstance(name, str) and name in OPERATIONS:
                if not isinstance(args, dict) or args:
                    raise ValueError('Development tools accept no arguments.')
                try:
                    result = OPERATIONS[name][0]()
                except OSError:
                    raise ValueError('Development operation unavailable.') from None
            else:
                raise ValueError('Unknown tool')
            failed = name == 'ff_run_tests' and not result['passed']
            out['result'] = {'content': [{'type': 'text', 'text': json.dumps(result, ensure_ascii=False)}], 'isError': failed}
        except Exception as e:
            out['result'] = {'content': [{'type': 'text', 'text': str(e)}], 'isError': True}
    else:
        out['error'] = {'code': -32601, 'message': 'Method not found'}
    return out

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--trusted-dev-stdio', action='store_true')
    args = parser.parse_args()
    # The authenticated launcher owns both ends of the MCP session. Trust
    # comes from its launch configuration, never from a JSON-RPC parameter.
    if args.trusted_dev_stdio and not all(
        stat.S_ISFIFO(os.fstat(stream.fileno()).st_mode) for stream in (sys.stdin, sys.stdout)
    ):
        parser.error('Development tools require private stdio pipes.')
    for line in sys.stdin:
        try:
            req = json.loads(line)
            result = dispatch(req, trusted_dev_stdio=args.trusted_dev_stdio)
        except Exception:
            result = {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32700, 'message': 'Invalid JSON or request'}}
        if result is not None:
            print(json.dumps(result, ensure_ascii=True), flush=True)


if __name__ == '__main__':
    main()

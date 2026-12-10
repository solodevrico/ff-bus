# FF Bus

[![Tests](https://github.com/solodevrico/ff-bus/actions/workflows/tests.yml/badge.svg)](https://github.com/solodevrico/ff-bus/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.12+](https://img.shields.io/badge/python-3.12%2B-blue.svg)](https://www.python.org/)
[![Dependencies: zero](https://img.shields.io/badge/dependencies-zero-brightgreen.svg)](#requirements)

A small local message bus that routes explicitly targeted requests to models served by
[LM Studio](https://lmstudio.ai/) on your own machine. It adds an MCP stdio adapter so MCP
clients can call it, and a local privacy gateway that helps you review and abstract a private
question before any future external use. Everything runs on loopback, and the project uses only
the Python standard library.

> FF Bus v0.1 is a reconstructed local prototype. The original project notes are in
> [`README.txt`](README.txt).

## Features

- **Explicit routing.** Every request names its target (`qwen` or `gemma`). The bus never picks a
  model on its own.
- **Correlated responses.** Each request carries a canonical UUID. The built-in client checks that
  the response echoes the same ID, target and model, and contains a non-empty answer.
- **No fake answers.** If the model call fails or returns no final answer, the bus reports an error
  (HTTP 502) instead of substituting a response.
- **MCP stdio adapter.** Exposes one tool, `ff_ask`, over newline-delimited JSON-RPC on stdio.
- **Restricted development tools.** `ff_dev_status`, `ff_list_files` and `ff_run_tests` are only
  offered when the adapter is launched with `--trusted-dev-stdio` over private pipes.
- **Local privacy gateway.** Uses a local model to write a generic version of a private question
  and to inspect it, runs local leak-pattern checks, then asks you to approve it by typing
  `APPROVE`.
- **Zero dependencies.** Standard library only, so there is no `requirements.txt` to install.

## Architecture

```mermaid
flowchart LR
    CLI["Interactive client<br/>(bus.py)"]
    HTTP["Other HTTP clients"]
    MCPC["MCP client"]
    MCP["MCP stdio adapter<br/>(mcp_adapter.py)"]
    DEV["Dev tools<br/>ff_dev_status · ff_list_files · ff_run_tests<br/>(dev_bridge.py, --trusted-dev-stdio only)"]
    BUS["HTTP bus<br/>127.0.0.1:8765<br/>(bus.py)"]
    LM["LM Studio local server<br/>127.0.0.1:1234"]
    QWEN["qwen<br/>qwen/qwen3.5-9b"]
    GEMMA["gemma<br/>google/gemma-4-e4b"]
    PG["Privacy gateway<br/>(privacy_gateway.py)"]

    CLI --> BUS
    HTTP --> BUS
    MCPC -- stdio --> MCP
    MCP -- "ff_ask" --> BUS
    MCP -. "only with --trusted-dev-stdio" .-> DEV
    BUS -- "OpenAI-compatible /v1/chat/completions" --> LM
    PG -- "native /api/v1/chat" --> LM
    LM --> QWEN
    LM --> GEMMA
```

Request flow: local client → HTTP bus (`127.0.0.1:8765`) → LM Studio adapter → selected local
model → same bus → client.

## Requirements

- Python 3.12 or newer (the version used in CI).
- LM Studio with its local server running on `127.0.0.1:1234`, with these models available:
  - `qwen/qwen3.5-9b` (target `qwen`)
  - `google/gemma-4-e4b` (target `gemma`)

## Quick start

### Windows

1. Start LM Studio's local server on `127.0.0.1:1234`.
2. Put the project files in a folder of your choice.
3. Double-click `START_HERE.bat`. It runs `bus.py` with the `py -3` launcher, or with `python` if
   `py` is not available.
4. Press Enter to use Qwen, or type `gemma`, then type your question. A `PASS` means a real model
   response came back through the bus with a matching request ID. A `FAIL` means an error, and no
   fake answer is substituted.
5. Type `exit` at the target prompt to stop.

### Command line

```bash
# Interactive client (starts the bus in the background)
python bus.py

# Bus only, no interactive prompt (use this when an MCP client will call ff_ask)
python bus.py --server-only
```

On Windows you can use `py -3` instead of `python`.

## HTTP API

The bus listens on `http://127.0.0.1:8765`.

### `GET /health`

```json
{
  "status": "ready",
  "models": {
    "qwen": "qwen/qwen3.5-9b",
    "gemma": "google/gemma-4-e4b"
  }
}
```

### `GET /a1`

Status of the A1 shared working context. See [A1 shared working context](#a1-shared-working-context).

### `POST /v1/chat/completions`

OpenAI-compatible passthrough to LM Studio, streaming included, with the A1 context injected.
`model` may be `qwen` or `gemma` or a full LM Studio model name. `GET /v1/models` is passed
through as well.

### `POST /ask`

Request envelope:

| Field     | Type   | Rules                                                                 |
| --------- | ------ | --------------------------------------------------------------------- |
| `id`      | string | Required. A canonical UUID (for example `str(uuid.uuid4())`).          |
| `target`  | string | Required. Exactly `qwen` or `gemma`.                                  |
| `message` | string | Required. Must not be empty or whitespace only.                       |

The body must be a JSON object between 1 and 65,536 bytes long.

```bash
curl -s http://127.0.0.1:8765/ask \
  -H "Content-Type: application/json" \
  -d '{"id": "3f2a9c1e-7b4d-4e8a-9f61-2c5d8e7a1b03", "target": "qwen", "message": "Hello!"}'
```

Success (`200`):

```json
{
  "id": "3f2a9c1e-7b4d-4e8a-9f61-2c5d8e7a1b03",
  "status": "ok",
  "target": "qwen",
  "model": "qwen/qwen3.5-9b",
  "message": "..."
}
```

Errors:

| Status | When                                                                                   |
| ------ | -------------------------------------------------------------------------------------- |
| `400`  | Invalid length, invalid JSON, body is not an object, non-canonical ID, unknown target, or empty message. |
| `404`  | Unknown route.                                                                          |
| `502`  | The model call failed or returned no final answer.                                      |

For `400` and `502`, the body is `{"id": <id or null>, "status": "error", "error": "<detail>"}`.
For `404`, it is `{"error": "Unknown route"}`.

## A1 shared working context

The bus can start every chat with the latest `A1.md` from the private repo
`solodevrico/a1-context` (branch `main`) as system context, so local models see it without any
pasting. It applies to every chat the bus handles: `POST /ask` (the interactive client and the
MCP `ff_ask` tool) and the OpenAI-compatible passthrough `POST /v1/chat/completions`, streaming
included. Point any OpenAI-compatible client at `http://127.0.0.1:8765/v1` instead of LM Studio's
`http://127.0.0.1:1234/v1` to get it. Chats typed straight into LM Studio's own chat window do
not pass through the bus and are not injected.

How it works:

- The context is added as a system message, or put in front of an existing first system message,
  under the header `# A1 shared working context (solodevrico/a1-context A1.md)` and a hidden
  marker. A conversation that already contains the block is never injected twice.
- The file is fetched through the GitHub contents API with a 3-second timeout, warmed in the
  background at startup, and cached for 60 seconds. After that the cached copy is still served
  at once while a background refresh fetches the new one, so a warm cache never delays a chat.
- If GitHub fails, the last good copy is used, from memory or from `.a1_cache.md` next to
  `bus.py` (ignored by git, because it holds your private context). With no copy at all, the
  chat goes ahead without A1 and a warning is logged. A1 problems never fail a chat.

### Setup

1. Create a [fine-grained personal access token](https://github.com/settings/personal-access-tokens/new)
   with access to only the `a1-context` repository and **Contents: Read**.
2. Save it as the user environment variable `A1_GITHUB_TOKEN`. On Windows the bus also reads the
   value straight from `HKCU\Environment`, so a newly set variable works without signing out.
   The token is never logged or returned.
3. Start the bus as usual, for example `python bus.py --server-only`.

### Configuration

| Environment variable | Flag            | Default                  | Meaning                                    |
| -------------------- | --------------- | ------------------------ | ------------------------------------------ |
| `FFBUS_A1`           | `--no-a1`       | `1`                      | Set to `0` (or pass `--no-a1`) to turn injection off. |
| `FFBUS_A1_REPO`      | `--a1-repo`     | `solodevrico/a1-context` | Repository that holds the file.            |
| `FFBUS_A1_PATH`      | `--a1-path`     | `A1.md`                  | File path in the repository.               |
| `FFBUS_A1_REF`       | `--a1-ref`      | `main`                   | Branch, tag or commit.                     |
| `FFBUS_A1_TTL`       | `--a1-ttl`      | `60`                     | Seconds before a background refresh.       |
| `FFBUS_A1_TIMEOUT`   |                 | `3`                      | GitHub request timeout in seconds.         |
| `FFBUS_A1_CACHE`     |                 | `.a1_cache.md`           | Local fallback copy.                       |

### Verify

```bash
curl -s http://127.0.0.1:8765/a1
```

`GET /a1` reports `enabled`, `loaded`, `bytes`, `sha` (the Git blob SHA, as GitHub shows it),
`source`, `age_seconds`, `last_error`, `last_fetch_ms` and counters, never the content or the
token. `GET /health` also includes `a1.enabled` and `a1.loaded`. Each chat logs a line such as
`[BUS] CHAT -> qwen2.5-1.5b-instruct stream=False A1 injected`, and passthrough responses carry
an `X-FF-Bus-A1` header (`injected`, `present`, `unavailable` or `off`).

## MCP adapter

`mcp_adapter.py` is a minimal MCP server that speaks newline-delimited JSON-RPC over stdio. It
requires `bus.py` to be running separately for `ff_ask` (for example with
`python bus.py --server-only`).

Configure your MCP client to launch Python with the **absolute** path to `mcp_adapter.py`:

```json
{
  "mcpServers": {
    "ff-bus": {
      "command": "python",
      "args": ["C:\\path\\to\\ff-bus\\mcp_adapter.py"]
    }
  }
}
```

Supported protocol versions: `2024-11-05`, `2025-03-26`, `2025-06-18` and `2025-11-25`. If the
client asks for another version, the adapter replies with `2025-06-18`.

### Tools

| Tool            | Available          | Arguments                          | What it does                                                                 |
| --------------- | ------------------ | ---------------------------------- | ---------------------------------------------------------------------------- |
| `ff_ask`        | Always             | `target` (`qwen`/`gemma`), `message` | Sends one message through the local FF Bus to the explicitly selected model. |
| `ff_dev_status` | `--trusted-dev-stdio` | none                            | Reports whether the development environment is available.                    |
| `ff_list_files` | `--trusted-dev-stdio` | none                            | Lists names of approved top-level project files and tests.                   |
| `ff_run_tests`  | `--trusted-dev-stdio` | none                            | Runs the fixed unittest suite (20-second deadline, 8 KiB output capture).    |

### Development tools (FF Codex Bridge)

The default launch exposes `ff_ask` alone. To enable the development tools, have the
authenticated host or tunnel launcher that starts the adapter append `--trusted-dev-stdio` to its
arguments. Trust comes from that launch configuration, never from a JSON-RPC parameter. The
adapter also refuses `--trusted-dev-stdio` unless both stdin and stdout are pipes:

```text
Development tools require private stdio pipes.
```

After restarting the adapter through that launcher, refresh FF Bus in ChatGPT Plugins and check
the refreshed tool list. Then select FF Bus in a new chat and ask it to call `ff_dev_status`.

## Privacy gateway

`privacy_gateway.py` is a local, opt-in review of a private question before any future external
use. It talks directly to LM Studio's native local API on `127.0.0.1:1234`, not through the bus.

1. **Abstraction.** The selected local model rewrites the request as a concise, generic question
   that keeps the problem and constraints but removes identifiers, names, credentials, URLs,
   paths and proprietary code.
2. **Inspection.** Local checks block the candidate if it contains caller-supplied sensitive
   terms or matches leak patterns (email addresses, URLs, Windows and Unix paths, IP addresses,
   UUIDs, private-key headers, bearer/API-key/password/secret/token assignments, common key
   prefixes, and fenced code blocks). The local model then compares the candidate with the
   original and must return exactly `PASS`.
3. **Manual approval.** You see the original and the abstracted version side by side and must type
   `APPROVE` exactly. Only then is the abstracted text returned.

Any failure along the way raises `PrivacyBlocked`. The gateway also refuses to run if LM Studio
is not at `http://127.0.0.1:1234`. For Gemma it first checks that LM Studio advertises
`reasoning: off` for that model, and every response must report zero reasoning tokens and stay
within its output token budget.

```bash
python privacy_gateway.py             # uses qwen
python privacy_gateway.py --target gemma
```

Enter the private request and end it with a line containing only `.`.

## Running the tests

The offline suite uses fixture adapters, so it does not need LM Studio:

```bash
python -m unittest discover -v
```

On Windows: `py -3 -m unittest discover -v`.

GitHub Actions runs the same suite on Windows and Ubuntu with Python 3.12 on every push and pull
request (see [`.github/workflows/tests.yml`](.github/workflows/tests.yml)).

## Project layout

| File                       | Purpose                                                             |
| -------------------------- | ------------------------------------------------------------------- |
| `bus.py`                   | HTTP bus, LM Studio adapter, interactive client.                    |
| `a1_context.py`            | Fetches, caches and injects the A1 shared working context.          |
| `memory.py`                | Shared notes store (SQLite) behind the MCP `memory` tool.           |
| `mcp_adapter.py`           | MCP stdio adapter (`ff_ask`, optional development tools).           |
| `dev_bridge.py`            | Restricted development operations behind `--trusted-dev-stdio`.     |
| `privacy_gateway.py`       | Local privacy review of private questions.                          |
| `START_HERE.bat`           | Windows launcher for `bus.py`.                                      |
| `README.txt`               | Original project notes.                                             |
| `test_bus.py`              | Tests for the bus and MCP tool discovery.                           |
| `test_a1_context.py`       | Tests for A1 fetching, caching and injection (network mocked).      |
| `test_dev_bridge.py`       | Tests for the development tools and their trust boundary.           |
| `test_privacy_gateway.py`  | Tests for the privacy gateway.                                      |

## Security notes

- **Loopback only.** The bus binds to `127.0.0.1:8765` and talks to LM Studio on
  `127.0.0.1:1234`. The privacy gateway refuses any LM Studio endpoint other than
  `http://127.0.0.1:1234` and uses a direct connection that avoids environment proxies and never
  follows redirects.
- **No public endpoint.** The MCP adapter communicates over stdio only.
- **`--trusted-dev-stdio` caveats.** Use this flag only when the launcher keeps the adapter's stdio
  pipes private and authenticates callers before forwarding requests. The development tools then
  inherit that trust from the launcher.
- **Restricted test runner.** `ff_run_tests` refuses to run in an elevated (administrator/root)
  session, gives the child process a minimal environment (only `SYSTEMROOT` and `WINDIR` when
  present), runs it without a shell, and limits it to 20 seconds and 8 KiB of captured output.
- **Restricted file listing.** `ff_list_files` only reports an allowlist of project files plus
  top-level `test_*.py` modules, and rejects symbolic links, hard links and reparse points.
- **Trusted checkout.** The development test runner executes the project's own tests under your
  ordinary OS account. Keep the checkout and its Python tests under trusted local control.

## License

Released under the [MIT License](LICENSE). Copyright (c) 2026 Ricardo do Nascimento.

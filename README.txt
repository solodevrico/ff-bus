FF BUS v0.1 — reconstructed local prototype

1. Start LM Studio's local server on 127.0.0.1:1234.
2. Extract the entire ZIP into your chosen project directory.
3. Double-click START_HERE.bat. Python 3 must be available.
4. Press Enter for Qwen, then type a question. A PASS means a real
   model response was returned with a matching request ID through
   the bus. A FAIL means an error; no fake answer is substituted.
5. Type exit at the target prompt to stop.

Architecture: local client -> HTTP bus (127.0.0.1:8765) -> LM Studio
adapter -> selected local model -> same bus -> client. The bus never
selects a model autonomously. Models are selected explicitly.

The MCP adapter uses stdio. Configure the client to launch Python with the
absolute path to mcp_adapter.py. Leave the Bus running for ff_ask (use
bus.py --server-only if desired). The development tools run independently.

FF Codex Bridge v0.1

In the existing FF Bus connection, configure the authenticated host or
tunnel launcher to append --trusted-dev-stdio to the adapter arguments.
Use this flag only when the launcher keeps the adapter's stdio pipes private
and authenticates callers before forwarding requests. Stdio inherits that
trust from the launcher. The default launch exposes ff_ask alone.

Restart the adapter through that launcher. Refresh FF Bus in ChatGPT
Plugins, check the refreshed tool list, then select FF Bus in a new chat and
ask it to call ff_dev_status. For a managed plugin without a Refresh action,
have the plugin owner reload the MCP configuration and tool catalog.

The three tools accept empty argument objects. ff_dev_status checks local
availability. ff_list_files returns names of approved top-level project
files and tests. ff_run_tests invokes Python unittest on top-level test_*.py
modules with a 20-second deadline and an 8 KiB capture limit. The runner
uses the caller's ordinary OS account and a minimal child environment.
Keep the checkout and its Python tests under trusted local control.

Run the full offline suite with py -3 -m unittest discover -v (or python).

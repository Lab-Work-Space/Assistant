# Self-written tools

Each tool is one directory `tools/self/<name>/` with exactly three files: `manifest.toml`, `tool.py`, `cases.json`.
`<name>` matches `[a-z][a-z0-9]{1,15}`. No other file is allowed in a tool directory, no `test_*.py` or `conftest.py` anywhere under `tools/`,
and this README is the only file at the zone root. This README is human-written (Founder tier).

## Protocol

`tool.py` runs in the sandbox with no network, no secrets and only the Python standard library. It reads one JSON line on stdin:

    {"args": {...}}

and prints one JSON line on stdout, either of:

    {"ok": true, "content": "<text>"}
    {"ok": false, "error": "<token>"}

`<token>` matches `^[a-z0-9_]{1,64}$`. Output is masked and capped by the host before the model sees it.

## manifest.toml

Keys: `name` (equals the directory), `description` (1..300 chars), `language = "python"`, `class = "read"`, `timeout_s` (int 1..30),
`input_schema` (a table with `type = "object"` and `additionalProperties = false`, at most 2048 bytes as compact JSON).
`hosts`, `secrets` and `allow`, when present, must be `[]`.

## cases.json

    {"cases": [{"args": {...}, "expect": {...}}]}

1..20 cases. Each `args` must validate against the manifest `input_schema`. `expect` is exactly one of:

- `{"ok": true, "content": "<exact text, max 4000>"}`
- `{"ok": true, "contains": "<substring, 1..400>"}`
- `{"ok": false, "error": "<token>"}`

The core test (`tests/test_self_tools.py`) runs every case through the production sandbox runner; a failing case blocks the merge.

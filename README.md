# biglocalnews-mcp

A [Model Context Protocol](https://modelcontextprotocol.io/) server for the
[Big Local News](https://biglocalnews.org/) API. Wraps the official
[`bln` Python client](https://github.com/biglocalnews/bln-python-client) and
exposes a small, read-mostly tool surface suitable for chat-style use in
LibreChat, Claude Desktop, or any MCP-aware client.

## Tools

| Tool | What it does |
|---|---|
| `whoami` | Return the BLN account behind the configured token. |
| `list_my_projects` | List every project the account has access to (trimmed summary). |
| `search_projects` | Find accessible projects by case-insensitive name substring. |
| `list_open_projects` | List BLN projects marked publicly open. |
| `get_project` | Fetch a project by id, including its file list. |
| `list_my_groups` | List groups the account belongs to. |
| `read_file` | Inline a file's contents if small + recognized text MIME; else return a signed URL. |
| `get_file_download_url` | Return a fresh signed download URL without fetching the file. |

Write operations (create/update/delete/upload) are intentionally not exposed
in this initial version. A BLN personal token grants the full scope of the
issuing user's account, so write tools are easy to add later but warrant
explicit deployment opt-in.

## Configuration

| Env var | Required | Default | Notes |
|---|---|---|---|
| `BLN_API_TOKEN` | yes | — | Personal token from biglocalnews.org. |
| `BLN_TIER` | no | `prod` | One of `prod`, `dev`, `local`. External users want `prod`. |
| `BLN_MAX_INLINE_BYTES` | no | `1048576` | Cap for `read_file` inline responses. |
| `BLN_INLINE_MIME_ALLOWLIST` | no | text/csv, text/plain, text/markdown, text/tab-separated-values, application/json, application/x-ndjson, application/geo+json, application/xml, text/xml, text/html | Comma-separated MIME allowlist for inlining. |
| `MCP_HOST` | no | `0.0.0.0` | Bind address. |
| `MCP_PORT` | no | `8506` | Bind port. |
| `LOG_LEVEL` | no | `INFO` | Standard Python logging level. |

## Run with Docker

```bash
docker build -t bln-mcp .
docker run --rm -p 8506:8506 -e BLN_API_TOKEN=<your-token> bln-mcp
```

The server speaks the MCP **streamable-http** transport at `/mcp`. Probe with:

```bash
curl -sS http://localhost:8506/mcp -H 'Accept: text/event-stream' --head
```

## Run from source

```bash
pip install -e .
BLN_API_TOKEN=<your-token> bln-mcp
```

## Use from LibreChat

In `librechat.yaml`:

```yaml
mcpServers:
  biglocalnews:
    type: streamable-http
    url: http://bln-mcp:8506/mcp
```

And add `bln-mcp` to `mcpSettings.allowedDomains`.

## Use from Claude Code

Run the server (Docker or `bln-mcp`), then register it. The token is consumed
by the server process (via `BLN_API_TOKEN`), not by Claude Code — so no auth
header is needed on the client side.

**One-shot CLI** (project scope; commits a `.mcp.json` at the repo root that
collaborators get on clone):

```bash
claude mcp add --transport http --scope project biglocalnews http://localhost:8506/mcp
```

For just yourself across every project, swap `--scope project` for `--scope user`.

**Or write `.mcp.json` directly:**

```json
{
  "mcpServers": {
    "biglocalnews": {
      "type": "http",
      "url": "http://localhost:8506/mcp"
    }
  }
}
```

Open Claude Code in the directory; tools will appear after the next session
start (or `/mcp` to inspect connection status).

## Use from Claude Desktop

Run the server, then add to your Claude Desktop config (`~/Library/Application Support/Claude/claude_desktop_config.json` on macOS):

```json
{
  "mcpServers": {
    "biglocalnews": {
      "url": "http://localhost:8506/mcp"
    }
  }
}
```

Restart Claude Desktop to pick up the new server.

## Design notes

`read_file` follows a "small + text → inline; otherwise hand back a URL"
pattern. The size cap and MIME allowlist are deployment-configured, not
hardcoded — small newsroom CSVs (the BLN bread and butter) inline cleanly,
while shapefiles, PDFs, and larger archives gracefully degrade to a signed
URL the model can paste to the user.

The MCP server is a thin wrapper. All BLN API behavior — auth, retries,
endpoint routing, GraphQL plumbing — is delegated to the upstream client.

## License

[AGPL-3.0-or-later](LICENSE). If you run a modified version of this server as
a network service, you must offer the source of your modifications to its
users. The upstream [`bln` Python client](https://github.com/biglocalnews/bln-python-client)
it depends on is Apache-2.0, which is AGPL-compatible.

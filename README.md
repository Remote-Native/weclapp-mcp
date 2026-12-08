# weclapp-mcp

A small [MCP](https://modelcontextprotocol.io) server for the [weclapp](https://www.weclapp.com) REST API v2.
Unofficial: not affiliated with or endorsed by weclapp SE.

- **Read-only by default.** Five tools cover all 147 entities of the API: `weclapp_entities`, `weclapp_fields`, `weclapp_list`, `weclapp_get`, `weclapp_count`.
- **Optional writes.** `WECLAPP_WRITE=1` adds `weclapp_create` and `weclapp_update`, both with `dry_run=true` as the default. There is no delete tool.
- **Strict input validation.** Entity names, ids, filters, sort and field lists are checked before they reach the URL. The tenant name is validated against host injection.
- **Safe errors.** The API token never appears in an error message. Results are size-capped.
- **Bearer auth** (constant-time compare) on the HTTP endpoint, open `/healthz`, everything else is 404.

## Run

```bash
docker build -t weclapp-mcp .
docker run --rm -p 8000:8000 \
  -e WECLAPP_TENANT=yourtenant \
  -e WECLAPP_TOKEN=your-weclapp-api-token \
  -e MCP_BEARER_TOKEN="$(openssl rand -hex 32)" \
  -e PUBLIC_HOST=mcp.example.com \
  weclapp-mcp
```

The MCP endpoint is `http://localhost:8000/mcp` (streamable HTTP, stateless). Use a weclapp user with a restricted role, read-only to start. Put TLS in front of it (for example Traefik or Caddy); do not expose the container directly.

| Variable | Meaning |
|---|---|
| `WECLAPP_TENANT` | the sub-domain of `https://<tenant>.weclapp.com` |
| `WECLAPP_TOKEN` | weclapp API token (My Settings, API Token) |
| `MCP_BEARER_TOKEN` | secret clients send as `Authorization: Bearer ...`, at least 32 characters |
| `PUBLIC_HOST` | public host name, used for DNS rebinding protection |
| `WECLAPP_WRITE` | `1` enables create and update, default off |

Claude Code: `claude mcp add --transport http weclapp https://mcp.example.com/mcp --header "Authorization: Bearer <MCP_BEARER_TOKEN>"`

## Development

```bash
python -m venv .venv && .venv/bin/pip install -e . pytest pytest-asyncio pytest-cov pyyaml
.venv/bin/pytest --cov=weclapp_mcp
```

`src/weclapp_mcp/entities.json` is generated from weclapp's OpenAPI spec with `scripts/gen_entities.py`. The spec itself is weclapp's and is not included; download it from your tenant.

## License

MIT, see [LICENSE](LICENSE).

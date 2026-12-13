# weclapp-mcp

A small [MCP](https://modelcontextprotocol.io) server for the [weclapp](https://www.weclapp.com) REST API v2.
Unofficial: not affiliated with or endorsed by weclapp SE.

- **Read-only by default.** Seven tools cover all 147 entities, the 177 workflow actions and the 54 file endpoints of the API: `weclapp_entities`, `weclapp_fields`, `weclapp_list`, `weclapp_get`, `weclapp_count`, `weclapp_action`, `weclapp_file`. Leads, customers, suppliers and contact persons are all entity `party` (weclapp has no `lead` or `contact` resource).
- **Optional writes.** `WECLAPP_WRITE=1` adds `weclapp_create` and `weclapp_update`, both with `dry_run=true` as the default. `weclapp_action` runs workflow steps such as `salesOrder/createSalesInvoice`; read-only ones (GET) work without write mode, the others need `WECLAPP_WRITE=1` and preview first (`dry_run=true`, nothing is sent). - **Files.** `weclapp_file` downloads PDFs, images, labels and CSV exports (for example `quotation/downloadLatestQuotationPdf`) and returns them to the client (up to 3 MB), and uploads article images, documents and purchase invoices for OCR. Read-only downloads work without write mode; generating a PDF and every upload need `WECLAPP_WRITE=1` and preview first. Uploads pass the file as base64 inside the tool call, so only small files are practical.
- **Delete, off by default.** `WECLAPP_DELETE=1` (together with `WECLAPP_WRITE=1`) adds `weclapp_delete` for the 120 entities weclapp lets you delete and unlocks the six deleting actions (for example `user/softDelete`). `weclapp_delete` previews by default: it shows the record and lets weclapp check the delete with its own `dryRun`. Without the switch there is no delete tool and deleting actions are refused. Actions that abort jobs or reconfigure the whole system stay blocked in every mode.
- **History.** `weclapp_history` answers what was done through this server and by whom: every change (create, update, action) and every failed call with its reason, newest first; reads and dry runs on request. It stores the weclapp user name, tool, entity, record id, field names, filter names and error text, never values or tokens. Everyone who can use the server sees the same history. It does not see changes made in weclapp itself.
- **Strict input validation.** Entity names, ids, filters, sort and field lists are checked before they reach the URL. The tenant name is validated against host injection.
- **Every user brings their own weclapp token.** The client sends it as `Authorization: Bearer <weclapp token>`. The server checks it once against weclapp (cached by hash for 5 minutes, rate limited), uses it for that request only and never stores or logs it. weclapp's own permissions and audit trail apply per user.
- **Safe errors.** The API token never appears in an error message. Results are size-capped.
- Open `/healthz`, everything else besides `/mcp` is 404.

## Run

```bash
docker build -t weclapp-mcp .
docker run --rm -p 8000:8000 \
  -e WECLAPP_TENANT=yourtenant \
  -e PUBLIC_HOST=mcp.example.com \
  weclapp-mcp
```

The MCP endpoint is `http://localhost:8000/mcp` (streamable HTTP, stateless). No secret is configured on the server: each user's weclapp token (My Settings, API Token) is the credential. Give users a weclapp role with only the rights they need. Put TLS in front of it (for example Traefik or Caddy); do not expose the container directly.

| Variable | Meaning |
|---|---|
| `WECLAPP_TENANT` | the sub-domain of `https://<tenant>.weclapp.com` |
| `PUBLIC_HOST` | public host name, used for DNS rebinding protection |
| `WECLAPP_WRITE` | `1` enables create and update, default off |
| `WECLAPP_DELETE` | `1` enables deleting (needs `WECLAPP_WRITE=1` too), default off |
| `WECLAPP_HISTORY_DB` | path of the SQLite file for the history, for example `/data/history.db` on a mounted volume. Default `:memory:`: the history is lost on restart |

Claude (custom connector): Sign-in method "API key", Send as "Authorization: Bearer", key = the user's weclapp token.
Claude Code: `claude mcp add --transport http weclapp https://mcp.example.com/mcp --header "Authorization: Bearer <your weclapp token>"`

## Development

```bash
python -m venv .venv && .venv/bin/pip install -e . pytest pytest-asyncio pytest-cov pyyaml
.venv/bin/pytest --cov=weclapp_mcp
```

`src/weclapp_mcp/entities.json` is generated from weclapp's OpenAPI spec with `scripts/gen_entities.py`. The spec itself is weclapp's and is not included; download it from your tenant.

## License

MIT, see [LICENSE](LICENSE).

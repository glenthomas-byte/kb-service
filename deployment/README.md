# Running kb-service elsewhere (plan 13.5, D-038 item 4)

The image holds the service, the built web app and the embedding model; data lives in two volumes. Everything a
deployment changes comes from the environment (`KB__<SECTION>__<KEY>`, see the main README).

| file | what |
|---|---|
| `Dockerfile` | the image: Python 3.12, `kb` with local embeddings, `web/dist`, the model downloaded at build |
| `compose.yml` | the service and a Caddy proxy doing TLS; volumes `kb-data` (users, tokens) and `kb-backups` |
| `Caddyfile` | the proxy: certificates for `$KB_DOMAIN`, everything to the service (WebSocket and MCP streaming) |
| `alerts.yml` | Prometheus alert rules for `/metrics` (plan 13.4) |
| `check.sh` | runs the service with the container's settings on this machine and walks these steps, no Docker |

## Steps

1. **Build and start** (from the repository root):
   ```
   KB_DOMAIN=kb.example.com docker compose -f deployment/compose.yml up -d --build
   ```
   `docker compose ps` shows the service healthy once `GET /ready` answers (data writable, schema; a user's stores not opening shows as "ready, with problems").
2. **A user and a token** (inside the container):
   ```
   docker compose -f deployment/compose.yml exec kb kb init-user alice
   docker compose -f deployment/compose.yml exec kb kb tokens create alice --label laptop
   ```
   The token is printed once. Clients send `Authorization: Bearer <token>`; the web app asks for it once.
3. **An AI client** (MCP over HTTPS): `claude mcp add --transport http kb https://kb.example.com/mcp --header
   "Authorization: Bearer <token>"`.
4. **Watching**: an operator token (`kb tokens create ops --label monitoring --operator`) for the Prometheus scrape
   (`bearer_token`) of `https://kb.example.com/metrics`, with `alerts.yml` loaded; the web app's Operators page
   with the same token.
5. **Backups**: daily into `kb-backups` (14 kept, a restore check weekly). A copy elsewhere: set
   `KB__BACKUPS__COPY_COMMAND`, e.g. `aws s3 sync {dir} s3://my-bucket/kb/{user}/{date}` (the tool must be in the
   image — add it in a derived image); a failed copy fails the backup job, which alerts.
6. **Encryption at rest**: put the volumes on an encrypted disk (the cloud provider's volume encryption). `/ready`
   and the Status page say when the data folder is not on one.
7. **Stopping**: `docker compose stop` sends SIGTERM; requests in progress and a running sweep finish within
   `server.shutdown_seconds` (30; the compose grace period is 45 s).
8. **Tokens**: they expire after 90 days; `kb tokens list` shows expiry and last use, `kb tokens rotate <prefix>`
   makes a new one and keeps the old one a day.
9. **Restore** a backup as a new user: `kb restore /backups/alice/<date> --as alice-restored`.

## Checking without Docker

`deployment/check.sh` runs `kb serve` with the container's settings against a scratch folder and checks steps 1, 2,
4, 5 and 7 (ready, a token and a refused request, metrics only with the operator token, a backup and its copy,
a clean stop). The image itself is built only where Docker exists (not on the development machine).

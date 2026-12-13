# Deployment

| | |
|---|---|
| **Project** | naf — Categorized feed aggregator with audio reports |
| **Version** | Unreleased |
| **Created** | 2026-10-18 |
| **Updated** | 2026-12-06 |
| **Author** | Alfonso de la Guarda Reyes |
| **Location** | `docs/DEPLOYMENT.md` |

Operational deployment reference for `naf`. Read together with `REMOTE.md`,
the local-only ground truth for hosts, ports, and credentials.

## Topology

Three runtimes plus one external dependency:

| Component | Role | Ownership |
| --- | --- | --- |
| `proxy` | Public edge: HTTP Basic auth in front of the API | This repository, `deploy/proxy/nginx.conf` |
| `naf` | Complement API: reports, citations, audio, classification | This repository |
| `db` | NAF persistence: digests, citations, entities, audio metadata | This repository |
| `miniflux` | Feed reader: subscriptions, entries, read state, categories | External (Apache-2.0) |
| `miniflux-db` | Miniflux persistence | Miniflux; never accessed by NAF |

```text
          ┌───────────┐       ┌──────────┐       ┌───────────┐       ┌─────────┐
 client ──▶│   proxy   │──────▶│   naf    │──────▶│ miniflux  │──────▶│  feeds  │
          │  :18082   │ HTTP  │  :8000   │ REST  │   :8080   │ HTTP  │ (public)│
          │ basic auth│       │ loopback │       │           │       │         │
          └───────────┘       └────┬─────┘       └───────────┘       └─────────┘
                                   │
                                   ▼
                              ┌──────────┐
                              │    db    │  naf-owned data only
                              │  :5432   │
                              └──────────┘
```

Service names (`proxy`, `naf`, `db`) are fixed once deployed. Other services and
any reverse proxy resolve them by DNS name; renaming breaks the deployment.

## Networking

- `proxy` publishes the only public port and forwards to `http://naf:8000`
  over the compose network. It is the only service meant to be reachable from
  outside the host.
- `naf` exposes `/health` for liveness and `/api/v1/*` for the API, published on
  `127.0.0.1` only.
- Miniflux is reached over HTTP using `NAF_MINIFLUX_URL` with an
  `X-Auth-Token` header. Communication is API-only. In development the URL
  points at the `miniflux` service of the compose stack.
- Neither database is exposed outside the internal network.

## Reader base URL

`NAF_MINIFLUX_BASE_URL` is the address a browser uses to reach the reader. Miniflux
builds its links and session cookies from it, so it must match the published host and
port, not the internal service name. The internal API stays on `http://miniflux:8080`
through `NAF_MINIFLUX_URL`.

| Deployment | `NAF_MINIFLUX_BASE_URL` |
| --- | --- |
| Local compose | `http://localhost:8080` (default) |
| Hosted (engine only, decision 11) | `http://localhost:<NAF_MINIFLUX_PORT>`, reached through an SSH tunnel |

The NAF API keeps its own loopback publication: publishing the reader does not publish
the API, which has no authentication layer of its own. The edge proxy below is the
only public surface.

## Sign-in and the edge proxy

NAF signs its user in with its own login view (#70). The account lives in the
NAF database with a salted scrypt hash; nothing about it is in a configuration
file. On a fresh database the service writes a one-time **setup code** to its
log (`docker compose logs naf | grep "setup code"`); `/setup` asks for that code
and lets the owner choose his username and password, and disappears once an
account exists. `/account` changes the password.

The session is a signed cookie (`HttpOnly`, `Secure`, `SameSite=Lax`); a
state-changing request must come from the same origin. Without a session a page
redirects to `/login` and the API answers `401` JSON, unless the request carries
`Authorization: Bearer <NAF_API_TOKEN>`. Public paths: `/health`, `/login`,
`/setup`, `/static/`, and `/alexa` (Alexa's own verification, #69).

| Variable | Default | Purpose |
| --- | --- | --- |
| `NAF_SESSION_SECRET` | empty | Signs the session cookie; `openssl rand -hex 32`. Empty means sessions end on restart |
| `NAF_SESSION_DAYS` | `30` | Days a remembered session lasts |
| `NAF_API_TOKEN` | empty | Optional bearer token for scripts |
| `NAF_PROXY_PORT` | `18082` | Host port that publishes the proxy container port 8080 |

The `proxy` service is an nginx container in front of `http://naf:8000`; it no
longer asks for credentials. The API keeps its loopback publication
(`127.0.0.1:<NAF_PORT>:8000`); publishing port 8000 elsewhere bypasses the
proxy's limits and is forbidden. The config is tracked at
`deploy/proxy/nginx.conf`: `server_tokens off`, a 300 s read timeout, an 8 MB
body limit, request limits on `POST /api/v1/reports` (1 request/s, burst 10),
`/login` (10 per minute) and `/alexa` (5 per second). It is a single-file bind
mount: after a checkout that changes it, run
`docker compose up -d --force-recreate proxy`.

Plain HTTP would send the session cookie in clear, and the cookie is `Secure`, so a browser only sends it over HTTPS. A hosted deployment therefore
publishes the proxy on loopback only and puts TLS in front of it, as the next
section describes; the public port is for a local stack.

## Public hostname and TLS

A hosted deployment is reached through a Cloudflare-managed hostname under
`apulab.info` (or the domain the owner designates), never by IP and port. The
host's own Nginx terminates TLS with a Let's Encrypt certificate and proxies to
the stack on loopback; no compose port is published on a public interface.

| Hostname | Host Nginx forwards to | Guard |
| --- | --- | --- |
| `<service>.apulab.info` | `127.0.0.1:<NAF_PROXY_PORT>`, the compose `proxy` | HTTP Basic auth in the proxy; `/health` open |

Both compose port variables accept an address, so the loopback binding is a
deployment value: `NAF_PROXY_PORT=127.0.0.1:8073` and
`NAF_MINIFLUX_PORT=127.0.0.1:8074`, inside the 8020-8990 backend range. Miniflux
gets no hostname: NAF is the only frontend (decision 11), and the engine's own
settings are reached with `ssh -L 8074:127.0.0.1:8074 <host>`.

Steps, in order:

1. Create a DNS-only A record for the hostname through the Cloudflare API with
   `CF_API_KEY` and `CF_API_EMAIL`; never by hand and never with the values in a
   tracked file.
2. Rebind the two ports to loopback and restart `proxy` and `miniflux`.
3. Enable an HTTP site that serves `/.well-known/acme-challenge/` from the
   certbot webroot and redirects everything else, then issue the certificate
   with `certbot certonly --webroot`.
4. Add the TLS server with a request limit and a 300 s read timeout for
   report generation and audio synthesis. Serve `/static/` from its own
   `location` with `expires 1h` and without `limit_req`: a page loads seven
   stylesheets and scripts, and counting them made a fast navigation answer
   `429` and render without styles. Run `nginx -t` and reload, never restart,
   because the host Nginx serves other projects too.
5. Verify: `http://` answers 301, `https://<service>.apulab.info/health` 200,
   and any page redirects to `/login` without a session.

The renewal is the host's certbot timer. The site file lives on the host and is
not tracked, because it carries the host's hostnames and ports.

## Reader polling cadence

Polling follows decision 4: a feed is polled every 15 to 30 minutes. The
development stack declares the interval, the scheduler, and the batch instead
of relying on the reader's own defaults:

| Variable | Value | Meaning |
| --- | --- | --- |
| `NAF_MINIFLUX_POLLING_FREQUENCY` | `20` | Minutes between polls of one feed |
| `NAF_MINIFLUX_POLLING_SCHEDULER` | `round_robin` | Scheduler that hands due feeds to the poller |
| `NAF_MINIFLUX_BATCH_SIZE` | `50` | Feeds refreshed per scheduler pass |

`round_robin` spreads the pack across cycles without starving a low-frequency
source, and 50 leaves headroom over the 8-30 feed pack, so a pass never
truncates it. The reader still honours `Cache-Control`, `ETag`, and
`Last-Modified`, so polling every 20 minutes costs no full download of a feed
that did not change. Every `env.*` file carries the same three values, and the
compose file declares the same numbers as its defaults.

Verification, once the stack is up:

- `GET /api/v1/feeds` exposes `checked_at` per feed. It must move forward
  within one interval plus the reader's own run time; a feed that stays at the
  same instant is not being polled.
- The reader's own `GET /v1/feeds`, called with the API token, also carries
  `next_check_at`, the instant the scheduler planned for that feed. The NAF
  projection does not expose it, so read it from the reader when the schedule
  itself is in question.
- `GET /api/v1/feeds/health` reports the freshness and the parsing errors of
  every feed, which is where a poll that keeps failing becomes visible.

## Retention

Decision 8 fixes an explicit retention window, and the stack declares it instead
of inheriting the reader's defaults (60 days for read entries and 180 for
unread):

| Variable | Value | Meaning |
| --- | --- | --- |
| `NAF_MINIFLUX_CLEANUP_READ_DAYS` | `90` | Days after an entry is read before the reader archives it |
| `NAF_MINIFLUX_CLEANUP_UNREAD_DAYS` | `180` | Days an unread entry stays before the reader archives it |
| `NAF_MINIFLUX_CLEANUP_FREQUENCY` | `24` | Hours between cleanup runs |

The window is 90 days, the top of the 30–90 range decision 8 approves: a read
entry stays a full quarter before it is archived. Unread entries get 180 days so
nothing expires before it has had a chance to be read, and the value is never
set below the read one. The cleanup runs once a day, so the window is exact to a
day. Every `env.*` file carries the same three values, and the compose file
declares them as its defaults.

What the reader deletes: non-bookmarked and non-shared entries past their
window, together with the content it stored for them, and it records a tombstone
so a later feed refresh cannot import the same entry again. The reader remains
the owner of entry content; NAF never mirrors it.

What NAF keeps: every stored report keeps, per story, its claims and citations.
Each citation carries the entry id, URL, title, and author captured when the
report was written (plus the optional quote and relevance score), and it lives
in the NAF database, not in the reader.

A citation whose entry was archived keeps its stored id, URL, title, and author:
the report detail still renders it and its URL opens at the publisher. The
reader no longer resolves that entry, and NAF cannot re-read the body or
regenerate that edition's source text from the reader; the NAF-owned report, its
citations, and its audio are untouched. Changing a cleanup value affects future
cleanup runs only, and no volume is deleted, truncated, or recreated for
retention.

## Runtime settings forwarded by the stack

The compose file forwards a curated set to the `naf` container. A setting that is
not listed here stays at the application default even when the env file changes
it, because the container never receives the variable.

| Variable | Default | Purpose |
| --- | --- | --- |
| `NAF_FEED_INTAKE_MAX_BYTES` | `1000000` | Largest feed document accepted during intake; enforced while the body is read |
| `NAF_LLM_BASE_URL` | `https://api.openai.com/v1` | OpenAI-compatible API root for report generation |
| `NAF_LLM_API_KEY` | empty | Provider key; empty disables the report routes with `503` |
| `NAF_LLM_MODEL` | empty | Model id; empty disables the report routes with `503` |
| `NAF_LLM_TIMEOUT` | `120` | Seconds allowed for one completion |
| `NAF_LLM_MAX_OUTPUT_TOKENS` | `6000` | Hard ceiling on the tokens one report may return |
| `NAF_LLM_REASONING_EFFORT` | empty | Reasoning effort (`none`, `minimal`, `low`, `medium`, `high`). `none` turns reasoning off on models that allow it (OpenRouter lists `reasoning.mandatory` per model). Without a value a model such as GLM 5.3 Flash can spend the whole output budget reasoning and answer nothing |
| `NAF_REPORT_MAX_ENTRIES` | `40` | Largest selection sent to the model; bounds the per-report cost |
| `NAF_REPORT_DEFAULT_DAYS` | `7` | Window used when a request names neither a period nor `since_last` |
| `NAF_TTS_MODEL_PATH` | `/models/kokoro-v1.0.onnx` | Kokoro ONNX model; empty disables the audio routes with `503` |
| `NAF_TTS_VOICES_PATH` | `/models/voices-v1.0.bin` | Voice bank; voices such as `af_heart` live here |
| `NAF_TTS_VOICE` | `af_heart` | English voice used for synthesis |
| `NAF_TTS_LANGUAGE` | `en-US` | Language tag; mapped to the phonemizer tag `en-us` |
| `NAF_TTS_SPEED` | `1.0` | Speech rate multiplier |
| `NAF_TTS_SEGMENT_PAUSE_MS` | `500` | Silence between two spoken segments; `0` joins them |
| `NAF_TTS_PRONUNCIATION_FILE` | empty | Optional, empty by default. JSON object of written term to spoken form; the transcript keeps the written text and the asset version records `+dict.<tag>` |
| `NAF_MODELS_DIR` | `/opt/naf/models` | Host directory mounted read-only at `/models` |
| `NAF_DISPLAY_TIMEZONE` | `UTC` | Zone the interface prints; the API keeps UTC |
| `NAF_MARK_READ_ON_VIEW` | `true` | Mark an entry read when its page is opened |
| `NAF_READING_PAGE_SIZE` | `30` | Entries per page in the reading list |
| `NAF_TASK_REFRESH_SECONDS` | `3` | Reload cadence of the page that waits for a report or an audio |
| `NAF_PUBLIC_URL` | empty | HTTPS address the outside reaches NAF at; Alexa downloads the audio from it |
| `NAF_ALEXA_SKILL_ID` | empty | Alexa skill id; empty turns `/alexa` off (503) |
| `NAF_ALEXA_USER_IDS` | empty | Comma-separated Alexa user ids allowed; empty allows any user of the skill |
| `NAF_ALEXA_AUDIO_SECRET` | empty | Secret that signs the MP3 links; `openssl rand -hex 32`, never committed |
| `NAF_ALEXA_AUDIO_TTL_SECONDS` | `21600` | Lifetime of a signed MP3 link |
| `NAF_ALEXA_MP3_BITRATE_KBPS` | `64` | Bit rate of the MP3 rendition |
| `NAF_LLM_INPUT_USD_PER_1K` | `0` | Price per 1,000 prompt tokens; zero leaves the reported cost at zero |
| `NAF_LLM_OUTPUT_USD_PER_1K` | `0` | Price per 1,000 completion tokens |
| `NAF_EDITION_RETENTION_DAYS` | `90` | Window the manual edition cleanup uses |
| `NAF_MINIFLUX_MAX_RETRIES` | `3` | Retries for a 502/503/504 or a transport error from the reader |

Raise the cap only for a validated source that publishes more than the default,
and keep the value bounded: it is a memory limit, not a preference.

`NAF_PROXY_PORT` and `NAF_PROXY_HTPASSWD` are consumed by the `proxy` service,
never forwarded to the `naf` container; `NAF_MINIFLUX_CLEANUP_*` is consumed by
`miniflux`, not forwarded to `naf` either.

## Edition cleanup

Report editions and their audio stay immutable inside the retention window
(decision 8, default 90 days). The service does not schedule the cleanup:
a caller previews it and then runs it explicitly.

```bash
# Preview: what would be removed, with no deletion
curl -u naf:<password> "http://127.0.0.1:18082/api/v1/maintenance/editions?days=90"

# Apply: deletes the files and the rows older than the window
curl -u naf:<password> -X POST \
  "http://127.0.0.1:18082/api/v1/maintenance/editions?days=90&dry_run=false"
```

`dry_run` defaults to `true`, so a mistaken call cannot delete. The cleanup
never touches reader data or ingestion runs, and a file that is already gone is
counted and skipped. A daily timer on the host is the expected operator:

```cron
30 4 * * * curl -sf -u naf:<password> -X POST "http://127.0.0.1:18082/api/v1/maintenance/editions?days=90&dry_run=false" >/dev/null
```

## Restart policy

Every compose service declares `restart: unless-stopped` (#71). The host's
unattended upgrades restart the Docker daemon when they update `docker-ce` or
`containerd.io`, and a reboot does the same; without the policy the stack
stayed down until someone ran `docker compose up -d` (502 at the public
hostname on 2026-12-13). `unless-stopped` still respects a deliberate
`docker compose stop`. Volumes are unaffected by a restart.

Docker 29 can move the engine to the containerd image store during such an
upgrade; containers created before it are then no longer listed and must be
recreated with `docker compose up -d` once. Data lives in the named volumes and
survives.

## Database migrations

The runtime image carries `alembic.ini` and the migration scripts under
`src/app/db/migrations`. The service does not create tables on startup: apply the
schema before the first start and after every image change that includes a
migration.

```bash
docker compose --env-file deploy.env -f deploy/compose/docker-compose.yml run --rm naf alembic upgrade head
```

The command reads `NAF_DATABASE_URL` from the environment the compose file already
provides, so no DSN is stored in the image or in `alembic.ini`.

## Exposure boundary

The API has no authentication layer of its own, because it is built for a
single private user: it creates subscriptions, triggers outbound downloads, and
generates reports. Its only guard is the edge proxy, so the API must never be
published directly.

- The API is published on the loopback interface only. Publishing port 8000 on
  any other interface bypasses the proxy and is forbidden.
- The proxy terminates HTTP Basic authentication on the only published port;
  every path except `/health` answers `401` without credentials.
- Any other exposure still requires an authentication layer and remains a
  separate decision, not a configuration tweak.
- The reader keeps its own administrator credentials and is not the
  complement's concern.
- The rule applies to every environment, including a test one. A test server
  reachable from the internet is exposed too, and Basic auth over plain HTTP
  sends the password in clear: TLS or a private network is required before this
  counts as more than a test exposure.

## Backups

The databases and the generated audio are backed up on the host, not by the
service. The deployment inventory (`REMOTE.md`) records the host paths; the
procedure is the same everywhere:

1. `pg_dump` each database from inside its container (`naf` and `miniflux`), gzip
   the dump, and keep it outside the checkout.
2. Archive the `naf-audio` volume, which holds the immutable report audio.
3. Delete archives older than seven days.
4. Run it daily from cron and check the archive sizes, not only the exit code.

A restore is: stop `naf`, restore the NAF dump into an empty database, restore
the audio archive into the volume, start `naf`, and verify `/health` plus one
report with its audio. The reader database is restored the same way, before
`miniflux` starts.

## PostgreSQL 18

The database images are `postgres:18-alpine` and mount the volume at
`/var/lib/postgresql`, not at its `data` subdirectory: the 18 image keeps its
cluster in a versioned directory under the parent so `pg_upgrade --link` can
cross mount points later.

A major upgrade is a dump and restore, not a volume swap: dump both databases
with `pg_dump`, stop the stack, remove the old volumes, start the new major, and
restore the dumps before starting Miniflux and NAF. The 2026-11-25 upgrade from
17 to 18 followed that path with the dumps kept under `naf-backups/pre-pg18-*`.

## Persistent storage

| Volume | Mount | Content | Inviolable |
| --- | --- | --- | --- |
| `naf-db` | `/var/lib/postgresql/data` | NAF PostgreSQL data | Yes |
| `naf-audio` | `/data/audio` | Generated audio assets | Yes |
| `miniflux-db` | `/var/lib/postgresql/data` | Reader PostgreSQL data | Yes, owned by the reader |
| `miniflux-data` | `/var/lib/miniflux` | Reader state | Yes, owned by the reader |

Container-internal storage is prohibited: every durable path is a named volume
or an explicit host path. Existing volumes must never be unmounted, reformatted,
or recreated.

## Container image

- Multi-stage build (`Dockerfile`): builder installs the locked environment,
  runtime copies only `.venv` and `src/`.
- Runs as `nobody`; no secrets are baked into the image.
- Base image pinned to `python:3.14-slim`; `:latest` is never used.
- `HEALTHCHECK` calls `GET /health`.
- Builds and pushes happen only in CI/CD. Never build an image manually.

## Environment flow

| Environment | Platform | Manifest | Image tag |
| --- | --- | --- | --- |
| Development | Docker Compose | `deploy/compose/docker-compose.yml` | `dev-<identifier>` |
| QA | Recorded in `REMOTE.md` | `deploy/qa/` | `qa-<identifier>` |
| Review | Recorded in `REMOTE.md` | `deploy/rev/` | `rev-<identifier>` |
| Production | Recorded in `REMOTE.md` | `deploy/prod/` | approved release tag |

Every variable each environment needs is declared with its purpose in
`env.dev`, `env.qa`, `env.rev`, and `env.prod`. Values are supplied by CI/CD
or `REMOTE.md`; they are never committed.

## Zero-destruction update procedure

Absolute prohibitions during any test run or deployment:

- `docker compose down -v`
- `docker volume rm`, `docker volume prune`
- `dropdb`, `DROP DATABASE`, `DROP SCHEMA`
- blanket restarts that tear down the database or sibling services

Update a single service:

```bash
docker compose up -d --no-deps naf
```

## Migrations

- Alembic; revisions live in `src/app/db/migrations/versions`.
- The database URL comes from `NAF_DATABASE_URL` through application settings;
  it is never hardcoded in `alembic.ini`.
- Every migration defines both `upgrade()` and `downgrade()`.
- Apply forward only in deployed environments: `uv run alembic upgrade head`.
- Roll back one revision with `uv run alembic downgrade -1` only when the failed
  release included a migration.
- An applied revision is never edited; add a new one.

The initial migration is `435254b79450` (complement schema). Verify with
`uv run alembic heads`.

## Health verification

```bash
curl -fsS "$NAF_BASE_URL/health"
curl -fsS "$NAF_BASE_URL/api/v1/health/ready"
curl -fsS "$NAF_MINIFLUX_URL/healthcheck"
curl -fsS "https://<service>.apulab.info/health"
```

- `/health` is a liveness probe: it answers 200 as long as the process is up and
  never touches a dependency.
- `/api/v1/health/ready` is the readiness probe: it verifies PostgreSQL and the
  Miniflux API, returns 200 when both respond, and 503 with a per-dependency
  breakdown when either fails. A load balancer should route on this endpoint.
- Miniflux's `/healthcheck` returns 200 with body `OK`.
- The proxy answers `200` on `/health` with credentials and `401` without them;
  `<proxy-user>` is the user created in the password file.

A liveness 200 is a smoke check only and does not replace endpoint-level tests.

## Rollback

1. Re-deploy the previous immutable image tag.
2. Run `uv run alembic downgrade -1` only if the failed release added a
   migration.
3. Verify `/health`.
4. Record the incident and open an issue labeled `priority::critical`.

## Timezone and cost

`NAF_DISPLAY_TIMEZONE` only affects what the interface prints; every stored
instant and every API payload stays in UTC, so a report never depends on where
it is read. The cost shown on an edition is computed from the provider usage and
the two configured prices; with the prices at zero the tokens are still recorded
and the cost reads zero.

## Test boundaries

Unit and contract tests run locally. Any test that needs a real database, a
live Miniflux instance, or a container runtime runs on the designated remote
test server recorded in `REMOTE.md`. No database or cache is installed on the
local workstation.

## Glossary

| Term | Definition |
| --- | --- |
| Provenance | Source identifiers kept with every entry |
| Surgical update | Restarting one service with `--no-deps`, leaving data intact |
| Immutable tag | Image tag never reused once published |
| Smoke check | Liveness call that does not replace functional tests |
| Zero destruction | Prohibition on commands that can remove volumes or schemas |
| Edge proxy | nginx that authenticates and forwards to the API; the only public surface |
| Retention window | 90 days after an entry is read before the reader archives it |
| Tombstone | Reader record that stops an archived entry from being re-imported |

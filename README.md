# deploy-orchestration

`deploy-orchestration` defines the deployed state of Astrea-EIP environments.
It owns environment configuration, validation, and promotion workflows.

## What belongs here

This repository owns:

- environment files for `preprod` and `prod`
- validation scripts for deployed versions
- promotion workflows between environments
- repository-local orchestration documentation

This repository does not own:

- application business logic
- frontend, mobile, backend, or engine feature code
- central contribution rules

## Local development

Use the validation tooling when changing environment files.

```bash
python scripts/validate_env.py environments/preprod.yml
python scripts/validate_env.py environments/prod.yml
```

For each service, the script checks that the version tag exists in the
service repository and that the matching image is published on GHCR
(`app-web` -> `app-web`, `api-back` -> `api-back`, `core-moteur` ->
`graphhopper`; `app-mobile` has no image, only its tag is checked). The
packages are private: set `GHCR_TOKEN` to a token with `read:packages` (for
example `GHCR_TOKEN=$(gh auth token)` if your `gh` login has that scope).
`--skip-images` only checks the tags. `--allow-denied` turns a refused access
into a warning; a missing image still fails. The CI uses it for preprod until
this repository can read the packages (package settings, "Manage Actions
access"), and skips the images for prod until its first promotion: `v0.1.0` was
never published.

The script has unit tests (simulated GitHub and GHCR answers, no network):

```bash
python -m unittest discover tests
```

## Running the whole stack locally

`docker-compose.yml` starts the full Astrea stack in one command: MongoDB,
the GraphHopper routing engine, `api-back`, and `app-web`.

Prerequisites:

- Docker and Docker Compose installed.
- All six Astrea-EIP repositories cloned as siblings under the same parent
  directory (`docker-compose.yml` builds each service from `../<repo>`).
- A one-time manual step: download an OSM extract covering your test area
  (for example the Pays-de-la-Loire extract from
  [Geofabrik](https://download.geofabrik.de/), consistent with Epitech
  Nantes) and place it at `data/map.osm.pbf`. This file is intentionally not
  committed (too large) and GraphHopper will not start without it.

```bash
docker compose up --build
```

Exposed ports: `app-web` on `4200`, `api-back` on `5217` (Swagger at
`/swagger`), GraphHopper on `8989`, MongoDB on `27017`.

To check everything actually started correctly:

```bash
curl http://localhost:8989/health   # -> OK
curl -I http://localhost:5217/swagger/index.html   # -> 200
curl -I http://localhost:4200/                      # -> 200
```

To stop and remove everything (containers, network, MongoDB volume):

```bash
docker compose down -v
```

This is for local development/demo purposes. It's separate from `api-back`'s
own `docker-compose.yml`, which only starts a disposable MongoDB for backend-only
development — see `api-back/CONTRIBUTING.md`.

### Running from published images

`app-web`, `api-back`, and `core-moteur` (GraphHopper) each publish a
production image to GHCR on every version tag (see each repo's
`.github/workflows/publish-image.yml`). `docker-compose.prod.yml` runs the
whole stack from those images instead of building from source — this is
what a real deployment (preprod/prod) will use.

```bash
docker login ghcr.io -u <your-github-username>   # once, packages are private
python scripts/render_env.py environments/preprod.yml > .env
# once per server, see "Token signing key" below
docker compose -f docker-compose.prod.yml --env-file .env up -d
```

`docker-compose.prod.yml` needs Docker Compose 2.24 or later and a
`.env.secrets` file next to it; it does not start without that file. To try
the published images on your own machine, copy `.env.secrets.example` to
`.env.secrets` and fill in a key as described below.

The GraphHopper image is self-contained: it embeds the configuration, the
custom models and the pre-built routing graph. Nothing else is needed on the
host: no `core-moteur` clone, no OSM file, no import at startup. GraphHopper
is not published on the host; only `api-back` reaches it on the Compose
network (use `docker compose exec` to query it for debugging). Its memory is
capped (`mem_limit: 1424m`, `-Xmx1024m -XX:+UseSerialGC`).

The health checks above are for the local stack only. Here `api-back` runs in
Production, so Swagger is not served (`/swagger` answers `404`), and
GraphHopper's `/health` on `8989` is not reachable from the host. Check with:

```bash
curl -s -o /dev/null -w '%{http_code}\n' http://localhost:5217/v0/auth/anonymous   # -> 202
curl -I http://localhost:4200/                                                     # -> 200
```

These checks only show that each service answers on its own port:

- A `200` from `app-web` does not prove that the web app reaches the API.
  `app-web` `v0.3.1`, the version in preprod, does not call it. Later versions
  are published as production builds, where `apiUrl` is empty
  (`src/environments/environment.prod.ts`), and their nginx does not relay
  `/v0`: a `GET` on `/v0/...` on port `4200` returns the web page (`200`, HTML)
  instead of reaching `api-back`.
- A `202` from `api-back` does not prove that it reaches MongoDB or GraphHopper:
  this route uses neither.

Stop with `docker compose -f docker-compose.prod.yml down -v`.

Still plain Docker Compose — no Kubernetes or Terraform at this team's scale.
Remaining work before a real server deployment: a reverse proxy (Caddy) for
HTTPS (then also set `AuthRateLimit__TrustedProxies__0` to its address on
`api-back` `v0.10.0` or later, so that sign-in limits apply per user and not to
the proxy), and the SSH-based deploy workflow itself (see
`deploy-orchestration#34`).

#### Preparing a server

A fresh Ubuntu 24.04 server (Docker, Compose, `deploy` user, members' SSH
keys, firewall, deployment directory) is prepared with the Ansible playbook
in `ansible/`. See [`docs/server-setup.md`](docs/server-setup.md).

#### `.env` and secrets

`scripts/render_env.py` only ever writes deployed **version tags** — the
same values already committed in `environments/*.yml`, so this `.env` holds
nothing sensitive. It stays untracked (see `.gitignore`) purely because it's
a generated file, not because of its content.

Real secrets on a server (the token signing key today; later database
credentials, a GHCR pull token, etc. — see `deploy-orchestration#34`) go in a
**separate** file from this one, `.env.secrets`, written once by hand on the
server, never generated by a script, `chmod 600`, owned only by the deploy
user. Prefer GitHub Environment secrets for anything the deploy workflow
itself needs at deploy time, so it never sits on disk between deployments.

#### Token signing key

`api-back` signs its access tokens (anonymous and account tokens) with
`Jwt__SigningKey`. Without it, the API picks a random key and logs
`Jwt:SigningKey is not set`: every restart or new version then signs everyone
out. Preprod and prod each need their own stable key.

This needs `api-back` `v0.7.0` or later. Earlier versions, including `v0.3.1`
and `v0.1.0`, ignore the key and log nothing about it: every restart signs
everyone out. Check the version in `environments/<env>.yml`; the checks below
only make sense with a recent enough one.

Compose only checks that `.env.secrets` exists: with an empty `Jwt__SigningKey`,
the stack starts and the API uses a random key; with a key shorter than 32
characters, the container runs but requests fail with `500`. Run the checks
below after every first start.

On each server, once, as the deploy user, from this repository's directory:

```bash
umask 077
[ -f .env.secrets ] || printf 'Jwt__SigningKey=%s\n' "$(openssl rand -base64 48)" > .env.secrets
chmod 600 .env.secrets
```

The command keeps an existing `.env.secrets` (to change the key, see
"Rotation").

- Use a different key for preprod and prod, and never reuse one across them.
- Never commit the key, paste it in an issue or a chat, or print it in a
  workflow log. `.env.secrets` is ignored by git.
- Check after `up -d`, in this order (the API only reads the key, and logs the
  warning, at its first request):

  ```bash
  curl -s http://localhost:5217/v0/auth/anonymous   # -> a token; copy it
  docker compose -f docker-compose.prod.yml logs api-back | grep SigningKey   # -> nothing
  docker compose -f docker-compose.prod.yml restart api-back
  # wait a few seconds; /v0/check is not a real route: 404 = token accepted, 401 = refused
  curl -s -o /dev/null -w '%{http_code}\n' -H 'access-token: <token>' http://localhost:5217/v0/check   # -> 404
  ```
- Once the deploy workflow exists (`deploy-orchestration#34`), it can write this
  file from a GitHub Environment secret instead (one secret per environment).

**Rotation.** Changing the key invalidates every token already issued: all
users are signed out and the apps fetch a new token. Rotate only when the key
may have leaked, or as a planned operation: replace the value in `.env.secrets`
with a new one (`openssl rand -base64 48`), then
`docker compose -f docker-compose.prod.yml up -d api-back`.

The local `docker-compose.yml` does not need a key: the API prints the warning
above at its first request and tokens last until it restarts.

## Rules

- Use `version` everywhere for deployed references.
- Do not introduce `ref`.
- All changes must go through pull requests.
- `prod` changes must stay traceable to validated preprod state.

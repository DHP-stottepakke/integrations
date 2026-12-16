# integrations for Norwegian DSW KM

A collection of small integration services for the Norwegian DSW knowledge model.
Each integration lives in its own folder under [`services/`](services/). In production
they all run in one Gunicorn process on one port, routed by path through
[`services/gateway.py`](services/gateway.py):

| Path | Service |
| --- | --- |
| `/rek/*` | rek-search |
| everything else (`/policies/search`, `/health`, `/config`) | policy-search |

## Layout

```text
integrations/
├── .github/workflows/
│   └── release.yml                # CD: test + build + publish a release on push to main
└── services/
    ├── gateway.py                 # single WSGI entry point, routes by path prefix
    ├── policy-search/             # the policy search API (Flask + Gunicorn)
    │   ├── search.py
    │   ├── wsgi.py
    │   ├── policies.json
    │   └── requirements.txt
    └── rek-search/                # REK prosjektregister proxy (stdlib WSGI + Gunicorn)
        ├── rek_proxy.py
        └── requirements.txt
```

## policy-search

A Flask app that serves a search API over `policies.json`. Endpoints: `/policies/search?q=...`, `/health`, `/config`.

Run locally:

```sh
cd services/policy-search
pip install -r requirements.txt
gunicorn --bind 127.0.0.1:5000 wsgi:application
curl 'http://127.0.0.1:5000/policies/search?q=university'
```

## rek-search

A proxy that makes the [REK prosjektregister](https://rekportalen.no/#/prosjektbibliotek/prosjektregister2)
searchable from a DSW **API integration** question. It is a stdlib-only WSGI app with
no dependencies of its own.

REK's search (`POST /rest/public/search`) needs a session cookie and an `X-CSRFToken`
header (plus `Origin`/`Referer`) from an earlier GET, and both expire with the session.
DSW sends one fixed request per search, so it cannot do this handshake. The proxy
does it, refreshes the session every 10 minutes or on a 401/403, and returns flat JSON.

| Endpoint | Returns |
| --- | --- |
| `GET /rek/search?q=HIPEC` | `{"total": 4, "truncated": false, "items": [...]}` |
| `GET /rek/project/<internalId>` | all detail fields (purpose, project type, dates, funding, …) |
| `GET /rek/health` | `{"status": "ok"}` |

Each search item has `applicationNumber`, `title`, `projectLeader`,
`coordinatingInstitution`, `institutions`, `status`, `applicationType`, `finalReport`,
`applicationId`, `internalId` and `detailUrl`. REK returns at most 200 hits per search
(`truncated: true` when there are more), and nothing for an empty query.
Users can search by free text, REK number (`2016/2240`), project leader or institution.

Run locally:

```sh
cd services/rek-search
python3 rek_proxy.py --port 8080          # no dependencies needed for local dev
curl 'http://127.0.0.1:8080/rek/search?q=HIPEC'
```

### DSW integration settings

Knowledge model editor → Integrations → Type: **API**

- **Name:** REK prosjektregister
- **Secrets:** `rekProxyUrl` = `https://<your-integrations-host>` (no trailing slash)
- **Request:** `GET {{ secrets.rekProxyUrl }}/rek/search?q={{ q }}`
- **Request headers:** `Accept: application/json`
- **Allow Empty Search:** off
- **Allow Custom Reply:** your choice (off = users must pick a registered project)
- **Response List Field:** `items`
- **Response Item Template:**

  ```text
  **{{ item.applicationNumber }}** – {{ item.title }}
  {{ item.projectLeader }} · {{ item.coordinatingInstitution }} · {{ item.status }}
  ```

- **Response Item Template for Selection:** `{{ item.applicationNumber }} – {{ item.title }}`
- **Item URL / ID:** REK has no public per-project page URL, so store the REK number
  (`item.applicationNumber`) as the identifier. If you want a link, use
  `{{ secrets.rekProxyUrl }}/rek/project/{{ item.internalId }}`.

## Running everything as in production

```sh
cd services
pip install -r policy-search/requirements.txt -r rek-search/requirements.txt   # Flask + gunicorn
gunicorn --bind 127.0.0.1:8000 gateway:application
curl 'http://127.0.0.1:8000/policies/search?q=university'
curl 'http://127.0.0.1:8000/rek/search?q=HIPEC'
```

## Deployment (CD)

This repo contains no deployment code and no server credentials. The servers (an nginx
proxy and the app VM on NREC) are provisioned and configured by the separate
**nrec-ansible** repository, which also holds the systemd units and the proxy config.

Delivery is pull-based:

1. On every push to `main` that touches `services/` (or when run manually),
   [`.github/workflows/release.yml`](.github/workflows/release.yml) locks the
   dependencies with hashes (`requirements.lock`), installs them, smoke-tests
   `gateway.application`, and publishes a GitHub release `r<YYYYMMDD>-<sha>` with
   `integrations-<tag>.tar.gz` and its `.sha256`.
2. Within about 5 minutes, a systemd timer on the app VM picks up the latest release.
   It checks the checksum, installs into a fresh venv, switches over, and checks
   `/health` and `/rek/health`. If a check fails, it rolls back to the previous release.

Dependency changes in any `services/*/requirements.txt` are picked up automatically.
Nothing needs to be installed on the server by hand.

To roll back or pin a version: on the app VM run
`sudo -u integrations-deploy integrations-update --to <tag>`, or set
`integrations_release: <tag>` in nrec-ansible and re-run it with `--tags app`. A
pinned tag stops the timer from moving forward. Set it back to `latest` to resume.

## Adding a new integration

1. Create `services/<name>/` with a WSGI app that serves its endpoints under its own
   path prefix (e.g. `/<name>/...`), plus a `requirements.txt`. Prefer the stdlib.
2. Mount it in [`services/gateway.py`](services/gateway.py): add its folder to the
   `sys.path` loop, import it, and add `("/<name>", app)` to `ROUTES`.
3. Add its dependencies to its `requirements.txt`. Then push. The release workflow
   locks and ships them, and the server needs no changes.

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
│   └── deploy.yml                 # CD: sync + restart on push to main
├── deploy/
│   ├── integrations.service       # systemd unit (source of truth)
│   └── DEPLOY.md                  # one-time server setup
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

On every push to `main` that touches `services/` or `deploy/`, or when run manually,
[`.github/workflows/deploy.yml`](.github/workflows/deploy.yml):

1. logs in to the server over SSH with a dedicated key,
2. `rsync`s `services/` to `/opt/integrations/services/` and `deploy/` to
   `/opt/integrations/deploy/`, and
3. restarts the systemd unit `integrations` (which runs as `www-data`).

Required GitHub secrets: `DEPLOY_HOST`, `DEPLOY_USER`, `DEPLOY_SSH_KEY`. The
one-time server setup is in [deploy/DEPLOY.md](deploy/DEPLOY.md). Server-only `.env`
files are never synced. `requirements.txt` changes are synced but not installed, so
re-run `pip install` on the server when they change.

## Adding a new integration

1. Create `services/<name>/` with a WSGI app that serves its endpoints under its own
   path prefix (e.g. `/<name>/...`), plus a `requirements.txt`. Prefer the stdlib.
2. Mount it in [`services/gateway.py`](services/gateway.py): add its folder to the
   `sys.path` loop, import it, and add `("/<name>", app)` to `ROUTES`.
3. If it has new dependencies, `pip install` them on the server. Then push; CD and
   the systemd unit need no changes.

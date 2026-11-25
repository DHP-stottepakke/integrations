#!/usr/bin/env python3
"""Small proxy that makes the REK project register (prosjektregister) searchable
from a DSW "API" integration question.

The REK search endpoint (POST /rest/public/search) needs a session cookie and an
X-CSRFToken header obtained from a previous GET. DSW sends exactly one request per
search, so this proxy performs the handshake and returns a flat JSON list.

Endpoints:
  GET /rek/search?q=<text>      -> {"total": n, "truncated": bool, "items": [...]}
  GET /rek/project/<internalId> -> full detail record (all fields on the "details" page)
  GET /rek/health

Production:  mounted at /rek by services/gateway.py (see deploy/integrations.service)
Local dev:   python3 rek_proxy.py --port 8080
Only dependency is gunicorn; the app itself is stdlib-only WSGI (Python 3.8+).
"""
import argparse
import http.cookiejar
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http import HTTPStatus

ORIGIN = "https://soknad.rekportalen.no"
BASE = f"{ORIGIN}/rest"
PUBLIC_SEARCH_ID = "84688964"          # "Prosjektbibliotek" public search used by #/prosjektbibliotek/prosjektregister2
SESSION_TTL = 600                      # seconds before we refresh cookie + CSRF token
# Per-socket-operation timeouts. Worst case per search is 2 handshakes + 2 POSTs
# = 2*(15+25) = 80s, which stays under gunicorn --timeout and nginx proxy_read_timeout (120s).
HANDSHAKE_TIMEOUT = 15
SEARCH_TIMEOUT = 25
USER_AGENT = "dsw-rek-proxy/1.0"
PREFIX = "/rek"                        # all endpoints are served under /rek/...

# REK rejects the CSRF check (403, x-csrftoken-fail: X1) without Origin/Referer.
COMMON_HEADERS = {
    "Accept": "application/json",
    "Origin": ORIGIN,
    "Referer": f"{ORIGIN}/",
    "User-Agent": USER_AGENT,
}

# list columns returned by the search (positional cells) -> friendly keys
LIST_KEYS = {
    "TargetTask.ApplicationNumber": "applicationNumber",
    "Task.Description": "title",
    "Target.Role(TASKPL).Entity.FullNameReversed": "projectLeader",
    "Target.Role(ORGCONTRACTOR).Organization.OrgName": "coordinatingInstitution",
    "Task.Role(ORGCOLLAB).Organization.OrgNameList": "institutions",
    "PrimaryProcessStatus.title": "status",
    "TaskProject.Title": "applicationType",
    "DataObject(FMS).Finalized.MainAttachment": "finalReport",
}
DETAIL_KEYS = {
    "TaskProject.Title": "applicationType",
    "TargetTask.ApplicationNumber": "applicationNumber",
    "TargetTask.Taskid": "applicationId",
    "Task.Description": "title",
    "Target.TypeHasField.soknad_prosjekttittelvitenskapeligtittel": "scientificTitle",
    "Target.Role(TASKPL).Entity.FullName": "projectLeader",
    "Target.Role(ORGCONTRACTOR).Organization.OrgName": "coordinatingInstitution",
    "Target.Role(ORGCOLLAB).Organization.OrgNameList": "institutions",
    "Target.Role(ORGCOLLABFOREIGN).Organization.OrgNameList": "collaboratingInstitutions",
    "Target.TypeHasField.soknad_prosjektbeskrivelse": "purpose",
    "Target.TypeHasField.soknad_klassifisering": "projectType",
    "Target.TypeHasField.soknad_typerstudier": "studyType",
    "PrimaryProcessStatus.title": "status",
    "TargetTask.EstimatedStartDateCurrent": "startDate",
    "TargetTask.EstimatedEndDateApplied": "plannedEndDate",
    "ProcessInst.TypeHasField.dato_sluttmeldinggodkjent": "finalReportDate",
    "DataObject(FMS).Finalized.MainAttachment": "finalReport",
    "Target.TypeHasField.soknad_forskepahumantbiologiskmaterialejanei": "biologicalMaterial",
    "Target.TypeHasField.soknad_nyttbiologiskmaterialelagresinyspesifikkbiobank": "projectSpecificBiobank",
    "Target.TypeHasField.soknad_finansieringskilder": "funding",
    "Target.Role(ORGADV).Organization.OrgName": "handlingCommittee",
}


def _rows(data):
    return [row for g in data.get("resultGroups") or [] for row in g.get("rows") or []]


def _row_to_dict(cols, row):
    return {k: (cell.get("displayValue") or "") for k, cell in zip(cols, row.get("cells") or [])}


class RekClient:
    def __init__(self):
        self._lock = threading.Lock()
        self._opener = None
        self._token = None
        self._ts = 0.0

    def _new_session(self):
        jar = http.cookiejar.CookieJar()
        opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        req = urllib.request.Request(f"{BASE}/public/publicsearch/{PUBLIC_SEARCH_ID}",
                                     headers=COMMON_HEADERS)
        with opener.open(req, timeout=HANDSHAKE_TIMEOUT) as r:
            token = r.headers.get("X-CSRFToken-Init")
            r.read()
        if not token:
            raise RuntimeError("REK did not return an X-CSRFToken-Init header")
        self._opener, self._token, self._ts = opener, token, time.time()

    def _session(self, stale_token=None):
        """Return (opener, token). Pass the token that just failed to force a refresh;
        if another thread already replaced it, the fresh session is reused."""
        with self._lock:
            expired = not self._opener or time.time() - self._ts > SESSION_TTL
            if expired or (stale_token is not None and stale_token == self._token):
                self._new_session()
            return self._opener, self._token

    def search(self, q):
        q = (q or "").strip()
        if not q:  # REK returns 0 hits for an empty search anyway; skip the round trip
            return {"total": 0, "truncated": False, "items": []}
        terms = [{"term": {"title": "Fritekstsøk", "reference": "special.digest"},
                  "operator": "ILIKE", "termValue": {"value": q}}]
        body = json.dumps({"publicSearchId": PUBLIC_SEARCH_ID, "terms": terms}).encode()
        data, token = None, None
        for attempt in (0, 1):
            opener, token = self._session(stale_token=token if attempt == 1 else None)
            req = urllib.request.Request(f"{BASE}/public/search", data=body, method="POST", headers={
                **COMMON_HEADERS,
                "Content-Type": "application/json",
                "X-CSRFToken": token,
                "X-Requested-With": "XMLHttpRequest"})
            try:
                with opener.open(req, timeout=SEARCH_TIMEOUT) as r:
                    data = json.load(r)
                break
            except urllib.error.HTTPError as e:
                if e.code in (401, 403) and attempt == 0:
                    continue  # session/token expired: refresh once and retry
                raise
        cols = [LIST_KEYS.get(c.get("reference"), c.get("reference")) for c in data.get("columns") or []]
        items = []
        for row in _rows(data):
            item = _row_to_dict(cols, row)
            item["applicationId"] = row.get("id")
            item["internalId"] = row.get("internalId")
            item["detailUrl"] = f"{BASE}/public/search/{PUBLIC_SEARCH_ID}/row/{row.get('internalId')}"
            items.append(item)
        actual = max(data.get("actualNumberOfHits") or 0, len(items))
        return {"total": actual,
                "truncated": len(items) < actual,
                "items": items}

    def detail(self, internal_id):
        url = f"{BASE}/public/search/{PUBLIC_SEARCH_ID}/row/{internal_id}"
        req = urllib.request.Request(url, headers=COMMON_HEADERS)
        with urllib.request.urlopen(req, timeout=SEARCH_TIMEOUT) as r:
            data = json.load(r)
        rows = _rows(data)
        if not rows:
            return None
        cols = [DETAIL_KEYS.get(c.get("reference"), c.get("reference")) for c in data.get("columns") or []]
        out = _row_to_dict(cols, rows[0])
        out["internalId"] = internal_id
        return out


CLIENT = RekClient()


def _json(start_response, code, obj):
    body = json.dumps(obj, ensure_ascii=False).encode()
    start_response(f"{code} {HTTPStatus(code).phrase}", [
        ("Content-Type", "application/json; charset=utf-8"),
        ("Access-Control-Allow-Origin", "*"),
        ("Content-Length", str(len(body))),
    ])
    return [body]


def application(environ, start_response):
    """WSGI entry point (gunicorn rek_proxy:application)."""
    if environ.get("REQUEST_METHOD") not in ("GET", "HEAD"):
        return _json(start_response, 405, {"error": "only GET is supported"})
    path = (environ.get("PATH_INFO") or "/").rstrip("/")
    try:
        if path == f"{PREFIX}/search":
            q = urllib.parse.parse_qs(environ.get("QUERY_STRING", "")).get("q", [""])[0]
            return _json(start_response, 200, CLIENT.search(q))
        if path.startswith(f"{PREFIX}/project/"):
            raw = path[len(f"{PREFIX}/project/"):]
            if not (raw.isascii() and raw.isdigit()):
                return _json(start_response, 400, {"error": "internalId must be numeric"})
            d = CLIENT.detail(int(raw))
            return _json(start_response, 200 if d else 404, d or {"error": "not found"})
        if path == f"{PREFIX}/health":
            return _json(start_response, 200, {"status": "ok"})
        return _json(start_response, 404, {"error": f"use {PREFIX}/search?q=... or {PREFIX}/project/<internalId>"})
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return _json(start_response, 404, {"error": "not found"})
        return _json(start_response, 502, {"error": f"REK returned HTTP {e.code}"})
    except Exception as e:  # surface upstream errors to DSW's test panel
        return _json(start_response, 502, {"error": str(e)})


if __name__ == "__main__":
    # Local development only; production runs under gunicorn.
    from wsgiref.simple_server import make_server
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8080)
    a = ap.parse_args()
    print(f"REK proxy on http://{a.host}:{a.port}{PREFIX}/search?q=...", flush=True)
    make_server(a.host, a.port, application).serve_forever()

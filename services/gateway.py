"""Single WSGI entry point that serves every integration from one port.

Requests are routed by path prefix; the prefix is kept, so each service sees
the same paths it would see when run on its own:

  /rek/...        -> services/rek-search   (rek_proxy.application)
  everything else -> services/policy-search (Flask app: /policies/search, /health, /config)

Run:  cd services && gunicorn gateway:application        (stdlib only, plus each service's deps)
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
for _svc in ("policy-search", "rek-search"):
    sys.path.insert(0, os.path.join(HERE, _svc))

import rek_proxy  # noqa: E402  (services/rek-search)
import wsgi as policy_search  # noqa: E402  (services/policy-search: loads .env in dev, then the Flask app)

# (prefix, app): first match wins. A prefix matches "/rek" and "/rek/...", not "/rekfoo".
ROUTES = [
    ("/rek", rek_proxy.application),
]
DEFAULT_APP = policy_search.application


def application(environ, start_response):
    path = environ.get("PATH_INFO") or "/"
    for prefix, app in ROUTES:
        if path == prefix or path.startswith(prefix + "/"):
            return app(environ, start_response)
    return DEFAULT_APP(environ, start_response)

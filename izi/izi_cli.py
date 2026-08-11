#!/usr/bin/env python3
"""
izi_cli.py — command-line client for the IZI.IS club-management platform
(the backend behind the izi-is.ru dashboard).

The izi-is.ru web app is a React/Apollo SPA that talks to a GraphQL API.
Authentication is e-mail + password + country code and returns a JWT
access token that is sent as `Authorization: Bearer <token>`.

The API is served from a small pool of interchangeable hosts. Note that
these hosts are *separate clusters with separate data* — an organization
that exists on one host may not exist on another, so the tool can search
across all of them.

Zero third-party dependencies — standard library only.

Usage examples
--------------
    # discovery — search a club by name across every org and every cluster
    python izi_cli.py find POLIGON

    # who am I
    python izi_cli.py whoami

    # list organizations (optionally filtered)
    python izi_cli.py orgs --search poligon

    # list clubs of an organization
    python izi_cli.py clubs <organizationId>

    # full details of a single club
    python izi_cli.py club <clubId>

    # run an arbitrary GraphQL document
    python izi_cli.py raw 'query{ userProfile{ id email superadmin } }'

Credentials
-----------
Read (in priority order) from CLI flags, then environment variables:
    IZI_EMAIL, IZI_PASSWORD, IZI_COUNTRY (default RU), IZI_HOST
A successful login caches the JWT under ~/.config/izi/token-<host>.json so
subsequent commands skip the login round-trip until the token expires.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #

# Known GraphQL hosts. They are tried in order for connectivity, and `find`
# sweeps all of them because each is an independent cluster/database.
HOSTS = [
    "https://ns.x.izi.is",
    "https://ns.izi-is.ru",
    "https://ns.sa.izi.is",
]

DEFAULT_COUNTRY = os.environ.get("IZI_COUNTRY", "RU")
CACHE_DIR = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "izi"


# --------------------------------------------------------------------------- #
# GraphQL operations (extracted from the production bundle)
# --------------------------------------------------------------------------- #

M_LOGIN = """
mutation LoginWithEmailPassword($email: EmailAddress!, $password: String!, $countryCode: CountryCode!) {
  loginWithEmailPassword(email: $email, password: $password, countryCode: $countryCode) {
    accessToken
    user { id email name }
    suggestPasswordSetup
  }
}
"""

Q_PROFILE = """
query GetCurrentUserProfile {
  userProfile { id email name phone superadmin }
}
"""

Q_ORGS = """
query GetOrganizations($limit: Int!, $offset: Int, $search: String) {
  organizations(limit: $limit, offset: $offset, search: $search) {
    items { id name myMembershipStatus createdAt updatedAt }
    totalCount
  }
}
"""

CLUB_FIELDS = """
fragment ClubBasicFields on Club {
  id name organizationId
  city address addressHint contactPhone countryCode
  currency timezone schedule description
  coordinates { lat lon }
  postpayEnabled hiddenFromMobile
  createdAt updatedAt
}
"""

Q_CRM_CLUBS = """
query GetCrmClubs($organizationId: ID!, $limit: Int, $offset: Int, $search: String) {
  crmClubs(organizationId: $organizationId, limit: $limit, offset: $offset, search: $search) {
    items { ...ClubBasicFields }
    totalCount
  }
}
""" + CLUB_FIELDS

Q_CLUB = """
query GetClub($id: ID!) {
  club(id: $id) { ...ClubBasicFields }
}
""" + CLUB_FIELDS


# --------------------------------------------------------------------------- #
# Low-level transport
# --------------------------------------------------------------------------- #

class IziError(RuntimeError):
    pass


def _post(host: str, query: str, variables: dict, token: str | None = None,
          timeout: int = 40) -> dict:
    url = host.rstrip("/")
    if not url.endswith("/graphql"):
        url += "/graphql"
    body = json.dumps({"query": query, "variables": variables}).encode()
    headers = {
        "content-type": "application/json",
        "accept": "application/graphql-response+json, application/json",
    }
    if token:
        headers["authorization"] = "Bearer " + token
    req = urllib.request.Request(url, data=body, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.load(resp)
    except urllib.error.HTTPError as e:
        raise IziError(f"HTTP {e.code} from {url}: {e.read()[:400].decode(errors='replace')}")
    except urllib.error.URLError as e:
        raise IziError(f"network error talking to {url}: {e.reason}")
    if payload.get("errors"):
        msgs = "; ".join(err.get("message", "?") for err in payload["errors"])
        raise IziError(f"GraphQL error from {url}: {msgs}")
    return payload["data"]


# --------------------------------------------------------------------------- #
# Auth / token cache
# --------------------------------------------------------------------------- #

def _host_slug(host: str) -> str:
    return host.replace("https://", "").replace("http://", "").replace("/", "_")


def _token_path(host: str) -> Path:
    return CACHE_DIR / f"token-{_host_slug(host)}.json"


def _jwt_exp(token: str) -> int:
    """Best-effort decode of the JWT `exp` claim (seconds since epoch)."""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return int(json.loads(base64.urlsafe_b64decode(payload)).get("exp", 0))
    except Exception:
        return 0


def _cached_token(host: str) -> str | None:
    path = _token_path(host)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
    except Exception:
        return None
    token = data.get("accessToken")
    if token and _jwt_exp(token) > time.time() + 60:
        return token
    return None


def _store_token(host: str, token: str) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = _token_path(host)
    path.write_text(json.dumps({"accessToken": token}))
    try:
        path.chmod(0o600)
    except OSError:
        pass


def login(host: str, email: str, password: str, country: str) -> str:
    data = _post(host, M_LOGIN,
                 {"email": email, "password": password, "countryCode": country})
    token = data["loginWithEmailPassword"]["accessToken"]
    _store_token(host, token)
    return token


def get_token(host: str, args) -> str:
    """Return a valid token, using the cache when possible."""
    if not getattr(args, "fresh", False):
        cached = _cached_token(host)
        if cached:
            return cached
    email = args.email or os.environ.get("IZI_EMAIL")
    password = args.password or os.environ.get("IZI_PASSWORD")
    if not email or not password:
        raise IziError("no credentials — set IZI_EMAIL / IZI_PASSWORD "
                       "or pass --email / --password")
    return login(host, email, password, args.country)


# --------------------------------------------------------------------------- #
# High-level helpers
# --------------------------------------------------------------------------- #

def iter_orgs(host: str, token: str, search: str | None = None, page: int = 100):
    offset = 0
    while True:
        data = _post(host, Q_ORGS, {"limit": page, "offset": offset, "search": search}, token)
        items = data["organizations"]["items"]
        for it in items:
            yield it
        offset += len(items)
        if len(items) < page or offset >= data["organizations"]["totalCount"]:
            break


def org_clubs(host: str, token: str, org_id: str, search: str | None = None):
    data = _post(host, Q_CRM_CLUBS,
                 {"organizationId": org_id, "limit": 200, "offset": 0, "search": search}, token)
    return data["crmClubs"]["items"]


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #

def _pick_hosts(args) -> list[str]:
    if args.host:
        return [args.host]
    if os.environ.get("IZI_HOST"):
        return [os.environ["IZI_HOST"]]
    return HOSTS


def _out(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def cmd_whoami(args):
    for host in _pick_hosts(args):
        try:
            token = get_token(host, args)
            data = _post(host, Q_PROFILE, {}, token)
            _out({"host": host, **data["userProfile"]})
        except IziError as e:
            print(f"# {host}: {e}", file=sys.stderr)


def cmd_orgs(args):
    for host in _pick_hosts(args):
        try:
            token = get_token(host, args)
            orgs = list(iter_orgs(host, token, args.search))
            _out({"host": host, "count": len(orgs), "organizations": orgs})
        except IziError as e:
            print(f"# {host}: {e}", file=sys.stderr)


def cmd_clubs(args):
    host = _pick_hosts(args)[0]
    token = get_token(host, args)
    clubs = org_clubs(host, token, args.organization_id, args.search)
    _out({"host": host, "organizationId": args.organization_id,
          "count": len(clubs), "clubs": clubs})


def cmd_club(args):
    host = _pick_hosts(args)[0]
    token = get_token(host, args)
    data = _post(host, Q_CLUB, {"id": args.club_id}, token)
    _out({"host": host, "club": data["club"]})


def cmd_find(args):
    """Search every organization on every cluster for a club by name."""
    needle = args.name.lower()
    matches = []
    for host in _pick_hosts(args):
        try:
            token = get_token(host, args)
        except IziError as e:
            print(f"# {host}: {e}", file=sys.stderr)
            continue
        for org in iter_orgs(host, token):
            try:
                clubs = org_clubs(host, token, org["id"], args.name)
            except IziError as e:
                print(f"# {host} org {org['name']}: {e}", file=sys.stderr)
                continue
            for club in clubs:
                if needle in (club.get("name") or "").lower():
                    matches.append({
                        "host": host,
                        "organization": {"id": org["id"], "name": org["name"]},
                        "club": club,
                    })
    _out({"query": args.name, "matches": matches, "count": len(matches)})


def cmd_login(args):
    host = _pick_hosts(args)[0]
    email = args.email or os.environ.get("IZI_EMAIL")
    password = args.password or os.environ.get("IZI_PASSWORD")
    if not email or not password:
        raise IziError("provide --email/--password or IZI_EMAIL/IZI_PASSWORD")
    token = login(host, email, password, args.country)
    _out({"host": host, "cached": str(_token_path(host)),
          "expiresAt": _jwt_exp(token), "accessToken": token})


def cmd_raw(args):
    host = _pick_hosts(args)[0]
    token = get_token(host, args)
    variables = json.loads(args.variables) if args.variables else {}
    data = _post(host, args.document, variables, token)
    _out(data)


# --------------------------------------------------------------------------- #
# CLI wiring
# --------------------------------------------------------------------------- #

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="izi_cli.py",
        description="CLI client for the IZI.IS (izi-is.ru) club-management GraphQL API.")
    p.add_argument("--email", help="login e-mail (or env IZI_EMAIL)")
    p.add_argument("--password", help="login password (or env IZI_PASSWORD)")
    p.add_argument("--country", default=DEFAULT_COUNTRY,
                   help="ISO country code for login (default %(default)s / env IZI_COUNTRY)")
    p.add_argument("--host", help="force a single GraphQL host (or env IZI_HOST)")
    p.add_argument("--fresh", action="store_true",
                   help="ignore cached token and log in again")

    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("login", help="authenticate and cache a token").set_defaults(func=cmd_login)
    sub.add_parser("whoami", help="show the current user profile").set_defaults(func=cmd_whoami)

    sp = sub.add_parser("orgs", help="list organizations")
    sp.add_argument("--search", help="filter by name")
    sp.set_defaults(func=cmd_orgs)

    sp = sub.add_parser("clubs", help="list clubs of an organization")
    sp.add_argument("organization_id")
    sp.add_argument("--search", help="filter by club name")
    sp.set_defaults(func=cmd_clubs)

    sp = sub.add_parser("club", help="show full details of one club")
    sp.add_argument("club_id")
    sp.set_defaults(func=cmd_club)

    sp = sub.add_parser("find", help="search a club by name across all orgs and clusters")
    sp.add_argument("name")
    sp.set_defaults(func=cmd_find)

    sp = sub.add_parser("raw", help="run an arbitrary GraphQL document (must be a *named* operation)")
    sp.add_argument("document")
    sp.add_argument("--variables", help="JSON object of variables")
    sp.set_defaults(func=cmd_raw)

    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        args.func(args)
    except IziError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

# izi_cli — CLI client for IZI.IS (izi-is.ru)

A zero-dependency Python client for the **IZI.IS** club-management platform —
the GraphQL backend behind the `izi-is.ru` dashboard (a white-label front-end
for gaming / internet-cafe clubs, layered on top of iCafeCloud).

Built so that working with the platform from the terminal is quick and
scriptable: log in once, then list organizations, list/inspect clubs, or run
any GraphQL operation.

## Requirements

Python 3.9+ (standard library only — no `pip install` needed).

## Credentials

Provide credentials via environment variables (recommended) or flags:

```bash
export IZI_EMAIL="you@example.com"
export IZI_PASSWORD="••••••••"
export IZI_COUNTRY="RU"          # ISO country code used at login (default RU)
```

A successful login caches the JWT under `~/.config/izi/token-<host>.json`
(mode `600`) and reuses it until it is close to expiry. Use `--fresh` to force
a new login.

## Commands

```bash
# find a club by name across every organization and every cluster
python izi/izi_cli.py find POLIGON

# current user
python izi/izi_cli.py whoami

# list organizations (optionally filter by name)
python izi/izi_cli.py orgs --search poligon

# list clubs of an organization
python izi/izi_cli.py clubs <organizationId> [--search <name>]

# full details of a single club
python izi/izi_cli.py club <clubId>

# authenticate and print/cache a token
python izi/izi_cli.py login

# run an arbitrary *named* GraphQL operation
python izi/izi_cli.py raw 'query Me { userProfile { id email superadmin } }'
python izi/izi_cli.py raw 'query Orgs($q:String){ organizations(limit:5,search:$q){ items{ id name } } }' \
    --variables '{"q":"poligon"}'
```

All output is JSON on stdout; diagnostics go to stderr.

## How the API works (field notes)

- **Transport:** GraphQL over HTTPS at `POST /graphql`.
- **Hosts (interchangeable, but each is a *separate cluster/database*):**
  - `https://ns.x.izi.is`
  - `https://ns.izi-is.ru`
  - `https://ns.sa.izi.is`

  Because the clusters hold different data, `find` sweeps **all** of them by
  default. Pin one with `--host` or `IZI_HOST`.
- **Auth:** `loginWithEmailPassword(email, password, countryCode)` returns a
  JWT `accessToken`, sent on every request as `Authorization: Bearer <token>`.
- **Server quirks:**
  - Introspection is disabled in production.
  - Every operation **must be named** (`query Foo { … }`) — anonymous
    operations are rejected by the logging layer.
- **Key operations used by this tool:**
  | Purpose | Operation |
  | --- | --- |
  | login | `loginWithEmailPassword` |
  | current user | `userProfile` |
  | list orgs | `organizations(limit, offset, search)` |
  | list clubs of an org | `crmClubs(organizationId, limit, offset, search)` |
  | one club | `club(id)` |

  `crmClubs` requires an `organizationId`, so cross-org club search means
  "enumerate organizations, then query each" — which is exactly what `find`
  does.

## Example: the POLIGON club

```bash
$ python izi/izi_cli.py find POLIGON
```

resolves to the **POLIGON ARENA** club (org **POLIGON**) on the
`ns.izi-is.ru` cluster — Севастополь, Проспект Гагарина 8, 24/7, RUB.

# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

`tutamcp` is a stdio MCP server (built on `mcp.server.fastmcp.FastMCP`) exposing a Tuta account as tools: mail, calendar, contacts, drive. It contains **no direct Tuta API calls** — everything goes through `TutaClient` from the separate [tutaproxy-public](https://github.com/peix2/tutaproxy-public) project (the `tuta/` package). Code comments and docstrings are partly in Polish; tool docstrings (which the model sees) are in English.

## Commands

There is no build step, linter, or test framework config. Python 3.11 only.

```bash
# Unit tests (offline) — runs every tests/test_*.py
/usr/bin/python3.11 run.py tests/run_all.py

# A single unit-test file
/usr/bin/python3.11 run.py tests/test_policy.py

# Integration tests (tests/it_*.py) hit the real Tuta API and need credentials; run individually
TUTAMCP_CREDENTIALS_FILE=/path/creds.env /usr/bin/python3.11 run.py tests/it_session.py

# Run the server locally
TUTAPROXY_PATH=/path/to/tutaproxy-public TUTAMCP_CREDENTIALS_FILE=... TUTAMCP_ENABLE_MAIL=1 \
  /usr/bin/python3.11 run.py server.py

# Docker (bundles tutaproxy `tuta/` at build time)
docker build --build-arg TUTAPROXY_REF=v1.3.19 -t tutamcp .
```

Always launch scripts through `run.py`: it rewrites `sys.path` (repo → local `.venv` → `TUTAPROXY_PATH` → tutaproxy's `.venv`) so that `tuta` resolves from tutaproxy and `cryptography` comes from tutaproxy's tested version. `TUTAPROXY_PATH` must be set explicitly (no fallback). In Docker, `tuta/` is copied into `/app` and `server.py` is run directly.

## Architecture

- `server.py` — entry point. `main()` → `load_config()` → `SessionManager` → `build_server()`, which registers `tuta_status` unconditionally and then each module's `register_*_tools(mcp, cfg, sm)` only if that module is enabled (`TUTAMCP_ENABLE_MAIL/CALENDAR/CONTACTS/DRIVE`). `VERSION` lives here.
- `tutamcp/config.py` — `Config` dataclass + `load_config()`. Env vars first, then `TUTAMCP_CREDENTIALS_FILE` overrides `TUTA_EMAIL`/`TUTA_PASSWORD`/`TUTA_TOTP_SECRET`. Invalid combinations raise `ConfigError` at startup (e.g. `folder` mode without `TUTAMCP_MAIL_FOLDER`, `folder` + explicit `full` send). Env var reference: `config.example.env` and README.
- `tutamcp/session.py` — `SessionManager`: one `TutaClient` session per process, lazy login on first `call()`, mutex-protected. `sm.call(fn)` runs `fn(client, session)` and on HTTP 440/401 invalidates, re-logs in, and retries once. Logout on shutdown (via FastMCP lifespan) to avoid piling up sessions in the Tuta UI. The TOTP secret is bridged into `os.environ` because `tuta.api` reads it from there.
- `tutamcp/policy.py` — access policy. Enforcement is two-layered: (1) `allowed_tools(cfg)` decides which mail tools get **registered at all** (blocked tools don't exist for the model — e.g. `tuta_mail_send` only with `MailSend.FULL`, folder-CRUD tools not in `FOLDER` mode); (2) `check_folder_access` / `folder_access_error` are runtime checks inside tools for `FOLDER` mode. Mail modes: `dedicated` / `shared` / `folder`, with default send policy derived from mode.
- `tutamcp/tools_{mail,calendar,contacts,drive}.py` — one module per feature, each exposing `register_*_tools`. Tools are `@mcp.tool()` closures defined inside the register function (so they capture `cfg` and `sm`); mail tools are additionally gated by `_allowed`. `tools_mail.py` (~1200 lines) also holds the crypto/decoding helpers (mail-key decryption, E2E detection, trusted-sender logic, `_send_core`).
- `tutamcp/calendars.py` — multi-calendar support. Each Tuta calendar is its own `groupType "9"` membership (own group key, own `calendargrouproot` with event lists `954`/`955`); `TutaClient.get_calendar_group_key()` only knows the first, so calendar tools must go through `load_calendars` / `resolve_calendar` / `calendar_for_list` / `fetch_events` instead of the client's single-calendar methods. `calendar_id` = the calendar's group id. Names decrypt via the customer group key (groupType `3`), so they are `null` for non-admins and for the default "Private" calendar. Unit tests use a fake client mirroring the real field layout (`tests/test_calendars.py`).
- `tutamcp/errors.py` — `safe_call(sm, fn)` returns `(result, error_dict)`, mapping `TutaAPIError` to model-readable dicts; tools return `{"error": ...}` dicts rather than raising.

Tool pattern: define an inner `async def _fn(client, session)` doing the Tuta work, run it via `sm.call` / `safe_call`, return a plain dict.

## Constraints to keep in mind

- **stdout is the MCP protocol channel.** Never `print()` or log to stdout; logging goes to stderr or `TUTAMCP_LOG_FILE` (see `_setup_logging`).
- **Trusted senders** (`TUTAMCP_OWNER_EMAIL`, `TUTAMCP_COMMAND_WHITELIST`, `TUTAMCP_TRUST_REQUIRE_E2E`): `tuta_mail_list`/`tuta_mail_read` report `trusted_sender` and `e2e` per message; with E2E required, trust needs Tuta→Tuta encryption to resist spoofed `From`. Preserve this when touching mail listing/reading.
- Features depend on tutaproxy version. Bumping the Tuta client = change `TUTAPROXY_REF` in `Dockerfile`, bump `VERSION` in `server.py`, and add a `CHANGELOG.md` entry (recent commits follow this pattern). 2FA needs tutaproxy ≥ v1.3.15.
- The README's tool count and minimum tutaproxy version are hand-maintained.

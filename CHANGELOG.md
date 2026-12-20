# Changelog

## v0.2.0

- Multi-calendar support: new `tuta_calendar_list_calendars` tool (id, name, is_default). `calendar_id` is now optional on `tuta_calendar_list_events` (omitted = all calendars, each event carries its `calendar_id`), `tuta_calendar_create_event` (omitted = default calendar), `tuta_calendar_update_event` (stays in its calendar; `calendar_id` moves it) and `tuta_calendar_delete_event` (safety check).
- Fixed: `tuta_calendar_update_event` always recreated the event in the first calendar, and could not read events of other calendars.
- `tuta_calendar_update_event` now creates the new event before deleting the old one, so a failed create (e.g. 403 on a read-only shared calendar) no longer loses the event. If only the delete fails, the response has `status: "updated_with_duplicate"` and both ID pairs (deliberately not an `error`, so a retry does not create a third copy).
- If the default calendar cannot be loaded, no other calendar silently takes over as default: calls without `calendar_id` return an error, and errors for a skipped calendar include the skip reason.
- A calendar that cannot be loaded (bad key, 403/404) is skipped instead of breaking all calendar tools; `tuta_calendar_list_events` without `calendar_id` returns the events that loaded plus `skipped_calendars`. Names are only fetched by `tuta_calendar_list_calendars`.
- Calendar names need the customer group key (account admin); otherwise `name` is `null`. The default calendar also has `name: null`.

## v0.1.9 (2026-10-22)

- Bumped bundled tutaproxy to `v1.3.19` (`TUTAPROXY_REF`) — PKCS7-on-keys fix (tutaproxy issue #3).

## v0.1.8 (2026-09-14)

- Bumped bundled tutaproxy to `v1.3.17` (`TUTAPROXY_REF`) — fixes Tuta 474 `InvalidSoftwareVersion`.

## v0.1.7 (2026-07-29)

- Added TOTP two-factor authentication support: set `TUTA_TOTP_SECRET` (base32 secret from the Tuta app) in the credentials file or environment and tutamcp completes the second-factor challenge at login. TOTP only; U2F/WebAuthn are not supported. Enabling/disabling 2FA is done in the official Tuta app.
- Bumped bundled tutaproxy to `v1.3.15` (`TUTAPROXY_REF`) — required for 2FA login.

## v0.1.6 (2026-06-23)

- Bumped bundled tutaproxy to `v1.3.13` (`TUTAPROXY_REF`) — fixes a FETCH crash on bounce (DSN) messages.

## v0.1.5 (2026-06-16)

- Bumped bundled tutaproxy to `v1.3.12` (`TUTAPROXY_REF`) — `delete_mails` fix.

## v0.1.4 (2026-06-16)

- Fixed `tuta_mail_list`: added `unread` parameter (`bool|None`) to filter emails by read status — enables idempotent autonomous polling (`unread=True` skips already-processed emails)

## v0.1.3 (2026-06-15)

- Added `external_password` parameter to `tuta_mail_send` for Secure External delivery — recipients get a link and enter the password to read the email
- Removed hardcoded `TUTAPROXY_PATH` fallback — path must be set explicitly in MCP config

## v0.1.2 (2026-06-13)

- Fixed `tuta_mail_move` to custom (user-created) folders — requires tutaproxy ≥ 1.3.10
- Added `tuta_mail_list_labels` and `tuta_mail_apply_labels`

## v0.1.1 (2026-06-13)

- Added Dockerfile for dependency-free distribution via Docker
- All 4 modules complete: mail, calendar, contacts, drive
- Structured error handling: `TutaAPIError` converted to readable tool results instead of exceptions
- Security: path traversal blocked on attachment/drive downloads; credentials file permission check; stdout kept clean
- Drive: graceful degradation on free Tuta accounts (HTTP 412 → informative error)

## v0.1.0 (2026-06-13)

- Initial release
- Mail: list folders/emails, read, send, reply, move, delete, mark, folder CRUD, labels
- Calendar: list events, create/update/delete (RRULE supported)
- Contacts: list/search, get, create, update, delete
- Drive: list, download, upload, mkdir, rename, move, delete (path-based navigation)
- Trust model: `trusted_sender` and `e2e` annotations on every message; `only_trusted` filter on list; E2E detection via TutaCrypt field 1310
- Mail modes: `dedicated` / `shared` / `folder`; send policy: `reply_only` / `full`
- Tool registration is conditional: disabled modules register no tools

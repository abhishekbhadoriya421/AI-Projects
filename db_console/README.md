# DB Console

Browse, query and keep an eye on the JobBot MySQL database from your phone, from anywhere,
over Tailscale. This is a separate project: it only *reads* `../job_bot/data/db.json` to get
the database login and never changes JobBot's files.

## Run

    python server.py        (or double-click start.bat)

## Install on your phone (as an app)

Tailscale serves the console over HTTPS (set up once with
`tailscale serve --bg --https=8443 http://127.0.0.1:8100`; it survives reboots):

    https://abhisek.taila8570e.ts.net:8443/?t=<token from config.json>

Open that once in Chrome on the phone (Tailscale on), then tap **Install** in the top bar
(or Chrome menu ⋮ → **Install app**). It gets its own icon and opens full screen.
The token is remembered, so the app opens straight in. HTTPS is required for installing;
the plain `http://<tailscale-ip>:8100` link still works in the browser.

## What it does

| Tab | |
|---|---|
| Activity | Pending queue, needs-you items, jobs by status, recent runs, job events and bot logs. Refreshes every 15 s. |
| Tables | Every table with its row count. Open one to page, sort, search and tap a row to read every field in full. |
| SQL | Run any SQL statement. Quick queries for the common checks. |
| History | Every statement run from the console (time, device IP, rows, errors). Tap one to run it again. |

## Safety

- Only Tailscale devices (100.x.x.x) and this laptop can connect; everything else gets 403.
  Set `"allow_lan": true` in `config.json` to also allow your home Wi-Fi.
- Every request needs the access token from `config.json`. To revoke access from all phones,
  delete the `token` line from `config.json` and restart: a new token is created.
- SELECT / SHOW / DESCRIBE / EXPLAIN run inside a read-only transaction, so they cannot change data.
  Anything else (UPDATE, DELETE, DROP...) asks you to confirm first.
- The MySQL user is JobBot's own `jobbot` user, which can only touch the `jobbot` database.
- Every statement is logged to `data/query_log.jsonl`.

## Settings (`config.json`, created on first run)

| Key | Default | |
|---|---|---|
| `db_file` | `../job_bot/data/db.json` | where the MySQL login is read from |
| `port` | 8100 | |
| `allow_lan` | false | allow home-Wi-Fi devices too |
| `max_rows` | 1000 | most rows one query returns |
| `query_timeout_s` | 20 | SELECTs running longer are stopped |

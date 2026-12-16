# DB Console

DB Console lets you browse and query a MySQL database from your phone. It runs on your laptop and installs on the phone like an app.

- Browse every table: page, sort, search, and tap a row to read it in full.
- Run SQL. Statements that can change data ask for confirmation first.
- Look back at every statement, with its time, device and row count.
- Only your own devices can connect, and each request needs an access token.

## Tech used

| Part | Built with |
|---|---|
| Server | Python, FastAPI, Uvicorn |
| Database driver | PyMySQL |
| Phone app | One HTML file with plain JavaScript, installable (PWA) |
| Private access | Tailscale |

DB Console does not use an AI model. It sends SQL straight to MySQL.

## How it works

```mermaid
flowchart LR
  A[Phone app] -->|request + token| B{Own device?}
  B -->|no| X[403]
  B -->|yes| C{Token correct?}
  C -->|no| Y[401]
  C -->|yes| D{Reads only?}
  D -->|yes| E[Read-only transaction]
  D -->|no| F[Ask to confirm]
  F --> G[Run]
  E --> H[(MySQL)]
  G --> H
  H --> I[Rows + history log]
```

1. **Device check.** Only this laptop and Tailscale addresses (`100.64.0.0/10`) get through.
2. **Token check.** The app sends the token in the `X-Token` header.
3. **Read or write.** Comments are removed and the first word is checked. `SELECT`, `SHOW`, `DESCRIBE`, `EXPLAIN` and read-only `WITH` queries count as reads.
4. **Reads** run inside `START TRANSACTION READ ONLY`, so MySQL itself refuses any change. `SELECT` queries stop after 20 seconds.
5. **Writes** first get a `409` reply. The app shows a warning and sends the statement again only when you confirm.
6. **History.** Every statement is added to `data/query_log.jsonl`.

A new MySQL connection opens for each request and closes after it. Dates, decimals and binary values are converted so they can be sent as JSON.

## Set up on a laptop

You need Python 3.10 or newer and a MySQL 8 database.

**1. Get the code**

```bash
git clone https://github.com/abhishekbhadoriya421/AI-Projects.git
cd AI-Projects/db_console
pip install -r requirements.txt
```

**2. Make a MySQL user for it.** Give it access only to the database you want to see:

```sql
CREATE USER 'console'@'localhost' IDENTIFIED BY '<password>';
GRANT SELECT, INSERT, UPDATE, DELETE ON mydb.* TO 'console'@'localhost';
```

For viewing only, grant just `SELECT`.

**3. Save the login** in `data/db.json` (create the `data` folder):

```json
{
  "host": "127.0.0.1",
  "port": 3306,
  "user": "console",
  "password": "<password>",
  "database": "mydb"
}
```

**4. Point the app to it** in `config.json`, next to `server.py`:

```json
{ "db_file": "data/db.json" }
```

Git ignores both files, so your password and token are not committed.

**5. Start it**

```bash
python server.py
```

On Windows you can double-click `start.bat`. Open the "Laptop" link it prints. The link holds your token, and the browser remembers it.

## Open it on a phone

1. Install [Tailscale](https://tailscale.com) on the laptop and the phone, and sign in with the same account.
2. Run this once on the laptop. It survives restarts:

   ```bash
   tailscale serve --bg --https=8443 http://127.0.0.1:8100
   ```

3. On the phone, turn Tailscale on and open this in Chrome. The name comes from `tailscale status`, and the token is in `config.json`:

   ```text
   https://<laptop-name>.<tailnet>.ts.net:8443/?t=<token>
   ```

4. Tap **Install**, or Chrome menu ⋮ → **Install app**.

The laptop must be on and `server.py` must be running.

## Settings (`config.json`)

The app adds the missing settings on first start.

| Setting | Default | What it does |
|---|---|---|
| `db_file` | none, set it yourself | File with the MySQL login |
| `port` | `8100` | Port of the server |
| `allow_lan` | `false` | `true` also lets devices on your Wi-Fi connect |
| `max_rows` | `1000` | Most rows one query returns |
| `query_timeout_s` | `20` | Time limit for `SELECT` queries, in seconds |
| `token` | made for you | Access token. Delete it and restart to log every device out. |

## Screens

| Tab | What it shows |
|---|---|
| Activity | Queue, status counts, runs and logs. It fills only when the database has tables named `jobs`, `applications`, `runs`, `job_events` and `logs`; otherwise it stays empty. |
| Tables | Every table with its row count |
| SQL | A box for any SQL statement |
| History | Past statements. Tap one to use it again. |

## API

| Method and path | What it does |
|---|---|
| `GET /api/info` | Database name, user and MySQL version |
| `GET /api/tables` | Tables with row counts |
| `GET /api/tables/{name}` | One page of rows; takes `page`, `size`, `sort`, `dir`, `q` |
| `GET /api/tables/{name}/row?pk=` | One full row |
| `GET /api/tables/{name}/schema` | Columns and the `CREATE TABLE` statement |
| `POST /api/query` | Runs `{ "sql", "confirm" }` |
| `GET /api/history` | Past statements |

## Files

```text
server.py            server, access checks and SQL handling
static/index.html    phone app
static/sw.js         makes the app installable and opens it offline
requirements.txt     Python packages
start.bat            starts the server on Windows
```

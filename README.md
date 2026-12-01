# SWIFT Screening Connector

Local FastAPI prototype with three UI pages:

- **Configuration** (`/configuration`): AML base IP, authentication/screening/case methods and paths, auth request field names, username/password, and token response path.
- **MT Message Screening** (`/mt-screening`): paste or import a text MT message, parse its tagged fields in the browser, and send one screening request per selected field through either the primary AML endpoint or the alternative matching API.
- **MT Settings** (`/mt-configuration`): covers every MT category (1-9, plus the n9x common group and "Other"). Pick a message type on the left; its own screenable fields (parties, accounts, narrative tags) appear on the right. For each field choose Name / Account / Address / Full value, switch the type on, then **Save to database**. A global **minimum match score** (and an optional score per message type) is sent automatically as `minimumNameScore` in every MT screening request, for both the primary and the alternative API. Settings are stored in PostgreSQL tables `mt_screening_message_types`, `mt_screening_fields` and `mt_screening_options` (created automatically on first use, or by running `sql/mt_screening_settings.sql`), with a backup copy in `config/mt_configuration.json` used when the database is unavailable. Older flat settings files are migrated automatically.
- **Case Results** (`/case-result`): one search box for a case ID, message reference, UETR, screened name or result ID. Choose **Both**, **AML API** or **Database**. AML API results show each detection with its watchlist, match type and a score bar. Database results show totals (all / hits / clear / errors, clickable as filters) and a list of stored screening results. Click a result to open a detail panel with its detections, the minimum score sent, message details, history timeline and the raw request/response.
- **SFTP Connector** (System Configuration → **Secure Transfer Gateway**; `/sftp-configuration` redirects there): the **Operations** view runs the sync, pauses/resumes polling and lists inbox files and processed messages; the **Settings** view holds the connection and ordered SWIFT folders. Clean I messages route to `3_CLEARED_TO_SWIFT`; clean O messages route to `3_CLEARED_TO_CORE` and `2_SWIFT_TO_CORE`. HIT messages wait in `4_ON_HOLD` until BankBI decides them, then route to cleared or rejected folders (see **Decision from BankBI**). Settings are stored in `config/sftp_config.json`.

The Configuration page lets you select the MT API mode: the authenticated AML API or the no-auth alternative matcher. Connection defaults load automatically. The no-auth matcher is the only upstream screening connection. Its URL, method, and request template are saved in `config/connection_config.json`. The matcher connection check is unauthenticated and can be run directly from Configuration. Hosting, database, session and AML timeout settings are in `config/app_config.json`.

MT screening persistence uses the existing PostgreSQL tables in `PGSCHEMA` (default `public`) and does not issue DDL. Set `database.connection_string` and `database.schema` in `config/app_config.json` (or from the Database tab in Configuration); defaults are localhost:5432, database `swift_screening`, user `swift_app`. The database role needs `USAGE` on the schema, `SELECT/INSERT/UPDATE` on the five existing SWIFT tables, and sequence usage for their identity columns. Each exact message is stored once by SHA-256; each screening execution creates a new result row, preserving prior results. `/api/aml/screen-mt` stores the original MT message, ordered raw field values/options, result, detections, and history around the existing AML request. `/api/mt-messages/{message_id}` retrieves a stored message with its fields, all screening executions/detections, and history.

## Core banking and SWIFT on two SFTP servers

System Configuration → Secure Transfer Gateway → Settings → **Server layout → Two SFTP servers**.
The main connection is then the **Core banking server**, and a second **SWIFT server** is configured
below it (stored as `swift_server` in `config/sftp_config.json`). Every message is screened before
it crosses to the other server:

| Folder | Server |
|---|---|
| `1_CORE_TO_SWIFT` (outgoing inbox), `3_CLEARED_TO_CORE` | Core banking |
| `2_SWIFT_TO_CORE` (incoming inbox), `3_CLEARED_TO_SWIFT` | SWIFT |
| `4_ON_HOLD` | Both: a held message waits on the server it came from; on release it is delivered to the other server |
| `5_REJECTED`, `6_ERRORS`, `7_ARCHIVE`, `8_TRANSFERRED` (copy of every message delivered across) | Core banking |

* Delivery to the other server is safe: the file is written as `<name>.part`, its size is checked,
  and only then is it renamed (receiving systems never see a half-written file) and removed from the inbox.
* If either server cannot be reached, nothing is moved; files stay in their inbox until the next poll.
* **Verify & create folders** creates each folder on the server that holds it; the health check and
  **Test Core banking server** / **Test SWIFT server** report each server separately.
* With **One SFTP server** (the default) the gateway works exactly as before.

## Decision from BankBI

Held messages with a possible match are sent to BankBI (Oracle export) and **decided there**. A background check (every *Check every* interval of the Oracle export page, or **Check BankBI now** on Case Results) runs for each held message:

```sql
SELECT FINAL_STATUS FROM BI_DWH.PIO_AML_CUSTOMERS WHERE CUS_NUM = :CUS_NUM ORDER BY DAY_DATE DESC, SEQ DESC
```

`:CUS_NUM` is the value the message was sent with (e.g. `REF-MT103`). `FINAL_STATUS = 4` blocks the message (moved to `5_REJECTED`), `2` releases it (moved to its cleared folder); any other value keeps it on hold. The query and both values are set on the Oracle export page → **Decision from BankBI** (`:SEQ` and `:DAY_DATE` may also be used). Each decision is written to the message history (`BANKBI_BLOCKED` / `BANKBI_RELEASED`).

Case Results shows held messages and the **Decision history** for viewing and audit only; it has no Release / Block buttons for these messages, and the API refuses a manual decision for them (409). Messages held **without** a possible match (duplicate or high-risk country HOLD policy) are never sent to BankBI, so they keep the manual Release / Block decision (permission *Decide held cases*).

## Run on Windows

Double-click `run-app.bat`. The launcher uses Python from the Windows `PATH`, or the Windows `py` launcher if needed. It accepts Python 3.11 or newer and does not pin a specific minor version or store a Python installation path in the project. Install Python for Windows, enable its PATH option in the installer, then open a new terminal before running the app. The launcher creates the project's `.venv`, installs dependencies, creates `config/app_config.json` from `config/app_config.example.json` when missing, and starts the server via `run.py`. If `.venv` was copied from another computer and points to a missing interpreter, the launcher recreates it. Open <http://127.0.0.1:8000> (or your custom configured port).

## Configuration (`config/` folder)

All configuration lives in the `config/` folder; there is no `.env` or root-level config file. Paths are defined once in `backend/config.py`.

| File | Contents | Edited from |
|---|---|---|
| `config/app_config.json` | Hosting, PostgreSQL connection, session, AML timeout, bootstrap admin | File / Configuration → Database |
| `config/connection_config.json` | Screening matcher URL, method, request template | Configuration → Screening engine |
| `config/sftp_config.json` | SFTP connection and directory routing | SFTP Connector page |
| `config/duplicate_rules.json` | Duplicate-detection rules | SWIFT Configuration → Duplicate Detection |
| `config/mt_configuration.json` | Local backup of MT/MX screening selections (PostgreSQL is primary) | SWIFT Configuration → SWIFT Message Configuration |
| `config/local_country_detection.json` | Local backup of the Local Country Detection settings (PostgreSQL is primary) | SWIFT Configuration → Local Country Detection |

`config/app_config.example.json` is the template used for a fresh install. Runtime state (SFTP history, duplicate registry) is kept in `data/`.

```json
{
  "host": "127.0.0.1",
  "port": 8000,
  "reload": false,
  "workers": 1,
  "log_level": "info",
  "database": { "connection_string": "postgresql+psycopg://swift_app:PASSWORD@localhost:5432/swift_screening", "schema": "public" },
  "session": { "secret_key": "", "cookie_secure": false, "ttl_seconds": 3600 },
  "aml": { "request_timeout": 30 },
  "bootstrap_admin": { "username": "admin", "password": "Admin@123" }
}
```

- **`host`**: Bind address. Use `"127.0.0.1"` for local access only, or `"0.0.0.0"` to allow other computers on the network to access the web application.
- **`port`**: The HTTP port number to listen on (e.g., `8000`, `8080`, `5000`).
- **`reload`**: Set `true` during development to auto-reload on code changes; set `false` for production.
- **`workers`**: Number of process workers (keep `1` when `reload` is `true`; increase to `2`+ for multi-core production).
- **`log_level`**: Logging verbosity (`"info"`, `"debug"`, `"warning"`, or `"error"`).
- **`session.secret_key`**: Long random string; if empty a new key is generated at every start (signing everyone out). Set **`session.cookie_secure`** to `true` when served over HTTPS.
- **`bootstrap_admin`**: Only used to create the first user account. Change it before first production start.

Environment variables (`APP_HOST`, `PGHOST`, `SESSION_SECRET_KEY`, …) are still honoured as fallbacks when a value is missing from `app_config.json`.

## Sign-in, users & permissions

Every page and API requires sign-in (`/login`). Signed-out page requests redirect to the login page; API calls return `401`.

- **Administrator**: every permission plus **Users & Permissions** (`/users`): create users, reset passwords, activate/deactivate, and choose permissions.
- **Standard user**: only the permissions an administrator ticks. The sidebar shows only permitted pages, `/` opens the first permitted page, and a forbidden page redirects back with a notice.

| Permission | Grants |
|---|---|
| Run screening | Message Screening page, screening MT and MX messages |
| View case results / Decide held cases | Case Result, held messages and decision history / releasing or blocking held messages that BankBI does not decide |
| SFTP operations | Secure Transfer Gateway → Operations: sync, inbox files, history, pause/resume polling (no settings) |
| View / Edit high-risk countries | High Risk Countries list / adding countries |
| BIC directory, Reports | Those pages |
| Control Center & configuration | All configuration changes |

**Session timeout:** users are signed out after `session.idle_timeout_minutes` (default 15) without mouse, keyboard or touch activity, with a countdown warning `session.idle_warning_seconds` (default 60) before. The server enforces it as well, so a closed or abandoned browser cannot reuse the session. `session.ttl_seconds` (default 3600) remains the maximum session length. All three live in `config/app_config.json`; set `idle_timeout_minutes` to 0 to turn the inactivity timeout off (minimum otherwise 2). Restart the app after changing them.

**Compliance view:** standard users see simplified screens without connection status, API type, endpoints, HTTP codes, request/response JSON, connection strings or SFTP server settings, and with plain-language field names. Administrators and users granted *Control Center & configuration* keep the full technical view. Elements are marked `data-tech` / `data-nontech` in the pages and toggled by `frontend/js/workspace.js`; the SWIFT configuration report is also blocked on the server.

Rules are enforced on the server in one place: `backend/permissions.py` (`ACCESS_RULES`). Any API route not listed there is administrator-only. Permission changes and deactivation apply to signed-in users within ~10 seconds. Users change their own password from the lock icon in the sidebar account card.

The first administrator is created from `bootstrap_admin` in `config/app_config.json` (default `admin` / `Admin@123`) when no active user exists: **change that password after the first sign-in.** Users live in the PostgreSQL table `app_users` (a `permissions` column is added automatically on startup).

## SFTP Server & Directory Routing (`config/sftp_config.json`)

The SFTP Connector can be configured in System Configuration → Secure Transfer Gateway → Settings, or by directly editing `config/sftp_config.json`:

```json
{
  "enabled": true,
  "host": "127.0.0.1",
  "port": 22,
  "auth_mode": "password",
  "username": "sftpuser",
  "password": "secret_password",
  "swift_root_dir": "/var/swift",
  "input_dir": "/var/swift/1_CORE_TO_SWIFT",
  "swift_to_core_dir": "/var/swift/2_SWIFT_TO_CORE",
  "clean_to_core_dir": "/var/swift/3_CLEARED_TO_CORE",
  "clean_to_swift_dir": "/var/swift/3_CLEARED_TO_SWIFT",
  "blocked_dir": "/var/swift/5_REJECTED",
  "error_dir": "/var/swift/6_ERRORS",
  "archive_dir": "/var/swift/7_ARCHIVE",
  "file_pattern": "*.txt,*.fin,*.swift,*.mt",
  "delete_after_processing": true,
  "auto_poll": false,
  "poll_interval_seconds": 60,
  "screening_mode": "auto"
}
```

- **`host` / `port`**: SFTP server address and SSH port (default 22).
- **`auth_mode`**: `"password"` or `"key"`. Supports SSH private keys (RSA, Ed25519, ECDSA).
- **`input_dir`**: The remote directory where incoming SWIFT message files are polled from.
- **`clean_to_core_dir` / `clean_to_swift_dir`**: Cleared messages route by SWIFT direction: O to Core, I to SWIFT.
- **`blocked_dir`**: The remote directory where detected sanctions matches (status `BLOCKED` / `HIT`) are moved or uploaded.
- **`error_dir`**: Directory for unparsable or failed files.
- **`archive_dir`**: Optional directory to keep copies of original processed messages before removal.
- **`file_pattern`**: Comma-separated wildcard patterns for message files (e.g. `*.txt,*.fin,*.swift,*.mt`).
- **`delete_after_processing`**: When `true`, removes the file from the inbox directory once routed.
- **`auto_poll`**: Enables the background asynchronous polling loop to run automatically.
- **`poll_interval_seconds`**: Interval between automatic sweeps in seconds.


The Python runtime is platform and processor specific. The current automatic bootstrap supports Windows x64; other operating systems or Windows ARM64 need their compatible Python runtime installed separately. 
Alternatively, from PowerShell in the project folder, when Python 3.11+ is available through the Windows `py` launcher:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r backend\requirements.txt
Copy-Item config/app_config.example.json config/app_config.json   # first run only
python run.py
```

The supplied AML host uses HTTP for local development.

## Use

Pages for administrators:

* **Control Center** (`/configuration`) is a read-only **system monitor** with no settings and no links to them. It refreshes every minute (Pause / Refresh now) and shows: overall status; Screening API, Database and Gateway health with response-time trend and % healthy over the session; today's messages; a 24-hour activity chart (released / on hold / rejected / error, hover or table view); waiting reviews, last file, last poll, uptime; and the latest messages. Data comes from `GET /api/system/monitor`, `/api/system/health` and `/api/system/overview`. **View settings** (per user, saved in `data/user_preferences.json` through `GET/PUT /api/me/preferences/control-center`) shows or hides each section and sets the refresh interval (30 s, 1 min, 5 min or manual). The **Activity** chart reads screened messages from the database (`GET /api/system/activity?period=day|week|month|custom&start=&end=`): Day = last 24 h per hour, Week = 7 days and Month = 30 days per day, Custom = any range up to 366 days (per hour when 2 days or less). The chosen period is remembered per user.
* **System Configuration** (`/system-configuration`, sidebar → SYSTEM) holds API Connectivity, Database and Secure Transfer Gateway (Operations + Settings). Users with only *SFTP operations* see just the gateway's Operations view. Old links such as `/configuration#database` redirect there.
* **SWIFT Configuration** (`/swift-configuration`) holds message fields, duplicate detection and Local Country Detection.

1. On System Configuration, review the base URL, endpoint paths, methods, auth JSON template, field names, and token path, then save.
2. Open Screening. The page reuses a valid saved session, so it does not repeat upstream authentication on every visit. Use **Reconnect** only when you want to force a fresh login. Expand **Authentication request details** to inspect or edit the full URL, method, token path, and JSON template.
3. Complete the screening fields and submit. The backend adds the Bearer token. The response details appear below the form.
4. For MT screening, first choose **Primary AML API** or **Alternative matcher API** in **Configuration**, then save. The primary method uses Bearer authentication and the full AML request template (`minimumNameScore` `85`). The alternative defaults to `http://192.168.30.13:5001/match`, sends no Authorization header, and uses the supplied matcher body (`minimumNameScore` `50`, `filteredMethod` `3`, `format` `xml`). In either mode, each selected MT field generates a separate request, with that field's value placed in `name`. Open **MT settings** to choose message types and fields; then paste a message or load a `.txt`, `.fin`, or `.mt` file on **MT screening** and parse it. On submit, the full original message and ordered tagged fields are persisted before the calls; each call gets its own CLEAR/HIT/ERROR result row, detections, and history event. Re-screening an identical message reuses its message row while retaining additional result rows. The page reports all result IDs and can retrieve the saved record. This basic parser does not validate the full SWIFT specification.
5. Open Case Result, enter a case ID, and submit. The default GET template is `.../GetScreeningResult?CASEID={case_id}`; the backend URL-encodes the ID and adds the Bearer token.

Screening responses appear as expandable detection cards that can be sorted by score or name. Raw response headers and body remain available under **Raw API response details**. Sensitive response fields such as token, password, authorization, secret, API key, and credentials are masked. The auth token remains server-side. Sessions use an HttpOnly cookie and expire after one hour by default when the AML response does not supply an expiry.

The connector writes `logs/connector-diagnostics.log` for troubleshooting (there is no download in the UI; read it on the server). Logs include request IDs, methods, sanitized targets, field names, status codes, and timing; they exclude credentials, token values, authorization headers, request/response values, and URL query strings.

## API routes

- `POST /api/config` saves configuration in server memory (password is never returned).
- `GET /api/mt-catalog` returns all MT message types with their screenable fields.
- `GET/POST /api/mt-config` reads and saves per-message-type field selections (`{"types": {"MT103": {"enabled": true, "fields": ["59a:name"]}}}`) in PostgreSQL, mirrored to `config/mt_configuration.json`.
- `POST /api/auth/auto-login` sends the configured auth request and creates a session.
- `POST /api/auth/local-session` creates the connector's local session for MT screening when the no-auth alternative matcher is selected. It does not call the AML authentication endpoint.
- `POST /api/aml/screen-mt` persists and screens an MT message using the mode saved in Configuration (`primary` or `alternative`).
- `GET /api/mt-messages/{message_id}` retrieves the stored MT message, parsed fields, prior screening results/detections, and history (authenticated session required).
- `GET /api/mt-messages?limit=50&offset=0` lists recent saved message summaries (authenticated session required).
- `GET /api/database/status` checks PostgreSQL connectivity and returns the configured connection string with its password masked (authenticated session required).
- `GET /api/screening-results?q=&status=&limit=&offset=` searches stored screening results (authenticated session required).
- `GET /api/screening-results/{result_id}` returns one stored result with detections, message summary and history.
- `POST /api/aml/case-result` sends the configured case result request for a supplied case ID.
- `POST /api/auth/logout` invalidates the session.

## Tests

The mocked tests cover configuration, auto-login, token retrieval, screening and case result requests, session checks, timeout handling, response redaction, and logout:

```powershell
python -m pytest
```


## Database migrations (`sql/migrations/`)

Run as the table owner (`postgres`), in order, after taking a backup:

| Script | What it does |
|---|---|
| `001_mx_messages.sql` | ISO 20022 support: new `mx_messages` table (1:1 with `swift_messages`), `message_family` and wider `message_type`, `field_path` on `swift_message_fields`, and a fix so `current_status` follows `message_status`. Required for MX. |
| `003_local_country_detection.sql` | Local Country Detection tables: `country_detection_settings`, `country_detection_aliases`, `country_detection_results`. The application creates them itself on first use; run this only if its database role may not create tables. |
| `002_cleanup_PROPOSAL.sql` | Optional: removes the duplicate legacy columns, the sync/audit triggers that maintain them, the three unused `v_*` views and duplicate indexes. Review before running. |

```powershell
& "C:\Program Files\PostgreSQL\17\bin\psql.exe" -h localhost -U postgres -d swift_screening -f sql/migrations/001_mx_messages.sql
```

The application detects the migration automatically (within a minute, no restart needed) and works without it, storing MX types such as `pacs.009COV` as `pacs.009`.

## Local Country Detection

SWIFT Configuration → **Local Country Detection** finds high-risk countries in every MT and MX message without calling the screening API. It uses the `risk_countries` list and the `swift_bic_directory` already in PostgreSQL.

* **Bank BIC country**: every BIC (header, `:52A:`–`:58A:`, MX agents) is looked up in the BIC directory; its country is checked against the risk list.
* **Every country in the message**: structured country codes (`:50F:`/`:59F:` lines, `:77B:` residence codes, MX `<Ctry>`), IBAN prefixes (check digits verified), payment currency (IRR, SYP …), country names and aliases, cities unique to one country in the BIC directory, and disguised spellings (`I R A N`, `1RAN`, `AFGANISTAN`).
* Each clue has a confidence; clues for the same country are combined, so two weak clues make a strong one. Words that are also personal names (OMAR, JORDAN, CHAD …) are ignored on party-name lines.
* Per risk category the action is **Hold for review** (the message goes to the hold folder and Case Result), **Flag and continue** or **Log only**. Every hit is stored in `country_detection_results`.
* **Excluded countries**: pick any country (risk list first) and add it to the excluded list; it is never flagged or held, even when on the risk list. Use it for the bank's own country. Stored as `ignore_countries` in the settings.
* The tab has a live tester, extra names per country (`country_detection_aliases`) and the latest detections.

## Oracle export (System Configuration → Oracle Export, `/system-configuration#oracle`)

Sends every possible-match (HIT) result to an Oracle data warehouse automatically
(`BI_DWH.PIO_AML_CUSTOMERS` and `BI_DWH.PIO_AML_CUSTOMERS_WATCHLIST` by default).
Needs the `settings.manage` permission and the `oracledb` driver (thin mode, no Oracle client).

- **Connection:** connection string (`host:1521/SERVICE` or a full TNS descriptor), user
  name, password, schema and table names. *Test connection* checks both tables and columns.
  Settings are kept in `data/oracle_export.json` (the password is never sent back to the browser).
- **Fixed values:** COUNTRY_CODE, INST_CODE, BRA_CODE, INITIAL_STATUS, AML_SCENARIO_CODE,
  FILTER_METHOD, MINIMUM_SCORE, LINE_VALUE, TAG_NO, REQ_ID.
- **From the result:** CUS_NUM / REL_CUS_NUM = message reference + message type (editable format, default `{reference}-{type}`, e.g. `REF123-MT103`); CIF = message reference; CUS_NAME = screened
  name; SEQ = 1, 2, … per screened name; MX messages (pacs, camt …) use their own editable AML_SCENARIO_CODE / AML_RULE_CODE (default `3000064`); ID, SDNENTRY_ID, LIST_ID, SCORE, REL_TYPE = from the
  AML API match; DAY_DATE = `TRUNC(SYSDATE)`, CREATION_DATE = `SYSDATE`.
- **Screened fields** (`PIO_AML_CUST_NO_TRA_DET`, can be switched off): one row per screened
  field. PARAMETER_CODE = field business name and code (format `{name} ({tag})`, e.g. `Ordering customer (50K)`, up to 40 characters), PARAMETER_VALUE = screened value (up to 100 characters), TRA_DATE =
  screening date, AML_RULE_CODE and AML_SCENARIO_CODE (`3000063` for MT, `3000064` for MX) are fixed values. New results
  store the screened field in `screening_details.screened_fields`; older MT results look the
  value up in the message text (`UNKNOWN` when it cannot be found).
- **Run after the insert:** a PL/SQL block (default
  `DECLARE P_STATUS NUMBER; BEGIN FILL_PIO_WATCH_SDN_AKA_HIS(400, 1, P_STATUS); END;`) runs after
  the inserts and before COMMIT. If it fails, everything is rolled back. Add `:status := P_STATUS;`
  to keep the status in the send log.
- The page's **Statements** section shows every statement in the order it runs.
  All three INSERTs are editable: use `:NAME` values (listed under each editor); an unchanged
  statement keeps following the table names. *Test connection* lets Oracle parse each statement.
- **Each message is sent once:** every screened field is its own result; all results of a message
  go together, about a minute after the last one: one `PIO_AML_CUSTOMERS` row (CUS_NAME =
  best-scoring screened name), every match in `PIO_AML_CUSTOMERS_WATCHLIST` (a match ID once) and
  every screened field in `PIO_AML_CUST_NO_TRA_DET`. Once a message is Sent, later clicks,
  retries and rescreens of it insert nothing ("Message already sent"), and a Sent result never
  turns back to Failed. SEQ is 1, or the next number if another message with the same reference
  was sent the same day. To send a message again, Delete it from the log first.
- **Delete** (per row or *Delete selected*) removes entries from the send log so they are not sent
  again. Tick *Also delete these rows from Oracle* to run the shown DELETEs (by CUS_NUM, SEQ and
  DAY_DATE; screened fields by CUS_NUM, DAY_DATE and field).
- Set `APP_ORACLE_EXPORT_LOOP=false` to run a second copy of the app (e.g. for testing) without
  the automatic sender.
- **Sending:** when switched on, a message with a possible match is inserted into Oracle as
  soon as its screening finishes (screening page and SFTP), in the background so a slow Oracle
  never delays screening. Every Oracle call has a 60 s limit, so a row locked by another
  session (uncommitted changes in Toad) fails with a clear message instead of hanging.
  A background loop (every 15 s – 5 min) catches anything missed or failed, for HIT results
  screened on or after the start date. One customer row per screened name and one watchlist
  row per match go in a single transaction. Each attempt is recorded in the PostgreSQL table
  `oracle_export_log` (`sql/migrations/004_oracle_export.sql`), so a result is sent only once.
  A failed result is retried automatically up to 5 times (5 minutes apart), then waits for
  *Retry*. *Preview* shows the exact INSERT statements for a result.

## Moving the database to another environment (`tools/db-wizard/`)

`Start Database Wizard.bat` opens the **Database Transfer Wizard** (Windows PowerShell 5.1, no other install needed):

* **Export**: reads the connection from `config/app_config.json`, runs `pg_dump` and writes `packages/<db>_<date>/database.dump` + `manifest.json` (row count per table, SHA-256). Sign-in sessions and login history are left out by default.
* **Install** on any PostgreSQL 12+ server: checks the checksum, creates the application login and a UTF8 database it owns, loads everything in one transaction (an unfinished database is removed on failure), compares every table's row count with the manifest and can update `config/app_config.json` of a SWIFT app folder (backed up first).

`tools/db-wizard/Build-Installer.ps1 [-WithExport]` builds the portable folder **Desktop\SWIFT Database Installer** with the PostgreSQL client tools in `pgtools\`. Both modes also run from the command line (`-Mode Export` / `-Mode Install`, see `README.txt` in that folder).

## User manual

Open `docs/user-manual.html` in a browser. It contains the system diagram, the message life cycle (in and out), the SFTP folders, statuses, a guide to every page, and everyday tasks.

## High Risk Countries (`/high-risk`): one page for all country settings

**Sanctions line.** With "Also fill in sanctions" on (Automatic updates), every update also fills each
listed country's *Sanctions* (e.g. `UN, OFAC, EU, UK`) from official sources: the EU Sanctions Map API
(EU and UN regimes), OFAC's programme list, and GOV.UK's UK regimes by country. Programme names are kept
in `risk_countries.metadata.sanctions` and shown when you hover a badge. Only countries already on the
list are filled in (no country is added this way); thematic regimes are ignored; an authority that
cannot be read keeps its previous value; a value typed by hand stays when no official programme exists.

**Delete a country** (needs *Edit high-risk countries*): the Delete button on its card removes the row.
If an automatic update source still lists the country, the next update adds it again.


Three tabs (each shown only with its permission; `/risk-sync` and `/risk-sync-log` open the
matching tab). Country detection lives in SWIFT Configuration (`/swift-configuration#country`);
old `/high-risk#detection` links redirect there.

- **High-risk countries** (`#risk`, *View high-risk countries*): the list; *Add Country* needs *Edit*.
- **Automatic updates** (`#updates`, *Edit high-risk countries*): schedule, sources, download
  settings, and **Load a list by hand**: paste a list or upload a saved page / CSV, using one
  source's category and settings (for sites such as FATF that block automated downloads).
- **Update log** (`#log`, *View high-risk countries*): progress, every update and every country change.

### Automatic updates

Keeps the `risk_countries` list up to date from links, on a schedule or on demand.

- **Settings** (*Automatic updates* tab): switch automatic updates on, choose
  every day / week / month and the update time (server time). Each **source** is a link for one
  risk category (web page, CSV, JSON or text file, or a file path such as `\server\share\list.csv`)
  with the risk level, FATF status, action and sanctions text to set. *Start text* / *End text*
  limit a web page to the list itself. **Test** downloads one source and shows the countries it
  found without changing anything; **Preview changes** shows what an update would do;
  **Update now** runs it. Saved in `data/risk_country_sync.json`.
- **What an update does:** a country not on the list is added; one that was switched off is
  reactivated; a changed category / level / status is updated. With *Remove countries that are no
  longer on this list*, countries this source set before and that left its list are switched off
  (never deleted). Countries added by hand under another category are kept unless *May change
  countries added by hand* is ticked. Sources run top to bottom; a country found by an earlier source
  is not changed by a later one, and a country that moves between lists is updated, not removed.
- **Safety:** a source that cannot be downloaded, has no countries, or no longer contains its start
  text changes nothing; more than half of a source's countries are never removed in one run.
  Country detection reloads the list after every update.
- **Log** (*Update log* tab): progress of a running update, every
  update with each source's download result and errors, and every country change (filter by
  added / updated / reactivated / removed / skipped). Stored in PostgreSQL tables
  `risk_country_sync_runs` and `risk_country_sync_changes` (`sql/migrations/005_risk_country_sync.sql`).
- The FATF website blocks automated downloads (browser check): open the FATF page in a browser and
  paste the list (or upload the saved page) under *Load a list by hand*, or save it to a file or an
  internal page and point the source at it. A proxy and certificate check can be set under *Download*.
- `APP_RISK_SYNC_LOOP=false` turns the scheduler off (e.g. for a test server).

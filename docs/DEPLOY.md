# Running TradePilot on your own PC behind Tailscale Funnel

The web app runs on this Windows PC at `127.0.0.1:8000` (loopback only: nothing on your
network can reach it directly). Tailscale Funnel gives it a public HTTPS address:

    https://desktop-k6v59e8.tailc19013.ts.net

Tailscale holds the HTTPS certificate and forwards each request to `127.0.0.1:8000`. Nothing
here was run by Claude: the commands below are for you to type. Signals only: no broker
connection, no MT5 connection, no orders anywhere.

## What is public

Everything behind the login, except `GET /api/health` (status, version, symbol, feed state,
source name, last candle age: no prices, no signals). The login page and the three files it
needs (`styles.css`, `login.js`, `favicon.svg`) load without a session. Every other page and
API route answers 401 (or sends you to `/login`) without a session cookie.

Anyone on the internet can reach the login page. What protects the site:

- the password (stored as a scrypt hash in `.env`);
- the login brake: after 5 wrong passwords from one address, that address waits 30 s, then
  60 s, 120 s ... up to 15 minutes. Each address has its own count, so one stranger's address
  cannot pause yours. When more than 30 wrong passwords arrive within 15 minutes from all addresses
  together, every check waits 3 seconds after the last wrong one (it slows mass guessing). Someone
  with many addresses can keep that 3-second slot busy and so keep a new browser out while the
  attack runs; a browser you have logged in with before carries a `tp_device` mark (90 days) and
  is never held by it, only by its own address's pause. So log in once from each device you use.
  The counts are kept in memory: a restart forgets them;
- the session cookie: `HttpOnly`, `SameSite=Strict`, and `Secure` (sent only over HTTPS).

Use a long password (`python -m backend.scripts.set_password`, at least 16 characters).

## Measured facts about Funnel (2026-11-24, a header logger behind Funnel)

- The app sees every request as coming from `127.0.0.1` (Tailscale on this PC).
- The `Host` header is preserved (`desktop-k6v59e8.tailc19013.ts.net`).
- `X-Forwarded-For` carries the real client address; `X-Forwarded-Proto: https`;
  `X-Forwarded-Host` is set.
- Public requests carry `Tailscale-Funnel-Request: ?1`.
- Requests from your own tailnet carry `Tailscale-User-*` identity headers. The app never trusts
  them for anything (a header can be typed by anyone who reaches the port another way).

Because of the first point the app needs two settings, which `start_tradepilot.ps1` sets:

| Setting | Value | Why |
| --- | --- | --- |
| `TRADEPILOT_COOKIE_SECURE` | `true` | the site is HTTPS; the session cookie must never travel over plain HTTP |
| `TRADEPILOT_TRUST_PROXY_HEADERS` | `true` | the login brake counts each visitor by the LAST `X-Forwarded-For` entry (the one Tailscale adds), and only when the direct peer is a loopback address |

The script starts uvicorn with `--no-proxy-headers`, so the app's own rule above is the only
place that reads `X-Forwarded-For`. (uvicorn's default, used by the plain command in the
README, also replaces a `127.0.0.1` peer by the last `X-Forwarded-For` entry; the brake is then
per visitor as well. Checked on uvicorn 0.54.0, the version `requirements-lock.txt` pins.)

### Secure cookies and opening the site on this PC

With `TRADEPILOT_COOKIE_SECURE=true` the browser keeps the session cookie only on HTTPS pages
and on pages it treats as secure. Checked on 2026-11-24 in a Chromium browser (the Claude
desktop app's browser) on a copy of the app with secure cookies: logging in at
`http://localhost:<port>` worked (the cookie was set with `Secure` and sent back; the dashboard
and the API answered). `http://127.0.0.1:8000` was NOT tried (not allowed in that check, so as
not to touch your own session). Chromium usually treats `127.0.0.1` as secure too, but this is
not verified. On this PC use `http://localhost:8000` or the public HTTPS address. Other browsers
(older Firefox, Safari) may refuse a `Secure` cookie on plain `http://`: then use the HTTPS
address.

## One-time setup

1. Tailscale is installed and logged in on this PC (it already is).
2. In the Tailscale admin console (https://login.tailscale.com/admin/machines), open this
   machine (`desktop-k6v59e8`), menu "...", **Disable key expiry**. Otherwise the machine drops
   off the tailnet when its key expires (every 180 days by default) and the site goes down.
3. Funnel must be allowed for this machine in the tailnet policy (the admin console asks for it
   the first time you run the funnel command and shows a link).
4. Keep the PC awake while plugged in (run in an administrator PowerShell; check with
   `powercfg /query` afterwards):

       powercfg /change standby-timeout-ac 0
       powercfg /change hibernate-timeout-ac 0

   The screen may still turn off (`monitor-timeout-ac` does not matter). On battery the PC can
   still sleep; the site is down while it sleeps.

## Python packages and the lock file (2026-12-23)

`requirements.txt` says which libraries the app needs; `requirements-lock.txt` pins the exact versions the whole
test suite passed with (Python 3.11 on Windows). Install with both, in the repository folder:

    py -m venv .venv
    .\.venv\Scripts\python.exe -m pip install -r requirements.txt -c requirements-lock.txt

Take a newer library only through a pull request that refreshes the lock and nothing else, so the CI check runs
on the new versions first; not with `pip install -U` in this folder. A library added to `requirements.txt` goes into
the lock too, with everything it pulls in: `-c` pins only what the lock lists, and CI fails when it installed
something the lock does not have.

The live server still shares this development venv: `..\start_release.ps1` runs the release checkout with
`tradepilot\.venv\Scripts\python.exe`. A package installed or upgraded in the development folder therefore reaches
the live server at its next restart, with no test in between. A venv of the release checkout's own (installed from
the lock of the commit it runs) would end that; whether to set one up is the owner's decision, and nothing here
does it.

## Start the app

Manually, in a PowerShell window in the repository folder:

    powershell -NoProfile -ExecutionPolicy Bypass -File deploy\windows\start_tradepilot.ps1

It sets the two settings above, starts uvicorn on `127.0.0.1:8000`, writes everything to
`data\logs\tradepilot-YYYYMMDD.log` and starts the server again if it stops. If port 8000 is
already in use it does nothing (no second copy). Secrets stay in `.env`.

Automatically at your logon (registers a Task Scheduler task; read the script first):

    powershell -NoProfile -ExecutionPolicy Bypass -File deploy\windows\install_autostart.ps1

Remove it again with `-Uninstall`. The task runs as your user, only while you are logged on.
To keep the site up after a reboot without logging on you would need a task that runs whether
the user is logged on or not (it asks for your Windows password); not set up here.

### Page changes need a restart (one build, 2026-12-04)

The server reads `frontend/` (index.html, login.html and everything under `static/`) once at
start-up and serves that copy from memory (docs/WEB.md "One build"). An edit to a page file, or a
checkout that changes one, is served only after the app is restarted. Use the order stop, then
check out, then start: a server started in the middle of a checkout would keep a half-written page.
Browsers that still show the old page get «Шинэ хувилбар гарсан · хуудсыг дахин ачаална уу» with a
reload button. (The release launcher outside the repository, `../run_release.py`, still describes
checking out while the server runs; its docstring is the owner's to change.)

## Which commit the live server runs (CI, 2026-12-23)

Every pull request and every push to `main` runs the test suite on GitHub (`.github/workflows/tests.yml`:
Windows, Python 3.11 installed with the lock file, Node 24; the check "tests / pytest"). Move
`..\tradepilot-release` only to a `main` commit whose "tests / pytest" check is green, then restart in the order
stop, check out, start (above).

Two GitHub settings of the repository are the owner's to turn on: protect `main` (require a pull request and the
"pytest" check; the check can be picked only after the workflow has run once), and Dependabot alerts and security
updates, so that their pull requests go through the same check. Dependabot reads `requirements-lock.txt` because its
name ends in `.txt`; it skips a pip requirements file that ends in `.lock` (seen on public repositories, 2026-12-23).

## Before Funnel is turned on again (2026-12-17 audit)

The server that runs now (`..\start_release.ps1`, outside the repository) is for this PC only: it does not set
`TRADEPILOT_COOKIE_SECURE`. Before the site is public again, do these first:

1. A new session secret and a new password of at least 16 characters (a copy of `.env` has been shared before; see
   "After the .env was shared" below).
2. `TRADEPILOT_COOKIE_SECURE=true` in the launcher that runs behind Funnel (as `deploy/windows/start_tradepilot.ps1`
   sets it): the session cookie then never travels over plain HTTP, and every answer carries HSTS (one year).
3. Only your own Windows account may read the project folder: the Desktop folder lets every local account change it
   (the audit found `Users: Modify`). The owner decides and runs this himself, in PowerShell, for example:

       icacls "<the folder that holds tradepilot and tradepilot-release>" /inheritance:r /grant:r "${env:USERNAME}:(OI)(CI)F" "SYSTEM:(OI)(CI)F" "Administrators:(OI)(CI)F"

   Check afterwards that the server still starts and can write `tradepilot\data\`.

## Turn Funnel on, check it, turn it off

    tailscale funnel --bg 8000        # public HTTPS -> 127.0.0.1:8000; --bg keeps it after a reboot
    tailscale funnel status           # shows the public URL and what it forwards to
    tailscale funnel --https=443 off  # turns the public address off (or: tailscale funnel reset)

`tailscale serve status` shows the same configuration.

## Checks after starting

1. On this PC: `curl http://127.0.0.1:8000/api/health` answers `"status":"ok"`.
2. From a phone on mobile data (not your Wi-Fi): open the public address. The login page loads
   over HTTPS. `https://desktop-k6v59e8.tailc19013.ts.net/api/state` without logging in answers
   `{"detail":"login required"}`.
3. Log in from the phone. The dashboard shows a live price and "ok".
4. Log out on the phone; the page goes back to the login page.
5. One wrong password from the phone, then the right one from this PC: the PC gets in at once
   (the brake counts the phone's address only).
6. In the log (`data\logs\...`) no error lines after start-up. Since 2026-12-16, from the app's start-up on
   (after uvicorn's first two lines), the app's lines and uvicorn's carry their UTC time and level
   (`2026-12-16 12:28:00 UTC INFO tradepilot.web: ...`, `2026-12-16 12:28:01 UTC INFO 127.0.0.1:... - "GET ..."`);
   look for the levels ERROR and WARNING. The app's info lines (calendar, digest, headlines, backups) are kept too.
7. When the server was down or the PC slept, the page says so: a system alert «Сервер 12.15 17:21–12.16 08:00
   хооронд (14 цаг 39 мин) ажиллаагүй ...» or «Компьютер ... унтсан ...», «Сервер өнөөдрийн N%-д ажилласан» under
   «Өнөөдрийн дохио», and «Ажилласан хугацаа» on «Тохиргоо» (the record: `data\server_runs.db`, backed up with
   the rest).
8. After a reboot and logon (with the task installed): steps 1 and 2 again.

## After the .env was shared (in an archive, for example)

The `.env` holds the login hash, the session secret and any SMTP password or API key. If a copy
of it left this PC, change them. On this PC, in the repository folder:

1. New session secret (every session cookie made with the old one stops working; only the
   `TRADEPILOT_SESSION_SECRET` line changes, every other line stays byte for byte; the new value
   is not shown):

       .\.venv\Scripts\python.exe -m backend.scripts.rotate_session_secret
       (another file: ... -m backend.scripts.rotate_session_secret --env D:\path\to\.env)

2. New password (it also writes another new session secret):

       .\.venv\Scripts\python.exe -m backend.scripts.set_password

3. Replace every other secret that was in the file at its provider (the SMTP / Gmail app
   password, a Twelve Data key) and put the new values into `.env` by hand.
4. Restart the app (stop the window or task running `start_tradepilot.ps1`, start it again).
   Every browser has to log in again.
5. Next time share `.env.example` only, never `.env`.

## The journal file is migrated once

The first start of the version of 2026-11-24 (evening) migrates `data\signals.db` to schema 2
(the feed is part of every key). It writes a copy first, `data\signals.db.v1-backup-<UTC time>`,
then changes the file in one transaction; the log says so (`journal: schema 1 found; a backup
was written ...`). Later starts change nothing. Keep the copy until the dashboard's outcomes look
right; the older program cannot read the migrated file.

## Backups of the data (2026-12-16)

The records in `data\` cannot be downloaded again: the signal journal (with the E1 and S1 experiments),
the chart paper account, the level predictions, the news audit and digests, the hand-typed MT5 readings,
since 2026-12-20 the prediction ledger (`prediction_ledger.db`) and the cone's forward log
(`cone_forecasts.db`), since 2026-12-23 the long-lookback cone's (`volcone_daily.db`), and once it exists that of
the cone that follows the present (`volcone_now.db`): a row that is lost can never be written again.
`.gitignore` keeps them out of git, so `git clean -fdx`, a deleted folder or a disk fault would end them.

**The server makes the backups itself** when `TRADEPILOT_BACKUP_DIR` names a folder (empty: off). One
minute after start-up, and then whenever the newest whole backup is a day old (`TRADEPILOT_BACKUP_HOURS`),
it writes `<folder>\<YYYYMMDDTHHMMSSZ>\` (UTC) with:

- every database (`*.db`, `*.sqlite3`) and JSON file at the top of `data\`, and every file a setting
  names (the MT5 readings CSV among them). Databases are copied with SQLite's backup function from a
  read-only connection, so the live files are never written; each copy must pass `PRAGMA quick_check`;
- `manifest.json`: each file with its source, size, SHA-256, check and schema version, and `"ok"`.

Not copied: `.env` (keep your password somewhere else; `set_password` writes a new one), the price
histories (downloaded again), your hand-made export of daily prices (`xauusd_daily_spot.csv`: keep a copy
yourself, "The long-lookback cone" below), the logs, the journal's migration copies, anything in a subfolder.
Kept: the newest backup of each of the last 14 days and 8 weeks (`TRADEPILOT_BACKUP_KEEP_DAILY`,
`TRADEPILOT_BACKUP_KEEP_WEEKLY`); nothing else in the folder is touched. A day's backup is about 4 MB.
The cone's files sit at the top of `data\` and are copied too: the forward log, the back-test record
(`volcone_record.json`) and the candle store `volcone_candles.db`. The store could be rebuilt from Binance,
but it is copied all the same and adds about 4 MB a year of history to each backup (an estimate).
A failed backup is a system alert on the page (and an e-mail with SMTP set up), tried again an hour later.
«Тохиргоо» → «Өгөгдлийн төлөв» → «Нөөц хуулбар» shows the last whole backup and the folder.

On the owner's PC the release launcher sets the folder (`..\start_release.ps1`:
`TRADEPILOT_BACKUP_DIR=..\tradepilot-backups`, outside both checkouts). That still sits on the same
disk: once a month, copy the newest backup folder to a USB stick, or point the folder at a synced
cloud folder if you want the copies to leave the PC.

By hand, with the server running or not (`--list` shows the backups):

    .venv\Scripts\python.exe -m backend.scripts.backup_data --dest E:\tradepilot-copy

**Restoring** a file (the journal, say):

1. Stop the server.
2. Rename the damaged file (`data\signals.db` → `data\signals.db.broken`), never delete it first.
3. Copy the file from the backup folder into `data\`. Take every file you restore from the same backup
   folder: they were copied within seconds of each other.
4. Start the server and check the dashboard's history.

## The volatility cone and the prediction ledger (2026-12-20)

This version brings «Хэлбэлзлийн хүрээ» (docs/WEB.md "The volatility cone") and «Таамаг» / «Таамгийн бүртгэл»
(docs/WEB.md "The prediction ledger"). Both only measure; neither touches a signal. Neither writes a forward row
before its pre-registration is frozen, so the code can run before the freeze: the panels then say «Шууд бүртгэл
эхлээгүй.» and «Бүртгэлийн дүрэм (урьдчилсан бүртгэл) хараахан батлагдаагүй тул таамаг бичихгүй.»

After the merge, in this order:

1. **Read and approve both pre-registrations**: `docs\prereg\2026-12-20-volcone-v1.md` and
   `docs\prereg\2026-12-20-prediction-ledger.md` (each with its `.json`). They fix what is claimed, the model, the
   reading rule and what was looked at before. A change to a text is made now, before its `.sha256` exists; after
   the freeze a change needs a new model version (the cone) or a new rule id (the ledger).
2. **The freeze: write the two `.sha256` files** in `docs\prereg\`, as plain text (ASCII or UTF-8, with or without a
   BOM; UTF-16 with a BOM, which PowerShell 5.1's `>` writes, is read too, as by the S1 reader).
   - `2026-12-20-volcone-v1.sha256`: the three lines that

         .venv\Scripts\python.exe -m backend.scripts.evaluate_volcone --hashes

     prints in the `tradepilot` folder (a `#` line with the informational hash of `core/volcone.py`, then the
     LF-form hashes of the `.md` and the `.json`; the cone accepts the LF form only), then a line
     `frozen <YYYY-MM-DD hh:mm:ss> UTC`.
   - `2026-12-20-prediction-ledger.sha256`, in the S1 file's format: `<sha256>  2026-12-20-prediction-ledger.md`,
     `<sha256>  2026-12-20-prediction-ledger.json`, `frozen <UTC time>`. Any line-ending form of a hash is accepted,
     so `(Get-FileHash docs\prereg\2026-12-20-prediction-ledger.md -Algorithm SHA256).Hash.ToLower()` will do.
     Anything else only as a `#` comment: a hash line naming a file that is not in `docs\prereg` stops the ledger
     (`prereg_mismatch`). Once the first ledger row exists, never rewrite the `.md`'s line, not even to another
     line-ending form of the same text: the server compares it with the hash stored with its first row
     (`prereg_changed`, and nothing more is written).

   Commit both files. The server reads them from the checkout it runs from (on this PC
   `..\tradepilot-release\docs\prereg`), so they reach it with the release checkout of the next step.
3. **Restart** in the order stop, check out, start ("Page changes need a restart" above): the new page, the two
   new threads and the frozen files come only with a restart.
4. On the first start with the live feed nothing is to be done by hand:
   - the cone's candle store `data\volcone_candles.db` fills itself through the source's history call: on Binance
     about 27 or 28 calls in a few minutes (at most 120 a day; a 418 or 429 pauses it for at least 15 minutes, also
     across a restart). Its state is in `/api/vol-cone` → `history.fill` and on the panel's fill line;
   - the ledger loads the last 90 days of M15 candles at every start (about 6 Binance requests, also before the
     freeze);
   - the cone's forward rows begin at the next origin: 4 h at 00, 04, 08, 12, 16 and 20 UTC (08:00, 12:00, 16:00,
     20:00, 00:00, 04:00 in Ulaanbaatar), 24 h at 04:00 UTC (12:00 in Ulaanbaatar), 7 d on Monday 04:00 UTC. Ledger
     rows begin at the next M15 close with the feed ok and the market open. Rows exist only for moments at which
     the server runs: both records are a sample of its hours.
5. **Run the cone's back-test once**, when the fill is done (`history.fill.state` "idle" and `exhausted` true), in
   the `tradepilot` folder (the one whose `data\` the server uses; `..\start_release.ps1` sets it), with the server
   running or not:

       .venv\Scripts\python.exe -m backend.scripts.evaluate_volcone --source binance --symbol XAUUSDT

   It opens `data\volcone_candles.db` read-only and writes `data\volcone_record.json` (whole or not at all) and
   `docs\reports\<date>-volcone-backtest.md` (about 20 s for a year of candles). The server picks the record up
   without a restart. From another folder pass `--store` and `--out` pointing at the server's `data\`: by default the
   script uses the `data\` of its own checkout. Run it again whenever a newer back-test is wanted; the back-test is
   exploratory, the forward log is the evidence.
6. **Check**: `/api/vol-cone?horizon=4h` answers `status` "ready", «3 сар» and «1 жил» available and «Урт хугацаа»
   unavailable (`history_too_short`: Binance's history is too short before 2027-12-09), `prereg.sha256` set, the
   records' `forward.available` true and, after step 5, `record_file.available` true. `/api/ledger/latest` shows
   `prereg.ok` true and `writer.state` "writing" (on a weekend its `status` stays "unavailable" with
   `market_closed`). Before the freeze both say `no_prereg`.

New files in `data\`, all in the daily backups: `volcone_candles.db`, `cone_forecasts.db` (with the first forward
row), `volcone_record.json` (from the script) and `prediction_ledger.db` (with the first ledger row;
`TRADEPILOT_PREDICTION_LEDGER_PATH`). Do not edit or delete them by hand: the tables refuse changes, and a lost
forward row or ledger row can never be written again.

## The long-lookback cone (2026-12-23)

This version brings «Урт хугацаа (spot өдрийн)» (docs/WEB.md "The long-lookback cone"): bands for 1 and 5 trading days
from your own file of daily spot prices. It only measures and touches no signal. A band is a percentile of that file, so
until you freeze the pre-registration nobody sees one: the card says why, the server writes no row, the back-test script
computes nothing. The code can run before the freeze.

**Where this stands:** steps 1 to 7 were done on 2026-12-24 (`frozen 2026-12-24 07:58:06 UTC`; the report of step 7 is
`docs\reports\2026-12-24-volcone-daily-backtest.md`). What is left for you is the monthly export at the end of this
section. Never edit the text, its `.json`, the `.sha256`, `core\volcone_daily.py` or `core\volcone.py` any more. The
steps stay here for the next pre-registration.

The file is Investing.com's data and this repository is public. Never commit it, attach it to a pull request or paste
rows of it anywhere. Keep the registered export (the one the pre-registration names by its SHA-256) in a private folder
outside both checkouts as well: the backups do not copy it, and the back-test runs on exactly those bytes.

After the merge, in this order:

1. **Read and approve the text**: `docs\prereg\2026-12-23-volcone-v2-daily.md` (its numbers are repeated in the `.json`).
   It fixes what is claimed, the data, the model, the reading rules and what was looked at before. A change to the text
   is made now; after the freeze a change needs a new model version (the next free number, now 4) and a new text.
2. **Print the hash lines**, in the `tradepilot` folder with the merged `main` checked out:

       .venv\Scripts\python.exe -m backend.scripts.evaluate_volcone_daily --hashes

   It reads no price file and works before the freeze. It prints a `#` line, one line `<sha256>  <file>` each for the
   `.md` and the `.json`, and the freeze line as a comment with the present UTC time. It refuses (exit code 2) with
   `code_changed` when the `.json` does not describe the code beside it (a freeze would then open nothing), or with
   `prereg_unreadable`.
3. **The freeze: write `docs\prereg\2026-12-23-volcone-v2-daily.sha256`** as plain text (UTF-8, or UTF-16 with a BOM):
   the two hash lines, and one line without a `#`

       frozen <YYYY-MM-DD hh:mm:ss> UTC

   with the moment of your approval **in UTC, not local time** (Ulaanbaatar is 8 hours ahead: 20:00 there is 12:00 UTC).
   Take it from the comment that `--hashes` printed. Local time written as UTC lies in the future: everything then stays
   closed with `frozen_later` until that moment. Give the seconds too: a time without them, and a date alone (it counts as
   00:00 UTC of that day), are accepted as well, but they name another moment than your approval. Any other line that is
   not a `#` comment, a missing `frozen` line or a time in any other form closes it with `prereg_changed`. The time also
   ends the transfer test (step 7), so never edit
   the line after the back-test has run.
4. **Commit that file and merge it** through a pull request like any other change ("Which commit the live server runs"
   above). The price file is not part of it. If the check "tests / pytest" fails in `test_evaluate_volcone_daily.py` with
   `frozen_later`, the time in the `frozen` line is local time: correct it to UTC in the same pull request, before the
   merge.
5. **Deploy** that `main` commit to `..\tradepilot-release` in the order stop, check out, start ("Page changes need a
   restart" above). The server and the scripts read the pre-registration of the checkout they run from. A checkout under
   a running server closes this cone with `code_changed` whenever it changes the pinned code, until the restart.
6. **Import the registered file.** The server runs the release checkout on the data folder of `tradepilot`, so name the
   target with `--to`: without it the script writes into the `data\` of its own checkout, which the server does not
   read. In `..\tradepilot-release`, first with `--check` (everything but the writing), then without it:

       ..\tradepilot\.venv\Scripts\python.exe -m backend.scripts.import_xauusd_daily "<the export.csv>" --to ..\tradepilot\data\xauusd_daily_spot.csv --check
       ..\tradepilot\.venv\Scripts\python.exe -m backend.scripts.import_xauusd_daily "<the export.csv>" --to ..\tradepilot\data\xauusd_daily_spot.csv

   It prints dates, counts and codes, never a price. "(the registered file)" must stand behind the `sha256`. Exit code 0:
   installed, already in place, or (`--check`) would be installed; 2: refused, nothing changed (the table below). The
   server takes the file within seconds, no restart. Do not open and save the export in Excel first: one changed byte
   and it is no longer the registered file.
7. **Run the back-test once**, when version 1's candle store is filled (`/api/vol-cone` → `history.fill.state` "idle" and
   `exhausted` true) and before the first monthly re-export, in `..\tradepilot-release`, with the server running or not:

       ..\tradepilot\.venv\Scripts\python.exe -m backend.scripts.evaluate_volcone_daily --file ..\tradepilot\data\xauusd_daily_spot.csv --store ..\tradepilot\data\volcone_candles.db --out ..\tradepilot\data\volcone_daily_record.json --report ..\tradepilot\docs\reports\<date>-volcone-daily-backtest.md

   (one line; `--source binance --symbol XAUUSDT` are the defaults.) It works everything out twice, in two processes,
   and writes only when both agree: `data\volcone_daily_record.json`, which the server picks up without a restart, and a
   report in Mongolian (without `--report` it lands in the release checkout). Both hold counts, shares, dates and
   hashes, no price. Commit the report from a branch of the `tradepilot` folder. A repeat must give the same walk, else
   it is refused and the stored record stays; there is no second walk on a later export.
8. **Check** `/api/vol-cone-daily` (after logging in): `prereg.sha256` set and `prereg.reason` null; `data.reason` null,
   `data.sha256` the registered file's; `status` "ready" ("market_closed" on a weekend or holiday);
   `record_file.available` true; in each model's `record`, `walk.available` and `forward.available` true. The forward
   rows begin at the next origin, `horizons.1d.next_origin` and `horizons.5d.next_origin`: 04:00 UTC (12:00 in
   Ulaanbaatar) of every trading day, and of every fifth one. Rows exist only for origins at which the server runs with
   the feed ok; one that was missed is never written later.

**When the import refuses** (exit code 2, `REFUSED (<code>)`, nothing was changed). The marked ones (\*) go through with
`--accept-changes`, after you have looked at the dates it prints; the others never do.

| Code | What it means | What to do |
| --- | --- | --- |
| `not_registered` \* | nothing is in place yet and this is not the registered file | import the registered export first, then a newer one over it |
| `rows_lost` \* | days that the file in place used are missing from the export | usually an older or shorter export: export again from 1970 on |
| `rows_inserted` \* | days appeared between the ones the file in place used | look at the dates: the vendor changed its history |
| `closes_changed` \* | more than 5 used closes differ from the file in place (up to 5 are taken and their dates printed) | look at the dates: the vendor corrected its history, or it is another instrument |
| `in_place_refused` \* | the file in place is itself damaged, so nothing can be compared | import a good export with `--accept-changes`: the registered one first, then the newest |
| `no_export` | the export cannot be read | check the path, close the program that has it open |
| `too_large`, `not_text`, `header`, `date_format`, `number_format`, `too_few_rows`, `order` | it is not the site's own English CSV (over 5,000,000 bytes, an Excel file, another language, dates not MM/DD/YYYY, a decimal comma, a cut file, not newest first) | export again in English and do not save it from another program |
| `future_date` | its newest row lies after tomorrow (UTC) | check this PC's clock |
| `ohlc`, `price`, `weekend_row`, `gap`, `implausible_return` | a price outside its day's high and low, a zero, a Saturday row or an old Sunday row, more than 7 days between two rows, a close too far from the one before it | export again; if it stays, do not use this file |
| `start_missing` | there is no row for 1974-12-31 | export from 1970 on |
| `not_a_csv_name`, `is_a_folder`, `no_folder` | `--to` does not name a `.csv` file in an existing folder | correct `--to` |
| `tracked_place` | git tracks that place, does not ignore it, or cannot be asked | use the `data\` folder: the prices must not be published |
| `in_place_unreadable`, `in_place_too_large` | the file in place cannot be read, or is over 5,000,000 bytes and so surely another file | check `--to` |
| `locked`, `write_failed` | another program has the target open or it is write-protected; or the disk refused | close that program, try again |

**The back-test's other options and refusals.**

- `--hashes`: step 2. `--structure`: the dates and counts of a daily file (`--file PATH`), nothing worked out from a
  price; it says whether it is the registered file, or refuses with one of the loader's codes above. Both work before
  the freeze and write nothing.
- `--no-transfer`: leaves out the exploratory part on the feed's stored candles; the walk is the same. A later run with
  the store adds that part. Over a record that already has the part it takes it out, until the next run with the store.
- Exit code 0: done. 1: the record is in place, but the report could not be written (run it again, the walk will be the
  same). 2: refused, `REFUSED (<code>)`, nothing was written.
- `no_prereg`, `prereg_changed`, `code_changed`: not frozen, or not what was frozen, in the checkout the script runs from.
- `frozen_later`: the time in the `.sha256` lies in the future, most often local time written as UTC. Wait for it, or
  correct the line before anything has run (commit, merge, deploy again).
- `no_file`, `other_file`: the daily file cannot be read, or is not the registered one. After a monthly re-export the one
  in place is not: name your own copy of the registered export with `--file`.
- `no_candles`, `no_windows`: the candle store cannot be read or holds no candle of that feed; or it holds no window that
  ended before the freeze (a new or half-filled store). Let version 1's fill finish, or pass `--no-transfer`.
- `other_freeze`: a record made under the same text is there, but the `frozen` line now says another time than when it
  was made. Put the line back.
- `walks_differ`, `walk_crashed`: the two calculations do not agree, or one crashed. Run it again; this PC has given such
  faults.
- `another_walk`, `not_this_record`: the stored record holds another result, or `--out` names some other file. Neither is
  overwritten: find out why before you move it away.
- `other_origins`, `changed_meanwhile`, `no_folder`, `not_a_report_name`, `write_failed`: the dates do not give the
  registered number of origins; the text or the file changed during the run; `--out` or `--report` names a folder that is
  not there; `--report` does not end in `.md`; the disk refused.

**Once a month, a new export.** Export the whole daily history again (from 1970 on, in English) and import it as in step
6, `--check` first. The page asks for one when the last used day is more than 45 days old; above 100 days there is no band
and no forward row (`file_expired`) until a new file is in. The script compares the days both files use, prints what
changed, and keeps the file before it as `data\xauusd_daily_spot.previous.csv` (one only: the next import replaces it).
The bands take the new file at once, each forward row names the file it came from, and the back-test is not repeated.

**Backups and restoring.** The daily backup copies `data\volcone_daily.db` (the forward log; it is there from its first
row on) and `data\volcone_daily_record.json`. It does **not** copy `xauusd_daily_spot.csv` or
`xauusd_daily_spot.previous.csv`: it takes only databases and JSON files, and no setting names these two. That loses no
record, since every forward row holds its own prices and the file's SHA-256, but a copy of each export is yours to keep.
To restore ("Restoring" above): take `volcone_daily.db`, `volcone_daily_record.json` and version 1's
`volcone_candles.db` from the same backup folder, then import the registered export and after it the newest one. Without
a file in place the script takes only the registered one. Do not edit or delete the forward log: the table refuses
changes, and a lost row can never be written again.

## The cone that follows the present (2026-12-24)

This version brings «Одоогийн хэлбэлзэл» (docs/WEB.md "The cone that follows the present"), the volatility cone's model
version 3: one band for the close 1 trading day later, with the shape from your daily file and the width from the feed's
last 74 trading days. It only measures and touches no signal, and the cards, files and logs of versions 1 and 2 stay as
they are.

**Where this stands:** you approved the text on 2026-12-24, and steps 1 to 3 are done (`frozen 2026-12-24 16:56:16 UTC`);
nothing has been run. Go on with step 4 or, once that file is merged, with step 5. Never edit the text, its `.json`, the
`.sha256`, `core\volcone_now.py`, `core\volcone_daily.py` or `core\volcone.py` any more. Until step 6 is done the server
works out no size and no band of this model, writes no row, and the page looks as before.

In this order:

1. **Read and approve the text**: `docs\prereg\2026-12-24-volcone-v3-now.md` (its numbers are repeated in the `.json`).
   It fixes what is claimed, the model, the four conditions, what a PASS and a NOT PASSED lead to, and what was seen
   before. Read sections 6 and 10 above all: after a PASS a verdict of the forward log may take the band off the page by
   itself, and after a NOT PASSED the band is never shown and nothing is tried again. Changes are made now, by asking
   for them: after the freeze a change needs a new model version (the next free number, 4) and a new text.
2. **Print the hash lines**, in the `tradepilot` folder with the merged `main` checked out:

       .venv\Scripts\python.exe -m backend.scripts.evaluate_volcone_now --hashes

   It reads no price file and works before the freeze: a `#` line, one line `<sha256>  <file>` each for the `.md` and
   the `.json`, and the freeze line as a comment with the present UTC time. It refuses with `code_changed` when the
   `.json` does not describe the code beside it.
3. **The freeze: write `docs\prereg\2026-12-24-volcone-v3-now.sha256`**, exactly as for the long-lookback cone (its step
   3 above): the two hash lines, and one line without a `#`

       frozen <YYYY-MM-DD hh:mm:ss> UTC

   with the moment of your approval in UTC, not local time. From then on nobody edits the text, its `.json`, the
   `.sha256`, `core\volcone_now.py`, `core\volcone_daily.py` or `core\volcone.py`: one changed character closes this
   model (`code_changed`, `prereg_changed`), and an edit of the last two closes version 2 as well.
4. **Commit that file and merge it** through a pull request whose check "tests / pytest" is green. No price file belongs
   in it. If the check fails in `test_volcone_now_prereg.py` with `frozen_later`, the time in the `frozen` line is local
   time: correct it to UTC in the same pull request.
5. **Deploy** that `main` commit to `..\tradepilot-release` in the order stop, check out, start.
6. **The one run**, in `..\tradepilot-release`, with the server running or not. It needs the registered export, byte for
   byte (the one the long-lookback cone's back-test ran on). If you have imported a newer export since, the file in
   place is another one: name your own copy of the registered one with `--file`. Version 1's candle store must be filled
   (`/api/vol-cone` → `history.fill.state` "idle" and `exhausted` true) and must reach past the freeze: when the server was
   off since then, start it first and give it a few minutes.

       ..\tradepilot\.venv\Scripts\python.exe -m backend.scripts.evaluate_volcone_now --file ..\tradepilot\data\xauusd_daily_spot.csv --store ..\tradepilot\data\volcone_candles.db --out ..\tradepilot\data\volcone_now_record.json --report ..\tradepilot\docs\reports\<date>-volcone-now-backtest.md

   (one line.) It works everything out twice, in two processes, finds version 2's published counts again on the way, and
   writes only when all of it agrees: the record `data\volcone_now_record.json`, which the server picks up without a
   restart, and a report in Mongolian. Both hold counts, shares, dates and hashes, no price. Commit the report from a
   branch of the `tradepilot` folder, whatever it says. There is no second walk, neither on a later export nor with
   other numbers.
7. **Check** `/api/vol-cone-now` (after logging in): `prereg.sha256` set and `prereg.reason` null,
   `record_file.available` true, `verdict.passed` true or false.

What happens then follows from the text, without a new question to you:

- **PASS** (`verdict.passed` true): the card «Хэлбэлзлийн хүрээ · Одоогийн хэлбэлзэл» stands before the long-lookback
  cone's on «Шууд самбар», with the band and the measured shares, and the forward log begins at the next 04:00 UTC
  (12:00 in Ulaanbaatar) of a trading day. Rows exist only for days on which the server runs at that moment with the
  feed ok. A PASS is not a confirmation: the history is publicly known. When too few closes of a whole block of 60 lay
  inside (30 or fewer in the 68% band, or 51 or fewer in the 95% band), or the evaluation at 300 closes says "too
  narrow", the server takes the band off by itself, for good, and a line under the long-lookback cone says on which day
  and with which counts. Nothing is to be switched off or on by hand.
- **NOT PASSED** (`verdict.passed` false, `status` "not_passed"): the band is never shown and no row is written. One
  line under the long-lookback cone's card says that it was tried and which condition failed, and how large the moves
  are now. The work on version 3 ends there.

**When there is no band after a PASS**, the card says why. `not_verified`: the candle store has not closed its gap up to
the last 04:00 UTC yet (a server that was off then); it comes by itself. `no_candle`: the feed had none at 04:00; the
next size comes at the next one. `too_few_days`: a new feed needs 75 day prices, out of its history or by waiting.
`file_expired`: the monthly export is overdue (above). `log_unavailable`: `data\volcone_now.db` cannot be read; see that
no other program holds it, else restore it.

**The script's other options and refusals** (exit code 2, `REFUSED (<code>)`, nothing was written) are the long-lookback
cone's (above), with these differences:

- `--counts` stands in place of `--structure`: how many origins the walk has on a daily file, from row numbers and dates
  alone. It works before the freeze.
- `--no-transfer` leaves out the test on the feed's candles and the conversion. Both can be added once, by a later run
  with the store; until then the page does not compare the present moves with the usual ones. Once they are in the
  record they are not taken out or worked out differently again (`another_transfer`): give the same candles.
- `no_windows` also stands for a store with fewer than 75 trading days before the freeze.
- `candles_end_early`, `candles_hole`: the candles end before the freeze, or the store has a part that is not filled yet
  (between two others, or at its old end while `exhausted` is still false).
  The test on the feed's candles is worked out once, so it does not start on part of them: let the server run until its
  store is whole, then run again.
- A run that is repeated, or that adds the test on the feed's candles, keeps the date at which the walk was worked out.
- `older_differs`: version 2's bands, worked out again inside this run, do not give its published counts. Something has
  changed; find out what before another run.

**New files in `data\`**, both in the daily backups: `volcone_now_record.json` (from step 6) and `volcone_now.db` (the
forward log, only after a PASS and from its first row on). There is no new setting, no new request to Binance and no new
monthly work: the export you make for the long-lookback cone serves both. To restore ("Restoring" above), take
`volcone_now.db`, `volcone_now_record.json` and version 1's `volcone_candles.db` from the same backup folder. Do not
edit or delete the forward log: the table refuses changes, a lost row can never be written again, and without its rows
the server no longer knows that the band was taken off.

## Turning the AI digest on (Phase 8)

The digest starts **disabled** (`TRADEPILOT_DIGEST_ENABLED=false`): no headline is read, no request
goes to an AI service, and every signal is graded B with the reason `disabled`. Two services can write it:
OpenAI (default model `gpt-6-luna`) or Gemini. `TRADEPILOT_DIGEST_PROVIDER=auto` (the default) uses OpenAI
when an OpenAI key is set, else Gemini; `openai` or `gemini` picks one outright (a service picked without
its own key stays `disabled` / `no_key`: the other service's key is never used). To turn it on:

1. Get an API key: OpenAI (https://platform.openai.com, "API keys", on the owner's account with credit) or
   Gemini (Google AI Studio, https://aistudio.google.com, "Get API key"; on 2026-12-04 Google answered
   the owner's key with HTTP 403 "free tier is not available for this project": that project needs
   billing). Keep it to yourself: never paste it into a chat, an issue or git.
2. Open `.env` on this PC and add, by hand, `TRADEPILOT_DIGEST_ENABLED=true` and the key:
   `TRADEPILOT_OPENAI_API_KEY=<the key>` (enough for OpenAI with `auto`) or `TRADEPILOT_GEMINI_API_KEY=<the key>`
   (optional: `TRADEPILOT_OPENAI_MODEL=` / `TRADEPILOT_GEMINI_MODEL=` when a default model is retired;
   see `.env.example`).
3. Restart the app. Two threads start: the headlines (Fed and BLS feeds every 30 minutes) and the
   digest (one request per UTC hour, about 2 minutes past the hour; at most
   `TRADEPILOT_DIGEST_MAX_REQUESTS_PER_DAY`, default 30). With the switch on but no key, nothing
   runs: no headline is read, no file is created, and the digest says `disabled` (`no_key`).
4. Check: the dashboard's «AI мэдээний нэгтгэл» card (its line «Загвар: gpt-6-luna (OpenAI)» names the
   service that made the digest shown; right after a switch the current hour's slot may still be the old
   service's, under its own name, and the new one starts with the next hour), or `/api/news` ->
   `digest.provider`, `digest.model`, `digest.status`
   (`ready`, `stale`, `error` with `error_reason`, `no_evidence`). The log says at start-up
   `digest: provider openai, model gpt-6-luna`.

The first start of this version migrates `data\signals.db` to schema 4 (grade columns), with a copy
first (`signals.db.v3-backup-<UTC time>`); the rows already there become grade B `before_phase8`.
New files: `data\news_digests.db` and `data\news_headlines.db` (created only once the digest is on and has a key).

Both adapters were built from the services' documentation (Gemini 2026-12-03, OpenAI 2026-12-04) and
tested against answers in the documented shape only; neither has made a real digest yet. If the first slots
show `error` with `http_400` (Gemini) or `bad_request` (OpenAI), the request shape may have changed: tell
Claude, with the `error_reason` shown. OpenAI's `quota` means no credit or a spend limit (retrying does not
help), `throttled` too many requests, `unauthorized` a wrong key.

## Known limits

- The site is up only while this PC is on, awake, online and logged on (with the task).
- Sessions ended with "log out" are remembered in memory: a restart of the app forgets them
  (a copied cookie of such a session would work again until it expires, 12 hours at most).
- The login brake's counts are in memory as well.
- Offering signals to the public is regulated in some countries (docs/PLAN.md section 9): the
  site is for the owner.

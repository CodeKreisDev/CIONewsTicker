# CIONewsTicker — CIO Info Agent

Telegram bot that delivers a daily, relevance-filtered news briefing to a
single CIO, curated from public RSS feeds and scored by an LLM. See
[`_bmad-output/planning-artifacts/`](_bmad-output/planning-artifacts) for the
product brief, PRD, domain model, and architecture spine that drive this
implementation.

## Setup

Requires Python 3.12+ and [`uv`](https://docs.astral.sh/uv/).

```bash
uv sync
```

### Required environment variables

| Variable | Purpose |
|----------|---------|
| `TELEGRAM_BOT_TOKEN` | Telegram Bot API token (from [@BotFather](https://t.me/BotFather)) |
| `TELEGRAM_CHAT_ID` | The single whitelisted chat ID allowed to use the bot |
| `ANTHROPIC_API_KEY` | Anthropic API key for Claude |

Set these in the process environment or in a `.env` file in the working
directory (copy `.env.example`). Both commands load that file without overwriting existing process
environment variables; it is ignored by Git and must never be committed.
A missing or blank value fails fast with `MissingConfigError`; the chat ID
must be the positive numeric ID of the CIO's private Telegram chat, not a group.

Optional environment variables:

| Variable | Default | Purpose |
|----------|---------|---------|
| `CIO_DB_PATH` | `data/cionews.db` | Shared SQLite database path |
| `LLM_PROVIDER` | automatic | `anthropic` or `openai`; defaults to Anthropic when `ANTHROPIC_API_KEY` is present, otherwise OpenAI |
| `LLM_MODEL` | `claude-haiku-4-5` for Anthropic; `gpt-5.6-luna` for OpenAI | Provider model for scoring and summaries |
| `HEALTHCHECK_BRIEFING_URL`, `HEALTHCHECK_BOT_URL` | — | Addresses of the external monitor, see [Alarm](#alarm) |
| `CIO_BACKUP_DIR` | `sicherungen` next to the database | Folder for the daily backups |
| `SCAN_REPO_URL` | — | Repository to compare with the news, see [Repository scan](#repository-scan) |
| `LLM_API_KEY` | — | OpenAI API key, required only for the OpenAI provider |

Use the same database and environment in both processes. Configure a model
available to your provider account, and set a provider-side spending limit:
the application does not guarantee a monthly cost ceiling.

## Permanent operation on Windows

[`deploy/windows/dienste.ps1`](deploy/windows/dienste.ps1) installs the application for the
current user, without administrator rights:

```powershell
powershell -ExecutionPolicy Bypass -File deploy\windows\dienste.ps1 installieren
```

It copies the program to `%LOCALAPPDATA%\CIONewsticker`, together with `.env` and the
database if that folder has none yet. From then on only that folder counts: change settings
in its `.env` and apply them with `neustart`. Changes in this repository take effect with the
next `installieren`. Do not start the processes from the repository folder as well.

The Windows Task Scheduler starts both processes at logon and starts them again within five
minutes if one has ended. Other actions: `status`, `neustart`, `stoppen`, `entfernen`, and
`wiederherstellen -Sicherung <file>`. After restoring a backup from before today's delivery,
today's briefing is sent again.

Nothing runs while the computer is off, asleep or logged off. The briefing then follows within
about five minutes after it is back online, on the same weekday until 23:55. Articles of a
prepared briefing that was never delivered are candidates for the next one. `CIO_DB_PATH` is
not supported by the script.

### Alarm

Create two checks at [Healthchecks.io](https://healthchecks.io), both with a *Cron* schedule,
time zone `Europe/Berlin`, and put their ping URLs into `.env`:

| Variable | Schedule | Raises the alarm if |
|----------|----------|---------------------|
| `HEALTHCHECK_BRIEFING_URL` | `0 7 * * 1-5` | no briefing was delivered, only the failure notice was sent, or the delivery is uncertain |
| `HEALTHCHECK_BOT_URL` | `0 7 * * 1-5` | the bot is not running or cannot reach Telegram |

The grace time decides when the e-mail is sent: with 3 hours, at 10:00. Only the address is
called; no content is transmitted. After the next `neustart`, make sure that Healthchecks.io
shows a first ping for both checks: a check that was never called raises no alarm. Before
holidays, stop the application or switch the computer off first and pause the checks then,
because every ping ends the pause.

### Backups

The scheduler backs up the database once a day and keeps the latest 14 copies. They are on the
same disk unless `CIO_BACKUP_DIR` names another one.

## Repository scan

With `SCAN_REPO_URL`, every article of the briefing is compared with the components of that
repository: npm packages from `pnpm-lock.yaml`, Docker images, GitHub Actions, the Node.js
version, and mentions in the source code. The operating system and the packages inside Docker
images are not examined, so news about Linux distributions usually give no match.

| Mark | Meaning |
|------|---------|
| 🛑 betroffen | A component is used in a version that the article names as vulnerable. |
| ⚠️ prüfen | The product or a client for it is used, but the version is unclear or not in the stated range. |
| 🔎 erwähnt | The product only occurs in the source code. |
| ✅ kein Treffer | Nothing found. This is no proof that the repository is unaffected. |
| ❔ nicht geprüft | The repository, the LLM or the BSI product details were not available. |

BSI advisories rated `[hoch]` are compared before the selection, each one once. Those marked
🛑 or ⚠️ are always reported, in their own block with title and link and in addition to the up
to five articles, even if the LLM scored them as irrelevant. A mere mention (🔎) is not enough.
If the comparison fails at 04:00, the preparation is repeated at 06:45. If it fails again, the
briefing says for how many advisories; they are neither scored nor shown until a later
comparison succeeds. When the scan is set up, it also covers advisories of the last seven days
that were not reported. Results are kept: after a change of `SCAN_REPO_URL`, advisories that
were already compared are not compared with the new repository.

The LLM only reads the public article and names the affected products. The comparison runs on
this computer; nothing about the repository is sent to the LLM. The results are part of the
Telegram message. The repository is cloned with the credentials that Git has stored for the
user into the data folder and deleted after the scan, or at the next start if the scan was
interrupted.

## Running

Run the following in two separate, continuously running terminals or service
units on the same host:

```text
uv run python -m cio_info_agent scheduler
uv run python -m cio_info_agent bot
```

All times are Europe/Berlin; public holidays are not excluded.

| Time | What happens |
|------|--------------|
| every odd hour at :30, daily | Feeds are read and stored, without any LLM call. Some feeds only cover a few hours. |
| 04:00 | Feeds are read, new articles are scored and the briefing is prepared (Monday–Friday). |
| 06:45, Monday–Friday | Second attempt if 04:00 stored no briefing, for example because all feeds, the LLM or the repository scan were down. |
| 07:00, Monday–Friday | Delivery. If no briefing exists yet, it is prepared first; if that fails, a technical failure notice is sent instead. |
| every 5 minutes until 23:55 | Delivery is repeated only if Telegram certainly did not accept the message. Otherwise nothing happens. |

If the scheduler starts late, it catches up the preparation or the delivery of
the current weekday. The bot uses Telegram long polling, not a webhook.
A second scheduler or bot on the same database ends immediately.
`uv run python -m cio_info_agent status` shows the state; `--log-dir <folder>` also writes
the log to files of limited size.

The CIO can send `Deep Dive 1`, `Deep Dive <exact title>`, or
`Deep Dive <article URL>` for an article in the current day's delivered
briefing. `/deepdive 1` is also supported. Requests from other chats are
ignored. A message explains an inaccessible source instead of bypassing a
paywall. BSI and Golem pages currently provide no readable article text, so a
Deep Dive on them returns an explanation and the link.

SQLite is used in WAL mode.
Feed failures and incomplete scoring are logged and noted in the briefing. If all feeds fail, the
daily message explicitly says so. If synthesis fails and there is neither a critical
BSI warning nor a high one that concerns the scanned repository, the scheduler sends a technical failure notice rather than
reporting a successful empty result.
A delivered link is never sent again. New feed entries published more than
three days ago (BSI: seven days) are skipped; entries without a date are kept.
Entries that the source labels as advertising (`heise-Angebot:`, `Anzeige:`)
are skipped as well. An article whose
summary fails is replaced by the next one and named with its link.

Each article shows its relevance score (x/10) and, for BSI advisories, the
severity stated by the BSI. Other sources do not state one. Hints come last.

BSI advisories rated `[kritisch]` are listed with title and link in their own
block above the news, in addition to the up to five articles. They need no LLM
call and are therefore delivered even if the LLM is down. Warnings that do not
fit into the message are counted and come first in the next briefings, critical
ones before high ones.
Advisories rated `[hoch]` that concern the [scanned repository](#repository-scan) get
a second block of the same kind.
Advisories rated `[mittel]` or `[niedrig]` are discarded without an LLM call. All
others only fill article slots that other relevant news leave free, because the
BSI can publish hundreds of them on one day.

A stopped host, a Telegram outage lasting all day or missing credentials can
still prevent delivery.

### Uncertain delivery

After a timeout, Telegram may or may not have accepted the message. The
briefing then stays in `versand_laeuft` and is **not resent automatically**, to
avoid duplicates. Check the Telegram chat, back up the database, and run one of
these statements against it with your SQLite tool (adjust the date):

```sql
-- The message did not arrive: send it again within five minutes (same day only)
UPDATE briefing SET status = 'bereit'
WHERE datum = '2026-12-28' AND status = 'versand_laeuft';

-- The message arrived: mark it as delivered
UPDATE briefing SET status = 'versendet', versendet_am = strftime('%Y-%m-%dT%H:%M:%S+00:00', 'now')
WHERE datum = '2026-12-28' AND status = 'versand_laeuft';
```

Never put tokens or API keys in the repository or service logs.

## Running the tests

```bash
uv run pytest
```

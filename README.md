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
| `LLM_API_KEY` | — | OpenAI API key, required only for the OpenAI provider |

Use the same database and environment in both processes. Configure a model
available to your provider account, and set a provider-side spending limit:
the application does not guarantee a monthly cost ceiling.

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
| 06:45, Monday–Friday | Second attempt if 04:00 stored no briefing, for example because all feeds or the LLM were down. |
| 07:00, Monday–Friday | Delivery. If no briefing exists yet, it is prepared first; if that fails, a technical failure notice is sent instead. |
| every 5 minutes until 23:55 | Delivery is repeated only if Telegram certainly did not accept the message. Otherwise nothing happens. |

If the scheduler starts late, it catches up the preparation or the delivery of
the current weekday. The bot uses Telegram long polling, not a webhook.
Configure the operating system to restart both processes after failure or
reboot. Run only one scheduler and one bot listener.

The CIO can send `Deep Dive 1`, `Deep Dive <exact title>`, or
`Deep Dive <article URL>` for an article in the current day's delivered
briefing. `/deepdive 1` is also supported. Requests from other chats are
ignored. A message explains an inaccessible source instead of bypassing a
paywall. BSI and Golem pages currently provide no readable article text, so a
Deep Dive on them returns an explanation and the link.

SQLite is used in WAL mode. Back up the database and monitor process logs.
Feed failures and incomplete scoring are logged and noted in the briefing. If all feeds fail, the
daily message explicitly says so. If synthesis fails and there is no critical
BSI warning, the scheduler sends a technical failure notice rather than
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
fit into the message are counted and come first in the next briefings.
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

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
directory. Both commands load that file without overwriting existing process
environment variables; it is ignored by Git and must never be committed.
A missing or blank value fails fast with `MissingConfigError`; the chat ID
must be the positive numeric ID of the CIO's private Telegram chat, not a group.

Optional environment variables:

| Variable | Default | Purpose |
|----------|---------|---------|
| `CIO_DB_PATH` | `data/cionews.db` | Shared SQLite database path |
| `LLM_PROVIDER` | automatic | `anthropic` or `openai`; defaults to Anthropic when `ANTHROPIC_API_KEY` is present, otherwise OpenAI |
| `LLM_MODEL` | `claude-haiku-4-5` for Anthropic; `gpt-4o-mini` for OpenAI | Provider model for scoring and summaries |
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

The scheduler fetches feeds at 04:00 and delivers Monday–Friday at 07:00
Europe/Berlin; public holidays are not excluded. If preparation failed, it
tries again at 06:45. On startup between 04:00 and 07:00 on a weekday it
catches up preparation; after 07:00 it immediately delivers the prepared
briefing or a technical failure notice if none is available. The bot uses Telegram long polling,
not a webhook. Configure the operating system to restart both processes after
failure or reboot. Run only one scheduler and one bot listener.

The CIO can send `Deep Dive 1`, `Deep Dive <exact title>`, or
`Deep Dive <article URL>` for an article in the current day's delivered
briefing. `/deepdive 1` is also supported. Requests from other chats are
ignored. A message explains an inaccessible source instead of bypassing a
paywall.

SQLite is used in WAL mode. Back up the database and monitor process logs.
Feed failures and incomplete scoring are logged and noted in the briefing. If all feeds fail, the
daily message explicitly says so. If synthesis fails, the scheduler sends a
technical failure notice rather than reporting a successful empty result.
Articles already delivered are eligible for a new ingestion and scoring
cycle only when they reappear in a feed at least 24 hours after delivery;
briefings that are prepared or whose delivery is uncertain also block
re-ingestion.
Telegram delivery errors may be ambiguous: the remote service might have
accepted a message despite a timeout. In that case the briefing stays in
`versand_laeuft` and is **not automatically resent**, to avoid duplicates.
Inspect Telegram and the logs before deciding on manual recovery. A stopped
host, Telegram outage or missing credentials can still prevent delivery;
the application cannot guarantee delivery through an unavailable external
service.

Never put tokens or API keys in the repository or service logs.

## Running the tests

```bash
uv run pytest
```

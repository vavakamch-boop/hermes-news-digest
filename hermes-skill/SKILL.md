---
name: telegram-news-monitor
description: Monitor Russian-language Telegram news channels, generate per-user AI digests, and let users customise their channel list through natural conversation.
version: 0.1.0
author: vavakamch-boop
license: MIT
prerequisites:
  commands:
    - hermes-digest
    - hermes-userbot
  services:
    - postgres
    - redis
  optional:
    - docker
metadata:
  hermes:
    tags: [news, telegram, monitoring, russia, digest, per-user]
    related_skills: []
  sources:
    repo: https://github.com/vavakamch-boop/hermes-news-digest
required_environment_variables:
  - name: DATABASE_URL
    prompt: Postgres connection string (async-pg).
    help: postgresql+asyncpg://hermes:hermes@postgres:5432/hermes
    required_for: storing channels, users, subscriptions, ingested messages
  - name: REDIS_URL
    prompt: Redis connection string.
    help: redis://redis:6379/0
    required_for: userbot channel hot-reload (pub/sub)
  - name: OPENROUTER_API_KEY
    prompt: Ollama Cloud or OpenRouter API key.
    required_for: digest generation (LLM summarisation)
  - name: LLM_BASE_URL
    prompt: OpenAI-compatible base URL.
    help: https://ollama.com/v1
    required_for: pointing the LLM client at Ollama Cloud / OpenRouter / anything compatible
  - name: LLM_CHAT_MODEL
    prompt: Model name for chat completions.
    help: gpt-oss:120b-cloud
    required_for: digest generation
  - name: TG_API_ID
    prompt: Telegram MTProto API id (https://my.telegram.org/apps).
    required_for: userbot ingestion
  - name: TG_API_HASH
    prompt: Telegram MTProto API hash.
    required_for: userbot ingestion
  - name: TG_PHONE
    prompt: Phone number of the userbot account (E.164).
    required_for: first-time interactive login
---

# Telegram News Monitor

Monitor a curated list of Russian-language news Telegram channels, ingest
every accepted post into Postgres, and produce inline-hyperlinked
morning / evening AI digests. Each Hermes user maintains their **own**
subscription list — adding ``@sotaproject`` for me does not change what
my flatmate gets.

> "У меня уже есть Hermes на VPS. Я хочу чтобы он показывал мне
> утренний дайджест из ТГ-каналов и я мог говорить ему 'добавь
> @meduzalive' / 'убери @bbcrussian' прямо из разговора."

That is exactly the workflow this skill enables. The heavy lifting (a
Telethon userbot, a filter/dedup pipeline, an Ollama Cloud LLM call, the
HTML rendering) lives in the [hermes-news-digest][repo] repo; Hermes
itself only ever invokes the ``hermes-digest`` CLI.

[repo]: https://github.com/vavakamch-boop/hermes-news-digest

## When to Use

Activate this skill when the current user is asking about Telegram news
or talking about their subscriptions. Concrete triggers:

| User says (RU / EN) | Action |
| --- | --- |
| "подпиши меня на @meduzalive" / "subscribe me to @meduzalive" | `channels add` |
| "убери @bbcrussian" / "unsubscribe from @bbcrussian" | `channels remove` |
| "какие каналы я читаю?" / "list my news channels" | `channels list` |
| "дайджест сейчас" / "give me the morning digest" | `digest` |
| "какие вообще каналы есть?" / "what channels are available" | `channels catalog` |
| "поставь на паузу" / "stop sending me news" | `user pause` |
| "возобнови" / "resume news" | `user resume` |
| "статистика" / "how many channels do I follow" | `stats` |

If the user is just chatting and there is no obvious news intent, do
**not** invoke this skill — fall back to general conversation.

## Quick Reference

All commands run via the Hermes ``terminal`` tool. ``$USER_CHAT_ID`` is
the Telegram chat id of the **current Hermes user** (Hermes already
knows it from the active conversation context).

```bash
# One-time setup on the VPS (idempotent — safe to re-run)
hermes-digest bootstrap --json

# Register a user (must run before any other per-user command)
hermes-digest user register $USER_CHAT_ID --tz Europe/Moscow --json

# Subscriptions
hermes-digest channels add $USER_CHAT_ID @meduzalive --json
hermes-digest channels remove $USER_CHAT_ID @bbcrussian --json
hermes-digest channels list $USER_CHAT_ID --json

# Browse the global catalog of known channels
hermes-digest channels catalog --json

# Generate a digest for the user; capture stdout and send it via the
# Hermes Telegram gateway with parse_mode=HTML, disable_web_page_preview.
hermes-digest digest $USER_CHAT_ID --kind morning --format html
hermes-digest digest $USER_CHAT_ID --kind evening --format html
hermes-digest digest $USER_CHAT_ID --kind now      --format json

# Pause / resume scheduled digests
hermes-digest user pause  $USER_CHAT_ID --json
hermes-digest user resume $USER_CHAT_ID --json

# Inspect what we know about the user
hermes-digest stats $USER_CHAT_ID --json
```

## Procedure

### 1. First contact

When a user talks to you for the first time about news, register them
before anything else:

```bash
hermes-digest user register $USER_CHAT_ID --tz Europe/Moscow --json
```

Pick a timezone that matches the user's locale — the CLI defaults to
`Europe/Moscow`, but if the user says "I'm in Berlin" pass
`--tz Europe/Berlin`. The command is idempotent.

### 2. Adding a channel

1. Parse the channel reference out of the user's message. Accept
   `@username`, bare `username`, full URLs (`https://t.me/<name>`),
   forwarded posts (extract the channel from the URL), and the
   common variants `t.me/<name>`. Strip emoji and surrounding quotes.
2. Run `hermes-digest channels add $USER_CHAT_ID <ref> --json`.
3. The CLI emits `{"ok": true, "newly_subscribed": true|false, ...}`.
   - If `newly_subscribed=true` confirm cheerfully (use the user's
     language).
   - If `newly_subscribed=false` say "ты уже подписан на @x".
4. The CLI also publishes a Redis event on `hermes:channels`. The
   userbot picks it up and (if the channel is public) joins it
   automatically; the user does *not* need to wait for a restart.

### 3. Removing a channel

```bash
hermes-digest channels remove $USER_CHAT_ID <ref> --json
```

The CLI returns `{"removed": true|false}`. ``false`` simply means the
user wasn't subscribed; relay that in plain language.

### 4. Listing subscriptions

```bash
hermes-digest channels list $USER_CHAT_ID --json
```

Render the result as a compact bullet list. Highlight the
`display_name` if present, fall back to the `@username`.

### 5. Generating a digest

```bash
hermes-digest digest $USER_CHAT_ID --kind morning --format html
```

- Default to `--format html` so Hermes can relay the output as-is.
- Use `--kind morning` between 00:00–14:00 user-local, `--kind evening`
  after 18:00, and `--kind now` for explicit "right now" asks.
- When sending the result via the Telegram gateway, set
  `parse_mode=HTML` and `disable_web_page_preview=true` (the digest
  formatter relies on both; previews would clutter the body).
- If the user has zero subscriptions the CLI exits with
  `code="no_subscriptions"`. Respond by suggesting `channels add` and
  optionally recommending two or three channels from the catalog.

### 6. Scheduling

The user controls scheduling through Hermes' native cron, not through
us. When the user says "send me a digest every morning at 8":

```text
Use Hermes' built-in scheduled automations to run
`hermes-digest digest $USER_CHAT_ID --kind morning --format html`
at 08:00 in the user's timezone, then send the captured stdout via
the Telegram messaging gateway.
```

Do the same with the user's evening preference (default 23:00 MSK).
There is intentionally no scheduling code on our side — Hermes' cron is
already per-user and natural-language driven.

### 7. Pause / resume

```bash
hermes-digest user pause  $USER_CHAT_ID --json
hermes-digest user resume $USER_CHAT_ID --json
```

The `paused` flag is informational for now — Hermes is responsible for
checking it before invoking `digest`. Skip the scheduled run when
`stats` reports `paused=true`.

## Pitfalls

- **User not registered**: any `channels`/`digest`/`stats` command for a
  user that hasn't run `user register` fails with
  `code="user_not_registered"`. Always run `user register` first when in
  doubt; it is idempotent.
- **Channel does not exist / is private**: the userbot logs the failure
  and the subscription stays in the DB (so it is portable to a future
  catalog), but no posts will ever arrive. Tell the user the channel
  appears unreachable and offer the catalog.
- **Telegram FloodWait**: if a burst of `channels add` calls hits
  Telegram's rate limit, the join is deferred. The CLI does not block
  on it; communicate this to the user as "joining @x — first posts will
  arrive shortly" and follow up next time.
- **Redis down**: hot-reload is best-effort. Subscriptions still land in
  the DB, but the userbot won't pick the new channel up until it
  restarts (or the next time the operator runs
  `hermes-digest channels catalog --json`).
- **Empty digest window**: when nothing important happens in the last
  12 / 24 hours, the digest body is a one-liner ("Существенных
  новостей… не зафиксировано"). Relay it verbatim, do not paraphrase.
- **HTML formatting**: digest output is HTML with inline
  `<a href="…">phrase</a>` anchors. Do **not** Markdown-escape it
  before sending; pass it straight through to the gateway with
  `parse_mode=HTML`.
- **`--json` everywhere**: every command supports `--json` (or
  `--format json` for `digest`). Use it whenever you need to branch on
  the result programmatically.

## Verification

Run these checks after deploying:

```bash
# 1. CLI is on PATH
hermes-digest --help

# 2. DB schema exists, channels seeded
hermes-digest bootstrap --json

# 3. Self-register and add a channel
hermes-digest user register 255767649 --tz Europe/Moscow --json
hermes-digest channels add 255767649 @meduzalive --json
hermes-digest channels list 255767649 --json

# 4. Live digest (requires the userbot to have ingested something)
hermes-digest digest 255767649 --kind now --format html | head -c 400
```

A successful digest invocation:

- exits 0,
- prints HTML with at least one `<a href="https://t.me/…">…</a>` anchor
  per non-empty bullet (inline source attribution is mandatory),
- writes a row to the `summaries` table (visible via `stats`).

If any of the above fails, see [references/troubleshooting.md][trbl].

[trbl]: references/troubleshooting.md

# Hermes News Digest

A Telegram news monitor and per-user AI-digest engine, packaged as a
[**Hermes Agent**](https://hermes-agent.nousresearch.com/) **Skill**.

The system:

- listens to a configurable set of Telegram channels via a Telethon
  **userbot** account,
- filters noise (length, ads, memes, fuzzy + semantic duplicates),
- stores everything in **PostgreSQL** with importance scoring and
  embeddings,
- exposes a CLI (`hermes-digest`) that **Hermes invokes** to manage
  per-user subscriptions and generate inline-hyperlinked digests on
  demand.

Hermes itself owns the user-facing UX: it routes the conversation
between user and CLI on Telegram / Discord / Slack / etc., schedules
recurring digests via natural-language cron, and relays the rendered
HTML through its messaging gateway. We don't ship a bot or a scheduler
— Hermes does.

```
Telegram channels
   ↓
Telethon userbot   ←──── auto-reconnect, FloodWait-aware, hot-reload via Redis pub/sub
   ↓
Filtering pipeline ←──── length, regex, fuzzy (rapidfuzz), embeddings
   ↓
PostgreSQL         ←──── messages + users + channels + user_subscriptions + summaries
   ↓
hermes-digest CLI  ←──── `digest --kind morning|evening|now --format html`
   ↓
Hermes agent       ←──── messaging gateway, natural-language cron, per-user routing
   ↓
User in Telegram
```

---

## Stack

- Python 3.11+, asyncio-first
- Telethon (userbot listener)
- SQLAlchemy 2.x + asyncpg (Postgres)
- Redis (channel-allowlist pub/sub for the userbot)
- OpenAI-compatible LLM (OpenRouter, Ollama Cloud, vLLM, …)
- Click (CLI surface for the Hermes Skill)
- Loguru, tenacity, rapidfuzz, numpy
- Docker + docker-compose

---

## Project layout

```
hermes-news-digest/
├── app/
│   ├── core/          # config (env + YAML), logging, Redis
│   ├── telegram/      # Telethon userbot daemon
│   ├── filters/       # cleaner, length, ad/meme regex, fuzzy + semantic dedup
│   ├── ai/            # OpenRouter-style client, prompts, embeddings
│   ├── digest/        # scoring, trend detection, per-user generator
│   ├── database/      # SQLAlchemy base, models (User/Channel/Subscription), repo, seed
│   ├── bot/           # digest HTML formatter (no Telegram delivery — Hermes owns it)
│   ├── cli.py         # `hermes-digest` CLI — the contract Hermes invokes
│   └── main.py        # `hermes-userbot` daemon entrypoint
├── hermes-skill/
│   ├── SKILL.md       # Hermes Skill manifest + procedure
│   └── references/    # configuration.md, troubleshooting.md
├── configs/
│   └── config.example.yaml
├── docker/
│   └── Dockerfile
├── tests/
├── docker-compose.yml
├── pyproject.toml
└── .env.example
```

---

## Integration with Hermes Agent

The repo ships a self-contained Hermes [Skill][skill] under
[`hermes-skill/`](hermes-skill/SKILL.md). Once installed, Hermes will
recognise news-related intents in conversation and call our CLI through
its `terminal` tool:

| User says | Hermes runs |
| --- | --- |
| "подпиши меня на @meduzalive" | `hermes-digest channels add $USER_CHAT_ID @meduzalive --json` |
| "убери @bbcrussian" | `hermes-digest channels remove $USER_CHAT_ID @bbcrussian --json` |
| "какие каналы я читаю?" | `hermes-digest channels list $USER_CHAT_ID --json` |
| "пришли утренний дайджест" | `hermes-digest digest $USER_CHAT_ID --kind morning --format html` |
| "каждое утро в 8" | Hermes' built-in cron runs the same `digest` command on schedule. |

The Skill documents the full command surface and the pitfalls Hermes
needs to know about; see [hermes-skill/SKILL.md](hermes-skill/SKILL.md).

[skill]: https://hermes-agent.nousresearch.com/

---

## Quick start (Docker + Hermes)

### 1. On the VPS — bring up the ingestion side

```bash
git clone https://github.com/vavakamch-boop/hermes-news-digest.git
cd hermes-news-digest
cp .env.example .env
cp configs/config.example.yaml configs/config.yaml
# Edit .env with your TG_*, OPENROUTER_API_KEY, LLM_BASE_URL, LLM_CHAT_MODEL.
docker compose up -d postgres redis
```

The very first Telethon login needs to be interactive:

```bash
docker compose run --rm userbot hermes-userbot
# enter the SMS code, then 2FA password if you have one
# wait for "Telethon connected", then Ctrl+C
docker compose up -d userbot
```

The `userbot` service now persists `sessions/hermes.session` and stays
online; channels are seeded into the DB from `configs/config.yaml` on
the very first run.

### 2. Install the CLI where Hermes can find it

Hermes invokes `hermes-digest` via its `terminal` tool, so the binary
needs to be on `PATH` in the Hermes process' environment. Two common
setups:

- **Same machine, host venv** — `pip install /opt/hermes-news-digest`
  (or `-e .` if you want hot-reloading during development).
- **Same machine, docker compose `exec`** — wrap the call:
  `docker compose exec userbot hermes-digest …`. The Skill assumes
  `hermes-digest` is on PATH; either swap the binary name in
  `SKILL.md` or symlink a wrapper script.

Verify:

```bash
hermes-digest --help
hermes-digest bootstrap --json
```

### 3. Install the Skill

Copy the bundled skill into Hermes' skill directory and ask Hermes to
reload:

```bash
cp -r hermes-skill ~/.hermes/skills/telegram-news-monitor
# or wherever your Hermes deployment loads skills from
```

Restart / reload Hermes. The next time a user says "подпиши меня на
@meduzalive" Hermes will pick up the Skill and run the right CLI
command.

### 4. Schedule the morning / evening digest

Tell Hermes once, in natural language:

> Every morning at 08:00 Europe/Moscow, run
> `hermes-digest digest <my_chat_id> --kind morning --format html`
> and send the output to me on Telegram with HTML parse mode and link
> previews disabled.

Hermes will store the schedule in its own cron and deliver the result
through its Telegram gateway. There is no scheduling code on our side.

---

## Manual triggers (without Hermes)

The CLI is fully usable standalone:

```bash
# Register yourself (only needs to happen once)
hermes-digest user register 255767649 --tz Europe/Moscow --json

# Subscribe to channels
hermes-digest channels add 255767649 @meduzalive --json
hermes-digest channels add 255767649 @bbcrussian --json
hermes-digest channels list 255767649 --json

# Produce a digest right now (HTML, ready to paste into Telegram)
hermes-digest digest 255767649 --kind now --format html

# JSON form (Hermes consumes this when it wants to react to the digest)
hermes-digest digest 255767649 --kind morning --format json | jq
```

All commands accept `--json` (or `--format json` for `digest`) to emit a
machine-readable payload with stable keys. Errors set exit code 1 and
emit `{"ok": false, "error": "<code>", "message": "<human>"}` so Hermes
can branch on the result.

---

## Local development

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]" aiosqlite
cp .env.example .env
cp configs/config.example.yaml configs/config.yaml

# Lint + tests
ruff check .
pytest -q

# Boot only the infra
docker compose up -d postgres redis
# Run the userbot on your host
hermes-userbot
```

---

## How it works

### Per-user subscriptions

Three tables back the multi-tenant model:

- `users (tg_chat_id PK, timezone, paused, …)`
- `channels (id PK, username UNIQUE, weight, is_active, joined_by_userbot, …)`
- `user_subscriptions (user_id FK, channel_id FK, PK)`

The userbot subscribes to the **union** of channels across all users
(MTProto pushes are free, sharing a session is mandatory), then the
per-user query in `get_recent_messages_for_user` joins against
`user_subscriptions` so each digest contains only that user's channels.
Adding a channel publishes a JSON event to Redis (`hermes:channels`);
the userbot listens on that pub/sub channel and hot-joins the new
channel through `JoinChannelRequest` without a restart.

### Filtering pipeline

1. `app.filters.cleaner.clean_text` strips URLs, mentions, hashtags,
   emoji, normalises whitespace.
2. `FilterPipeline.synchronous_check` rejects too-short, media-only,
   ad/meme posts (regex configured in YAML).
3. `FilterPipeline.is_fuzzy_duplicate` uses
   `rapidfuzz.token_set_ratio` against the last 24h of accepted
   messages.
4. `FilterPipeline.is_semantic_duplicate` compares OpenRouter
   embeddings via cosine similarity (default threshold `0.92`). Skipped
   when `LLM_DISABLE_EMBEDDINGS=true` (e.g. Ollama Cloud).

### Importance scoring

```
importance = keyword_weight   (capped, configurable per keyword)
           + channel_weight   (per-channel from YAML / DB)
           + views_score      (log1p-normalised, ∈ [0, 1])
           + reactions_score  (forwards + reactions, log1p-normalised)
           + ai_relevance     (0..1 from the LLM, multiplied by ai_weight)
```

Only messages above `scoring.digest_threshold` reach the digest prompt.

### Digest formatting

The system prompt asks the LLM to emit Markdown-ish bullets with
**inline anchors** — the source link is wrapped around 2–4 meaningful
words inside the bullet, not appended as `@channel` at the end. The
post-processor (`app/bot/formatting.py`) renders that into HTML, caps
sources per bullet at 3, deduplicates same-channel anchors, and strips
"Источник"/"Подробнее"/"src" garbage anchors. Hermes is expected to send
the result with `parse_mode=HTML` and `disable_web_page_preview=true`.

### Logging & cost accounting

- Loguru with daily-rotated file sinks under `logs/` plus stderr.
- Every LLM call is recorded in `api_cost_log` with token counts and an
  estimated USD cost (best-effort fallback pricing; replace with your
  provider's authoritative numbers).
- Telethon and SQLAlchemy logs are routed into the same sink.

---

## Tests

```bash
pytest -q
```

The suite covers the deterministic core: cleaner, filters, scoring,
formatting, config loader, repository CRUD, CLI contract, and the
Hermes Skill frontmatter. It does **not** hit Telegram or the LLM —
both are abstracted behind injectable clients.

---

## Roadmap

- Alembic migrations (currently `init_db` does `create_all` at boot,
  which is fine for the per-user schema but won't carry future changes
  cleanly).
- `pgvector` for `messages.embedding` (the column is already JSON-typed
  for portability).
- Optional MCP-server façade so the same CLI surface is available to
  any MCP-compatible agent (Claude Desktop, Cursor, …).

---

## License

MIT.

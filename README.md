# Hermes News Digest

Production-ready Telegram channel monitoring and AI digest generator.

The system:

- listens to a configurable set of Telegram channels via a Telethon
  **userbot** account,
- filters noise (length, ads, memes, fuzzy + semantic duplicates),
- stores everything in **PostgreSQL** with importance scoring and
  embeddings,
- generates **morning (09:00)** and **evening (21:00)** digests through an
  LLM (**OpenRouter**),
- delivers digests to Telegram through an **aiogram** bot,
- runs autonomously 24/7 on a single VPS via Docker Compose.

```
Telegram Channels
   ↓
Telethon Userbot   ←──── auto-reconnect, FloodWait-aware
   ↓
Filtering Layer    ←──── length, regex, fuzzy (rapidfuzz), embeddings (OpenRouter)
   ↓
PostgreSQL         ←──── messages + summaries + api_cost_log (SQLAlchemy 2.x)
   ↓
Hermes AI Agent    ←──── OpenRouter chat completions
   ↓
Digest Generator   ←──── trend detection, cluster summarization
   ↓
Telegram Bot       ←──── aiogram, MarkdownV2, long-message splitter
```

---

## Stack

- Python 3.11+, asyncio-first
- Telethon (userbot listener)
- aiogram 3.x (delivery bot)
- SQLAlchemy 2.x + asyncpg (Postgres)
- Redis (state / coalescing)
- APScheduler (09:00 / 21:00 cron)
- OpenRouter API (chat + embeddings)
- Loguru, tenacity, rapidfuzz, numpy
- Docker + docker-compose

---

## Project layout

```
project/
├── app/
│   ├── core/          # config (env + YAML), logging, Redis
│   ├── telegram/      # Telethon userbot
│   ├── filters/       # cleaner, length, ad/meme regex, fuzzy + semantic dedup
│   ├── ai/            # OpenRouter client, prompts, embeddings
│   ├── digest/        # scoring, trend detection, generator
│   ├── database/      # SQLAlchemy base, models, repository
│   ├── scheduler/     # APScheduler jobs
│   ├── bot/           # aiogram delivery bot, Markdown formatting
│   └── main.py        # entrypoint (worker / digest-once / run-bot)
├── configs/
│   └── config.example.yaml
├── docker/
│   ├── Dockerfile
│   └── entrypoint.sh
├── logs/
├── tests/
├── docker-compose.yml
├── pyproject.toml
├── requirements.txt / requirements-dev.txt
└── .env.example
```

---

## Quick start (Docker)

1. Clone the repo, copy environment templates:

   ```bash
   cp .env.example .env
   cp configs/config.example.yaml configs/config.yaml
   ```

2. Fill in `.env`:

   | Variable | Description |
   |---|---|
   | `TG_API_ID` / `TG_API_HASH` / `TG_PHONE` | Telethon userbot credentials ([my.telegram.org/apps](https://my.telegram.org/apps)) |
   | `BOT_TOKEN` | Token from `@BotFather` |
   | `DIGEST_CHAT_ID` | Where to deliver digests (chat id / `@channel`) |
   | `OPENROUTER_API_KEY` | LLM bearer token (works for any OpenAI-compatible provider) |
   | `LLM_BASE_URL` | LLM endpoint (default OpenRouter; e.g. `https://ollama.com/v1` for Ollama Cloud) |
   | `LLM_CHAT_MODEL` | Chat model (default `openai/gpt-4o-mini`; e.g. `gpt-oss:120b-cloud`) |
   | `LLM_DISABLE_EMBEDDINGS` | `true` to skip embedding-based dedup (e.g. for Ollama Cloud) |
   | `DATABASE_URL` | `postgresql+asyncpg://hermes:hermes@postgres:5432/hermes` |
   | `REDIS_URL` | `redis://redis:6379/0` |

3. Edit `configs/config.yaml` to list the channels, keywords, scoring
   weights, and scheduler cron.

4. One-time Telethon login. The userbot needs an interactive login the
   first time so it can store the session file under `sessions/`:

   ```bash
   docker compose run --rm app python -m app.main worker
   # Enter phone code (and 2FA password if configured), then Ctrl+C.
   # The session is now persisted in ./sessions/.
   ```

5. Start everything:

   ```bash
   docker compose up -d
   docker compose logs -f app
   ```

The worker boots, ensures the schema, starts APScheduler, opens the
Telethon connection, and stays online. Morning digests fire at 09:00 and
evening digests at 21:00 in the configured timezone (default
`Europe/Berlin`).

---

## Manual triggers

- Ad-hoc digest (one-shot):

  ```bash
  docker compose run --rm app python -m app.main digest-once --kind morning
  docker compose run --rm app python -m app.main digest-once --kind evening
  ```

- Slash commands via the delivery bot. Run a second container in polling
  mode and message your bot:

  ```bash
  docker compose run --rm app python -m app.main run-bot
  # In Telegram: /status, /digest_morning, /digest_evening
  ```

---

## Local development

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
cp configs/config.example.yaml configs/config.yaml

# Run lint / tests
ruff check .
pytest -q

# Boot only the infra
docker compose up -d postgres redis
# Run the worker on your host
python -m app.main worker
```

---

## How it works

### Filtering pipeline

1. `app.filters.cleaner.clean_text` strips URLs, mentions, hashtags, emoji,
   normalizes whitespace.
2. `FilterPipeline.synchronous_check` rejects messages that are too short,
   media-only, or match ad/meme regex from the YAML config.
3. `FilterPipeline.is_fuzzy_duplicate` uses `rapidfuzz.token_set_ratio`
   against the last 24h of accepted messages.
4. `FilterPipeline.is_semantic_duplicate` compares OpenRouter embeddings
   via cosine similarity (default threshold `0.92`).

### Importance scoring

```
importance = keyword_weight   (capped, configurable per keyword)
           + channel_weight   (per-channel from YAML)
           + views_score      (log1p-normalised, ∈ [0, 1])
           + reactions_score  (forwards + reactions, log1p-normalised)
           + ai_relevance     (0..1 from the LLM, multiplied by ai_weight)
```

Only messages above `scoring.digest_threshold` reach the digest prompt.

### Digest prompt

The system prompt (see `app/ai/prompts.py`) instructs the model to:

> Ignore ads/memes/spam, merge duplicates, focus on real news, and emit
> sections **Главное / AI / Crypto / Арбитраж / Signals** — max 2 sentences
> each.

The evening prompt additionally asks for trends, repeating topics, and
market signals. We provide a precomputed trend/cluster block (rapidfuzz +
embedding centroids) as extra context to keep the model grounded.

### Delivery

The delivery bot wraps each digest with a bold MarkdownV2 title, splits on
paragraph boundaries so that no chunk exceeds the configured 3800-char
window (Telegram's hard limit is 4096), and honours `TelegramRetryAfter`.

### Logging & cost accounting

- Loguru with daily-rotated file sinks under `logs/` plus stderr.
- Every LLM call is recorded in `api_cost_log` with token counts and an
  estimated USD cost (best-effort fallback pricing table; replace with the
  authoritative numbers from your OpenRouter dashboard).
- Telethon, aiogram, SQLAlchemy, and APScheduler logs are routed into the
  same sink.

---

## Tests

```bash
pytest -q
```

The tests cover the deterministic core: text cleaning, filter pipeline,
scoring, formatting/splitting, config loader. They do **not** hit Telegram
or OpenRouter — both are abstracted behind injectable clients.

---

## Roadmap

- Drop-in `pgvector` migration for `messages.embedding` (the column is
  already JSON-typed for portability; a migration script can convert to
  `vector(N)` and add an IVFFLAT index).
- Alembic migrations (currently `init_db` does `create_all`).
- `gpt-5`-class summaries with structured output + cost-aware fallback.
- HTTP healthcheck endpoint for orchestration probes.

---

## License

MIT

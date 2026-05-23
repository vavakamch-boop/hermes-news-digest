# Configuration

`hermes-news-digest` reads its configuration from two places:

1. **Environment variables** (secrets, infra wiring) — declared in the
   skill's `required_environment_variables` block (`SKILL.md`).
2. **`configs/config.yaml`** (channel catalog seed, filters, scoring,
   prompt knobs) — bundled inside the repo, read once at first boot
   when the `channels` table is empty.

## Minimum `.env` for the VPS

```bash
# Telegram userbot (Telethon)
TG_API_ID=__from_my_telegram_org__
TG_API_HASH=__from_my_telegram_org__
TG_PHONE=+7XXXXXXXXXX
TG_SESSION_NAME=hermes

# LLM (Ollama Cloud — free `gpt-oss:120b-cloud`)
OPENROUTER_API_KEY=__ollama_cloud_key__
LLM_BASE_URL=https://ollama.com/v1
LLM_CHAT_MODEL=gpt-oss:120b-cloud
LLM_DISABLE_EMBEDDINGS=true

# Storage (docker compose brings these up automatically)
DATABASE_URL=postgresql+asyncpg://hermes:hermes@postgres:5432/hermes
REDIS_URL=redis://redis:6379/0

# App
HERMES_CONFIG=/app/configs/config.yaml
LOG_LEVEL=INFO
TZ=Europe/Moscow
```

## How Hermes finds the CLI

The repo installs two console scripts:

| Script | Purpose | Runs as |
| --- | --- | --- |
| `hermes-userbot` | Telethon listener daemon | Long-lived process (docker compose, systemd, supervisord, …). |
| `hermes-digest` | User-facing CLI invoked by Hermes | One-shot — called by the agent via its `terminal` tool. |

Make sure both are on `PATH` for the Hermes agent process. The
recommended layout is to install the package globally with
`pip install /opt/hermes-news-digest`, then start `hermes-userbot`
under your supervisor and let Hermes call `hermes-digest` ad hoc.

## Channel catalog seeding

On the very first run `hermes-digest bootstrap` (or the userbot itself)
will copy the channel list from `configs/config.yaml` into the
`channels` table. After that, the YAML is no longer read — the DB is
the single source of truth. Subsequent channel changes happen through
the CLI (`channels add` / `channels remove`), which:

- inserts / updates rows in `channels`,
- publishes a JSON event on the `hermes:channels` Redis pub/sub
  channel,
- which the userbot picks up and, for `add`, attempts a
  `JoinChannelRequest` so the new feed starts flowing immediately.

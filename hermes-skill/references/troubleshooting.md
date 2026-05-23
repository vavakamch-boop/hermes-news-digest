# Troubleshooting

## `hermes-digest: command not found`

The Python package isn't installed in the environment Hermes is running
under. From the repo root:

```bash
pip install -e .
```

…or, when the Hermes agent runs in a different venv, install the wheel
globally (`pipx install hermes-news-digest` or
`pip install /opt/hermes-news-digest`).

## "user N is not registered"

The CLI refuses to subscribe channels or generate digests for users it
doesn't know about. Run the registration command once:

```bash
hermes-digest user register $USER_CHAT_ID --tz Europe/Moscow --json
```

It is idempotent — safe to run on every conversation if you're not sure
whether the user has been seen before.

## "channel @X not in catalog" (with `--catalog-only`)

The default behaviour of `channels add` is to insert unknown channels
into the catalog on the fly. When you pass `--catalog-only`, the CLI
refuses unknown channels — useful in stricter, allow-list–only
deployments.

## Digest body is "Существенных новостей за этот период не зафиксировано"

This is normal when:

- the userbot has just started and hasn't filled the window yet,
- the filter pipeline dropped everything (high ad/dedup volume),
- the user's subscriptions are silent for the day.

Wait a few hours and retry. To confirm the userbot is alive:

```bash
docker compose logs --tail 100 userbot
# … should show recurring "Stored @X #1234 (score=…)" lines.
```

## Userbot doesn't join newly added channels

The hot-reload pipeline requires Redis. If Redis is unreachable when
`hermes-digest channels add` runs, the subscription still lands in the
DB but the userbot won't notice until it restarts. Either:

```bash
# Easiest — restart the daemon.
docker compose restart userbot
```

…or publish a manual reload event:

```bash
docker compose exec redis redis-cli PUBLISH hermes:channels '{"action":"reload"}'
```

## Telethon asks for a code on first run

Expected — Telegram requires interactive login the first time. Run the
daemon in the foreground once:

```bash
docker compose run --rm userbot hermes-userbot
# enter SMS code, then 2FA password if you have one set
# wait for "Telethon connected"
# Ctrl+C, then `docker compose up -d` for normal operation
```

The session is persisted to `sessions/hermes.session` and reused on
subsequent boots.

## `FloodWaitError` on `channels add`

Telegram caps how many channels the underlying account can join per
day. The CLI does **not** block on this — it leaves the subscription in
the DB and the userbot will retry on the next add/reload. For very
heavy onboarding, batch the adds and pause between them.

## Schema needs to change

There is no Alembic bundled (yet). Schema changes happen by either:

1. dropping the DB and letting `init_db` recreate it (suitable for
   single-user deployments), or
2. attaching to Postgres and running the equivalent `ALTER TABLE`
   manually before deploying the new code.

When the schema stabilises we'll add proper migrations.

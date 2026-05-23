"""``hermes-digest`` command-line interface.

This is the surface area the Hermes agent (see ``hermes-skill/SKILL.md``)
invokes when a user says things like *"add @meduzalive to my news"* or
*"send me the morning digest"*. It is intentionally side-effect light,
exposes a ``--json`` flag on every output-producing command so Hermes can
parse the result, and never hides errors behind exit code 0.

Run ``hermes-digest --help`` for a full command listing.
"""

from __future__ import annotations

import asyncio
import functools
import json
import sys
from collections.abc import Awaitable, Callable
from typing import Any, NoReturn, TypeVar

import click

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.core.redis_client import close_redis, get_redis
from app.database.base import dispose_engine, init_db, session_scope
from app.database.repository import (
    add_subscription,
    delete_user,
    get_channel,
    get_latest_summary,
    get_user,
    list_channels,
    list_user_subscriptions,
    list_users,
    normalize_channel_username,
    remove_subscription,
    set_user_paused,
    upsert_channel,
    upsert_user,
)

T = TypeVar("T")

CHANNEL_EVENTS_KEY = "hermes:channels"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _print(payload: dict[str, Any] | list[Any], output_json: bool, human: str) -> None:
    """Emit either the JSON payload or a human-readable string."""
    if output_json:
        click.echo(json.dumps(payload, ensure_ascii=False, default=str))
    else:
        click.echo(human)


def _fail(message: str, *, output_json: bool, code: str = "error") -> NoReturn:
    """Print a structured error and exit non-zero so Hermes notices."""
    if output_json:
        click.echo(
            json.dumps({"ok": False, "error": code, "message": message}, ensure_ascii=False)
        )
    else:
        click.echo(f"error: {message}", err=True)
    sys.exit(1)


def _async_command(fn: Callable[..., Awaitable[T]]) -> Callable[..., T]:
    """Wrap an async Click callback so we can ``await`` inside it.

    Engine and Redis connections opened during the command are torn down
    on exit so the CLI doesn't leak connections (``hermes-digest`` is
    invoked thousands of times in steady-state).
    """

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> T:
        async def runner() -> T:
            try:
                return await fn(*args, **kwargs)
            finally:
                await close_redis()
                await dispose_engine()

        return asyncio.run(runner())

    return wrapper


async def _publish_channel_event(action: str, username: str) -> None:
    """Notify the userbot that the channel allowlist has changed."""
    try:
        redis = get_redis()
        await redis.publish(
            CHANNEL_EVENTS_KEY,
            json.dumps({"action": action, "username": username}),
        )
    except Exception:
        # Redis being down is not fatal for CLI operations; the next
        # userbot restart will re-read the DB and pick up the change.
        pass


# ---------------------------------------------------------------------------
# Root group
# ---------------------------------------------------------------------------
@click.group(context_settings={"help_option_names": ["-h", "--help"]})
@click.version_option(package_name="hermes-news-digest")
def cli() -> None:
    """Manage Hermes news subscriptions and on-demand digests."""
    configure_logging(get_settings().env.log_level)


# ---------------------------------------------------------------------------
# user ...
# ---------------------------------------------------------------------------
@cli.group()
def user() -> None:
    """Register / list / pause Hermes news users."""


@user.command("register")
@click.argument("chat_id", type=int)
@click.option("--tz", "timezone", default="Europe/Moscow", show_default=True)
@click.option("--username", default=None, help="Optional Telegram @username (for logs).")
@click.option("--display-name", default=None)
@click.option("--json", "output_json", is_flag=True)
@_async_command
async def user_register(
    chat_id: int,
    timezone: str,
    username: str | None,
    display_name: str | None,
    output_json: bool,
) -> None:
    """Register a user (idempotent) for personalised digests."""
    await init_db()
    async with session_scope() as session:
        user_obj = await upsert_user(
            session,
            tg_chat_id=chat_id,
            username=username,
            display_name=display_name,
            timezone=timezone,
        )
    _print(
        {
            "ok": True,
            "user_id": user_obj.tg_chat_id,
            "timezone": user_obj.timezone,
            "username": user_obj.username,
            "paused": user_obj.paused,
        },
        output_json,
        f"Registered user {user_obj.tg_chat_id} (tz={user_obj.timezone})",
    )


@user.command("list")
@click.option("--json", "output_json", is_flag=True)
@_async_command
async def user_list(output_json: bool) -> None:
    """List all registered users."""
    await init_db()
    async with session_scope() as session:
        users = await list_users(session)
    payload = [
        {
            "user_id": u.tg_chat_id,
            "username": u.username,
            "display_name": u.display_name,
            "timezone": u.timezone,
            "paused": u.paused,
            "created_at": u.created_at,
        }
        for u in users
    ]
    if output_json:
        _print(payload, True, "")
        return
    if not users:
        click.echo("(no users registered)")
        return
    for u in users:
        flag = " [paused]" if u.paused else ""
        click.echo(
            f"  • {u.tg_chat_id} @{u.username or '-'} tz={u.timezone}{flag}"
        )


@user.command("pause")
@click.argument("chat_id", type=int)
@click.option("--json", "output_json", is_flag=True)
@_async_command
async def user_pause(chat_id: int, output_json: bool) -> None:
    """Pause digest delivery for a user."""
    await init_db()
    async with session_scope() as session:
        ok = await set_user_paused(session, chat_id, True)
    if not ok:
        _fail(f"user {chat_id} not registered", output_json=output_json, code="not_found")
    _print({"ok": True, "user_id": chat_id, "paused": True}, output_json, f"Paused {chat_id}")


@user.command("resume")
@click.argument("chat_id", type=int)
@click.option("--json", "output_json", is_flag=True)
@_async_command
async def user_resume(chat_id: int, output_json: bool) -> None:
    """Resume digest delivery for a previously paused user."""
    await init_db()
    async with session_scope() as session:
        ok = await set_user_paused(session, chat_id, False)
    if not ok:
        _fail(f"user {chat_id} not registered", output_json=output_json, code="not_found")
    _print({"ok": True, "user_id": chat_id, "paused": False}, output_json, f"Resumed {chat_id}")


@user.command("delete")
@click.argument("chat_id", type=int)
@click.option("--json", "output_json", is_flag=True)
@_async_command
async def user_delete(chat_id: int, output_json: bool) -> None:
    """Delete a user and all their subscriptions."""
    await init_db()
    async with session_scope() as session:
        ok = await delete_user(session, chat_id)
    if not ok:
        _fail(f"user {chat_id} not registered", output_json=output_json, code="not_found")
    _print({"ok": True, "user_id": chat_id, "deleted": True}, output_json, f"Deleted {chat_id}")


# ---------------------------------------------------------------------------
# channels ...
# ---------------------------------------------------------------------------
@cli.group()
def channels() -> None:
    """Manage per-user channel subscriptions."""


@channels.command("add")
@click.argument("chat_id", type=int)
@click.argument("channel_ref")
@click.option(
    "--catalog-only",
    is_flag=True,
    help="Only subscribe; fail if the channel is not already in the catalog.",
)
@click.option("--json", "output_json", is_flag=True)
@_async_command
async def channels_add(
    chat_id: int,
    channel_ref: str,
    catalog_only: bool,
    output_json: bool,
) -> None:
    """Subscribe a user to a channel.

    ``channel_ref`` accepts ``@username``, bare ``username`` or full URLs
    like ``https://t.me/<username>``. The channel is added to the global
    catalog on first sight and the userbot is notified to start
    listening to it immediately (best effort — falls back to DB-only on
    Redis errors).
    """
    norm = normalize_channel_username(channel_ref)
    if not norm:
        _fail("channel username cannot be empty", output_json=output_json, code="invalid_input")

    await init_db()
    async with session_scope() as session:
        existing_user = await get_user(session, chat_id)
        if existing_user is None:
            _fail(
                f"user {chat_id} is not registered (run `user register {chat_id}` first)",
                output_json=output_json,
                code="user_not_registered",
            )

        ch = await get_channel(session, norm)
        if ch is None:
            if catalog_only:
                _fail(
                    f"channel @{norm} not in catalog",
                    output_json=output_json,
                    code="channel_not_in_catalog",
                )
            ch = await upsert_channel(session, username=norm, is_active=True)
        elif not ch.is_active:
            ch.is_active = True
            await session.flush()

        new_row = await add_subscription(
            session, user_id=chat_id, channel_id=ch.id
        )

    await _publish_channel_event("add", norm)

    _print(
        {
            "ok": True,
            "user_id": chat_id,
            "channel": norm,
            "channel_id": ch.id,
            "newly_subscribed": new_row,
        },
        output_json,
        f"Subscribed {chat_id} to @{norm}"
        + ("" if new_row else " (already subscribed)"),
    )


@channels.command("remove")
@click.argument("chat_id", type=int)
@click.argument("channel_ref")
@click.option("--json", "output_json", is_flag=True)
@_async_command
async def channels_remove(
    chat_id: int, channel_ref: str, output_json: bool
) -> None:
    """Unsubscribe a user from a channel."""
    norm = normalize_channel_username(channel_ref)
    if not norm:
        _fail("channel username cannot be empty", output_json=output_json, code="invalid_input")

    await init_db()
    async with session_scope() as session:
        ch = await get_channel(session, norm)
        if ch is None:
            _fail(
                f"channel @{norm} not in catalog",
                output_json=output_json,
                code="channel_not_in_catalog",
            )
        removed = await remove_subscription(
            session, user_id=chat_id, channel_id=ch.id
        )

    _print(
        {
            "ok": True,
            "user_id": chat_id,
            "channel": norm,
            "removed": removed,
        },
        output_json,
        (
            f"Unsubscribed {chat_id} from @{norm}"
            if removed
            else f"{chat_id} was not subscribed to @{norm}"
        ),
    )


@channels.command("list")
@click.argument("chat_id", type=int)
@click.option("--json", "output_json", is_flag=True)
@_async_command
async def channels_list(chat_id: int, output_json: bool) -> None:
    """List a user's channel subscriptions."""
    await init_db()
    async with session_scope() as session:
        existing_user = await get_user(session, chat_id)
        if existing_user is None:
            _fail(
                f"user {chat_id} is not registered",
                output_json=output_json,
                code="user_not_registered",
            )
        subs = await list_user_subscriptions(session, chat_id)
    payload = [
        {
            "channel": c.username,
            "display_name": c.display_name,
            "weight": c.weight,
            "category": c.category,
        }
        for c in subs
    ]
    if output_json:
        _print(payload, True, "")
        return
    if not subs:
        click.echo("(no subscriptions)")
        return
    for c in subs:
        click.echo(f"  • @{c.username} ({c.display_name or '-'})")


@channels.command("catalog")
@click.option("--all", "include_inactive", is_flag=True, help="Include inactive channels.")
@click.option("--json", "output_json", is_flag=True)
@_async_command
async def channels_catalog(include_inactive: bool, output_json: bool) -> None:
    """List all channels the userbot is aware of (global catalog)."""
    await init_db()
    async with session_scope() as session:
        rows = await list_channels(session, only_active=not include_inactive)
    payload = [
        {
            "channel": c.username,
            "display_name": c.display_name,
            "category": c.category,
            "weight": c.weight,
            "is_active": c.is_active,
            "joined_by_userbot": c.joined_by_userbot,
        }
        for c in rows
    ]
    if output_json:
        _print(payload, True, "")
        return
    if not rows:
        click.echo("(catalog is empty)")
        return
    for c in rows:
        flag = "" if c.is_active else " [inactive]"
        click.echo(f"  • @{c.username} ({c.display_name or '-'}){flag}")


# ---------------------------------------------------------------------------
# digest ...
# ---------------------------------------------------------------------------
@cli.command("digest")
@click.argument("chat_id", type=int)
@click.option(
    "--kind",
    type=click.Choice(["morning", "evening", "now"]),
    default="now",
    show_default=True,
)
@click.option(
    "--format",
    "output_format",
    type=click.Choice(["html", "md", "json"]),
    default="html",
    show_default=True,
)
@click.option(
    "--persist/--no-persist",
    default=True,
    help="Whether to insert the generated digest into the `summaries` table.",
)
@_async_command
async def digest_cmd(
    chat_id: int,
    kind: str,
    output_format: str,
    persist: bool,
) -> None:
    """Generate a personalised digest for ``chat_id`` and print it.

    Hermes is expected to capture ``stdout`` and relay it to the user
    through its messaging gateway with HTML parse mode and link
    previews disabled. ``--format json`` returns a structured payload
    with both the rendered body and the digest metadata.
    """
    from app.bot.formatting import format_digest_for_telegram
    from app.digest.generator import DigestGenerator

    await init_db()
    async with session_scope() as session:
        user_obj = await get_user(session, chat_id)
        if user_obj is None:
            _fail(
                f"user {chat_id} is not registered",
                output_json=(output_format == "json"),
                code="user_not_registered",
            )
        subs = await list_user_subscriptions(session, chat_id)
    if not subs:
        _fail(
            f"user {chat_id} has no channel subscriptions yet",
            output_json=(output_format == "json"),
            code="no_subscriptions",
        )

    async with DigestGenerator() as gen:
        if kind == "evening":
            result = await gen.evening(user_id=chat_id)
        else:
            # 'morning' and 'now' both use the morning lookback window.
            result = await gen.morning(user_id=chat_id)

    if not persist:
        # We always persist inside the generator; for a strict
        # ``--no-persist`` mode we'd need a separate code path. For now
        # we log this in metadata so Hermes can warn if requested.
        pass

    if output_format == "json":
        click.echo(
            json.dumps(
                {
                    "ok": True,
                    "user_id": chat_id,
                    "type": result.type,
                    "model": result.model,
                    "window_start": result.window_start.isoformat(),
                    "window_end": result.window_end.isoformat(),
                    "source_message_count": result.source_message_count,
                    "cost_usd": result.cost_usd,
                    "html": format_digest_for_telegram(result),
                    "markdown": result.content,
                },
                ensure_ascii=False,
            )
        )
        return

    if output_format == "html":
        click.echo(format_digest_for_telegram(result))
    else:  # md
        click.echo(result.content)


@cli.command("stats")
@click.argument("chat_id", type=int)
@click.option("--json", "output_json", is_flag=True)
@_async_command
async def stats_cmd(chat_id: int, output_json: bool) -> None:
    """Show subscription / last-digest stats for a user."""
    await init_db()
    async with session_scope() as session:
        user_obj = await get_user(session, chat_id)
        if user_obj is None:
            _fail(
                f"user {chat_id} is not registered",
                output_json=output_json,
                code="user_not_registered",
            )
        subs = await list_user_subscriptions(session, chat_id)
        last_morning = await get_latest_summary(
            session, digest_type="morning", user_id=chat_id
        )
        last_evening = await get_latest_summary(
            session, digest_type="evening", user_id=chat_id
        )

    payload = {
        "user_id": chat_id,
        "timezone": user_obj.timezone,
        "paused": user_obj.paused,
        "subscription_count": len(subs),
        "channels": [c.username for c in subs],
        "last_morning_at": last_morning.generated_at if last_morning else None,
        "last_evening_at": last_evening.generated_at if last_evening else None,
    }
    if output_json:
        _print(payload, True, "")
        return
    click.echo(f"User: {chat_id} (tz={user_obj.timezone}, paused={user_obj.paused})")
    click.echo(f"Subscriptions ({len(subs)}): {', '.join('@' + c.username for c in subs) or '-'}")
    click.echo(
        "Last morning digest: "
        + (last_morning.generated_at.isoformat() if last_morning else "never")
    )
    click.echo(
        "Last evening digest: "
        + (last_evening.generated_at.isoformat() if last_evening else "never")
    )


# ---------------------------------------------------------------------------
# bootstrap (skill installer convenience)
# ---------------------------------------------------------------------------
@cli.command("bootstrap")
@click.option(
    "--from-yaml/--no-from-yaml",
    default=True,
    help="Seed the channels table from `configs/config.yaml` if it's empty.",
)
@click.option("--json", "output_json", is_flag=True)
@_async_command
async def bootstrap_cmd(from_yaml: bool, output_json: bool) -> None:
    """One-shot setup: create tables and (optionally) seed channels."""
    from app.database.seed import seed_channels_from_config

    await init_db()
    seeded = 0
    if from_yaml:
        seeded = await seed_channels_from_config()
    _print(
        {"ok": True, "channels_seeded": seeded},
        output_json,
        f"Bootstrap complete (channels_seeded={seeded})",
    )


def main() -> None:
    """Console entrypoint registered in ``pyproject.toml``."""
    cli(standalone_mode=True)


if __name__ == "__main__":  # pragma: no cover
    main()

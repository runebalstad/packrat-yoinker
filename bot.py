#!/usr/bin/env python3
"""
Packrat-yoinker — Discord media hoard bot.

Server (slash):
    /yoink type:<images|videos|files|links|all> [channel] [after] [before] [limit] [nest]
    /export …                              (alias of /yoink)
    /yoink-user user:<@user> [type] [channel] [after]
    /yoink-search query:<text> [type] [channel]
    /yoink-pin [type] [channel]
    /yoink-emojis                          (server emojis + stickers as zip)
    /yoink-quote [channel]                 (random classic quote)
    /rat-tax [channel]                     (random image as tax payment)
    /throwback [channel]                   (on this day, random old media)
    /rat-fact                              (random pack rat fact)
    /hoard                                 (the rat's hoard statistics)
    /yoink-daily channel [hour] [remove]   (nightly auto-yoink of yesterday)
    /yoink-watch channel [remove]          (yoink every new post live)
    /ping

DM (prefix):
    !yoink <type> <#channel> [after-date]
    !rat-fact | !hoard | !quote #channel | !tax #channel | !throwback #channel
    !ping

Config: ~/.config/discord/export-bot.env
State:  ~/.config/discord/packrat-state.json
"""

import asyncio
import io
import json
import logging
import os
import random
import re
import time
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import discord
from discord import app_commands

CONFIG_PATH = Path.home() / ".config/discord/export-bot.env"
STATE_PATH = Path.home() / ".config/discord/packrat-state.json"


def load_env() -> dict:
    cfg = {}
    if CONFIG_PATH.exists():
        for line in CONFIG_PATH.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, _, v = line.partition("=")
                cfg[k.strip()] = v.strip()
    return cfg


CFG = load_env()
TOKEN = CFG.get("DISCORD_BOT_TOKEN") or os.environ.get("DISCORD_BOT_TOKEN", "")
ALLOW_EVERYONE = CFG.get("ALLOW_EVERYONE", "false").lower() in ("1", "true", "yes")
MAX_FILES = int(CFG.get("MAX_FILES_PER_EXPORT", "300"))
BATCH_BUDGET = int(float(CFG.get("BATCH_BUDGET_MB", "8")) * 1024 * 1024)

DEFAULT_STATE = {
    "files_yoinked": 0,
    "bytes_yoinked": 0,
    "biggest": None,          # {file, size, channel, date}
    "daily": [],              # {guild_id, channel_id, dest_id, hour, last_run}
    "watch": [],              # {guild_id, channel_id, dest_id}
}


def load_state() -> dict:
    try:
        st = json.loads(STATE_PATH.read_text())
        st = {**DEFAULT_STATE, **st}
    except Exception:
        st = dict(DEFAULT_STATE)
    return st


STATE = load_state()


def save_state():
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(STATE, indent=1))
    tmp.replace(STATE_PATH)


def record_yoink(size: int, name: str, where: str):
    STATE["files_yoinked"] += 1
    STATE["bytes_yoinked"] += size
    big = STATE.get("biggest")
    if not big or size > big.get("size", 0):
        STATE["biggest"] = {
            "file": name, "size": size, "channel": where,
            "date": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
    save_state()


IMG_EXT = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".apng", ".avif", ".bmp", ".heic"}
VID_EXT = {".mp4", ".mov", ".webm", ".mkv", ".avi", ".gifv"}

TYPE_FILTERS = {
    "images": lambda p: p.suffix.lower() in IMG_EXT,
    "videos": lambda p: p.suffix.lower() in VID_EXT,
    "files":  lambda p: p.suffix.lower() not in IMG_EXT | VID_EXT,
    "all":    lambda p: True,
    "links":  None,
}

TYPE_CHOICES = [
    app_commands.Choice(name="images", value="images"),
    app_commands.Choice(name="videos", value="videos"),
    app_commands.Choice(name="files", value="files"),
    app_commands.Choice(name="links", value="links"),
    app_commands.Choice(name="all", value="all"),
]

# application emojis — owned by this app, usable in its own messages on any server
RAT = {
    "face":   "<:rat_face:1583259222722748537>",
    "yoink":  "<:rat_yoink:1583259238615224402>",
    "hoard":  "<:rat_hoard:1583259225235398707>",
    "love":   "<:rat_love:1583259228662141080>",
    "squeak": "<:rat_squeak:1583259232583557170>",
    "tax":    "<:rat_tax:1583259235792191618>",
}

RAT_FACTS = [
    "A pack rat's hoard can weigh over 50 kg — heavier than the rat itself by far.",
    "Pack rats decorate their nests with shiny things: bottle caps, forks, even car keys.",
    "The white-throated woodrat (the real pack rat) trades pebbles for your stuff — hence 'trade rat'.",
    "Pack rat middens can preserve plant material for over 40,000 years — paleontologists love them.",
    "A pack rat never dumps its hoard. It just adds. Relatable.",
    "Rats can chew through lead pipes and cinder blocks. Your zip files are not safe.",
    "Pack rats build houses from sticks, cactus and dung — architecture since 30,000 BC.",
    "Rats laugh when tickled — ultrasonic giggles only other rats can hear.",
    "A group of rats is called a mischief. This server now hosts a mischief of one.",
    "Pack rats collect bones. Your server's dead emojis will be hoarded respectfully.",
    "The average pack rat collects hundreds of items per nest. This bot collects hundreds per channel.",
    "Pack rats instinctively investigate anything new in their territory. So does /yoink-search.",
]

URL_RE = re.compile(r"https?://[^\s<>\"')\]]+", re.IGNORECASE)


def parse_date(s: str | None) -> datetime | None:
    if not s:
        return None
    s = s.strip()
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
            return datetime(int(s[:4]), int(s[5:7]), int(s[8:10]), tzinfo=timezone.utc)
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def safe_name(name: str) -> str:
    name = re.sub(r"[^\w\-. ()\[\]]+", "_", name)
    return name.strip()[:120] or "file"


def authorized(user) -> bool:
    if ALLOW_EVERYONE:
        return True
    if isinstance(user, discord.Member):
        return user.guild_permissions.manage_guild or user.guild_permissions.administrator
    return False


class ExportBot(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True
        super().__init__(intents=intents)
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self):
        try:
            await self.tree.sync()  # global only — guild sync caused duplicate commands
        except Exception as e:
            print(f"[sync] global failed: {e}")
        self.loop.create_task(self.daily_loop())

    async def on_ready(self):
        print(f"Logged in as {self.user} ({self.user.id}) in {len(self.guilds)} guild(s)")

    # no guild sync on join: global commands are available everywhere automatically

    async def daily_loop(self):
        await self.wait_until_ready()
        while True:
            try:
                await self.run_daily_jobs()
            except Exception as e:
                print(f"[daily] {e}")
            await asyncio.sleep(60)

    async def run_daily_jobs(self):
        now = datetime.now(timezone.utc)
        today = now.strftime("%Y-%m-%d")
        changed = False
        for job in list(STATE["daily"]):
            if job.get("last_run") == today:
                continue
            hour = int(job.get("hour", 3))
            if now.hour < hour:
                continue
            dest = self.get_channel(int(job["dest_id"]))
            src = self.get_channel(int(job["channel_id"]))
            if dest is None or src is None:
                continue
            job["last_run"] = today
            changed = True
            y = now.date() - timedelta(days=1)
            after = datetime(y.year, y.month, y.day, tzinfo=timezone.utc)
            before = datetime(now.year, now.month, now.day, tzinfo=timezone.utc)
            try:
                await dest.send(f"🐀 *Nightly heist!* Yesterday's loot from **#{src.name}**:")
                await do_export(dest, "all", src, after, before, author=None,
                                name_filter=None, max_files=100)
            except Exception as e:
                print(f"[daily run] {e}")
        if changed:
            save_state()


bot = ExportBot()

# ---------------------------------------------------------------- collection

async def iter_messages(channel, after=None, before=None, cap=None, include_threads=True):
    """Yield (label, message) from a channel and (optionally) its threads/forum posts."""
    buckets = []
    is_forum = isinstance(channel, discord.ForumChannel)
    if not is_forum and hasattr(channel, "history"):
        buckets.append((f"#{getattr(channel, 'name', '?')}", channel))
    if include_threads and hasattr(channel, "threads"):
        for t in channel.threads:
            buckets.append((f"{channel.name}/{t.name}", t))
        try:
            async for t in channel.archived_threads(limit=None):
                buckets.append((f"{channel.name}/{t.name}", t))
        except Exception as e:
            print(f"[threads] {channel}: {e}")

    seen = 0
    for label, ch in buckets:
        try:
            async for m in ch.history(limit=None, after=after, before=before, oldest_first=True):
                yield label, m
                seen += 1
                if cap and seen >= cap:
                    return
        except discord.Forbidden:
            print(f"[history] forbidden: {label}")
        except Exception as e:
            print(f"[history] {label}: {e}")


def resolve_channel(query: str):
    q = (query or "").strip()
    m = re.match(r"<#(\d+)>$", q)
    if m:
        q = m.group(1)
    if q.isdigit():
        return bot.get_channel(int(q))
    name = q.lstrip("#").lower()
    for g in bot.guilds:
        for ch in g.channels:
            if ch.name.lower() == name:
                return ch
    return None


async def sample_messages(channel, cap=400):
    """Recent messages (incl. threads) for random picks."""
    out = []
    async for label, m in iter_messages(channel, cap=cap):
        out.append((label, m))
    return out

# ---------------------------------------------------------------- core export

async def do_export(dest, kind, channel, after=None, before=None, *,
                    author=None, name_filter=None, max_files=None,
                    status_msg=None, nest_user=None):
    """Collect + deliver. Returns summary text or None if nothing found."""
    max_files = max_files if max_files is not None else MAX_FILES
    t0 = time.time()
    where = getattr(channel, "name", str(channel))

    if status_msg:
        await status_msg.edit(content=f"{RAT['yoink']} Collecting **{kind}** from **{where}** …")
    else:
        status_msg = await dest.send(f"{RAT['yoink']} Collecting **{kind}** from **{where}** …")

    links, files, manifest = [], [], []
    seen_att = set()

    async for label, msg in iter_messages(channel, after=after, before=before):
        if author and msg.author.id != author.id:
            continue
        date = msg.created_at.date().isoformat()
        who = str(msg.author)
        base = msg.created_at.strftime("%Y%m%d")
        for att in msg.attachments:
            if att.id in seen_att:
                continue
            seen_att.add(att.id)
            filt = TYPE_FILTERS.get(kind)
            ext = Path(att.filename).suffix.lower()
            if filt and not filt(Path(att.filename)):
                continue
            if name_filter and name_filter.lower() not in att.filename.lower():
                continue
            links.append(f"{date} {label} [{who}] {att.url}")
            manifest.append({"date": date, "author": who, "thread": label,
                             "message_id": str(msg.id), "file": att.filename,
                             "size": att.size, "url": att.url})
            if len(files) < max_files and att.size <= BATCH_BUDGET:
                try:
                    data = await att.read()
                    if len(data) <= BATCH_BUDGET:
                        files.append((f"{base}_{msg.id}_{safe_name(att.filename)}", data))
                except Exception as e:
                    print(f"[download] {att.filename}: {e}")
        if kind == "links":
            for u in URL_RE.findall(msg.content or ""):
                links.append(f"{date} {label} [{who}] {u}")

    links = list(dict.fromkeys(links))
    if not links and not manifest:
        await status_msg.edit(content="Nothing found for that query. 🤷")
        return None

    # hoard stats
    for entry in manifest:
        record_yoink(entry["size"], entry["file"], where)

    await status_msg.edit(content=f"📦 Yoinked **{len(manifest)} attachment(s)** — delivering…")

    sent = 0
    batch, budget = [], 0

    async def flush():
        nonlocal batch, budget, sent
        if batch:
            await dest.send(files=[discord.File(discord.BytesIO(d), filename=f) for f, d in batch])
            sent += len(batch)
            batch, budget = [], 0

    async with dest.typing():
        for fname, data in files:
            if len(batch) >= 8 or budget + len(data) > BATCH_BUDGET:
                await flush()
            batch.append((fname, data))
            budget += len(data)
        await flush()

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    extra = []
    if links:
        txt = "\n".join(links)
        if len(txt.encode()) > 7_500_000:
            txt = "\n".join(links[:50000]) + "\n… (truncated)"
        extra.append(discord.File(discord.BytesIO(txt.encode()), filename=f"links-{stamp}.txt"))
        extra.append(discord.File(discord.BytesIO(json.dumps(manifest, indent=1).encode()),
                                  filename=f"manifest-{stamp}.json"))

    summary = (f"{RAT['yoink']} Yoink of **{kind}** from **{where}** done in {time.time()-t0:.0f}s\n"
               f"• Re-uploaded: **{sent}** file(s)\n"
               f"• Attachments listed: **{len(manifest)}**\n• Links: **{len(links)}**\n"
               f"{RAT['hoard']} *The hoard grows…*")
    await dest.send(content=summary, files=extra or None)
    return summary

# ---------------------------------------------------------------- fun helpers

async def random_attachment_message(channel, img_only=True, cap=400):
    cands = []
    async for _label, m in sample_messages(channel, cap=cap):
        for att in m.attachments:
            ok = Path(att.filename).suffix.lower() in IMG_EXT
            if (img_only and ok) or (not img_only and att):
                cands.append(m)
                break
    return random.choice(cands) if cands else None


async def send_quote_like(place, title, msg):
    embed = discord.Embed(
        title=title,
        description=f"{RAT['squeak']} " + (msg.content or "*<no text, just vibes>*")[:1000],
        color=discord.Color.from_str("#5865F2"),
    )
    embed.set_author(name=str(msg.author), icon_url=msg.author.display_avatar.url)
    embed.timestamp = msg.created_at
    if msg.attachments:
        att = msg.attachments[0]
        if att.content_type and att.content_type.startswith("image/"):
            embed.set_image(url=att.url)
    await place.send(embed=embed)

# ---------------------------------------------------------------- slash commands

def admin_gate():
    async def predicate(interaction: discord.Interaction) -> bool:
        if authorized(interaction.user):
            return True
        raise app_commands.CheckFailure
    return app_commands.check(predicate)


async def on_tree_error(interaction: discord.Interaction, error):
    if isinstance(error, app_commands.CheckFailure):
        await interaction.response.send_message("⛔ You don't have permission to run this.", ephemeral=True)
    else:
        print(f"[cmd error] {error}")


bot.tree.on_error = on_tree_error


def yparams(description, *, channel=True):
    import inspect

    def deco(cmd):
        have = set(inspect.signature(cmd).parameters)
        d = {}
        if "type" in have:
            d["type"] = description
        if channel and "channel" in have:
            d["channel"] = "Channel to yoink (defaults to this one)"
        if "after" in have:
            d["after"] = "Only messages after this date (YYYY-MM-DD)"
        if "before" in have:
            d["before"] = "Only messages before this date (YYYY-MM-DD)"
        if "limit" in have:
            d["limit"] = "Max files to re-upload"
        if "nest" in have:
            d["nest"] = "Deliver in your DMs instead of the channel"
        if d:
            app_commands.describe(**d)(cmd)
        if "type" in have:
            app_commands.choices(type=TYPE_CHOICES)(cmd)
        return cmd
    return deco


@bot.tree.command(name="yoink", description="Yoink images/videos/files/links from a channel (incl. forum posts)")
@yparams("What to yoink")
@admin_gate()
async def slash_yoink(interaction: discord.Interaction, type: str,
                      channel: discord.abc.GuildChannel | None = None,
                      after: str | None = None, before: str | None = None,
                      limit: int | None = None, nest: bool = False):
    await handle_yoink(interaction, type, channel, after, before, limit, nest)


@bot.tree.command(name="export", description="Alias of /yoink")
@yparams("What to yoink")
@admin_gate()
async def slash_export(interaction: discord.Interaction, type: str,
                       channel: discord.abc.GuildChannel | None = None,
                       after: str | None = None, before: str | None = None,
                       limit: int | None = None, nest: bool = False):
    await handle_yoink(interaction, type, channel, after, before, limit, nest)


async def handle_yoink(interaction, type, channel, after, before, limit, nest):
    await interaction.response.defer(ephemeral=True)
    target = channel or interaction.channel
    dest = interaction.user if nest else interaction.channel
    dt_a, dt_b = parse_date(after), parse_date(before)
    if after and not dt_a:
        await interaction.followup.send(f"Bad date: {after}")
        return
    global MAX_FILES
    old = MAX_FILES
    if limit:
        MAX_FILES = limit
    try:
        status = await dest.send(f"{RAT['yoink']} warming up…") if nest else None
        result = await do_export(dest, type, target, dt_a, dt_b, status_msg=status)
    except discord.Forbidden:
        result = None
        await interaction.followup.send("🔒 Could not DM you — enable DMs from server members and try again.")
    finally:
        MAX_FILES = old
    if result:
        await interaction.followup.send(f"Done — delivered to your DMs {RAT['love']}" if nest else "Done — results posted above. ✅")


@bot.tree.command(name="yoink-user", description="Yoink everything a specific user posted")
@yparams("What to yoink from this user")
@admin_gate()
async def slash_yoink_user(interaction: discord.Interaction, user: discord.User,
                           type: str = "all", channel: discord.abc.GuildChannel | None = None,
                           after: str | None = None, nest: bool = False):
    await interaction.response.defer(ephemeral=True)
    target = channel or interaction.channel
    dest = interaction.user if nest else interaction.channel
    dt_a = parse_date(after)
    global MAX_FILES
    old = MAX_FILES
    try:
        status = await dest.send(f"{RAT['yoink']} stalking **{user}'s** post history…") if nest else None
        await do_export(dest, type, target, dt_a, None, author=user, status_msg=status)
    except discord.Forbidden:
        await interaction.followup.send("🔒 Could not DM you — enable DMs from server members.")
    finally:
        MAX_FILES = old
    await interaction.followup.send("Done ✅" + (" (check your DMs)" if nest else ""))


@bot.tree.command(name="yoink-search", description="Yoink files whose name matches a query")
@yparams("File name filter")
@admin_gate()
async def slash_yoink_search(interaction: discord.Interaction, query: str,
                             type: str = "all", channel: discord.abc.GuildChannel | None = None):
    await interaction.response.defer(ephemeral=True)
    target = channel or interaction.channel
    await do_export(interaction.channel, type, target, name_filter=query)
    await interaction.followup.send("Done ✅")


@bot.tree.command(name="yoink-pin", description="Yoink media from pinned messages")
@yparams("What to yoink", channel=True)
@admin_gate()
async def slash_yoink_pin(interaction: discord.Interaction, type: str = "all",
                          channel: discord.abc.GuildChannel | None = None):
    await interaction.response.defer(ephemeral=True)
    target = channel or interaction.channel
    pins = []
    for ch in [target] + list(getattr(target, "threads", [])):
        try:
            pins.extend(await ch.pinned_messages())
        except Exception:
            pass
    seen, files, links = set(), [], []
    for m in pins:
        date = m.created_at.strftime("%Y%m%d")
        for att in m.attachments:
            if att.id in seen:
                continue
            seen.add(att.id)
            filt = TYPE_FILTERS.get(type)
            if filt and not filt(Path(att.filename)):
                continue
            links.append(f"{m.created_at.date().isoformat()} [pinned] {att.url}")
            record_yoink(att.size, att.filename, getattr(target, "name", "?"))
            if att.size <= BATCH_BUDGET and len(files) < MAX_FILES:
                try:
                    files.append((f"{date}_{m.id}_{safe_name(att.filename)}", await att.read()))
                except Exception:
                    pass
    if not files and not links:
        await interaction.followup.send("No pins with media here. 📌❌")
        return
    batch = [discord.File(discord.BytesIO(d), filename=f) for f, d in files[:10]]
    await interaction.channel.send(
        content=f"📌 **{len(files)}** yoinked file(s) from **{len(pins)}** pinned message(s)"
        + (f" (+{len(links)} links in txt)" if links else ""),
        files=batch or None,
    )
    if links:
        await interaction.channel.send(files=[discord.File(
            discord.BytesIO("\n".join(links).encode()), filename="pins.txt")])
    await interaction.followup.send("Done ✅")


@bot.tree.command(name="yoink-emojis", description="Yoink the server's emojis + stickers as a zip")
@admin_gate()
async def slash_yoink_emojis(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    g = interaction.guild
    if g is None:
        await interaction.followup.send("Server only.")
        return
    zbuf = io.BytesIO()
    count = 0
    with zipfile.ZipFile(zbuf, "w", zipfile.ZIP_DEFLATED) as z:
        for e in g.emojis:
            try:
                z.writestr(f"emojis/{safe_name(e.name)}.{('gif' if e.animated else 'png')}", await e.read())
                record_yoink(1024, e.name, f"{g.name}:emojis")
                count += 1
            except Exception:
                pass
        for s in getattr(g, "stickers", []):
            try:
                ext = "png" if s.format == discord.StickerFormatType.png else "apng" if s.format == discord.StickerFormatType.apng else "lottie"
                if s.format == discord.StickerFormatType.gif:
                    ext = "gif"
                z.writestr(f"stickers/{safe_name(s.name)}.{ext}", await s.read())
                count += 1
            except Exception:
                pass
    zbuf.seek(0)
    data = zbuf.getvalue()
    if not count:
        await interaction.followup.send("This server has no custom emojis or stickers. 🤷")
        return
    name = f"{safe_name(g.name)}-emojis.zip"
    await interaction.channel.send(
        content=f"🎭 Yoinked **{count}** emoji(s)/sticker(s) from **{g.name}**!",
        files=[discord.File(io.BytesIO(data), filename=name)],
    )
    await interaction.followup.send("Done ✅")


@bot.tree.command(name="yoink-quote", description="The rat quotes a random classic from this channel")
async def slash_yoink_quote(interaction: discord.Interaction,
                            channel: discord.abc.GuildChannel | None = None):
    await interaction.response.defer(ephemeral=True)
    target = channel or interaction.channel
    cands = []
    async for _l, m in sample_messages(target, cap=400):
        txt = (m.content or "").strip()
        if txt and not m.author.bot and len(m.attachments) == 0:
            cands.append(m)
    if not cands:
        await interaction.followup.send("No quotable messages found here.")
        return
    await send_quote_like(interaction.channel, "🐀 *classic quote:*", random.choice(cands))
    await interaction.followup.send("Done ✅")


@bot.tree.command(name="rat-tax", description="The rat collects its tax: a random image from this channel")
async def slash_rat_tax(interaction: discord.Interaction,
                        channel: discord.abc.GuildChannel | None = None):
    await interaction.response.defer(ephemeral=True)
    target = channel or interaction.channel
    m = await random_attachment_message(target, img_only=True)
    if not m:
        await interaction.followup.send(f"No images to tax here. The rat is disappointed. {RAT['face']}")
        return
    att = random.choice([a for a in m.attachments
                         if Path(a.filename).suffix.lower() in IMG_EXT])
    await interaction.channel.send(
        content=f"{RAT['tax']} **RAT TAX COLLECTED** — one image, taken from {m.author.mention}'s post. "
                f"The rat thanks you for your cooperation.",
        files=[discord.File(io.BytesIO(await att.read()), filename=safe_name(att.filename))],
    )
    record_yoink(att.size, att.filename, getattr(target, "name", "?"))
    await interaction.followup.send("Tax collected ✅")


@bot.tree.command(name="throwback", description="On this day — a random old post from earlier years")
async def slash_throwback(interaction: discord.Interaction,
                          channel: discord.abc.GuildChannel | None = None):
    await interaction.response.defer(ephemeral=True)
    target = channel or interaction.channel
    today = datetime.now(timezone.utc)
    cands = []
    async for _l, m in sample_messages(target, cap=600):
        c = m.created_at
        if c.year < today.year and c.month == today.month and c.day == today.day:
            cands.append(m)
    if not cands:
        await interaction.followup.send(f"No throwbacks from {today.strftime('%B %d')}s of past years here. 🕰️")
        return
    m = random.choice(cands)
    embed = discord.Embed(
        title=f"🕰️ *on this day — {m.created_at.strftime('%B %d, %Y')}:*",
        description=f"{RAT['love']} " + (m.content or "*<just media>*")[:1000],
        color=discord.Color.from_str("#5865F2"),
    )
    embed.set_author(name=str(m.author), icon_url=m.author.display_avatar.url)
    if m.attachments:
        att = m.attachments[0]
        if att.content_type and att.content_type.startswith("image/"):
            embed.set_image(url=att.url)
    await interaction.channel.send(embed=embed)
    await interaction.followup.send("Done ✅")


@bot.tree.command(name="rat-fact", description="A pack rat fact, as rats do")
async def slash_rat_fact(interaction: discord.Interaction):
    await interaction.response.send_message(f"{RAT['squeak']} **Rat fact:** {random.choice(RAT_FACTS)}")


@bot.tree.command(name="hoard", description="Show the rat's hoard statistics")
async def slash_hoard(interaction: discord.Interaction):
    mb = STATE["bytes_yoinked"] / 1024 / 1024
    big = STATE.get("biggest")
    lines = [
        f"{RAT['hoard']} **THE HOARD of Packrat-yoinker**",
        f"• Items yoinked: **{STATE['files_yoinked']}**",
        f"• Hoard size: **{mb:.1f} MB**",
    ]
    if big:
        lines.append(f"• Crown jewel: `{big['file']}` ({big['size']/1024/1024:.1f} MB from {big['channel']})")
    if STATE["daily"] or STATE["watch"]:
        lines.append(f"• Active jobs: **{len(STATE['daily'])}** nightly, **{len(STATE['watch'])}** watched channels")
    await interaction.response.send_message("\n".join(lines))


@bot.tree.command(name="yoink-daily", description="Nightly auto-yoink: yesterday's media, posted automatically")
@app_commands.describe(channel="Channel to raid every night", hour="Hour of day (UTC, default 3)",
                       remove="Remove an existing nightly job for this channel")
@admin_gate()
async def slash_yoink_daily(interaction: discord.Interaction,
                            channel: discord.abc.GuildChannel, hour: int = 3,
                            remove: bool = False):
    cid = str(channel.id)
    if remove:
        before = len(STATE["daily"])
        STATE["daily"] = [j for j in STATE["daily"] if j["channel_id"] != cid]
        save_state()
        removed = before - len(STATE["daily"])
        await interaction.response.send_message(
            f"🌙 Nightly job removed for **#{channel.name}**." if removed
            else f"No nightly job found for **#{channel.name}**.")
        return
    if not (0 <= hour <= 23):
        await interaction.response.send_message("Hour must be 0–23 (UTC).", ephemeral=True)
        return
    STATE["daily"] = [j for j in STATE["daily"] if j["channel_id"] != cid]
    STATE["daily"].append({"guild_id": str(interaction.guild_id), "channel_id": cid,
                           "dest_id": str(interaction.channel_id), "hour": hour,
                           "last_run": datetime.now(timezone.utc).strftime("%Y-%m-%d")})
    save_state()
    await interaction.response.send_message(
        f"{RAT['yoink']} 🌙 The rat will raid **#{channel.name}** every night at {hour:02d}:00 UTC "
        f"and drop yesterday's loot here. Use `remove:true` to stop it.")


@bot.tree.command(name="yoink-watch", description="Live yoink: grab every new post in a channel as it happens")
@app_commands.describe(channel="Channel to watch", remove="Stop watching this channel")
@admin_gate()
async def slash_yoink_watch(interaction: discord.Interaction,
                            channel: discord.abc.GuildChannel, remove: bool = False):
    cid = str(channel.id)
    if remove:
        before = len(STATE["watch"])
        STATE["watch"] = [w for w in STATE["watch"] if w["channel_id"] != cid]
        save_state()
        removed = before - len(STATE["watch"])
        await interaction.response.send_message(
            f"👀 Stopped watching **#{channel.name}**." if removed
            else f"Wasn't watching **#{channel.name}**.")
        return
    STATE["watch"] = [w for w in STATE["watch"] if w["channel_id"] != cid]
    STATE["watch"].append({"guild_id": str(interaction.guild_id), "channel_id": cid,
                           "dest_id": str(interaction.channel_id)})
    save_state()
    await interaction.response.send_message(
        f"{RAT['squeak']} 👀 The rat now watches **#{channel.name}** — every image/video posted gets yoinked "
        f"into here live. Use `remove:true` to stop.")


@bot.tree.command(name="ping", description="Check the rat is alive")
async def slash_ping(interaction: discord.Interaction):
    await interaction.response.send_message(f"🏓 {RAT['face']} *rat noises* ({bot.latency*1000:.0f} ms)", ephemeral=True)


@bot.tree.command(name="about", description="All about Packrat-yoinker")
async def slash_about(interaction: discord.Interaction):
    mb = STATE["bytes_yoinked"] / 1024 / 1024
    APP_ID = "1583162549757677670"
    invite = f"https://discord.com/oauth2/authorize?client_id={APP_ID}&scope=bot+applications.commands&permissions=101376"
    embed = discord.Embed(
        title=f"{RAT['face']} Packrat-yoinker",
        description=(
            f"A pack rat that yoinks media out of channels — images, videos, files, links, "
            f"whole forum sections — and posts them back as tidy hoards. {RAT['yoink']}\n\n"
            f"{RAT['hoard']} **Currently hoarding:** {STATE['files_yoinked']} items ({mb:.1f} MB) "
            f"across **{len(bot.guilds)}** server(s)\n"
            f"{RAT['tax']} Exports are admin-only • nothing is stored server-side"
        ),
        color=0x5865F2,
    )
    embed.add_field(name="🔗 Links", value=(
        f"[GitHub](https://github.com/runebalstad/packrat-yoinker) • "
        f"[Website](https://packrat.runeball.no) • "
        f"[ToS](https://packrat.runeball.no/tos) • "
        f"[Privacy](https://packrat.runeball.no/privacy)"
    ), inline=False)
    embed.add_field(name=f"{RAT['squeak']} Add the rat to your server", value=(
        f"[Invite link]({invite}) — needs *Manage Server* to accept"
    ), inline=False)
    embed.set_footer(text="Open source • MIT • rats are edible (allegedly)")
    await interaction.response.send_message(embed=embed)


# ---------------------------------------------------------------- message events

@bot.event
async def on_message(message: discord.Message):
    # live watch yoink
    if message.guild and not message.author.bot and message.attachments:
        for w in STATE["watch"]:
            if w["channel_id"] == str(message.channel.id):
                dest = bot.get_channel(int(w["dest_id"]))
                if dest:
                    for att in message.attachments:
                        ext = Path(att.filename).suffix.lower()
                        if ext in IMG_EXT | VID_EXT and att.size <= BATCH_BUDGET:
                            try:
                                data = await att.read()
                                await dest.send(
                                    content=f"{RAT['yoink']} *yoink!* `{att.filename}` from {message.author.mention} in #{message.channel.name}",
                                    files=[discord.File(io.BytesIO(data), filename=safe_name(att.filename))],
                                )
                                record_yoink(att.size, att.filename, f"#{message.channel.name}")
                            except Exception as e:
                                print(f"[watch] {e}")
                break

    if message.author.bot:
        return
    content = (message.content or "").strip()
    lower = content.lower()

    if lower.startswith("!ping"):
        await message.channel.send(f"🏓 {RAT['face']} *rat noises* ({bot.latency*1000:.0f} ms)")
        return
    if lower.startswith("!rat-fact"):
        await message.channel.send(f"{RAT['squeak']} **Rat fact:** {random.choice(RAT_FACTS)}")
        return
    if lower.startswith("!hoard"):
        mb = STATE["bytes_yoinked"] / 1024 / 1024
        await message.channel.send(
            f"{RAT['hoard']} **THE HOARD**: {STATE['files_yoinked']} items, {mb:.1f} MB. "
            f"{'Crown jewel: ' + STATE['biggest']['file'] if STATE.get('biggest') else 'Hoard under construction.'}")
        return

    prefix_cmd = None
    for cmd in ("!yoink ", "!export ", "!quote ", "!tax ", "!throwback "):
        if lower.startswith(cmd):
            prefix_cmd = cmd.strip()
            break
    if not prefix_cmd:
        return

    parts = content.split()
    if prefix_cmd == "!quote":
        ch = resolve_channel(parts[1]) if len(parts) > 1 else message.channel
        if not ch:
            await message.channel.send(f"Can't find channel `{parts[1]}`.")
            return
        cands = []
        async for _l, m in sample_messages(ch, cap=400):
            if (m.content or "").strip() and not m.author.bot and not m.attachments:
                cands.append(m)
        if cands:
            await send_quote_like(message.channel, "🐀 *classic quote:*", random.choice(cands))
        else:
            await message.channel.send("No quotable messages found.")
        return

    if prefix_cmd == "!tax":
        ch = resolve_channel(parts[1]) if len(parts) > 1 else message.channel
        if not ch:
            await message.channel.send(f"Can't find channel `{parts[1]}`.")
            return
        m = await random_attachment_message(ch)
        if m:
            att = random.choice([a for a in m.attachments
                                 if Path(a.filename).suffix.lower() in IMG_EXT])
            await message.channel.send(
                content=f"{RAT['tax']} **RAT TAX COLLECTED** from {m.author.mention}",
                files=[discord.File(io.BytesIO(await att.read()), filename=safe_name(att.filename))],
            )
            record_yoink(att.size, att.filename, getattr(ch, "name", "?"))
        else:
            await message.channel.send("No images to tax here.")
        return

    if prefix_cmd == "!throwback":
        ch = resolve_channel(parts[1]) if len(parts) > 1 else message.channel
        if not ch:
            await message.channel.send(f"Can't find channel `{parts[1]}`.")
            return
        now = datetime.now(timezone.utc)
        cands = []
        async for _l, m in sample_messages(ch, cap=600):
            c = m.created_at
            if c.year < now.year and c.month == now.month and c.day == now.day:
                cands.append(m)
        if cands:
            await send_quote_like(message.channel, f"🕰️ *on this day — {random.choice(cands).created_at.strftime('%B %d, %Y')}:*", random.choice(cands))
        else:
            await message.channel.send("No throwbacks today.")
        return

    # !yoink / !export
    if len(parts) < 3:
        await message.channel.send(
            "Usage: `!yoink <images|videos|files|links|all> <#channel> [after YYYY-MM-DD]`\n"
            "Example: `!yoink images #my-builds 2026-01-01`"
        )
        return
    kind = parts[1].lower()
    ch = resolve_channel(parts[2])
    if not ch:
        await message.channel.send(f"Can't find channel `{parts[2]}`. Try <#id> or the exact name.")
        return
    dt_after = parse_date(parts[3]) if len(parts) > 3 else None
    if len(parts) > 3 and not dt_after:
        await message.channel.send(f"Bad date: `{parts[3]}` — use YYYY-MM-DD")
        return
    await do_export(message.channel, kind, ch, dt_after, None)


@bot.event
async def on_command_error(ctx, error):  # not using commands ext; silence
    pass


def main():
    if not TOKEN:
        raise SystemExit(f"No token. Put DISCORD_BOT_TOKEN=… in {CONFIG_PATH} (chmod 600).")
    bot.run(TOKEN, log_level=logging.INFO)


if __name__ == "__main__":
    main()

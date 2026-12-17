# 🐀 Packrat-yoinker

A Discord bot that yoinks media out of channels — images, videos, files and
links — and posts them back as tidy hoards. It handles **forum channels**
(their posts live in hidden threads) and re-uploads everything in batches so
you get the actual files, not just links.

Named after the pack rat: it never dumps its hoard, it only adds.

## Features

- `/yoink` — export images / videos / files / links from any channel, incl. forum posts
- `/yoink-user` — everything a specific user posted
- `/yoink-search` — find files by name
- `/yoink-pin` — media from pinned messages
- `/yoink-emojis` — the server's emojis + stickers as one zip
- `/yoink-daily` — nightly cron: yesterday's media, posted automatically
- `/yoink-watch` — live-yoink every new post in a channel
- `/nest`-mode — deliver any export to your DMs instead of the channel
- Hoard statistics (`/hoard`) and rat-flavored extras: `/rat-tax`, `/throwback`,
  `/yoink-quote`, `/rat-fact`
- Every export ships a `links.txt` (signed CDN URLs) + `manifest.json`
  (thread, author, date, message id, filename, size)

## Requirements

- Python 3.11+
- [discord.py](https://github.com/Rapptz/discord.py) (2.x)
- A Discord application + bot token

## Setup

### 1. Create the application

1. Go to the [Discord Developer Portal](https://discord.com/developers/applications) → **New Application**
2. Give it a name (…may I suggest a rat?), upload an icon if you like
3. **Bot** tab → **Reset Token** → copy it somewhere safe
4. Same tab → enable **Message Content Intent**
5. *(Optional, for verification/App Directory)* **General Information** →
   add links to a Terms of Service and a Privacy Policy — see
   [`worker-legal.mjs`](worker-legal.mjs) for a one-file Cloudflare Worker
   that serves both

### 2. Invite the bot

Replace `YOUR_APP_ID` with the Application ID from the portal:

```
https://discord.com/oauth2/authorize?client_id=YOUR_APP_ID&scope=bot+applications.commands&permissions=101376
```

`101376` = View Channels + Send Messages + Attach Files + Read Message History.

### 3. Configure

```bash
cp .env.example .env      # paste your token
chmod 600 .env
```

| Variable | Default | Meaning |
|---|---|---|
| `DISCORD_BOT_TOKEN` | — | required |
| `ALLOW_EVERYONE` | `false` | let everyone run export commands (not just server admins) |
| `MAX_FILES_PER_EXPORT` | `300` | cap on re-uploaded files per export |
| `BATCH_BUDGET_MB` | `8` | Discord's upload limit per message |

### 4. Run

```bash
python3 -m venv .venv
.venv/bin/pip install -U discord.py
DISCORD_BOT_TOKEN=$(grep DISCORD_BOT_TOKEN .env | cut -d= -f2) .venv/bin/python bot.py
```

The bot logs in, syncs its slash commands and prints
`Logged in as <name> in N guild(s)`.

## Run as a service

A generic systemd template lives in [`packrat-bot.service.example`](packrat-bot.service.example).
Adjust paths/user, then:

```bash
sudo cp packrat-bot.service.example /etc/systemd/system/packrat-bot.service
sudo systemctl daemon-reload
sudo systemctl enable --now packrat-bot
journalctl -u packrat-bot -f
```

Works on any always-on machine — a laptop, a VPS, a Raspberry Pi.

## Commands

| Command | Admin only | What it does |
|---|---|---|
| `/yoink` / `/export` | ✅ | export media/links from a channel (+ forum threads) |
| `/yoink-user` | ✅ | export everything one user posted |
| `/yoink-search` | ✅ | export files matching a name |
| `/yoink-pin` | ✅ | export pinned media |
| `/yoink-emojis` | ✅ | server emojis + stickers as zip |
| `/yoink-daily` | ✅ | nightly auto-export (cron), `remove:true` to stop |
| `/yoink-watch` | ✅ | live-yoink a channel, `remove:true` to stop |
| `/nest` option | — | deliver in DMs |
| `/rat-tax` | — | the rat collects its tax: one random image |
| `/throwback` | — | on this day, from past years |
| `/yoink-quote` | — | the rat quotes a random classic |
| `/rat-fact` | — | pack rat facts |
| `/hoard` | — | the rat's hoard statistics |
| `/ping` | — | rat noises |

DM prefix commands also work: `!yoink <type> <#channel> [after YYYY-MM-DD]`,
`!rat-fact`, `!hoard`, `!quote #chan`, `!tax #chan`, `!throwback #chan`.

## Notes

- The bot never stores your media anywhere: exports are re-uploaded back into
  Discord (channel or DM). Only aggregate counters live in a small local JSON
  (`~/.config/discord/packrat-state.json`).
- Forum channels are handled by exporting each thread; archived threads included.
- Automating anything against Discord's API should respect their
  [Terms of Service](https://discord.com/terms) and rate limits — the bot uses
  the official REST/Gateway only.

## License

[MIT](LICENSE)

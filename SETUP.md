# Film Raffle Bot — Setup Guide

## Prerequisites

- Python 3.10+
- A PostgreSQL or CockroachDB database
- A Discord account with access to the [Discord Developer Portal](https://discord.com/developers/applications)

---

## 1. Create a New Discord Bot

1. Go to [discord.com/developers/applications](https://discord.com/developers/applications) and click **New Application**. Name it whatever you want (e.g. "Film Raffle Bot").
2. Go to the **Bot** section in the left sidebar.
3. Click **Add Bot**, confirm.
4. Under **Token**, click **Reset Token** and copy it — you'll need this later. Keep it secret.
5. Under **Privileged Gateway Intents**, leave **all three off**. The bot needs no privileged
   intents: commands are slash commands, and members are looked up by ID from signup reactions and
   the database rather than from role member lists.

---

## 2. Invite the Bot to Your Server

1. Go to **OAuth2 → URL Generator** in the left sidebar.
2. Under **Scopes**, check both `bot` and `applications.commands`. Without `applications.commands`
   the slash commands will not appear in your server. If the bot was invited before with only
   `bot`, open the new URL and authorize again; you do not need to kick the bot first.
3. Under **Bot Permissions**, check:
   - Send Messages
   - Read Message History
   - Add Reactions
   - Manage Roles
   - Pin Messages
   - Embed Links
   - Send Messages in Threads (for Film Club nominations posted into a thread)
4. Copy the generated URL at the bottom and open it in your browser to invite the bot to your server.

---

## 3. Get the IDs You Need

In Discord, enable Developer Mode: **User Settings → Advanced → Developer Mode**.

Then right-click to copy IDs for:

| What | How to get it |
|---|---|
| **Film raffle channel ID** | Right-click the raffle channel → Copy Channel ID |
| **Film raffle role ID** | Server Settings → Roles → right-click the role → Copy Role ID |
| **Privileged role IDs** | Same as above, for each mod/admin role that should run bot commands |
| **Debug channel ID** | Right-click the channel used for mod commands → Copy Channel ID (optional) |

---

## 4. Configure the Bot

Copy `config.py.sample` to `config.py`:

```bash
cp config.py.sample config.py
```

Edit `config.py` and fill in your values:

```python
CONFIG = {}

CONFIG["GUILD"] = {
    "film-raffle-role-id": 123456789,         # role ID (integer)
    "film-raffle-channel-id": 123456789,      # channel ID (integer)
    "privileged-roles": [123456789, 987654321], # list of mod role IDs
    "debug-channel-id": 123456789,            # optional mod-only channel
    "guild-id": 123456789,                    # optional; makes slash commands appear instantly
}

CONFIG["BOT"] = {
    "bot-token": "YOUR_BOT_TOKEN_HERE",
}

CONFIG["DATABASE_URL"] = "postgresql+asyncpg://user:password@host/dbname"

# Optional — see Section 5
CONFIG["TMDB_API_KEY"] = ""
```

> **Note:** `DATABASE_URL` must use the `postgresql+asyncpg://` prefix, not `postgresql://`.

---

## 5. API Keys (What Works Without Them)

### TMDB API Key (recommended, free)

The `/f` command lets raffle participants submit a film recommendation. Without a TMDB key, it accepts whatever the user types as the title with no validation or normalization.

With a TMDB key, it looks up the film and saves the canonical title and year (e.g. "vertigo 58" → "Vertigo (1958)").

To get one:
1. Register at [themoviedb.org](https://www.themoviedb.org/signup)
2. Go to [Settings → API](https://www.themoviedb.org/settings/api) and request an API key (free, instant)
3. Add it to `config.py`: `CONFIG["TMDB_API_KEY"] = "your-key"`

### Letterboxd API Key (broken — do not bother for now)

The original bot scraped Letterboxd to fetch film titles and user reviews. Letterboxd now blocks all automated requests with Cloudflare bot protection, so this no longer works regardless of credentials.

The affected feature is `/dump-recs-reviews` (fetches each participant's Letterboxd review of their assigned film). Everything else works fine without it.

If Letterboxd ever provides a public API or you obtain an approved key from them, the `get_user_review` function in `lb_bot.py` is already wired up to use it.

---

## 6. Install Dependencies

```bash
pip install -r requirements.txt
```

---

## 7. Run the Bot

```bash
python main.py
```

On SparkHost, set the startup command to `python main.py` (the `Procfile` already has this).

---

## Command Reference

All commands are slash commands: type `/` in Discord and pick one. The old text form still works if
you @mention the bot instead of using `!` (e.g. `@FilmRaffleBot fr-start`), since Discord delivers
message content to bots that are mentioned even without the Message Content Intent.

| Command | Who | Where | What it does |
|---|---|---|---|
| `/fr-start` | Mods | Raffle channel | Posts the signup message with 🎟️ react to join |
| `/fr-roll` | Mods | Raffle channel | Randomly pairs participants and DMs everyone their partner |
| `/fr-reroll` | Mods | Raffle channel | Re-pairs anyone whose partner went MIA |
| `/fr-pause` | Mods | Raffle channel | Pauses rec submission |
| `/fr-resume` | Mods | Raffle channel | Resumes rec submission |
| `/warn-mia` | Mods | Raffle channel | Pings everyone who hasn't submitted yet |
| `/dump-recs` | Mods | Debug channel | Exports all recommendations as a CSV |
| `/fr-ban @user` | Mods | Debug channel | Bans a user from future raffles |
| `/fr-unban user` | Mods | Debug channel | Unbans a user (autocompletes from the naughty list, so users who left the server can be removed too) |
| `/fr-naughty-list` | Mods | Debug channel | Lists banned users |
| `/setlb username` | Anyone | Anywhere | Links your Letterboxd username (required to join raffle) |
| `/setnotes` | Anyone | Anywhere | Add preferences for your recommender (streaming services, genres, etc.) |
| `/showinfo [@user]` | Anyone | Anywhere | Shows linked Letterboxd username and notes (yours by default, or the mentioned user's) |
| `/f film title` | Participants | Raffle channel | Submit your film recommendation to your partner |
| `/fc-form channel [title] [question]` | Mods | Anywhere | Posts a Film Club nomination form with a button (see below) |
| `/fc-winner-add film` | Mods | Anywhere | Adds a past winner so it can't be nominated (pick from suggestions or paste a Letterboxd link) |
| `/fc-winner-remove film` | Mods | Anywhere | Removes a film from the winners list |
| `/fc-winners` | Mods | Anywhere | Sends the winners list as a text file |
| `/fc-winners-import` | Mods | Anywhere | Adds any films on the Letterboxd winners list that the bot doesn't have yet |

---

## Typical Raffle Flow

1. Mod runs `/fr-start` — bot posts signup message
2. Members react 🎟️ to sign up (they must have set `/setlb` first)
3. When signup period ends, mod runs `/fr-roll` — bot pairs everyone and DMs them
4. Participants use `/f Film Title (Year)` to submit their recommendation
5. If someone goes MIA after 24 hours, mod runs `/fr-reroll`
6. Mod runs `/dump-recs` to export the full list at the end

---

## Film Club Nominations

A replacement for the Forms bot. In the channel where people should nominate, a mod runs:

```
/fc-form channel:#film-club-nominations title:Film Club Nominations question:Which film do you nominate?
```

`channel` can be a channel or a thread; `title` and `question` are optional. The bot posts a message
with a **⚒️ Click to Fill out the Form ⚒️** button. Clicking it opens a popup where the member types
a film. The bot then:

1. Looks the film up on TMDB. If several films match, it shows the member a private picker (with a
   "None of these, post as typed" option). If nothing matches, or no TMDB key is set, it posts what
   they typed.
2. Rejects films that break the rules, telling the member why:
   - **Past winners**: anything in the bot's winners list. On first start the bot fills it from the
     [Film Club winners list](https://letterboxd.com/lbreddit/list/r-letterboxd-film-club/) on
     Letterboxd. After that it lives in the database: mods add new winners with `/fc-winner-add`, or
     add them to the Letterboxd list and run `/fc-winners-import`.
   - **Too popular**: films watched by 1,000,000 or more Letterboxd members. The bot starts looking
     these up while the member is still choosing from the picker, and reuses a count for 6 hours.

   Films posted "as typed" can only be checked against the winners list by title, since there's no
   Letterboxd page to read. If Letterboxd can't be reached, the nomination still goes through with a
   ⚠️ note in its footer so mods know to check it by hand.
3. Checks the nominations channel for the same film and rejects duplicates, linking the earlier
   nomination.
4. Posts the nomination there with a Letterboxd link and who nominated it.

The Letterboxd list used for importing and the watch limit can be changed with the `FC_WINNERS_LIST` and `FC_MAX_WATCHES`
environment variables. Letterboxd hides watch counts behind a Cloudflare bot check, so the bot uses
`curl_cffi` (which makes its requests look like Chrome) for all Letterboxd lookups.

The form button keeps working after bot restarts, so the same form message can be reused every round.
Deleting the old nominations before a new round also resets the duplicate check.

# Film Raffle Bot: Handoff Guide

This guide is for whoever is taking over the bot in the r/Letterboxd Discord server. You don't need
to know how to code. Everything happens on websites, by clicking and pasting.

**What the bot does:** it runs the film raffle (signups, random pairing, collecting recommendations)
and the Film Club nomination form.

**Cost:** about $5 a month for hosting (Railway's Hobby plan; check their current price). Everything
else is free.

**The plan:** you'll make a new bot account in Discord, then have a website called Railway run the
code around the clock. Your own computer doesn't need to stay on.

---

## Before you start

You need:

- [ ] **Your own copy of the code.** Make a free [GitHub](https://github.com/signup) account, open
      [github.com/M3kko/film-raffle-bot](https://github.com/M3kko/film-raffle-bot), and click
      **Fork**, then **Create fork**.
- [ ] **"Manage Server" permission** in the Discord server, or an admin who can click one link for you.
- [ ] **A mod role** in the server. The bot's mod commands only work for roles you list in Step 3.
- [ ] **A payment card** for Railway.
- [ ] *Optional:* **the old data file** from the previous owner. See [Old data](#old-data).

Open a private note to paste things into as you go. You'll collect these:

| Name | Your value |
|---|---|
| `BOT_TOKEN` | |
| `TMDB_API_KEY` | |
| `GUILD_ID` | |
| `RAFFLE_CHANNEL_ID` | |
| `RAFFLE_DEBUG_CHANNEL_ID` | |
| `RAFFLE_ROLE_ID` | |
| `PRIVILEGED_ROLES` | |

> **Keep `BOT_TOKEN` secret.** It's the bot's password, and anyone who has it can control the bot.
> Never post it in Discord or save it in the GitHub files. Delete your note when you're done.

---

## Step 1: Create the bot in Discord

1. Go to the [Discord Developer Portal](https://discord.com/developers/applications) and log in.
2. Click **New Application**, give it a name (this is what people will see), and create it.
3. Open **Bot** in the left menu. Click **Reset Token** and copy the token into your note as
   `BOT_TOKEN`. Discord only shows it once. If you lose it, click Reset Token again.
4. On the same page, leave all three **Privileged Gateway Intents** switched **off**.

## Step 2: Invite it to the server

1. Open **OAuth2** in the left menu and find the **URL Generator**.
2. Under **Scopes**, tick `bot` and `applications.commands`. You need both.
3. Under **Bot Permissions**, tick:
   - View Channels
   - Send Messages
   - Send Messages in Threads
   - Embed Links
   - Attach Files
   - Read Message History
   - Add Reactions
   - Manage Messages
   - Pin Messages
   - Manage Roles
4. Copy the link at the bottom, open it, choose the server, and approve. If you don't have Manage
   Server, send the link to an admin.
5. **Don't skip this one.** In Discord, go to **Server Settings → Roles** and drag the new bot's role
   **above** the film raffle role. Otherwise the bot can't give people the raffle role.
6. If the raffle channel or the mod channel is private, add the bot to it.

## Step 3: Copy the IDs

In Discord, turn on **User Settings → Advanced → Developer Mode**. Now you can right-click things and
copy their ID, which is a long number.

| Name | What to right-click |
|---|---|
| `GUILD_ID` | The server's icon → Copy Server ID |
| `RAFFLE_CHANNEL_ID` | The film raffle channel → Copy Channel ID |
| `RAFFLE_DEBUG_CHANNEL_ID` | The private mod channel for bot commands → Copy Channel ID |
| `RAFFLE_ROLE_ID` | Server Settings → Roles → the film raffle role → Copy Role ID |
| `PRIVILEGED_ROLES` | Same, for each mod role that may run the raffle. Separate several with commas: `111,222` |

## Step 4: Get a film database key (free)

This lets the bot recognise film titles. The Film Club form and `/f` work much better with it.

1. Sign up at [themoviedb.org](https://www.themoviedb.org/signup).
2. Go to [Settings → API](https://www.themoviedb.org/settings/api) and request a key.
3. Copy the **API Key** (the short one, not the long "Read Access Token") into your note as
   `TMDB_API_KEY`.

## Step 5: Turn it on with Railway

1. Sign up at [railway.com](https://railway.com) using your GitHub account, and choose the **Hobby** plan.
2. Create a new project and add a **PostgreSQL** database. This is the bot's memory.
3. In the same project, add a **GitHub Repo** and choose `film-raffle-bot`. Allow Railway to see the
   repository if it asks.
4. It may try to start straight away and crash. That's expected, because it has no settings yet.
5. Click the **film-raffle-bot** box (not the Postgres one) and open **Variables**. Add each name and
   value from your note, with no quotes or spaces.
6. Add one more variable, exactly like this:

   | Name | Value |
   |---|---|
   | `DATABASE_URL` | `${{Postgres.DATABASE_URL}}` |

   If your database box isn't called `Postgres`, use its name instead.
7. Click **Deploy** to apply the changes, and wait a few minutes.

## Step 6: Check that it works

1. The bot should show as **online** in Discord.
2. Type `/` in the raffle channel. You should see commands such as `/fr-start`.
3. Run `/setlb` with your Letterboxd username. It should say it was set.
4. In the mod channel, run `/fc-winners`. It should send a file of past Film Club winners, which the
   bot copies from Letterboxd the first time it starts. If the list is empty, run `/fc-winners-import`.

## Step 7: Retire the old bot

Once the new one works, kick the old bot from the server and tell the previous owner they can shut
theirs down. If there's an old Film Club form in a channel, delete it and post a new one with
`/fc-form`, because the old bot's button won't work any more.

---

## Running a raffle

The bot **never starts or rolls a raffle by itself**. The signup message mentions a Monday, but a mod
still has to run the command. Run these in the raffle channel:

1. `/fr-start` posts the signup message. People react with 🎟️ to join.
2. `/dump-recs` saves last round's recommendations. **Do this before rolling, because rolling erases them.**
3. `/fr-roll` pairs everyone up and messages them their partner.
4. Participants submit a film with `/f Film Title`.
5. `/warn-mia` pings anyone who hasn't submitted yet.
6. `/fr-reroll` drops the people who never submitted and re-pairs the rest.

Other useful commands:

| Command | What it does |
|---|---|
| `/fc-form` | Posts the Film Club nomination form |
| `/fc-winner-add` | Adds a winner, so it can't be nominated again |
| `/fr-ban`, `/fr-unban`, `/fr-naughty-list` | Manage who is banned from the raffle |

The full list is in [SETUP.md](SETUP.md), under "Command Reference".

---

## If something goes wrong

On Railway, click the **film-raffle-bot** box, open the latest deployment and look at its **logs**.

| What you see | What to do |
|---|---|
| Bot is offline | Check that your Railway plan is paid, then click **Restart** on the latest deployment |
| Logs say `cannot start bot` | The token is wrong. Reset it in the Developer Portal, update `BOT_TOKEN` on Railway, redeploy |
| Logs mention `int()` and `NoneType` or `invalid literal` | An ID is missing, blank or has extra characters. Recheck Step 3 |
| Logs mention `connection` or `database` | Check that `DATABASE_URL` matches Step 5 and the Postgres box is running |
| Slash commands don't appear | Check `GUILD_ID` and that you ticked `applications.commands`, then restart the bot |
| "You can't use that command here" | Wrong channel, or your role isn't in `PRIVILEGED_ROLES` |
| People react but don't get the role | Move the bot's role above the raffle role (Step 2, part 5) |
| Someone's 🎟️ disappears | They haven't run `/setlb` yet, or they're banned. The bot messages them the reason |
| Nomination has a ⚠️ note | Letterboxd couldn't be checked. Look at that film by hand |

`/dump-recs-reviews` may come back without reviews, because Letterboxd blocks bots. That's a known
problem and nothing you did.

Still stuck? Give this file and the log text to a technical friend or an AI assistant. Remove the
token first if it appears anywhere.

---

## Old data

**You can skip this.** Without the old data, the bot starts fresh:

| Data | If you start fresh |
|---|---|
| Letterboxd usernames and notes | Everyone runs `/setlb` (and `/setnotes`) again |
| Banned users | Re-add them with `/fr-ban`. Run `/fr-naughty-list` on the old bot first and save the list |
| Film Club winners | Copied from Letterboxd again. Any that were only added in Discord need re-adding |
| All-time recommendation counts | **Lost for good** |
| The current raffle round | Lost, so switch over between rounds |

To keep it, ask the previous owner for a database backup and have someone technical load it using the
notes below. The file contains members' Discord IDs, usernames and notes, so keep it private.

---

## Notes for a technical helper

- Python 3.12 and discord.py. Railway builds from the `Dockerfile`. It's a background worker, so it
  needs no domain or port. Leave Railway's serverless/sleep option off, and run only one copy.
- All settings come from environment variables read in `config.py`. Ignore the part of SETUP.md that
  says to paste values into that file. Optional extras: `FC_WINNERS_LIST`, `FC_MAX_WATCHES`, `LOGLEVEL`.
- Tables are created automatically on first start.
- `db.py` turns database SSL off. Railway's private `DATABASE_URL` is fine with that, but hosts that
  require SSL (Neon, Supabase and similar) need a change in `Database.init`.
- The old deployment is on Fly.io: app `m3kko-film-raffle-bot`, database `m3kko-film-raffle-db`.
- To load a custom-format `pg_dump` backup, stop the bot, run this with the Postgres service's public
  connection URL, then start the bot again:

  ```bash
  pg_restore --clean --if-exists --no-owner --no-acl -d "PUBLIC_DATABASE_URL" raffle-backup.dump
  ```

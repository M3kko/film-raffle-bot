import asyncio
import discord
import logging
import random
import re
import os
import csv
from datetime import datetime, timedelta, timezone
from io import StringIO
from typing import Optional

from discord import app_commands
from discord.ext import commands
import aiohttp

from config import CONFIG
from lb_bot import search_films
from db import Database, Raffle
from decorators import only_in_debug_channel, only_in_raffle_channel, typing_indicator, privileged

from commands.userdata import Userdata
from commands.usercontrol import Usercontrol

db = Database(CONFIG["DATABASE_URL"])
logger = logging.getLogger('raffle_bot')


class MyClient(commands.Bot):
    def __init__(self, raffle_channel_id, raffle_role_id, *args, **kwargs):
        self.raffle_channel_id = raffle_channel_id
        self.raffle_role_id = raffle_role_id
        super().__init__(*args, **kwargs)
        self.emoji_for_role = discord.PartialEmoji(name='🎟️')

    async def setup_hook(self):
        await self.add_cog(Userdata(db))
        await self.add_cog(Usercontrol(db))
        await seed_master_from_csv()
        await self.sync_app_commands()

    async def sync_app_commands(self):
        """Register slash commands with Discord.

        With CONFIG["GUILD"]["guild-id"] set, commands are synced to that guild and show up
        immediately. Without it they are synced globally, which can take up to an hour to appear.
        """
        guild_id = CONFIG["GUILD"].get("guild-id")
        try:
            if guild_id:
                guild = discord.Object(id=int(guild_id))
                self.tree.copy_global_to(guild=guild)
                synced = await self.tree.sync(guild=guild)
            else:
                synced = await self.tree.sync()
            logger.info(f'synced {len(synced)} slash commands (guild-id={guild_id})')
        except discord.HTTPException:
            logger.exception('failed to sync slash commands; is the bot invited with the applications.commands scope?')

    # ---- Member lookups without the Server Members intent ----
    # Discord declined the privileged Server Members intent for this app, so the member cache is
    # nearly empty and the role member lists are unavailable. Everything below works from IDs the
    # bot already knows (reactions, database rows, the invoking user) plus single-member REST fetches,
    # which Discord allows without the intent.

    async def fetch_member(self, guild, user_id):
        """Return the guild Member for an ID, or None if they are no longer in the server."""
        member = guild.get_member(int(user_id))
        if member is not None:
            return member
        try:
            return await guild.fetch_member(int(user_id))
        except discord.NotFound:
            return None

    async def fetch_user_by_id(self, user_id):
        """Return the User for an ID (cache first, then REST), or None if the account is gone."""
        user = self.get_user(int(user_id))
        if user is not None:
            return user
        try:
            return await self.fetch_user(int(user_id))
        except discord.NotFound:
            return None

    async def get_signup_message(self, guild):
        """The current round's signup message, or None if there is no open signup."""
        db_guild = await db.get_guild(guild.id)
        if db_guild is None or db_guild.raffle_message_id is None:
            return None
        channel = guild.get_channel(self.raffle_channel_id)
        if channel is None:
            return None
        try:
            return await channel.fetch_message(int(db_guild.raffle_message_id))
        except discord.NotFound:
            return None

    async def get_signup_reactor_ids(self, guild):
        """IDs of everyone who reacted with the ticket emoji on the current signup message."""
        message = await self.get_signup_message(guild)
        if message is None:
            return []
        ids = []
        for reaction in message.reactions:
            if str(reaction.emoji) != str(self.emoji_for_role):
                continue
            async for user in reaction.users(limit=None):
                if not user.bot:
                    ids.append(user.id)
        return ids

    async def get_participants(self, guild):
        """Members signed up for the current round.

        Candidates are the people who reacted on the signup message; each is fetched to confirm
        they are still in the server and still hold the raffle role (mods may remove it by hand).
        """
        raffle_role = guild.get_role(self.raffle_role_id)
        participants = []
        for user_id in await self.get_signup_reactor_ids(guild):
            member = await self.fetch_member(guild, user_id)
            if member is not None and raffle_role in member.roles:
                participants.append(member)
        logger.info(f'get_participants: {len(participants)} members hold the raffle role')
        return participants

    async def clear_raffle_role(self, guild, channel=None):
        """Remove the raffle role from everyone who might still hold it. Runs as a background task.

        Candidates are last round's raffle entries plus anyone reacted on an open signup message.
        """
        raffle_role = guild.get_role(self.raffle_role_id)
        if not raffle_role:
            return
        candidate_ids = {int(entry.sender_id) for entry in await db.get_all_reccs(guild.id)}
        candidate_ids.update(await self.get_signup_reactor_ids(guild))
        members = []
        for user_id in candidate_ids:
            member = await self.fetch_member(guild, user_id)
            if member is not None and raffle_role in member.roles:
                members.append(member)
        if not members:
            logger.info('clear_raffle_role: nobody holds the raffle role')
            return
        total = len(members)
        logger.info(f'clear_raffle_role: queued removal of {total} members')
        if channel:
            await channel.send(f"Clearing raffle role from {total} members in the background...")
        removed = 0
        failed = 0
        for member in members:
            try:
                await member.remove_roles(raffle_role)
                removed += 1
            except Exception as e:
                failed += 1
                logger.warning(f'clear_raffle_role: failed to remove from {member.id}: {e}')
            # Pause every 5 removals to avoid rate limits
            if (removed + failed) % 5 == 0:
                await asyncio.sleep(1)
        logger.info(f'clear_raffle_role: done. removed={removed} failed={failed}')
        if channel:
            await channel.send(f"Done clearing raffle role. Removed: {removed}, Failed: {failed}")

    async def ping_user(self, guild, user1, user2):
        member = user1 if isinstance(user1, discord.Member) else await self.fetch_member(guild, user1.id)
        raffle_channel = guild.get_channel(CONFIG["GUILD"]["film-raffle-channel-id"])

        if member is None:
            return
        lb_user1 = await db.get_user(user1.id)
        lb_user2 = await db.get_user(user2.id)
        message = f"""
__**Film Raffle Assignment**__
The time has come! Please provide your recommendation in the r/Letterboxd server within 24 hours of this message.

**You've been paired with:** {user2.mention} (if you cannot see the username check the pinned message in {raffle_channel.mention})
""".lstrip()
        if lb_user2:
            if lb_user2.lb_username is not None:
                message += f"**Their Letterboxd username is: {lb_user2.lb_username}** (https://letterboxd.com/{lb_user2.lb_username})\n"
            if lb_user2.note:
                message += f"**Additional notes: {lb_user2.note}**\n"

            if lb_user1 and lb_user1.lb_username:
                if lb_user2.lb_username:
                    message += f'You can use letterboxd-diff to quickly filter films you\u2019ve seen that they haven\u2019t: https://letterboxd-diff.streamlit.app/\n'
            else:
                message += '\n**Be sure to add your letterboxd username using the `/setlb` command.**\n'

        message += f'\nTo submit your recommendation, head to the r/Letterboxd server {raffle_channel.mention} channel and use the `/f` command. Remember to tag your partner and let them know why you chose the film!'

        await member.send(message)

    def create_random_mapping(self, users):
        """
        Creates a random mapping between users.
        Shuffles the list and creates a ring: each user is paired with the next,
        and the last user is paired back to the first.
        """
        random.shuffle(users)
        randomized_list = []
        for i in range(len(users) - 1):
            randomized_list.append((users[i], users[i + 1]))
        randomized_list.append((users[-1], users[0]))
        return randomized_list

    def raffle_entries_to_list(self, raffle_entries):
        entry_map = {}
        for entry in raffle_entries:
            entry_map[entry.sender_id] = entry.receiver_id
        first = raffle_entries[0].sender_id
        lst = [first]
        curr = entry_map[first]
        while curr != first:
            lst.append(curr)
            curr = entry_map[curr]
        return lst

    def raffle_entries_to_orig_entry_list(self, raffle_entries):
        lookup = {}
        entry_map = {}
        for entry in raffle_entries:
            lookup[entry.sender_id] = entry
            entry_map[entry.sender_id] = entry.receiver_id
        first = raffle_entries[0].sender_id
        lst = [lookup[first]]
        curr = entry_map[first]
        while curr != first:
            lst.append(lookup[curr])
            curr = entry_map[curr]
        return lst

    async def is_user_allowed(self, guild_id, discord_user):
        dbuser = await db.get_user(discord_user.id)
        if dbuser is None or dbuser.lb_username is None:
            await discord_user.send(CONFIG["CHAT"]["DM_INTRO"])
            return False
        naughty = await db.get_user_naughty(guild_id, discord_user.id)
        if naughty:
            logger.info(f"user {discord_user.id} naughty")
            message = "You've been banned from participating in the raffle. Contact the mods if you think this is a mistake."
            if naughty.reason:
                message += f'\nReason: {naughty.reason}'
            await discord_user.send(message)
            return False
        return True

    async def create_user_if_not_exist(self, user):
        dbuser = await db.get_user(user.id)
        if dbuser is None:
            await db.add_user(user.id)

    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent):
        if not await self.check_emoji_payload(payload):
            return

        guild = self.get_guild(payload.guild_id)
        role = guild.get_role(self.raffle_role_id)
        if role is None:
            logger.error("could not find role to add")
            return

        await self.create_user_if_not_exist(payload.member)
        user_allowed = await self.is_user_allowed(payload.guild_id, payload.member)
        if user_allowed:
            try:
                await payload.member.add_roles(role)
                logger.info(f'role assigned to {payload.member.name}')
            except discord.HTTPException:
                logger.error("error while adding role")
                raise
        else:
            channel = self.get_channel(payload.channel_id)
            message = await channel.fetch_message(payload.message_id)
            await message.remove_reaction(payload.emoji, discord.Object(id=payload.user_id))

    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent):
        if not await self.check_emoji_payload(payload):
            return

        guild = self.get_guild(payload.guild_id)
        role = guild.get_role(self.raffle_role_id)
        if role is None:
            logger.error("role is not defined")
            return

        member = await self.fetch_member(guild, payload.user_id)
        if member is None:
            logger.warning(f"member of id '{payload.user_id}' not found")
            return

        try:
            await member.remove_roles(role)
            logger.info(f'role removed from {member.name}')
        except discord.HTTPException:
            pass

    async def check_emoji_payload(self, payload: discord.RawReactionActionEvent) -> bool:
        db_guild = await db.get_guild(payload.guild_id)
        logger.info(f'got emoji payload: db_guild={db_guild}')
        if db_guild is None or db_guild.raffle_message_id is None:
            logger.info(f'guild={payload.guild_id} no raffle message_id')
            return False
        if payload.message_id != int(db_guild.raffle_message_id):
            logger.info(f'payload message id={payload.message_id} does not match raffle_message_id={db_guild.raffle_message_id}')
            return False
        if payload.user_id == self.user.id:
            return False
        if payload.emoji != self.emoji_for_role:
            logger.warning(f"payload emoji does not match: {payload.emoji}")
            return False

        guild = self.get_guild(payload.guild_id)
        if guild is None:
            logger.error(f"guild of {payload.guild_id} not found")
            return False

        return True


# No privileged intents. Discord declined Message Content and Server Members for this app, so:
# - commands are slash commands (the text form still works via @mention or DM, where Discord
#   delivers content without the intent), and
# - member lookups go through the helpers on MyClient instead of the member cache / role lists.
intents = discord.Intents.default()

raffle_channel_id = CONFIG["GUILD"]["film-raffle-channel-id"]
raffle_role_id = CONFIG["GUILD"]["film-raffle-role-id"]

bot = MyClient(raffle_channel_id, raffle_role_id, command_prefix=commands.when_mentioned_or('!'), intents=intents)


async def seed_master_from_csv():
    """Seed MasterRecommendation table from recc_list.csv if the table is empty."""
    csv_path = os.path.join(os.path.dirname(__file__), 'recc_list.csv')
    if not os.path.exists(csv_path):
        logger.warning('recc_list.csv not found, skipping master seed')
        return
    records = []
    with open(csv_path, newline='', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        for row in reader:
            title = row['Title'].strip()
            year = row['Year'].strip() if row.get('Year') else None
            if year == 'NA':
                year = None
            # Parse count from "Times this film has been recommended: <strong>38</strong>"
            review = row.get('Review', '')
            count = 0
            match = re.search(r'<strong>(\d+)</strong>', review)
            if match:
                count = int(match.group(1))
            records.append((title, year, count))
    await db.seed_master_recs(records)


async def silent_pin_message(message: discord.Message):
    try:
        await message.pin()
    except discord.Forbidden:
        logger.warning("don't have perms for pinning message")


async def ack(ctx, text):
    """Reply to a slash invocation that otherwise produces no response to the interaction.

    Prefix invocations are left alone so their behaviour is unchanged.
    """
    if ctx.interaction is not None:
        await ctx.send(text, ephemeral=True)


async def unpin_all_bot_messages(ctx):
    pins = await ctx.channel.pins()
    tasks = []
    for message in pins:
        if message.author == bot.user:
            tasks.append(asyncio.create_task(message.unpin()))
    if tasks:
        await asyncio.wait(tasks)


async def add_guild_if_not_exists(guild_id):
    guild = await db.get_guild(guild_id)
    if guild is None:
        await db.add_guild(guild_id)


async def send_roll_msg(map_list, ctx):
    pin_tasks = []
    roll_msg = ''
    for pair in map_list:
        if pair[0] is None or pair[1] is None:
            logger.error(f'pair[0]={pair[0]} pair[1]={pair[1]}')
            user = pair[0].mention if pair[0] else pair[1].mention if pair[1] else 'Unknown'
            roll_msg += f'{user} could not be matched because their partner was not found.\n'
            continue
        roll_msg += '{} \u00bb {}\n'.format(pair[0].mention, pair[1].mention)
        if len(roll_msg) > 1950:
            message = await ctx.send(roll_msg)
            pin_tasks.append(asyncio.create_task(silent_pin_message(message)))
            roll_msg = ''

    if roll_msg:
        message = await ctx.send(roll_msg)
        pin_tasks.append(asyncio.create_task(silent_pin_message(message)))
    if pin_tasks:
        await asyncio.wait(pin_tasks)


def slugify_film_title(title):
    """Convert a film title like 'The Ugly Stepsister (2025)' to a Letterboxd-style slug."""
    # Strip year in parentheses
    title = re.sub(r'\s*\(\d{4}\)\s*$', '', title)
    title = title.lower().strip()
    # Replace spaces/underscores with hyphens, remove non-alphanumeric (keep hyphens)
    title = re.sub(r'[\s_]+', '-', title)
    title = re.sub(r'[^a-z0-9-]', '', title)
    title = re.sub(r'-+', '-', title).strip('-')
    return title


def get_entry_map(raffle_entries):
    return {entry.sender_id: entry.receiver_id for entry in raffle_entries}


@bot.hybrid_command(name='fr-start', description="Start the film raffle: posts the signup message")
@privileged()
@only_in_raffle_channel()
@typing_indicator()
async def raffle_start(ctx):
    """Starts the film raffle. Sends a message with a reaction to join."""
    try:
        logger.info(f'fr-start: guild={ctx.guild.id} channel={ctx.channel.id}')
        await add_guild_if_not_exists(ctx.guild.id)
        logger.info('fr-start: set raffle_rolled=False')
        await db.guild_set_raffle_rolled(ctx.guild.id, False)
        logger.info('fr-start: queuing background role clear')
        asyncio.create_task(bot.clear_raffle_role(ctx.guild))
        logger.info('fr-start: unpinning messages')
        await unpin_all_bot_messages(ctx)
        logger.info('fr-start: setup done, sending signup message')

        guild = ctx.guild
        raffle_role = guild.get_role(bot.raffle_role_id)
        raffle_channel = ctx.channel

        today = datetime.now(timezone.utc)
        days_until_monday = (7 - today.weekday()) % 7  # 0 if today is Monday
        coming_monday = today + timedelta(days=days_until_monday)
        coming_monday = coming_monday.replace(hour=13, minute=0, second=0, microsecond=0)
        # If the computed time is in the past, push to next Monday
        if coming_monday <= today:
            coming_monday += timedelta(weeks=1)
        coming_monday_timestamp = int(coming_monday.timestamp())

        new_message = await raffle_channel.send(
            f'__**Film Raffle Signups**__\n'
            f'Want to participate in the next round? Simply react {bot.emoji_for_role} below to join! '
            f'After you react, please double-check that you have the "{raffle_role.mention}" role. '
            f'If you don\u2019t, please unreact and react again until you have the role. '
            f'Please note that you must be able to provide a film recommendation within 24 hours of the raffle, '
            f'which will occur on **<t:{coming_monday_timestamp}:F>**. '
            f'Once you have received your film suggestion, we ask that you watch and review (even just a few thoughts) '
            f'before the next raffle in two weeks\u2019 time. '
            f'Keep an eye out for a DM for more info. Happy raffling!'
        )
        logger.info(f'fr-start: message sent, adding reaction')
        await new_message.add_reaction(bot.emoji_for_role)
        logger.info(f'fr-start: pinning message')
        await silent_pin_message(new_message)
        logger.info(f'fr-start: saving to db')
        await db.start_raffle(guild.id, new_message.id)
        logger.info(f'fr-start: complete!')
        await ack(ctx, 'Raffle signups posted.')
    except Exception as e:
        logger.error(f'fr-start error: {e}', exc_info=True)
        await ctx.send(f"Error: {e}")


@bot.hybrid_command(name='fr-pause', description="Pause film raffle rec collection")
@privileged()
@only_in_raffle_channel()
async def raffle_pause(ctx):
    """Pauses film raffle rec collection."""
    await db.guild_set_raffle_rolled(ctx.guild.id, False)
    await ctx.send("Film raffle paused.")


@bot.hybrid_command(name='fr-resume', description="Resume film raffle rec collection")
@privileged()
@only_in_raffle_channel()
async def raffle_resume(ctx):
    """Resumes film raffle rec collection."""
    await db.guild_set_raffle_rolled(ctx.guild.id, True)
    await ctx.send("Film raffle resumed.")


@bot.hybrid_command(name='fr-roll', description="Roll the raffle. DANGER: clears all existing entries. Run dump-recs first")
@privileged()
@only_in_raffle_channel()
async def roll_raffle(ctx):
    """Roll the raffle. DANGER: clears all existing raffle entries. Use dump-recs first."""
    await ctx.defer()
    guild = ctx.guild
    users = [member for member in await bot.get_participants(guild) if not member.bot]
    if len(users) < 2:
        await ctx.send("Not enough users for rolling the raffle.")
        return

    await db.clear_raffle_db(guild.id)
    emoji = bot.get_emoji(774310027359158273) or ''
    await ctx.send(f"The Senate knows what's best for you. {emoji}")
    rando_list = bot.create_random_mapping(users)
    await send_roll_msg(rando_list, ctx)

    await db.add_raffle_entries([
        Raffle(guild_id=str(guild.id), sender_id=str(pair[0].id), receiver_id=str(pair[1].id), recomm=None)
        for pair in rando_list
    ])
    await ctx.send("That's all folks! If there's an issue contact the mods, otherwise have fun!")
    await db.guild_set_raffle_rolled(guild.id, True)
    await db.guild_remove_raffle_message_id(guild.id)

    ping_tasks = [asyncio.create_task(bot.ping_user(guild, pair[0], pair[1])) for pair in rando_list]
    await asyncio.wait(ping_tasks)


@bot.hybrid_command(name='fr-reroll', description="Re-pair anyone whose partner went MIA")
@privileged()
@only_in_raffle_channel()
async def reroll(ctx):
    """Re-pairs anyone whose partner went MIA."""
    await ctx.defer()
    if not (await db.get_guild(ctx.guild.id)).raffle_rolled:
        await ctx.send("Cannot re-roll before rolling.")
        return

    guild = ctx.guild
    raffle_role = guild.get_role(raffle_role_id)
    mia_members = await db.get_mia(guild.id)
    mia_member_id_set = {str(member.sender_id) for member in mia_members}

    raffle_entries = await db.get_all_reccs(guild.id)
    members = {}
    for entry in raffle_entries:
        member = await bot.fetch_member(guild, entry.sender_id)
        if member is None:
            mia_member_id_set.add(str(entry.sender_id))
        else:
            members[str(entry.sender_id)] = member

    if len(raffle_entries) - len(mia_member_id_set) < 2:
        await ctx.send("Too few people to re-roll.")
        return

    entry_map = get_entry_map(raffle_entries)
    entry_list = bot.raffle_entries_to_list(raffle_entries)
    await db.remove_all_raffle_entries_by_users(guild.id, list(mia_member_id_set))

    new_entry_list = [uid for uid in entry_list if uid not in mia_member_id_set]
    new_pairings = []
    tasks = []

    for i in range(-1, len(new_entry_list) - 1):
        curr = new_entry_list[i]
        next_ = new_entry_list[i + 1]
        if entry_map[curr] != next_:
            tasks.append(asyncio.create_task(db.add_raffle_entry(guild.id, curr, next_)))
            new_pairings.append((members.get(str(curr)), members.get(str(next_))))

    for pair in new_pairings:
        if pair[0] is None or pair[1] is None:
            continue
        tasks.append(asyncio.create_task(pair[0].add_roles(raffle_role)))
        tasks.append(asyncio.create_task(bot.ping_user(guild, pair[0], pair[1])))

    if new_pairings:
        await send_roll_msg(new_pairings, ctx)
    else:
        await ctx.send("No one to pair.")

    if tasks:
        await asyncio.wait(tasks)


@bot.hybrid_command(name='debug', description="List MIA participants")
@privileged()
@only_in_debug_channel()
async def debug(ctx):
    await ctx.defer()
    guild = ctx.guild
    mia_members = await db.get_mia(guild.id)
    mia_member_id_set = {str(member.sender_id) for member in mia_members}
    logger.info(f'mia_member_id_set={mia_member_id_set}')

    raffle_entries = await db.get_all_reccs(guild.id)
    for entry in raffle_entries:
        if await bot.fetch_member(guild, entry.sender_id) is None:
            logger.info(f'user with id={entry.sender_id} left the server')
            mia_member_id_set.add(str(entry.sender_id))
    logger.info(f'final mia_member_id_set={mia_member_id_set}')

    message = 'MIA\n'
    for mia in mia_member_id_set:
        try:
            user = await bot.fetch_user(mia)
        except discord.NotFound:
            continue
        message += f'{user.name}\n'
    await ctx.send(message)


@bot.hybrid_command(name='dump-recs', description="Export all recommendations as CSV")
@only_in_debug_channel()
@privileged()
@typing_indicator()
async def dump_reccs(ctx):
    """Export all recommendations as CSV."""
    await dump_recs_raw(ctx)


@bot.hybrid_command(name='dump-recs-reviews', description="Export all recommendations with review links as CSV")
@only_in_debug_channel()
@privileged()
@typing_indicator()
async def dump_recs_reviews(ctx):
    """Export all recommendations with review data as CSV."""
    await dump_recs_raw(ctx, True)


async def dump_recs_raw(ctx, with_reviews=False):
    recs = await db.get_all_reccs(ctx.guild.id)
    if not recs:
        await ctx.send("No raffle entries found.")
        return
    roll_msg = ''
    csv_content = StringIO()
    csv_writer = csv.DictWriter(csv_content, fieldnames=['Position', 'Name', 'Year', 'tmdbID', 'Description'])
    csv_writer.writeheader()
    recs = [rec for rec in bot.raffle_entries_to_orig_entry_list(recs) if rec.recomm]
    if not recs:
        await ctx.send("No recommendations submitted yet.")
        return
    logger.info(f'dump-recs: recs={recs}')

    def linkify_user(name, lb_username):
        if lb_username is None:
            return name
        return f'<a href="https://letterboxd.com/{lb_username}">{name}</a>'

    for position, rec in enumerate(recs):
        d_sender = await bot.fetch_user_by_id(rec.sender.user_id)
        d_receiver = await bot.fetch_user_by_id(rec.receiver.user_id)
        if d_sender is None or d_receiver is None:
            logger.error("sender or receiver not found.")
            continue

        movie_title = rec.recomm

        sender_name = d_sender.name
        if rec.sender.lb_username:
            sender_name = f'<a href="https://letterboxd.com/{rec.sender.lb_username}">{sender_name}</a>'
        receiver_name = d_receiver.name
        if rec.receiver.lb_username:
            receiver_name = f'<a href="https://letterboxd.com/{rec.receiver.lb_username}">{receiver_name}</a>'

        movie_split = movie_title.rsplit('(', 1)
        if len(movie_split) == 2:
            movie, year = movie_split
        else:
            movie, year = movie_title, ''
        movie = movie.strip()
        year = year.strip(')')
        if len(year) != 4:
            movie = movie_title
            year = ''

        film_slug = slugify_film_title(rec.recomm)
        lb_review_link = None
        if rec.receiver.lb_username and film_slug:
            lb_review_link = f'https://letterboxd.com/{rec.receiver.lb_username}/film/{film_slug}/'

        tmdb_id = rec.recomm_identifier or ''
        movie_html = f'<b>{movie}</b>'
        if tmdb_id:
            movie_html = f'<a href="https://letterboxd.com/tmdb/{tmdb_id}">{movie_html}</a>'

        if lb_review_link and with_reviews:
            roll_msg += f'{sender_name} \u00bb {receiver_name} | {movie_html} ({year}) | <a href="{lb_review_link}">Review</a>\n'
        else:
            roll_msg += f'{sender_name} \u00bb {receiver_name} | {movie_html} ({year})\n'

        description = f'{linkify_user(d_sender.name, rec.sender.lb_username)} \u00bb {linkify_user(d_receiver.name, rec.receiver.lb_username)}'
        if lb_review_link and with_reviews:
            description += f' <a href="{lb_review_link}">Link to review</a>'

        csv_writer.writerow({"Position": position, "Name": movie, "Year": year, "tmdbID": tmdb_id, "Description": description})

    csv_content.seek(0)
    await ctx.send("", file=discord.File(StringIO(roll_msg), "recs.txt"))
    await ctx.send("", file=discord.File(csv_content, "recs.csv"))


@bot.hybrid_command(name='masterlist', description="Export the all-time master recommendation list as CSV")
@only_in_debug_channel()
@privileged()
@typing_indicator()
async def masterlist(ctx):
    """Export the all-time master recommendation list as CSV."""
    recs = await db.get_master_list()
    if not recs:
        await ctx.send("No master recommendations found.")
        return
    csv_content = StringIO()
    csv_writer = csv.DictWriter(csv_content, fieldnames=['Title', 'Year', 'Review'])
    csv_writer.writeheader()
    for rec in recs:
        if rec.count < 5:
            continue
        year = rec.year if rec.year else 'NA'
        csv_writer.writerow({
            'Title': rec.title,
            'Year': year,
            'Review': f'Times this film has been recommended: <strong>{rec.count}</strong>',
        })
    csv_content.seek(0)
    await ctx.send("", file=discord.File(csv_content, "masterlist.csv"))


@bot.hybrid_command(name='warn-mia', description="Ping everyone who hasn't submitted their recommendation yet")
@only_in_raffle_channel()
@privileged()
@typing_indicator()
async def warn_mia(ctx):
    """Ping everyone who hasn't submitted their recommendation yet."""
    mia_entries = await db.get_mia(ctx.guild.id)
    if not mia_entries:
        await ctx.send("Everyone has submitted their recommendation.")
        return
    message = '**Please provide film raffle recommendations to your raffle partner**\n\n'

    for entry in mia_entries:
        message += f'<@{entry.sender_id}>\n'
        if len(message) > 1950:
            await ctx.send(message)
            message = ''
    if message:
        await ctx.send(message)


class FilmPickerView(discord.ui.View):
    """Buttons letting the invoking user pick which search result they meant."""

    def __init__(self, author, films, on_pick, timeout=60):
        super().__init__(timeout=timeout)
        self.author = author
        self.on_pick = on_pick
        self.message = None
        for i, film in enumerate(films):
            self.add_item(self._make_pick_button(i, film))
        cancel = discord.ui.Button(label='Cancel', style=discord.ButtonStyle.secondary)
        cancel.callback = self._cancel
        self.add_item(cancel)

    def _make_pick_button(self, i, film):
        button = discord.ui.Button(label=str(i + 1), style=discord.ButtonStyle.primary)

        async def callback(interaction):
            self.stop()
            await self.on_pick(interaction, film)

        button.callback = callback
        return button

    async def _cancel(self, interaction):
        self.stop()
        await interaction.response.edit_message(
            content='Cancelled — no recommendation saved.', embed=None, view=None)

    async def interaction_check(self, interaction):
        if interaction.user.id != self.author.id:
            await interaction.response.send_message(
                "These aren't your search results to pick from.", ephemeral=True)
            return False
        return True

    async def on_timeout(self):
        if self.message:
            try:
                await self.message.edit(
                    content='Selection timed out — run `/f` again to submit your recommendation.',
                    embed=None, view=None)
            except discord.HTTPException:
                pass


@bot.hybrid_command(name='f', aliases=['film', 'kino', 'F'], description="Submit your film recommendation to your raffle partner")
@only_in_raffle_channel()
@app_commands.describe(movie_query='Film title, optionally followed by the year')
async def recc_intercept(ctx, *, movie_query: str):
    if not (await db.get_guild(ctx.guild.id)).raffle_rolled:
        await ack(ctx, "The raffle hasn't been rolled yet, so recommendations aren't open.")
        return

    raffle_entry = await db.get_raffle_entry_by_sender(ctx.guild.id, ctx.author.id)
    if raffle_entry is None:
        await ctx.send("Who are you. I don't know you. Sign up for raffle before rolling next time. smh.")
        return
    await ctx.defer()

    async def finalize(movie_title, film=None):
        """Save the recommendation and return the announcement text."""
        raffle_role = ctx.guild.get_role(raffle_role_id)
        await ctx.author.remove_roles(raffle_role)
        await db.recomm_movie(ctx.guild.id, ctx.author.id, movie_title,
                              str(film.tmdb_id) if film else '')

        # Update master recommendation count
        movie_split = movie_title.rsplit('(', 1)
        if len(movie_split) == 2:
            m_title = movie_split[0].strip()
            m_year = movie_split[1].strip(')')
            if len(m_year) != 4:
                m_title = movie_title
                m_year = None
        else:
            m_title = movie_title
            m_year = None
        await db.increment_master_rec(m_title, m_year)

        receiver = await bot.fetch_member(ctx.guild, raffle_entry.receiver_id)
        if receiver is None:
            return "Your raffle partner seems to have left the server. Guess they don't like you. Don't worry, I do :). So sit tight and wait for the re-rolling tomorrow."
        announcement = f'{ctx.author.mention} recommended {receiver.mention} "{movie_title}"'
        if film:
            announcement += f'\n<{film.lb_url}>'
        return announcement

    tmdb_api_key = CONFIG.get("TMDB_API_KEY")
    if not tmdb_api_key:
        # No API key — accept whatever the user typed, like before
        movie_title = movie_query.replace('.', ' ').strip()
        if movie_title:
            await ctx.send(await finalize(movie_title))
        return

    try:
        films = await search_films(movie_query, tmdb_api_key, limit=5)
    except Exception:
        logger.exception(f"error occurred while searching for '{movie_query}'")
        films = []

    if not films:
        await ctx.send(f"I do not know about '{movie_query}'. Please make sure you have only included the title of the movie. If there are multiple movies with the same name, include the year next to the name.")
        return

    if len(films) == 1:
        await ctx.send(await finalize(films[0].display, films[0]))
        return

    async def pick(interaction, film):
        announcement = await finalize(film.display, film)
        await interaction.response.edit_message(content=announcement, embed=None, view=None)

    view = FilmPickerView(ctx.author, films, pick)
    view.message = await ctx.send(embed=_picker_embed(films), view=view)


def _picker_embed(films):
    return discord.Embed(
        title='Which film do you mean?',
        description='\n'.join(
            f'**{i + 1}.** [{film.display}]({film.lb_url})' for i, film in enumerate(films)),
    )


@bot.hybrid_command(name='test-picker', description="Test the film picker end-to-end")
@only_in_debug_channel()
@privileged()
async def test_picker(ctx, *, movie_query: str = 'sunshine 2024'):
    """
    Test the button flow end-to-end: search, pick a film, write it to the
    database, then read it back and show what the database actually contains.
    Requires you to have a raffle entry (be signed up and rolled).
    """
    await ctx.defer()
    films = await search_films(movie_query, CONFIG.get("TMDB_API_KEY"), limit=5)
    if not films:
        await ctx.send(f"TMDB found nothing for '{movie_query}', try another query.")
        return

    async def pick(interaction, film):
        await db.recomm_movie(ctx.guild.id, ctx.author.id, film.display, str(film.tmdb_id))

        # Read back from the DB — this is the value actually stored, not the
        # value we just tried to write
        entry = await db.get_raffle_entry_by_sender(ctx.guild.id, ctx.author.id)
        if entry is None:
            await interaction.response.edit_message(
                content=(f'You picked "{film.display}", but you have no raffle entry, '
                         f'so nothing was written to the database.'),
                embed=None, view=None)
            return

        saved_recomm = entry.recomm
        await interaction.response.edit_message(
            content=(f'✅ You picked "{film.display}".\n'
                     f'The database now says your recommendation is: **{saved_recomm}**'),
            embed=None, view=None)

    view = FilmPickerView(ctx.author, films, pick)
    view.message = await ctx.send(embed=_picker_embed(films), view=view)


@bot.hybrid_command(name='test-picker-wrong-user', description="Test the film picker wrong-user rejection")
@only_in_debug_channel()
@privileged()
async def test_picker_wrong_user(ctx, *, movie_query: str = 'sunshine 2024'):
    """
    Test the wrong-user rejection: the picker is owned by a random fake user
    ID, so any real click fails the ownership check and you should see the
    ephemeral "not yours" message.
    """
    await ctx.defer()
    films = await search_films(movie_query, CONFIG.get("TMDB_API_KEY"), limit=5)
    if not films:
        await ctx.send(f"TMDB found nothing for '{movie_query}', try another query.")
        return

    fake_owner = discord.Object(id=random.randint(10**17, 10**18))

    async def pick(interaction, film):
        # Unreachable unless the ownership check is broken
        await interaction.response.edit_message(
            content='❌ BUG: the pick went through even though you are not the owner!',
            embed=None, view=None)

    view = FilmPickerView(fake_owner, films, pick)
    view.message = await ctx.send(
        content=f'This picker belongs to fake user ID `{fake_owner.id}` — '
                f'clicking any button should show you an ephemeral rejection.',
        embed=_picker_embed(films), view=view)


@bot.event
async def on_message(message):
    logger.debug(f'on_message: channel={message.channel.id} author={message.author} content="{message.content[:50]}"')
    await bot.process_commands(message)


@bot.event
async def on_command_error(ctx, error):
    if isinstance(error, commands.MissingRequiredArgument):
        await ctx.send("Command is missing a required argument.")
    elif isinstance(error, commands.CheckFailure):
        logger.warning("Check failed.")
        if ctx.interaction is not None:
            await ctx.send("You can't use that command here.", ephemeral=True)
    elif isinstance(error, commands.CommandNotFound):
        return
    elif isinstance(error, commands.CommandInvokeError):
        await ctx.send("Command crashed.")
        raise error
    else:
        raise error


async def main():
    await db.init()
    try:
        await bot.start(CONFIG["BOT"]["bot-token"])
    except (discord.PrivilegedIntentsRequired, discord.LoginFailure) as e:
        # Don't crash-loop: every restart re-attempts a gateway identify, and exceeding Discord's
        # daily identify limit gets the bot token reset. Wait before letting the supervisor restart us.
        logger.error(f'cannot start bot: {e}. Fix the token / intents in the developer portal. Sleeping 15 minutes before exit.')
        await asyncio.sleep(15 * 60)
        raise


if __name__ == '__main__':
    formatter = logging.Formatter('%(asctime)s %(levelname)s %(name)s %(message)s')
    handler = logging.StreamHandler()
    handler.setLevel(logging.DEBUG)
    handler.setFormatter(formatter)

    root = logging.getLogger('raffle_bot')
    root.setLevel(os.environ.get("LOGLEVEL", "INFO"))
    root.addHandler(handler)
    sqla = logging.getLogger('sqlalchemy.engine.Engine')
    sqla.setLevel("WARNING")
    sqla.addHandler(handler)

    asyncio.run(main())

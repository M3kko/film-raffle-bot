"""Film Club nominations: a replacement for the Forms bot.

A mod runs /fc-form, which posts a message with a "Click to Fill out the Form" button. Clicking it
opens a popup where members type a film. The film is looked up on TMDB (with the same picker /f
uses when the title is ambiguous) and posted to the nominations channel or thread, with a duplicate
check against what is already there.

The button stores the destination channel ID in its custom_id, so old form messages keep working
after the bot restarts without any database table.

Nominations are rejected if the film has already won (the FilmClubWinner table, which mods manage
with /fc-winner-add and /fc-winner-remove) or has too many watches on Letterboxd.
"""
import asyncio
import io
import logging
import re
import time
from typing import Union

import discord
from discord import app_commands
from discord.ext import commands

from config import CONFIG
from decorators import privileged
from lb_bot import LB_BASE_URL, get_lb_film, get_lb_film_from_link, get_list_films, search_films
from views import FilmPickerView, picker_embed

logger = logging.getLogger('raffle_bot.filmclub')

BUTTON_PREFIX = 'fc-form:'
BUTTON_LABEL = 'Click to Fill out the Form'
BUTTON_EMOJI = '⚒️'
# How far back to look in the nominations thread when checking for duplicates
HISTORY_LIMIT = 1000

# Nomination rules, set in config.py (CONFIG["FILM_CLUB"])
FC_CONFIG = CONFIG.get('FILM_CLUB', {})
# Letterboxd list the winners table is first filled from (and re-synced from with /fc-winners-import)
WINNERS_LIST_URL = FC_CONFIG.get('winners-list', 'https://letterboxd.com/lbreddit/list/r-letterboxd-film-club/')
# Films watched by this many Letterboxd members or more can't be nominated
MAX_WATCHES = FC_CONFIG.get('max-watches', 1_000_000)
# How long a Letterboxd watch count is reused before looking it up again
LB_CACHE_SECONDS = 6 * 60 * 60


class NominationModal(discord.ui.Modal):
    def __init__(self, cog, form_title, question, target_id):
        # Discord caps modal titles at 45 characters, and input labels at 45 too
        super().__init__(title=form_title[:45] or 'Film Club')
        self.cog = cog
        self.form_title = form_title
        self.target_id = target_id
        self.answer = discord.ui.TextInput(
            label=question[:45] if len(question) <= 45 else 'Your answer',
            placeholder=question[:100] if len(question) > 45 else 'Film title, optionally with the year',
            max_length=200,
        )
        self.add_item(self.answer)

    async def on_submit(self, interaction):
        await self.cog.handle_submission(interaction, self.form_title, self.target_id, self.answer.value)


def _matches_winner(typed, winner_name):
    """Whether a typed title names this winner ("Title (Year)"), with or without the year."""
    typed = typed.strip().lower()
    winner_name = winner_name.strip().lower()
    m = re.fullmatch(r'(.+?)\s*\((\d{4})\)', winner_name)
    if not m:
        return typed == winner_name
    title, year = m.groups()
    return typed in {winner_name, title, f'{title} {year}'}


def _is_lb_link(text):
    return 'letterboxd.com/' in text or 'boxd.it/' in text


class FilmClub(commands.Cog):
    def __init__(self, bot, db):
        self.bot = bot
        self.db = db
        # Letterboxd slug -> "Title (Year)", kept in memory so nominations don't wait on the
        # database. None until loaded.
        self._winners = None
        # TMDB id -> (started_at, task that looks the film up on Letterboxd)
        self._lb_lookups = {}

    async def cog_load(self):
        await self._load_winners()

    @commands.hybrid_command(name='fc-form', description='Post a Film Club nomination form with a button')
    @app_commands.describe(
        channel='Channel or thread the nominations get posted in',
        title='Form title, e.g. "Film Club Nominations"',
        question='The question people answer in the popup',
    )
    @privileged()
    async def fc_form(self, ctx, channel: Union[discord.Thread, discord.TextChannel],
                      title: str = 'Film Club Nominations',
                      question: str = 'Which film do you nominate?'):
        """Post a nomination form. Answers are posted to the given channel or thread."""
        embed = discord.Embed(title=title, description=question, color=discord.Color.blurple())
        embed.set_footer(text=f'Nominations are posted in #{channel.name}')
        view = discord.ui.View(timeout=None)
        view.add_item(discord.ui.Button(
            label=BUTTON_LABEL, emoji=BUTTON_EMOJI,
            style=discord.ButtonStyle.primary, custom_id=f'{BUTTON_PREFIX}{channel.id}'))
        # Post with channel.send rather than ctx.send so the form is a normal message, not a reply
        # to the slash command
        await ctx.channel.send(embed=embed, view=view)
        if ctx.interaction is not None:
            await ctx.send(f'Form posted. Nominations will go to {channel.mention}.', ephemeral=True)

    @commands.Cog.listener()
    async def on_interaction(self, interaction: discord.Interaction):
        if interaction.type != discord.InteractionType.component:
            return
        custom_id = (interaction.data or {}).get('custom_id', '')
        if not custom_id.startswith(BUTTON_PREFIX):
            return
        target_id = custom_id[len(BUTTON_PREFIX):]
        if not target_id.isdigit():
            return

        # The form text lives on the message itself, so nothing needs storing
        embeds = interaction.message.embeds if interaction.message else []
        form_title = (embeds[0].title if embeds else None) or 'Film Club'
        question = (embeds[0].description if embeds else None) or 'Which film do you nominate?'
        await interaction.response.send_modal(NominationModal(self, form_title, question, int(target_id)))

    async def handle_submission(self, interaction, form_title, target_id, answer):
        answer = answer.strip()
        await interaction.response.defer(ephemeral=True, thinking=True)

        target = await self._get_channel(target_id)
        if target is None:
            await interaction.followup.send(
                "I can't find the nominations channel for this form anymore. Let a mod know.", ephemeral=True)
            return

        tmdb_api_key = CONFIG.get('TMDB_API_KEY')
        films = []
        if tmdb_api_key:
            try:
                films = await search_films(answer, tmdb_api_key, limit=5)
            except Exception:
                logger.exception(f"film club: error searching for '{answer}'")

        # Start the Letterboxd lookups now, so they're usually done by the time someone picks
        for film in films:
            self._lookup_lb(film.tmdb_id)

        # Nothing found on TMDB (or no key configured): post what they typed and let the mods judge
        if not films:
            msg = await self.post_nomination(target, interaction.user, form_title, answer, None)
            await interaction.followup.send(msg, ephemeral=True)
            return

        if len(films) == 1:
            msg = await self.post_nomination(target, interaction.user, form_title, films[0].display, films[0])
            await interaction.followup.send(msg, ephemeral=True)
            return

        async def pick(button_interaction, film):
            await button_interaction.response.edit_message(content='Posting…', embed=None, view=None)
            msg = await self.post_nomination(target, interaction.user, form_title, film.display, film)
            await button_interaction.edit_original_response(content=msg)

        view = FilmPickerView(
            interaction.user, films, pick, timeout=120,
            timeout_text='Selection timed out. Click the form button again to nominate.',
            cancel_text='Cancelled. Nothing was nominated.')

        # In case the film they mean isn't in the results (obscure films, shorts, etc.)
        as_typed = discord.ui.Button(label='None of these, post as typed', style=discord.ButtonStyle.secondary)

        async def post_as_typed(button_interaction):
            view.stop()
            await button_interaction.response.edit_message(content='Posting…', embed=None, view=None)
            msg = await self.post_nomination(target, interaction.user, form_title, answer, None)
            await button_interaction.edit_original_response(content=msg)

        as_typed.callback = post_as_typed
        view.add_item(as_typed)
        view.message = await interaction.followup.send(
            embed=picker_embed(films), view=view, ephemeral=True, wait=True)

    async def post_nomination(self, target, user, form_title, title, film):
        """Post the nomination to the target channel. Returns a status message for the nominator."""
        started = time.monotonic()
        rejection, warning = await self._check_eligibility(title, film)
        logger.info(f'film club: checked "{title}" in {time.monotonic() - started:.2f}s')
        if rejection is not None:
            logger.info(f'film club: rejected {user.id} nominating "{title}": {rejection}')
            return rejection

        duplicate = await self._find_duplicate(target, title, film)
        if duplicate is not None:
            return f'**{title}** has already been nominated: {duplicate.jump_url}'

        embed = discord.Embed(title=title, color=discord.Color.blurple())
        if film is not None:
            # The URL doubles as the duplicate-check key (one per TMDB film)
            embed.url = film.lb_url
        embed.set_author(name=user.display_name, icon_url=user.display_avatar.url)
        embed.description = f'Nominated by {user.mention}'
        embed.set_footer(text=f'{form_title} · ⚠️ {warning}' if warning else form_title)
        try:
            message = await target.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            logger.exception(f'film club: could not post nomination to {target.id}')
            return "I couldn't post your nomination (I may be missing permissions in that thread). Let a mod know."
        logger.info(f'film club: {user.id} nominated "{title}" in {target.id}')
        return f'Nominated **{title}**! {message.jump_url}'

    async def _check_eligibility(self, title, film):
        """
        Check the nomination rules. Returns (rejection, warning): rejection is a message for the
        nominator if the film isn't allowed; warning is a note for mods when a check couldn't run.
        If Letterboxd can't be reached the nomination goes through with the warning rather than
        being blocked, so a Letterboxd outage doesn't shut nominations down.
        """
        winners = await self._get_winners()
        lb_film = await self._lookup_lb(film.tmdb_id) if film is not None else None

        if lb_film is not None:
            if winners and lb_film.slug in winners:
                return f'**{winners[lb_film.slug]}** has already won Film Club, so it can\'t be nominated again.', None
            if lb_film.watches >= MAX_WATCHES:
                return (f'**{title}** has been watched by {lb_film.watches:,} people on Letterboxd. '
                        f'Nominations have to be under {MAX_WATCHES:,} watches.'), None
        elif winners:
            # Typed in by hand, or Letterboxd lookup failed: match the title against the winners instead
            for name in winners.values():
                if _matches_winner(title, name):
                    return f'**{name}** has already won Film Club, so it can\'t be nominated again.', None

        unchecked = []
        if lb_film is None:
            unchecked.append('watch count')
        if winners is None:
            unchecked.append('winners list')
        if not unchecked:
            return None, None
        return None, f"Couldn't check {' or '.join(unchecked)} on Letterboxd"

    async def _get_winners(self):
        """Past winners as {slug: name}, or None if they couldn't be loaded."""
        if self._winners is None:
            await self._load_winners()
        return self._winners

    async def _load_winners(self):
        try:
            rows = await self.db.get_fc_winners()
            if not rows:
                # First run: fill the table from the Letterboxd list
                films = await get_list_films(WINNERS_LIST_URL)
                added = await self.db.add_fc_winners(films)
                logger.info(f'film club: imported {added} past winners from {WINNERS_LIST_URL}')
                rows = await self.db.get_fc_winners()
            self._winners = {row.slug: row.name for row in rows}
            logger.info(f'film club: loaded {len(self._winners)} past winners')
        except Exception:
            logger.exception('film club: could not load the past winners')

    def _lookup_lb(self, tmdb_id):
        """
        Look the film up on Letterboxd in the background, reusing a recent lookup. Returns a task
        whose result is a LetterboxdFilm, or None if Letterboxd couldn't be read.
        """
        now = time.monotonic()
        for key, (started, task) in list(self._lb_lookups.items()):
            if now - started > LB_CACHE_SECONDS:
                del self._lb_lookups[key]
        cached = self._lb_lookups.get(tmdb_id)
        # Reuse it unless it already finished and failed
        if cached is not None and not (cached[1].done() and (cached[1].cancelled() or cached[1].result() is None)):
            return cached[1]
        task = asyncio.create_task(self._fetch_lb(tmdb_id))
        self._lb_lookups[tmdb_id] = (now, task)
        return task

    async def _fetch_lb(self, tmdb_id):
        try:
            return await get_lb_film(tmdb_id)
        except Exception:
            logger.exception(f'film club: error looking up TMDB film {tmdb_id} on Letterboxd')
            return None

    # Mod commands for the winners list

    @commands.hybrid_command(name='fc-winner-add', description='Add a film to the Film Club winners list')
    @app_commands.describe(film='Start typing a title and pick it, or paste a Letterboxd link')
    @privileged()
    async def winner_add(self, ctx, *, film: str):
        """Add a past winner so it can't be nominated again."""
        await ctx.defer(ephemeral=True)
        winners = await self._get_winners()
        if winners is None:
            await ctx.send("I couldn't load the winners list from the database. Check the logs.", ephemeral=True)
            return

        link = film.strip()
        if not _is_lb_link(link):
            # Typed a title without picking a suggestion: take the best TMDB match
            results = []
            if CONFIG.get('TMDB_API_KEY'):
                results = await search_films(link, CONFIG['TMDB_API_KEY'], limit=1)
            if not results:
                await ctx.send(f"I couldn't find **{link}**. Try picking from the suggestions, "
                               "or paste the film's Letterboxd link.", ephemeral=True)
                return
            link = f'{LB_BASE_URL}/tmdb/{results[0].tmdb_id}/'

        resolved = await get_lb_film_from_link(link)
        if resolved is None:
            await ctx.send(f"I couldn't find that film on Letterboxd ({link}).", ephemeral=True)
            return
        slug, name = resolved
        if slug in winners:
            await ctx.send(f'**{winners[slug]}** is already on the winners list.', ephemeral=True)
            return
        await self.db.add_fc_winners({slug: name}, added_by=str(ctx.author.id))
        winners[slug] = name
        logger.info(f'film club: {ctx.author.id} added winner {slug}')
        await ctx.send(f'Added **{name}** to the winners list. It can no longer be nominated. '
                       f'<{LB_BASE_URL}/film/{slug}/>', ephemeral=True)

    @winner_add.autocomplete('film')
    async def winner_add_autocomplete(self, interaction: discord.Interaction, current: str):
        current = current.strip()
        if len(current) < 2 or _is_lb_link(current) or not CONFIG.get('TMDB_API_KEY'):
            return []
        try:
            # Discord drops autocomplete answers after 3 seconds
            films = await asyncio.wait_for(search_films(current, CONFIG['TMDB_API_KEY'], limit=10), 2.5)
        except Exception:
            return []
        return [app_commands.Choice(name=film.display[:100], value=f'{LB_BASE_URL}/tmdb/{film.tmdb_id}/')
                for film in films]

    @commands.hybrid_command(name='fc-winner-remove', description='Remove a film from the Film Club winners list')
    @app_commands.describe(film='The film to remove')
    @privileged()
    async def winner_remove(self, ctx, *, film: str):
        await ctx.defer(ephemeral=True)
        winners = await self._get_winners() or {}
        film = film.strip()
        slug = film if film in winners else None
        if slug is None:
            # Typed a name or pasted a link instead of picking a suggestion
            m = re.search(r'/film/([^/?#]+)', film)
            if m and m.group(1) in winners:
                slug = m.group(1)
            else:
                slug = next((s for s, name in winners.items() if _matches_winner(film, name)), None)
        if slug is None:
            await ctx.send(f"**{film}** isn't on the winners list.", ephemeral=True)
            return
        name = winners.pop(slug)
        await self.db.remove_fc_winner(slug)
        logger.info(f'film club: {ctx.author.id} removed winner {slug}')
        await ctx.send(f'Removed **{name}** from the winners list. It can be nominated again.', ephemeral=True)

    @winner_remove.autocomplete('film')
    async def winner_remove_autocomplete(self, interaction: discord.Interaction, current: str):
        current = current.strip().lower()
        matches = [(slug, name) for slug, name in (self._winners or {}).items() if current in name.lower()]
        matches.sort(key=lambda item: item[1].lower())
        return [app_commands.Choice(name=name[:100], value=slug) for slug, name in matches[:25]]

    @commands.hybrid_command(name='fc-winners', description='Show the Film Club winners list')
    @privileged()
    async def winners_list(self, ctx):
        winners = await self._get_winners()
        if winners is None:
            await ctx.send("I couldn't load the winners list from the database. Check the logs.", ephemeral=True)
            return
        names = sorted(winners.values(), key=str.lower)
        text = '\n'.join(names)
        await ctx.send(f'{len(names)} past winners (they can\'t be nominated):', ephemeral=True,
                       file=discord.File(io.BytesIO(text.encode()), filename='film-club-winners.txt'))

    @commands.hybrid_command(name='fc-winners-import',
                             description='Add any films on the Letterboxd winners list that are missing here')
    @privileged()
    async def winners_import(self, ctx):
        await ctx.defer(ephemeral=True)
        winners = await self._get_winners()
        if winners is None:
            await ctx.send("I couldn't load the winners list from the database. Check the logs.", ephemeral=True)
            return
        try:
            films = await get_list_films(WINNERS_LIST_URL)
        except Exception:
            logger.exception('film club: could not read the winners list for import')
            await ctx.send(f"I couldn't read the Letterboxd list ({WINNERS_LIST_URL}).", ephemeral=True)
            return
        missing = {slug: name for slug, name in films.items() if slug not in winners}
        if missing:
            await self.db.add_fc_winners(missing)
            winners.update(missing)
        names = ', '.join(sorted(missing.values())) if len(missing) <= 20 else f'{len(missing)} films'
        await ctx.send(f'Added {len(missing)} new winner(s) from <{WINNERS_LIST_URL}>'
                       + (f': {names}' if missing else '. Everything was already here.'), ephemeral=True)

    async def _find_duplicate(self, target, title, film):
        """Return an earlier nomination message for the same film, or None."""
        lb_url = film.lb_url if film is not None else None
        try:
            async for message in target.history(limit=HISTORY_LIMIT):
                if message.author.id != self.bot.user.id:
                    continue
                for embed in message.embeds:
                    if lb_url and embed.url == lb_url:
                        return message
                    if (embed.title or '').strip().lower() == title.strip().lower():
                        return message
        except discord.HTTPException:
            # Can't read history; skip the check rather than block the nomination
            logger.warning(f'film club: could not read history of {target.id} for duplicate check')
        return None

    async def _get_channel(self, channel_id):
        channel = self.bot.get_channel(channel_id)
        if channel is not None:
            return channel
        try:
            # Archived threads aren't cached
            return await self.bot.fetch_channel(channel_id)
        except discord.HTTPException:
            return None

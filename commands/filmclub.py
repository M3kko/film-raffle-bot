"""Film Club nominations: a replacement for the Forms bot.

A mod runs /fc-form, which posts a message with a "Click to Fill out the Form" button. Clicking it
opens a popup where members type a film. The film is looked up on TMDB (with the same picker /f
uses when the title is ambiguous) and posted to the nominations channel or thread, with a duplicate
check against what is already there.

The button stores the destination channel ID in its custom_id, so old form messages keep working
after the bot restarts without any database table.
"""
import asyncio
import logging
import re
import time
from typing import Union

import discord
from discord import app_commands
from discord.ext import commands

from config import CONFIG
from decorators import privileged
from lb_bot import get_lb_film, get_list_films, search_films
from views import FilmPickerView, picker_embed

logger = logging.getLogger('raffle_bot.filmclub')

BUTTON_PREFIX = 'fc-form:'
BUTTON_LABEL = 'Click to Fill out the Form'
BUTTON_EMOJI = '⚒️'
# How far back to look in the nominations thread when checking for duplicates
HISTORY_LIMIT = 1000

# Nomination rules, set in config.py (CONFIG["FILM_CLUB"])
FC_CONFIG = CONFIG.get('FILM_CLUB', {})
# Past Film Club winners can't be nominated again
WINNERS_LIST_URL = FC_CONFIG.get('winners-list', 'https://letterboxd.com/lbreddit/list/r-letterboxd-film-club/')
# Films watched by this many Letterboxd members or more can't be nominated
MAX_WATCHES = FC_CONFIG.get('max-watches', 1_000_000)
# How often to re-read the winners list
WINNERS_REFRESH_SECONDS = 60 * 60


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


class FilmClub(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self._winners = {}  # Letterboxd slug -> "Title (Year)"
        self._winners_fetched_at = None
        self._winners_lock = asyncio.Lock()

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
        rejection, warning = await self._check_eligibility(title, film)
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
        lb_film = None
        if film is not None:
            try:
                lb_film = await get_lb_film(film.tmdb_id)
            except Exception:
                logger.exception(f'film club: error looking up TMDB film {film.tmdb_id} on Letterboxd')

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
        """The winners list as {slug: name}, re-read hourly. None if it has never loaded."""
        async with self._winners_lock:
            stale = (self._winners_fetched_at is None
                     or time.monotonic() - self._winners_fetched_at > WINNERS_REFRESH_SECONDS)
            if stale:
                try:
                    winners = await get_list_films(WINNERS_LIST_URL)
                    if winners:
                        self._winners = winners
                        self._winners_fetched_at = time.monotonic()
                        logger.info(f'film club: loaded {len(winners)} past winners')
                    else:
                        logger.warning('film club: winners list came back empty, keeping the old copy')
                except Exception:
                    logger.exception('film club: could not read the winners list, keeping the old copy')
            return self._winners if self._winners_fetched_at is not None else None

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

from typing import Optional

from discord import app_commands
from discord.ext import commands
import discord

from decorators import privileged, only_in_debug_channel


class Usercontrol(commands.Cog):
    def __init__(self, db):
        self.db = db

    @commands.hybrid_command(name='fr-ban', description='Ban a user from participating in the raffle')
    @privileged()
    @only_in_debug_channel()
    async def ban(self, ctx, member: discord.Member, *, reason: Optional[str] = None):
        """
        Ban a user from participating in the raffle. They can still shout in the server. !fr-ban @user
        """
        naughty = await self.db.get_user_naughty(ctx.guild.id, member.id)
        if naughty:
            await self.db.update_naughty_user(ctx.guild.id, member.id, reason)
            await ctx.send("Naughty user reason updated.")
            return
        await self.db.add_user_to_naughty_list(ctx.guild.id, member.id, reason)
        await ctx.send(f"Ho Ho Ho. You've been too naughty. {member.mention} banned from participating in raffle.")


    @commands.hybrid_command(name='fr-unban', description='Unban a user (works even if they left the server)')
    @app_commands.describe(user='User on the naughty list, or their mention/ID')
    @privileged()
    @only_in_debug_channel()
    async def unban(self, ctx, *, user: str):
        """
        Unban a user. Good job on being nice. Accepts a mention or user ID, so users who left can be removed too.
        """
        user_id = user.strip().removeprefix('<@').removeprefix('!').removesuffix('>')
        if not user_id.isdigit():
            await ctx.send("Couldn't find that user. Pick them from the list or pass their user ID.")
            return
        naughty = await self.db.get_user_naughty(ctx.guild.id, user_id)
        if not naughty:
            await ctx.send("User not on naughty list.")
            return
        await self.db.remove_user_from_naughty_list(ctx.guild.id, user_id)
        await ctx.send(f"Good job getting off the naughty list. <@{user_id}> unbanned.")

    @unban.autocomplete('user')
    async def unban_autocomplete(self, interaction: discord.Interaction, current: str):
        naughty_list = await self.db.get_naughtly_list(interaction.guild_id)
        choices = []
        for entry in naughty_list:
            name = await self._display_name(interaction.client, entry.user_id)
            if current.lower() in name.lower() or current in entry.user_id:
                choices.append(app_commands.Choice(name=f'{name} ({entry.user_id})'[:100], value=entry.user_id))
        return choices[:25]

    async def _display_name(self, client, user_id):
        user = client.get_user(int(user_id))
        if user is None:
            try:
                user = await client.fetch_user(int(user_id))
            except discord.HTTPException:
                return 'Unknown user'
        return user.name

    @commands.hybrid_command(name='fr-naughty-list', description='List banned users')
    @privileged()
    @only_in_debug_channel()
    async def naughty_list(self, ctx):
        """
        List the banned users.
        """
        naughty_list = await self.db.get_naughtly_list(ctx.guild.id)
        message = '**__Naughty list__**\n'
        for user in naughty_list:
            message += f'<@{user.user_id}>'
            if user.reason:
                message += ": " + user.reason
            message += '\n'
        await ctx.send(message)

import re

from typing import Optional

from discord.ext import commands
import discord


class Userdata(commands.Cog):
    def __init__(self, db):
        self.db = db

    @commands.hybrid_command(description='Link your Letterboxd username (required to join the raffle)')
    async def setlb(self, ctx, lb_username: str):
        """
        Use !setlb followed by your Letterboxd username to link your Letterboxd profile. This is mandatory.
        """
        if self.is_valid_username(lb_username):
            user = await self.db.get_user(ctx.author.id)
            if user is None:
                await self.db.add_user(ctx.author.id, lb_username, None)
                await ctx.send("Username set successfully")
            else:
                await self.db.update_user(ctx.author.id, lb_username=lb_username)
                await ctx.send("Username updated successfully")
        else:
            await ctx.send("Invalid username. You have to provide your LB username, not display name. If you think I'm wrong , contact the mods. _blows raspberry_")


    @commands.hybrid_command(description='Set preferences for your recommender (streaming services, length, genres, etc.)')
    async def setnotes(self, ctx, *, note: str):
        """
        Use !setnotes followed by any preferences you may have (streaming services, preferred length, genre/mood, etc.) This is optional.
        """
        if len(note) > 1200:
            await ctx.send("You don't have to write them a novel. Try again with fewer words (<1200 characters).")
            return
        user = await self.db.get_user(ctx.author.id)
        if user is None:
            await self.db.add_user(ctx.author.id, None, note)
            await ctx.send("Note set successfully")
        else:
            await self.db.update_user(ctx.author.id, note=note)
            await ctx.send("Note updated successfully")


    @commands.hybrid_command(description="Show linked Letterboxd username and notes (yours, or another user's)")
    async def showinfo(self, ctx, member: Optional[discord.Member] = None):
        """
        Shows the current lb username and notes. Pass a user mention to see
        someone else's info (e.g. !showinfo @someone).
        """
        target = member or ctx.author
        user = await self.db.get_user(target.id)
        message = ''
        if user:
            if user.lb_username:
                message += f'**Letterboxd username:** {user.lb_username}\n'
            if user.note:
                message += f'**Note**: {user.note}'
        if message:
            if member is not None:
                message = f'**Info for {target.display_name}:**\n' + message
            await ctx.send(message)
        else:
            if member is not None:
                await ctx.send(f'No info set for {target.display_name}.')
            else:
                await ctx.send('No info set.')

    def is_valid_username(self, username):
        # The member’s Letterboxd username. Usernames must be between 2 and 15 characters long
        # and may only contain upper or lowercase letters, numbers or the underscore (_) character.
        username_len = len(username)
        if 2 <= username_len <= 15 and re.match("^[a-zA-Z0-9_]+$", username):
            return True
        return False

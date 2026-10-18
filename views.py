import discord


class FilmPickerView(discord.ui.View):
    """Buttons letting the invoking user pick which search result they meant."""

    def __init__(self, author, films, on_pick, timeout=60,
                 timeout_text='Selection timed out — run `/f` again to submit your recommendation.',
                 cancel_text='Cancelled — no recommendation saved.'):
        super().__init__(timeout=timeout)
        self.timeout_text = timeout_text
        self.cancel_text = cancel_text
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
            content=self.cancel_text, embed=None, view=None)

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
                    content=self.timeout_text,
                    embed=None, view=None)
            except discord.HTTPException:
                pass


def picker_embed(films):
    return discord.Embed(
        title='Which film do you mean?',
        description='\n'.join(
            f'**{i + 1}.** [{film.display}]({film.lb_url})' for i, film in enumerate(films)),
    )

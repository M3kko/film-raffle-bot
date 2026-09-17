import functools

from discord.ext import commands

from config import CONFIG


def privileged():
    async def predicate(ctx):
        if ctx.guild == None:
            return False

        # Check the invoking member's own roles; role.members is empty without the Server Members intent.
        privileged_roles = set(CONFIG["GUILD"]["privileged-roles"])
        author_roles = getattr(ctx.author, 'roles', [])
        return any(role.id in privileged_roles for role in author_roles)
    return commands.check(predicate)


def only_in_raffle_channel():
    async def predicate(ctx):
        return ctx.channel.id == CONFIG["GUILD"]["film-raffle-channel-id"] or ctx.channel.id == CONFIG["GUILD"].get("debug-channel-id")
    return commands.check(predicate)

def only_in_debug_channel():
    async def predicate(ctx):
        return ctx.channel.id == CONFIG["GUILD"].get("debug-channel-id") or ctx.channel.id == CONFIG["GUILD"]["film-raffle-channel-id"]
    return commands.check(predicate)

def typing_indicator():
    def wrapper(func):
        @functools.wraps(func)
        async def wrapped(ctx, *args, **kwargs):
            async with ctx.typing():
                return await func(ctx, *args, **kwargs)
        return wrapped
    return wrapper

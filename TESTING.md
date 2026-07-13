# Testing the film picker (`!f` and friends)

How to verify the film search, the embed + button picker, and the database
write, directly in Discord against the deployed bot.

## Prerequisites

- You have one of the **privileged roles** (the test commands are mod-only).
- Run the test commands in the **debug channel** or the raffle channel.
- For the database-write test you need a **raffle entry** — i.e. you signed
  up and a raffle has been rolled with you in it. Without one, the test
  command will tell you nothing was written (that's expected, not a bug).

> ⚠️ `!test-picker` writes to your real raffle entry. Don't run it mid-raffle
> if you've already submitted a recommendation you care about — it will be
> overwritten.

## 1. Happy path + database round-trip

```
!test-picker sunshine 2024
```

Expected: an embed titled **"Which film do you mean?"** listing up to 5 films
(each linked to its TMDB page) with numbered buttons and a Cancel button.
Click a number. The message edits itself into:

> ✅ You picked "Sunshine (2025)".
> The database now says your recommendation is: **Sunshine (2025)**

The bolded title is **read back from Postgres after the write** — it proves
the row was actually updated, not just echoed. If you have no raffle entry,
the message says so and nothing is written.

## 2. Cancel

```
!test-picker vertigo
```

Click **Cancel** → the message edits to *"Cancelled — no recommendation
saved."* No database write, no role change.

## 3. Timeout

```
!test-picker halloween
```

Don't click anything for **60 seconds** → the message edits to *"Selection
timed out — run `!f` again to submit your recommendation."* and the buttons
disappear. No database write.

## 4. Wrong-user rejection

```
!test-picker-wrong-user sunshine 2024
```

This picker is owned by a random fake user ID (shown in the message), so
**any** click by a real person should fail. Click a button → you get an
ephemeral *"These aren't your search results to pick from."* that only you
can see, and the picker stays active. If a pick ever goes through, the
message replaces itself with a ❌ BUG warning — that means the ownership
check is broken.

You can also test this on a real picker: run `!test-picker` and have someone
else click — they should get the same rejection.

## 5. Search quality spot-checks

The search understands a trailing year in any of these forms and uses it as
a ranking hint (with ±1 year tolerance, since TMDB and Letterboxd sometimes
disagree on release year):

| Query | Expected top result |
|---|---|
| `!test-picker sunshine 2024` | Sunshine (2025) — TMDB dates it 2025; same film Letterboxd calls 2024. Eternal Sunshine should NOT be near the top |
| `!test-picker sunshine (2024)` | Same as above |
| `!test-picker vertigo 58` | Vertigo (1958) |
| `!test-picker blade runner 2049` | Blade Runner 2049 (2017) — number is part of the title, not a year |
| `!test-picker apollo 13` | Apollo 13 (1995) — exact title beats the bogus "2013" year guess |
| `!test-picker the raid` | The Raid (2011/2012), not the obscure short of the same name |

## 6. The real command

```
!f sunshine 2024
```

Raffle channel only; requires a rolled raffle and you being in it. Same
picker, but a pick also **removes your raffle role** and edits the message
into the announcement: `@you recommended @partner "Sunshine (2025)"`.

Known quirk: because the announcement arrives via an edit, your partner does
**not** get a ping notification for it.

- Exactly one search result → no picker, it's accepted immediately.
- Zero results → "I do not know about '…'" message; nothing written.
- Not in the raffle → "Who are you…" message.

## Checking the deployed bot

```
flyctl status -a m3kko-film-raffle-bot        # machine should be "started"
flyctl logs -a m3kko-film-raffle-bot          # live logs (TMDB errors show here)
```

If the bot crash-loops with `ConnectionResetError` from asyncpg at startup:
the Fly Postgres (`m3kko-film-raffle-db`) doesn't speak TLS on its internal
`.flycast` address, so the `DATABASE_URL` secret **must** end with
`?ssl=disable`. After ~10 failed restarts Fly gives up — fix the secret, then
`flyctl machine start <machine-id> -a m3kko-film-raffle-bot`.

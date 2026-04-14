 The Raffle Flow

  1. !fr-start — An admin runs this in the raffle channel. The bot:
    - Clears the raffle role from all members
    - Unpins old bot messages
    - Posts a signup message with a 🎟️  reaction
    - Saves the message ID to the database
  2. Users react with 🎟️  — The bot:
    - Checks if they have a Letterboxd username set (if not, DMs them setup instructions)
    - Checks if they're on the naughty list
    - If OK, assigns them the raffle role
  3. !fr-roll — An admin runs this to pair everyone up. The bot:
    - Gets all members with the raffle role
    - Creates a random ring (A→B, B→C, C→A) so everyone gives and receives one recommendation
    - Saves all pairings to the Raffle table
    - Posts the pairings in the channel and DMs each person their partner's info
  4. !f <movie> — Each participant recommends a film. The bot:
    - Looks up the movie via TMDB API
    - Saves the recommendation to their Raffle entry
    - Removes their raffle role (so !warn-mia only pings people who haven't submitted)
    - Announces the recommendation in the channel
  5. !fr-reroll — If someone goes MIA, this re-pairs the remaining people
  6. !dump-recs — Exports all recommendations as CSV

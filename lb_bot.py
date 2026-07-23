import asyncio
import logging
import re
from re import fullmatch
from dataclasses import dataclass
from datetime import datetime

import aiohttp

from urllib.parse import urljoin, quote_plus

logger = logging.getLogger('raffle_bot.lb_bot')

LB_BASE_URL = 'https://letterboxd.com'

TMDB_SEARCH_URL = 'https://api.themoviedb.org/3/search/movie'


def prettyprint_movie(title, year):
    if year:
        return f'{title} ({year})'
    return title


@dataclass
class FilmSearchResult:
    tmdb_id: int
    title: str = None
    year: int = None

    @property
    def lb_url(self):
        # Letterboxd redirects /tmdb/<id> (and /imdb/<id>) to the film's page
        return f'{LB_BASE_URL}/tmdb/{self.tmdb_id}'

    @property
    def display(self):
        return prettyprint_movie(self.title, self.year)


def _parse_year_hint(query):
    """
    Split a trailing year off the query: "sunshine 2024", "sunshine (2024)"
    and "vertigo 58" -> ("sunshine", 2024) / ("vertigo", 1958). Returns
    (query, None) if there's no trailing year or the query is nothing but a
    year (e.g. the film "2012"). A two-digit year can also be part of a title
    (Apollo 13) — search_films always queries the full raw string too, so
    those still match.
    """
    query = query.strip()
    m = re.fullmatch(r'(.+?)\s+\(?((?:18|19|20)\d{2})\)?', query)
    if m:
        return m.group(1), int(m.group(2))
    m = re.fullmatch(r'(.+?)\s+\(?(\d{2})\)?', query)
    if m:
        yy = int(m.group(2))
        century = 2000 if yy <= datetime.now().year % 100 + 1 else 1900
        return m.group(1), century + yy
    return query, None


async def _tmdb_search(session, tmdb_api_key, search_query, primary_release_year=None):
    params = {'api_key': tmdb_api_key, 'query': search_query}
    if primary_release_year:
        params['primary_release_year'] = primary_release_year
    async with session.get(TMDB_SEARCH_URL, params=params) as resp:
        if resp.status >= 400:
            logger.error(f"TMDB returned {resp.status} for query '{search_query}'")
            return []
        data = await resp.json()
    return data.get('results', [])


async def search_films(query, tmdb_api_key, limit=5):
    """
    Search TMDB for films matching the query, best matches first.

    A trailing year ("sunshine 2024" / "sunshine (2024)") is used as a hint:
    we search the bare title, the title restricted to that release year, and
    the full raw query, then merge. Ranking favours exact-title matches and
    films released at/near the hinted year, then vote count and popularity —
    so well-known films beat obscure shorts, but a year hint beats fame
    (no more Eternal Sunshine when someone asks for Sunshine (2024)).
    Returns a list of FilmSearchResult (empty if nothing found or on HTTP error).
    """
    query = query.replace('.', ' ').strip()
    if not query:
        return []
    title, year_hint = _parse_year_hint(query)

    async with aiohttp.ClientSession() as session:
        searches = [_tmdb_search(session, tmdb_api_key, title)]
        if year_hint:
            searches.append(_tmdb_search(session, tmdb_api_key, title,
                                         primary_release_year=year_hint))
            # The year may be part of the title itself (Blade Runner 2049)
            searches.append(_tmdb_search(session, tmdb_api_key, query))
        result_sets = await asyncio.gather(*searches)

    seen = set()
    results = []
    for result_set in result_sets:
        for film in result_set:
            if film.get('id') not in seen:
                seen.add(film.get('id'))
                results.append(film)
    if not results:
        logger.info(f"TMDB: no results for '{query}'")
        return []

    exact_titles = {title.lower(), query.lower()}

    def film_year(film):
        release_date = film.get('release_date') or ''
        return int(release_date[:4]) if release_date[:4].isdigit() else None

    def rank_key(film):
        titles = {(film.get('title') or '').lower(),
                  (film.get('original_title') or '').lower()}
        exact = bool(titles & exact_titles)
        year_score = 0
        y = film_year(film)
        if year_hint and y:
            if y == year_hint:
                year_score = 2
            elif abs(y - year_hint) <= 1:
                # Letterboxd and TMDB often disagree by a year on festival
                # releases, so near misses still count
                year_score = 1
        return (
            (2 if exact else 0) + year_score,
            film.get('vote_count') or 0,
            film.get('popularity') or 0,
        )

    results.sort(key=rank_key, reverse=True)

    return [FilmSearchResult(tmdb_id=film.get('id'),
                             title=film.get('title', ''),
                             year=film_year(film))
            for film in results[:limit]]


async def get_movie_title(query, tmdb_api_key=None):
    """
    Legacy TMDB title lookup, kept as a backup in case Letterboxd search
    (see search_films) breaks. Uses TMDB API if a key is configured,
    otherwise returns the query as-is (normalised).
    Returns (title_string, letterboxd_url_or_empty).
    """
    year = __check_year(query)
    search_query = query
    if year:
        # Strip the year from the query for the title search
        search_query = ' '.join(query.split()[:-1])

    if not tmdb_api_key:
        # No API key — just clean up and return the query as the title
        title = query.replace('.', ' ').strip()
        logger.info(f"No TMDB key, returning raw query as title: '{title}'")
        return title, ''

    params = {
        'api_key': tmdb_api_key,
        'query': search_query.replace('.', ' ').strip(),
    }
    if year:
        params['year'] = year

    async with aiohttp.ClientSession() as session:
        async with session.get(TMDB_SEARCH_URL, params=params) as resp:
            if resp.status >= 400:
                logger.error(f"TMDB returned {resp.status} for query '{query}'")
                return '', ''
            data = await resp.json()
            results = data.get('results', [])
            if not results:
                logger.info(f"TMDB: no results for '{query}'")
                return '', ''

            # Prefer well-known films over obscure shorts with the same title.
            # TMDB's default order can surface low-vote shorts ahead of the
            # famous film (e.g. "The Raid" 2012 short vs. "The Raid" 2011).
            # Rank exact-title matches first, then by vote_count, then popularity.
            normalized_search = search_query.replace('.', ' ').strip().lower()

            def rank_key(film):
                film_title = (film.get('title') or '').lower()
                original_title = (film.get('original_title') or '').lower()
                exact = film_title == normalized_search or original_title == normalized_search
                return (
                    1 if exact else 0,
                    film.get('vote_count') or 0,
                    film.get('popularity') or 0,
                )

            film = max(results, key=rank_key)
            title = film.get('title', '')
            release_date = film.get('release_date', '')
            film_year = release_date[:4] if release_date else ''
            logger.info(f"TMDB: found '{title}' ({film_year}) for query '{query}'")
            return prettyprint_movie(title, film_year), ''


@dataclass
class FilmReview:
    user: str
    url: str
    rating: int


async def get_user_review(session, user, film_id):
    user = user.strip()
    url = f'{LB_BASE_URL}/{user}{film_id}'
    logger.info(f'fetching url {url}')
    async with session.get(url) as resp:
        logger.info(f'got status {resp.status}')
        if resp.status >= 400:
            return None
        return FilmReview(user, url, None)
    return None


async def try_get_user_review(session, user, film_name):
    print(f'getting {film_name}')
    title, url = await get_movie_title(film_name)
    if url:
        return await get_user_review(session, user, url)


def __check_year(keywords):
    """
    Taken from https://github.com/velzerat/lb-bot

    MIT License

    Copyright (c) 2018 Thomas Philippe

    Permission is hereby granted, free of charge, to any person obtaining a copy
    of this software and associated documentation files (the "Software"), to deal
    in the Software without restriction, including without limitation the rights
    to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
    copies of the Software, and to permit persons to whom the Software is
    furnished to do so, subject to the following conditions:

    The above copyright notice and this permission notice shall be included in all
    copies or substantial portions of the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
    IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
    FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
    AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
    LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
    OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
    SOFTWARE.
    """
    last_word = keywords.split()[-1]
    if fullmatch(r'\(\d{4}\)', last_word):
        return last_word.replace('(', '').replace(')', '')
    return ''


if __name__ == '__main__':
    async def _test():
        title, url = await get_movie_title('young mr. Lincoln')
        print(title, url)
    asyncio.run(_test())

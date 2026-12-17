import requests
import time
import re
from plexapi.myplex import MyPlexAccount
from difflib import SequenceMatcher
from datetime import datetime
import csv
# --- CONFIGURATION ---
PLEX_URL = 'http://localhost:32400'
PLEX_TOKEN = 'uqfRgKcufVpKBFn-i4Ru'
TRELLO_KEY = 'ce39e4f3700411fde949aac8516093e4'
TRELLO_TOKEN = 'ATTAeaccedf67dd627a0906600d018b046917bf3b4f165933a953fe73b9a269bf339C68B359C'
MOVIE_LIST_ID = '69e7adc5c4b6e6b3863cf383'
YOUTUBE_API_KEY = 'AIzaSyCD8M_P9BxhUoZDjUiqo4JSQ3PA4YoyHVU'
TV_LIST_ID = '6895379b6437c0e35b25375b'
OMDB_API_KEY = 'd7a3c893'
TMDB_API_KEY = '8d8c86607e72e3e99f9c0997523fcde7'
SHOWS = ["688f9738315015fd2c58f589","688f973a300aa3496b3b3b8e","688f973dd36dd6585c3887f6","688f973f802ea2938a7668e1","688f974043a1ae04b5f1674b","688f974259ea60d2e066e898","688f9744dd0976156a2862a","69a092b911a765776d1426e2"]
WAITING_LIST_ID = '689546a22246861810df9cc9'
ARCHIVE_LIST_ID = '68d354e5ee2b474b9856008a'
DOWNLOAD_LIST_ID = "68c1d83dd2b3e3a31316fbfa"

# --- Add persistent Trello session (single connection) ---
TRELLO_SESSION = requests.Session()
# Put the key/token into default params so we don't reattach them every request manually.
# Individual call-sites may still pass params; requests will merge them.
TRELLO_SESSION.params.update({'key': TRELLO_KEY, 'token': TRELLO_TOKEN})
TRELLO_DEFAULT_TIMEOUT = 10

class TrelloRateLimitError(RuntimeError):
    """Raised when Trello rate limit is reached and retries are exhausted."""
    pass

# --- TRELLO HELPERS (alphabetical) ---
def abort_on_trello_rate_limit(func):
    """
    Decorator to abort the top-level operation when TrelloRateLimitError is raised.
    """
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except TrelloRateLimitError as e:
            print(f"Trello rate limit reached: {e}. Aborting operation.")
            return None
    return wrapper

def add_card_to_list(list_id, title, desc=''):
    existing_cards = get_cards_in_list(list_id)
    if any(card['name'].strip().lower() == title.strip().lower() for card in existing_cards):
        return
    url = f"https://api.trello.com/1/cards"
    query = {
        'idList': list_id,
        'name': title,
        'desc': desc
    }
    requests.post(url, params=query)

def add_comment_to_card(card_id, comment):
    url = f"https://api.trello.com/1/cards/{card_id}/actions/comments"
    query = {'text': comment}
    trello_request('post', url, params=query)

def add_episode_label_from_desc(card):
    desc = card.get('desc', '') or ''
    match = re.search(r"Episodes:\s*(\d+)", desc)
    if not match:
        return
    episode_count = int(match.group(1))

    board_id = card['idBoard']
    url = f"https://api.trello.com/1/boards/{board_id}/labels"
    query = {}
    response = trello_request('get', url, params=query)
    if response.text:
        labels = response.json()
        card_label_ids = set(card.get('idLabels', []))

        for label in labels:
            label_name = label['name']
            range_match = re.match(r"(\d+)-(\d+)", label_name)
            if range_match:
                n1 = int(range_match.group(1))
                n2 = int(range_match.group(2))
                if n1 <= episode_count <= n2:
                    if label['id'] not in card_label_ids:
                        add_label_to_card(card['id'], label['id'])
                        print(f"Added episode label '{label_name}' to card '{card['name']}'")
                    break

def add_label_to_card(card_id, label_id):
    url = f"https://api.trello.com/1/cards/{card_id}/idLabels"
    query = {'value': label_id}
    trello_request('post', url, params=query)

def add_rating_label_from_desc(card):
    desc = card.get('desc', '') or ''
    match = re.search(r"IMDb Rating:\s*([0-9]+(?:\.[0-9]+)?)", desc)
    if not match:
        return
    rating = float(match.group(1))

    board_id = card['idBoard']
    url = f"https://api.trello.com/1/boards/{board_id}/labels"
    query = {}
    response = trello_request('get', url, params=query)
    if response.text:
        labels = response.json()
        card_label_ids = set(card.get('idLabels', []))

        for label in labels:
            label_name = label['name']
            range_match = re.match(r".*\(([\d.]+)-([\d.]+)\)", label_name)
            if range_match:
                n1 = float(range_match.group(1))
                n2 = float(range_match.group(2))
                if n1 <= rating < n2:
                    if label['id'] not in card_label_ids:
                        add_label_to_card(card['id'], label['id'])
                        print(f"Added label '{label_name}' to card '{card['name']}'")
                    break

def delete_card(card_id):
    url = f"https://api.trello.com/1/cards/{card_id}"
    query = {}
    trello_request('delete', url, params=query)

def get_cards_in_list(list_id):
    url = f"https://api.trello.com/1/lists/{list_id}/cards"
    query = {}
    try:
        response = trello_request('get', url, params=query)
        if response.text:
            print(f"Fetched cards from list {list_id}")  # Log the API response
        return response.json() if response.text else []
    except Exception as e:
        print(f"Failed to fetch cards from list {list_id}: {e}")
        return []

def get_label_id(board_id, label_name):
    url = f"https://api.trello.com/1/boards/{board_id}/labels"
    query = {}
    response = trello_request('get', url, params=query)
    if response.text:
        labels = response.json()
        for label in labels:
            if label['name'].lower() == label_name.lower():
                return label['id']
        return None

def get_progress_field_id(board_id):
    """
    Return the Progress plugin identifier (not needed for lookups with built-in plugin).
    For compatibility, returns a dummy ID. The actual plugin ID is hardcoded in set_card_progress.
    """
    return 'trello-plugin-progress'

def remove_label_from_card(card_id, label_id):
    url = f"https://api.trello.com/1/cards/{card_id}/idLabels/{label_id}"
    query = {}
    trello_request('delete', url, params=query)

def remove_old_progress_comment(card_id):
    """
    Find and delete any existing progress comment on the card (matching 'Progress: X%').
    """
    url = f"https://api.trello.com/1/cards/{card_id}/actions"
    query = {'filter': 'commentCard'}
    response = trello_request('get', url, params=query)
    if response.text:
        actions = response.json()
        for action in actions:
            text = action.get('data', {}).get('text', '')
            if re.match(r"Progress:\s*\d+(?:\.\d+)?%", text):  # Match 'Progress: X%'
                action_id = action['id']
                delete_url = f"https://api.trello.com/1/actions/{action_id}"
                trello_request('delete', delete_url, params={})
                print(f"Removed old progress comment from card {card_id}")
                break

def set_card_progress(card_id, percent):
    """
    Set progress on a Trello card by adding a comment.
    Removes any old progress comments and adds a fresh one with the new percent.
    """
    try:
        # Remove old progress comment and add a new one
        remove_old_progress_comment(card_id)
        comment_text = f"Progress: {percent}%"
        add_comment_to_card(card_id, comment_text)
        print(f"Set progress on card {card_id} to {percent}% via comment")
    except Exception as e:
        print(f"Failed to set progress on card {card_id}: {e}")

def trello_request(method, url, params=None, json=None, headers=None, max_retries=3, backoff_factor=1.5, timeout=TRELLO_DEFAULT_TIMEOUT):
    """
    Centralized Trello request helper using a persistent session.
    Retries on 429 (honors Retry-After header if present) and on transient 5xx.
    Raises TrelloRateLimitError if rate limit persists after retries.
    Returns requests.Response on success.
    """
    attempt = 0
    while True:
        attempt += 1
        try:
            resp = TRELLO_SESSION.request(method, url, params=params, json=json, headers=headers, timeout=timeout)
        except requests.RequestException as exc:
            if attempt >= max_retries:
                raise
            sleep = backoff_factor ** attempt
            time.sleep(sleep)
            continue

        if resp.status_code == 429:
            retry_after = resp.headers.get('Retry-After')
            if retry_after:
                try:
                    wait = int(retry_after)
                except ValueError:
                    wait = int(backoff_factor ** attempt)
            else:
                wait = int(backoff_factor ** attempt)
            if attempt >= max_retries:
                raise TrelloRateLimitError(f"Trello rate limited (429). Last response headers: {resp.headers}")
            time.sleep(wait)
            continue

        if 500 <= resp.status_code < 600:
            if attempt >= max_retries:
                resp.raise_for_status()
            time.sleep(int(backoff_factor ** attempt))
            continue

        if 400 <= resp.status_code < 500:
            print(f"Trello API error {resp.status_code}: {resp.text[:200]}")
            resp.raise_for_status()

        if not resp.text:
            print(f"Warning: Empty response from {url}")
            return resp

        return resp

def update_card_description(card_id, new_desc):
    url = f"https://api.trello.com/1/cards/{card_id}/desc"
    query = {'value': new_desc}
    trello_request('put', url, params=query)

def update_episode_labels(card):
    desc = card.get('desc', '') or ''
    match = re.search(r"Episodes:\s*(\d+)", desc)
    if not match:
        return
    episode_count = int(match.group(1))

    board_id = card['idBoard']
    url = f"https://api.trello.com/1/boards/{board_id}/labels"
    query = {}
    response = trello_request('get', url, params=query)
    if response.text:
        labels = response.json()
        card_label_ids = set(card.get('idLabels', []))

        label_lt10 = next((l for l in labels if l['name'] == "<10"), None)
        if episode_count < 10 and label_lt10:
            if label_lt10['id'] not in card_label_ids:
                add_label_to_card(card['id'], label_lt10['id'])
                print(f"Added label '<10' to card '{card['name']}'")
        elif label_lt10 and label_lt10['id'] in card_label_ids and episode_count >= 10:
            remove_label_from_card(card['id'], label_lt10['id'])
            print(f"Removed label '<10' from card '{card['name']}'")

        label_gt250 = next((l for l in labels if l['name'] == ">250"), None)
        if episode_count > 250 and label_gt250:
            if label_gt250['id'] not in card_label_ids:
                add_label_to_card(card['id'], label_gt250['id'])
                print(f"Added label '>250' to card '{card['name']}'")
        elif label_gt250 and label_gt250['id'] in card_label_ids and episode_count <= 250:
            remove_label_from_card(card['id'], label_gt250['id'])
            print(f"Removed label '>250' from card '{card['name']}'")

        for label in labels:
            label_name = label['name']
            range_match = re.match(r"(\d+)-(\d+)", label_name)
            if range_match:
                n1 = int(range_match.group(1))
                n2 = int(range_match.group(2))
                if n1 <= episode_count <= n2:
                    if label['id'] not in card_label_ids:
                        add_label_to_card(card['id'], label['id'])
                        print(f"Added episode label '{label_name}' to card '{card['name']}'")
                elif label['id'] in card_label_ids:
                    remove_label_from_card(card['id'], label['id'])
                    print(f"Removed episode label '{label_name}' from card '{card['name']}'")

def update_genre_label(card):
    desc = card.get('desc', '') or ''
    genre_match = re.search(r"Genre:\s*([^\n]+)", desc)
    if not genre_match:
        return
    genres = [g.strip() for g in genre_match.group(1).split(',')]
    genres_lower = [g.lower() for g in genres]

    board_id = card['idBoard']
    url = f"https://api.trello.com/1/boards/{board_id}/labels"
    query = {}
    response = trello_request('get', url, params=query)
    if response.text:
        labels = response.json()
        card_label_ids = set(card.get('idLabels', []))

        genre_label_names = {label['name']: label['id'] for label in labels}
        genre_labels = [
            "Anime", "Comedy", "Docuseries", "Competition", "Romcom", "Sci Fi", "Action", "Serious", "Spooky", "Musical"
        ]

        for label in labels:
            if label['id'] in card_label_ids and label['name'] in genre_labels:
                remove_label_from_card(card['id'], label['id'])

        label_to_add = None
        if "animation" in genres_lower or "anime" in genres_lower:
            label_to_add = "Anime"
        elif "comedy" in genres_lower and "romance" in genres_lower:
            label_to_add = "Romcom"
        elif "horror" in genres_lower or "thriller" in genres_lower:
            label_to_add = "Spooky"
        elif "comedy" in genres_lower and not any(g in genres_lower for g in ["drama", "action", "thriller", "horror", "game-show", "reality-tv"]):
            label_to_add = "Comedy"
        elif "documentary" in genres_lower:
            label_to_add = "Docuseries"
        elif "game-show" in genres_lower or "reality-tv" in genres_lower:
            label_to_add = "Competition"
        elif "action" in genres_lower:
            label_to_add = "Action"
        elif "musical" in genres_lower:
            label_to_add = "Musical"
        elif "fantasy" in genres_lower or "sci-fi" in genres_lower or "science fiction" in genres_lower:
            label_to_add = "Sci Fi"
        else:
            label_to_add = "Serious"

        if label_to_add and label_to_add in genre_label_names:
            add_label_to_card(card['id'], genre_label_names[label_to_add])

def update_rating_labels(card):
    desc = card.get('desc', '') or ''
    match = re.search(r"IMDb Rating:\s*([0-9]+(?:\.[0-9]+)?)", desc)
    if not match:
        return
    rating = float(match.group(1))

    board_id = card['idBoard']
    url = f"https://api.trello.com/1/boards/{board_id}/labels"
    query = {}
    response = trello_request('get', url, params=query)
    if response.text:
        labels = response.json()
        card_label_ids = set(card.get('idLabels', []))

        special_label = next((l for l in labels if l['name'] == "A (9+)"), None)
        if rating >= 9 and special_label:
            if special_label['id'] not in card_label_ids:
                add_label_to_card(card['id'], special_label['id'])
                print(f"Added label 'A (9+)' to card '{card['name']}'")
        elif special_label and special_label['id'] in card_label_ids and rating < 9:
            remove_label_from_card(card['id'], special_label['id'])
            print(f"Removed label 'A (9+)' from card '{card['name']}'")

        for label in labels:
            label_name = label['name']
            range_match = re.match(r".*\(([\d.]+)-([\d.]+)\)", label_name)
            if range_match:
                n1 = float(range_match.group(1))
                n2 = float(range_match.group(2))
                if n1 < rating < n2:
                    if label['id'] not in card_label_ids:
                        add_label_to_card(card['id'], label['id'])
                        print(f"Added label '{label_name}' to card '{card['name']}'")
                elif label['id'] in card_label_ids:
                    remove_label_from_card(card['id'], label['id'])
                    print(f"Removed label '{label_name}' from card '{card['name']}'")

def update_status_label_from_tmdb(card):
    """
    Query TMDb for the show's status and apply the corresponding Trello label:
      - "Returning Series" / "In Production"  -> "season still airing"
      - "Ended" / "Canceled"                  -> "show not airing"
      - everything else                       -> "waiting on new season"
    Removes any existing status labels from the card before adding the new one.
    """
    status = get_show_status_tmdb(card['name'])
    if not status:
        print(f"No TMDb status found for '{card['name']}'")
        return

    status_lower = status.lower()
    if status_lower in ("returning series", "in production"):
        label_to_add = "season still airing"
    elif status_lower in ("ended", "canceled"):
        label_to_add = "show not airing"
    else:
        label_to_add = "waiting on new season"

    board_id = card['idBoard']
    url = f"https://api.trello.com/1/boards/{board_id}/labels"
    query = {'key': TRELLO_KEY, 'token': TRELLO_TOKEN}
    response = requests.get(url, params=query)
    if response.status_code != 200:
        print(f"Failed to fetch labels for board {board_id}: {response.status_code}")
        return
    labels = response.json()

    card_label_ids = set(card.get('idLabels', []))
    status_label_names = {"waiting on new season", "show not airing", "season still airing"}

    for label in labels:
        lname = (label.get('name') or "").lower()
        if lname in status_label_names and label['id'] in card_label_ids:
            remove_label_from_card(card['id'], label['id'])
            print(f"Removed status label '{label.get('name')}' from '{card['name']}'")

    label_id = get_label_id(board_id, label_to_add)
    if not label_id:
        print(f"Label '{label_to_add}' not found on board {board_id}.")
        return
    if label_id not in card_label_ids:
        add_label_to_card(card['id'], label_id)
        print(f"Added status label '{label_to_add}' to '{card['name']}'")

# --- PLEX HELPERS (alphabetical) ---
def add_unwatched_to_trello():
    plex = get_cached_plex_connector()
    movies = plex.library.section('Movies').all()
    for movie in progress_iter(movies, desc="Scanning Movies for unwatched"):
        if not movie.isWatched:
            add_card_to_list(MOVIE_LIST_ID, movie.title, desc="Unwatched in Plex")
    shows = plex.library.section('TV Shows').all()
    for show in progress_iter(shows, desc="Scanning TV Shows for unwatched"):
        unwatched_eps = sum(1 for season in show.seasons() for ep in season.episodes() if not ep.isWatched)
        if unwatched_eps > 0:
            add_card_to_list(TV_LIST_ID, show.title, desc="Unwatched in Plex")

def build_plex_connector(max_retries=3, backoff_factor=1.5, timeout=10):
    """
    Connect to Plex server with retry logic for rate limiting and transient errors.
    Raises an exception if connection fails after max_retries attempts.
    """
    account = None
    plex = None
    attempt = 0

    while attempt < max_retries:
        attempt += 1
        try:
            account = MyPlexAccount("builderofthefuture@gmail.com", "2022Rareear97!")
            plex = account.resource("Voyager").connect(timeout=timeout)
            # Verify connection by fetching library sections
            _ = plex.library.sections()
            return plex
        except requests.exceptions.ConnectionError as e:
            # Network/connection error: retry with backoff
            if attempt >= max_retries:
                print(f"Failed to connect to Plex after {max_retries} attempts: {e}")
                raise
            wait = int(backoff_factor ** attempt)
            print(f"Connection error, retrying in {wait}s... (attempt {attempt}/{max_retries})")
            time.sleep(wait)
        except requests.exceptions.Timeout as e:
            # Timeout: retry with backoff
            if attempt >= max_retries:
                print(f"Plex connection timeout after {max_retries} attempts: {e}")
                raise
            wait = int(backoff_factor ** attempt)
            print(f"Timeout, retrying in {wait}s... (attempt {attempt}/{max_retries})")
            time.sleep(wait)
        except Exception as e:
            # Other errors (auth, server errors, etc.)
            if attempt >= max_retries:
                print(f"Failed to connect to Plex: {e}")
                raise
            wait = int(backoff_factor ** attempt)
            print(f"Plex error, retrying in {wait}s... (attempt {attempt}/{max_retries}): {e}")
            time.sleep(wait)

    # Should not reach here, but just in case
    raise RuntimeError("Failed to connect to Plex after all retries")

_plex_cache = None
_plex_cache_time = None
PLEX_CACHE_TTL = 3600

def get_cached_plex_connector():
    """
    Return a cached Plex connection, refreshing only if cache is stale (>1 hour old).
    Avoids repeated auth calls to plex.tv.
    """
    global _plex_cache, _plex_cache_time
    now = time.time()
    if _plex_cache is not None and _plex_cache_time is not None and (now - _plex_cache_time) < PLEX_CACHE_TTL:
        return _plex_cache
    try:
        _plex_cache = build_plex_connector()
        _plex_cache_time = now
        return _plex_cache
    except Exception:
        _plex_cache = None
        _plex_cache_time = None
        return None


def check_plex_title(title, expected_episodes=None, match_type=None):
    """
    Search Plex for a title with improved matching logic.
    match_type: 'movie', 'series', or None (search both).
    Returns dict with 'found', 'type', 'episode_count', and 'matches' keys.
    Uses fuzzy matching as fallback if exact match fails.
    """
    plex = get_cached_plex_connector()
    if not plex:
        return {'found': False}

    try:
        # Try exact match first
        if match_type != 'series':
            movies = plex.library.section('Movies').search(title=title)
            if movies and movies[0].title.lower() == title.lower():
                return {'type': 'movie', 'found': True}

        if match_type != 'movie':
            shows = plex.library.section('TV Shows').search(title=title)
            if shows and shows[0].title.lower() == title.lower():
                show = shows[0]
                episode_count = sum(len(season.episodes()) for season in show.seasons())
                match = (expected_episodes is None) or (episode_count == expected_episodes)
                return {'type': 'series', 'found': True, 'episode_count': episode_count, 'matches': match}

        # Fallback: fuzzy match on first result
        if match_type != 'series':
            movies = plex.library.section('Movies').search(title=title)
            if movies and fuzzy_match(title, movies[0].title):
                return {'type': 'movie', 'found': True}

        if match_type != 'movie':
            shows = plex.library.section('TV Shows').search(title=title)
            if shows and fuzzy_match(title, shows[0].title):
                show = shows[0]
                episode_count = sum(len(season.episodes()) for season in show.seasons())
                match = (expected_episodes is None) or (episode_count == expected_episodes)
                return {'type': 'series', 'found': True, 'episode_count': episode_count, 'matches': match}

    except Exception as e:
        print(f"check_plex_title error: {e}")

    return {'found': False}
def fuzzy_match(title1, title2, threshold=0.7):
    """
    Simple fuzzy string matching using difflib.
    Returns True if similarity >= threshold.
    """
    ratio = SequenceMatcher(None, title1.lower(), title2.lower()).ratio()
    return ratio >= threshold
def extract_reviews_and_update_plex(card):
    url = f"https://api.trello.com/1/cards/{card['id']}/actions"
    query = {'filter': 'commentCard'}
    response = trello_request('get', url, params=query)
    if response.text:
        actions = response.json()
        m_score = None
        c_score = None
        for action in actions:
            text = action.get('data', {}).get('text', '')
            m_match = re.match(r"M:\s*([0-9]+(?:\.[0-9]+)?)", text)
            c_match = re.match(r"C:\s*([0-9]+(?:\.[0-9]+)?)", text)
            if m_match:
                m_score = float(m_match.group(1))
            if c_match:
                c_score = float(c_match.group(1))
        if m_score is not None and c_score is not None:
            avg = round((m_score + c_score) / 2, 2)
            plex = get_cached_plex_connector()
            item = None
            try:
                movies = plex.library.section('Movies').search(title=card['name'])
                if movies:
                    item = movies[0]
                else:
                    shows = plex.library.section('TV Shows').search(title=card['name'])
                    if shows:
                        item = shows[0]
                if item:
                    item.userRating(plex.myPlexAccount(), avg)
                    print(f"Updated Plex rating for {card['name']} to {avg}")
            except Exception as e:
                print(f"Failed to update Plex rating for {card['name']}: {e}")

def get_episode_count_from_desc(desc):
    match = re.search(r"Episodes:\s*(\d+)", desc)
    if match:
        return int(match.group(1))
    return None

def get_plex_completion_percentage(card):
    desc = card.get('desc', '') or ''
    expected_episodes = get_episode_count_from_desc(desc)
    if not expected_episodes:
        return None
    plex_episodes = get_plex_episode_count(card['name'])
    if expected_episodes == 0:
        return None
    percent = (plex_episodes / expected_episodes) * 100
    return round(percent, 2)

def get_plex_episode_count(title):
    plex = get_cached_plex_connector()
    if not plex:
        return 0
    try:
        shows = plex.library.section('TV Shows').search(title=title)
        if shows:
            show = shows[0]
            return sum(len(season.episodes()) for season in show.seasons())
    except Exception as e:
        print(f"get_plex_episode_count error: {e}")
    return 0

def get_plex_server(timeout=5, raise_on_fail=False):
    """
    Try to connect to Plex and return a PlexServer instance on success.
    Returns None if connection/auth fails (or raises if raise_on_fail is True).
    """
    return get_cached_plex_connector()

def get_total_episodes(show_title):
    """
    Query Plex for the total episode count of a show.
    Returns the count or None if not found.
    """
    plex = get_cached_plex_connector()
    if not plex:
        return None
    try:
        shows = plex.library.section('TV Shows').search(title=show_title)
        if shows:
            show = shows[0]
            return sum(len(season.episodes()) for season in show.seasons())
    except Exception as e:
        print(f"Error fetching episode count for '{show_title}': {e}")
    return None

# --- OMDB / TMDB HELPERS (alphabetical) ---
def fetch_tmdb_top_100_movies():
    url = "https://api.themoviedb.org/3/movie/top_rated"
    params = {
        "api_key": TMDB_API_KEY,
        "language": "en-US",
        "page": 1
    }
    movies = []
    for page in progress_iter(range(1, 6), desc="TMDb top movie pages"):
        params["page"] = page
        response = requests.get(url, params=params)
        data = response.json()
        movies.extend([m["title"] for m in data.get("results", [])])
    return movies[:100]

def fetch_tmdb_top_100_tv():
    url = "https://api.themoviedb.org/3/tv/top_rated"
    params = {
        "api_key": TMDB_API_KEY,
        "language": "en-US",
        "page": 1
    }
    shows = []
    for page in progress_iter(range(1, 6), desc="TMDb top TV pages"):
        params["page"] = page
        response = requests.get(url, params=params)
        data = response.json()
        shows.extend([s["name"] for s in data.get("results", [])])
    return shows[:100]

def find_movie_title_tmdb(query):
    url = "https://api.themoviedb.org/3/search/movie"
    params = {
        'api_key': TMDB_API_KEY,
        'query': query,
        'include_adult': False,
        'language': 'en-US',
        'page': 1
    }
    response = requests.get(url, params=params)
    if response.status_code != 200:
        print(f"TMDb API error: {response.status_code}")
        return None
    try:
        data = response.json()
    except Exception as e:
        print(f"Error decoding TMDb response: {e}")
        return None
    results = data.get('results', [])
    if not results:
        return None
    movie = results[0]
    title = movie.get('title')
    rating = movie.get('vote_average')
    genreids = movie.get('genre_ids')
    gmapping = get_tmdb_genre_mapping()
    genres = [gmapping.get(gid) for gid in genreids if gmapping.get(gid)]
    year = movie.get('release_date', '')[:4] if movie.get('release_date') else ''
    return {
        'episodes': "CANT",
        'imdb_rating': rating,
        'genre': genres
    }

def get_imdb_info(title):
    url = f"http://www.omdbapi.com/"
    params = {'t': title, 'apikey': OMDB_API_KEY}
    response = requests.get(url, params=params)
    data = response.json()
    if data.get('Error') == 'Request limit reached!':
        raise RuntimeError("OMDb API limit reached")
    if data is None or data.get('imdbRating') == 'N/A' or data.get('Error') == "Movie not found!" or data.get('imdbRating') is None:
        tmdb_title = find_movie_title_tmdb(title)
        if tmdb_title is not None:
            return tmdb_title
    if data.get('Runtime') is not None:
        epLen = data.get('Runtime').split(" ")[0]
        try:
            epLen2 = int(epLen)
        except ValueError:
            epLen2 = "".join(filter(str.isdigit, epLen))
            if epLen2 == "":
                epLen2 = 0
        return {
            'episodes': data.get('totalSeasons') if data.get('Type') == 'series' else None,
            'episode_runtime': data.get('Runtime') if data.get('Type') == 'series' else None,
            'total_runtime': int(data.get('totalSeasons'))*int(epLen2) if data.get('Type') == 'series' else data.get('Runtime'),
            'imdb_rating': data.get('imdbRating'),
            'genre': data.get('Genre')
        }
    else:
        return {
            'episodes': data.get('totalSeasons') if data.get('Type') == 'series' else None,
            'imdb_rating': data.get('imdbRating'),
            'genre': data.get('Genre')
        }

def get_show_status_tmdb(show_name):
    search_url = "https://api.themoviedb.org/3/search/tv"
    search_params = {
        "api_key": TMDB_API_KEY,
        "query": show_name,
        "language": "en-US",
        "page": 1
    }
    search_resp = requests.get(search_url, params=search_params)
    results = search_resp.json().get("results", [])
    if not results:
        return None
    show_id = results[0]["id"]

    details_url = f"https://api.themoviedb.org/3/tv/{show_id}"
    details_params = {"api_key": TMDB_API_KEY, "language": "en-US"}
    details_resp = requests.get(details_url, params=details_params)
    details = details_resp.json()
    return details.get("status")

def get_tmdb_genre_mapping():
    url = "https://api.themoviedb.org/3/genre/movie/list"
    params = {'api_key': TMDB_API_KEY, 'language': 'en-US'}
    response = requests.get(url, params=params)
    genres = response.json().get('genres', [])
    return {genre['id']: genre['name'] for genre in genres}

# --- YOUTUBE HELPERS (alphabetical) ---
def search_trailer(movie_title):
    youtube = build('youtube', 'v3', developerKey=YOUTUBE_API_KEY)
    try:
        request = youtube.search().list(
            q=f"{movie_title} official trailer",
            part='snippet',
            maxResults=1,
            type='video'
        )
        response = request.execute()
        if response['items']:
            video_id = response['items'][0]['id']['videoId']
            return f"https://www.youtube.com/watch?v={video_id}", 200
        return None, 200
    except HttpError as e:
        if e.resp.status == 403:
            print("Received 403 Forbidden from YouTube API. Stopping.")
            return None, 403
        return None, e.resp.status

# --- REPORTING / PROCESSING / UTILITIES (alphabetical) ---
def card_has_comments(card_id):
    url = f"https://api.trello.com/1/cards/{card_id}/actions"
    query = {'filter': 'commentCard'}
    response = trello_request('get', url, params=query)
    if response.text:
        actions = response.json()
        return len(actions) > 0

def card_has_trailer(card):
    desc = card.get('desc', '') or ''
    if "youtube.com/watch" in desc or "youtu.be/" in desc:
        return True
    url = f"https://api.trello.com/1/cards/{card['id']}/actions"
    query = {'filter': 'commentCard'}
    response = trello_request('get', url, params=query)
    if response.text:
        actions = response.json()
        for action in actions:
            text = action.get('data', {}).get('text', '')
            if "youtube.com/watch" in text or "youtu.be/" in text:
                return True
    return False


def clean_download_list():
    """
    Scan the download list and remove any items that are already in Plex.
    Prints summary of removed cards and saves the updated list to a file.
    """
    download_cards = get_cards_in_list(DOWNLOAD_LIST_ID)
    removed_count = 0
    remaining_cards = []

    for card in progress_iter(download_cards, desc="Cleaning download list"):
        result = check_plex_title(card['name'])
        if result.get('found'):
            delete_card(card['id'])
            print(f"Removed '{card['name']}' from download list (found in Plex as {result.get('type')})")
            removed_count += 1
        else:
            remaining_cards.append(card['name'])
        time.sleep(0.2)

    # Save the remaining cards to a file
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"remaining_download_list_{timestamp}.txt"
    with open(filename, "w", encoding="utf-8") as file:
        for card_name in remaining_cards:
            file.write(f"{card_name}\n")

    print(f"Download list cleanup complete. Removed {removed_count} cards.")
    print(f"Remaining download list saved to {filename}.")

def clean_description(desc):
    desc = re.sub(r'\n*\n?IMDb Info:.*?(?=\n{2,}|$)', '', desc, flags=re.DOTALL)
    desc = re.sub(r'\nEpisodes:\s*\d+', '', desc)
    desc = re.sub(r'\nIMDb Rating:\s*[^\n]+', '', desc)
    desc = re.sub(r'\nGenre:\s*[^\n]+', '', desc)
    desc = re.sub(r'\n{3,}', '\n\n', desc)
    return desc.strip()

def get_list_name(list_id):
    """
    Fetch and cache the name of a Trello list by ID.
    Returns the list ID as fallback if the API call fails.
    """
    if list_id in _list_name_cache:
        return _list_name_cache[list_id]

    url = f"https://api.trello.com/1/lists/{list_id}"
    try:
        response = trello_request('get', url, params={})
        if response.text:
            data = response.json()
            name = data.get('name', list_id)
            _list_name_cache[list_id] = name
            return name
    except Exception as e:
        print(f"Failed to fetch list name for {list_id}: {e}")

    return list_id

def process_imdb_top_100():
    top_movies = fetch_tmdb_top_100_movies()
    top_series = fetch_tmdb_top_100_tv()
    for title in progress_iter(top_movies, desc="Adding Top 100 Movies to Trello"):
        add_card_to_list(MOVIE_LIST_ID, title, desc="IMDb Top 100 Movie")

    for title in progress_iter(top_series, desc="Adding Top 100 Series to Trello"):
        add_card_to_list(TV_LIST_ID, title, desc="IMDb Top 100 Series (Not fully watched in Plex)")

def progress_iter(iterable, desc="Processing"):
    """
    Enhanced progress iterator using tqdm.
    Ensures tqdm displays proper totals and handles non-sized iterables.
    """
    try:
        from tqdm import tqdm
        if hasattr(iterable, '__len__'):  # Check if iterable has a length
            return tqdm(iterable, desc=desc, total=len(iterable))
        else:
            iterable = list(iterable)  # Materialize non-sized iterables
            return tqdm(iterable, desc=desc, total=len(iterable))
    except ImportError:
        return iterable

def rate_archived_shows():
    """
    Interactive rating system for archived shows.
    Prompts user for M and C scores for up to 10 cards.
    Skips cards that already have ratings. Posts all scores in a single comment per card.
    """
    cards = get_cards_in_list(ARCHIVE_LIST_ID)
    rated_count = 0
    max_ratings = 10

    for card in progress_iter(cards, desc="Rating archived shows"):
        if rated_count >= max_ratings:
            print(f"Reached limit of {max_ratings} ratings. Stopping.")
            break

        # Check if card already has M: and C: ratings
        url = f"https://api.trello.com/1/cards/{card['id']}/actions"
        query = {'filter': 'commentCard'}
        response = trello_request('get', url, params=query)
        has_rating = False
        if response.text:
            actions = response.json()
            for action in actions:
                text = action.get('data', {}).get('text', '')
                if re.search(r"M:\s*[0-9]+(?:\.[0-9]+)?", text) and re.search(r"C:\s*[0-9]+(?:\.[0-9]+)?", text):
                    has_rating = True
                    break

        if has_rating:
            print(f"Card '{card['name']}' already rated. Skipping.")
            continue

        print(f"\n--- Rating: {card['name']} ---")
        try:
            m_score = float(input("Enter M (personal/movie) score (0-10): "))
            if not 0 <= m_score <= 10:
                print("Score must be between 0 and 10. Skipping card.")
                continue
            c_score = float(input("Enter C (critic) score (0-10): "))
            if not 0 <= c_score <= 10:
                print("Score must be between 0 and 10. Skipping card.")
                continue
        except ValueError:
            print("Invalid input. Skipping card.")
            continue

        avg = round((m_score + c_score) / 2, 2)
        comment_text = f"M: {m_score}\nC: {c_score}\nAverage: {avg}"
        add_comment_to_card(card['id'], comment_text)
        print(f"Added ratings for '{card['name']}': M={m_score}, C={c_score}, Avg={avg}")
        rated_count += 1
        time.sleep(0.5)

    print(f"\nRating session complete. Rated {rated_count} cards.")

def remove_duplicate_cards():
    board_id = "688f972f14cfd2c9c48aea9c"
    url = f"https://api.trello.com/1/boards/{board_id}/cards"
    query = {}
    response = trello_request('get', url, params=query)
    if response.text:
        cards = response.json()
        # Filter out cards from DOWNLOAD_LIST_ID
        cards = [c for c in cards if c['idList'] != DOWNLOAD_LIST_ID]

        name_to_cards = {}
        for card in progress_iter(cards, desc="Scanning board for duplicate cards"):
            name = card['name'].strip().lower()
            name_to_cards.setdefault(name, []).append(card)

        for card_name, card_list in progress_iter(list(name_to_cards.items()), desc="Resolving duplicates"):
            if len(card_list) > 1:
                to_delete = []
                for card in card_list:
                    if card['idList'] == TV_LIST_ID:
                        to_delete.append(card)
                    elif card['idList'] == MOVIE_LIST_ID:
                        to_delete.append(card)
                if to_delete:
                    for card in to_delete[:-1]:
                        delete_card(card['id'])
                        print(f"Deleted duplicate card '{card['name']}' from list {card['idList']}")
                remaining = [c for c in card_list if c not in to_delete]
                if len(remaining) > 1:
                    for card in remaining[:-1]:
                        delete_card(card['id'])
                        print(f"Deleted duplicate card '{card['name']}' from card {card['idList']}")

def report_missing_imdb_info():
    lists = [TV_LIST_ID, MOVIE_LIST_ID, ARCHIVE_LIST_ID, WAITING_LIST_ID] + SHOWS
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"missing_intel_{timestamp}.csv"
    rows = []
    for list_id in progress_iter(lists, desc="Reporting lists for missing IMDb info"):
        cards = get_cards_in_list(list_id)
        for card in progress_iter(cards, desc=f"Checking cards in {get_list_name(list_id)}"):
            desc = card.get('desc', '') or ''
            if "IMDb Info:" not in desc:
                rows.append({
                    "Card Name": card['name'],
                    "List ID": list_id,
                    "Card ID": card['id']
                })
    with open(filename, "w", newline='', encoding="utf-8") as csvfile:
        writer = csv.DictWriter(csvfile, fieldnames=["Card Name", "List ID", "Card ID"])
        writer.writeheader()
        writer.writerows(rows)
    print(f"Missing IMDb info report written to {filename}")

def report_missing_status_tags():
    status_labels = [
        "waiting on new season",
        "show not airing",
        "season still airing"
    ]
    lists = [TV_LIST_ID, ARCHIVE_LIST_ID, WAITING_LIST_ID] + SHOWS
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"missing_status_{timestamp}.csv"
    rows = []
    for list_id in progress_iter(lists, desc="Reporting lists for missing status"):
        cards = get_cards_in_list(list_id)
        for card in progress_iter(cards, desc=f"Checking cards in {get_list_name(list_id)}"):
            board_id = card['idBoard']
            url = f"https://api.trello.com/1/boards/{board_id}/labels"
            query = {}
            response = trello_request('get', url, params=query)
            if response.text:
                labels = response.json()
                label_id_to_name = {label['id']: label['name'].lower() for label in labels}
                card_label_names = [label_id_to_name.get(lid, "") for lid in card.get('idLabels', [])]
                if not any(status in card_label_names for status in status_labels):
                    rows.append({
                        "Card Name": card['name'],
                        "List ID": list_id,
                        "Card ID": card['id'],
                        "Labels": ", ".join(card_label_names)
                    })
        with open(filename, "w", newline='', encoding="utf-8") as csvfile:
            writer = csv.DictWriter(csvfile, fieldnames=["Card Name", "List ID", "Card ID", "Labels"])
            writer.writeheader()
            writer.writerows(rows)
        print(f"Missing status report written to {filename}")

def run_reports():
    report_missing_status_tags()
    report_missing_imdb_info()
    scan_backlog_and_add_to_downloads()
def scan_backlog_and_add_to_downloads():
    """
    Scan TV backlog and movie list for titles not in Plex.
    Add missing titles to the download list.
    """
    print("Scanning backlog for shows not in Plex...")
    tv_cards = get_cards_in_list(TV_LIST_ID)
    added_count = 0

    for card in progress_iter(tv_cards, desc=f"Checking shows in {get_list_name(TV_LIST_ID)}"):
        result = check_plex_title(card['name'])
        if not result.get('found'):
            # Title not in Plex, add to downloads
            add_card_to_list(DOWNLOAD_LIST_ID, card['name'], desc=f"From {get_list_name(TV_LIST_ID)}")
            print(f"Added '{card['name']}' to download list")
            added_count += 1
        time.sleep(0.3)

    print(f"Scanning movie list for movies not in Plex...")
    movie_cards = get_cards_in_list(MOVIE_LIST_ID)

    for card in progress_iter(movie_cards, desc=f"Checking movies in {get_list_name(MOVIE_LIST_ID)}"):
        result = check_plex_title(card['name'])
        if not result.get('found'):
            # Title not in Plex, add to downloads
            add_card_to_list(DOWNLOAD_LIST_ID, card['name'], desc=f"From {get_list_name(MOVIE_LIST_ID)}")
            print(f"Added '{card['name']}' to download list")
            added_count += 1
        time.sleep(0.3)

    print(f"Backlog scan complete. Added {added_count} titles to download list.")

def scan_shows_daily():
    for list_id in progress_iter(SHOWS, desc="Scanning show lists"):
        list_name = get_list_name(list_id)
        cards = get_cards_in_list(list_id)
        for card in progress_iter(cards, desc=f"Processing cards in {list_name}"):
            percent = get_plex_completion_percentage(card)
            board_id = card['idBoard']
            progress_field_id = get_progress_field_id(board_id)
            if progress_field_id and percent is not None:
                set_card_progress(card['id'], percent)
                print(f"Set progress for {card['name']}: {percent}%")
            else:
                print(f"Could not set progress for {card['name']}")
            extract_reviews_and_update_plex(card)
            time.sleep(0.5)

def sync_plex_to_trello():
    plex = get_cached_plex_connector()
    if not plex:
        print("Skipping Plex sync due to connection failure.")
        return
    for list_id in progress_iter(SHOWS, desc="Syncing show lists"):
        list_name = get_list_name(list_id)
        cards = get_cards_in_list(list_id)
        for card in progress_iter(cards, desc=f"Syncing cards in {list_name}"):
            percent = get_plex_completion_percentage(card)
            board_id = card['idBoard']
            progress_field_id = get_progress_field_id(board_id)
            if progress_field_id and percent is not None:
                set_card_progress(card['id'], percent)
            extract_reviews_and_update_plex(card)

def update_episode_count_in_desc(desc, correct_count):
    if "Episodes:" in desc:
        desc = re.sub(r"Episodes:\s*\d+", f"Episodes: {correct_count}", desc)
    else:
        desc += f"\nEpisodes: {correct_count}"
    return desc

def update_missing_imdb_info():
    lists = [TV_LIST_ID, MOVIE_LIST_ID, ARCHIVE_LIST_ID, WAITING_LIST_ID] + SHOWS
    for list_id in progress_iter(lists, desc="Processing lists for missing IMDb info"):
        list_name = get_list_name(list_id)
        cards = get_cards_in_list(list_id)
        for card in progress_iter(cards, desc=f"Updating cards in {list_name}"):
            desc = card.get('desc', '') or ''
            if True:  # "IMDb Info:" not in desc:
                imdb_info = get_imdb_info(card['name'])
                desc = clean_description(desc)
                details = "\n\nIMDb Info:\n"
                total_watch_time = None

                if imdb_info.get('episodes'):
                    try:
                        correct_count = get_total_episodes(card['name'])
                        if correct_count:
                            details += f"Episodes: {correct_count}\n"
                            if imdb_info.get('episode_runtime'):  # Use runtime instead of episode_length
                                total_watch_time = int(correct_count) * int(imdb_info['episode_runtime'].split()[0])
                    except (ValueError, TypeError):
                        print(f"Error processing episodes/runtime for card '{card['name']}'")
                        continue

                if imdb_info.get('episode_runtime'):  # Use runtime instead of episode_length
                    try:
                        runtime = int(imdb_info['episode_runtime'].split()[0])
                        details += f"Runtime: {runtime} minutes\n"
                    except (ValueError, TypeError):
                        print(f"Invalid runtime format for card '{card['name']}'")
                        continue

                if total_watch_time:
                    hours, minutes = divmod(total_watch_time, 60)
                    details += f"Estimated Total Watch Time: {hours}h {minutes}m\n"

                if imdb_info.get('imdb_rating'):
                    details += f"IMDb Rating: {imdb_info['imdb_rating']}\n"
                if imdb_info.get('genre'):
                    details += f"Genre: {imdb_info['genre']}\n"

                new_desc = desc + details
                update_card_description(card['id'], new_desc)

def update_tags_from_descriptions():
    lists = [TV_LIST_ID, MOVIE_LIST_ID, ARCHIVE_LIST_ID, WAITING_LIST_ID] + SHOWS
    for list_id in progress_iter(lists, desc="Processing lists for tags"):
        list_name = get_list_name(list_id)
        cards = get_cards_in_list(list_id)
        for card in progress_iter(cards, desc=f"Updating tags in {list_name}"):
            update_rating_labels(card)
            update_episode_labels(card)
            update_genre_label(card)

# --- Add list name cache ---
_list_name_cache = {}

# --- MAIN EXECUTION ---
if __name__ == "__main__":
    update_missing_imdb_info()
    update_tags_from_descriptions()
   #sync_plex_to_trello()
    clean_download_list()
    run_reports()

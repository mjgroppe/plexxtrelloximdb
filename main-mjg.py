import requests
import time
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
import re
import wikipediaapi
from plexapi.myplex import MyPlexAccount
from plexapi.server import PlexServer
from bs4 import BeautifulSoup
import csv
from datetime import datetime

# --- CONFIGURATION ---
PLEX_URL = 'http://localhost:32400'
PLEX_TOKEN = 'YOUR_PLEX_TOKEN'
TRELLO_KEY = 'ce39e4f3700411fde949aac8516093e4'
TRELLO_TOKEN = 'ATTAeaccedf67dd627a0906600d018b046917bf3b4f165933a953fe73b9a269bf339C68B359C'
MOVIE_LIST_ID = '69e7adc5c4b6e6b3863cf383'
YOUTUBE_API_KEY = 'AIzaSyCD8M_P9BxhUoZDjUiqo4JSQ3PA4YoyHVU'
TV_LIST_ID = '6895379b6437c0e35b25375b'
OMDB_API_KEY = 'd7a3c893'
TMDB_API_KEY = '8d8c86607e72e3e99f9c0997523fcde7'
SHOWS = ["688f9738315015fd2c58f589","688f973a300aa3496b3b3b8e","688f973dd36dd6585c3887f6","688f973f802ea2938a7668e1","688f974043a1ae04b5f1674b","688f974259ea60d2e066e898","688f9744dd0976156a2862a2","69a092b911a765776d1426e2"]
WAITING_LIST_ID = '689546a22246861810df9cc9'
ARCHIVE_LIST_ID = '68d354e5ee2b474b9856008a'
# python
import time
import requests

class TrelloRateLimitError(RuntimeError):
    """Raised when Trello rate limit is reached and retries are exhausted."""
    pass

def trello_request(method, url, params=None, json=None, headers=None, max_retries=3, backoff_factor=1.5, timeout=10):
    """
    Centralized Trello request helper.
    Retries on 429 (honors Retry-After header if present) and on transient 5xx.
    Raises TrelloRateLimitError if rate limit persists after retries.
    Returns requests.Response on success.
    """
    attempt = 0
    while True:
        attempt += 1
        try:
            resp = requests.request(method, url, params=params, json=json, headers=headers, timeout=timeout)
        except requests.RequestException as exc:
            # Network error: retry a few times
            if attempt >= max_retries:
                raise
            sleep = backoff_factor ** attempt
            time.sleep(sleep)
            continue

        if resp.status_code == 429:
            # Rate limited: check Retry-After header
            retry_after = resp.headers.get('Retry-After')
            if retry_after:
                try:
                    wait = int(retry_after)
                except ValueError:
                    # sometimes Retry-After can be a HTTP-date; fallback to backoff
                    wait = int(backoff_factor ** attempt)
            else:
                wait = int(backoff_factor ** attempt)
            if attempt >= max_retries:
                raise TrelloRateLimitError(f"Trello rate limited (429). Last response headers: {resp.headers}")
            time.sleep(wait)
            continue

        if 500 <= resp.status_code < 600:
            # Server error: retry
            if attempt >= max_retries:
                resp.raise_for_status()
            time.sleep(int(backoff_factor ** attempt))
            continue

        # Other statuses (200-499 except 429) are returned to caller to handle
        return resp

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

# Example: replace direct requests usage in existing functions

def get_cards_in_list(list_id):
    url = f"https://api.trello.com/1/lists/{list_id}/cards"
    query = {'key': TRELLO_KEY, 'token': TRELLO_TOKEN}
    resp = trello_request('get', url, params=query)
    return resp.json()

def add_card_to_list(list_id, title, desc=''):
    existing_cards = get_cards_in_list(list_id)
    if any(card['name'].strip().lower() == title.strip().lower() for card in existing_cards):
        return
    url = f"https://api.trello.com/1/cards"
    query = {
        'key': TRELLO_KEY,
        'token': TRELLO_TOKEN,
        'idList': list_id,
        'name': title,
        'desc': desc
    }
    trello_request('post', url, params=query)

# Example: decorate high-level operations to abort cleanly on rate-limit
@abort_on_trello_rate_limit
def sync_plex_to_trello():
    plex = get_plex_server()
    if not plex:
        print("Skipping Plex sync due to connection failure.")
        return
    for list_id in SHOWS:
        cards = get_cards_in_list(list_id)
        for card in cards:
            percent = get_plex_completion_percentage(card)
            board_id = card['idBoard']
            progress_field_id = get_progress_field_id(board_id)
            if progress_field_id and percent is not None:
                set_card_progress(card['id'], progress_field_id, percent)
            extract_reviews_and_update_plex(card)

# Repeat use of trello_request in other functions that call Trello APIs:
# - update_card_description: use trello_request('put', ...)
# - delete_card: use trello_request('delete', ...)
# - add_label_to_card / remove_label_from_card / add_comment_to_card: use trello_request(...)
# --- FUNCTIONS ---
def add_label_to_card(card_id, label_id):
    url = f"https://api.trello.com/1/cards/{card_id}/idLabels"
    query = {'key': TRELLO_KEY, 'token': TRELLO_TOKEN, 'value': label_id}
    requests.post(url, params=query)

def add_rating_label_from_desc(card):
    desc = card.get('desc', '') or ''
    match = re.search(r"IMDb Rating:\s*([0-9]+(?:\.[0-9]+)?)", desc)
    if not match:
        return
    rating = float(match.group(1))

    board_id = card['idBoard']
    url = f"https://api.trello.com/1/boards/{board_id}/labels"
    query = {'key': TRELLO_KEY, 'token': TRELLO_TOKEN}
    response = requests.get(url, params=query)
    labels = response.json()

    card_label_ids = set(card.get('idLabels', []))

    for label in labels:
        label_name = label['name']
        range_match = re.match(r".*\(([\d\.]+)-([\d\.]+)\)", label_name)
        if range_match:
            n1 = float(range_match.group(1))
            n2 = float(range_match.group(2))
            if n1 <= rating < n2:
                if label['id'] not in card_label_ids:
                    add_label_to_card(card['id'], label['id'])
                    print(f"Added label '{label_name}' to card '{card['name']}'")
                break

def update_genre_label(card):
    desc = card.get('desc', '') or ''
    genre_match = re.search(r"Genre:\s*([^\n]+)", desc)
    if not genre_match:
        return
    genres = [g.strip() for g in genre_match.group(1).split(',')]
    genres_lower = [g.lower() for g in genres]

    board_id = card['idBoard']
    url = f"https://api.trello.com/1/boards/{board_id}/labels"
    query = {'key': TRELLO_KEY, 'token': TRELLO_TOKEN}
    response = requests.get(url, params=query)
    labels = response.json()
    card_label_ids = set(card.get('idLabels', []))

    genre_label_names = {label['name']: label['id'] for label in labels}
    genre_labels = [
        "Anime", "Comedy", "Docuseries", "Competition", "Romcom", "Sci Fi", "Action", "Serious", "Spooky", "Musical"
    ]

    # Remove all genre labels from the card
    for label in labels:
        if label['id'] in card_label_ids and label['name'] in genre_labels:
            remove_label_from_card(card['id'], label['id'])

    # Rule logic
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
        #print(f"Added genre label '{label_to_add}' to card '{card['name']}'")



def report_missing_status_tags():
    status_labels = [
        "waiting on new season",
        "show not airing",
        "season still airing"
    ]
    lists = [TV_LIST_ID, ARCHIVE_LIST_ID, WAITING_LIST_ID] + SHOWS  # Exclude MOVIE_LIST_ID
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"missing_status_{timestamp}.csv"
    rows = []
    for list_id in lists:
        cards = get_cards_in_list(list_id)
        for card in cards:
            board_id = card['idBoard']
            url = f"https://api.trello.com/1/boards/{board_id}/labels"
            query = {'key': TRELLO_KEY, 'token': TRELLO_TOKEN}
            response = requests.get(url, params=query)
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

def report_missing_imdb_info():
    lists = [TV_LIST_ID, MOVIE_LIST_ID, ARCHIVE_LIST_ID, WAITING_LIST_ID] + SHOWS
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"missing_intel_{timestamp}.csv"
    rows = []
    for list_id in lists:
        cards = get_cards_in_list(list_id)
        for card in cards:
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

def run_reports():
    report_missing_status_tags()
    report_missing_imdb_info()

def add_episode_label_from_desc(card):
    desc = card.get('desc', '') or ''
    match = re.search(r"Episodes:\s*(\d+)", desc)
    if not match:
        return
    episode_count = int(match.group(1))

    board_id = card['idBoard']
    url = f"https://api.trello.com/1/boards/{board_id}/labels"
    query = {'key': TRELLO_KEY, 'token': TRELLO_TOKEN}
    response = requests.get(url, params=query)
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

def remove_label_from_card(card_id, label_id):
    url = f"https://api.trello.com/1/cards/{card_id}/idLabels/{label_id}"
    query = {'key': TRELLO_KEY, 'token': TRELLO_TOKEN}
    requests.delete(url, params=query)

def add_comment_to_card(card_id, comment):
    url = f"https://api.trello.com/1/cards/{card_id}/actions/comments"
    query = {'key': TRELLO_KEY, 'token': TRELLO_TOKEN, 'text': comment}
    requests.post(url, params=query)

def check_plex_title(title, expected_episodes=None):
    plex = build_plex_connector()
    # Search in Movies
    movies = plex.library.section('Movies').search(title=title)
    if movies:
        return {'type': 'movie', 'found': True}
    # Search in TV Shows
    shows = plex.library.section('TV Shows').search(title=title)
    if shows:
        show = shows[0]
        episode_count = sum(len(season.episodes()) for season in show.seasons())
        match = (expected_episodes is None) or (episode_count == expected_episodes)
        return {'type': 'series', 'found': True, 'episode_count': episode_count, 'matches': match}
    return {'found': False}

def clean_description(desc):
    # Remove old IMDb Info blocks
    desc = re.sub(r'\n*\n?IMDb Info:.*?(?=\n{2,}|$)', '', desc, flags=re.DOTALL)
    # Remove any standalone Episodes, IMDb Rating, or Genre lines
    desc = re.sub(r'\nEpisodes:\s*\d+', '', desc)
    desc = re.sub(r'\nIMDb Rating:\s*[^\n]+', '', desc)
    desc = re.sub(r'\nGenre:\s*[^\n]+', '', desc)
    # Remove extra blank lines
    desc = re.sub(r'\n{3,}', '\n\n', desc)
    return desc.strip()

def card_has_comments(card_id):
    url = f"https://api.trello.com/1/cards/{card_id}/actions"
    query = {'key': TRELLO_KEY, 'token': TRELLO_TOKEN, 'filter': 'commentCard'}
    response = requests.get(url, params=query)
    actions = response.json()
    return len(actions) > 0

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
    #print(response.text)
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
    # Return the first result's title and year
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

def get_episode_count_from_desc(desc):
    match = re.search(r"Episodes:\s*(\d+)", desc)
    if match:
        return int(match.group(1))
    return None

def get_plex_episode_count(title):
    plex = build_plex_connector()
    shows = plex.library.section('TV Shows').search(title=title)
    if shows:
        show = shows[0]
        return sum(len(season.episodes()) for season in show.seasons())
    return 0

def get_plex_completion_percentage(card):
    desc = card.get('desc', '') or ''
    expected_episodes = get_episode_count_from_desc(desc)
    if not expected_episodes:
        return None  # Can't determine percentage without expected count
    plex_episodes = get_plex_episode_count(card['name'])
    if expected_episodes == 0:
        return None
    percent = (plex_episodes / expected_episodes) * 100
    return round(percent, 2)

def get_cards_in_list(list_id):
    url = f"https://api.trello.com/1/lists/{list_id}/cards"
    query = {'key': TRELLO_KEY, 'token': TRELLO_TOKEN}
    response = requests.get(url, params=query)
    return response.json()

def get_label_id(board_id, label_name):
    url = f"https://api.trello.com/1/boards/{board_id}/labels"
    query = {'key': TRELLO_KEY, 'token': TRELLO_TOKEN}
    response = requests.get(url, params=query)
    labels = response.json()
    for label in labels:
        if label['name'].lower() == label_name.lower():
            return label['id']
    return None

def fetch_tmdb_top_100_movies():
    url = "https://api.themoviedb.org/3/movie/top_rated"
    params = {
        "api_key": TMDB_API_KEY,
        "language": "en-US",
        "page": 1
    }
    movies = []
    for page in range(1, 6):  # 20 results per page, 5 pages = 100
        params["page"] = page
        response = requests.get(url, params=params)
        data = response.json()
        movies.extend([m["title"] for m in data.get("results", [])])
    return movies[:100]

def add_unwatched_to_trello():
    plex = build_plex_connector()
    # Movies
    movies = plex.library.section('Movies').all()
    for movie in movies:
        if not movie.isWatched:
            add_card_to_list(MOVIE_LIST_ID, movie.title, desc="Unwatched in Plex")
    # TV Shows
    shows = plex.library.section('TV Shows').all()
    for show in shows:
        unwatched_eps = sum(1 for season in show.seasons() for ep in season.episodes() if not ep.isWatched)
        if unwatched_eps > 0:
            add_card_to_list(TV_LIST_ID, show.title, desc="Unwatched in Plex")

def fetch_tmdb_top_100_tv():
    url = "https://api.themoviedb.org/3/tv/top_rated"
    params = {
        "api_key": TMDB_API_KEY,
        "language": "en-US",
        "page": 1
    }
    shows = []
    for page in range(1, 6):
        params["page"] = page
        response = requests.get(url, params=params)
        data = response.json()
        shows.extend([s["name"] for s in data.get("results", [])])
    return shows[:100]

def get_imdb_info(title):
    url = f"http://www.omdbapi.com/"
    params = {'t': title, 'apikey': OMDB_API_KEY}
    response = requests.get(url, params=params)
    data = response.json()
    if data.get('Error') == 'Request limit reached!':
        raise RuntimeError("OMDb API limit reached")
    if data is None or data.get('imdbRating') == 'N/A' or data.get('Error') == "Movie not found!" or data.get('imdbRating') is None:
        # Try TMDb as a fallback
        tmdb_title = find_movie_title_tmdb(title)
        if tmdb_title is not None:
            return tmdb_title

    return {
        'episodes': data.get('totalSeasons') if data.get('Type') == 'series' else None,
        'imdb_rating': data.get('imdbRating'),
        'genre': data.get('Genre')
    }

def get_tmdb_genre_mapping():
    url = "https://api.themoviedb.org/3/genre/movie/list"
    params = {'api_key': TMDB_API_KEY, 'language': 'en-US'}
    response = requests.get(url, params=params)
    genres = response.json().get('genres', [])
    # Returns a dict: {id: name}
    return {genre['id']: genre['name'] for genre in genres}

def get_total_episodes(title):
    # Get total seasons first
    url = "http://www.omdbapi.com/"
    params = {'t': title, 'apikey': OMDB_API_KEY}
    response = requests.get(url, params=params)
    data = response.json()
    if data.get('Error') == 'Request limit reached!':
        raise RuntimeError("OMDb API limit reached")
    if data.get('Type') != 'series' or not data.get('totalSeasons') or not data.get('totalSeasons').isdigit():
        return None
    total_seasons = int(data['totalSeasons'])
    total_episodes = 0
    for season in range(1, total_seasons + 1):
        params = {'t': title, 'Season': season, 'apikey': OMDB_API_KEY}
        resp = requests.get(url, params=params)
        season_data = resp.json()
        if season_data.get('Error') == 'Request limit reached!':
            raise RuntimeError("OMDb API limit reached")
        if 'Episodes' in season_data:
            total_episodes += len(season_data['Episodes'])
    return total_episodes

def get_custom_fields(board_id):
    url = f"https://api.trello.com/1/boards/{board_id}/customFields"
    query = {'key': TRELLO_KEY, 'token': TRELLO_TOKEN}
    response = requests.get(url, params=query)
    return response.json()

def get_progress_field_id(board_id):
    fields = get_custom_fields(board_id)
    for field in fields:
        if field['name'].lower() == 'progress':
            return field['id']
    return None

def set_card_progress(card_id, field_id, percent):
    url = f"https://api.trello.com/1/cards/{card_id}/customField/{field_id}/item"
    query = {'key': TRELLO_KEY, 'token': TRELLO_TOKEN}
    data = {
        "value": {
            "number": str(percent)
        }
    }
    requests.put(url, params=query, json=data)

def update_rating_labels(card):
    desc = card.get('desc', '') or ''
    match = re.search(r"IMDb Rating:\s*([0-9]+(?:\.[0-9]+)?)", desc)
    if not match:
        return
    rating = float(match.group(1))

    board_id = card['idBoard']
    url = f"https://api.trello.com/1/boards/{board_id}/labels"
    query = {'key': TRELLO_KEY, 'token': TRELLO_TOKEN}
    response = requests.get(url, params=query)
    labels = response.json()
    card_label_ids = set(card.get('idLabels', []))

    # Special case: rating >= 9
    special_label = next((l for l in labels if l['name'] == "A (9+)"), None)
    if rating >= 9 and special_label:
        if special_label['id'] not in card_label_ids:
            add_label_to_card(card['id'], special_label['id'])
            print(f"Added label 'A (9+)' to card '{card['name']}'")
    elif special_label and special_label['id'] in card_label_ids and rating < 9:
        remove_label_from_card(card['id'], special_label['id'])
        print(f"Removed label 'A (9+)' from card '{card['name']}'")

    # Normal range labels
    for label in labels:
        label_name = label['name']
        range_match = re.match(r".*\(([\d\.]+)-([\d\.]+)\)", label_name)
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

def update_episode_labels(card):
    desc = card.get('desc', '') or ''
    match = re.search(r"Episodes:\s*(\d+)", desc)
    if not match:
        return
    episode_count = int(match.group(1))

    board_id = card['idBoard']
    url = f"https://api.trello.com/1/boards/{board_id}/labels"
    query = {'key': TRELLO_KEY, 'token': TRELLO_TOKEN}
    response = requests.get(url, params=query)
    labels = response.json()
    card_label_ids = set(card.get('idLabels', []))

    # Special case: <10 episodes
    label_lt10 = next((l for l in labels if l['name'] == "<10"), None)
    if episode_count < 10 and label_lt10:
        if label_lt10['id'] not in card_label_ids:
            add_label_to_card(card['id'], label_lt10['id'])
            print(f"Added label '<10' to card '{card['name']}'")
    elif label_lt10 and label_lt10['id'] in card_label_ids and episode_count >= 10:
        remove_label_from_card(card['id'], label_lt10['id'])
        print(f"Removed label '<10' from card '{card['name']}'")

    # Special case: >250 episodes
    label_gt250 = next((l for l in labels if l['name'] == ">250"), None)
    if episode_count > 250 and label_gt250:
        if label_gt250['id'] not in card_label_ids:
            add_label_to_card(card['id'], label_gt250['id'])
            print(f"Added label '>250' to card '{card['name']}'")
    elif label_gt250 and label_gt250['id'] in card_label_ids and episode_count <= 250:
        remove_label_from_card(card['id'], label_gt250['id'])
        print(f"Removed label '>250' from card '{card['name']}'")

    # Normal range labels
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

def add_card_to_list(list_id, title, desc=''):
    existing_cards = get_cards_in_list(list_id)
    if any(card['name'].strip().lower() == title.strip().lower() for card in existing_cards):
        #print(f"Card '{title}' already exists in list ID: {list_id}. Skipping.")
        return
    url = f"https://api.trello.com/1/cards"
    query = {
        'key': TRELLO_KEY,
        'token': TRELLO_TOKEN,
        'idList': list_id,
        'name': title,
        'desc': desc
    }
    requests.post(url, params=query)
    #print(f"Added card: {title} to list ID: {list_id}")


def process_imdb_top_100():
    # Fetch titles
    top_movies = fetch_tmdb_top_100_movies()
    top_series = fetch_tmdb_top_100_tv()
    # Process movies
    for title in top_movies:
        #result = check_plex_title(title)
        #if not result.get('found'):
        add_card_to_list(MOVIE_LIST_ID, title, desc="IMDb Top 100 Movie")

    # Process series
    for title in top_series:
        #result = check_plex_title(title)
        #if not result.get('found') or (result.get('type') == 'series' and not result.get('matches')):
        add_card_to_list(TV_LIST_ID, title, desc="IMDb Top 100 Series (Not fully watched in Plex)")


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

def update_episode_count_in_desc(desc, correct_count):
    # Replace or add the Episodes line
    if "Episodes:" in desc:
        desc = re.sub(r"Episodes:\s*\d+", f"Episodes: {correct_count}", desc)
    else:
        desc += f"\nEpisodes: {correct_count}"
    return desc

def extract_reviews_and_update_plex(card):
    url = f"https://api.trello.com/1/cards/{card['id']}/actions"
    query = {'key': TRELLO_KEY, 'token': TRELLO_TOKEN, 'filter': 'commentCard'}
    response = requests.get(url, params=query)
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
        plex = build_plex_connector()
        # Try to find the item in Movies or TV Shows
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

def update_card_description(card_id, new_desc):
    url = f"https://api.trello.com/1/cards/{card_id}/desc"
    query = {'key': TRELLO_KEY, 'token': TRELLO_TOKEN, 'value': new_desc}
    requests.put(url, params=query)

def scan_shows_daily():
    for list_id in SHOWS:
        cards = get_cards_in_list(list_id)
        for card in cards:
            percent = get_plex_completion_percentage(card)
            board_id = card['idBoard']
            progress_field_id = get_progress_field_id(board_id)
            if progress_field_id and percent is not None:
                set_card_progress(card['id'], progress_field_id, percent)
                print(f"Set progress for {card['name']}: {percent}%")
            else:
                print(f"Could not set progress for {card['name']}")
            extract_reviews_and_update_plex(card)
            time.sleep(0.5)

def card_has_trailer(card):
    # Check in description
    desc = card.get('desc', '') or ''
    if "youtube.com/watch" in desc or "youtu.be/" in desc:
        return True
    # Check in comments
    url = f"https://api.trello.com/1/cards/{card['id']}/actions"
    query = {'key': TRELLO_KEY, 'token': TRELLO_TOKEN, 'filter': 'commentCard'}
    response = requests.get(url, params=query)
    actions = response.json()
    for action in actions:
        text = action.get('data', {}).get('text', '')
        if "youtube.com/watch" in text or "youtu.be/" in text:
            return True
    return False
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

def remove_duplicate_cards():
    # Fetch all cards on the board
    board_id = "688f972f14cfd2c9c48aea9c"
    url = f"https://api.trello.com/1/boards/{board_id}/cards"
    query = {'key': TRELLO_KEY, 'token': TRELLO_TOKEN}
    response = requests.get(url, params=query)
    cards = response.json()

    # Map card names to their card objects (could be multiple per name)
    name_to_cards = {}
    for card in cards:
        name = card['name'].strip().lower()
        name_to_cards.setdefault(name, []).append(card)

    for card_name, card_list in name_to_cards.items():
        if len(card_list) > 1:
            # Prefer to delete from TV_LIST_ID, then MOVIE_LIST_ID
            to_delete = []
            for card in card_list:
                if card['idList'] == TV_LIST_ID:
                    to_delete.append(card)
                elif card['idList'] == MOVIE_LIST_ID:
                    to_delete.append(card)
            # If any to delete, remove all but one instance
            if to_delete:
                # Keep one (the last one in to_delete)
                for card in to_delete[:-1]:
                    delete_card(card['id'])
                    print(f"Deleted duplicate card '{card['name']}' from list {card['idList']}")
            # If still more than one left, delete from other lists
            remaining = [c for c in card_list if c not in to_delete]
            if len(remaining) > 1:
                for card in remaining[:-1]:
                    delete_card(card['id'])
                    print(f"Deleted duplicate card '{card['name']}' from list {card['idList']}")


# python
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
    # Fetch all board labels so we can remove any existing status labels
    url = f"https://api.trello.com/1/boards/{board_id}/labels"
    query = {'key': TRELLO_KEY, 'token': TRELLO_TOKEN}
    response = requests.get(url, params=query)
    if response.status_code != 200:
        print(f"Failed to fetch labels for board {board_id}: {response.status_code}")
        return
    labels = response.json()

    card_label_ids = set(card.get('idLabels', []))
    status_label_names = {"waiting on new season", "show not airing", "season still airing"}

    # Remove any existing status labels
    for label in labels:
        lname = (label.get('name') or "").lower()
        if lname in status_label_names and label['id'] in card_label_ids:
            remove_label_from_card(card['id'], label['id'])
            print(f"Removed status label '{label.get('name')}' from '{card['name']}'")

    # Add the desired label (if it exists on the board)
    label_id = get_label_id(board_id, label_to_add)
    if not label_id:
        print(f"Label '{label_to_add}' not found on board {board_id}.")
        return
    if label_id not in card_label_ids:
        add_label_to_card(card['id'], label_id)
        print(f"Added status label '{label_to_add}' to '{card['name']}'")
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

    # Step 2: Get show details
    details_url = f"https://api.themoviedb.org/3/tv/{show_id}"
    details_params = {"api_key": TMDB_API_KEY, "language": "en-US"}
    details_resp = requests.get(details_url, params=details_params)
    details = details_resp.json()
    return details.get("status")  # e.g., "Returning Series", "Ended", "Canceled"

def delete_card(card_id):
    url = f"https://api.trello.com/1/cards/{card_id}"
    query = {'key': TRELLO_KEY, 'token': TRELLO_TOKEN}
    requests.delete(url, params=query)

def update_tags_from_descriptions():
    lists = [TV_LIST_ID, MOVIE_LIST_ID, ARCHIVE_LIST_ID, WAITING_LIST_ID] + SHOWS
    for list_id in lists:
        cards = get_cards_in_list(list_id)
        for card in cards:
            update_rating_labels(card)
            update_episode_labels(card)
            update_genre_label(card)

@abort_on_trello_rate_limit
def sync_plex_to_trello():
    plex = build_plex_connector()
    if not plex:
        print("Skipping Plex sync due to connection failure.")
        return
    for list_id in SHOWS:
        cards = get_cards_in_list(list_id)
        for card in cards:
            percent = get_plex_completion_percentage(card)
            board_id = card['idBoard']
            progress_field_id = get_progress_field_id(board_id)
            if progress_field_id and percent is not None:
                set_card_progress(card['id'], progress_field_id, percent)
            extract_reviews_and_update_plex(card)

def update_missing_imdb_info():
    lists = [TV_LIST_ID, MOVIE_LIST_ID, ARCHIVE_LIST_ID, WAITING_LIST_ID] + SHOWS
    for list_id in lists:
        cards = get_cards_in_list(list_id)
        for card in cards:
            desc = card.get('desc', '') or ''
            if "IMDb Info:" not in desc:
                imdb_info = get_imdb_info(card['name'])
                desc = clean_description(desc)
                details = "\n\nIMDb Info:\n"
                if imdb_info['episodes']:
                    correct_count = get_total_episodes(card['name'])
                    if correct_count:
                        details += f"Episodes: {correct_count}\n"
                if imdb_info['imdb_rating']:
                    details += f"IMDb Rating: {imdb_info['imdb_rating']}\n"
                if imdb_info['genre']:
                    details += f"Genre: {imdb_info['genre']}\n"
                new_desc = desc + details
                update_card_description(card['id'], new_desc)

def get_plex_server(timeout=5, raise_on_fail=False):
    """
    Try to connect to Plex and return a PlexServer instance on success.
    Returns None if connection/auth fails (or raises if raise_on_fail is True).
    """
    return build_plex_connector()

# --- MAIN EXECUTION ---
if __name__ == "__main__":
    update_missing_imdb_info()
    update_tags_from_descriptions()
    sync_plex_to_trello()
    remove_duplicate_cards()
    # run_reports()
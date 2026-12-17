# Save this file as `adhoc_project.py` and run it using `python adhoc_project.py`.

import requests
import time
from plexapi.myplex import MyPlexAccount
from difflib import SequenceMatcher
from datetime import datetime
import csv
from tqdm import tqdm

# --- CONFIGURATION ---
PLEX_URL = 'http://localhost:32400'
PLEX_TOKEN = 'uqfRgKcufVpKBFn-i4Ru'
TRELLO_KEY = 'ce39e4f3700411fde949aac8516093e4'
TRELLO_TOKEN = 'ATTAeaccedf67dd627a0906600d018b046917bf3b4f165933a953fe73b9a269bf339C68B359C'
MOVIE_LIST_ID = '69e7adc5c4b6e6b3863cf383'
TV_LIST_ID = '6895379b6437c0e35b25375b'
OMDB_API_KEY = 'd7a3c893'
TMDB_API_KEY = '8d8c86607e72e3e99f9c0997523fcde7'
SHOWS = ["688f9738315015fd2c58f589", "688f973a300aa3496b3b3b8e", "688f973dd36dd6585c3887f6", "688f973f802ea2938a7668e1", "688f974043a1ae04b5f1674b", "688f974259ea60d2e066e898", "688f9744dd0976156a2862a", "69a092b911a765776d1426e2"]
WAITING_LIST_ID = '689546a22246861810df9cc9'
ARCHIVE_LIST_ID = '68d354e5ee2b474b9856008a'
DOWNLOAD_LIST_ID = "68c1d83dd2b3e3a31316fbfa"

# --- Add persistent Trello session ---
TRELLO_SESSION = requests.Session()
TRELLO_SESSION.params.update({'key': TRELLO_KEY, 'token': TRELLO_TOKEN})
TRELLO_DEFAULT_TIMEOUT = 10
# Define global variables for caching
_plex_cache = None
_plex_cache_time = None
PLEX_CACHE_TTL = 300  # Set a time-to-live value for the cache in seconds
# --- HELPER FUNCTIONS ---
from datetime import timedelta

import re
import requests
import csv

def save_episodes_to_csv(episodes, file_path):
    """
    Save selected episodes to a CSV file.

    :param episodes: List of episodes to save.
    :param file_path: Path to the CSV file.
    """
    with open(file_path, mode='w', newline='', encoding='utf-8') as file:
        writer = csv.writer(file)
        writer.writerow(["Title", "Air Date"])
        for episode in episodes:
            writer.writerow([episode.title, episode.originallyAvailableAt])
    print(f"Saved {len(episodes)} episodes to '{file_path}'.")

def load_episodes_from_csv(file_path):
    """
    Load episodes from a CSV file.

    :param file_path: Path to the CSV file.
    :return: List of episode titles.
    """
    episodes = []
    with open(file_path, mode='r', encoding='utf-8') as file:
        reader = csv.DictReader(file)
        for row in reader:
            episodes.append(row["Title"])
    print(f"Loaded {len(episodes)} episodes from '{file_path}'.")
    return episodes

def remove_holiday_content_from_playlist(plex, playlist_name, csv_file_path=None, holiday_items=None):
    """
    Remove holiday-themed content from a given playlist.

    :param plex: Plex server connection object.
    :param playlist_name: Name of the playlist to modify.
    :param csv_file_path: Path to the CSV file with episode titles.
    :param holiday_items: List of holiday-themed items to remove.
    """
    playlist = plex.playlist(playlist_name)
    if not playlist:
        print(f"Playlist '{playlist_name}' not found.")
        return

    if csv_file_path:
        episode_titles = load_episodes_from_csv(csv_file_path)
        items_to_remove = [item for item in playlist.items() if item.title in episode_titles]
    else:
        items_to_remove = [item for item in playlist.items() if item in holiday_items]

    for item in items_to_remove:
        playlist.removeItem(item)
    print(f"Removed {len(items_to_remove)} items from playlist '{playlist_name}'.")
def scan_holiday_content(plex, keywords=None, omdb_api_key=None):
    """
    Scan the Plex library for holiday-themed movies or TV show episodes.

    :param plex: Plex server connection object.
    :param keywords: List of keywords to identify holiday content.
    :param omdb_api_key: OMDB API key for additional movie checks.
    :return: List of holiday-themed items.
    """
    if keywords is None:
        keywords = ["Christmas", "Holiday", "Santa", "New Year", "Winter", "Noel"]

    holiday_items = []
    for section in plex.library.sections():
        if section.type in ["movie", "show"]:
            for item in section.all():
                if section.type == "movie":
                    # Check title and summary for keywords
                    if any(re.search(rf"\b{kw}\b", item.title, re.IGNORECASE) or
                           re.search(rf"\b{kw}\b", item.summary or "", re.IGNORECASE) for kw in keywords):
                        holiday_items.append(item)
                    elif omdb_api_key:  # Check OMDB API if keywords not found
                        omdb_url = f"http://www.omdbapi.com/?apikey={omdb_api_key}&t={item.title}"
                        response = requests.get(omdb_url)
                        if response.status_code == 200:
                            data = response.json()
                            if "Plot" in data and any(kw.lower() in data["Plot"].lower() for kw in keywords):
                                holiday_items.append(item)
                elif section.type == "show":
                    for episode in item.episodes():
                        if any(re.search(rf"\b{kw}\b", episode.title, re.IGNORECASE) or
                               re.search(rf"\b{kw}\b", episode.summary or "", re.IGNORECASE) for kw in keywords):
                            holiday_items.append(episode)
    return holiday_items
import os
import shutil
from plexapi.myplex import MyPlexAccount

def get_drive_size():
    """Prompt the user for the size of the drive in GB."""
    while True:
        try:
            size_gb = float(input("Enter the size of the drive (in GB): "))
            return size_gb * 1024 * 1024 * 1024  # Convert GB to bytes
        except ValueError:
            print("Invalid input. Please enter a numeric value.")

def get_folder_name():
    """Prompt the user for a folder name."""
    folder_name = input("Enter a name for the folder to store the content: ").strip()
    if not folder_name:
        print("Folder name cannot be empty.")
        return get_folder_name()
    return folder_name



def calculate_total_size(items):
    """Calculate the total size of the selected items."""
    total_size = 0
    for item in items:
        if hasattr(item, 'episodes'):  # Check if the item is a Show
            for episode in item.episodes():
                if episode.media:
                    for media in episode.media:
                        for part in media.parts:
                            total_size += part.size  # Use Plex API to get size
        elif item.media:  # For Movies
            for media in item.media:
                for part in media.parts:
                    total_size += part.size  # Use Plex API to get size
    return total_size

def move_content_to_folder(items, folder_path, max_size):
    """Move selected content to the specified folder."""
    used_size = 0
    os.makedirs(folder_path, exist_ok=True)
    for item in items:
        if item.media:
            for media in item.media:
                for part in media.parts:
                    file_path = part.file
                    file_size = os.path.getsize(file_path)
                    if used_size + file_size > max_size:
                        print("Drive size limit reached. Stopping move.")
                        return
                    dest_path = os.path.join(folder_path, os.path.basename(file_path))
                    shutil.copy(file_path, dest_path)
                    used_size += file_size
                    print(f"Moved: {file_path} -> {dest_path}")


def scan_holiday_content(plex, keywords=None):
    """
    Scan the Plex library for holiday-themed movies or TV show episodes.

    :param plex: Plex server connection object.
    :param keywords: List of keywords to identify holiday content.
    :return: List of holiday-themed items.
    """
    if keywords is None:
        keywords = ["Christmas", "Holiday", "Santa", "New Year", "Winter", "Noel"]

    holiday_items = []
    for section in plex.library.sections():
        if section.type in ["movie", "show"]:
            for item in section.all():
                if section.type == "movie":
                    if any(re.search(rf"\b{kw}\b", item.title, re.IGNORECASE) or
                           re.search(rf"\b{kw}\b", item.summary or "", re.IGNORECASE) for kw in keywords):
                        holiday_items.append(item)
                elif section.type == "show":
                    for episode in item.episodes():
                        if any(re.search(rf"\b{kw}\b", episode.title, re.IGNORECASE) or
                               re.search(rf"\b{kw}\b", episode.summary or "", re.IGNORECASE) for kw in keywords):
                            holiday_items.append(episode)
    return holiday_items


def remove_holiday_content_from_playlist(plex, playlist_name, holiday_items):
    """
    Remove holiday-themed content from a given playlist.

    :param plex: Plex server connection object.
    :param playlist_name: Name of the playlist to modify.
    :param holiday_items: List of holiday-themed items to remove.
    """
    playlist = plex.playlist(playlist_name)
    if not playlist:
        print(f"Playlist '{playlist_name}' not found.")
        return

    items_to_remove = [item for item in playlist.items() if item in holiday_items]
    for item in items_to_remove:
        playlist.removeItem(item)
    print(f"Removed {len(items_to_remove)} holiday-themed items from playlist '{playlist_name}'.")

def scan_holiday_episodes(plex, date_range=14):
    """
    Scan for TV show episodes aired around specific dates.

    :param plex: Plex server connection object.
    :param date_range: Number of days before and after the base dates to include.
    :return: List of matching episodes.
    """
    current_year = datetime.now().year
    base_dates = []
    for year in range(1940, current_year + 1):
        base_dates.append(datetime(year, 12, 25).date())  # Christmas
        base_dates.append(datetime(year, 10, 31).date())  # Halloween

    matching_episodes = []
    for section in plex.library.sections():
        if section.type == "show":
            for show in section.all():
                for episode in show.episodes():
                    if episode.originallyAvailableAt:
                        air_date = episode.originallyAvailableAt.date()
                        for base_date in base_dates:
                            if base_date - timedelta(days=date_range) <= air_date <= base_date + timedelta(days=date_range):
                                matching_episodes.append((show.title, episode))

    # Interactive selection
    selected_episodes = []
    for show_title, episode in matching_episodes:
        print(f"Show: {show_title}, Title: {episode.title}, Air Date: {episode.originallyAvailableAt}")
        user_input = input("Include this episode? (y/n): ").strip().lower()
        if user_input == 'y':
            selected_episodes.append(episode)

    return selected_episodes
def trello_request(method, url, params=None, json=None, headers=None, max_retries=3, backoff_factor=1.5, timeout=TRELLO_DEFAULT_TIMEOUT):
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
            wait = int(retry_after) if retry_after else int(backoff_factor ** attempt)
            if attempt >= max_retries:
                raise RuntimeError(f"Trello rate limited (429). Last response headers: {resp.headers}")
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

        return resp

def get_cached_plex_connector():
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

def build_plex_connector(max_retries=3, backoff_factor=1.5, timeout=10):
    attempt = 0
    while attempt < max_retries:
        attempt += 1
        try:
            account = MyPlexAccount("builderofthefuture@gmail.com", "2022Rareear97!")
            plex = account.resource("Voyager").connect(timeout=timeout)
            _ = plex.library.sections()
            return plex
        except requests.exceptions.ConnectionError as e:
            if attempt >= max_retries:
                raise
            wait = int(backoff_factor ** attempt)
            time.sleep(wait)
        except requests.exceptions.Timeout as e:
            if attempt >= max_retries:
                raise
            wait = int(backoff_factor ** attempt)
            time.sleep(wait)
        except Exception as e:
            if attempt >= max_retries:
                raise
            wait = int(backoff_factor ** attempt)
            time.sleep(wait)
    raise RuntimeError("Failed to connect to Plex after all retries")

import requests
import csv

def scan_unmatched_episodes(plex, tmdb_api_key, report_file="unmatched_episodes_report.csv"):
    """
    Scan unmatched episodes of matched TV shows in Plex and compare them to TMDB.

    :param plex: Plex server connection object.
    :param tmdb_api_key: TMDB API key for external database comparison.
    :param report_file: Path to save the report CSV file.
    """
    unmatched_episodes = []

    # Iterate through TV shows in Plex
    for section in plex.library.sections():
        if section.type == "show":
            for show in section.all():
                if show.guid:  # Ensure the show is matched in Plex
                    for episode in show.episodes():
                        # Check if the episode is unmatched based on guid and metadata
                        if episode.guid.startswith("local://") or not episode.originallyAvailableAt:
                            unmatched_episodes.append({
                                "show_title": show.title,
                                "season": episode.seasonNumber,
                                "episode": episode.index,
                                "episode_title": episode.title,
                                "file_path": episode.media[0].parts[0].file if episode.media else None
                            })

    # Check if unmatched episodes were found
    if not unmatched_episodes:
        print("No unmatched episodes found.")
        return

    # Compare unmatched episodes with TMDB
    report_data = []
    for ep in unmatched_episodes:
        tmdb_url = f"https://api.themoviedb.org/3/search/tv?api_key={tmdb_api_key}&query={ep['show_title']}"
        response = requests.get(tmdb_url)
        if response.status_code == 200:
            data = response.json()
            if data["results"]:
                # Find the best match for the show
                show_id = data["results"][0]["id"]
                season_url = f"https://api.themoviedb.org/3/tv/{show_id}/season/{ep['season']}?api_key={tmdb_api_key}"
                season_response = requests.get(season_url)
                if season_response.status_code == 200:
                    season_data = season_response.json()
                    for tmdb_episode in season_data.get("episodes", []):
                        if tmdb_episode["episode_number"] == ep["episode"]:
                            ep["tmdb_title"] = tmdb_episode["name"]
                            ep["tmdb_air_date"] = tmdb_episode["air_date"]
                            break
        report_data.append(ep)

    # Save the report to a CSV file
    with open(report_file, mode="w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=["show_title", "season", "episode", "episode_title", "file_path", "tmdb_title", "tmdb_air_date"])
        writer.writeheader()
        writer.writerows(report_data)

    print(f"Report saved to '{report_file}'. Review and fix unmatched episodes manually.")
#if __name__ == "__main__":
    # Example usage of the project
 #   plex = get_cached_plex_connector()
  #  if plex:
   #     print("Connected to Plex successfully.")
    #else:
     #   print("Failed to connect to Plex.")
   # my_holiday_eps = scan_holiday_episodes(plex)
    #save_episodes_to_csv(my_holiday_eps, "holiday_episodes.csv")
    #scan_unmatched_episodes(plex, tmdb_api_key=TMDB_API_KEY)

import os
from plexapi.myplex import MyPlexAccount

def get_drive_size():
    """Prompt the user for the size of the drive in GB."""
    while True:
        try:
            size_gb = float(input("Enter the size of the drive (in GB): "))
            return size_gb * 1024 * 1024 * 1024  # Convert GB to bytes
        except ValueError:
            print("Invalid input. Please enter a numeric value.")


def get_file_name():
    """Prompt the user for a file name and directory."""
    file_name = input("Enter a name for the text file to store the content: ").strip()
    if not file_name:
        print("File name cannot be empty.")
        return get_file_name()

    directory = "C:\\Users\\mjgro\\Desktop\\lists"#input("Enter the directory to save the file (e.g., C:\\Users\\YourName\\Documents): ").strip()
    if not os.path.isdir(directory):
        print("Invalid directory. Please enter a valid directory.")
        return get_file_name()

    return os.path.join(directory, file_name)


def search_plex_for_content(plex, ideas):
    """Search the Plex library for content matching the user's ideas."""
    matching_items = []
    for section in plex.library.sections():
        for item in section.all():
            # Check if any idea matches the title
            title_match = any(idea.lower() in item.title.lower() for idea in ideas)

            # Check if any idea matches the genres
            genre_match = any(
                idea.lower() in genre.tag.lower()
                for genre in (item.genres or [])
                for idea in ideas
            )

            if title_match or genre_match:
                matching_items.append(item)
    return matching_items

def save_content_to_file(items, file_path, max_size):
    """Save approved content to a text file using Plex API for file sizes."""
    used_size = 0
    with open(file_path, "w", encoding="utf-8") as file:
        for item in items:
            if hasattr(item, 'episodes'):  # Handle Shows
                total_show_size = 0
                for episode in item.episodes():
                    if episode.media:
                        for media in episode.media:
                            for part in media.parts:
                                file_size = part.size
                                if file_size is not None:
                                    total_show_size += file_size

                remaining_space = (max_size - used_size) / (1024 * 1024 * 1024)
                print(f"Show: {item.title}, Total Size: {total_show_size / (1024 * 1024):.2f} MB")
                print(f"Remaining Space: {remaining_space:.2f} GB")
                user_input = input("Approve this show? (y/n): ").strip().lower()
                if user_input == "y" and used_size + total_show_size <= max_size:
                    file.write(f"{item.title}\n")
                    used_size += total_show_size
                    print(f"Added: {item.title}")
                elif used_size + total_show_size > max_size:
                    print("Drive size limit reached. Skipping this show.")
            elif item.media:  # Handle Movies
                for media in item.media:
                    for part in media.parts:
                        file_size = part.size
                        if file_size is None:
                            print(f"File size unavailable for: {item.title}. Skipping.")
                            continue
                        remaining_space = (max_size - used_size) / (1024 * 1024 * 1024)
                        print(f"Title: {item.title}, Size: {file_size / (1024 * 1024):.2f} MB")
                        print(f"Remaining Space: {remaining_space:.2f} GB")
                        user_input = input("Approve this item? (y/n): ").strip().lower()
                        if user_input == "y":
                            file.write(f"{item.title}\n")
                            used_size += file_size
                            print(f"Added: {item.title}")
                        if used_size >= max_size:
                            print("Drive size limit reached. Stopping.")
                            return
def get_all_genres(plex):
    """Retrieve all unique genres from the Plex library."""
    genres = set()
    for section in plex.library.sections():
        for item in section.all():
            if item.genres:
                genres.update(genre.tag for genre in item.genres)
    return sorted(genres)


def main():
    # Connect to Plex
    plex = get_cached_plex_connector()
    if not plex:
        print("Failed to connect to Plex.")
        return
    # Example usage:
    plex = get_cached_plex_connector()
    if plex:
        genres = get_all_genres(plex)
        print("Available genres in Plex:")
        for genre in genres:
            print(genre)
    # Get user input
    drive_size = get_drive_size()
    content_ideas = input("Enter a few ideas for content to add (e.g., keywords, genres, titles): ").split(",")
    file_name = get_file_name()

    # Search for content
    matching_items = search_plex_for_content(plex, content_ideas)
    if not matching_items:
        print("No matching content found.")
        return

    # Save approved content to file
    save_content_to_file(matching_items, file_name, drive_size)

if __name__ == "__main__":
    main()


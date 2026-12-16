"""Rank and copy Plex content to a selected drive using a local Ollama 7B model."""

from __future__ import annotations

import difflib
import json
import os
import re
import shutil
import sys
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from datetime import datetime
from pathlib import Path
from typing import Iterable, Sequence

import requests

try:
    from plexapi.server import PlexServer
except ImportError:
    PlexServer = None


OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "qwen2.5:7b")
CHUNK_SIZE = int(os.environ.get("AI_SMARTS_CHUNK_SIZE", "20"))
REFINE_SIZE = int(os.environ.get("AI_SMARTS_REFINE_SIZE", "30"))


def item_text(item: object) -> str:
    """Return searchable metadata for ranking."""
    title = content_title(item)
    year = getattr(item, "year", None)
    summary = getattr(item, "summary", "") or ""
    genres = getattr(item, "genres", []) or []
    genre_names = ", ".join(getattr(genre, "tag", str(genre)) for genre in genres)
    return f"{title} ({year}) - {genre_names} - {summary[:300]}".strip()


def content_title(item: object) -> str:
    if isinstance(item, str):
        return item
    title = getattr(item, "title", None)
    return str(title) if title is not None else str(item)


def ollama_rank(description: str, items: Sequence[object], limit: int) -> list[object]:
    """Ask Ollama for a relevance ranking and return only known candidate objects."""
    candidates = [(str(index), item_text(item)) for index, item in enumerate(items)]
    prompt = (
        "Rank the following movies and shows for this user description:\n"
        f"{description}\n\n"
        "Candidates:\n"
        + "\n".join(f"{index}: {text}" for index, text in candidates)
        + "\n\nReturn a JSON object in exactly this format:\n"
        '{"titles": ["exact candidate title"]}\n'
        f"Include at most {limit} candidates, ordered from most relevant to least relevant."
    )

    try:
        response = requests.post(
            f"{OLLAMA_URL.rstrip('/')}/api/generate",
            json={
                "model": OLLAMA_MODEL,
                "prompt": prompt,
                "stream": False,
                "format": "json",
                "options": {"temperature": 0.2},
            },
            timeout=180,
        )
        response.raise_for_status()
        payload = json.loads(response.json().get("response", "{}"))
        ranked_names = payload.get("titles", []) if isinstance(payload, dict) else []
    except (requests.RequestException, json.JSONDecodeError, ValueError):
        ranked_names = []

    if not ranked_names:
        return fallback_rank(description, items, limit)

    ranked: list[object] = []
    used: set[int] = set()
    for name in ranked_names:
        best_index = -1
        best_score = -1.0
        for index, item in enumerate(items):
            if index in used:
                continue
            title = content_title(item)
            score = difflib.SequenceMatcher(None, str(name).lower(), title.lower()).ratio()
            if score > best_score:
                best_index = index
                best_score = score
        if best_index >= 0 and best_score >= 0.45:
            used.add(best_index)
            ranked.append(items[best_index])

    if len(ranked) < limit:
        ranked_ids = {id(item) for item in ranked}
        for item in fallback_rank(description, items, limit):
            if id(item) not in ranked_ids:
                ranked.append(item)
            if len(ranked) >= limit:
                break
    return ranked[:limit]


def fallback_rank(description: str, items: Sequence[object], limit: int) -> list[object]:
    """Use local text similarity if Ollama is unavailable."""
    query = description.lower()
    scored = []
    for item in items:
        text = item_text(item).lower()
        score = difflib.SequenceMatcher(None, query, text).ratio()
        for word in re.findall(r"[a-z0-9]+", query):
            if word in text:
                score += 0.08
        scored.append((score, item))
    scored.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in scored[:limit]]


def rank_candidates(description: str, items: Sequence[object]) -> list[object]:
    """Rank all candidates by chunk, then refine the surviving shortlist."""
    if not items:
        return []

    survivors: list[object] = []
    chunk_keep = max(5, min(CHUNK_SIZE, REFINE_SIZE))
    for offset in range(0, len(items), CHUNK_SIZE):
        chunk = items[offset:offset + CHUNK_SIZE]
        survivors.extend(ollama_rank(description, chunk, chunk_keep))

    return ollama_rank(description, survivors[:REFINE_SIZE], REFINE_SIZE)


def get_plex_server() -> object | None:
    """Connect using direct PlexServer settings or environment credentials."""
    if PlexServer is None:
        return None

    url = os.environ.get("PLEX_URL")
    token = os.environ.get("PLEX_TOKEN")
    if url and token:
        try:
            return PlexServer(url, token)
        except Exception:
            return None
    return None


def find_plex_items(plex: object, initial_titles: Iterable[str]) -> list[object]:
    """Resolve one or more Plex items for each initially suggested title."""
    items: list[object] = []
    seen: set[str] = set()
    sections = plex.library.sections()

    for title in initial_titles:
        title = title.strip()
        if not title:
            continue
        matches: list[object] = []
        for section in sections:
            if section.type not in ("movie", "show"):
                continue
            try:
                matches.extend(section.search(title=title))
            except Exception:
                continue

        if not matches:
            continue
        for match in matches:
            key = f"{getattr(match, 'title', '')}|{getattr(match, 'year', '')}"
            if key not in seen:
                seen.add(key)
                items.append(match)
    return items


def collect_library(plex: object) -> list[object]:
    items: list[object] = []
    for section in plex.library.sections():
        if section.type in ("movie", "show"):
            items.extend(section.all())
    return items


def item_size(item: object) -> tuple[int, list[str]]:
    """Get all local file sizes and paths exposed by Plex."""
    total = 0
    paths: list[str] = []

    media_groups = getattr(item, "episodes", None)
    if callable(media_groups):
        media_items = media_groups()
    else:
        media_items = [item]

    for media_item in media_items:
        for media in getattr(media_item, "media", []) or []:
            for part in getattr(media, "parts", []) or []:
                size = getattr(part, "size", None)
                if size is not None:
                    try:
                        total += int(size)
                    except (TypeError, ValueError):
                        pass
                path = getattr(part, "file", None)
                if path:
                    paths.append(path)
    return total, paths


def greedy_fill(ranked: Sequence[object], capacity_bytes: int) -> list[dict]:
    """Fill capacity in ranked order. Unknown sizes are treated as available."""
    selected: list[dict] = []
    used = 0
    for item in ranked:
        size, paths = item_size(item)
        if size > 0 and used + size > capacity_bytes:
            continue
        selected.append({
            "item": item,
            "title": content_title(item),
            "size": size,
            "paths": paths,
        })
        used += size
    return selected


def candidate_paths_for_removal(item: object) -> list[str]:
    _, paths = item_size(item)
    return paths


def copy_selected(selected: Sequence[dict], destination: str) -> list[str]:
    """Copy selected Plex media files into Movies or Shows folders."""
    destination_root = Path(destination).expanduser()
    destination_root.mkdir(parents=True, exist_ok=True)
    copied: list[str] = []

    for entry in selected:
        item = entry["item"]
        kind = "Shows" if callable(getattr(item, "episodes", None)) else "Movies"
        item_dir = destination_root / kind / re.sub(r'[<>:"/\\|?*]', "_", entry["title"])
        item_dir.mkdir(parents=True, exist_ok=True)

        for source_name in entry["paths"]:
            source = Path(source_name)
            if not source.is_file():
                continue
            target = item_dir / source.name
            if target.exists():
                target = item_dir / f"{source.stem}-{datetime.now().strftime('%H%M%S')}{source.suffix}"
            shutil.copy2(source, target)
            copied.append(str(target))
    return copied


def save_session_log(initial: Sequence[str], description: str, final_items: Sequence[dict]) -> str:
    """Write a timestamped JSON audit file in a separate folder."""
    log_dir = Path(__file__).resolve().parent / "AI_Smarts_logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    path = log_dir / f"{timestamp}.json"
    payload = {
        "timestamp": timestamp,
        "initial_suggestions": list(initial),
        "user_description": description,
        "final_items": [
            {"title": entry["title"], "size_bytes": entry["size"], "paths": entry["paths"]}
            for entry in final_items
        ],
    }
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return str(path)


class AI_SmartsUI:
    def __init__(self) -> None:
        self.root = tk.Tk()
        self.root.title("Plex AI Smarts")
        self.root.geometry("760x620")
        self.selected_checkboxes: dict[str, tk.BooleanVar] = {}
        self.final_entries: list[dict] = []
        self.initial_titles: list[str] = []
        self.description = ""
        self.destination_path = ""
        self.plex = get_plex_server()
        self._build_first_screen()

    def _build_first_screen(self) -> None:
        for child in self.root.winfo_children():
            child.destroy()

        frame = ttk.Frame(self.root, padding=16)
        frame.pack(fill="both", expand=True)

        ttk.Label(frame, text="Initial suggestions (one per line)").pack(anchor="w")
        self.initial_text = tk.Text(frame, height=10)
        self.initial_text.pack(fill="x")

        ttk.Label(frame, text="User description").pack(anchor="w", pady=(10, 0))
        self.description_text = tk.Text(frame, height=5)
        self.description_text.pack(fill="x")

        row = ttk.Frame(frame)
        row.pack(fill="x", pady=(12, 0))
        ttk.Label(row, text="Drive size (GB):").pack(side="left")
        self.drive_size_entry = ttk.Entry(row, width=12)
        self.drive_size_entry.pack(side="left", padx=(8, 16))

        ttk.Label(row, text="Ollama model:").pack(side="left")
        ttk.Label(row, text=OLLAMA_MODEL).pack(side="left", padx=(8, 0))

        destination_row = ttk.Frame(frame)
        destination_row.pack(fill="x", pady=(12, 0))
        ttk.Label(destination_row, text="Destination:").pack(side="left")
        self.destination_entry = ttk.Entry(destination_row)
        self.destination_entry.pack(side="left", fill="x", expand=True, padx=(8, 8))
        ttk.Button(destination_row, text="Browse", command=self._browse_destination).pack(side="left")

        status = "Plex connected" if self.plex else "Plex unavailable; Ollama ranking only"
        ttk.Label(frame, text=status).pack(anchor="w", pady=(10, 0))
        ttk.Button(frame, text="Rank and fill drive", command=self._rank_and_fill).pack(pady=18)

    def _browse_destination(self) -> None:
        path = filedialog.askdirectory(title="Select destination drive")
        if path:
            self.destination_entry.delete(0, "end")
            self.destination_entry.insert(0, path)

    def _rank_and_fill(self) -> None:
        text = self.initial_text.get("1.0", "end").strip()
        self.initial_titles = [line.strip() for line in text.splitlines() if line.strip()]
        self.description = self.description_text.get("1.0", "end").strip()
        destination = self.destination_entry.get().strip()

        if not self.initial_titles:
            messagebox.showerror("Missing suggestions", "Enter at least one initial suggestion.")
            return
        if not self.description:
            messagebox.showerror("Missing description", "Enter a user description.")
            return
        if not destination:
            messagebox.showerror("Missing destination", "Select a destination drive.")
            return
        self.destination_path = destination

        try:
            drive_gb = float(self.drive_size_entry.get())
            if drive_gb <= 0:
                raise ValueError
            capacity = int(drive_gb * 1024 ** 3)
        except ValueError:
            messagebox.showerror("Invalid size", "Enter a positive numeric drive size.")
            return

        if self.plex:
            items = find_plex_items(self.plex, self.initial_titles)
            if not items:
                items = [
                    title for title in self.initial_titles
                    if isinstance(title, str)
                ]
        else:
            items = list(self.initial_titles)

        ranked = rank_candidates(self.description, items)
        if not ranked:
            messagebox.showinfo("No matches", "No relevant movies or shows were found.")
            return

        self.final_entries = greedy_fill(ranked, capacity)
        self._build_approval_screen(capacity)

    def _build_approval_screen(self, capacity: int) -> None:
        for child in self.root.winfo_children():
            child.destroy()

        frame = ttk.Frame(self.root, padding=16)
        frame.pack(fill="both", expand=True)

        ttk.Label(frame, text="Approve final selection", font=("TkDefaultFont", 14, "bold")).pack(anchor="w")
        used = sum(entry["size"] for entry in self.final_entries)
        ttk.Label(
            frame,
            text=f"Greedy selection: {len(self.final_entries)} items, "
                 f"{used / 1024 ** 3:.2f} GB of {capacity / 1024 ** 3:.2f} GB",
        ).pack(anchor="w", pady=(4, 10))

        list_frame = ttk.Frame(frame)
        list_frame.pack(fill="both", expand=True)

        canvas = tk.Canvas(list_frame)
        scrollbar = ttk.Scrollbar(list_frame, orient="vertical", command=canvas.yview)
        content = ttk.Frame(canvas)
        content.bind("<Configure>", lambda event: canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.create_window((0, 0), window=content, anchor="nw")
        canvas.configure(yscrollcommand=scrollbar.set)
        canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        self.selected_checkboxes = {}
        for entry in self.final_entries:
            var = tk.BooleanVar(value=True)
            self.selected_checkboxes[entry["title"]] = var
            size = entry["size"]
            size_text = f"{size / 1024 ** 3:.2f} GB" if size else "size unavailable"
            ttk.Checkbutton(content, text=f"{entry['title']}  —  {size_text}", variable=var).pack(anchor="w", pady=3)

        ttk.Button(frame, text="Copy approved items", command=self._copy_approved).pack(pady=12)

    def _copy_approved(self) -> None:
        approved = [
            entry for entry in self.final_entries
            if self.selected_checkboxes.get(entry["title"], tk.BooleanVar(value=False)).get()
        ]
        try:
            copied = copy_selected(approved, self.destination_path)
        except Exception as exc:
            messagebox.showerror("Copy failed", str(exc))
            return

        log_path = save_session_log(self.initial_titles, self.description, approved)
        messagebox.showinfo(
            "Complete",
            f"Copied {len(copied)} files.\nFinal list saved to:\n{log_path}",
        )

    def run(self) -> None:
        self.root.mainloop()


def main() -> None:
    if "tkinter" not in sys.modules and "tkinter" not in sys.builtin_module_names:
        raise RuntimeError("Tkinter is required")
    AI_SmartsUI().run()


if __name__ == "__main__":
    main()

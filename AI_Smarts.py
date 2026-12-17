"""Rank and copy Plex content to a selected drive using a local Ollama 7B model."""

from __future__ import annotations

import difflib
import json
import os
import re
import sys
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk
from datetime import datetime
from pathlib import Path
from typing import Sequence

import requests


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


def ollama_rank(
    description: str,
    items: Sequence[object],
    limit: int,
    initial_suggestions: Sequence[str] = (),
    accepted_titles: Sequence[str] = (),
    rejected_titles: Sequence[str] = (),
) -> list[object]:
    """Ask Ollama for a relevance ranking and return only known candidate objects."""
    candidates = [(str(index), item_text(item)) for index, item in enumerate(items)]
    suggestion_context = ", ".join(initial_suggestions) or "None provided"
    accepted_context = ", ".join(accepted_titles) or "None yet"
    rejected_context = ", ".join(rejected_titles) or "None"
    prompt = (
        "Rank the following movies and shows for this user description:\n"
        f"{description}\n\n"
        "The user's initial suggestions are examples of their interests, not a limit "
        "on what may be recommended:\n"
        f"{suggestion_context}\n"
        "Current titles the user accepted; use these as positive examples:\n"
        f"{accepted_context}\n"
        "Titles the user rejected; do not recommend these or close substitutes:\n"
        f"{rejected_context}\n"
        "Recommend only fresh titles not present in the accepted or rejected lists. "
        "Honor every explicit exclusion in the user's description.\n\n"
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
        return fallback_rank(
            description,
            items,
            limit,
            initial_suggestions,
            accepted_titles,
        )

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
        for item in fallback_rank(
            description,
            items,
            limit,
            initial_suggestions,
            accepted_titles,
        ):
            if id(item) not in ranked_ids:
                ranked.append(item)
            if len(ranked) >= limit:
                break
    return ranked[:limit]


def fallback_rank(
    description: str,
    items: Sequence[object],
    limit: int,
    initial_suggestions: Sequence[str] = (),
    accepted_titles: Sequence[str] = (),
) -> list[object]:
    """Use local text similarity if Ollama is unavailable."""
    query = f"{description} {' '.join(initial_suggestions)} {' '.join(accepted_titles)}".lower()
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


def rank_candidates(
    description: str,
    items: Sequence[object],
    initial_suggestions: Sequence[str] = (),
    accepted_titles: Sequence[str] = (),
    rejected_titles: Sequence[str] = (),
) -> list[object]:
    """Rank the full library in chunks, then repeatedly refine the shortlist."""
    if not items:
        return []

    chunk_size = max(1, CHUNK_SIZE)
    refine_size = max(1, REFINE_SIZE)
    chunk_keep = min(5, refine_size)
    survivors: list[object] = []
    for offset in range(0, len(items), chunk_size):
        chunk = items[offset:offset + chunk_size]
        survivors.extend(
            ollama_rank(
                description,
                chunk,
                chunk_keep,
                initial_suggestions,
                accepted_titles,
                rejected_titles,
            )
        )

    while len(survivors) > refine_size:
        refined: list[object] = []
        for offset in range(0, len(survivors), chunk_size):
            chunk = survivors[offset:offset + chunk_size]
            refined.extend(
                ollama_rank(
                    description,
                    chunk,
                    chunk_keep,
                    initial_suggestions,
                    accepted_titles,
                    rejected_titles,
                )
            )
        if len(refined) >= len(survivors):
            break
        survivors = refined

    return ollama_rank(
        description,
        survivors,
        min(refine_size, len(survivors)),
        initial_suggestions,
        accepted_titles,
        rejected_titles,
    )


def get_plex_server() -> object:
    """Use the account-based Plex connection that is already used by main23."""
    from main23 import build_plex_connector

    return build_plex_connector()


def collect_library(plex: object) -> list[object]:
    """Collect all available movies and shows from the connected Plex libraries."""
    items: list[object] = []
    seen: set[str] = set()
    sections = plex.library.sections()
    for section in sections:
        if section.type not in ("movie", "show"):
            continue
        for item in section.all():
            key = str(getattr(item, "ratingKey", None) or (
                f"{section.type}|{content_title(item)}|{getattr(item, 'year', '')}"
            ))
            if key not in seen:
                seen.add(key)
                items.append(item)
    return items


def match_initial_suggestions(
    items: Sequence[object],
    suggestions: Sequence[str],
) -> tuple[list[object], list[str]]:
    """Resolve each entered title to a library item, preserving entry order."""
    matched: list[object] = []
    unmatched: list[str] = []
    seen: set[str] = set()

    for suggestion in suggestions:
        title = suggestion.strip()
        year_match = re.search(r"\((\d{4})\)\s*$", title)
        requested_year = year_match.group(1) if year_match else None
        title_without_year = re.sub(r"\s*\(\d{4}\)\s*$", "", title).strip()
        normalized = title_without_year.casefold()

        match = next(
            (
                item for item in items
                if content_title(item).casefold() == normalized
                and (
                    requested_year is None
                    or str(getattr(item, "year", "")) == requested_year
                )
            ),
            None,
        )
        if match is None:
            unmatched.append(suggestion)
            continue

        key = item_key(match)
        if key not in seen:
            seen.add(key)
            matched.append(match)

    return matched, unmatched


def item_key(item: object) -> str:
    """Return a stable identity for a Plex item and its UI selection."""
    rating_key = getattr(item, "ratingKey", None)
    if rating_key is not None:
        return str(rating_key)
    kind = "show" if callable(getattr(item, "episodes", None)) else "movie"
    return f"{kind}|{content_title(item)}|{getattr(item, 'year', '')}"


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


def build_final_entries(initial_items: Sequence[object], ranked: Sequence[object]) -> list[dict]:
    """Include required initial titles followed by every AI-ranked recommendation."""
    entries: list[dict] = []
    seen: set[str] = set()

    def add_items(items: Sequence[object], required: bool) -> None:
        for item in items:
            key = item_key(item)
            if key in seen:
                continue
            seen.add(key)
            size, paths = item_size(item)
            entries.append({
                "item": item,
                "title": content_title(item),
                "key": key,
                "size": size,
                "paths": paths,
                "required": required,
            })

    add_items(initial_items, required=True)
    add_items(ranked, required=False)
    return entries


def candidate_paths_for_removal(item: object) -> list[str]:
    _, paths = item_size(item)
    return paths


def copy_selected(selected: Sequence[dict], destination: str) -> list[str]:
    """Download selected media from Plex into Movies or Shows folders."""
    destination_root = Path(destination).expanduser()
    destination_root.mkdir(parents=True, exist_ok=True)
    copied: list[str] = []

    for entry in selected:
        item = entry["item"]
        kind = "Shows" if callable(getattr(item, "episodes", None)) else "Movies"
        media_dir = destination_root / kind
        media_dir.mkdir(parents=True, exist_ok=True)
        download = getattr(item, "download", None)
        if not callable(download):
            raise RuntimeError(f"Plex item '{entry['title']}' cannot be downloaded.")

        if kind == "Shows":
            downloaded = download(
                savepath=str(media_dir),
                keep_original_name=False,
                subfolders=False,
            )
        else:
            downloaded = download(
                savepath=str(media_dir),
                keep_original_name=False,
            )
        if not downloaded:
            raise RuntimeError(f"Plex returned no downloaded files for '{entry['title']}'.")
        copied.extend(str(path) for path in downloaded)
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
        self.selected_checkboxes: list[tk.BooleanVar] = []
        self.final_entries: list[dict] = []
        self.initial_titles: list[str] = []
        self.initial_items: list[object] = []
        self.library_items: list[object] = []
        self.rejected_item_keys: set[str] = set()
        self.rejected_titles: list[str] = []
        self.capacity_bytes = 0
        self.description = ""
        self.destination_path = ""
        self.plex = None
        self._build_first_screen()
        self._connect_plex(show_errors=True)

    def _build_first_screen(self) -> None:
        for child in self.root.winfo_children():
            child.destroy()

        frame = ttk.Frame(self.root, padding=16)
        frame.pack(fill="both", expand=True)

        ttk.Label(frame, text="Initial suggestions or examples (one per line)").pack(anchor="w")
        self.initial_text = tk.Text(frame, height=10)
        self.initial_text.pack(fill="x")

        ttk.Label(frame, text="User description (what kinds of movies and shows should it find?)").pack(anchor="w", pady=(10, 0))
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

        self.plex_status = ttk.Label(frame, text="Plex not connected")
        self.plex_status.pack(anchor="w", pady=(10, 0))
        self.search_status = ttk.Label(frame, text="")
        self.search_status.pack(anchor="w", pady=(4, 0))
        ttk.Button(frame, text="Reconnect to Plex", command=self._connect_plex).pack()
        ttk.Button(frame, text="Rank and fill drive", command=self._rank_and_fill).pack(pady=18)

    def _connect_plex(self, show_errors: bool = True) -> None:
        try:
            self.plex = get_plex_server()
            library_count = len(self.plex.library.sections())
            server_name = getattr(self.plex, "friendlyName", "Plex server")
            self.plex_status.configure(
                text=f"Connected to {server_name} ({library_count} libraries)"
            )
        except Exception as exc:
            self.plex = None
            message = (
                "Could not connect to the configured Plex account/server using "
                "the account-based Voyager connection from main23.py.\n\n"
                f"Details: {exc}"
            )
            self.plex_status.configure(text="Plex connection failed; see the startup error for details.")
            if show_errors:
                messagebox.showerror("Plex connection failed", message)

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
        if not self.plex:
            messagebox.showerror(
                "Plex is not connected",
                "Connect to Plex before ranking so candidates and file sizes come from your library.",
            )
            return

        try:
            drive_gb = float(self.drive_size_entry.get())
            if drive_gb <= 0:
                raise ValueError
            capacity = int(drive_gb * 1024 ** 3)
        except ValueError:
            messagebox.showerror("Invalid size", "Enter a positive numeric drive size.")
            return

        try:
            self.search_status.configure(text="Loading all movies and shows from Plex...")
            self.root.update_idletasks()
            items = collect_library(self.plex)
        except Exception as exc:
            self.search_status.configure(text="")
            messagebox.showerror("Plex library loading failed", str(exc))
            return
        if not items:
            self.search_status.configure(text="")
            messagebox.showinfo(
                "No available content",
                "No movies or shows were found in the connected Plex libraries.",
            )
            return

        self.search_status.configure(
            text=f"Ranking {len(items)} Plex movies and shows; this may take a while..."
        )
        self.root.update_idletasks()
        self.library_items = items
        self.initial_items, unmatched = match_initial_suggestions(items, self.initial_titles)
        if unmatched:
            messagebox.showerror(
                "Initial titles not found",
                "These initial titles were not found in Plex and cannot be included:\n\n"
                + "\n".join(unmatched),
            )
            return

        ranked = rank_candidates(self.description, items, self.initial_titles)
        if not ranked:
            self.search_status.configure(text="")
            messagebox.showinfo("No matches", "No relevant movies or shows were found.")
            return

        self.capacity_bytes = capacity
        self.rejected_item_keys.clear()
        self.rejected_titles.clear()
        self.final_entries = build_final_entries(self.initial_items, ranked)
        self.search_status.configure(text="")
        self._build_approval_screen()

    def _build_approval_screen(self, previous_selections: dict[str, bool] | None = None) -> None:
        for child in self.root.winfo_children():
            child.destroy()

        frame = ttk.Frame(self.root, padding=16)
        frame.pack(fill="both", expand=True)

        ttk.Label(frame, text="Approve final selection", font=("TkDefaultFont", 14, "bold")).pack(anchor="w")
        initial_count = len(self.initial_items)
        ttk.Label(
            frame,
            text=f"{initial_count} required initial title(s), followed by "
                 f"{len(self.final_entries) - initial_count} AI recommendation(s).",
        ).pack(anchor="w", pady=(4, 2))
        self.selection_summary = ttk.Label(frame, text="")
        self.selection_summary.pack(anchor="w", pady=(0, 10))
        self.refinement_status = ttk.Label(frame, text="")
        self.refinement_status.pack(anchor="w")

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

        self.selected_checkboxes = []
        for index, entry in enumerate(self.final_entries):
            selected = (
                True if entry["required"]
                else (previous_selections or {}).get(entry["key"], True)
            )
            var = tk.BooleanVar(value=selected)
            self.selected_checkboxes.append(var)
            size = entry["size"]
            size_text = f"{size / 1024 ** 3:.2f} GB" if size else "size unavailable"
            label = f"{entry['title']}  —  {size_text}"
            if entry["required"]:
                label += "  (initial suggestion)"
            checkbutton = ttk.Checkbutton(
                content,
                text=label,
                variable=var,
                command=self._update_selection_summary,
            )
            if entry["required"]:
                checkbutton.state(["disabled"])
            checkbutton.pack(anchor="w", pady=3)

        buttons = ttk.Frame(frame)
        buttons.pack(pady=12)
        ttk.Button(
            buttons,
            text="Refine recommendations",
            command=self._refine_recommendations,
        ).pack(side="left", padx=6)
        ttk.Button(
            buttons,
            text="Copy approved items",
            command=self._copy_approved,
        ).pack(side="left", padx=6)
        self._update_selection_summary()

    def _update_selection_summary(self) -> None:
        selected_entries = [
            entry for index, entry in enumerate(self.final_entries)
            if self.selected_checkboxes[index].get()
        ]
        total_size = sum(entry["size"] for entry in selected_entries)
        unknown_count = sum(entry["size"] <= 0 for entry in selected_entries)
        capacity_gb = self.capacity_bytes / 1024 ** 3
        total_gb = total_size / 1024 ** 3
        if total_size > self.capacity_bytes:
            status = f" — OVER CAPACITY by {total_gb - capacity_gb:.2f} GB"
        else:
            status = f" — {capacity_gb - total_gb:.2f} GB remaining"
        unknown_note = f"; {unknown_count} size(s) unavailable" if unknown_count else ""
        self.selection_summary.configure(
            text=f"Selected: {len(selected_entries)} items, {total_gb:.2f} GB "
                 f"of {capacity_gb:.2f} GB{status}{unknown_note}"
        )

    def _refine_recommendations(self) -> None:
        refinement = simpledialog.askstring(
            "Refine recommendations",
            "What should change or be emphasized in the recommendations?",
            parent=self.root,
        )
        if not refinement or not refinement.strip():
            return

        kept_items: list[object] = []
        kept_keys: set[str] = set()
        accepted_titles: list[str] = []
        for index, entry in enumerate(self.final_entries):
            if self.selected_checkboxes[index].get():
                kept_items.append(entry["item"])
                kept_keys.add(entry["key"])
                accepted_titles.append(entry["title"])
            elif not entry["required"]:
                self.rejected_item_keys.add(entry["key"])
                if entry["title"] not in self.rejected_titles:
                    self.rejected_titles.append(entry["title"])

        updated_description = (
            f"{self.description}\nAdditional refinement: {refinement.strip()}"
        )
        excluded_keys = kept_keys | self.rejected_item_keys
        new_candidates = [
            item for item in self.library_items
            if item_key(item) not in excluded_keys
        ]
        if not new_candidates:
            self.final_entries = build_final_entries(self.initial_items, kept_items)
            self._build_approval_screen()
            messagebox.showinfo(
                "No new recommendations",
                "No additional Plex items remain after excluding the kept and rejected titles.",
            )
            return

        self.refinement_status.configure(text="Reranking Plex recommendations...")
        try:
            self.root.update_idletasks()
            ranked = rank_candidates(
                description=updated_description,
                items=new_candidates,
                initial_suggestions=self.initial_titles,
                accepted_titles=accepted_titles,
                rejected_titles=self.rejected_titles,
            )
        except Exception as exc:
            self.refinement_status.configure(text="")
            self.final_entries = build_final_entries(self.initial_items, kept_items)
            self._build_approval_screen()
            messagebox.showerror("Refinement failed", str(exc))
            return
        self.refinement_status.configure(text="")
        self.description = updated_description
        if not ranked:
            self.final_entries = build_final_entries(self.initial_items, kept_items)
            self._build_approval_screen()
            messagebox.showinfo(
                "No new recommendations",
                "No new matching titles were found. Kept selections remain in the list.",
            )
        else:
            self.final_entries = build_final_entries(
                self.initial_items,
                kept_items + ranked,
            )
            self._build_approval_screen()

    def _copy_approved(self) -> None:
        approved = [
            entry for index, entry in enumerate(self.final_entries)
            if self.selected_checkboxes[index].get()
        ]
        selected_size = sum(entry["size"] for entry in approved)
        if selected_size > self.capacity_bytes:
            proceed = messagebox.askyesno(
                "Selection exceeds capacity",
                f"The selected files total approximately {selected_size / 1024 ** 3:.2f} GB, "
                f"but the entered drive capacity is {self.capacity_bytes / 1024 ** 3:.2f} GB.\n\n"
                "Required initial suggestions alone may exceed the capacity. Continue downloading?",
            )
            if not proceed:
                return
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

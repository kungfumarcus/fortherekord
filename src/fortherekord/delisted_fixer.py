"""
--fix-spotify-delisted: replace delisted tracks in Liked Songs with their live copies.

When a label re-releases a track, Spotify delists the old ID but keeps it in Liked Songs,
and plays the new ID in its place (track relinking). The API's search and liked check
only know the new ID, so FTR sees the track as unliked. This swaps the like (and any FTR
match) to the live ID, but only when the live copy is certain:

- Relinked: Spotify itself says which ID it plays instead.
- Unplayable and not relinked: exactly one live, non-compilation copy with the same ISRC.

Everything else is reported and left untouched.
"""

import json
import re
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import click

from .config import get_config_path
from .mapping_cache import MappingCache
from .spotify_account import SpotifyAccount
from .spotify_library import SEARCH_MARKET


@dataclass
class Swap:
    """One delisted liked track and the live copy that replaces it."""

    old_id: str
    new_id: str
    name: str
    reason: str


def describe(track: Dict[str, Any]) -> str:
    """'Title - Artist, Artist [Album]'."""
    artists = ", ".join(a["name"] for a in track.get("artists", []))
    return f"{track.get('name')} - {artists} [{track.get('album', {}).get('name')}]"


def is_compilation_copy(track: Dict[str, Any]) -> bool:
    """A copy on a compilation or DJ mix, which is never the right replacement."""
    album = track.get("album", {})
    return (
        album.get("album_type") == "compilation"
        or bool(re.search(r"\bdj mix\b", album.get("name", ""), re.IGNORECASE))
        or bool(re.search(r"- mixed$", track.get("name", ""), re.IGNORECASE))
    )


class DelistedFixer:
    """Finds delisted liked tracks and swaps them for their live copies."""

    def __init__(self, account: SpotifyAccount, cache: MappingCache) -> None:
        self.account = account
        self.cache = cache
        self.log_file = get_config_path().parent / "DelistedFixLog.jsonl"

    def find_live_copy(self, track: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], str]:
        """The single live copy of an unplayable track by ISRC, or None and why."""
        isrc = (track.get("external_ids") or {}).get("isrc")
        if not isrc:
            return None, "no ISRC"
        results = self.account.sp.search(
            q=f"isrc:{isrc}", type="track", limit=10, market=SEARCH_MARKET
        )["tracks"]["items"]
        candidates = [
            t
            for t in results
            if t["id"] != track["id"] and t.get("is_playable", True) and not is_compilation_copy(t)
        ]
        if len(candidates) > 1:
            # Prefer the same release (album name) as the delisted copy
            album = track.get("album", {}).get("name")
            same_album = [t for t in candidates if t.get("album", {}).get("name") == album]
            if len(same_album) == 1:
                candidates = same_album
        if len(candidates) == 1:
            return candidates[0], f"same ISRC {isrc}"
        if not candidates:
            return None, f"no live copy with ISRC {isrc}"
        return None, f"{len(candidates)} live copies with ISRC {isrc}, unclear which"

    def find_swaps(self) -> Tuple[List[Swap], List[str]]:
        """Read Liked Songs and work out each swap. Returns (swaps, unresolved)."""
        swaps: List[Swap] = []
        unresolved: List[str] = []
        count = 0
        for track in self.account.saved_tracks():
            count += 1
            linked_from = (track.get("linked_from") or {}).get("id")
            if linked_from and linked_from != track["id"]:
                swaps.append(Swap(linked_from, track["id"], describe(track), "relinked"))
            elif track.get("is_playable") is False:
                live, reason = self.find_live_copy(track)
                if live:
                    swaps.append(Swap(track["id"], live["id"], describe(live), reason))
                else:
                    unresolved.append(f"{describe(track)}: {reason}")
        click.echo(f"Checked {count} liked tracks")
        return swaps, unresolved

    def run(self, dry_run: bool = False) -> None:
        """Find and apply swaps, reporting everything."""
        click.echo("Checking Liked Songs for delisted tracks...")
        swaps, unresolved = self.find_swaps()

        if swaps:
            click.echo(f"\n{len(swaps)} delisted liked track(s) with a live copy:")
            for swap in swaps:
                click.echo(f"  {swap.name}  ({swap.old_id} -> {swap.new_id}, {swap.reason})")
        if unresolved:
            click.echo(f"\n{len(unresolved)} unavailable liked track(s) left as they are:")
            for line in unresolved:
                click.echo(f"  {line}")
        if not swaps:
            click.echo("\nNothing to swap.")
            return
        if dry_run:
            click.echo("\nDRY RUN - nothing was changed")
            return

        self.apply(swaps)
        click.echo(f"\nSwapped {len(swaps)} liked track(s). Log: {self.log_file}")

    def apply(self, swaps: List[Swap]) -> None:
        """Like each live copy, unlike the delisted one, and repoint FTR's matches."""
        new_ids = list(dict.fromkeys(s.new_id for s in swaps))
        liked = self.account.liked_status(new_ids)
        self.account.like_tracks([i for i in new_ids if not liked.get(i)])
        self.account.unlike_tracks(list(dict.fromkeys(s.old_id for s in swaps)))

        with open(self.log_file, "a", encoding="utf-8") as log:
            for swap in swaps:
                rekordbox_ids = self.cache.replace_target(swap.old_id, swap.new_id)
                log.write(
                    json.dumps(
                        {
                            "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
                            "old": swap.old_id,
                            "new": swap.new_id,
                            "track": swap.name,
                            "reason": swap.reason,
                            "rekordbox_ids": rekordbox_ids,
                        }
                    )
                    + "\n"
                )
        self.cache.save_cache()

"""
Track mapping cache for Rekordbox to Spotify track matching.

Implements caching layer to avoid repeated API calls for the same tracks.
"""

import json
import time
from pathlib import Path
from typing import Any, Dict, List, Optional
from dataclasses import dataclass, field

from .config import get_config_path


@dataclass
class MappingEntry:
    """Represents a cached mapping entry for a track."""

    target_track_id: Optional[str]  # Spotify track ID or None if unmapped
    algorithm_version: str  # Algorithm version used for matching
    confidence_score: float  # Confidence score of the match
    timestamp: float  # When mapping was created
    # Spotify track IDs the user flagged as wrong for this track; never picked again
    rejected: List[str] = field(default_factory=list)
    # Spotify artist IDs of the matched track (filled in for artist following)
    artists: List[str] = field(default_factory=list)


class MappingCache:
    """Manages the track mapping cache."""

    ALGORITHM_VERSION = "basic"
    # A track to search again on the next sync (its rejections survived a --remap)
    PENDING = "pending"
    # A track whose match the user rejected: left unmatched, never searched again
    UNMATCHED = "unmatched"

    def __init__(self) -> None:
        """Initialize the mapping cache."""
        self.cache_file = self._get_cache_file_path()
        self.mappings: Dict[str, MappingEntry] = {}
        self.load_cache()

    def _get_cache_file_path(self) -> Path:
        """Get the path to the mapping cache file."""
        config_folder = get_config_path().parent
        return config_folder / "RekordBoxSpotifyMapping.json"

    def load_cache(self) -> None:
        """Load existing mappings from cache file."""
        if not self.cache_file.exists():
            return

        try:
            with open(self.cache_file, "r", encoding="utf-8") as f:
                data = json.load(f)

            # Convert loaded data back to MappingEntry objects
            for track_id, entry_data in data.items():
                if entry_data is None:
                    # Failed mapping stored as null
                    self.mappings[track_id] = MappingEntry(
                        target_track_id=None,
                        algorithm_version=self.ALGORITHM_VERSION,
                        confidence_score=0.0,
                        timestamp=time.time(),
                    )
                elif isinstance(entry_data, dict):
                    # {"spid": "..." or null, "algo": "basic"/"manual"/"pending"/"unmatched",
                    #  "rej": [rejected ids], "art": [artist ids]}
                    spotify_id = entry_data["spid"]
                    self.mappings[track_id] = MappingEntry(
                        target_track_id=spotify_id,
                        algorithm_version=entry_data["algo"],
                        confidence_score=1.0 if spotify_id else 0.0,
                        timestamp=time.time(),
                        rejected=list(entry_data.get("rej", [])),
                        artists=list(entry_data.get("art", [])),
                    )

        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as e:
            # If cache file is corrupted, start fresh
            print(f"Warning: Corrupted mapping cache file, starting fresh: {e}")
            self.mappings = {}

    def save_cache(self) -> None:
        """Save current mappings to cache file using compact format."""
        try:
            # Convert MappingEntry objects to compact format
            data: Dict[str, Optional[Dict[str, Any]]] = {}
            for track_id, entry in self.mappings.items():
                if (
                    entry.target_track_id is None
                    and not entry.rejected
                    and entry.algorithm_version not in (self.PENDING, self.UNMATCHED)
                ):
                    # Failed mapping: just store track_id: null
                    data[track_id] = None
                else:
                    record: Dict[str, Any] = {
                        "spid": entry.target_track_id,
                        "algo": entry.algorithm_version,
                    }
                    if entry.rejected:
                        record["rej"] = entry.rejected
                    if entry.artists:
                        record["art"] = entry.artists
                    data[track_id] = record

            with open(self.cache_file, "w", encoding="utf-8") as f:
                f.write("{\n")
                for i, (track_id, entry_data) in enumerate(data.items()):
                    if i > 0:
                        f.write(",\n")
                    if entry_data is None:
                        f.write(f'"{track_id}": null')
                    else:
                        f.write(f'"{track_id}": {json.dumps(entry_data, separators=(",", ":"))}')
                f.write("\n}")

        except (OSError, TypeError) as e:
            print(f"Warning: Failed to save mapping cache: {e}")

    def get_mapping(self, rekordbox_track_id: str) -> Optional[MappingEntry]:
        """
        Get cached mapping for a Rekordbox track.

        Args:
            rekordbox_track_id: Rekordbox track ID

        Returns:
            MappingEntry if found, None otherwise
        """
        return self.mappings.get(rekordbox_track_id)

    def set_mapping(
        self,
        rekordbox_track_id: str,
        spotify_track_id: Optional[str],
        confidence_score: float = 1.0,
        algorithm_version: Optional[str] = None,
    ) -> None:
        """
        Cache a track mapping.

        Args:
            rekordbox_track_id: Rekordbox track ID
            spotify_track_id: Spotify track ID or None if no match found
            confidence_score: Confidence score of the match
            algorithm_version: Algorithm version used (defaults to ALGORITHM_VERSION,
                              use "manual" for interactive selection)
        """
        if algorithm_version is None:
            algorithm_version = self.ALGORITHM_VERSION

        entry = MappingEntry(
            target_track_id=spotify_track_id,
            algorithm_version=algorithm_version,
            confidence_score=confidence_score,
            timestamp=time.time(),
            rejected=self.get_rejected(rekordbox_track_id),
        )

        self.mappings[rekordbox_track_id] = entry

    def should_remap(self, rekordbox_track_id: str, force_remap: bool = False) -> bool:
        """
        Check if a track should be remapped.

        Args:
            rekordbox_track_id: Rekordbox track ID
            force_remap: If True, always remap regardless of cache

        Returns:
            True if track should be remapped, False if cached mapping should be used
        """
        if force_remap:
            return True

        cached_entry = self.get_mapping(rekordbox_track_id)
        if cached_entry is None:
            return True  # No cached mapping exists

        # Only tracks marked pending are searched again; unmatched ones are left alone
        return cached_entry.algorithm_version == self.PENDING

    def get_rejected(self, rekordbox_track_id: str) -> List[str]:
        """Spotify track IDs the user has rejected for this Rekordbox track."""
        entry = self.get_mapping(rekordbox_track_id)
        return list(entry.rejected) if entry else []

    def find_tracks_matched_to(self, spotify_track_id: str) -> List[str]:
        """Rekordbox track IDs currently matched to the given Spotify track."""
        return [
            track_id
            for track_id, entry in self.mappings.items()
            if entry.target_track_id == spotify_track_id
        ]

    def unreject(self, spotify_track_id: str) -> List[str]:
        """
        Allow a previously rejected Spotify track to be matched again.

        Returns the Rekordbox track IDs it was rejected for.
        """
        unrejected = []
        for track_id, entry in self.mappings.items():
            if spotify_track_id in entry.rejected:
                entry.rejected.remove(spotify_track_id)
                unrejected.append(track_id)
        return unrejected

    def all_rejected(self) -> List[str]:
        """Every Spotify track ID rejected for any Rekordbox track."""
        return sorted({spid for entry in self.mappings.values() for spid in entry.rejected})

    def replace_target(self, old_spotify_id: str, new_spotify_id: str) -> List[str]:
        """
        Point every match of one Spotify track at another (e.g. a delisted copy at
        its live replacement). Returns the Rekordbox track IDs that changed.
        """
        changed = []
        for track_id, entry in self.mappings.items():
            if entry.target_track_id == old_spotify_id:
                entry.target_track_id = new_spotify_id
                entry.artists = []  # looked up again for the new track
                changed.append(track_id)
        return changed

    def set_artists(self, spotify_track_id: str, artist_ids: List[str]) -> None:
        """Record the artists of a matched Spotify track."""
        for entry in self.mappings.values():
            if entry.target_track_id == spotify_track_id:
                entry.artists = list(artist_ids)

    def reject_mapping(self, rekordbox_track_id: str, spotify_track_id: str) -> None:
        """
        Record that a Spotify track is the wrong match for a Rekordbox track.

        The Spotify track is never picked for this Rekordbox track again, and the
        Rekordbox track is left unmatched: it is not searched again.
        """
        rejected = self.get_rejected(rekordbox_track_id)
        if spotify_track_id not in rejected:
            rejected.append(spotify_track_id)
        self.mappings[rekordbox_track_id] = MappingEntry(
            target_track_id=None,
            algorithm_version=self.UNMATCHED,
            confidence_score=0.0,
            timestamp=time.time(),
            rejected=rejected,
        )

    def restore_rejected(self, spotify_track_id: str) -> List[str]:
        """
        The user liked a rejected Spotify track again: it is no longer rejected, and
        becomes the match again of every track left unmatched by rejecting it.

        Returns the Rekordbox track IDs matched to it again.
        """
        restored = []
        for track_id in self.unreject(spotify_track_id):
            entry = self.mappings[track_id]
            if entry.target_track_id is None and entry.algorithm_version == self.UNMATCHED:
                self.set_mapping(track_id, spotify_track_id, algorithm_version="manual")
                restored.append(track_id)
        return restored

    def _keep_rejections(self, cleared: Dict[str, MappingEntry]) -> None:
        """Re-add cleared tracks that have rejections as pending, so rejections survive."""
        for track_id, entry in cleared.items():
            if entry.rejected:
                self.mappings[track_id] = MappingEntry(
                    target_track_id=None,
                    algorithm_version=self.PENDING,
                    confidence_score=0.0,
                    timestamp=time.time(),
                    rejected=entry.rejected,
                )

    def clear_all_mappings(self, save: bool = True) -> int:
        """
        Clear all cached mappings.

        Returns:
            Number of mappings that were cleared
        """
        # Tracks the user left unmatched stay unmatched
        cleared = {k: e for k, e in self.mappings.items() if e.algorithm_version != self.UNMATCHED}
        cleared_count = len(cleared)
        self.mappings = {k: e for k, e in self.mappings.items() if k not in cleared}
        self._keep_rejections(cleared)
        if save:
            self.save_cache()
        return cleared_count

    def clear_mappings_by_algorithm(self, algorithm_version: str, save: bool = True) -> int:
        """
        Clear cached mappings for a specific algorithm version.

        Args:
            algorithm_version: Algorithm version to clear (e.g., "basic", "manual", "null",
                "unmatched"). Tracks the user left unmatched are only cleared by
                "unmatched", which makes them searched again.

        Returns:
            Number of mappings that were cleared
        """
        # Filter mappings: for "null", keep non-null entries;
        # for others, keep entries with different algorithm
        kept: Dict[str, MappingEntry] = {}
        cleared: Dict[str, MappingEntry] = {}
        for track_id, entry in self.mappings.items():
            user_unmatched = entry.algorithm_version == self.UNMATCHED
            if (
                algorithm_version == "null"
                and (entry.target_track_id is not None or user_unmatched)
            ) or algorithm_version not in ("null", entry.algorithm_version):
                kept[track_id] = entry
            else:
                cleared[track_id] = entry

        self.mappings = kept
        self._keep_rejections(cleared)
        cleared_count = len(cleared)

        if cleared_count > 0 and save:
            self.save_cache()

        return cleared_count

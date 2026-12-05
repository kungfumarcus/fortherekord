"""
Playlist synchronization between Rekordbox and Spotify.

Handles one-way sync from Rekordbox to Spotify with simple track matching.
"""

from dataclasses import dataclass
from typing import Dict, List, Optional
import click

from .artist_follower import ArtistFollower
from .match_review import DEFAULT_MAX_UNLIKES_PER_SYNC, DEFAULT_REVIEW_PLAYLIST, MatchReviewer
from .models import Playlist, Track, Collection
from .rekordbox_library import RekordboxLibrary
from .spotify_account import SpotifyAccount
from .spotify_library import SpotifyLibrary
from .mapping_cache import MappingCache


@dataclass
class Progress:
    """Progress tracking for playlist synchronization."""

    current: int
    total: int

    def percentage(self) -> int:
        """Calculate current progress percentage."""
        return int((self.current - 1) / self.total * 100) if self.total > 0 else 0


class PlaylistSyncService:  # pylint: disable=too-few-public-methods,too-many-instance-attributes
    """Synchronizes playlists from Rekordbox to Spotify."""

    def __init__(
        self,
        rekordbox: RekordboxLibrary,
        spotify: SpotifyLibrary,
        config: Optional[Dict] = None,
    ):
        """Initialize with library adapters."""
        self.rekordbox = rekordbox
        self.spotify = spotify

        # Check for mandatory playlist prefix from config
        if config is None:
            config = {}
        self.playlist_prefix = config.get("spotify", {}).get("playlist_prefix")
        if not self.playlist_prefix:
            raise ValueError("spotify.playlist_prefix is required in configuration but not found")

        # Get exclude patterns for playlist names
        self.exclude_from_playlist_names = config.get("spotify", {}).get(
            "exclude_from_playlist_names", []
        )

        # Initialize mapping cache
        self.mapping_cache = MappingCache()

        # Matches are reviewed through Liked Songs: FTR likes what it matches, and an
        # unliked match is rejected. New matches FTR liked go in the review playlist.
        spotify_config = config.get("spotify", {})
        account = SpotifyAccount(spotify)
        self.reviewer = MatchReviewer(
            account,
            self.mapping_cache,
            spotify_config.get("review_playlist", DEFAULT_REVIEW_PLAYLIST),
            spotify_config.get("max_unlikes_per_sync", DEFAULT_MAX_UNLIKES_PER_SYNC),
        )
        # Artist following is on when follow_threshold is set
        threshold = spotify_config.get("follow_threshold")
        self.follower = (
            ArtistFollower(account, self.mapping_cache, int(threshold)) if threshold else None
        )

        # Spotify track ID -> True if picked by the user, for matches made this sync
        self.new_matches: Dict[str, bool] = {}

    def clear_cache(self, algorithm: Optional[str] = None, dry_run: bool = False) -> None:
        """
        Clear the mapping cache. In a dry run the mappings are only cleared in memory, so
        the preview searches those tracks again, but nothing is saved.
        """
        save = not dry_run
        prefix = "Would clear" if dry_run else "Cleared"
        if not algorithm:
            # No algorithm specified - clear all mappings
            cleared_count = self.mapping_cache.clear_all_mappings(save=save)
            click.echo(f"{prefix} all {cleared_count} track mappings from cache")
        else:
            # Specific algorithm specified - clear only those mappings
            cleared_count = self.mapping_cache.clear_mappings_by_algorithm(algorithm, save=save)
            if algorithm == "null":
                click.echo(f"{prefix} {cleared_count} null/failed track mappings from cache")
            else:
                click.echo(f"{prefix} {cleared_count} '{algorithm}' algorithm mappings from cache")

    def sync_collection(
        self, collection: Collection, dry_run: bool = False, interactive: bool = False
    ) -> None:
        """
        Sync playlists from a Collection to Spotify.

        Args:
            collection: Collection with playlists and tracks already loaded and filtered
            dry_run: If True, preview changes without making them
            interactive: If True, prompt user for track matches
        """
        if dry_run:
            click.echo("DRY RUN MODE - Previewing changes without making them")
            click.echo()

        # Process all playlists recursively (including children)
        all_playlists = self._skip_clashing_names(
            self._get_all_playlists_recursive(collection.playlists)
        )
        synced_tracks = list({t.id: t for p in all_playlists for t in p.tracks}.values())

        # Matches the user unliked are rejected and left unmatched, and unliked tracks
        # leave the review playlist (unliking is how a track there gets reviewed)
        self.reviewer.reject_unliked(synced_tracks, dry_run)
        self.reviewer.remove_unliked_from_review(dry_run)
        self.new_matches = {}

        # The review playlist must never be treated as one of ours, even with a matching prefix
        spotify_playlists = [
            p
            for p in self.spotify.get_playlists(prefix=self.playlist_prefix)
            if p.name != self.reviewer.review_playlist_name
        ]
        spotify_playlist_map = {p.name: p for p in spotify_playlists}

        click.echo(
            f"Syncing {len(all_playlists)} playlists to "
            f"{len(spotify_playlists)} existing Spotify playlists\n"
        )

        # Use manual progress tracking with in-place updates
        for i, rekordbox_playlist in enumerate(all_playlists):
            progress = Progress(i + 1, len(all_playlists))
            self._sync_single_playlist(
                rekordbox_playlist, spotify_playlist_map, progress, dry_run, interactive
            )

        # Clean up orphaned Spotify playlists
        # (that have our prefix but no longer exist in Rekordbox)
        # Every Rekordbox playlist still there protects its Spotify playlist, including
        # empty ones: a smart playlist pyrekordbox can't read comes back empty
        self._cleanup_orphaned_playlists(
            self._all_playlists_including_empty(collection.playlists), spotify_playlists, dry_run
        )

        # Like the new matches (adding FTR's own picks to the review playlist)
        self.reviewer.like_new_matches(self.new_matches, dry_run)

        if self.follower:
            self.follower.update(synced_tracks, dry_run)

        if dry_run:
            click.echo("DRY RUN COMPLETE - No changes were made to Spotify")
            click.echo("   Run without --dry-run to apply these changes")

    def _sync_single_playlist(
        self,
        rekordbox_playlist: Playlist,
        spotify_playlist_map: Dict[str, Playlist],
        progress: Progress,
        dry_run: bool = False,
        interactive: bool = False,
    ) -> None:
        """
        Sync a single playlist from Rekordbox to Spotify.

        Args:
            rekordbox_playlist: Source playlist from Rekordbox (with tracks already loaded)
            spotify_playlist_map: Map of existing Spotify playlists by name
            dry_run: If True, preview changes without making them
            interactive: If True, prompt user for track matches
        """
        # Apply mandatory prefix to create Spotify playlist name
        # First, clean the name by removing excluded terms
        spotify_name = self.playlist_prefix + self._clean_playlist_name(
            rekordbox_playlist.full_name()
        )

        # Show start message
        total_tracks = len(rekordbox_playlist.tracks)
        click.echo(
            f"> ({progress.current}/{progress.total}) "
            f"{rekordbox_playlist.full_name()} -> {spotify_name} ({total_tracks})",
            nl=False,
        )

        # Find matching tracks
        matched_tracks, had_match_print = self._find_spotify_matches(
            rekordbox_playlist.tracks, dry_run, interactive
        )

        # If no tracks matched on Spotify, delete the playlist if it exists, or skip creating it
        if len(matched_tracks) == 0:
            if spotify_name in spotify_playlist_map:
                playlist_obj = spotify_playlist_map[spotify_name]
                click.echo()
                click.echo(
                    f"  ({progress.current}/{progress.total}) "
                    f"{rekordbox_playlist.full_name()} -> {spotify_name} "
                    f"(0/{total_tracks}) - delete"
                )
                if not dry_run:
                    if not self.spotify.sp or not self.spotify.user_id:
                        raise RuntimeError("Spotify client not authenticated")
                    self.spotify.sp.current_user_unfollow_playlist(playlist_obj.id)
            else:
                click.echo()
                click.echo(
                    f"  ({progress.current}/{progress.total}) "
                    f"{rekordbox_playlist.full_name()} -> {spotify_name} "
                    f"(0/{total_tracks}) - skip"
                )
            return

        if spotify_name in spotify_playlist_map:
            # Update existing playlist
            tracks_added, tracks_removed = self._update_spotify_playlist(
                spotify_playlist_map[spotify_name], matched_tracks, dry_run
            )
        else:
            # Create new playlist with prefix
            tracks_added, tracks_removed = self._create_spotify_playlist(
                spotify_name, matched_tracks, dry_run
            )
        # A dry run shows the playlist edits it would make
        edits = f" would add +{tracks_added}, remove -{tracks_removed}" if dry_run else ""

        if had_match_print:
            # Header was already terminated by the first Matched print; summary on new line
            click.echo(
                f"  ({progress.current}/{progress.total}) "
                f"{rekordbox_playlist.full_name()} -> {spotify_name} "
                f"({len(matched_tracks)}/{total_tracks}){edits}"
            )
        else:
            # All cache hits — overwrite the header in-place with the final count
            click.echo(
                f"\r> ({progress.current}/{progress.total}) "
                f"{rekordbox_playlist.full_name()} -> {spotify_name} "
                f"({len(matched_tracks)}/{total_tracks}){edits}"
            )

    def _find_spotify_matches(
        self,
        rekordbox_tracks: List[Track],
        dry_run: bool = False,
        interactive: bool = False,
    ) -> tuple[List[str], bool]:
        """
        Find Spotify track IDs for Rekordbox tracks using cached mappings and search.

        Args:
            rekordbox_tracks: List of tracks from Rekordbox
            dry_run: If True, preview matches without detailed search output
            interactive: If True, prompt user for track matches

        Returns:
            Tuple of (spotify_track_ids, had_match_print) where had_match_print
            indicates whether any Matched lines were printed (meaning the caller's
            nl=False header line has already been terminated).
        """
        spotify_track_ids = []
        tracks_to_search = []
        cached_hits = 0
        had_match_print = False

        # First pass: check cache for existing mappings
        for track in rekordbox_tracks:
            if not self.mapping_cache.should_remap(
                track.id, False
            ):  # Never force remap in this context
                cached_entry = self.mapping_cache.get_mapping(track.id)
                if cached_entry and cached_entry.target_track_id:
                    spotify_track_ids.append(cached_entry.target_track_id)
                    cached_hits += 1
                else:
                    # Cached as "not found" - skip API call but don't add to results
                    pass
            else:
                tracks_to_search.append(track)

        # Second pass: search for tracks not in cache
        if tracks_to_search:
            for track in tracks_to_search:
                spotify_id = self._search_and_cache(track, dry_run, interactive)
                if spotify_id:
                    if not had_match_print:
                        print()  # terminate the nl=False header line
                        had_match_print = True
                    print(f"  Matched: {track.original_title} - {track.original_artists}")
                    spotify_track_ids.append(spotify_id)

            # Save all new mappings at once. A dry run saves nothing: a stored match
            # that was never liked would be read as rejected by the next real run.
            if not dry_run:
                self.mapping_cache.save_cache()

        return spotify_track_ids, had_match_print

    def _search_and_cache(self, track: Track, dry_run: bool, interactive: bool) -> Optional[str]:
        """Search Spotify for one track, cache the result and record a new match."""
        while True:
            spotify_id = self.spotify.search_track(
                track.original_title,
                track.original_artists,
                interactive,
                exclude_ids=self.mapping_cache.get_rejected(track.id),
            )
            # Special command from interactive mode: save, then ask about this track again
            if spotify_id != "__SAVE_CACHE__":
                break
            if dry_run:
                print("Dry run: matches are not saved")
            else:
                self.mapping_cache.save_cache()
                print("Cache saved!")

        # Only a track the user picked is manual: in --interactive most matches are still
        # made automatically
        manual = interactive and getattr(self.spotify, "last_match_manual", False) is True
        self._cache_track_result(track, spotify_id, manual, dry_run)
        if spotify_id:
            self.new_matches[spotify_id] = manual
        return spotify_id

    def _cache_track_result(
        self,
        track: Track,
        spotify_id: Optional[str],
        manual: bool = False,
        dry_run: bool = False,
    ) -> None:
        """
        Cache a track search result.

        Args:
            track: Rekordbox track that was searched for
            spotify_id: Spotify track ID if found, None otherwise
            manual: Whether the user picked this match (--interactive)
            dry_run: If True, suppress detailed failure messages
        """
        # Cache the result (whether successful or not)
        confidence_score = 1.0 if spotify_id else 0.0
        algorithm_version = "manual" if manual else None
        self.mapping_cache.set_mapping(track.id, spotify_id, confidence_score, algorithm_version)

        if not spotify_id and not dry_run:  # Only show detailed failures when not in dry-run
            click.echo(f"  NO MATCH: {track.original_title} - {track.original_artists}")

    def _create_spotify_playlist(
        self, name: str, track_ids: List[str], dry_run: bool = False
    ) -> tuple[int, int]:
        """
        Create a new Spotify playlist with tracks.

        Args:
            name: Playlist name
            track_ids: List of Spotify track IDs to add
            dry_run: If True, preview creation without making changes

        Returns:
            Tuple of (tracks_added, tracks_removed)
        """
        if dry_run:
            return len(track_ids), 0

        if not self.spotify.sp or not self.spotify.user_id:
            raise RuntimeError("Spotify client not authenticated")

        # Create empty playlist
        playlist = self.spotify.sp.current_user_playlist_create(name=name, public=False)

        playlist_id = playlist["id"]

        # Add tracks in batches
        if track_ids:
            self._add_tracks_to_playlist(playlist_id, track_ids)

        return len(track_ids), 0

    def _update_spotify_playlist(
        self, spotify_playlist: Playlist, track_ids: List[str], dry_run: bool = False
    ) -> tuple[int, int]:
        """
        Update existing Spotify playlist to match Rekordbox tracks.

        Args:
            spotify_playlist: Existing Spotify playlist
            track_ids: List of Spotify track IDs that should be in playlist
            dry_run: If True, preview changes without making them

        Returns:
            Tuple of (tracks_added, tracks_removed)
        """
        if dry_run:
            # Get current tracks for comparison
            current_tracks = self.spotify.get_playlist_tracks(spotify_playlist.id)
            current_track_ids = {track.id for track in current_tracks}
            new_track_ids = set(track_ids)

            # Calculate differences
            tracks_to_add = new_track_ids - current_track_ids
            tracks_to_remove = current_track_ids - new_track_ids

            return len(tracks_to_add), len(tracks_to_remove)

        # Get current tracks
        current_tracks = self.spotify.get_playlist_tracks(spotify_playlist.id)
        current_track_ids = {track.id for track in current_tracks}
        new_track_ids = set(track_ids)

        # Calculate differences
        tracks_to_add = new_track_ids - current_track_ids
        tracks_to_remove = current_track_ids - new_track_ids

        # Remove tracks that shouldn't be there
        if tracks_to_remove:
            self._remove_tracks_from_playlist(spotify_playlist.id, list(tracks_to_remove))

        # Add new tracks
        if tracks_to_add:
            self._add_tracks_to_playlist(spotify_playlist.id, list(tracks_to_add))

        return len(tracks_to_add), len(tracks_to_remove)

    def _add_tracks_to_playlist(self, playlist_id: str, track_ids: List[str]) -> None:
        """Add tracks to playlist in batches."""
        if not self.spotify.sp:
            raise RuntimeError("Spotify client not authenticated")

        for i in range(0, len(track_ids), 100):  # Spotify API limit
            batch = track_ids[i : i + 100]
            self.spotify.sp.playlist_add_items(playlist_id, batch)

    def _remove_tracks_from_playlist(self, playlist_id: str, track_ids: List[str]) -> None:
        """Remove tracks from playlist in batches."""
        if not self.spotify.sp:
            raise RuntimeError("Spotify client not authenticated")

        for i in range(0, len(track_ids), 100):  # Spotify API limit
            batch = track_ids[i : i + 100]
            self.spotify.sp.playlist_remove_all_occurrences_of_items(playlist_id, batch)

    def _clean_playlist_name(self, name: str) -> str:
        """
        Clean playlist name by removing excluded terms.

        Args:
            name: Original playlist name

        Returns:
            Cleaned playlist name with excluded terms removed
        """
        cleaned_name = name.replace(" / ", " ")
        for exclude_term in self.exclude_from_playlist_names:
            # Remove the term and any extra spaces that might result
            cleaned_name = cleaned_name.replace(exclude_term, "").strip()
            # Clean up multiple spaces
            while "  " in cleaned_name:
                cleaned_name = cleaned_name.replace("  ", " ")

        return cleaned_name

    def _skip_clashing_names(self, playlists: List[Playlist]) -> List[Playlist]:
        """Drop playlists whose Spotify name an earlier playlist already uses, with a warning."""
        seen: Dict[str, Playlist] = {}
        kept = []
        for playlist in playlists:
            name = self.playlist_prefix + self._clean_playlist_name(playlist.full_name())
            if name in seen:
                click.echo(
                    f"WARNING: '{playlist.full_name()}' gets the same Spotify name '{name}' as "
                    f"'{seen[name].full_name()}'. Skipping it: rename one of them."
                )
                continue
            seen[name] = playlist
            kept.append(playlist)
        return kept

    def _all_playlists_including_empty(self, playlists: List[Playlist]) -> List[Playlist]:
        """Every playlist and folder in the tree, empty or not."""
        result = []
        for playlist in playlists:
            result.append(playlist)
            result.extend(self._all_playlists_including_empty(playlist.children or []))
        return result

    def _get_all_playlists_recursive(self, playlists: List[Playlist]) -> List[Playlist]:
        """
        Get all playlists including children recursively.

        Args:
            playlists: Top-level playlists

        Returns:
            Flattened list of all playlists including children
        """
        all_playlists = []
        for playlist in playlists:
            # Only include playlists that have tracks (not empty folders)
            if len(playlist.tracks) > 0:
                all_playlists.append(playlist)

            # Recursively add children
            if playlist.children:
                all_playlists.extend(self._get_all_playlists_recursive(playlist.children))

        return all_playlists

    def _cleanup_orphaned_playlists(
        self,
        rekordbox_playlists: List[Playlist],
        spotify_playlists: List[Playlist],
        dry_run: bool = False,
    ) -> None:
        """
        Delete Spotify playlists with our prefix that no longer exist in Rekordbox.

        Args:
            rekordbox_playlists: All Rekordbox playlists (after filtering)
            spotify_playlists: All Spotify playlists
            dry_run: If True, preview deletions without making them
        """
        # Create set of expected Spotify playlist names (with prefix)
        expected_names = set()
        for rb_playlist in rekordbox_playlists:
            # Use the same logic as in the main sync method
            spotify_name = self.playlist_prefix + self._clean_playlist_name(rb_playlist.full_name())
            expected_names.add(spotify_name)

        # Find Spotify playlists with our prefix that are not in expected set
        orphaned_playlists = []
        for sp_playlist in spotify_playlists:
            # Defensive check: only consider playlists with our prefix
            if (
                sp_playlist.name.startswith(self.playlist_prefix)
                and sp_playlist.name not in expected_names
            ):
                orphaned_playlists.append(sp_playlist)

        if orphaned_playlists:
            click.echo(f"Found {len(orphaned_playlists)} orphaned Spotify playlists to clean up:")
            for playlist in orphaned_playlists:
                if dry_run:
                    click.echo(f"    Would delete orphaned playlist: '{playlist.name}'")
                else:
                    click.echo(f"    Deleting orphaned playlist: '{playlist.name}'")
                    if not self.spotify.sp or not self.spotify.user_id:
                        raise RuntimeError("Spotify client not authenticated")
                    self.spotify.sp.current_user_unfollow_playlist(playlist.id)
            click.echo()

"""
Following artists on Spotify based on matched tracks.

Artists with at least `follow_threshold` matched tracks in the synced playlists are
followed. FTR remembers which artists it followed itself, so it only ever unfollows those
(when they drop below the threshold), and never re-follows one the user unfollowed.
"""

import json
from collections import Counter
from pathlib import Path
from typing import Dict, List, Set

import click

from .config import get_config_path
from .mapping_cache import MappingCache
from .models import Track
from .spotify_account import SpotifyAccount


class ArtistFollower:  # pylint: disable=too-few-public-methods
    """Follows and unfollows artists according to matched tracks."""

    def __init__(self, account: SpotifyAccount, cache: MappingCache, threshold: int) -> None:
        self.account = account
        self.cache = cache
        self.threshold = threshold
        self.state_file = get_config_path().parent / "FollowedArtists.json"

    def _load_state(self) -> Dict[str, Set[str]]:
        """Artists FTR followed, and FTR-followed artists the user later unfollowed."""
        state: Dict[str, Set[str]] = {"followed": set(), "declined": set()}
        if self.state_file.exists():
            data = json.loads(Path(self.state_file).read_text(encoding="utf-8"))
            state["followed"] = set(data.get("followed", []))
            state["declined"] = set(data.get("declined", []))
        return state

    def _save_state(self, state: Dict[str, Set[str]]) -> None:
        data = {key: sorted(values) for key, values in state.items()}
        self.state_file.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def _artists_by_track(self, tracks: List[Track], dry_run: bool) -> Dict[str, List[str]]:
        """Artist IDs for each matched Spotify track, looking up any not yet cached."""
        artists: Dict[str, List[str]] = {}
        for track in tracks:
            entry = self.cache.get_mapping(track.id)
            if entry and entry.target_track_id:
                artists[entry.target_track_id] = entry.artists

        missing = [spid for spid, ids in artists.items() if not ids]
        if missing:
            for spid, ids in self.account.track_artist_ids(missing).items():
                self.cache.set_artists(spid, ids)
                artists[spid] = ids
            if not dry_run:
                self.cache.save_cache()
        return artists

    def update(self, tracks: List[Track], dry_run: bool = False) -> None:
        """Follow qualifying artists and unfollow FTR-followed ones that no longer qualify."""
        counts = Counter(
            artist
            for ids in self._artists_by_track(tracks, dry_run).values()
            for artist in set(ids)
        )
        qualifying = {artist for artist, count in counts.items() if count >= self.threshold}

        state = self._load_state()
        following = self.account.following_status(sorted(qualifying | state["followed"]))

        # An artist FTR followed that the user unfollowed: respect it, never re-follow
        for artist in sorted(state["followed"]):
            if not following.get(artist):
                state["followed"].discard(artist)
                state["declined"].add(artist)

        to_follow = sorted(
            a for a in qualifying if not following.get(a) and a not in state["declined"]
        )
        to_unfollow = sorted(a for a in state["followed"] if a not in qualifying)

        if to_follow or to_unfollow:
            names = self.account.artist_names(to_follow + to_unfollow)
            for artist in to_follow:
                click.echo(
                    f"Following artist: {names.get(artist, artist)} ({counts[artist]} tracks)"
                )
            for artist in to_unfollow:
                click.echo(
                    f"Unfollowing artist: {names.get(artist, artist)} "
                    f"(now {counts[artist]} tracks, below {self.threshold})"
                )
            click.echo()

        if dry_run:
            return
        self.account.follow_artists(to_follow)
        self.account.unfollow_artists(to_unfollow)
        state["followed"] = (state["followed"] | set(to_follow)) - set(to_unfollow)
        self._save_state(state)

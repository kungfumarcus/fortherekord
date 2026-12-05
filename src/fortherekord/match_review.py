"""
Reviewing Spotify matches through Liked Songs.

Every track FTR puts in a synced playlist is liked, so a match that is no longer liked
means the user unliked it on Spotify to say it's wrong. That match is rejected and the
track is left unmatched. New matches FTR had to like are added to the review playlist.
"""

from typing import Dict, List

import click

from .mapping_cache import MappingCache
from .models import Track
from .spotify_account import SpotifyAccount

DEFAULT_REVIEW_PLAYLIST = "fortherekord review"
# More unlikes than this in one sync is more likely a mistake than intent
DEFAULT_MAX_UNLIKES_PER_SYNC = 50


class MatchReviewer:
    """Rejects unliked matches and likes new ones."""

    def __init__(
        self,
        account: SpotifyAccount,
        cache: MappingCache,
        review_playlist_name: str = DEFAULT_REVIEW_PLAYLIST,
        max_unlikes_per_sync: int = DEFAULT_MAX_UNLIKES_PER_SYNC,
    ) -> None:
        self.account = account
        self.cache = cache
        self.review_playlist_name = review_playlist_name
        self.max_unlikes_per_sync = max_unlikes_per_sync

    def reject_unliked(self, tracks: List[Track], dry_run: bool = False) -> None:
        """
        Reject matches the user has unliked, leaving those tracks unmatched, and restore
        rejected Spotify tracks the user has liked again as matches.
        """
        matched: Dict[str, List[Track]] = {}
        for track in tracks:
            entry = self.cache.get_mapping(track.id)
            if entry and entry.target_track_id:
                matched.setdefault(entry.target_track_id, []).append(track)

        rejected = [spid for spid in self.cache.all_rejected() if spid not in matched]
        if not matched and not rejected:
            return
        liked = self.account.liked_status(list(matched) + rejected)

        changed = self._unreject_liked(rejected, liked, dry_run)

        unliked = [spid for spid in matched if not liked.get(spid)]
        if len(unliked) > self.max_unlikes_per_sync:
            click.echo(
                f"WARNING: {len(unliked)} matched tracks are not in your Liked Songs, more "
                f"than the {self.max_unlikes_per_sync} allowed in one sync. Not rejecting "
                "any. If this is intended, raise spotify.max_unlikes_per_sync in config."
            )
            click.echo()
        elif unliked:
            click.echo(f"{len(unliked)} matched track(s) were unliked on Spotify:")
            for spid in unliked:
                for track in matched[spid]:
                    click.echo(
                        f"  Rejected, left unmatched: "
                        f"{track.original_title} - {track.original_artists}"
                    )
                    if not dry_run:
                        self.cache.reject_mapping(track.id, spid)
            click.echo()
            changed = True

        if changed and not dry_run:
            self.cache.save_cache()

    def remove_unliked_from_review(self, dry_run: bool = False) -> None:
        """
        Remove tracks the user has unliked from the review playlist: unliking a track
        there is how it gets reviewed, so it has nothing left to review.
        """
        playlist_id = self.account.find_playlist_id(self.review_playlist_name)
        if playlist_id is None:
            return
        track_ids = list(dict.fromkeys(self.account.playlist_track_ids(playlist_id)))
        if not track_ids:
            return
        liked = self.account.liked_status(track_ids)
        unliked = [spid for spid in track_ids if not liked.get(spid)]
        if not unliked:
            return
        if len(unliked) > self.max_unlikes_per_sync:
            click.echo(
                f"WARNING: {len(unliked)} tracks in '{self.review_playlist_name}' are not in "
                f"your Liked Songs, more than the {self.max_unlikes_per_sync} allowed in one "
                "sync. Not removing any. If this is intended, raise "
                "spotify.max_unlikes_per_sync in config."
            )
            click.echo()
            return

        click.echo(f"Removing {len(unliked)} unliked track(s) from '{self.review_playlist_name}'")
        if not dry_run:
            self.account.remove_from_playlist(playlist_id, unliked)

    def _unreject_liked(self, rejected: List[str], liked: Dict[str, bool], dry_run: bool) -> bool:
        """Restore Spotify tracks the user has liked again: no longer rejected, matched again."""
        relinked = [spid for spid in rejected if liked.get(spid)]
        for spid in relinked:
            click.echo(f"Liked again on Spotify, matched again: {spid}")
            if not dry_run:
                self.cache.restore_rejected(spid)
        return bool(relinked)

    def like_new_matches(self, new_matches: Dict[str, bool], dry_run: bool = False) -> None:
        """
        Like new matches that aren't liked yet, and add those to the review playlist.

        Args:
            new_matches: Spotify track ID -> True if the user picked it (--interactive).
                User picks are liked but not added to the review playlist.
            dry_run: Report only
        """
        if not new_matches:
            return
        liked = self.account.liked_status(list(new_matches))
        to_like = [spid for spid in new_matches if not liked.get(spid)]
        if not to_like:
            return

        click.echo(f"Liking {len(to_like)} new match(es) on Spotify")
        if not dry_run:
            self.account.like_tracks(to_like)

        self.add_to_review([spid for spid in to_like if not new_matches[spid]], dry_run)

    def add_to_review(self, track_ids: List[str], dry_run: bool = False) -> None:
        """Append tracks to the review playlist, creating it if needed."""
        if not track_ids:
            return
        playlist_id = self.account.find_playlist_id(self.review_playlist_name)
        existing = set(self.account.playlist_track_ids(playlist_id)) if playlist_id else set()
        to_add = [spid for spid in dict.fromkeys(track_ids) if spid not in existing]
        if not to_add:
            return

        click.echo(f"Adding {len(to_add)} track(s) to '{self.review_playlist_name}'")
        if dry_run:
            return
        if playlist_id is None:
            playlist_id = self.account.create_playlist(self.review_playlist_name)
        self.account.add_to_playlist(playlist_id, to_add)

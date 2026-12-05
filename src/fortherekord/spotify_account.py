"""
Operations on the user's own Spotify account: Liked Songs, followed artists and
FTR's helper playlists. All batching follows Spotify's per-request limits.
"""

from typing import Any, Dict, Iterator, List, Optional

import spotipy

from .spotify_library import LIBRARY_BATCH_SIZE, SEARCH_MARKET, SpotifyLibrary, batched

# Most IDs per request to the tracks and artists lookup endpoints (tested: 50 works)
LOOKUP_BATCH_SIZE = 50
# Most tracks per request when adding to a playlist (Spotify limit)
PLAYLIST_BATCH_SIZE = 100


class SpotifyAccount:
    """Likes, follows and playlists for the logged-in Spotify user."""

    def __init__(self, spotify: SpotifyLibrary) -> None:
        if not spotify.sp or not spotify.user_id:
            raise RuntimeError("Spotify client not authenticated")
        self.spotify: SpotifyLibrary = spotify
        self.sp: spotipy.Spotify = spotify.sp
        self.user_id: str = spotify.user_id

    # Liked Songs

    def liked_status(self, track_ids: List[str]) -> Dict[str, bool]:
        """Which of the given tracks are in Liked Songs."""
        return dict(self.spotify.get_liked_status(track_ids))

    def like_tracks(self, track_ids: List[str]) -> None:
        """Add tracks to Liked Songs."""
        for batch in batched(track_ids, LIBRARY_BATCH_SIZE):
            self.sp.current_user_saved_tracks_add(batch)

    def unlike_tracks(self, track_ids: List[str]) -> None:
        """Remove tracks from Liked Songs."""
        for batch in batched(track_ids, LIBRARY_BATCH_SIZE):
            self.sp.current_user_saved_tracks_delete(batch)

    def saved_tracks(self) -> Iterator[Dict[str, Any]]:
        """
        Every track in Liked Songs, as seen from the user's own market.

        A relinked track comes back as the version Spotify plays (id), with the ID the
        user actually saved in linked_from. An unavailable one has is_playable False.
        """
        page = self.sp.current_user_saved_tracks(limit=50, market=SEARCH_MARKET)
        while page:
            for item in page["items"]:
                if item.get("track"):
                    yield item["track"]
            page = self.sp.next(page) if page.get("next") else None

    # Tracks and artists

    def track_artist_ids(self, track_ids: List[str]) -> Dict[str, List[str]]:
        """Spotify artist IDs for each track."""
        artists: Dict[str, List[str]] = {}
        for batch in batched(track_ids, LOOKUP_BATCH_SIZE):
            for track_id, track in zip(batch, self.sp.tracks(batch)["tracks"]):
                if track:
                    artists[track_id] = [a["id"] for a in track["artists"] if a.get("id")]
        return artists

    def artist_names(self, artist_ids: List[str]) -> Dict[str, str]:
        """Display names for artists."""
        names: Dict[str, str] = {}
        for batch in batched(artist_ids, LOOKUP_BATCH_SIZE):
            for artist in self.sp.artists(batch)["artists"]:
                if artist:
                    names[artist["id"]] = artist["name"]
        return names

    def following_status(self, artist_ids: List[str]) -> Dict[str, bool]:
        """Which of the given artists the user follows."""
        status: Dict[str, bool] = {}
        for batch in batched(artist_ids, LIBRARY_BATCH_SIZE):
            status.update(zip(batch, self.sp.current_user_following_artists(batch)))
        return status

    def follow_artists(self, artist_ids: List[str]) -> None:
        """Follow artists."""
        for batch in batched(artist_ids, LIBRARY_BATCH_SIZE):
            self.sp.user_follow_artists(batch)

    def unfollow_artists(self, artist_ids: List[str]) -> None:
        """Unfollow artists."""
        for batch in batched(artist_ids, LIBRARY_BATCH_SIZE):
            self.sp.user_unfollow_artists(batch)

    # Playlists

    def find_playlist_id(self, name: str) -> Optional[str]:
        """ID of the user's own playlist with this exact name, if it exists."""
        for playlist in self.spotify.get_playlists():
            if playlist.name == name:
                return str(playlist.id)
        return None

    def playlist_track_ids(self, playlist_id: str) -> List[str]:
        """Spotify IDs of the tracks in a playlist."""
        return [t.id for t in self.spotify.get_playlist_tracks(playlist_id) if t.id]

    def create_playlist(self, name: str) -> str:
        """Create an empty private playlist and return its ID."""
        return str(self.sp.current_user_playlist_create(name=name, public=False)["id"])

    def add_to_playlist(self, playlist_id: str, track_ids: List[str]) -> None:
        """Append tracks to a playlist."""
        for batch in batched(track_ids, PLAYLIST_BATCH_SIZE):
            self.sp.playlist_add_items(playlist_id, batch)

    def remove_from_playlist(self, playlist_id: str, track_ids: List[str]) -> None:
        """Remove every occurrence of these tracks from a playlist."""
        for batch in batched(track_ids, PLAYLIST_BATCH_SIZE):
            self.sp.playlist_remove_all_occurrences_of_items(playlist_id, batch)

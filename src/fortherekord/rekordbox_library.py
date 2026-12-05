"""
Rekordbox library integration.

Handles loading and processing of Rekordbox database files
"""

from pathlib import Path
from typing import List, Any, Optional

from pyrekordbox import Rekordbox6Database

from rekordboxkit.content import artist_name as content_artist_name, key_name
from rekordboxkit.session import RekordboxSession

from .models import Track, Playlist, Collection
from .music_library import MusicLibrary


class RekordboxLibrary(MusicLibrary):
    """
    Rekordbox database adapter implementing IMusicLibrary interface.

    Provides read-only access to Rekordbox playlists and tracks using
    a configured database path.
    """

    def __init__(self, config: dict):
        """Initialize adapter with configuration."""
        super().__init__(config)

        # Extract rekordbox-specific config
        rekordbox_config = config.get("rekordbox", {})
        library_path = rekordbox_config.get("library_path")
        if not library_path:
            raise ValueError("rekordbox.library_path not configured")

        self.db_path = Path(library_path)
        self._session = RekordboxSession(self.db_path)

    @property
    def _db(self) -> Optional[Any]:
        """Database connection used by tests and save_changes."""
        return self._session._db  # pylint: disable=protected-access

    @_db.setter
    def _db(self, value: Optional[Any]) -> None:
        self._session._db = value  # pylint: disable=protected-access

    @property
    def is_rekordbox_running(self) -> bool:
        """True when pyrekordbox reported that Rekordbox holds the database lock."""
        return self._session.is_rekordbox_running

    @is_rekordbox_running.setter
    def is_rekordbox_running(self, value: bool) -> None:
        self._session.is_rekordbox_running = value

    def _get_database(self) -> Rekordbox6Database:
        """Get database connection, opening if necessary."""
        return self._session.database()

    def _create_track_from_content(self, content: Any) -> Track:
        """
        Helper method to create a Track object from Rekordbox content.

        Args:
            content: Rekordbox content object

        Returns:
            Track object
        """
        current_title = content.Title or ""
        current_artist = content_artist_name(content)

        return Track(
            id=str(content.ID),
            title=current_title,
            artists=current_artist,
            original_title=current_title,  # Set to actual database value
            original_artists=current_artist,  # Set to actual database value
            key=key_name(content),
        )

    def _get_playlist_tracks(
        self, rb_playlist: Any, db: Any, track_map: dict[str, Track]
    ) -> List[Track]:
        """
        Get tracks for a playlist, handling both regular and smart playlists.

        Args:
            rb_playlist: Rekordbox playlist object
            db: Database connection
            track_map: Dictionary to store and reuse track objects

        Returns:
            List of Track objects for the playlist
        """
        tracks = []

        # Check if this is a playlist folder (Attribute: 0=playlist, 1=folder, 4=smart playlist)
        if rb_playlist.Attribute != 1:
            # Use get_playlist_contents which works for both regular and smart playlists
            try:
                playlist_contents = db.get_playlist_contents(rb_playlist).all()
                for content in playlist_contents:
                    track_id = str(content.ID)

                    # Check if track is already in the hash
                    if track_id in track_map:
                        # Reuse existing track object
                        track = track_map[track_id]
                    else:
                        # Create new track and add to hash
                        track = self._create_track_from_content(content)
                        track_map[track_id] = track

                    tracks.append(track)
            except AttributeError as e:
                # Known pyrekordbox bug with smart playlists using month-based date filters
                # See: https://github.com/dylanljones/pyrekordbox/issues/131
                if "month" in str(e) and "StockDate" in str(e):
                    print(
                        f"WARNING: Smart playlist '{rb_playlist.Name}' uses "
                        "month-based date filters which have a bug in pyrekordbox."
                    )
                    print(
                        "Workaround: Change the smart playlist to use 'week' "
                        "instead of 'month' in the date filter."
                    )
                    print(
                        "This playlist will be skipped until the bug is fixed "
                        "or the playlist is updated."
                    )
                else:
                    # Re-raise if it's a different AttributeError
                    raise

        return tracks

    def get_collection(self) -> Collection:
        """
        Get the complete collection including all playlists and tracks.

        Returns only playlists with no parent. Child playlists are accessible
        through the children property of their parent playlists.

        Returns:
            Collection with top-level playlists with full hierarchy built,
            ordered by Rekordbox sequence
        """
        db = self._get_database()
        all_playlists = []
        playlist_map = {}  # For building parent-child relationships
        seq_map = {}  # For storing Rekordbox sequence order
        track_map: dict[str, Track] = {}  # For storing all unique tracks
        empty_smart_playlists = []  # Track empty smart playlists for warning

        # First pass: Create all playlist objects and store sequence numbers
        for rb_playlist in db.get_playlist():
            # Get track list for this playlist
            tracks = self._get_playlist_tracks(rb_playlist, db, track_map)

            # Detect empty smart playlists (Attribute 4 = smart playlist)
            if rb_playlist.Attribute == 4 and len(tracks) == 0:
                empty_smart_playlists.append(rb_playlist)

            # Create playlist object with parent_id
            playlist = Playlist(
                id=str(rb_playlist.ID),
                name=rb_playlist.Name or "",
                tracks=tracks,
                parent_id=str(rb_playlist.Parent.ID) if rb_playlist.Parent else None,
            )
            all_playlists.append(playlist)
            playlist_map[playlist.id] = playlist
            seq_map[playlist.id] = rb_playlist.Seq

        # Sort all playlists by their Rekordbox sequence order
        all_playlists.sort(key=lambda p: seq_map[p.id])

        # Second pass: Build parent-child relationships with sorted children
        for playlist in all_playlists:
            if playlist.parent_id and playlist.parent_id in playlist_map:
                parent = playlist_map[playlist.parent_id]
                if parent.children is None:
                    parent.children = []
                parent.children.append(playlist)
                playlist.parent = parent

        # Set full name and sort children for each parent by sequence order
        for playlist in all_playlists:
            if playlist.children:
                playlist.children.sort(key=lambda p: seq_map[p.id])

        self._warn_empty_smart_playlists(empty_smart_playlists)

        root_playlists = [p for p in all_playlists if p.parent_id is None]
        return Collection(playlists=root_playlists, tracks=track_map)

    @staticmethod
    def _warn_empty_smart_playlists(empty_smart_playlists: List[Any]) -> None:
        """Print a warning listing smart playlists that came back with no tracks."""
        if not empty_smart_playlists:
            return
        print()
        print(f"WARNING: Found {len(empty_smart_playlists)} smart playlist(s) with 0 tracks:")
        for rb_pl in empty_smart_playlists:
            # Build full path for display
            parent_chain: list = []
            current = rb_pl.Parent
            while current:
                parent_chain.insert(0, current.Name)
                current = current.Parent if hasattr(current, "Parent") else None
            full_path = " / ".join(parent_chain + [rb_pl.Name]) if parent_chain else rb_pl.Name
            print(f"  - {full_path}")
        print("These playlists will be skipped during sync.")
        print("This may be due to a pyrekordbox bug with MyTag smart playlists.")
        print("Try recreating these playlists in Rekordbox to fix the issue.")
        print()

    def create_playlist(self, name: str, tracks: List[Track]) -> str:
        """Create playlist - not supported (read-only)."""
        raise NotImplementedError("Playlist creation not supported - Rekordbox is read-only")

    def delete_playlist(self, playlist_id: str) -> None:
        """Delete playlist - not supported (read-only)."""
        raise NotImplementedError("Playlist deletion not supported - Rekordbox is read-only")

    def follow_artist(self, artist_name: str) -> None:
        """Follow an artist - not supported (source library only)."""
        raise NotImplementedError("Artist following not supported - Rekordbox is source library")

    def get_followed_artists(self) -> List[str]:
        """Get followed artists - not supported (source library only)."""
        raise NotImplementedError("Followed artists not supported - Rekordbox is source library")

    def get_all_tracks(self) -> List[Track]:
        """
        Get all tracks from the collection.

        Returns:
            List of all tracks in the database
        """
        db = self._get_database()
        tracks = []

        for content in db.get_content():
            track = self._create_track_from_content(content)
            tracks.append(track)

        return tracks

    def update_track_metadata(self, track_id: str, title: str, artists: str) -> bool:
        """
        Update track metadata in the database.

        Args:
            track_id: ID of the track to update
            title: New title
            artists: New artists

        Returns:
            True if update was successful
        """
        db = self._get_database()

        # Find the content record using pyrekordbox query syntax
        content = db.get_content(ID=track_id)

        if content is None:
            print(f"WARNING: Track not found for update: {track_id}")
            return False

        # Update the fields
        content.Title = title
        current_artist = content.Artist.Name if content.Artist else ""
        if artists and artists != current_artist:
            # Point only this track at an artist record with the new name. Renaming the
            # linked record would rename the artist on every track that shares it.
            artist = db.get_artist(Name=artists).one_or_none()
            if artist is None:
                artist = db.add_artist(name=artists)
            content.ArtistID = artist.ID

        return True

    def save_changes(self, tracks: list[Track]) -> int:
        """
        Save changes for the provided tracks to the database.

        Args:
            tracks: List of Track objects to save (should only include changed tracks)

        Returns:
            Number of tracks that were successfully updated
        """
        # All provided tracks are assumed to have changes, so just update them
        modified_count = 0

        for track in tracks:
            # Use enhanced_title if available, otherwise use regular title
            title_to_save = track.enhanced_title or track.title

            # Update the track in the database
            success = self.update_track_metadata(track.id, title_to_save, track.artists)
            if success:
                modified_count += 1
            else:
                print(f"WARNING: Failed to update track {track.id}: {title_to_save}")

        # Normal mode: commit to database only if there are changes
        if modified_count > 0 and self._db:
            self._session.commit()
            print("Changes saved to database")
        return modified_count

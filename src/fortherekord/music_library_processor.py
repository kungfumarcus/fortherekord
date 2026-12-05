"""
Music library processing functionality.

Handles title enhancement, artists processing, and text replacements
based on configuration settings.
"""

import re
from typing import Dict, List, Tuple, Optional
from .models import Collection, Track

_ARTIST_SEPARATORS = r",\s*|&\s*|\s+feat\.?\s+|\s+ft\.?\s+|\s+featuring\s+"

# A "[Key]" suffix FTR adds, in any notation Rekordbox shows: classic ("Am", "F#m",
# "Db", "A#/Bb"), Camelot ("8A", "12B") or Open Key ("6d", "11m")
_KEY_SUFFIX = re.compile(r"\s*\[(?:[A-G][#b]?(?:/[A-G][#b]?)?m?|(?:1[0-2]|[1-9])[ABdm])\]$")


def _replace_once(text: str, text_from: str, text_to: str) -> str:
    """
    Replace text_from with text_to, skipping occurrences that are already part of a
    text_to, so running it again on its own output changes nothing ("feat" -> "feat."
    leaves "feat." alone instead of making "feat..").
    """
    if not text_from or text_from not in text:
        return text
    # Where text_from sits inside text_to, e.g. "DJ" at 0 and 3 in "DJ DJ"
    offsets = [i for i in range(len(text_to)) if text_to.startswith(text_from, i)]

    result = []
    pos = 0
    while True:
        found = text.find(text_from, pos)
        if found == -1:
            break
        already = any(found >= k and text.startswith(text_to, found - k) for k in offsets)
        result.append(text[pos:found])
        result.append(text_from if already else text_to)
        pos = found + len(text_from)
    result.append(text[pos:])
    return "".join(result).strip()


class MusicLibraryProcessor:
    """Processes and enhances music library track metadata."""

    def __init__(self, config: Dict) -> None:
        """Initialize with configuration settings."""
        # Use list format for replacements: [{"from": "old", "to": "new"}, ...]
        self.replace_in_title = config.get("replace_in_title", [])
        self.replace_in_artist = config.get("replace_in_artist", [])

        # Configuration for enhancement features - defaults to False for safety
        self.add_key_to_title = config.get("add_key_to_title", False)
        self.add_artist_to_title = config.get("add_artist_to_title", False)
        self.remove_artists_in_title = config.get("remove_artists_in_title", False)

    def process_track(self, track: Track) -> None:
        """
        Process track to enhance title format: "Title - Artist [Key]"
        Modifies the track object in-place.

        Args:
            track: Track object to process (modified in-place)
        """

        # Use original_title if available (cleaned version), otherwise fall back to title
        working_title = (
            track.original_title
            if hasattr(track, "original_title") and track.original_title
            else track.title
        )

        # Clean up whitespace in working title and artists
        working_title = re.sub(r"\s+", " ", working_title).strip()
        if track.artists:
            track.artists = re.sub(r"\s+", " ", track.artists).strip()

        # Extract artists from title if artists field is empty
        # (do this early, before other processing)
        if track.artists == "" and " - " in working_title:
            title_parts = working_title.split(" - ")
            if len(title_parts) == 2:
                extracted_artist = title_parts[1].strip()
                working_title = title_parts[0].strip()
                track.artists = extracted_artist
                print(f"Set artist name for '{working_title}' to '{extracted_artist}'")

        # Apply configured text replacements
        working_title, track.artists = self._apply_text_replacements(working_title, track.artists)

        # Build enhanced title based on configuration
        artists_not_in_title = track.artists
        if track.artists and self.remove_artists_in_title:
            artists_not_in_title, _ = self._split_artists_by_title(working_title, track.artists)

        track.enhanced_title = self._format_enhanced_title(
            working_title, artists_not_in_title, track.key
        )

        # Print detailed change information
        self._print_track_changes(track)

    def _apply_text_replacements(self, title: str, artists: str) -> Tuple[str, str]:
        """Apply configured text replacements to title and artists."""
        for replacement in self.replace_in_title:
            title = _replace_once(title, replacement.get("from", ""), replacement.get("to", ""))

        for replacement in self.replace_in_artist:
            if artists:
                artists = _replace_once(
                    artists, replacement.get("from", ""), replacement.get("to", "")
                )

        return title, artists

    def _print_track_changes(self, track: Track) -> bool:
        """Print detailed information about track changes and return if there was a change."""
        current_title = track.title
        new_title = track.enhanced_title or track.title
        current_artists = getattr(track, "original_artists", "") or ""
        new_artists = track.artists or ""

        has_title_change = current_title != new_title
        has_artist_change = current_artists != new_artists

        if has_title_change and has_artist_change:
            print(
                f"Updating title '{current_title}' to '{new_title}' "
                f"and artists '{current_artists}' to '{new_artists}'"
            )
        elif has_title_change:
            print(f"Updating title '{current_title}' to '{new_title}'")
        elif has_artist_change:
            print(f"Updating '{current_title}' artists '{current_artists}' to '{new_artists}'")

        return has_title_change or has_artist_change

    def _split_artists_by_title(self, title: str, artists: str) -> Tuple[str, str]:
        """Split artists into those not in title and those in title."""
        if not artists:
            return "", ""

        # Split multiple artists
        artists_not_in_title = []
        artists_in_title = []

        title_lower = title.lower()
        for artist in [a.strip() for a in artists.split(",")]:
            if artist.lower() in title_lower:
                artists_in_title.append(artist)
            else:
                artists_not_in_title.append(artist)

        # If every artist is already named in the title, there is nothing left to
        # append - returning the unfiltered `artists` here would re-add exactly the
        # names the title already contains.
        not_in_title_str = ", ".join(artists_not_in_title)
        in_title_str = ", ".join(artists_in_title)

        return not_in_title_str, in_title_str

    def _format_enhanced_title(self, title: str, artists: str, key: Optional[str]) -> str:
        """Format the final enhanced title based on configuration flags."""
        # Start with cleaned title
        enhanced_title = title

        # Add artists if enabled and present
        if artists and self.add_artist_to_title:
            enhanced_title = f"{enhanced_title} - {artists}"

        # Add key if enabled and present
        if key and self.add_key_to_title:
            enhanced_title = f"{enhanced_title} [{key}]"

        return enhanced_title

    def set_original_titles(self, collection: Collection) -> None:
        """
        Set original_title and original_artists by de-enhancing the loaded titles.
        This should be called after loading from database but before processing.
        """
        # Use the existing get_all_tracks method to get all unique tracks
        all_tracks = collection.get_all_tracks()

        for track in all_tracks:
            # De-enhance the title and artists to set as originals
            clean_title = self._clean_title(track.title, track.artists)
            clean_artists = track.artists  # Artists don't need de-enhancement in this case

            track.original_title = clean_title
            track.original_artists = clean_artists

    @staticmethod
    def _split_artists(artists: str) -> List[str]:
        """Split an artist string on common separators: comma, &, feat, ft, featuring."""
        parts = re.split(_ARTIST_SEPARATORS, artists)
        return [a.strip() for a in parts if a.strip()]

    @classmethod
    def _suffix_matches_artists(
        cls, suffix_part: str, artists: str, individual_artists: List[str]
    ) -> bool:
        """True when a " - suffix" on a title names the track's artist(s)."""
        suffix_lower = suffix_part.lower()

        # Suffix is one of the artists (whole names only: "Live" is not "Oliver")
        if any(suffix_lower == artist.lower() for artist in individual_artists):
            return True

        # Suffix matches the full artist field (case-insensitive)
        if artists and suffix_lower == artists.lower():
            return True

        # Suffix is multiple artists (e.g. "Artist1, Artist2") all of which are in the
        # known artist list. The single-artist check above misses this.
        if individual_artists:
            suffix_parts = cls._split_artists(suffix_part)
            if len(suffix_parts) > 1 and all(
                any(sp.lower() == ia.lower() for ia in individual_artists) for sp in suffix_parts
            ):
                return True

        return False

    def _clean_title(self, title: str, artists: str) -> str:
        """
        De-enhance a title by removing artist suffixes and key brackets.
        Uses smart matching - removes " - xxx" when xxx contains ANY of the individual artists.
        """
        if not title:
            return title

        # The trailing "[Key]" is always something *we* added (add_key_to_title), so
        # it is always safe to strip regardless of what precedes it. Requiring a
        # recognized artist right before it meant a key with no matching "- Artist"
        # in front was never stripped, so process_track appended a second "[Key]"
        # on top of it each run.
        # Strip every trailing key, so titles where keys already piled up heal too
        clean_title = title
        while _KEY_SUFFIX.search(clean_title):
            clean_title = _KEY_SUFFIX.sub("", clean_title)
        individual_artists = self._split_artists(artists) if artists else []

        # Keep removing " - anything" from the end while the suffix matches a known artist
        while True:
            match = re.match(r"^(.+) - (.+?)$", clean_title)
            if match and self._suffix_matches_artists(
                match.group(2).strip(), artists, individual_artists
            ):
                clean_title = match.group(1)
                continue

            # No more changes
            break

        return clean_title.strip()

    def check_for_duplicates(self, tracks: List[Track]) -> None:
        """Check for duplicate tracks by title AND artists and print warnings."""
        track_signatures: dict[str, List[Track]] = {}

        for track in tracks:
            # Use enhanced_title if available, otherwise fall back to title
            title = track.enhanced_title or track.title
            artists = track.artists or ""

            # Create a signature combining title and artists for better duplicate detection
            signature = f"{title}|{artists}".lower().strip()

            if signature not in track_signatures:
                track_signatures[signature] = []
            track_signatures[signature].append(track)

        # Report duplicates
        for signature, duplicate_tracks in track_signatures.items():
            if len(duplicate_tracks) > 1:
                title, artists = signature.split("|", 1)
                if artists:
                    print(
                        f"WARNING: {len(duplicate_tracks)} duplicate tracks found: "
                        f"'{title}' by '{artists}'"
                    )
                else:
                    print(
                        f"WARNING: {len(duplicate_tracks)} duplicate tracks found: "
                        f"'{title}' (no artist)"
                    )
                for track in duplicate_tracks:
                    print(f"  - Track ID: {track.id}")

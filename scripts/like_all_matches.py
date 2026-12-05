"""
One-off (throwaway): like every cached match that isn't liked yet.

From now on FTR treats an unliked match as "the user says this is wrong", so before the
first sync with that rule, every existing match must be liked. FTR's own picks that this
likes go in the review playlist; --interactive picks are liked but not reviewed.

Run --fix-spotify-delisted first, so relinked tracks are already liked under their live ID.

    python scripts/like_all_matches.py --dry-run
    python scripts/like_all_matches.py
"""

import sys

from fortherekord.config import load_config
from fortherekord.mapping_cache import MappingCache
from fortherekord.match_review import DEFAULT_REVIEW_PLAYLIST, MatchReviewer
from fortherekord.spotify_account import SpotifyAccount
from fortherekord.spotify_library import SpotifyLibrary


def main() -> None:
    dry_run = "--dry-run" in sys.argv
    config = load_config()
    spotify_config = config["spotify"]
    spotify = SpotifyLibrary(spotify_config["client_id"], spotify_config["client_secret"], config)
    cache = MappingCache()

    # Spotify track ID -> True if the user picked it with --interactive
    matches = {}
    for entry in cache.mappings.values():
        if entry.target_track_id:
            manual = entry.algorithm_version == "manual"
            matches[entry.target_track_id] = matches.get(entry.target_track_id, False) or manual
    print(f"{len(matches)} matched Spotify tracks in the cache")

    reviewer = MatchReviewer(
        SpotifyAccount(spotify),
        cache,
        spotify_config.get("review_playlist", DEFAULT_REVIEW_PLAYLIST),
    )
    reviewer.like_new_matches(matches, dry_run=dry_run)
    print("DRY RUN - nothing was changed" if dry_run else "Done")
    SpotifyLibrary.clear_cache()


if __name__ == "__main__":
    main()

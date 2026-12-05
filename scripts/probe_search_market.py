"""
Probe (read-only): does searching in the user's own market return the copy they liked?

Logs in with the extra user-read-private permission (opens a browser the first time),
prints the market Spotify reports for the account, and compares search results with and
without market=from_token. Uses its own token cache, so the app's login is untouched.

Run from the repo root:  python scripts/probe_search_market.py
"""

from pathlib import Path

import spotipy
from spotipy.oauth2 import CacheFileHandler, SpotifyOAuth

from fortherekord.config import get_config_path, load_config

# (search query, the ID of the copy the user has liked)
CASES = [
    ("Embuss Dark Design, Enoki", "1Gw4uj9l5WzRlANwvFFDQw"),
    ("MILKSHAKE Luci", "1FU0bFADLHKC2cwv4r46YD"),
    ("Dopamine Rush (Redspace Remix) Rauschhaus", "1vMqwCIHCn9JkC5Tr90IHL"),
]
SCOPE = "user-library-read user-read-private"


def main() -> None:
    spotify_config = load_config()["spotify"]
    cache_path = Path(get_config_path()).parent / ".spotify_probe_cache"
    sp = spotipy.Spotify(
        auth_manager=SpotifyOAuth(
            client_id=spotify_config["client_id"],
            client_secret=spotify_config["client_secret"],
            redirect_uri="http://127.0.0.1:8888/callback",
            scope=SCOPE,
            cache_handler=CacheFileHandler(cache_path=str(cache_path)),
        )
    )

    print(f"Your Spotify market: {sp.current_user().get('country')}")
    print()
    for query, liked_id in CASES:
        print(f"'{query}'  (liked copy: {liked_id})")
        for market in (None, "from_token"):
            items = sp.search(q=query, type="track", limit=5, market=market)["tracks"]["items"]
            # With a market, Spotify may relink a track and report the original in linked_from
            ids = [(t.get("linked_from") or {}).get("id") or t["id"] for t in items]
            shown = ", ".join(
                f"{t['id'][:6]}{'*' if i == liked_id else ''}" for t, i in zip(items, ids)
            )
            position = ids.index(liked_id) + 1 if liked_id in ids else None
            verdict = f"liked copy is result #{position}" if position else "liked copy NOT returned"
            print(f"  market={str(market):10} {verdict:28} [{shown}]")
        print()

    cache_path.unlink(missing_ok=True)


if __name__ == "__main__":
    main()

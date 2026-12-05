# Follow Artists Specification

## Scope
Follow artists on Spotify that have enough matched tracks in the synced playlists, and
undo FTR's own follows when they no longer qualify.

## Out of Scope
- Artist analysis from unmatched tracks
- Manual artist selection or curation
- Unfollowing artists the user followed themselves

## Function Points

### Configuration Inputs
- **spotify.follow_threshold**: Minimum number of matched tracks to follow an artist. Artist following only runs when this is set

### Artist Analysis Algorithm
- Runs at the end of each sync, over the tracks in the synced playlists
- Take each track's matched Spotify track (target_track_id not null) from the mapping cache
- Artist IDs per Spotify track are cached in the mapping entry (`"art": [...]`), looked up (50 per request) only when missing
- Count unique matched Spotify tracks per Spotify artist; artists at or above the threshold qualify

### Following Operations
- FTR's own follows are recorded in `FollowedArtists.json` (config folder): `followed` (FTR followed them) and `declined` (FTR followed them, then the user unfollowed)
- Check which qualifying and FTR-followed artists the user currently follows (40 per request)
- An FTR-followed artist the user no longer follows moves to `declined` and is never followed again
- Follow qualifying artists that aren't followed and aren't declined; add them to `followed`
- Unfollow artists in `followed` that no longer qualify; remove them from `followed`
- Artists the user followed themselves are never unfollowed
- Log each follow and unfollow with the artist's name; dry-run reports only

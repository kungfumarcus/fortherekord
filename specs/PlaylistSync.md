# Playlist Synchronization Specification

## Scope
Generic playlist synchronization between different music platforms using adapter interfaces.
Creates and manages playlists with configurable prefix, deleting only prefixed playlists for safety.
Reads sync_playlist configuration section for platform-agnostic settings.

## Out of Scope
NOTE: remove this section once the corresponding specs are created for these two items
- Smart playlist creation based on MyTag values (separate component)
- Artist following functionality (separate component) 

## Function Points

### Configuration Inputs
- **sync_playlist.playlist_prefix**: Prefix for created playlists (minimum 2 characters, must contain space/hyphen/underscore)
- **sync_playlist.playlist_separator**: Character between prefix and playlist name (default: space)
- **ignore_playlists**: List of playlist names to exclude from synchronization
- **exclude_playlist_names**: Source playlist names to exclude when generating target playlist names

### Adapter Interface
Uses the generic music platform interface defined in [MusicLibraryInterface.md](MusicLibraryInterface.md) to work with any music service.

### Playlist Synchronization Algorithm

#### Source Playlist Processing
- Load all playlists from source library adapter (filtering handled by source adapter)
- For each source playlist:
  - Generate target playlist name: prefix + separator + source_name
  - Clean target playlist name by removing patterns from exclude_playlist_names
  - Load all tracks from source playlist

#### Target Platform Analysis
- Load existing playlists from target library adapter that match the configured prefix
- Build mapping from generated target playlist names to existing target playlist IDs

#### Track Matching Phase
- For each track in source playlists:
  - Use FileMatching component to find corresponding target platform track
  - Build list of matched tracks for each playlist
  - Track unmapped tracks for reporting

#### Playlist Creation/Update
- For each source playlist:
  - Check if target playlist exists (by name)
  - If not exists: create new playlist with prefix + separator + name
  - If exists: replace all tracks in existing playlist with new track list (this is faster than updating tracks individually)
  - Only operate on target playlists matching the configured prefix

#### Match Review (through Liked Songs)
- Invariant: every matched track in the synced playlists is liked on Spotify
- **Before matching**, check the liked status of every matched track in the synced playlists:
  - A match that is not liked was unliked by the user: record its Spotify ID as rejected for the Rekordbox track and mark it pending, so it is searched again this sync
  - Searches never return a rejected Spotify ID for that Rekordbox track
  - A rejected Spotify ID that is liked again is removed from the rejection lists
  - If more than `spotify.max_unlikes_per_sync` (default 50) matches are unliked, reject none and warn
- **After matching**, every new match that isn't liked is liked; those FTR picked automatically (not `--interactive`) are appended to the review playlist (`spotify.review_playlist`, default "fortherekord review"), created if missing. FTR never removes tracks from it
- The review playlist is never treated as an orphaned prefixed playlist
- Rejections are stored in the mapping cache (`"rej": [...]`) and survive `--remap`
- Dry-run reports but never likes, rejects or edits playlists

#### Fix Delisted Likes (`--fix-spotify-delisted`, separate run mode)
- Read Liked Songs with `market=from_token`
- Relinked track (`linked_from` set): like the live `id`, unlike the `linked_from.id`
- Unplayable track (`is_playable: false`): search `isrc:<ISRC>` in the user's market; swap only if exactly one live, non-compilation, non-DJ-mix copy remains (preferring the same album name); otherwise report and leave it
- Repoint mapping cache entries from the old ID to the new one
- Log every swap to `DelistedFixLog.jsonl`; dry-run reports only

#### Cleanup Phase
- Identify target playlists with prefix that no longer exist in source
- Delete these target playlists (safety: only those with matching prefix)
- Generate sync statistics: playlists created, updated, deleted, tracks matched/unmatched, total processing time
- Report results to user with summary of changes made

"""
Basic CLI shell for ForTheRekord.

CLI application with Rekordbox metadata processing functionality.
"""

from typing import Dict, Optional, Any

import click

from fortherekord import __version__
from .config import (
    ConfigValidationError,
    create_default_config,
    get_config_path,
    load_config as config_load_config,
)
from .models import Collection
from .music_library import MusicLibrary
from .playlist_sync import PlaylistSyncService
from .rekordbox_library import RekordboxLibrary
from .music_library_processor import MusicLibraryProcessor
from .delisted_fixer import DelistedFixer
from .mapping_cache import MappingCache
from .spotify_account import SpotifyAccount
from .spotify_library import SpotifyLibrary


def load_config() -> Optional[Dict[str, Any]]:
    """Load and validate configuration, creating a default one only if there is none."""
    try:
        config = config_load_config()
    except ConfigValidationError as e:
        click.echo(f"Error: {e}")
        return None

    # Check if rekordbox library path is configured
    if "rekordbox" not in config or not config["rekordbox"].get("library_path"):
        click.echo("Error: rekordbox library_path not configured")
        if get_config_path().exists():
            # Never overwrite an existing file: it may hold the Spotify credentials
            click.echo(f"Add rekordbox.library_path to {get_config_path()} and run again")
            return None
        click.echo("Creating default config file...")
        create_default_config()
        click.echo(f"Config created at: {get_config_path()}")
        click.echo("Please verify the database path and run again")
        return None

    return config


def load_library(config: Dict[str, Any], dry_run: bool = False) -> RekordboxLibrary:
    """Create and validate RekordboxLibrary, including Rekordbox running check."""
    library_path = config["rekordbox"]["library_path"]
    click.echo(f"Loading Rekordbox library from: {library_path}")

    # Create Rekordbox library
    rekordbox = RekordboxLibrary(config)

    # Connect to Rekordbox database (this triggers the Rekordbox running detection)
    rekordbox._get_database()  # pylint: disable=protected-access

    # Early validation: Check if Rekordbox is running and we need to save changes
    # Skip this check in dry-run mode since we won't be making any changes
    if rekordbox.is_rekordbox_running and not dry_run:
        raise RuntimeError("Rekordbox is currently running")

    if rekordbox.is_rekordbox_running and dry_run:
        click.echo(
            "Note: Rekordbox is running, but continuing in dry-run mode (no changes will be made)"
        )

    return rekordbox


def get_collection_to_process(rekordbox: RekordboxLibrary) -> Collection:
    """Get collection to process and display playlist hierarchy."""
    # Use get_filtered_collection to apply ignore_playlists filtering
    collection = rekordbox.get_filtered_collection()

    # Get all tracks from the collection (automatically deduplicated)
    tracks = collection.get_all_tracks()

    # Count all playlists recursively (excluding folders)
    def count_non_folder_playlists(playlists: list) -> int:
        count = 0
        for playlist in playlists:
            # Count this playlist if it has tracks (not a folder)
            if len(playlist.tracks) > 0:
                count += 1
            # Recursively count children
            if playlist.children:
                count += count_non_folder_playlists(playlist.children)
        return count

    total_playlists = count_non_folder_playlists(collection.playlists)

    # Display summary with counts
    print(f"Loaded {total_playlists} playlist(s) with {len(tracks)} tracks:")
    for playlist in collection.playlists:
        playlist.display_tree(1)

    return collection


def process_tracks(
    collection: Collection,
    music_library: MusicLibrary,
    processor: MusicLibraryProcessor,
    dry_run: bool = False,
) -> None:
    """Process track library, check for duplicates, and save changes."""
    print("Processing playlist metadata...")
    click.echo()

    if dry_run:
        click.echo()
        click.echo("DRY RUN MODE - Previewing track metadata changes")
    else:
        click.echo()
        click.echo("Updating track metadata...")

    # Get all tracks from the collection
    tracks = collection.get_all_tracks()

    # Process each track to enhance titles (modifies tracks in-place)
    if processor is not None:
        for track in tracks:
            processor.process_track(track)

        # Check for duplicates across all tracks (improved to check title AND artists)
        click.echo("Checking for duplicates...")
        processor.check_for_duplicates(tracks)
    else:
        click.echo("Music library processor is disabled - skipping track processing")

    # Get tracks that actually have changes
    changed_tracks = collection.get_changed_tracks()

    # Save changes and get actual count of modified tracks
    click.echo()
    if dry_run:
        click.echo("Would save changes to database...")
        # Count how many tracks would be modified without calling save_changes
        modified_count = len(changed_tracks)
        if modified_count > 0:
            click.echo(f"Would update {modified_count} tracks")
        else:
            click.echo("No changes needed")
            click.echo()
    else:
        click.echo("Saving changes to database...")
        # Only save tracks that actually have changes
        saved_count = music_library.save_changes(changed_tracks)
        if saved_count > 0:
            click.echo(f"Successfully updated {saved_count} tracks")
        else:
            click.echo("No changes needed")
            click.echo()


def _process_collection(
    config: Dict[str, Any], collection: Collection, rekordbox: RekordboxLibrary, dry_run: bool
) -> bool:
    """Run the title processor over the collection. Returns False if there are no tracks."""
    # Set original titles by de-enhancing loaded titles (for Spotify matching)
    processor_config = config.get("processor")
    if processor_config:
        processor = MusicLibraryProcessor(processor_config)
    else:
        # Even if processor is disabled, we still need to set original titles
        MusicLibraryProcessor({}).set_original_titles(collection)

    if not collection.get_all_tracks():
        click.echo("No tracks found to process")
        return False

    if processor_config:
        process_tracks(collection, rekordbox, processor, dry_run=dry_run)
    else:
        click.echo("Skipping track processing (processor is disabled)")
        click.echo("No changes needed")
    return True


def _sync_spotify(
    config: Dict[str, Any],
    rekordbox: RekordboxLibrary,
    collection: Collection,
    dry_run: bool,
    interactive: bool,
    remap: Optional[str],
) -> None:
    """Authenticate with Spotify using OAuth and sync the playlists."""
    try:
        spotify = _connect_spotify(config)
        if spotify is None:
            return

        sync_service = PlaylistSyncService(rekordbox, spotify, config)

        if remap is not None:
            # --remap on its own clears everything; a dry run clears in memory only
            sync_service.clear_cache(remap or None, dry_run=dry_run)
        sync_service.sync_collection(collection, dry_run=dry_run, interactive=interactive)

        click.echo("Spotify playlist sync complete.")
    except (ValueError, ConnectionError, OSError) as e:
        click.echo(f"Failed to authenticate with Spotify: {e}")


def _connect_spotify(config: Dict[str, Any]) -> Optional[SpotifyLibrary]:
    """Log in to Spotify, or explain what's missing and return None."""
    spotify_config = config.get("spotify", {})
    if not spotify_config.get("client_id") or not spotify_config.get("client_secret"):
        click.echo("Spotify credentials not configured")
        click.echo(f"Please add spotify client_id and client_secret to {get_config_path()}")
        return None

    spotify = SpotifyLibrary(spotify_config["client_id"], spotify_config["client_secret"], config)
    click.echo(
        f"Authenticated with Spotify as user: {spotify.user_id} "
        f"(searching in market: {spotify.country or 'unknown'})"
    )
    click.echo()
    return spotify


def _fix_spotify_delisted(config: Dict[str, Any], dry_run: bool) -> None:
    """Swap delisted tracks in Liked Songs (and FTR's matches) for their live copies."""
    try:
        spotify = _connect_spotify(config)
        if spotify is None:
            return
        DelistedFixer(SpotifyAccount(spotify), MappingCache()).run(dry_run=dry_run)
    except (ValueError, ConnectionError, OSError) as e:
        click.echo(f"Failed to fix delisted tracks: {e}")


@click.command()
@click.version_option(version=__version__)
@click.option("--dry-run", is_flag=True, help="Preview changes without making them")
@click.option("--interactive", is_flag=True, help="Interactively choose track matches")
@click.option(
    "--remap",
    default=None,
    is_flag=False,
    flag_value="",
    help=(
        "Clear existing track mappings; on its own clears all (options: 'basic', "
        "'manual', 'null' for failed mappings only, 'unmatched' for tracks you "
        "left unmatched)"
    ),
)
@click.option(
    "--fix-spotify-delisted",
    is_flag=True,
    help=(
        "Only swap delisted tracks in your Spotify Liked Songs for their live copies "
        "(Rekordbox is not touched)"
    ),
)
def cli(
    dry_run: bool, interactive: bool, remap: Optional[str], fix_spotify_delisted: bool
) -> None:  # pylint: disable=too-many-return-statements
    """
    ForTheRekord - Process Rekordbox track metadata.

    Enhances track titles to standardized format: "Title - Artist [Key]"
    """
    try:
        config = load_config()
        if not config:
            return

        if fix_spotify_delisted:
            _fix_spotify_delisted(config, dry_run)
            return

        try:
            rekordbox = load_library(config, dry_run)

            collection = get_collection_to_process(rekordbox)

            # IMMEDIATELY set original titles after loading, before any processing
            temp_processor = MusicLibraryProcessor({})
            temp_processor.set_original_titles(collection)

            if not _process_collection(config, collection, rekordbox, dry_run):
                return

            _sync_spotify(config, rekordbox, collection, dry_run, interactive, remap)

        except RuntimeError:
            # Handle Rekordbox running error
            click.echo("ERROR: Rekordbox is currently running.")
            click.echo("Please close Rekordbox completely before running ForTheRekord.")
            click.echo("This prevents database corruption during metadata updates.")
        except FileNotFoundError:
            click.echo("Error: Rekordbox database not found at configured path")
            click.echo(f"Please check the path in {get_config_path()}")
        except (OSError, ValueError, ImportError) as e:
            click.echo(f"Error loading Rekordbox library: {e}")

    finally:
        # Always clear Spotify cache at the end to prevent stale token issues
        SpotifyLibrary.clear_cache()


if __name__ == "__main__":
    cli()  # pylint: disable=no-value-for-parameter  # Click handles args

"""
Regression tests for reported bugs, one class per bug, named after what must hold.
"""

from unittest.mock import Mock, patch

import pytest

from fortherekord.config import ConfigValidationError, load_config, validate_config
from fortherekord.mapping_cache import MappingCache
from fortherekord.models import Collection, Playlist, Track
from fortherekord.music_library_processor import MusicLibraryProcessor
from fortherekord.playlist_sync import PlaylistSyncService
from fortherekord.rekordbox_library import RekordboxLibrary
from .conftest import create_collection, create_playlist, silence_click_echo
from .test_main import run_cli_command


@pytest.fixture
def config_path(tmp_path, monkeypatch):
    path = tmp_path / "config.yaml"
    monkeypatch.setenv("FORTHEREKORD_CONFIG_PATH", str(path))
    return path


@pytest.fixture
def cache(config_path):  # pylint: disable=unused-argument,redefined-outer-name
    return MappingCache()


def rb_track(track_id, title="Song", artist="Artist"):
    return Track(
        id=track_id, title=title, artists=artist, original_title=title, original_artists=artist
    )


def make_service(cache, config_extra=None):  # pylint: disable=redefined-outer-name
    spotify = Mock()
    spotify.sp = Mock()
    spotify.user_id = "test_user"
    spotify.get_playlists.return_value = []
    spotify.get_playlist_tracks.return_value = []
    spotify.get_liked_status.side_effect = lambda ids: {i: False for i in ids}
    spotify.sp.current_user_playlist_create.return_value = {"id": "new_playlist"}
    spotify.last_match_manual = False
    config = {"spotify": {"playlist_prefix": "rb ", **(config_extra or {})}}
    with patch("fortherekord.playlist_sync.MappingCache", return_value=cache):
        service = PlaylistSyncService(Mock(), spotify, config)
    return service, spotify


def sync(service, collection, **kwargs):
    with silence_click_echo(), patch("builtins.print"):
        service.sync_collection(collection, **kwargs)


class TestDryRunSavesNoMatches:
    """Bug 1: a dry run must not store matches, or the next run reads them as unliked."""

    def test_dry_run_match_is_not_saved(self, cache, config_path):
        service, spotify = make_service(cache)
        spotify.search_track.return_value = "sp_new"
        collection = create_collection(playlists=[create_playlist(tracks=[rb_track("rb1")])])

        sync(service, collection, dry_run=True)

        assert MappingCache().get_mapping("rb1") is None
        assert not config_path.with_name("RekordBoxSpotifyMapping.json").exists() or (
            "rb1" not in config_path.with_name("RekordBoxSpotifyMapping.json").read_text()
        )

    def test_real_run_after_dry_run_rejects_nothing(self, cache):
        service, spotify = make_service(cache)
        spotify.search_track.return_value = "sp_new"
        collection = create_collection(playlists=[create_playlist(tracks=[rb_track("rb1")])])
        sync(service, collection, dry_run=True)

        service, spotify = make_service(MappingCache())
        spotify.search_track.return_value = "sp_new"
        sync(service, collection)

        assert service.mapping_cache.get_mapping("rb1").target_track_id == "sp_new"
        assert service.mapping_cache.get_rejected("rb1") == []


class TestBrokenConfigIsNeverOverwritten:
    """Bug 2: a config that can't be parsed is reported, not replaced with defaults."""

    def test_parse_error_names_file_and_line(self, config_path):
        config_path.write_text("rekordbox:\n  library_path: [unclosed\n", encoding="utf-8")

        with pytest.raises(ConfigValidationError) as error:
            load_config()

        assert str(config_path) in str(error.value)
        assert "line" in str(error.value)

    def test_cli_leaves_broken_config_untouched(self, config_path):
        broken = "rekordbox:\n  library_path: [unclosed\nspotify:\n  client_secret: keep-me\n"
        config_path.write_text(broken, encoding="utf-8")

        result = run_cli_command([])

        assert config_path.read_text(encoding="utf-8") == broken
        assert "line" in result.output

    def test_existing_config_without_library_path_is_not_overwritten(self, config_path):
        original = "spotify:\n  client_id: abc\n"
        config_path.write_text(original, encoding="utf-8")

        run_cli_command([])

        assert config_path.read_text(encoding="utf-8") == original


def content_with_artist(name):
    content = Mock()
    content.Artist = Mock() if name is not None else None
    if name is not None:
        content.Artist.Name = name
    return content


def library_with(content, existing_artist=None):
    db = Mock()
    db.get_content.return_value = content
    db.get_artist.return_value.one_or_none.return_value = existing_artist
    db.add_artist.return_value = Mock(ID="new_artist_id")
    library = RekordboxLibrary({"rekordbox": {"library_path": "/test/db.edb"}})
    library._db = db  # pylint: disable=protected-access
    return library, db


class TestArtistSaveRelinksOnlyThisTrack:
    """Bugs 3 and 4: saving an artist relinks this track, never renames a shared record."""

    def test_new_artist_name_creates_record_and_leaves_shared_one_alone(self):
        content = content_with_artist("Old Artist")
        library, db = library_with(content)

        assert library.update_track_metadata("1", "Song", "New Artist")

        assert content.Artist.Name == "Old Artist"
        db.add_artist.assert_called_once_with(name="New Artist")
        assert content.ArtistID == "new_artist_id"

    def test_existing_artist_record_is_reused(self):
        content = content_with_artist("Old Artist")
        library, db = library_with(content, existing_artist=Mock(ID="existing_id"))

        library.update_track_metadata("1", "Song", "Known Artist")

        db.add_artist.assert_not_called()
        assert content.ArtistID == "existing_id"

    def test_track_without_artist_gets_one(self):
        content = content_with_artist(None)
        library, db = library_with(content)

        library.update_track_metadata("1", "Song", "Someone")

        db.add_artist.assert_called_once_with(name="Someone")
        assert content.ArtistID == "new_artist_id"

    def test_unchanged_artist_touches_nothing(self):
        content = content_with_artist("Same")
        library, db = library_with(content)

        library.update_track_metadata("1", "New Title", "Same")

        db.get_artist.assert_not_called()
        db.add_artist.assert_not_called()
        assert content.Title == "New Title"


class TestArtistOnlyChangeIsSaved:
    """Bug 5: a track whose artist changed but title didn't is still saved."""

    def test_artist_change_alone_counts_as_change(self):
        track = rb_track("1", artist="DJ X")
        track.artists = "DJ Y"
        collection = Collection(playlists=[], tracks={"1": track})

        assert collection.get_changed_tracks() == [track]


class TestOnlyUserPicksAreManual:
    """Bug 6: in --interactive, automatic matches are still reviewed and stored as basic."""

    def test_automatic_match_in_interactive_run_is_not_manual(self, cache):
        service, spotify = make_service(cache)
        spotify.search_track.return_value = "sp_auto"
        spotify.last_match_manual = False
        collection = create_collection(playlists=[create_playlist(tracks=[rb_track("rb1")])])

        sync(service, collection, interactive=True)

        assert cache.get_mapping("rb1").algorithm_version != "manual"
        spotify.sp.playlist_add_items.assert_any_call("new_playlist", ["sp_auto"])

    def test_user_pick_is_manual(self, cache):
        service, spotify = make_service(cache)
        spotify.search_track.return_value = "sp_pick"
        spotify.last_match_manual = True
        collection = create_collection(playlists=[create_playlist(tracks=[rb_track("rb1")])])

        sync(service, collection, interactive=True)

        assert cache.get_mapping("rb1").algorithm_version == "manual"
        assert service.new_matches == {"sp_pick": True}

    def test_search_reports_whether_user_picked(self):
        from fortherekord.spotify_library import (  # pylint: disable=import-outside-toplevel
            SpotifyLibrary,
        )

        library = SpotifyLibrary.__new__(SpotifyLibrary)
        library.sp = Mock()
        library.sp.search.return_value = {
            "tracks": {"items": [{"id": "x", "name": "Other", "artists": [{"name": "Nobody"}]}]}
        }
        library._get_liked_status = Mock(return_value={})  # pylint: disable=protected-access
        library._interactive_track_selection = Mock(  # pylint: disable=protected-access
            return_value="x"
        )
        assert library.search_track("Song", "Artist", interactive=True) == "x"
        assert library.last_match_manual is True

        library.sp.search.return_value = {
            "tracks": {"items": [{"id": "y", "name": "Song", "artists": [{"name": "Artist"}]}]}
        }
        with patch("builtins.print"):
            assert library.search_track("Song", "Artist", interactive=True) == "y"
        assert library.last_match_manual is False


class TestUnreadablePlaylistKeepsSpotifyPlaylist:
    """Bug 8: an empty (possibly unreadable) smart playlist doesn't delete its Spotify copy."""

    def test_empty_playlist_is_not_orphan_deleted(self, cache):
        service, spotify = make_service(cache)
        spotify.get_playlists.return_value = [Playlist(id="sp_smart", name="rb Smart", tracks=[])]
        collection = create_collection(playlists=[Playlist(id="1", name="Smart", tracks=[])])

        sync(service, collection)

        spotify.sp.current_user_unfollow_playlist.assert_not_called()

    def test_playlist_gone_from_rekordbox_is_still_deleted(self, cache):
        service, spotify = make_service(cache)
        spotify.get_playlists.return_value = [Playlist(id="sp_gone", name="rb Gone", tracks=[])]

        sync(service, create_collection(playlists=[]))

        spotify.sp.current_user_unfollow_playlist.assert_called_once_with("sp_gone")


class TestFallbackRunsWhenSearchFindsNothing:
    """Bug 9: the fallback searches also run when the first search returns nothing."""

    def test_no_results_tries_fallback(self):
        from fortherekord.spotify_library import (  # pylint: disable=import-outside-toplevel
            SpotifyLibrary,
        )

        library = SpotifyLibrary.__new__(SpotifyLibrary)
        library.sp = Mock()
        library.sp.search.return_value = {"tracks": {"items": []}}
        library._fallback_search = Mock(return_value="sp_fallback")  # pylint: disable=W0212

        assert library.search_track("Song (Original Mix)", "A & B") == "sp_fallback"
        library._fallback_search.assert_called_once()  # pylint: disable=protected-access


class TestConfigValidationChecksRealKeys:
    """Bug 10: validation checks the processor replacement lists actually used."""

    @pytest.mark.parametrize("key", ["replace_in_title", "replace_in_artist"])
    def test_processor_list_must_be_a_list(self, key):
        with pytest.raises(ConfigValidationError, match=key):
            validate_config({"processor": {key: "nonsense"}})

    @pytest.mark.parametrize("key", ["replace_in_title", "replace_in_artist"])
    def test_processor_entries_need_from_and_to(self, key):
        with pytest.raises(ConfigValidationError, match="missing required 'to'"):
            validate_config({"processor": {key: [{"from": "x"}]}})

    def test_library_path_must_be_a_string(self):
        with pytest.raises(ConfigValidationError, match="library_path must be a string"):
            validate_config({"rekordbox": {"library_path": 123}})


class TestRemapWithoutValue:
    """Bug 11: --remap on its own clears everything."""

    @patch("fortherekord.main._sync_spotify")
    @patch("fortherekord.main._process_collection", return_value=True)
    @patch("fortherekord.main.get_collection_to_process")
    @patch("fortherekord.main.load_library")
    @patch("fortherekord.main.load_config")
    def test_bare_remap_is_accepted(self, load, _lib, _coll, _proc, sync_spotify):
        load.return_value = {"rekordbox": {"library_path": "x"}}

        result = run_cli_command(["--remap"])

        assert result.exit_code == 0, result.output
        assert sync_spotify.call_args.args[-1] == ""


class TestKeysNeverStack:
    """Bug 12: every key format FTR adds is stripped again, so keys don't pile up."""

    @pytest.mark.parametrize("key", ["8A", "12B", "1A", "Am", "F#m", "Db", "Ebm", "6d", "11m"])
    def test_key_is_stripped(self, key):
        processor = MusicLibraryProcessor({"add_key_to_title": True})
        assert processor._clean_title(f"Song [{key}]", "") == "Song"  # pylint: disable=W0212

    def test_camelot_key_added_once_per_run(self):
        processor = MusicLibraryProcessor({"add_key_to_title": True})
        track = Track(
            id="1", title="Song [8A]", artists="A", original_title="", original_artists="A"
        )
        track.key = "8A"
        track.original_title = processor._clean_title(track.title, "A")  # pylint: disable=W0212
        with patch("builtins.print"):
            processor.process_track(track)
        assert track.enhanced_title == "Song [8A]"


class TestReplacementsAreIdempotent:
    """Bug 13: running a replacement again on its own output changes nothing."""

    @pytest.mark.parametrize(
        "text_from,text_to,before,after",
        [
            ("feat", "feat.", "A feat B", "A feat. B"),
            ("feat", "feat.", "A feat. B", "A feat. B"),
            ("DJ", "DJ DJ", "DJ X", "DJ DJ X"),
            ("DJ", "DJ DJ", "DJ DJ X", "DJ DJ X"),
            (" (Original Mix)", "", "Song (Original Mix)", "Song"),
        ],
    )
    def test_replacement_runs_once(self, text_from, text_to, before, after):
        processor = MusicLibraryProcessor(
            {
                "replace_in_title": [{"from": text_from, "to": text_to}],
                "replace_in_artist": [{"from": text_from, "to": text_to}],
            }
        )
        title, artists = processor._apply_text_replacements(before, before)  # pylint: disable=W0212
        assert title == after
        assert artists == after


class TestTitleSuffixNeedsWholeArtistName:
    """Bug 14: " - X" is only removed when X is a whole artist name."""

    def test_part_of_an_artist_name_is_kept(self):
        processor = MusicLibraryProcessor({})
        assert (
            processor._clean_title("Song - Live", "Oliver") == "Song - Live"
        )  # pylint: disable=W0212

    def test_whole_artist_name_is_removed(self):
        processor = MusicLibraryProcessor({})
        assert (
            processor._clean_title("Song - oliver", "Oliver, Someone") == "Song"
        )  # pylint: disable=W0212

    def test_several_whole_artists_are_removed(self):
        processor = MusicLibraryProcessor({})
        assert processor._clean_title("Song - A & B", "A, B") == "Song"  # pylint: disable=W0212


class TestRemapInDryRunClearsNothing:
    """Bug 15: --remap with --dry-run previews the clear without saving it."""

    def test_dry_run_remap_keeps_stored_mappings(self, cache):
        cache.set_mapping("rb1", "sp1")
        cache.save_cache()
        service, _ = make_service(cache)

        with silence_click_echo():
            service.clear_cache(dry_run=True)

        assert MappingCache().get_mapping("rb1").target_track_id == "sp1"


class TestClashingPlaylistNames:
    """Bug 16: two playlists that clean to the same Spotify name aren't both synced to it."""

    def test_later_clashing_playlist_is_skipped_with_warning(self, cache):
        service, spotify = make_service(cache, {"exclude_from_playlist_names": ["Old"]})
        spotify.search_track.side_effect = lambda title, *a, **k: f"sp_{title}"
        collection = create_collection(
            playlists=[
                create_playlist("1", "House", tracks=[rb_track("rb1", title="One")]),
                create_playlist("2", "House Old", tracks=[rb_track("rb2", title="Two")]),
            ]
        )

        with patch("fortherekord.playlist_sync.click.echo") as echo, patch("builtins.print"):
            service.sync_collection(collection)

        created = [
            c.kwargs.get("name") for c in spotify.sp.current_user_playlist_create.call_args_list
        ]
        assert created.count("rb House") == 1
        output = " ".join(str(c.args[0]) for c in echo.call_args_list if c.args)
        assert "House Old" in output and "same Spotify name" in output


class TestDryRunShowsPlaylistEdits:
    """Minor: a dry run prints how many tracks would be added and removed."""

    def test_dry_run_prints_adds_and_removes(self, cache):
        service, spotify = make_service(cache)
        cache.set_mapping("rb1", "sp_keep")
        cache.set_mapping("rb2", "sp_add")
        spotify.get_playlists.return_value = [
            Playlist(id="sp_list", name="rb Test Playlist", tracks=[])
        ]
        spotify.get_playlist_tracks.return_value = [
            rb_track("sp_keep"),
            rb_track("sp_drop"),
        ]
        spotify.get_liked_status.side_effect = lambda ids: {i: True for i in ids}
        collection = create_collection(
            playlists=[create_playlist(tracks=[rb_track("rb1"), rb_track("rb2")])]
        )

        with patch("fortherekord.playlist_sync.click.echo") as echo, patch("builtins.print"):
            service.sync_collection(collection, dry_run=True)

        output = " ".join(str(c.args[0]) for c in echo.call_args_list if c.args)
        assert "+1" in output and "-1" in output


class TestIncludeListedPlaylistAnywhere:
    """include_playlists: a listed playlist syncs wherever it sits; a listed folder
    brings everything inside it."""

    def make_library(self, include):
        from fortherekord.rekordbox_library import (  # pylint: disable=import-outside-toplevel
            RekordboxLibrary as Library,
        )

        library = Library({"rekordbox": {"library_path": "x", "include_playlists": include}})
        return library

    def tree(self):
        leaf = Playlist(id="3", name="Deep", tracks=[rb_track("t1")])
        sub = Playlist(id="2", name="Sub", tracks=[], children=[leaf])
        other = Playlist(id="5", name="Other", tracks=[rb_track("t2")])
        top = Playlist(id="1", name="Top", tracks=[], children=[sub, other])
        return [top, Playlist(id="4", name="Elsewhere", tracks=[rb_track("t3")])]

    def all_names(self, playlists):
        names = []
        for playlist in playlists:
            names.append(playlist.name)
            names.extend(self.all_names(playlist.children or []))
        return names

    def test_nested_playlist_listed_alone_is_kept(self):
        library = self.make_library(["Deep"])
        kept = library._filter_playlists(self.tree())  # pylint: disable=protected-access
        names = self.all_names(kept)
        assert "Deep" in names
        assert "Other" not in names
        assert "Elsewhere" not in names

    def test_listed_folder_keeps_everything_inside(self):
        library = self.make_library(["Top"])
        kept = library._filter_playlists(self.tree())  # pylint: disable=protected-access
        names = self.all_names(kept)
        assert {"Top", "Sub", "Deep", "Other"} <= set(names)
        assert "Elsewhere" not in names

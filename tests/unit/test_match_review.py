"""
Tests for reviewing Spotify matches through Liked Songs: rejected matches, liking new
matches, the review playlist, artist following and fixing delisted likes.
"""

import json
from unittest.mock import Mock, patch

import pytest

from fortherekord.artist_follower import ArtistFollower
from fortherekord.delisted_fixer import DelistedFixer
from fortherekord.mapping_cache import MappingCache
from fortherekord.match_review import MatchReviewer
from fortherekord.models import Playlist, Track
from fortherekord.playlist_sync import PlaylistSyncService
from fortherekord.spotify_account import SpotifyAccount
from fortherekord.spotify_library import SpotifyLibrary
from .conftest import create_collection, create_playlist, create_track, silence_click_echo


@pytest.fixture
def cache(tmp_path, monkeypatch):
    """A real MappingCache stored in a temporary folder."""
    monkeypatch.setenv("FORTHEREKORD_CONFIG_PATH", str(tmp_path / "config.yaml"))
    return MappingCache()


def spotify_track(track_id, title="Song", artist="Artist"):
    """A Spotify search result item."""
    return {"id": track_id, "name": title, "artists": [{"name": artist}]}


class TestMappingCacheRejections:
    """Rejected matches in the mapping cache."""

    def test_reject_leaves_unmatched_and_remembers_id(self, cache):
        cache.set_mapping("rb1", "sp_wrong")
        assert not cache.should_remap("rb1")

        cache.reject_mapping("rb1", "sp_wrong")

        entry = cache.get_mapping("rb1")
        assert entry.target_track_id is None
        assert entry.algorithm_version == MappingCache.UNMATCHED
        assert not cache.should_remap("rb1")
        assert cache.get_rejected("rb1") == ["sp_wrong"]

    def test_new_match_keeps_rejections(self, cache):
        cache.reject_mapping("rb1", "sp_wrong")
        cache.set_mapping("rb1", "sp_right")

        assert cache.get_mapping("rb1").target_track_id == "sp_right"
        assert cache.get_rejected("rb1") == ["sp_wrong"]
        assert not cache.should_remap("rb1")

    def test_rejecting_twice_does_not_duplicate(self, cache):
        cache.reject_mapping("rb1", "sp_wrong")
        cache.reject_mapping("rb1", "sp_wrong")
        assert cache.get_rejected("rb1") == ["sp_wrong"]

    def test_round_trip_through_file(self, cache):
        cache.set_mapping("rb_plain", "sp1")
        cache.set_mapping("rb_none", None)
        cache.reject_mapping("rb_unmatched", "sp_bad")
        cache.reject_mapping("rb_matched", "sp_bad")
        cache.set_mapping("rb_matched", "sp_good")
        cache.save_cache()

        data = json.loads(cache.cache_file.read_text(encoding="utf-8"))
        assert data["rb_plain"] == {"spid": "sp1", "algo": "basic"}
        assert data["rb_none"] is None
        assert data["rb_unmatched"] == {"spid": None, "algo": "unmatched", "rej": ["sp_bad"]}
        assert data["rb_matched"] == {"spid": "sp_good", "algo": "basic", "rej": ["sp_bad"]}

        reloaded = MappingCache()
        assert not reloaded.should_remap("rb_unmatched")
        assert reloaded.get_rejected("rb_unmatched") == ["sp_bad"]
        assert reloaded.get_mapping("rb_matched").target_track_id == "sp_good"
        assert reloaded.get_rejected("rb_matched") == ["sp_bad"]
        assert reloaded.get_rejected("rb_plain") == []

    def test_find_tracks_matched_to(self, cache):
        cache.set_mapping("rb1", "sp1")
        cache.set_mapping("rb2", "sp1")
        cache.set_mapping("rb3", "sp2")
        assert sorted(cache.find_tracks_matched_to("sp1")) == ["rb1", "rb2"]
        assert cache.find_tracks_matched_to("sp_none") == []

    def test_remap_leaves_unmatched_tracks_alone(self, cache):
        cache.reject_mapping("rb1", "sp_bad")
        cache.set_mapping("rb2", "sp2")
        cache.set_mapping("rb3", None)

        cache.clear_all_mappings()
        cache.clear_mappings_by_algorithm("null")

        assert cache.get_mapping("rb1").algorithm_version == MappingCache.UNMATCHED
        assert not cache.should_remap("rb1")

    def test_liking_again_does_not_replace_a_newer_match(self, cache):
        cache.reject_mapping("rb1", "sp_old")
        cache.set_mapping("rb1", "sp_newer")

        assert cache.restore_rejected("sp_old") == []
        assert cache.get_mapping("rb1").target_track_id == "sp_newer"
        assert cache.get_rejected("rb1") == []

    def test_clear_all_keeps_rejections(self, cache):
        cache.reject_mapping("rb1", "sp_bad")
        cache.set_mapping("rb1", "sp_good")
        cache.set_mapping("rb2", "sp2")

        assert cache.clear_all_mappings() == 2

        assert cache.get_mapping("rb2") is None
        assert cache.should_remap("rb1")
        assert cache.get_rejected("rb1") == ["sp_bad"]

    def test_clear_by_algorithm_keeps_rejections(self, cache):
        cache.reject_mapping("rb1", "sp_bad")
        cache.set_mapping("rb1", "sp_good")
        cache.set_mapping("rb2", "sp2", algorithm_version="manual")

        assert cache.clear_mappings_by_algorithm("basic") == 1

        assert cache.get_mapping("rb2").target_track_id == "sp2"
        assert cache.get_rejected("rb1") == ["sp_bad"]
        assert cache.should_remap("rb1")


class TestSearchSkipsRejected:
    """SpotifyLibrary.search_track never returns an excluded ID."""

    @pytest.fixture
    def client(self):
        with (
            patch("fortherekord.spotify_library.spotipy.Spotify") as mock_spotify_class,
            patch("fortherekord.spotify_library.SpotifyOAuth"),
        ):
            mock_sp = Mock()
            mock_spotify_class.return_value = mock_sp
            mock_sp.current_user.return_value = {"id": "test_user"}
            mock_sp.current_user_saved_tracks_contains.side_effect = lambda ids: [False] * len(ids)
            return SpotifyLibrary("id", "secret"), mock_sp

    def test_skips_rejected_and_picks_next_best(self, client):
        library, mock_sp = client
        mock_sp.search.return_value = {
            "tracks": {
                "items": [
                    spotify_track("sp_wrong", "Test Song", "Test Artist"),
                    spotify_track("sp_right", "Test Song", "Test Artist"),
                ]
            }
        }

        assert library.search_track("Test Song", "Test Artist") == "sp_wrong"
        assert (
            library.search_track("Test Song", "Test Artist", exclude_ids=["sp_wrong"]) == "sp_right"
        )

    def test_liked_duplicate_beats_identical_unliked_match(self, client):
        """Exact matches score above 1.0, so the liked bonus still decides a tie."""
        library, mock_sp = client
        mock_sp.search.return_value = {
            "tracks": {
                "items": [
                    spotify_track("sp_unliked", "Milkshake", "Luci"),
                    spotify_track("sp_liked", "MILKSHAKE", "Luci"),
                ]
            }
        }
        mock_sp.current_user_saved_tracks_contains.side_effect = lambda ids: [
            i == "sp_liked" for i in ids
        ]

        with patch("builtins.print"):
            assert library.search_track("MILKSHAKE", "Luci") == "sp_liked"

    def test_returns_none_when_only_rejected_results(self, client):
        library, mock_sp = client
        mock_sp.search.return_value = {
            "tracks": {"items": [spotify_track("sp_wrong", "Test Song", "Test Artist")]}
        }

        with silence_click_echo():
            result = library.search_track("Test Song", "Test Artist", exclude_ids=["sp_wrong"])
        assert result is None

    def test_fallback_search_skips_rejected(self, client):
        library, mock_sp = client
        poor = spotify_track("sp_poor", "Something Else Entirely", "Nobody")
        wrong = spotify_track("sp_wrong", "Test Song", "A")
        mock_sp.search.side_effect = [
            {"tracks": {"items": [poor]}},  # main search: no good match
            {"tracks": {"items": [wrong]}},  # fallback for artist A
            {"tracks": {"items": [wrong]}},  # fallback for artist B
        ]

        with patch("builtins.print"):
            result = library.search_track("Test Song", "A, B", exclude_ids=["sp_wrong"])
        assert result is None

    def test_get_liked_status_batches(self, client):
        library, mock_sp = client
        ids = [f"sp{i}" for i in range(120)]
        mock_sp.current_user_saved_tracks_contains.side_effect = lambda batch: [
            int(i[2:]) % 2 == 0 for i in batch
        ]

        status = library.get_liked_status(ids)

        assert mock_sp.current_user_saved_tracks_contains.call_count == 3  # 120 / 40
        assert all(
            len(c.args[0]) <= 40 for c in mock_sp.current_user_saved_tracks_contains.call_args_list
        )
        assert status["sp0"] is True
        assert status["sp1"] is False
        assert len(status) == 120


def make_account():
    """A SpotifyAccount over a mocked Spotify client, with nothing liked or followed."""
    spotify = Mock()
    spotify.sp = Mock()
    spotify.user_id = "test_user"
    spotify.get_playlists.return_value = []
    spotify.get_liked_status.side_effect = lambda ids: {i: False for i in ids}
    spotify.sp.current_user_playlist_create.return_value = {"id": "review_id"}
    spotify.sp.current_user_following_artists.side_effect = lambda ids: [False] * len(ids)
    return SpotifyAccount(spotify), spotify


def liked(spotify, *liked_ids):
    """Make exactly these Spotify track IDs liked."""
    spotify.get_liked_status.side_effect = lambda ids: {i: i in liked_ids for i in ids}


def rb_track(track_id, title="Song", artist="Artist"):
    return Track(
        id=track_id, title=title, artists=artist, original_title=title, original_artists=artist
    )


class TestSpotifyAccount:
    """Batching of the account operations."""

    def test_like_and_unlike_batch_by_40(self):
        account, spotify = make_account()
        ids = [f"sp{i}" for i in range(90)]

        account.like_tracks(ids)
        account.unlike_tracks(ids[:10])

        assert [
            len(c.args[0]) for c in spotify.sp.current_user_saved_tracks_add.call_args_list
        ] == [
            40,
            40,
            10,
        ]
        spotify.sp.current_user_saved_tracks_delete.assert_called_once_with(ids[:10])

    def test_like_nothing_makes_no_request(self):
        account, spotify = make_account()
        account.like_tracks([])
        spotify.sp.current_user_saved_tracks_add.assert_not_called()

    def test_saved_tracks_pages_in_users_market(self):
        account, spotify = make_account()
        page2 = {"items": [{"track": {"id": "b"}}], "next": None}
        spotify.sp.current_user_saved_tracks.return_value = {
            "items": [{"track": {"id": "a"}}, {"track": None}],
            "next": "url",
        }
        spotify.sp.next.return_value = page2

        assert [t["id"] for t in account.saved_tracks()] == ["a", "b"]
        spotify.sp.current_user_saved_tracks.assert_called_once_with(limit=50, market="from_token")


class TestRejectUnliked:
    """An unliked match is rejected and the track is left unmatched."""

    def test_unliked_match_is_rejected(self, cache):
        account, spotify = make_account()
        cache.set_mapping("rb1", "sp_kept")
        cache.set_mapping("rb2", "sp_unliked")
        liked(spotify, "sp_kept")
        reviewer = MatchReviewer(account, cache)

        with silence_click_echo():
            reviewer.reject_unliked([rb_track("rb1"), rb_track("rb2")])

        assert cache.get_mapping("rb1").target_track_id == "sp_kept"
        assert cache.get_mapping("rb2").target_track_id is None
        assert cache.get_mapping("rb2").algorithm_version == cache.UNMATCHED
        assert not cache.should_remap("rb2")
        assert cache.get_rejected("rb2") == ["sp_unliked"]

    def test_dry_run_rejects_nothing(self, cache):
        account, _ = make_account()
        cache.set_mapping("rb1", "sp_unliked")

        with silence_click_echo():
            MatchReviewer(account, cache).reject_unliked([rb_track("rb1")], dry_run=True)

        assert cache.get_mapping("rb1").target_track_id == "sp_unliked"

    def test_too_many_unlikes_rejects_nothing(self, cache):
        account, _ = make_account()
        for i in range(3):
            cache.set_mapping(f"rb{i}", f"sp{i}")

        with patch("fortherekord.match_review.click.echo") as echo:
            MatchReviewer(account, cache, max_unlikes_per_sync=2).reject_unliked(
                [rb_track(f"rb{i}") for i in range(3)]
            )

        assert "WARNING" in echo.call_args_list[0].args[0]
        assert all(not cache.should_remap(f"rb{i}") for i in range(3))

    def test_only_tracks_in_synced_playlists_are_checked(self, cache):
        account, spotify = make_account()
        cache.set_mapping("rb_synced", "sp1")
        cache.set_mapping("rb_elsewhere", "sp2")
        liked(spotify, "sp1")

        MatchReviewer(account, cache).reject_unliked([rb_track("rb_synced")])

        spotify.get_liked_status.assert_called_once_with(["sp1"])
        assert not cache.should_remap("rb_elsewhere")

    def test_liking_a_rejected_track_again_unrejects_it(self, cache):
        account, spotify = make_account()
        cache.reject_mapping("rb1", "sp_wrong")
        cache.set_mapping("rb1", "sp_new")
        liked(spotify, "sp_new", "sp_wrong")

        with silence_click_echo():
            MatchReviewer(account, cache).reject_unliked([rb_track("rb1")])

        assert cache.get_rejected("rb1") == []
        assert cache.get_mapping("rb1").target_track_id == "sp_new"

    def test_liking_a_rejected_track_again_restores_the_match(self, cache):
        account, spotify = make_account()
        cache.set_mapping("rb1", "sp_track")
        cache.reject_mapping("rb1", "sp_track")
        liked(spotify, "sp_track")

        with silence_click_echo():
            MatchReviewer(account, cache).reject_unliked([rb_track("rb1")])

        assert cache.get_mapping("rb1").target_track_id == "sp_track"
        assert cache.get_mapping("rb1").algorithm_version == "manual"
        assert cache.get_rejected("rb1") == []

    def test_liking_again_in_dry_run_changes_nothing(self, cache):
        account, spotify = make_account()
        cache.reject_mapping("rb1", "sp_track")
        liked(spotify, "sp_track")

        with silence_click_echo():
            MatchReviewer(account, cache).reject_unliked([rb_track("rb1")], dry_run=True)

        assert cache.get_mapping("rb1").target_track_id is None
        assert cache.get_rejected("rb1") == ["sp_track"]


def with_review_playlist(spotify, *track_ids):
    """Give the account an existing review playlist holding these tracks."""
    spotify.get_playlists.return_value = [
        Playlist(id="review_id", name="fortherekord review", tracks=[])
    ]
    spotify.get_playlist_tracks.return_value = [create_track(t) for t in track_ids]


class TestRemoveUnlikedFromReview:
    """Unliking a track in the review playlist removes it from that playlist."""

    def test_removes_only_unliked_tracks(self, cache):
        account, spotify = make_account()
        with_review_playlist(spotify, "sp_ok", "sp_bad", "sp_bad")
        liked(spotify, "sp_ok")

        with silence_click_echo():
            MatchReviewer(account, cache).remove_unliked_from_review()

        spotify.get_liked_status.assert_called_once_with(["sp_ok", "sp_bad"])
        spotify.sp.playlist_remove_all_occurrences_of_items.assert_called_once_with(
            "review_id", ["sp_bad"]
        )

    def test_all_liked_removes_nothing(self, cache):
        account, spotify = make_account()
        with_review_playlist(spotify, "sp1", "sp2")
        liked(spotify, "sp1", "sp2")

        MatchReviewer(account, cache).remove_unliked_from_review()

        spotify.sp.playlist_remove_all_occurrences_of_items.assert_not_called()

    def test_no_review_playlist_does_nothing(self, cache):
        account, spotify = make_account()

        MatchReviewer(account, cache).remove_unliked_from_review()

        spotify.get_liked_status.assert_not_called()
        spotify.sp.playlist_remove_all_occurrences_of_items.assert_not_called()

    def test_dry_run_removes_nothing(self, cache):
        account, spotify = make_account()
        with_review_playlist(spotify, "sp_bad")

        with silence_click_echo():
            MatchReviewer(account, cache).remove_unliked_from_review(dry_run=True)

        spotify.sp.playlist_remove_all_occurrences_of_items.assert_not_called()

    def test_too_many_unliked_removes_nothing(self, cache):
        account, spotify = make_account()
        with_review_playlist(spotify, "sp1", "sp2", "sp3")

        with patch("fortherekord.match_review.click.echo") as echo:
            MatchReviewer(account, cache, max_unlikes_per_sync=2).remove_unliked_from_review()

        assert "WARNING" in echo.call_args_list[0].args[0]
        spotify.sp.playlist_remove_all_occurrences_of_items.assert_not_called()

    def test_removal_batches_by_100(self, cache):
        account, spotify = make_account()
        ids = [f"sp{i}" for i in range(150)]
        with_review_playlist(spotify, *ids)

        with silence_click_echo():
            MatchReviewer(account, cache, max_unlikes_per_sync=200).remove_unliked_from_review()

        calls = spotify.sp.playlist_remove_all_occurrences_of_items.call_args_list
        assert [c.args for c in calls] == [("review_id", ids[:100]), ("review_id", ids[100:])]


class TestLikeNewMatches:
    """New matches are liked; FTR's own picks also go in the review playlist."""

    def test_likes_unliked_and_reviews_automatic_matches(self, cache):
        account, spotify = make_account()
        liked(spotify, "sp_already")

        with silence_click_echo():
            MatchReviewer(account, cache).like_new_matches(
                {"sp_auto": False, "sp_manual": True, "sp_already": False}
            )

        spotify.sp.current_user_saved_tracks_add.assert_called_once_with(["sp_auto", "sp_manual"])
        spotify.sp.current_user_playlist_create.assert_called_once_with(
            name="fortherekord review", public=False
        )
        spotify.sp.playlist_add_items.assert_called_once_with("review_id", ["sp_auto"])

    def test_adds_to_existing_review_playlist_without_duplicates(self, cache):
        account, spotify = make_account()
        spotify.get_playlists.return_value = [
            Playlist(id="existing", name="fortherekord review", tracks=[])
        ]
        spotify.get_playlist_tracks.return_value = [create_track("sp_old")]

        with silence_click_echo():
            MatchReviewer(account, cache).like_new_matches({"sp_old": False, "sp_new": False})

        spotify.sp.current_user_playlist_create.assert_not_called()
        spotify.sp.playlist_add_items.assert_called_once_with("existing", ["sp_new"])

    def test_dry_run_changes_nothing(self, cache):
        account, spotify = make_account()

        with silence_click_echo():
            MatchReviewer(account, cache).like_new_matches({"sp1": False}, dry_run=True)

        spotify.sp.current_user_saved_tracks_add.assert_not_called()
        spotify.sp.current_user_playlist_create.assert_not_called()

    def test_nothing_new_does_nothing(self, cache):
        account, spotify = make_account()
        MatchReviewer(account, cache).like_new_matches({})
        spotify.get_liked_status.assert_not_called()


class TestArtistFollower:
    """Artists with enough matched tracks are followed; FTR only unfollows its own."""

    def setup_tracks(self, cache, spotify, artists_by_track):
        for i, (spid, artists) in enumerate(artists_by_track.items()):
            cache.set_mapping(f"rb{i}", spid)
        spotify.sp.tracks.side_effect = lambda ids: {
            "tracks": [{"artists": [{"id": a} for a in artists_by_track[i]]} for i in ids]
        }
        spotify.sp.artists.side_effect = lambda ids: {
            "artists": [{"id": a, "name": a.upper()} for a in ids]
        }
        return [rb_track(f"rb{i}") for i in range(len(artists_by_track))]

    def test_follows_artists_at_threshold(self, cache):
        account, spotify = make_account()
        tracks = self.setup_tracks(cache, spotify, {"t1": ["a", "b"], "t2": ["a"], "t3": ["c"]})

        with silence_click_echo():
            ArtistFollower(account, cache, threshold=2).update(tracks)

        spotify.sp.user_follow_artists.assert_called_once_with(["a"])
        assert cache.get_mapping("rb0").artists == ["a", "b"]  # cached for next time
        assert json.loads((cache.cache_file.parent / "FollowedArtists.json").read_text()) == {
            "followed": ["a"],
            "declined": [],
        }

    def test_artists_already_followed_by_user_are_left_alone(self, cache):
        account, spotify = make_account()
        tracks = self.setup_tracks(cache, spotify, {"t1": ["a"], "t2": ["a"]})
        spotify.sp.current_user_following_artists.side_effect = lambda ids: [True] * len(ids)

        ArtistFollower(account, cache, threshold=2).update(tracks)

        spotify.sp.user_follow_artists.assert_not_called()

    def test_unfollows_only_artists_ftr_followed(self, cache):
        account, spotify = make_account()
        tracks = self.setup_tracks(cache, spotify, {"t1": ["a"]})
        state = cache.cache_file.parent / "FollowedArtists.json"
        state.write_text(json.dumps({"followed": ["a"], "declined": []}))
        spotify.sp.current_user_following_artists.side_effect = lambda ids: [True] * len(ids)

        with silence_click_echo():
            ArtistFollower(account, cache, threshold=2).update(tracks)

        spotify.sp.user_unfollow_artists.assert_called_once_with(["a"])
        assert json.loads(state.read_text())["followed"] == []

    def test_never_refollows_an_artist_the_user_unfollowed(self, cache):
        account, spotify = make_account()
        tracks = self.setup_tracks(cache, spotify, {"t1": ["a"], "t2": ["a"]})
        state = cache.cache_file.parent / "FollowedArtists.json"
        state.write_text(json.dumps({"followed": ["a"], "declined": []}))
        # not following "a" any more: the user unfollowed it

        ArtistFollower(account, cache, threshold=2).update(tracks)

        spotify.sp.user_follow_artists.assert_not_called()
        assert json.loads(state.read_text()) == {"followed": [], "declined": ["a"]}

    def test_dry_run_changes_nothing(self, cache):
        account, spotify = make_account()
        tracks = self.setup_tracks(cache, spotify, {"t1": ["a"], "t2": ["a"]})

        with silence_click_echo():
            ArtistFollower(account, cache, threshold=2).update(tracks, dry_run=True)

        spotify.sp.user_follow_artists.assert_not_called()
        assert not (cache.cache_file.parent / "FollowedArtists.json").exists()


def saved(track_id, name="Song", **extra):
    return {
        "id": track_id,
        "name": name,
        "artists": [{"name": "Artist"}],
        "album": {"name": "Album", "album_type": "single"},
        **extra,
    }


class TestDelistedFixer:
    """Swapping delisted liked tracks for their live copies."""

    def run_fixer(self, cache, saved_tracks, search_items=(), dry_run=False):
        account, spotify = make_account()
        spotify.sp.current_user_saved_tracks.return_value = {
            "items": [{"track": t} for t in saved_tracks],
            "next": None,
        }
        spotify.sp.search.return_value = {"tracks": {"items": list(search_items)}}
        with silence_click_echo():
            DelistedFixer(account, cache).run(dry_run=dry_run)
        return spotify

    def test_relinked_track_is_swapped_and_match_repointed(self, cache):
        cache.set_mapping("rb1", "sp_old")
        relinked = saved("sp_live", linked_from={"id": "sp_old"}, is_playable=True)

        spotify = self.run_fixer(cache, [saved("sp_fine", is_playable=True), relinked])

        spotify.sp.current_user_saved_tracks_add.assert_called_once_with(["sp_live"])
        spotify.sp.current_user_saved_tracks_delete.assert_called_once_with(["sp_old"])
        assert cache.get_mapping("rb1").target_track_id == "sp_live"
        log = (cache.cache_file.parent / "DelistedFixLog.jsonl").read_text().splitlines()
        assert json.loads(log[0])["old"] == "sp_old"

    def test_unplayable_track_swapped_to_single_live_isrc_copy(self, cache):
        dead = saved("sp_dead", is_playable=False, external_ids={"isrc": "X1"})
        live = saved("sp_live", is_playable=True)
        dj_mix = saved("sp_mix", "Song - Mixed", is_playable=True, album={"name": "Club (DJ Mix)"})

        spotify = self.run_fixer(cache, [dead], search_items=[dj_mix, live])

        spotify.sp.search.assert_called_once_with(
            q="isrc:X1", type="track", limit=10, market="from_token"
        )
        spotify.sp.current_user_saved_tracks_add.assert_called_once_with(["sp_live"])
        spotify.sp.current_user_saved_tracks_delete.assert_called_once_with(["sp_dead"])

    def test_unclear_or_missing_live_copy_is_left_alone(self, cache):
        dead = saved("sp_dead", is_playable=False, external_ids={"isrc": "X1"})
        no_isrc = saved("sp_noisrc", is_playable=False)
        two = [
            saved("a", is_playable=True, album={"name": "One"}),
            saved("b", is_playable=True, album={"name": "Two"}),
        ]

        spotify = self.run_fixer(cache, [dead, no_isrc], search_items=two)

        spotify.sp.current_user_saved_tracks_add.assert_not_called()
        spotify.sp.current_user_saved_tracks_delete.assert_not_called()

    def test_dry_run_changes_nothing(self, cache):
        cache.set_mapping("rb1", "sp_old")
        relinked = saved("sp_live", linked_from={"id": "sp_old"}, is_playable=True)

        spotify = self.run_fixer(cache, [relinked], dry_run=True)

        spotify.sp.current_user_saved_tracks_add.assert_not_called()
        assert cache.get_mapping("rb1").target_track_id == "sp_old"


class TestSyncWiring:
    """sync_collection rejects unliked matches first and likes new matches last."""

    def make_service(self, cache, config_extra=None):
        spotify = Mock()
        spotify.sp = Mock()
        spotify.user_id = "test_user"
        spotify.get_playlists.return_value = []
        spotify.get_playlist_tracks.return_value = []
        spotify.get_liked_status.side_effect = lambda ids: {i: False for i in ids}
        spotify.sp.current_user_playlist_create.return_value = {"id": "new_playlist"}
        config = {"spotify": {"playlist_prefix": "rb ", **(config_extra or {})}}
        with patch("fortherekord.playlist_sync.MappingCache", return_value=cache):
            service = PlaylistSyncService(Mock(), spotify, config)
        return service, spotify

    def test_unliked_match_is_left_unmatched_not_searched(self, cache):
        service, spotify = self.make_service(cache)
        cache.set_mapping("rb1", "sp_wrong")
        liked(spotify)  # nothing liked: the user unliked sp_wrong
        collection = create_collection(playlists=[create_playlist(tracks=[rb_track("rb1")])])

        with silence_click_echo(), patch("builtins.print"):
            service.sync_collection(collection)

        spotify.search_track.assert_not_called()
        assert cache.get_mapping("rb1").target_track_id is None
        assert cache.get_rejected("rb1") == ["sp_wrong"]
        spotify.sp.current_user_saved_tracks_add.assert_not_called()

    def test_unliked_review_track_is_removed_from_review(self, cache):
        service, spotify = self.make_service(cache)
        with_review_playlist(spotify, "sp_bad")

        with silence_click_echo(), patch("builtins.print"):
            service.sync_collection(create_collection())

        spotify.sp.playlist_remove_all_occurrences_of_items.assert_called_once_with(
            "review_id", ["sp_bad"]
        )

    def test_remap_unmatched_searches_again_skipping_rejected(self, cache):
        service, spotify = self.make_service(cache)
        cache.set_mapping("rb1", "sp_wrong")
        cache.reject_mapping("rb1", "sp_wrong")
        liked(spotify)
        spotify.search_track.return_value = "sp_right"
        collection = create_collection(playlists=[create_playlist(tracks=[rb_track("rb1")])])

        assert cache.clear_mappings_by_algorithm("unmatched") == 1
        with silence_click_echo(), patch("builtins.print"):
            service.sync_collection(collection)

        spotify.search_track.assert_called_once_with(
            "Song", "Artist", False, exclude_ids=["sp_wrong"]
        )
        assert cache.get_mapping("rb1").target_track_id == "sp_right"

    def test_review_playlist_is_never_orphan_deleted(self, cache):
        service, spotify = self.make_service(cache)
        service.playlist_prefix = "fortherekord"
        spotify.get_playlists.return_value = [
            Playlist(id="review_id", name="fortherekord review", tracks=[])
        ]

        with silence_click_echo():
            service.sync_collection(create_collection())

        spotify.sp.current_user_unfollow_playlist.assert_not_called()

    def test_artist_following_only_when_threshold_configured(self, cache):
        without, _ = self.make_service(cache)
        with_threshold, _ = self.make_service(cache, {"follow_threshold": 3})
        assert without.follower is None
        assert with_threshold.follower.threshold == 3

"""
Tests for music library processing functionality.

Tests the MusicLibraryProcessor class for title enhancement and processing.
"""

from unittest.mock import Mock
from fortherekord.music_library_processor import MusicLibraryProcessor
from .conftest import create_track


class TestMusicLibraryProcessor:
    """Test music library processing functionality."""

    def test_processor_initialization(self):
        """Test processor initializes with config."""
        config = {
            "replace_in_title": [
                {"from": " (Original Mix)", "to": ""},
                {"from": " (Extended Mix)", "to": " (ext)"},
            ],
            "ignore_playlists": ["test playlist"],
        }
        processor = MusicLibraryProcessor(config)
        assert processor.replace_in_title == [
            {"from": " (Original Mix)", "to": ""},
            {"from": " (Extended Mix)", "to": " (ext)"},
        ]

    def test_processor_default_config(self, default_processor_config):
        """Test processor works with empty config."""
        processor = MusicLibraryProcessor(default_processor_config)
        assert processor.replace_in_title == []

    def test_process_track_basic(self, sample_track, default_processor_config, capsys):
        """Test basic title enhancement with output capture."""
        processor = MusicLibraryProcessor(default_processor_config)
        processor.process_track(sample_track)
        assert sample_track.enhanced_title == "Test Song - Test Artist [Am]"
        assert sample_track.artists == "Test Artist"

        # Capture printed output
        captured = capsys.readouterr()
        # Expect output showing title enhancement
        assert "Updating title 'Test Song' to 'Test Song - Test Artist [Am]'" in captured.out

    def test_process_track_no_key(self, sample_track_no_key, default_processor_config):
        """Test title enhancement without key."""
        processor = MusicLibraryProcessor(default_processor_config)
        processor.process_track(sample_track_no_key)
        assert sample_track_no_key.enhanced_title == "Test Song - Test Artist"
        assert sample_track_no_key.artists == "Test Artist"

    def test_process_track_extract_artist_from_title(self, default_processor_config):
        """Test extracting artists from title when artists field is empty."""
        processor = MusicLibraryProcessor(default_processor_config)
        track = create_track(title="Test Song - Test Artist", artists="")
        processor.process_track(track)
        assert track.enhanced_title == "Test Song - Test Artist [Am]"
        assert track.artists == "Test Artist"

    def test_process_track_with_text_replacements(self, default_processor_config):
        """Test title enhancement with various text replacement scenarios."""
        # Start with default config and add text replacements
        config = default_processor_config
        config["replace_in_title"] = [
            {"from": " (Original Mix)", "to": ""},  # Remove completely
            {"from": " (Extended Mix)", "to": " (ext)"},  # Replace with shorter form
            {"from": "feat.", "to": "ft."},  # Replace feat. with ft.
            {"from": "remove_me", "to": ""},  # Empty string should remove text
        ]
        config["replace_in_artist"] = [
            {"from": "DJTester", "to": "DJ Tester"},  # Space out DJ names
            {"from": "feat.", "to": "ft."},  # Replace feat. with ft. in artists too
        ]
        processor = MusicLibraryProcessor(config)

        # Test removal of original mix
        track1 = create_track(title="Test Song (Original Mix)")
        processor.process_track(track1)
        assert track1.enhanced_title == "Test Song - Test Artist [Am]"

        # Test replacement mapping
        track2 = create_track(title="Test Song (Extended Mix)")
        processor.process_track(track2)
        assert track2.enhanced_title == "Test Song (ext) - Test Artist [Am]"

        # Test replacement in both title and artists
        track3 = create_track(title="Song feat. Someone", artists="Artist feat. Other", key="Dm")
        processor.process_track(track3)
        # Check that replacements happened in enhanced_title and artists field
        assert "ft." in track3.enhanced_title and "ft." in track3.artists
        assert "feat." not in track3.enhanced_title and "feat." not in track3.artists

        # Test null replacement (removal)
        track4 = create_track(title="Song remove_me Test")
        processor.process_track(track4)
        assert "remove_me" not in track4.enhanced_title
        assert "Song  Test - Test Artist [Am]" == track4.enhanced_title

        # Test direct _apply_text_replacements method for artists replacement
        title, artists = processor._apply_text_replacements("Test Song", "DJTester")
        assert title == "Test Song"
        assert artists == "DJ Tester"

    def test_process_track_remove_existing_key(self, default_processor_config):
        """Test removing existing key from title."""
        processor = MusicLibraryProcessor(default_processor_config)
        track = create_track(title="Test Song [Dm]", original_title="Test Song")
        processor.process_track(track)
        assert track.enhanced_title == "Test Song - Test Artist [Am]"

    def test_process_track_whitespace_cleanup(self, default_processor_config):
        """Test whitespace cleanup in title and artists."""
        processor = MusicLibraryProcessor(default_processor_config)

        track = create_track(
            track_id="1", title="  Test   Song  ", artists="  Test   Artist  ", key="Am"
        )

        processor.process_track(track)
        assert track.enhanced_title == "Test Song - Test Artist [Am]"
        assert track.artists == "Test Artist"

    def test_check_for_duplicates_none(self):
        """Test duplicate checking with no duplicates."""
        config = {}
        processor = MusicLibraryProcessor(config)

        tracks = [
            create_track(track_id="1", title="Song 1", artists="Artist 1", key=None),
            create_track(track_id="2", title="Song 2", artists="Artist 2", key=None),
        ]

        # Should not raise any warnings
        processor.check_for_duplicates(tracks)

    def test_check_for_duplicates_found(self, default_processor_config, capsys):
        """Test duplicate checking with duplicates found."""
        processor = MusicLibraryProcessor(default_processor_config)

        tracks = [
            create_track(track_id="1", title="Same Song", artists="Artist 1", key=None),
            create_track(track_id="2", title="Same Song", artists="Artist 1", key=None),
        ]

        processor.check_for_duplicates(tracks)
        captured = capsys.readouterr()
        assert "WARNING: 2 duplicate tracks found: 'same song' by 'artist 1'" in captured.out

    def test_check_for_duplicates_found_no_artist(self, default_processor_config, capsys):
        """Test duplicate checking with duplicates found but no artist info."""
        processor = MusicLibraryProcessor(default_processor_config)

        tracks = [
            create_track(track_id="1", title="Same Song", artists="", key=None),
            create_track(track_id="2", title="Same Song", artists=None, key=None),
        ]

        processor.check_for_duplicates(tracks)
        captured = capsys.readouterr()
        assert "WARNING: 2 duplicate tracks found: 'same song' (no artist)" in captured.out

    def test_split_artists_by_title_empty_artist(self, default_processor_config):
        """Test splitting artists when artists is empty."""
        processor = MusicLibraryProcessor(default_processor_config)

        not_in_title, in_title = processor._split_artists_by_title("Test Song", "")
        assert not_in_title == ""
        assert in_title == ""

    def test_split_artists_by_title_all_removed_when_all_in_title(self, default_processor_config):
        """When every artist already appears in the title, nothing should be left to append."""
        config = {}
        processor = MusicLibraryProcessor(config)

        # Single artist, already named in the title
        not_in_title, in_title = processor._split_artists_by_title("Test Song by Artist", "Artist")
        assert not_in_title == ""  # Nothing left to add - title already names it
        assert in_title == "Artist"

    def test_split_artists_by_title_all_removed_multiple_artists(self, default_processor_config):
        """Same as above but with multiple artists, all already named in the title."""
        config = {}
        processor = MusicLibraryProcessor(config)

        not_in_title, in_title = processor._split_artists_by_title(
            "Song (Artist1 & Artist2 Bootleg)", "Artist1, Artist2"
        )
        assert not_in_title == ""
        assert in_title == "Artist1, Artist2"

    def test_split_artists_by_title_none_in_title_unaffected(self, default_processor_config):
        """Regular case: no artist appears in the title - full sync behaviour is unchanged."""
        config = {}
        processor = MusicLibraryProcessor(config)

        not_in_title, in_title = processor._split_artists_by_title("Test Song", "Artist")
        assert not_in_title == "Artist"
        assert in_title == ""

    def test_split_artists_by_title_case_insensitive_match(self, default_processor_config):
        """Artist matching against the title ignores case (e.g. ARCASIA vs Arcasia)."""
        config = {}
        processor = MusicLibraryProcessor(config)

        not_in_title, in_title = processor._split_artists_by_title(
            "Song (Arcasia Remix)", "ARCASIA"
        )
        assert not_in_title == ""
        assert in_title == "ARCASIA"

    def test_split_artists_by_title_partial_removal(self, default_processor_config):
        """Test partial removal when some artists are duplicated."""
        config = {}
        processor = MusicLibraryProcessor(config)

        # Mix of duplicated and unique artists
        not_in_title, in_title = processor._split_artists_by_title(
            "Test Song by Artist1", "Artist1, Artist2"
        )
        assert not_in_title == "Artist2"  # Should remove Artist1, keep Artist2
        assert in_title == "Artist1"

    def test_process_track_uses_cleaned_original_title(self, default_processor_config):
        """Test that processor uses cleaned original_title to avoid duplication."""
        processor = MusicLibraryProcessor(default_processor_config)

        # Track with title that already ends with " - Artist"
        track = create_track(
            track_id="1",
            title="Song Title - Test Artist",
            artists="Test Artist",
            key="Cm",
            original_title="Song Title",  # Provide the cleaned original title
        )

        processor.process_track(track)

        # Should use original_title and not duplicate the artists suffix
        assert track.enhanced_title == "Song Title - Test Artist [Cm]"

    def test_process_track_output_both_changes(self, default_processor_config, capsys):
        """Test output when both title and artists change."""
        config = default_processor_config
        config["replace_in_artist"] = [{"from": "Old Artist", "to": "New Artist"}]
        processor = MusicLibraryProcessor(config)
        track = create_track(title="Song Title", artists="Old Artist", key="Cm")

        processor.process_track(track)

        captured = capsys.readouterr()
        # Should only show title change, not artist change
        assert "Updating title 'Song Title' to 'Song Title - New Artist [Cm]'" in captured.out

    def test_process_track_output_no_changes(self, default_processor_config, capsys):
        """Test no output when no changes are made."""
        processor = MusicLibraryProcessor(default_processor_config)
        track = create_track(
            title="Song Title - Test Artist [Cm]",
            artists="Test Artist",
            key="Cm",
            original_title="Song Title",  # Set the clean original title
            original_artists="Test Artist",  # Set the original artists
        )

        processor.process_track(track)

        captured = capsys.readouterr()
        assert captured.out == ""  # No output when no changes

    def test_processor_early_abort_all_disabled(self, sample_track):
        """Test that when all enhancement features are False, tracks are returned unchanged."""
        config = {
            "processor": {
                "add_key_to_title": False,
                "add_artist_to_title": False,
                "remove_artists_in_title": False,
            }
        }
        processor = MusicLibraryProcessor(config)
        original_title = sample_track.title
        original_artists = sample_track.artists

        processor.process_track(sample_track)

        # Track should be returned unchanged
        assert sample_track.title == original_title
        assert sample_track.artists == original_artists

    def test_add_key_to_title_flag(self, sample_track):
        """Test add_key_to_title flag controls whether keys are added."""
        # Test with key enabled
        config_enabled = {
            "add_key_to_title": True,
            "add_artist_to_title": True,
            "remove_artists_in_title": True,
        }
        processor_enabled = MusicLibraryProcessor(config_enabled)
        processor_enabled.process_track(sample_track)
        assert "[Am]" in sample_track.enhanced_title

        # Test with key disabled
        config_disabled = {
            "add_key_to_title": False,
            "add_artist_to_title": True,
            "remove_artists_in_title": True,
        }
        processor_disabled = MusicLibraryProcessor(config_disabled)
        sample_track_disabled = create_track()
        processor_disabled.process_track(sample_track_disabled)
        assert "[Am]" not in (sample_track_disabled.enhanced_title or "")

    def test_add_artist_to_title_flag(self):
        """Test add_artist_to_title flag controls whether artists are added."""
        # Test with artists enabled
        config_enabled = {
            "add_key_to_title": True,
            "add_artist_to_title": True,
            "remove_artists_in_title": True,
        }
        processor_enabled = MusicLibraryProcessor(config_enabled)
        sample_track_enabled = create_track()
        processor_enabled.process_track(sample_track_enabled)
        assert "- Test Artist" in sample_track_enabled.enhanced_title

        # Test with artists disabled
        config_disabled = {
            "add_key_to_title": True,
            "add_artist_to_title": False,
            "remove_artists_in_title": True,
        }
        processor_disabled = MusicLibraryProcessor(config_disabled)
        sample_track_disabled = create_track()
        processor_disabled.process_track(sample_track_disabled)
        assert "- Test Artist" not in (sample_track_disabled.enhanced_title or "")

    def test_remove_artists_in_title_flag(self):
        """Test remove_artists_in_title flag controls whether duplicate artists are removed."""
        # Create a track where artists appears in title
        track = create_track(
            track_id="test_id",
            title="Party (Subsonic mix) - Dazza, Subsonic",
            artists="Dazza, Subsonic",
            key="Am",
            original_title="Party (Subsonic mix)",  # Cleaned version without artist suffix
        )

        # Test with remove_artists_in_title enabled
        config_enabled = {
            "add_key_to_title": True,
            "add_artist_to_title": True,
            "remove_artists_in_title": True,
        }
        processor_enabled = MusicLibraryProcessor(config_enabled)
        processor_enabled.process_track(track)
        # Should keep original artists field unchanged
        assert track.artists == "Dazza, Subsonic"
        # But title should only include artists not already in title content ("Dazza")
        assert track.enhanced_title == "Party (Subsonic mix) - Dazza [Am]"

        # Test with remove_artists_in_title disabled
        config_disabled = {
            "add_key_to_title": True,
            "add_artist_to_title": True,
            "remove_artists_in_title": False,
        }
        processor_disabled = MusicLibraryProcessor(config_disabled)
        track_disabled = create_track(
            track_id="test_id",
            title="Party (Subsonic mix) - Dazza, Subsonic",
            artists="Dazza, Subsonic",
            key="Am",
            original_title="Party (Subsonic mix)",  # Cleaned version without artist suffix
        )
        processor_disabled.process_track(track_disabled)
        # Should keep all artists in both field and enhanced title
        assert track_disabled.artists == "Dazza, Subsonic"
        assert track_disabled.enhanced_title == "Party (Subsonic mix) - Dazza, Subsonic [Am]"

    def test_remove_artists_in_title_all_artists_already_present(self):
        """When every artist is already named in the title, no ' - Artist' suffix is added."""
        track = create_track(
            track_id="test_id",
            title="Song (Subsonic Bootleg)",
            artists="Subsonic",
            key="Am",
            original_title="Song (Subsonic Bootleg)",
        )

        config = {
            "add_key_to_title": True,
            "add_artist_to_title": True,
            "remove_artists_in_title": True,
        }
        processor = MusicLibraryProcessor(config)
        processor.process_track(track)

        # Artist field is untouched; the title just gets the key, no duplicate artist suffix
        assert track.artists == "Subsonic"
        assert track.enhanced_title == "Song (Subsonic Bootleg) [Am]"

    def test_reprocessing_already_deduplicated_title_does_not_double_key(self):
        """Regression: a title already cleaned to '(Tag) [Key]' (no trailing artist,
        because the artist was already named in the tag) must not gain a second
        [Key] when de-enhanced and re-enhanced on a later sync run."""
        processor = MusicLibraryProcessor(
            {
                "add_key_to_title": True,
                "add_artist_to_title": True,
                "remove_artists_in_title": True,
            }
        )

        mock_collection = Mock()
        track = create_track(
            track_id="1",
            title="Barbatuques - Baiana (10xx Drum And Bass Bootleg) [Ebm]",
            artists="10xx",
            key="Ebm",
        )
        mock_collection.get_all_tracks.return_value = [track]
        processor.set_original_titles(mock_collection)

        processor.process_track(track)

        assert track.enhanced_title == "Barbatuques - Baiana (10xx Drum And Bass Bootleg) [Ebm]"

    def test_remove_artists_in_title_no_artist_in_title_unaffected(self):
        """Regression: when the title doesn't already contain the artist, normal
        sync behaviour (appending ' - Artist') must be unchanged by the fix."""
        track = create_track(
            track_id="test_id",
            title="Song Title",
            artists="Some Artist",
            key="Am",
            original_title="Song Title",
        )

        config = {
            "add_key_to_title": True,
            "add_artist_to_title": True,
            "remove_artists_in_title": True,
        }
        processor = MusicLibraryProcessor(config)
        processor.process_track(track)

        assert track.artists == "Some Artist"
        assert track.enhanced_title == "Song Title - Some Artist [Am]"

    def test_print_artist_only_changes(self, capsys):
        """Test print output when only artists change (not title)."""
        config = {
            "add_key_to_title": False,  # Enable to trigger processing
            "add_artist_to_title": False,  # Don't add artist to title
            "replace_in_artist": [{"from": "Old Artist", "to": "New Artist"}],
        }
        processor = MusicLibraryProcessor(config)

        # Create track where only artist changes due to replacement
        track = create_track(title="Test Song", artists="Old Artist", key=None)  # No key

        processor.process_track(track)

        captured = capsys.readouterr()
        # Should print artist-only change (no title change since no key and
        # add_artist_to_title=False)
        assert "Updating 'Test Song' artists 'Old Artist' to 'New Artist'" in captured.out

    def test_set_original_titles_corruption_cleanup(self):
        """Test set_original_titles properly cleans up various corruption patterns."""
        processor = MusicLibraryProcessor({})

        # Create a mock collection with various corrupted titles
        mock_collection = Mock()

        # Test cases for different corruption patterns
        test_tracks = [
            # Pattern 1: Simple duplicated artist with key
            create_track(track_id="1", title="All Funked Up - Mother [Abm]", artists="Mother"),
            # Pattern 2: Multiple artists, one matches suffix
            create_track(
                track_id="2",
                title="Love On My Mind - Freemasons ft. Amanda Wilson [Bbm]",
                artists="Freemasons ft. Amanda Wilson",
            ),
            # Pattern 3: Artist with separators (&, comma)
            create_track(
                track_id="3",
                title="Kojak - Bigphones, Groove Guide [Cm]",
                artists="Bigphones, Groove Guide",
            ),
            # Pattern 4: No key, just artist suffix
            create_track(track_id="4", title="24 Hours - Agent Sumo", artists="Agent Sumo"),
            # Pattern 5: Partial artist match (should clean)
            create_track(
                track_id="5",
                title="Be There ft. Ayah Marar - T & Sugah [Dm]",
                artists="T & Sugah",  # "Sugah" should match "T & Sugah"
            ),
            # Pattern 6: Artist suffix doesn't match - left alone, but the trailing
            # [Key] is always ours and is still stripped regardless
            create_track(
                track_id="6",
                title="Song Title - Different Artist [Am]",
                artists="Main Artist",  # No match, suffix should not clean
            ),
            # Pattern 7: Already clean, should remain unchanged
            create_track(track_id="7", title="Clean Song", artists="Artist Name"),
            # Pattern 8: Multiple levels of corruption
            create_track(
                track_id="8",
                title="Stars On The Roof (ft. MoMo) - Alcemist - MoMo, Alcemist [Am]",
                artists="MoMo, Alcemist",
            ),
        ]

        mock_collection.get_all_tracks.return_value = test_tracks

        # Call set_original_titles
        processor.set_original_titles(mock_collection)

        # Test results
        expected_results = [
            ("All Funked Up", "Mother"),  # Should remove " - Mother [Abm]"
            (
                "Love On My Mind",
                "Freemasons ft. Amanda Wilson",
            ),  # Should remove " - Freemasons ft. Amanda Wilson [Bbm]"
            ("Kojak", "Bigphones, Groove Guide"),  # Should remove " - Bigphones, Groove Guide [Cm]"
            ("24 Hours", "Agent Sumo"),  # Should remove " - Agent Sumo"
            ("Be There ft. Ayah Marar", "T & Sugah"),  # Should remove " - T & Sugah [Dm]"
            ("Song Title - Different Artist", "Main Artist"),  # Key stripped, suffix untouched
            ("Clean Song", "Artist Name"),  # Already clean
            ("Stars On The Roof (ft. MoMo)", "MoMo, Alcemist"),  # Should remove both suffixes
        ]

        for i, (expected_title, expected_artist) in enumerate(expected_results):
            track = test_tracks[i]
            assert (
                track.original_title == expected_title
            ), f"Track {i+1}: Expected '{expected_title}', got '{track.original_title}'"
            assert (
                track.original_artists == expected_artist
            ), f"Track {i+1}: Expected '{expected_artist}', got '{track.original_artists}'"

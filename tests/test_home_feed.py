"""home_feed: the feed turned around so what you haven't played leads,
and the pool behind the new-for-you shelf."""
from __future__ import annotations

import time
import unittest
from types import SimpleNamespace

from tide import home_feed as hf
from tide.history import HistoryEntry
from tide.sources.base import (AlbumEntry, PlaylistDetail, PlaylistEntry,
                               Shelf, ShelfItem, Track)

NOW = time.time()


def tr(vid: str, title: str = "", artist: str = "a") -> Track:
    return Track(video_id=vid, title=title or vid, artists=artist)


def song(vid: str, title: str = "", artist: str = "a") -> ShelfItem:
    t = tr(vid, title, artist)
    return ShelfItem(kind="song", title=t.title, subtitle=artist, track=t)


def mix(pid: str, title: str) -> ShelfItem:
    return ShelfItem(kind="playlist", title=title,
                     playlist=PlaylistEntry(playlist_id=pid, title=title))


def album(title: str) -> ShelfItem:
    return ShelfItem(kind="album", title=title,
                     album=AlbumEntry(browse_id="b" + title, title=title))


def heard(vid: str, ago_days: float = 1.0, album_name: str = "",
          title: str = "", artist: str = "a") -> HistoryEntry:
    return HistoryEntry(video_id=vid, title=title or vid, artists=artist,
                        album=album_name, played_at=NOW - ago_days * 86400)


class ArrangeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.taste = hf.taste([heard("p1", 9), heard("p2", 1), heard("p3", 4),
                               heard("p4", 2), heard("x", 3, "old album"),
                               heard("y", 3, "Old Album"), heard("z", 3, "old album"),
                               heard("w", 3, "one song album")])
        self.again = Shelf("Listen again", [mix("RDreplay", "Replay Mix"),
                                            song("p2"), song("p1"), song("p3")])
        self.playlists = Shelf("Mixed for you", [mix("RDa", "A"), mix("RDb", "B")])
        self.discover = Shelf("Your daily discover", [
            mix("RDdisc", "Discover Mix"), song("n1"), song("n2"), song("n3")])
        self.mixed = Shelf("Song mixes", [song("p4"), song("n4"), song("n2"),
                                          song("n5")])

    def test_classes(self) -> None:
        self.assertEqual(hf.shelf_class(self.again, self.taste), "repeat")
        self.assertEqual(hf.shelf_class(self.discover, self.taste), "fresh")
        self.assertEqual(hf.shelf_class(self.playlists, self.taste), "other")

    def test_fresh_first_then_repeat_then_the_rest(self) -> None:
        out = hf.arrange([self.again, self.playlists, self.discover, self.mixed],
                         self.taste)
        self.assertEqual([s.title for s in out],
                         ["Your daily discover", "Song mixes", "Listen again",
                          "Mixed for you"])
        # the freshest shelf leads whatever order the source had them in
        out = hf.arrange([self.mixed, self.discover], self.taste)
        self.assertEqual(out[0].title, "Your daily discover")

    def test_quick_picks_stays_first(self) -> None:
        quick = Shelf("Quick picks", [song("p1"), song("p2"), song("p3")])
        out = hf.arrange([self.again, self.discover, quick], self.taste)
        self.assertEqual(out[0].title, "Quick picks")

    def test_unplayed_songs_lead_a_shelf(self) -> None:
        out = hf.arrange([self.mixed], self.taste)
        self.assertEqual([it.track.video_id for it in out[0].items],
                         ["n4", "n2", "n5", "p4"])

    def test_repeat_shelf_starts_with_the_longest_unplayed(self) -> None:
        out = hf.arrange([self.again], self.taste)
        self.assertEqual([it.title for it in out[0].items],
                         ["Replay Mix", "p1", "p3", "p2"])

    def test_a_song_shows_once(self) -> None:
        out = hf.arrange([self.discover, self.mixed], self.taste)
        ids = [it.track.video_id for s in out for it in s.items
               if it.track is not None]
        self.assertEqual(ids.count("n2"), 1)
        # and the shelves passed in are untouched
        self.assertEqual(len(self.mixed.items), 4)

    def test_albums_are_judged_by_the_history(self) -> None:
        shelf = Shelf("Forgotten favorites", [album("Old Album"),
                                              album("old album!"), album("Old-Album")])
        self.assertEqual(hf.shelf_class(shelf, self.taste), "repeat")
        # one song off an album isn't having played it
        self.assertIs(hf.played(album("One Song Album"), self.taste), False)

    def test_mix_ids_skip_the_replay_mix(self) -> None:
        got = hf.mix_ids([self.again, self.playlists, self.discover], self.taste)
        self.assertEqual(got, [("RDdisc", "Discover Mix")])


class PoolTest(unittest.TestCase):
    def test_radio_seeds_rotate_by_day(self) -> None:
        entries = []
        for i, n in enumerate((6, 5, 4, 3)):
            entries += [heard(f"s{i}", 2)] * n
        entries.append(heard("once", 2))
        entries += [heard("old", 40)] * 9
        a = [v for v, _t in hf.radio_seeds(entries, 0, NOW)]
        b = [v for v, _t in hf.radio_seeds(entries, 1, NOW)]
        self.assertEqual(a, ["s0", "s1"])
        self.assertEqual(b, ["s1", "s2"])
        self.assertNotIn("old", a + b)

    def test_gather_keeps_only_unplayed_and_survives_a_failure(self) -> None:
        taste = hf.taste([heard("p1"), heard("seed", 1), heard("seed", 2)])
        shelves = [Shelf("discover", [mix("RDdisc", "Discover Mix"),
                                      song("n1"), song("n2"), song("n3")])]

        def get_playlist(pid, limit=0):
            return PlaylistDetail(playlist_id=pid, title="", description="",
                                  track_count=2, thumbnail="",
                                  tracks=[tr("p1"), tr("m1")])

        def get_radio(vid, mix="balanced"):
            raise RuntimeError("down")

        api = SimpleNamespace(get_playlist=get_playlist, get_radio=get_radio,
                              supports=lambda cap: True)
        got = hf.gather(api, shelves, [heard("seed", 1), heard("seed", 2)],
                        taste, 0)
        self.assertEqual([(s["kind"], [t.video_id for t in s["tracks"]])
                          for s in got], [("mix", ["m1"])])

    def test_pick_fresh(self) -> None:
        taste = hf.taste([heard("p1")])
        sources = [
            {"kind": "mix", "label": "Discover Mix",
             "tracks": [tr(f"m{i}", artist=f"art{i}") for i in range(20)]
                       + [tr("p1")]},
            {"kind": "radio", "label": "Creep",
             "tracks": [tr(f"r{i}", artist="same") for i in range(20)]},
        ]
        picks = hf.pick_fresh(sources, taste, {}, seed=1, count=12)
        ids = [t.video_id for t in picks]
        self.assertEqual(len(ids), 12)
        self.assertNotIn("p1", ids)
        # two per artist until the pool runs dry of other artists
        self.assertEqual(sum(1 for i in ids if i.startswith("r")), 2)
        # the same seed draws the same shelf, another seed another one
        again = [t.video_id for t in hf.pick_fresh(sources, taste, {}, seed=1, count=12)]
        other = [t.video_id for t in hf.pick_fresh(sources, taste, {}, seed=2, count=12)]
        self.assertEqual(ids, again)
        self.assertNotEqual(ids, other)

    def test_pick_fresh_shows_unseen_songs_first(self) -> None:
        taste = hf.taste([])
        tracks = [tr(f"m{i}", artist=f"art{i}") for i in range(10)]
        seen = {hf.song_key(t): 1 for t in tracks[:6]}
        picks = hf.pick_fresh([{"kind": "mix", "label": "", "tracks": tracks}],
                              taste, seen, seed=3, count=4)
        self.assertEqual({t.video_id for t in picks}, {"m6", "m7", "m8", "m9"})

    def test_pick_fresh_skips_what_the_page_already_shows(self) -> None:
        taste = hf.taste([])
        tracks = [tr("a1", artist="x"), tr("a2", artist="y")]
        picks = hf.pick_fresh([{"kind": "mix", "label": "", "tracks": tracks}],
                              taste, {}, seed=0,
                              exclude={hf.song_key(tracks[0])})
        self.assertEqual([t.video_id for t in picks], ["a2"])

    def test_reason(self) -> None:
        self.assertEqual(
            hf.reason([{"kind": "mix", "label": "Discover Mix", "tracks": []},
                       {"kind": "radio", "label": "Creep", "tracks": []},
                       {"kind": "radio", "label": "Entombed", "tracks": []}]),
            "songs you haven't played yet, from your Discover Mix and "
            "the radios of Creep and Entombed")
        # tide's words and the names apart, so each gets its own casing
        self.assertEqual(
            hf.reason_parts([{"kind": "radio", "label": "Creep", "tracks": []}]),
            ("songs you haven't played yet, from the radio of {}", "Creep"))
        self.assertEqual(hf.reason([]), "songs you haven't played yet")


if __name__ == "__main__":
    unittest.main()

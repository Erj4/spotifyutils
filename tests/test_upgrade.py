from spotifyutils import upgrade

ARTIST = {"id": "a1", "name": "Artist"}


def album(id, name, album_type="album", release_date="2020-01-01", total_tracks=10, tracks=None):
    result = {
        "id": id, "uri": f"spotify:album:{id}", "type": "album", "name": name,
        "album_type": album_type, "release_date": release_date, "release_date_precision": "day",
        "total_tracks": total_tracks, "artists": [ARTIST],
    }
    if tracks is not None:
        result["tracks"] = {"items": tracks, "next": None}
    return result


def track(id, name, on_album, explicit=False, isrc=None, duration_ms=200000):
    return {
        "id": id, "uri": f"spotify:track:{id}", "type": "track", "name": name,
        "album": on_album, "explicit": explicit, "duration_ms": duration_ms,
        "artists": [ARTIST], "external_ids": {"isrc": isrc} if isrc else {},
    }


class FakeSpotify:
    def __init__(self, tracks=(), albums=(), album_tracks=None):
        self.tracks = list(tracks)
        self.albums = list(albums)
        self._album_tracks = album_tracks or {}
        self.calls = []

    def search(self, q, limit, offset, type):
        if type == "track":
            if q.startswith("isrc:"):
                items = [t for t in self.tracks if t["external_ids"].get("isrc") == q[5:]]
            else:
                items = [t for t in self.tracks if f'track:"{upgrade.normalise(t["name"])}' in q.casefold()
                         or t["name"].casefold() in q.casefold()]
        else:
            items = [a for a in self.albums if upgrade.normalise(a["name"]) in q.casefold()]
        return {f"{type}s": {"items": items[offset:offset + limit]}}

    def album_tracks(self, album_id):
        return {"items": self._album_tracks.get(album_id, []), "next": None}

    def next(self, page):
        return None

    def playlist_add_items(self, playlist_id, items, position=None):
        self.calls.append(("add", items, position))

    def playlist_remove_all_occurrences_of_items(self, playlist_id, items):
        self.calls.append(("remove", sorted(items)))


def test_normalise_strips_version_suffixes():
    assert upgrade.normalise("Song (Clean)") == "song"
    assert upgrade.normalise("Song - Edited Version") == "song"
    assert upgrade.normalise("Song [Explicit]") == "song"
    assert upgrade.normalise("Song - Radio Edit") == "song - radio edit"


def test_single_replaced_by_identical_album_track():
    single = track("s", "Song", album("sa", "Song", "single"), isrc="X1")
    on_album = track("t", "Song", album("aa", "Album"), isrc="X1")
    other_recording = track("o", "Song", album("ab", "Live"), isrc="X2")
    finder = upgrade.Finder(FakeSpotify([single, on_album, other_recording]))

    replacement = finder.track(single)

    assert replacement.new is on_album
    assert replacement.reasons == ["album"]


def test_album_track_is_left_alone():
    on_album = track("t", "Song", album("aa", "Album"), explicit=True, isrc="X1")
    assert upgrade.Finder(FakeSpotify([on_album])).track(on_album) is None


def test_prefers_saved_album_then_earliest():
    single = track("s", "Song", album("sa", "Song", "single"), isrc="X1")
    original = track("t1", "Song", album("a1", "Album", release_date="2019-05-01"), isrc="X1")
    deluxe = track("t2", "Song", album("a2", "Album (Deluxe)", release_date="2021-05-01"), isrc="X1")
    fake = FakeSpotify([single, deluxe, original])

    assert upgrade.Finder(fake).track(single).new is original
    assert upgrade.Finder(fake, {"a2"}).track(single).new is deluxe


def test_clean_single_replaced_by_explicit_album_track():
    clean_single = track("c", "Song", album("sa", "Song", "single"), isrc="C1")
    explicit_single = track("e", "Song", album("sb", "Song", "single"), explicit=True, isrc="E1")
    explicit_album = track("ea", "Song", album("aa", "Album"), explicit=True, isrc="E1")
    clean_album = track("ca", "Song", album("ac", "Album"), isrc="C1")
    finder = upgrade.Finder(FakeSpotify([clean_single, explicit_single, explicit_album, clean_album]))

    replacement = finder.track(clean_single)

    assert replacement.new is explicit_album
    assert replacement.reasons == ["explicit", "album"]


def test_clean_track_on_explicit_album_is_kept():
    on_album = track("c", "Song", album("aa", "Album"), isrc="C1")
    explicit_single = track("e", "Song", album("sb", "Song", "single"), explicit=True, isrc="E1")
    fake = FakeSpotify([on_album, explicit_single], album_tracks={"aa": [on_album, track("x", "Other", None, explicit=True)]})
    assert upgrade.Finder(fake).track(on_album) is None


def test_explicit_needs_similar_duration():
    clean = track("c", "Song", album("aa", "Album"), isrc="C1")
    extended = track("e", "Song", album("ab", "Album"), explicit=True, isrc="E1", duration_ms=260000)
    assert upgrade.Finder(FakeSpotify([clean, extended])).track(clean) is None


def test_clean_album_replaced_by_explicit_album():
    clean_tracks = [track("c1", "One", None), track("c2", "Two", None)]
    explicit_tracks = [track("e1", "One", None, explicit=True), track("e2", "Two", None)]
    clean = album("clean", "Album", total_tracks=2, tracks=clean_tracks)
    explicit = album("explicit", "Album", total_tracks=2)
    deluxe = album("deluxe", "Album (Deluxe)", total_tracks=4)
    fake = FakeSpotify(albums=[deluxe, clean, explicit], album_tracks={"explicit": explicit_tracks})

    assert upgrade.Finder(fake).album(clean).new is explicit


def test_playlist_replacement_keeps_positions():
    a, b, c, new_b = (track(i, i, album("x", "X")) for i in ("a", "b", "c", "nb"))
    fake = FakeSpotify()
    replacements = {b["uri"]: upgrade.Replacement(b, new_b, ["album"]),
                    c["uri"]: upgrade.Replacement(c, a, ["album"])}

    upgrade.replace_in_playlist(fake, "p", [a, None, b, c, b], replacements)

    assert fake.calls == [
        ("add", [new_b["uri"]], 2),
        ("remove", sorted([b["uri"], c["uri"]])),
    ]


def test_compilations_and_other_artists_albums_are_ignored():
    clean = track("c", "Song", album("aa", "Album"), isrc="C1")
    playlist_album = track("e1", "Song", album("va", "Rainy Day Indie", "compilation"), explicit=True, isrc="E1")
    soundtrack = album("st", "Soundtrack")
    soundtrack["artists"] = [{"id": "va", "name": "Various Artists"}]
    soundtrack_track = track("e2", "Song", soundtrack, explicit=True, isrc="E1")
    assert upgrade.Finder(FakeSpotify([clean, playlist_album, soundtrack_track])).track(clean) is None


def test_state_skips_checked_tracks_until_recheck_due(tmp_path):
    path = str(tmp_path / "state.json")
    now = upgrade._release_time({"release_date": "2026-06-01"})
    new_single = track("n", "New", album("na", "New", "single", release_date="2026-05-01"), isrc="N1")
    old_single = track("o", "Old", album("oa", "Old", "single", release_date="2020-05-01"), isrc="O1")
    fake = FakeSpotify([new_single, old_single])

    def run(days, tracks):
        state = upgrade.State(path, now=now + days * upgrade.DAY)
        finder = upgrade.Finder(fake, state=state)
        for t in tracks:
            assert finder.track(t) is None
        state.save()
        return finder.searched

    per_track = run(0, [new_single])
    assert run(0, [old_single]) == per_track
    assert run(1, [new_single, old_single]) == 0
    assert run(8, [new_single, old_single]) == per_track
    assert run(91, [new_single, old_single]) == 2 * per_track


def test_state_is_dropped_when_rules_change(tmp_path, monkeypatch):
    path = str(tmp_path / "state.json")
    state = upgrade.State(path)
    state.mark_checked(track("t", "Song", album("aa", "Album")))
    state.save()
    monkeypatch.setattr(upgrade, "RULES_VERSION", upgrade.RULES_VERSION + 1)
    assert upgrade.State(path).tracks == {}


def musicbrainz(releases_by_isrc):
    from spotifyutils.musicbrainz import MusicBrainz
    cache = {isrc: {"checked": 10**10, "releases": [
        {"title": t, "date": d, "primary": p, "secondary": sec} for t, d, p, sec in releases]}
        for isrc, releases in releases_by_isrc.items()}
    return MusicBrainz(cache, now=10**10)


def test_musicbrainz_rejects_incidental_compilations_and_remixes():
    single = track("s", "Song", album("sa", "Song", "single"), isrc="X1")
    remixes = track("r", "Song", album("ra", "Song (Remixes)"), isrc="X1")
    best_of = track("b", "Song", album("ba", "Best Of"), isrc="X1")
    studio = track("t", "Song", album("aa", "Album", release_date="2023-01-01"), isrc="X1")
    mb = musicbrainz({"X1": [
        ("Song", "2018", "Single", []),
        ("Song (Remixes)", "2019", "EP", ["Remix"]),
        ("Best Of", "2022", "Album", ["Compilation"]),
        ("Album", "2019", "Album", []),
    ]})
    fake = FakeSpotify([single, remixes, best_of, studio])
    finder = upgrade.Finder(fake, releases=mb)
    assert finder.track(single).new is studio
    assert finder.release_checks["rejected"] >= 1


def test_musicbrainz_allows_remix_of_a_remix():
    rework = track("w", "Song Rework", album("wa", "Song Rework", "single"), isrc="X2")
    on_remixes = track("v", "Song Rework", album("va", "Remixes"), isrc="X2")
    mb = musicbrainz({"X2": [("Song Rework", "2015", "Single", ["Remix"]), ("Remixes", "2015", "Album", ["Remix"])]})
    assert upgrade.Finder(FakeSpotify([rework, on_remixes]), releases=mb).track(rework).new is on_remixes


def test_musicbrainz_soundtrack_only_when_original_source():
    single = track("s", "Theme", album("sa", "Theme", "single"), isrc="X3")
    ost = track("o", "Theme", album("oa", "Film (Soundtrack)"), isrc="X3")
    original = [("Theme", "2020", "Single", []), ("Film (Soundtrack)", "2020", "Album", ["Soundtrack"])]
    assert upgrade.Finder(FakeSpotify([single, ost]), releases=musicbrainz({"X3": original})).track(single).new is ost
    later = original + [("Studio", "2010", "Album", [])]
    assert upgrade.Finder(FakeSpotify([single, ost]), releases=musicbrainz({"X3": later})).track(single) is None


def test_musicbrainz_unknown_release_is_skipped_but_not_marked_checked():
    single = track("s", "Song", album("sa", "Song", "single"), isrc="X4")
    on_album = track("t", "Song", album("aa", "Album"), isrc="X4")
    state = upgrade.State()
    finder = upgrade.Finder(FakeSpotify([single, on_album]), state=state, releases=musicbrainz({"X4": []}))
    assert finder.track(single) is None
    assert finder.release_checks["unknown"] == 1
    assert single["id"] not in state.tracks
    allowing = upgrade.Finder(FakeSpotify([single, on_album]), releases=musicbrainz({"X4": []}), allow_unknown=True)
    assert allowing.track(single).new is on_album


def test_kept_uris_survive_rule_changes(tmp_path, monkeypatch):
    path = str(tmp_path / "state.json")
    single = track("s", "Song", album("sa", "Song", "single"), isrc="X1")
    fake = FakeSpotify([single, track("t", "Song", album("aa", "Album"), isrc="X1")])
    state = upgrade.State(path)
    state.keep_as_is(single["uri"])
    state.save()
    monkeypatch.setattr(upgrade, "RULES_VERSION", upgrade.RULES_VERSION + 1)
    assert upgrade.Finder(fake, state=upgrade.State(path)).track(single) is None


def test_deluxe_titles_match_their_release():
    from spotifyutils.musicbrainz import _title

    assert _title("Short n' Sweet (Deluxe)") == _title("Short n’ Sweet")
    assert _title("THE FIRST TIME (DELUXE VERSION)") == _title("THE FIRST TIME")
    assert _title("What's Your Pleasure? (The Platinum Pleasure Edition)") == _title("What’s Your Pleasure?")
    assert _title("Killin' It Girl (Remixes)") != _title("Killin’ It Girl")
    assert _title("Paradise Records (Compilation)") != _title("Paradise Records")


class BusyMusicBrainz:
    def verdict(self, isrc, album_name):
        from spotifyutils.musicbrainz import Busy
        raise Busy(isrc)


def test_busy_musicbrainz_still_swaps_singles_for_the_artists_own_album():
    single = track("s", "Song", album("sa", "Song", "single"), isrc="X5")
    on_album = track("t", "Song", album("aa", "Album"), isrc="X5")
    state = upgrade.State()
    finder = upgrade.Finder(FakeSpotify([single, on_album]), state=state, releases=BusyMusicBrainz())
    assert finder.track(single).new is on_album
    assert finder.release_checks["busy, swapped anyway"] == 1


def test_busy_musicbrainz_holds_back_soundtracks_and_explicit_swaps():
    single = track("s", "Theme", album("sa", "Theme", "single"), isrc="X6")
    ost = track("o", "Theme", album("oa", "Film (Original Motion Picture Soundtrack)"), isrc="X6")
    state = upgrade.State()
    finder = upgrade.Finder(FakeSpotify([single, ost]), state=state, releases=BusyMusicBrainz())
    assert finder.track(single) is None
    assert single["id"] not in state.tracks

    clean = track("c", "Song", album("ca", "Album"))
    explicit = track("e", "Song", album("ea", "Album"), explicit=True)
    assert upgrade.Finder(FakeSpotify([clean, explicit]), releases=BusyMusicBrainz()).track(clean) is None

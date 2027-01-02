import json
import os
import re
import time
from datetime import datetime, timezone
from collections import Counter
from dataclasses import dataclass, field

from spotifyutils.musicbrainz import Busy

from spotifyutils.buffered import auto_paginate

EXPLICIT_DURATION_TOLERANCE_MS = 5000

# Bump when the matching rules change, so earlier "nothing better" results are rechecked.
RULES_VERSION = 2

DAY = 24 * 60 * 60
RECENT_SINGLE_RECHECK = 7 * DAY
RECHECK = 90 * DAY

_VERSION_TAG = r"(?:super\s+)?(?:clean|edited|censored|explicit)(?:\s+version)?"
_VERSION_SUFFIX = re.compile(
    rf"\s*(?:[(\[]\s*{_VERSION_TAG}\s*[)\]]|-\s*{_VERSION_TAG})\s*$", re.IGNORECASE
)


def normalise(name):
    while True:
        stripped = _VERSION_SUFFIX.sub("", name)
        if stripped == name:
            break
        name = stripped
    return " ".join(name.casefold().split())


def _quote(value):
    return value.replace('"', "")


def _artist_ids(item):
    return [artist["id"] for artist in item["artists"] if artist.get("id")]


def _artist_names(item):
    return ", ".join(artist["name"] for artist in item["artists"])


def _isrc(track):
    return (track.get("external_ids") or {}).get("isrc")


def _own_release(candidate, track):
    album = candidate["album"]
    return album["album_type"] != "compilation" and bool(
        set(_artist_ids(album)) & set(_artist_ids(track))
    )


# Album names that need MusicBrainz to judge; with it busy, these wait for the next run.
_NEEDS_CHECK = re.compile(
    r"soundtrack|motion picture|score|music from|inspired by|remix|rework|live|compilation|collection"
    r"|greatest|best of|hits|anthology|essential|vol\.?\s*\d|volume|picks|mix",
    re.IGNORECASE,
)


def _plain_artist_album(candidate, track):
    """An ordinary album by the track's own primary artist, safe to use without MusicBrainz."""
    album = candidate["album"]
    return (
        album["album_type"] == "album"
        and [artist["id"] for artist in album["artists"]] == [track["artists"][0]["id"]]
        and not _NEEDS_CHECK.search(album["name"])
    )


def _is_album(track):
    return track["album"]["album_type"] == "album"


@dataclass
class Replacement:
    old: dict
    new: dict
    reasons: list

    def describe(self):
        tags = " + ".join(self.reasons)
        name = f"{_artist_names(self.old)} - {self.old['name']}"
        if self.old["type"] == "album":
            return f"[{tags}] {name} ({self.old['uri']} -> {self.new['uri']})"
        return (
            f"[{tags}] {name}: {self.old['album']['name']} -> "
            f"{self.new['album']['name']} ({self.new['uri']})"
        )


_DATE_FORMATS = {"year": "%Y", "month": "%Y-%m", "day": "%Y-%m-%d"}


def _release_time(album):
    precision = album.get("release_date_precision", "day")
    try:
        released = datetime.strptime(album["release_date"], _DATE_FORMATS[precision])
    except (KeyError, ValueError):
        return 0
    return released.replace(tzinfo=timezone.utc).timestamp()


class State:
    """Remembers which tracks and albums had no better version, and when that was checked.

    URIs in `keep` are never swapped, whatever the rules.
    """

    def __init__(self, path=None, now=None):
        self.path = path
        self.now = now or time.time()
        data = {}
        if path and os.path.exists(path):
            with open(path) as f:
                data = json.load(f)
        self.keep = data.get("keep", {})
        self.musicbrainz = data.get("musicbrainz", {})
        if data.get("rules") != RULES_VERSION:
            data = {}
        self.tracks = data.get("tracks", {})
        self.albums = data.get("albums", {})

    def _interval(self, item):
        album = item.get("album", item)
        recent = self.now - _release_time(album) < 365 * DAY
        if album["album_type"] == "single" and recent:
            return RECENT_SINGLE_RECHECK
        return RECHECK

    def _entries(self, item):
        return self.albums if item["type"] == "album" else self.tracks

    def is_fresh(self, item):
        if item["uri"] in self.keep:
            return True
        checked = self._entries(item).get(item["id"])
        return checked is not None and self.now - checked < self._interval(item)

    def mark_checked(self, item):
        self._entries(item)[item["id"]] = int(self.now)
        self._unsaved = getattr(self, "_unsaved", 0) + 1
        if self._unsaved >= 200:
            self.save()

    def keep_as_is(self, uri):
        self.keep[uri] = int(self.now)

    def save(self):
        if not self.path:
            return
        tmp = f"{self.path}.tmp"
        with open(tmp, "w") as f:
            json.dump({"rules": RULES_VERSION, "tracks": self.tracks, "albums": self.albums,
                       "keep": self.keep, "musicbrainz": self.musicbrainz}, f)
        os.replace(tmp, self.path)
        self._unsaved = 0


@dataclass
class Finder:
    spotify: object
    saved_album_ids: set = field(default_factory=set)
    state: State = field(default_factory=State)
    releases: object = None
    allow_unknown: bool = False
    searched: int = 0
    release_checks: Counter = field(default_factory=Counter)
    _track_cache: dict = field(default_factory=dict)
    _album_cache: dict = field(default_factory=dict)
    _explicit_album_cache: dict = field(default_factory=dict)

    def _search(self, query, kind, pages=2):
        results = []
        for page in range(pages):
            self.searched += 1
            response = self.spotify.search(
                query, limit=10, offset=page * 10, type=kind
            )
            items = [item for item in response[f"{kind}s"]["items"] if item]
            results += items
            if len(items) < 10:
                break
        return results

    def _album_rank(self, track, reference_album=None):
        album = track["album"]
        return (
            album["id"] in self.saved_album_ids,
            reference_album is not None
            and normalise(album["name"]) == normalise(reference_album["name"]),
            _is_album(track),
            -(_release_time(album) or float("inf")),
        )

    def _release_ok(self, candidate, track, busy_fallback=False):
        if self.releases is None:
            return True
        isrc = _isrc(candidate)
        try:
            verdict = self.releases.verdict(isrc, candidate["album"]["name"]) if isrc else None
        except Busy:
            self._deferred = True
            allowed = busy_fallback and _plain_artist_album(candidate, track)
            self.release_checks["busy, swapped anyway" if allowed else "busy, held back"] += 1
            return allowed
        self.release_checks[{True: "fine", False: "rejected", None: "unknown"}[verdict]] += 1
        if verdict is None and not self.allow_unknown:
            self._deferred = True
            return False
        return verdict is not False

    def _pick(self, ranked, track, busy_fallback=False):
        """Best candidate whose release MusicBrainz accepts."""
        for candidate in ranked:
            if self._release_ok(candidate, track, busy_fallback):
                return candidate
        return None

    def _album_version(self, track):
        isrc = _isrc(track)
        if not isrc:
            return None
        candidates = [
            candidate
            for candidate in self._search(f"isrc:{isrc}", "track", pages=1)
            if _isrc(candidate) == isrc
            and _is_album(candidate)
            and candidate["explicit"] >= track["explicit"]
            and _own_release(candidate, track)
        ]
        return self._pick(sorted(candidates, key=self._album_rank, reverse=True), track, busy_fallback=True)

    def _explicit_version(self, track):
        name = normalise(track["name"])
        primary_artist = track["artists"][0]
        candidates = [
            candidate
            for candidate in self._search(
                f'track:"{_quote(track["name"])}" artist:"{_quote(primary_artist["name"])}"',
                "track",
            )
            if candidate["explicit"]
            and normalise(candidate["name"]) == name
            and primary_artist["id"] in _artist_ids(candidate)
            and _own_release(candidate, track)
            and abs(candidate["duration_ms"] - track["duration_ms"])
            <= EXPLICIT_DURATION_TOLERANCE_MS
        ]
        return self._pick(sorted(
            candidates, key=lambda candidate: self._album_rank(candidate, track["album"]), reverse=True,
        ), track)

    def track(self, track):
        if track["id"] in self._track_cache:
            return self._track_cache[track["id"]]

        if self.state.is_fresh(track):
            self._track_cache[track["id"]] = None
            return None

        best, reasons = track, []
        self._deferred = False
        if not track["explicit"] and not self._on_explicit_album(track):
            explicit = self._explicit_version(track)
            if explicit:
                best, reasons = explicit, ["explicit"]
        if best["album"]["album_type"] == "single":
            album = self._album_version(best)
            if album:
                best, reasons = album, reasons + ["album"]

        result = Replacement(track, best, reasons) if reasons else None
        if result is None and not self._deferred:
            self.state.mark_checked(track)
        self._track_cache[track["id"]] = result
        return result

    def _on_explicit_album(self, track):
        album = track["album"]
        if not _is_album(track):
            return False
        if album["id"] not in self._explicit_album_cache:
            self._explicit_album_cache[album["id"]] = self._has_explicit_tracks(album)
        return self._explicit_album_cache[album["id"]]

    def _has_explicit_tracks(self, album):
        if "tracks" in album:
            tracks = auto_paginate(self.spotify, album["tracks"])
        else:
            tracks = auto_paginate(self.spotify, self.spotify.album_tracks(album["id"]))
        return any(track["explicit"] for track in tracks)

    def _explicit_edition(self, album):
        name = normalise(album["name"])
        primary_artist = album["artists"][0]
        for candidate in self._search(
            f'album:"{_quote(album["name"])}" artist:"{_quote(primary_artist["name"])}"',
            "album",
        ):
            if (
                candidate["id"] != album["id"]
                and normalise(candidate["name"]) == name
                and candidate["album_type"] == album["album_type"]
                and candidate["total_tracks"] == album["total_tracks"]
                and primary_artist["id"] in _artist_ids(candidate)
                and self._has_explicit_tracks(candidate)
            ):
                return Replacement(album, candidate, ["explicit"])
        return None

    def album(self, album):
        if album["id"] in self._album_cache:
            return self._album_cache[album["id"]]

        result = None
        if not self.state.is_fresh(album):
            if not self._has_explicit_tracks(album):
                result = self._explicit_edition(album)
            if result is None:
                self.state.mark_checked(album)

        self._album_cache[album["id"]] = result
        return result


def _chunks(items, size):
    for start in range(0, len(items), size):
        yield items[start:start + size]


def playlist_entries(spotify, playlist_id):
    entries = []
    for entry in auto_paginate(spotify, spotify.playlist_items(playlist_id, additional_types=("track",))):
        item = entry.get("item") or entry.get("track")
        if item and item.get("type") == "track" and not entry.get("is_local") and item.get("id"):
            entries.append(item)
        else:
            entries.append(None)
    return entries


def replace_in_playlist(spotify, playlist_id, entries, replacements):
    present = {entry["uri"] for entry in entries if entry}
    offset = 0
    for position, entry in enumerate(entries):
        replacement = entry and replacements.get(entry["uri"])
        if not replacement or replacement.new["uri"] in present:
            continue
        spotify.playlist_add_items(playlist_id, [replacement.new["uri"]], position=position + offset)
        present.add(replacement.new["uri"])
        offset += 1

    old = list({entry["uri"] for entry in entries if entry and entry["uri"] in replacements})
    for chunk in _chunks(old, 100):
        spotify.playlist_remove_all_occurrences_of_items(playlist_id, chunk)


def replace_in_library(spotify, replacements, add, delete, contains):
    new = list({replacement.new["uri"] for replacement in replacements})
    saved = set()
    for chunk in _chunks(new, 40):
        saved |= {uri for uri, is_saved in zip(chunk, contains(chunk)) if is_saved}

    to_add = [uri for uri in new if uri not in saved]
    for chunk in _chunks(to_add, 40):
        add(chunk)
    for chunk in _chunks([replacement.old["uri"] for replacement in replacements], 40):
        delete(chunk)

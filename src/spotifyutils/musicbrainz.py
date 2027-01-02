import time
import re
import unicodedata

import requests

USER_AGENT = "spotifyutils/0.4 ( https://github.com/Erj4/spotifyutils )"
URL = "https://musicbrainz.org/ws/2/recording"
DAY = 24 * 60 * 60
KNOWN_TTL = 90 * DAY
UNKNOWN_TTL = 30 * DAY
RESTING = 10 * 60

# A release of one of these types is only a target when every release of the
# recording has that type too (a remix that was only ever released as a remix).
INCIDENTAL_TYPES = {"Compilation", "Remix", "Live", "DJ-mix"}


class Busy(Exception):
    pass


_EDITION = re.compile(
    r"\s*(?:[(\[]|\s-\s)?(?:[\w ]*\s)?(?:deluxe|edition|version|expanded|bonus|preluxe)(?:\s[\w ]*)?[)\]]?\s*$",
    re.IGNORECASE,
)


def _title(name):
    name = _EDITION.sub("", unicodedata.normalize("NFKC", name)).casefold()
    return "".join(ch for ch in name if ch.isalnum())


class MusicBrainz:
    """Looks up recordings by ISRC, caching the release groups they appear on."""

    def __init__(self, cache, now=None, session=None, interval=1.1, retries=3):
        self.cache = cache
        self.now = now or time.time()
        self.session = session or requests.Session()
        self.interval = interval
        self.retries = retries
        self._last = 0
        self._down_until = 0

    def _fetch(self, isrc):
        if time.monotonic() < self._down_until:
            raise Busy(isrc)
        for attempt in range(self.retries + 1):
            wait = self._last + self.interval - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()
            try:
                response = self.session.get(
                    URL, params={"query": f"isrc:{isrc}", "fmt": "json", "limit": 10},
                    headers={"User-Agent": USER_AGENT}, timeout=30,
                )
            except requests.RequestException:
                response = None
            if response is not None and response.ok:
                return response.json()
            time.sleep(5 * (attempt + 1))
        self._down_until = time.monotonic() + RESTING
        raise Busy(isrc)

    def releases(self, isrc):
        """The release groups the recording appears on, [] if unknown. Raises Busy."""
        entry = self.cache.get(isrc)
        if entry:
            ttl = KNOWN_TTL if entry["releases"] else UNKNOWN_TTL
            if self.now - entry["checked"] < ttl:
                return entry["releases"]

        data = self._fetch(isrc)
        releases = [
            {
                "title": release["title"],
                "date": release.get("date") or "",
                "primary": release.get("release-group", {}).get("primary-type"),
                "secondary": release.get("release-group", {}).get("secondary-types") or [],
            }
            for recording in data.get("recordings", [])
            if isrc in recording.get("isrcs", [isrc])
            for release in recording.get("releases", [])
        ]
        self.cache[isrc] = {"checked": int(self.now), "releases": releases}
        return releases

    def verdict(self, isrc, album_name):
        """True if album_name is a fine release for this recording, False if not,
        None if MusicBrainz doesn't know the recording or that release."""
        releases = self.releases(isrc)
        matching = [release for release in releases if _title(release["title"]) == _title(album_name)]
        if not matching:
            return None
        types = set(matching[0]["secondary"])

        if "Soundtrack" in types:
            released = min((release["date"] for release in matching if release["date"]), default="")
            return not any(
                release["primary"] == "Album"
                and not {"Soundtrack", "Compilation"} & set(release["secondary"])
                and release["date"] and (not released or release["date"] < released)
                for release in releases
            )

        for kind in types & INCIDENTAL_TYPES:
            if not all(kind in release["secondary"] for release in releases):
                return False
        return True

# Spotify Utils

## Building

Build using the following command (replacing `VERSION` with the desired version tag):
`docker buildx build . -t xor110/spotifyutils:v<VERSION> --platform linux/arm/v7,linux/arm64/v8,linux/amd64 --push`

## Upgrading versions

`spotifyutils upgrade-versions` finds tracks in Liked Songs and your own playlists that are singles with an identical (same ISRC) album release, or clean tracks with an explicit version, and saved albums with an explicit version. It swaps them straight away; use `--dry-run` to only list them, or `-i` to confirm each swap.

Replaced Liked Songs move to the top of the list, since Spotify sets a new added date.

Each proposed swap's target release is checked on MusicBrainz (by ISRC): a compilation, remix, live or DJ-mix release is only used if the recording appears only on that kind of release, and a soundtrack only if no ordinary album had the recording first. If MusicBrainz doesn't know the release the swap is skipped (`--musicbrainz-unknown allow` to swap anyway); `--no-musicbrainz` turns the check off. While MusicBrainz is busy, a single still moves to an ordinary album by its own artist, and everything else waits for the next run.

`--state FILE` remembers tracks and albums that had nothing better, and skips them until a recheck is due (weekly for singles released in the last year, otherwise every 90 days, and all of them when the rules change).

## Signing in without a client secret

With `--client-id` (or `SPOTIFY_CLIENT_ID`), sign-in uses PKCE and the token is cached at `--cache-path` (`SPOTIFY_CACHE_PATH`). Run `spotifyutils --client-id ID auth` once, open the URL, and paste back the `http://127.0.0.1:30001/callback?...` address you land on. The app needs that redirect URI.

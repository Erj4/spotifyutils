# Spotify Utils

## Building

Build using the following command (replacing `VERSION` with the desired version tag):
`docker buildx build . -t xor110/spotifyutils:v<VERSION> --platform linux/arm/v7,linux/arm64/v8,linux/amd64 --push`

## Upgrading versions

`spotifyutils upgrade-versions` finds tracks in Liked Songs and your own playlists that are singles with an identical (same ISRC) album release, or clean tracks with an explicit version, and saved albums with an explicit version. It swaps them straight away; use `--dry-run` to only list them, or `-i` to confirm each swap.

Replaced Liked Songs move to the top of the list, since Spotify sets a new added date.

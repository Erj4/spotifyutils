import asyncio
import click
import yaml

from spotifyutils.buffered import auto_paginate, BufferedFunction
from spotifyutils import connection, upgrade
from spotifyutils.musicbrainz import MusicBrainz


@click.group()
@click.option("--cred-file", "--credentials-file", "-c", default="credentials.yaml")
@click.option("--client-id", envvar="SPOTIFY_CLIENT_ID",
              help="Use PKCE sign-in with this client ID instead of a credentials file.")
@click.option("--cache-path", envvar="SPOTIFY_CACHE_PATH", default=".cache")
@click.option("--callback-url", "--url")
@click.option("--discord-user-id", "--discord-user", required=False)
@click.pass_context
def cli(ctx, cred_file, client_id, cache_path, callback_url, discord_user_id):
    if client_id:
        auth_manager = connection.get_pkce_auth(
            client_id, callback_url or "http://127.0.0.1:30001/callback", cache_path)
        if ctx.invoked_subcommand == "auth":
            ctx.obj = auth_manager
        else:
            ctx.obj = connection.get_pkce_connection(auth_manager)
        return

    with click.open_file(cred_file) as f:
        credentials = yaml.safe_load(f)

    if "spotify" not in credentials:
        raise click.exceptions.ClickException(
            f"Spotify credentials missing from credential file '{cred_file}'")

    if "id" not in credentials["spotify"]:
        raise click.exceptions.ClickException(
            f"Spotify id missing from credential file '{cred_file}'")

    if "secret" not in credentials["spotify"]:
        raise click.exceptions.ClickException(
            f"Spotify secret missing from credential file '{cred_file}'")

    async def discord_send_auth_request(credentials, user_id, url):
        import discord

        if "discord" not in credentials:
            raise click.exceptions.ClickException(
                f"Discord credentials missing from credential file '{cred_file}'")
        if "token" not in credentials["discord"]:
            raise click.exceptions.ClickException(
                f"Discord token missing from credential file '{cred_file}'")

        client = discord.Client()
        try:
            await client.login(credentials["discord"]["token"])
            user = await client.fetch_user(user_id)
            await user.send(f"Spotify utils needs you to authorise:\n{url}")
        finally:
            if not client.is_closed():
                await client.close()

    def send_auth_request(url):
        if discord_user_id is not None:
            asyncio.run(discord_send_auth_request(
                credentials, discord_user_id, url))

    ctx.obj = connection.get_connection(
        credentials["spotify"]["id"],
        credentials["spotify"]["secret"],
        send_auth_request,
        callback_url or "http://127.0.0.1:30001/callback"
    )


@cli.command()
@click.pass_obj
def auth(auth_manager):
    """Sign in to Spotify (PKCE) and cache the token."""
    if not isinstance(auth_manager, connection.SpotifyPKCE):
        raise click.exceptions.UsageError("auth needs --client-id")
    url = auth_manager.get_authorize_url()
    redirect = click.prompt(
        f"Open this URL, approve, then paste the address you land on:\n{url}\nAddress",
        hide_input=True,
    )
    auth_manager.get_access_token(auth_manager.parse_response_code(redirect), check_cache=False)
    click.echo(f"Token saved to {auth_manager.cache_handler.cache_path}")


def get_user_playlist_id(spotify, name):
    if name is None:
        return None

    playlists = {
        playlist["name"]: playlist
        for playlist in auto_paginate(spotify, spotify.current_user_playlists())
    }

    if name not in playlists:
        raise click.exceptions.UsageError(
            f"Playlist {name} isn't one of your playlists\nShould be one of: {list(playlists.keys())}"
        )

    playlist = playlists[name]
    length = (playlist.get("items") or playlist.get("tracks"))["total"]

    click.echo(f"Playlist {name} has {length} song(s)")

    return playlist["id"]


@cli.command()
@click.option(
    "--playlist",
    "-p",
    "playlist_id",
    required=False,
    callback=lambda ctx, _, value: get_user_playlist_id(ctx.obj, value)
)
@click.option("--interactive", "-i", is_flag=True)
@click.pass_obj
def like_playlist(spotify, playlist_id, interactive):
    playlist_names = [
        playlist["name"] for playlist
        in auto_paginate(spotify, spotify.current_user_playlists())
    ]

    if playlist_id is None:
        playlist = click.prompt(
            "Playlist to like", type=click.Choice(playlist_names)
        )

        playlist_id = get_user_playlist_id(spotify, playlist)

    songs_result = spotify.playlist_tracks(playlist_id)

    buffered_save_track = BufferedFunction(
        spotify.current_user_saved_tracks_add,
        50
    )

    with buffered_save_track:
        with click.progressbar(auto_paginate(spotify, songs_result)) as songs:
            for song in songs:
                track = song["track"]

                if interactive:
                    prompt_text = "Title:\t{title}\nArtist:\t{artist}\nAlbum:\t{album}".format(
                        title=track["name"],
                        artist=", ".join(
                            map(lambda artist: artist["name"], track["artists"])),
                        album=track["album"]["name"]
                    )
                    click.secho(prompt_text, fg='green', err=True)

                if not interactive or click.confirm("Add to library?", default=True, err=True):
                    buffered_save_track(track["id"])


@cli.command()
@click.option("--liked/--no-liked", default=True, help="Check Liked Songs.")
@click.option("--albums/--no-albums", default=True, help="Check saved albums.")
@click.option("--playlist", "-p", "playlist_names", multiple=True,
              help="Only check these playlists (default: all playlists you own).")
@click.option("--no-playlists", is_flag=True)
@click.option("--interactive", "-i", is_flag=True)
@click.option("--dry-run", is_flag=True, help="Only list the swaps.")
@click.option("--state", "state_path", envvar="SPOTIFYUTILS_STATE", type=click.Path(dir_okay=False),
              help="Remember checked tracks here and skip them until a recheck is due.")
@click.option("--musicbrainz/--no-musicbrainz", "use_musicbrainz", default=True,
              help="Check target releases' types (compilation, remix, soundtrack...) on MusicBrainz.")
@click.option("--musicbrainz-unknown", type=click.Choice(["skip", "allow"]), default="skip",
              help="What to do when MusicBrainz doesn't know the target release.")
@click.pass_obj
def upgrade_versions(spotify, liked, albums, playlist_names, no_playlists, interactive, dry_run, state_path,
                     use_musicbrainz, musicbrainz_unknown):
    """Swap singles for identical album tracks and clean versions for explicit ones."""
    me = spotify.current_user()["id"]

    saved_albums = [
        entry["album"]
        for entry in auto_paginate(spotify, spotify.current_user_saved_albums(limit=50))
    ]
    state = upgrade.State(state_path)
    finder = upgrade.Finder(
        spotify, {album["id"] for album in saved_albums}, state,
        releases=MusicBrainz(state.musicbrainz) if use_musicbrainz else None,
        allow_unknown=musicbrainz_unknown == "allow",
    )

    decisions = {}

    def select(where, found):
        selected = {}
        for uri, replacement in found.items():
            click.echo(f"{where}: {replacement.describe()}", err=interactive)
            if interactive and not dry_run and uri not in decisions:
                decisions[uri] = click.confirm("Swap?", default=True, err=True)
                if not decisions[uri]:
                    state.keep_as_is(replacement.old["uri"])
            if decisions.get(uri, True):
                selected[uri] = replacement
        return selected

    def find_tracks(where, tracks):
        found = {}
        for checked, track in enumerate(tracks, 1):
            replacement = finder.track(track)
            if replacement:
                found[track["uri"]] = replacement
            if checked % 200 == 0:
                click.echo(f"{where}: {checked}/{len(tracks)} checked, {len(found)} to swap, "
                           f"{finder.searched} searches so far", err=True)
        return found

    if liked:
        tracks = [
            entry["track"]
            for entry in auto_paginate(spotify, spotify.current_user_saved_tracks(limit=50))
            if entry.get("track") and entry["track"].get("id")
        ]
        found = select("Liked Songs", find_tracks("Liked Songs", tracks))
        if not dry_run and found:
            upgrade.replace_in_library(
                spotify, list(found.values()),
                spotify.current_user_saved_tracks_add,
                spotify.current_user_saved_tracks_delete,
                spotify.current_user_saved_tracks_contains,
            )

    if albums:
        found = select("Saved albums", {
            album["uri"]: replacement for album in saved_albums
            if (replacement := finder.album(album))
        })
        if not dry_run and found:
            upgrade.replace_in_library(
                spotify, list(found.values()),
                spotify.current_user_saved_albums_add,
                spotify.current_user_saved_albums_delete,
                spotify.current_user_saved_albums_contains,
            )

    if not no_playlists:
        playlists = [
            playlist for playlist in auto_paginate(spotify, spotify.current_user_playlists())
            if playlist["owner"]["id"] == me
            and (not playlist_names or playlist["name"] in playlist_names)
        ]
        missing = set(playlist_names) - {playlist["name"] for playlist in playlists}
        if missing:
            raise click.exceptions.UsageError(f"Not playlists you own: {sorted(missing)}")

        for playlist in playlists:
            entries = upgrade.playlist_entries(spotify, playlist["id"])
            found = select(playlist["name"], find_tracks(playlist["name"], [entry for entry in entries if entry]))
            if not dry_run and found:
                upgrade.replace_in_playlist(spotify, playlist["id"], entries, found)

    state.save()
    checks = ", ".join(f"{n} {kind}" for kind, n in sorted(finder.release_checks.items()))
    click.echo(f"Done: {finder.searched} searches; MusicBrainz: {checks or 'no checks'}.", err=True)


@cli.command()
@click.argument("uris", nargs=-1, required=True)
@click.option("--state", "state_path", envvar="SPOTIFYUTILS_STATE", required=True,
              type=click.Path(dir_okay=False))
def keep(uris, state_path):
    """Never let upgrade-versions swap these track or album URIs."""
    state = upgrade.State(state_path)
    for uri in uris:
        state.keep_as_is(uri)
    state.save()

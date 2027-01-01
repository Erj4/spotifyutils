import click

from spotipy import Spotify, SpotifyOAuth, SpotifyPKCE
from spotipy.oauth2 import start_local_http_server

SCOPE = "user-library-modify,user-library-read,playlist-read-private,playlist-modify-private,playlist-modify-public,user-read-private,user-read-email"


def _spotify(auth_manager):
    return Spotify(
        auth_manager=auth_manager, requests_timeout=30,
        retries=20, status_retries=20, backoff_factor=1,
    )


def get_connection(client_id, client_secret, send_auth_request, callback_url):
    auth_manager = SpotifyOAuth(
        client_id, client_secret, callback_url, scope=SCOPE, open_browser=False
    )

    url = auth_manager.get_authorize_url()
    click.echo(f"Auth URL: {url}")

    if auth_manager.get_cached_token() is None:
        send_auth_request(url)
        start_local_http_server(30001)

    return _spotify(auth_manager)


def get_pkce_auth(client_id, callback_url, cache_path):
    return SpotifyPKCE(
        client_id=client_id, redirect_uri=callback_url, scope=SCOPE,
        cache_path=cache_path, open_browser=False,
    )


def has_token(auth_manager):
    return auth_manager.validate_token(auth_manager.cache_handler.get_cached_token()) is not None


def get_pkce_connection(auth_manager):
    if not has_token(auth_manager):
        raise click.exceptions.ClickException(
            "No Spotify token cached; run `spotifyutils auth` first")
    return _spotify(auth_manager)

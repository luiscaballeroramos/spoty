import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable

import psycopg
from cryptography.fernet import Fernet, InvalidToken


class TokenStoreError(Exception):
    pass


@dataclass(frozen=True)
class SpotifyCredentials:
    account_id: str = field(repr=False)
    display_name: str = field(repr=False)
    refresh_token: str = field(repr=False)
    can_follow_artists: bool


class SpotifyTokenStore:
    def __init__(
        self,
        database_url: str,
        encryption_key: str,
        *,
        connect: Callable[..., Any] | None = None,
    ):
        if not database_url.strip():
            raise TokenStoreError("Configura SPOTIFY_TOKEN_DB_URL.")
        try:
            self._cipher = Fernet(encryption_key.encode())
        except (AttributeError, ValueError):
            raise TokenStoreError("SPOTIFY_TOKEN_ENCRYPTION_KEY no es una clave Fernet válida.") from None
        self._database_url = database_url
        self._connect = connect or psycopg.connect

    def load(self, user_key: str) -> SpotifyCredentials | None:
        self._validate_user_key(user_key)
        row = self._run(
            lambda connection: connection.execute(
                "SELECT payload FROM spotify_user_tokens WHERE user_key = %s",
                (user_key,),
            ).fetchone()
        )
        if row is None:
            return None
        try:
            payload = json.loads(self._cipher.decrypt(bytes(row[0])))
            account_id = payload["account_id"]
            display_name = payload["display_name"]
            refresh_token = payload["refresh_token"]
            can_follow_artists = payload["can_follow_artists"]
            if (
                not isinstance(account_id, str) or not account_id
                or not isinstance(display_name, str) or not display_name
                or not isinstance(refresh_token, str) or not refresh_token
                or type(can_follow_artists) is not bool
            ):
                raise ValueError
        except (InvalidToken, KeyError, TypeError, ValueError, UnicodeDecodeError, json.JSONDecodeError):
            raise TokenStoreError("No se pudo descifrar la conexión privada de Spotify.") from None
        return SpotifyCredentials(account_id, display_name, refresh_token, can_follow_artists)

    def save(self, user_key: str, credentials: SpotifyCredentials) -> None:
        self._validate_user_key(user_key)
        payload = self._cipher.encrypt(json.dumps({
            "account_id": credentials.account_id,
            "display_name": credentials.display_name,
            "refresh_token": credentials.refresh_token,
            "can_follow_artists": credentials.can_follow_artists,
        }, separators=(",", ":")).encode())
        self._run(lambda connection: connection.execute(
            """
            INSERT INTO spotify_user_tokens (user_key, payload)
            VALUES (%s, %s)
            ON CONFLICT (user_key) DO UPDATE
            SET payload = EXCLUDED.payload, updated_at = now()
            """,
            (user_key, payload),
        ))

    def delete(self, user_key: str) -> None:
        self._validate_user_key(user_key)
        self._run(lambda connection: connection.execute(
            "DELETE FROM spotify_user_tokens WHERE user_key = %s",
            (user_key,),
        ))

    def _run(self, operation: Callable[[Any], Any]) -> Any:
        try:
            with self._connect(self._database_url, connect_timeout=5) as connection:
                connection.execute("""
                    CREATE TABLE IF NOT EXISTS spotify_user_tokens (
                        user_key TEXT PRIMARY KEY,
                        payload BYTEA NOT NULL,
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
                    )
                """)
                return operation(connection)
        except psycopg.Error:
            raise TokenStoreError("No se pudo acceder al almacén privado de Spotify.") from None

    @staticmethod
    def _validate_user_key(user_key: str) -> None:
        if not isinstance(user_key, str) or not re.fullmatch(r"[0-9a-f]{64}", user_key):
            raise TokenStoreError("La identidad privada de Spotify no es válida.")

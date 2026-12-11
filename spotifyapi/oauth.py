"""Short-lived OAuth handoff to the initiating Streamlit tab, using PKCE."""

import base64
import hashlib
import secrets
import threading
import time
from dataclasses import dataclass, field
from urllib.parse import urlencode

from spotifyapi.playback import OAuthConfig, SCOPES, SpotifyError, Token, request


@dataclass
class _Attempt:
    owner: str = field(repr=False)
    verifier: str = field(repr=False)
    config: OAuthConfig
    deadline: float
    claimed: bool = False
    token: Token | None = field(default=None, repr=False)
    error: str | None = None


class OAuthHandoff:
    """Only the initiating tab's private owner key can retrieve the token."""

    def __init__(self) -> None:
        self._attempts: dict[str, _Attempt] = {}
        self._lock = threading.Lock()

    def _expire(self) -> None:
        now = time.monotonic()
        for state in list(self._attempts):
            if self._attempts[state].deadline < now:
                del self._attempts[state]

    def begin(self, owner: str, config: OAuthConfig) -> tuple[str, str]:
        with self._lock:
            self._expire()
            for state in list(self._attempts):
                if self._attempts[state].owner == owner:
                    del self._attempts[state]
            if len(self._attempts) >= 500:
                raise SpotifyError("Hay demasiadas conexiones pendientes. Inténtalo más tarde.")
            state = secrets.token_urlsafe(32)
            verifier = secrets.token_urlsafe(64)
            challenge = base64.urlsafe_b64encode(
                hashlib.sha256(verifier.encode("ascii")).digest()
            ).rstrip(b"=").decode("ascii")
            self._attempts[state] = _Attempt(owner, verifier, config, time.monotonic() + 600)
            return state, "https://accounts.spotify.com/authorize?" + urlencode({
                "client_id": config.client_id, "response_type": "code",
                "redirect_uri": config.redirect_uri, "state": state,
                "scope": " ".join(sorted(SCOPES)), "code_challenge_method": "S256",
                "code_challenge": challenge, "show_dialog": "true",
            })

    def complete(self, state: str, code: str | None, denied: bool = False) -> None:
        with self._lock:
            self._expire()
            attempt = self._attempts.get(state)
            if attempt is None or attempt.claimed:
                raise SpotifyError("Esta autorización ha caducado o ya se utilizó. Vuelve a conectar.")
            attempt.claimed = True
        try:
            if denied:
                raise SpotifyError("No has autorizado la conexión con Spotify.")
            if not code:
                raise SpotifyError("Spotify no devolvió el código de autorización.")
            response = request("POST", "https://accounts.spotify.com/api/token", data={
                "grant_type": "authorization_code", "code": code,
                "redirect_uri": attempt.config.redirect_uri,
                "client_id": attempt.config.client_id, "code_verifier": attempt.verifier,
            })
            token = Token.from_response(response)
        except SpotifyError as error:
            with self._lock:
                attempt.error = str(error)
            raise
        else:
            with self._lock:
                attempt.token = token

    def take(self, state: str, owner: str) -> Token | None:
        with self._lock:
            self._expire()
            attempt = self._attempts.get(state)
            if attempt is None:
                raise SpotifyError("La conexión ha caducado. Pulsa Conectar de nuevo.")
            if not secrets.compare_digest(attempt.owner, owner):
                raise SpotifyError("La autorización pertenece a otra sesión.")
            if attempt.error:
                del self._attempts[state]
                raise SpotifyError(attempt.error)
            if attempt.token:
                del self._attempts[state]
                return attempt.token
            return None

    def cancel(self, state: str, owner: str) -> None:
        with self._lock:
            attempt = self._attempts.get(state)
            if attempt and secrets.compare_digest(attempt.owner, owner):
                del self._attempts[state]

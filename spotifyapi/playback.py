"""Per-visitor Spotify access. Never reads the capture service's refresh token."""

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import requests

from spotifyapi.request_policy import RateLimited as RateLimited, SpotifyError as SpotifyError, send


FOLLOW_ARTISTS_SCOPE = "user-follow-modify"
MAX_SAVED_BATCH = 40
PLAYBACK_SCOPES = frozenset({
    "user-read-playback-state", "user-modify-playback-state",
    "user-read-recently-played", "user-library-read", "user-library-modify",
})
SCOPES = PLAYBACK_SCOPES | {FOLLOW_ARTISTS_SCOPE}


class AuthorizationRequired(SpotifyError):
    pass


class DeviceUnavailable(SpotifyError):
    pass


class UpstreamFailure(SpotifyError):
    def __init__(self, message: str, *, status: int):
        super().__init__(message)
        self.status = status


def request(method: str, url: str, **kwargs: Any) -> requests.Response:
    try:
        response = send(url, lambda: requests.request(
            method, url, timeout=15, allow_redirects=False, **kwargs,
        ))
    except requests.RequestException:
        raise SpotifyError("No se pudo contactar con Spotify. Vuelve a intentarlo.") from None
    status = response.status_code
    if status == 400 and url == "https://accounts.spotify.com/api/token":
        raise AuthorizationRequired("Spotify ha rechazado la autorización. Conecta de nuevo.")
    if status == 401:
        raise AuthorizationRequired("La conexión con Spotify ha caducado. Conecta de nuevo.")
    if status == 403:
        raise SpotifyError(
            "Spotify no permite esta acción. Comprueba los permisos, Spotify Premium "
            "y que tu cuenta esté autorizada para esta aplicación."
        )
    if status == 404:
        raise DeviceUnavailable("No hay un dispositivo compatible activo. Abre Spotify y reproduce algo.")
    if status >= 500:
        raise UpstreamFailure(f"Spotify no pudo completar la petición (HTTP {status}).", status=status)
    if not 200 <= status < 300:
        raise SpotifyError(f"Spotify no pudo completar la petición (HTTP {status}).")
    return response


def json_body(response: requests.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        raise SpotifyError("Spotify devolvió una respuesta no válida.") from None


@dataclass(frozen=True)
class OAuthConfig:
    client_id: str
    redirect_uri: str

    def __post_init__(self) -> None:
        uri = urlsplit(self.redirect_uri)
        if not self.client_id.strip():
            raise ValueError("Configura SPOTIFY_CLIENT_ID.")
        if (
            not uri.hostname or uri.username is not None or uri.password is not None
            or uri.query or uri.fragment
            or not (uri.scheme == "https" or (
                uri.scheme == "http" and uri.hostname in ("127.0.0.1", "::1")
            ))
        ):
            raise ValueError("SPOTIFY_REDIRECT_URI debe usar HTTPS o una dirección loopback HTTP, sin parámetros.")


@dataclass
class Token:
    access: str = field(repr=False)
    refresh: str = field(repr=False)
    expires_at: float
    can_follow_artists: bool = False

    @classmethod
    def from_response(cls, response: requests.Response, previous: "Token | None" = None) -> "Token":
        payload = json_body(response)
        if not isinstance(payload, dict):
            raise SpotifyError("Spotify devolvió credenciales no válidas.")
        access = payload.get("access_token")
        refresh = payload.get("refresh_token") or (previous.refresh if previous else None)
        expires = payload.get("expires_in")
        scope = payload.get("scope")
        if (
            not isinstance(access, str) or not access
            or not isinstance(refresh, str) or not refresh
            or type(expires) is not int or expires <= 0
            or str(payload.get("token_type", "")).lower() != "bearer"
        ):
            raise SpotifyError("Spotify devolvió credenciales incompletas.")
        granted = set(scope.split()) if isinstance(scope, str) else set()
        if not PLAYBACK_SCOPES <= granted and (
            scope is not None or previous is None
        ):
            raise AuthorizationRequired("Faltan permisos de reproducción o favoritos. Autoriza de nuevo.")
        can_follow_artists = (
            getattr(previous, "can_follow_artists", False) if scope is None else FOLLOW_ARTISTS_SCOPE in granted
        )
        return cls(access, refresh, time.monotonic() + expires, can_follow_artists)


@dataclass(frozen=True)
class PlaybackSnapshot:
    device_id: str
    uri: str
    position_ms: int | None
    context_uri: str | None
    queue_uris: tuple[str, ...]


class PlaybackClient:
    def __init__(self, config: OAuthConfig, token: Token):
        self.config = config
        self.token = token
        self._refresh_handler: Callable[[Token], None] | None = None

    def set_refresh_handler(self, handler: Callable[[Token], None] | None) -> None:
        self._refresh_handler = handler

    def api(self, method: str, path: str, **kwargs: Any) -> Any:
        if self.token.expires_at <= time.monotonic() + 30:
            response = request("POST", "https://accounts.spotify.com/api/token", data={
                "grant_type": "refresh_token", "refresh_token": self.token.refresh,
                "client_id": self.config.client_id,
            })
            self.token = Token.from_response(response, self.token)
            if self._refresh_handler is not None:
                self._refresh_handler(self.token)
        response = request(
            method, f"https://api.spotify.com/v1/{path}",
            headers={"Authorization": f"Bearer {self.token.access}"}, **kwargs,
        )
        if method in ("POST", "PUT", "DELETE") or response.status_code == 204:
            return None
        return json_body(response)

    def profile(self) -> dict:
        profile = self.api("GET", "me")
        if not isinstance(profile, dict) or not isinstance(profile.get("id"), str) or not profile["id"]:
            raise SpotifyError("Spotify no devolvió la identidad de la cuenta.")
        return profile

    def playback(self) -> dict | None:
        state = self.api("GET", "me/player")
        if state is not None and (
            not isinstance(state, dict) or type(state.get("is_playing")) is not bool
        ):
            raise SpotifyError("El estado de reproducción no es válido.")
        return state

    def devices(self) -> list[dict]:
        result = self.api("GET", "me/player/devices")
        devices = result.get("devices") if isinstance(result, dict) else None
        if not isinstance(devices, list) or any(not isinstance(device, dict) for device in devices):
            raise SpotifyError("Spotify devolvió una lista de dispositivos no válida.")
        return devices

    def adjacent(self) -> tuple[list[dict], list[dict]]:
        recent = self.api("GET", "me/player/recently-played", params={"limit": 10})
        if (
            not isinstance(recent, dict) or not isinstance(recent.get("items"), list)
            or any(not isinstance(item, dict) for item in recent["items"])
        ):
            raise SpotifyError("Spotify no devolvió un historial válido.")
        return recent["items"], self.queue()

    def queue(self) -> list[dict]:
        queue = self.api("GET", "me/player/queue")
        if (
            not isinstance(queue, dict) or not isinstance(queue.get("queue"), list)
            or any(not isinstance(item, dict) for item in queue["queue"])
        ):
            raise SpotifyError("Spotify no devolvió una cola válida.")
        return queue["queue"]

    def saved(self, uris: list[str]) -> dict[str, bool]:
        if not uris:
            return {}
        values = self.api("GET", "me/library/contains", params={"uris": ",".join(uris)})
        if not isinstance(values, list) or len(values) != len(uris) or any(
            type(value) is not bool for value in values
        ):
            raise SpotifyError("Spotify no devolvió el estado de los favoritos.")
        return dict(zip(uris, values))

    def set_saved(self, uris: tuple[str, ...], saved: bool) -> None:
        if not 1 <= len(uris) <= MAX_SAVED_BATCH:
            raise ValueError(f"Se necesitan entre 1 y {MAX_SAVED_BATCH} elementos de biblioteca.")
        if any(uri.startswith("spotify:artist:") for uri in uris) and not getattr(
            self.token, "can_follow_artists", False
        ):
            raise AuthorizationRequired("Para seguir artistas, pulsa «Volver a conectar» en Cuenta y autoriza el permiso.")
        self.api("PUT" if saved else "DELETE", "me/library", params={"uris": ",".join(uris)})

    def control(self, action: str, device_id: str) -> None:
        if action not in ("previous", "next", "play", "pause") or not device_id:
            raise ValueError("La acción necesita un dispositivo y un control válidos.")
        self.api(
            "POST" if action in ("previous", "next") else "PUT",
            f"me/player/{action}", params={"device_id": device_id},
        )

    def resume(self, snapshot: PlaybackSnapshot) -> None:
        live = self.playback() or {}
        device, item, context = (live.get(key) or {} for key in ("device", "item", "context"))
        if not all(isinstance(value, dict) for value in (device, item, context)):
            raise SpotifyError("Spotify devolvió un estado de reanudación no válido.")
        target_active = device.get("id") == snapshot.device_id and device.get("is_active") is True
        restore = not target_active or (
            f"spotify:track:{item.get('id')}" != snapshot.uri
            or bool(snapshot.context_uri and context.get("uri") != snapshot.context_uri)
        )
        payload: dict[str, Any] = (
            {"context_uri": snapshot.context_uri, "offset": {"uri": snapshot.uri}}
            if snapshot.context_uri else {"uris": [snapshot.uri, *snapshot.queue_uris]}
        )
        if snapshot.position_ms is not None:
            payload["position_ms"] = snapshot.position_ms
        params = {"device_id": snapshot.device_id}
        try:
            if restore:
                self.api("PUT", "me/player/play", params=params, json=payload)
            else:
                self.api("PUT", "me/player/play", params=params)
        except DeviceUnavailable:
            self.activate(snapshot.device_id)
            self.api("PUT", "me/player/play", params=params, json=payload)
        except UpstreamFailure as command_error:
            observed = self.playback() or {}
            observed_device = observed.get("device") or {}
            observed_item = observed.get("item") or {}
            if not isinstance(observed_device, dict) or not isinstance(observed_item, dict):
                raise SpotifyError("Spotify devolvió un estado de reanudación no válido.") from command_error
            observed_target = (
                observed_device.get("id") == snapshot.device_id
                and observed_device.get("is_active") is True
            )
            observed_track = f"spotify:track:{observed_item.get('id')}"
            if observed.get("is_playing"):
                if observed_target and observed_track == snapshot.uri:
                    return
                raise command_error
            if not observed_target:
                self.activate(snapshot.device_id)
                self.api("PUT", "me/player/play", params=params, json=payload)
            elif observed_track == snapshot.uri and (
                not snapshot.context_uri or (observed.get("context") or {}).get("uri") == snapshot.context_uri
            ):
                self.api("PUT", "me/player/play", params=params)
            else:
                self.api("PUT", "me/player/play", params=params, json=payload)

    def activate(self, device_id: str) -> None:
        try:
            try:
                self.api("PUT", "me/player", json={"device_ids": [device_id], "play": False})
            except DeviceUnavailable:
                self.api("PUT", "me/player", json={"device_ids": [device_id], "play": True})
            for attempt in range(3):
                if attempt:
                    time.sleep(1)
                response = self.api("GET", "me/player/devices")
                devices = response.get("devices") if isinstance(response, dict) else None
                if not isinstance(devices, list) or any(not isinstance(item, dict) for item in devices):
                    raise SpotifyError("Spotify devolvió una lista de dispositivos no válida.")
                if any(item.get("id") == device_id and item.get("is_active") is True for item in devices):
                    return
            raise SpotifyError(
                "Spotify no confirmó la activación del dispositivo original. "
                "Abre Spotify en ese dispositivo y vuelve a intentarlo."
            )
        except (RateLimited, UpstreamFailure):
            raise
        except SpotifyError as error:
            raise type(error)(
                f"No se pudo activar el dispositivo original: {error}",
                retry_after=error.retry_after,
            ) from error

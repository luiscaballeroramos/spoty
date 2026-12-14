"""Live reproduction page; all account state is scoped to the visitor session."""

import secrets
import time
from dataclasses import dataclass, field, replace
from html import escape
from pathlib import Path
from threading import Lock
from typing import Callable, Generic, TypeVar

import streamlit as st
from streamlit_template import Layout, LayoutStyle, render_image_card, render_layout

from mobile_dashboard import cover_url
from spotifyapi.oauth import OAuthHandoff
from spotifyapi.request_policy import AdmissionLimited
from spotifyapi.playback import (
    MAX_SAVED_BATCH, AuthorizationRequired, DeviceUnavailable, OAuthConfig, PlaybackClient,
    PlaybackSnapshot, RateLimited, SpotifyError, Token,
)
from spotifyapi.token_store import SpotifyCredentials, SpotifyTokenStore, TokenStoreError


SESSION_KEY = "spotify_playback_session"
PLAYER_REFRESH_SECONDS = 2
MANUAL_REFRESH_SECONDS = 5
SHARED_READ_SECONDS = 4
MIN_POLL_SECONDS = 30
UNKNOWN_PROGRESS_POLL_SECONDS = 120
HORIZONTAL = Layout((("previous", "current", "next"),), (1, 2, 1), (1,), min_height=0)
VERTICAL = Layout((("previous",), ("current",), ("next",)), (1,), (1, 2, 1), min_height=0)
STYLE = LayoutStyle(gap=0, padding=0, radius=0, border_width=0,
                    viewport_offset=0, min_height=0, edge_to_edge=True)
PLAYER_TOAST_KEY = "spotify_playback_toast"
PLAYER_PROGRESS_KEY = "spotify_playback_progress"


@dataclass(frozen=True)
class Track:
    id: str
    title: str
    artists: str
    album: str
    image: str | None
    artist_ids: tuple[str, ...]
    album_id: str | None

    @property
    def uri(self) -> str:
        return f"spotify:track:{self.id}"


def track_from(payload: object) -> Track | None:
    if payload is None:
        return None
    if not isinstance(payload, dict):
        raise SpotifyError("Spotify devolvió una canción no válida.")
    if payload.get("type") not in (None, "track") or payload.get("is_local"):
        return None
    identifier = payload.get("id")
    if not isinstance(identifier, str) or not identifier.isalnum():
        return None
    artists = payload.get("artists") or []
    album = payload.get("album") or {}
    if not isinstance(artists, list) or not isinstance(album, dict) or any(
        not isinstance(artist, dict) for artist in artists
    ):
        raise SpotifyError("Spotify devolvió metadatos de canción no válidos.")
    images = album.get("images") or []
    if not isinstance(images, list):
        raise SpotifyError("Spotify devolvió portadas no válidas.")
    image_urls = [image["url"] for image in images if isinstance(image, dict) and isinstance(image.get("url"), str)]
    image = cover_url(image_urls[:1]) if image_urls else None
    artist_ids = tuple(dict.fromkeys(
        artist_id for artist in artists
        if isinstance(artist_id := artist.get("id"), str) and artist_id.isalnum()
    ))
    album_id = album.get("id")
    return Track(
        identifier, str(payload.get("name") or identifier),
        ", ".join(str(artist["name"]) for artist in artists if artist.get("name")) or "Artista desconocido",
        str(album.get("name") or "Álbum desconocido"), image,
        artist_ids,
        album_id if isinstance(album_id, str) and album_id.isalnum() else None,
    )


T = TypeVar("T")


class RecentRead(Generic[T]):
    def __init__(self) -> None:
        self.lock = Lock()
        self.latest: tuple[tuple[str, ...], T, float] | None = None

    def read(
        self, fetch: Callable[[], T], *, fresh: bool, key: tuple[str, ...] = (),
    ) -> tuple[T, float]:
        with self.lock:
            if not fresh and self.latest is not None:
                previous_key, data, observed_at = self.latest
                if key == previous_key and 0 <= time.monotonic() - observed_at < SHARED_READ_SECONDS:
                    return data, observed_at
            self.latest = None
            data, observed_at = fetch(), time.monotonic()
            self.latest = key, data, observed_at
            return data, observed_at

    def invalidate(self) -> None:
        with self.lock:
            self.latest = None


@dataclass
class AccountReads:
    player: RecentRead[dict | None] = field(default_factory=RecentRead)
    adjacent: RecentRead[tuple[list[dict], list[dict]]] = field(default_factory=RecentRead)
    queue: RecentRead[list[dict]] = field(default_factory=RecentRead)
    saved: RecentRead[dict[str, bool]] = field(default_factory=RecentRead)


@st.cache_resource(max_entries=128, show_spinner=False)
def account_reads(account_key: tuple[str, str]) -> AccountReads:
    # Streamlit keys this cache by app and verified Spotify account, never by display name.
    return AccountReads()


@dataclass
class PlaybackSession:
    client: PlaybackClient
    name: str
    current: Track | None = None
    previous: Track | None = None
    following: Track | None = None
    playing: bool = False
    device_id: str | None = None
    device_name: str = ""
    restricted: bool = False
    disallowed: dict = field(default_factory=dict)
    saved: dict[str, bool] = field(default_factory=dict)
    next_poll: float = 0
    retry_at: float = 0
    rate_retries: int = 0
    last_updated: float | None = None
    progress_ms: int | None = None
    duration_ms: int | None = None
    details_pending: bool = True
    history_loaded: bool = False
    error: str | None = None
    needs_auth: bool = False
    notice: str | None = None
    pause_requested: bool = False
    resume_only: bool = False
    paused_snapshot: PlaybackSnapshot | None = None
    waiting_for_device: bool = False
    next_device_check: float = 0
    refresh_requested: bool = False
    next_manual_refresh: float = 0
    pending_control: str | None = None
    awaiting_confirmation: bool = False
    account_key: tuple[str, str] | None = None
    queue_track_id: str | None = None
    queued: tuple[Track | None, ...] = ()

    def poll(self) -> None:
        now = time.monotonic()
        if (
            self.needs_auth or now < max(self.next_poll, self.retry_at)
            or (self.waiting_for_device and not self.refresh_requested)
        ):
            return
        manual = self.refresh_requested
        self.refresh_requested = False
        pending_control = self.pending_control
        fresh = manual or self.awaiting_confirmation
        try:
            if self.account_key is None:
                state = self.client.playback()
                observed_at = time.monotonic()
            else:
                state, observed_at = account_reads(self.account_key).player.read(self.client.playback, fresh=fresh)
            now = time.monotonic()
            self.awaiting_confirmation = False
            self.pending_control = None
            self.next_poll = float("inf")
            self.notice = None
            if state is None:
                self.last_updated = observed_at
                self.rate_retries = 0
                if pending_control == "play":
                    self.schedule_confirmation(now)
                if self.pause_requested and self.current and self.paused_snapshot:
                    self.playing = False
                    self.progress_ms = self.paused_snapshot.position_ms
                    self.resume_only = True
                    if self.error and not self.waiting_for_device:
                        return
                    self.error = None
                    if now >= self.next_device_check:
                        try:
                            devices = self.client.devices()
                        except DeviceUnavailable:
                            devices = []
                        self.waiting_for_device = not any(
                            device.get("id") == self.paused_snapshot.device_id
                            for device in devices
                        )
                        self.next_device_check = now + 5
                    if self.waiting_for_device:
                        self.notice = (
                            f"Abre Spotify en {self.device_name} y pulsa Play. "
                            "Después ve a Cuenta y pulsa «Ya abrí Spotify: comprobar». "
                            "La búsqueda automática está detenida."
                        )
                    else:
                        self.notice = (
                            f"Se detectó {self.device_name}. Pulsa Reanudar aquí para continuar."
                        )
                    return
                self.current = self.previous = self.following = None
                self.progress_ms = self.duration_ms = None
                self.device_id = None
                self.device_name = ""
                self.playing = self.restricted = False
                self.pause_requested = self.resume_only = False
                self.paused_snapshot = None
                self.waiting_for_device = False
                self.next_device_check = 0
                self.disallowed = {}
                self.saved = {}
                self.details_pending = True
                self.queue_track_id = None
                self.queued = ()
                self.error = None
                self.notice = "No hay reproducción activa. Abre Spotify en un dispositivo y reproduce una canción."
                return
            device = state.get("device") or {}
            actions = state.get("actions") or {}
            if not isinstance(device, dict) or not isinstance(actions, dict):
                raise SpotifyError("Spotify devolvió un dispositivo o controles no válidos.")
            disallowed = actions.get("disallows") or {}
            if not isinstance(disallowed, dict):
                raise SpotifyError("Spotify devolvió restricciones de control no válidas.")
            current = track_from(state.get("item"))
            changed = (current.id if current else None) != (self.current.id if self.current else None)
            device_id = device.get("id")
            device_changed = device_id != self.device_id
            if (
                changed or device_changed
                or (state["is_playing"] and (not self.playing or self.resume_only))
            ):
                self.pause_requested = False
                self.paused_snapshot = None
            self.waiting_for_device = False
            self.next_device_check = 0
            self.resume_only = False
            if changed:
                self.previous = self.current
                self.following = None
            if current is None or device_changed or manual:
                self.queue_track_id = None
                self.queued = ()
            self.details_pending |= changed or device_changed or manual
            self.current = current
            self.playing = state["is_playing"]
            self.device_id = device_id if isinstance(device_id, str) and device_id else None
            self.device_name = str(device.get("name") or "Dispositivo Spotify")
            self.restricted = bool(device.get("is_restricted"))
            self.disallowed = disallowed
            self.last_updated = observed_at
            progress = state.get("progress_ms")
            duration = (state.get("item") or {}).get("duration_ms") if current else None
            self.progress_ms = progress if type(progress) is int and progress >= 0 else None
            self.duration_ms = duration if type(duration) is int and duration > 0 else None
            if self.playing and self.device_id:
                delay = UNKNOWN_PROGRESS_POLL_SECONDS
                if self.progress_ms is not None and self.duration_ms is not None:
                    remaining = self.duration_ms - self.progress_ms
                    if remaining > 0:
                        delay = max(MIN_POLL_SECONDS, remaining / 1000 + PLAYER_REFRESH_SECONDS)
                self.next_poll = observed_at + delay
            if (
                (pending_control == "play" and not self.playing)
                or (pending_control == "pause" and self.playing)
                or (pending_control in ("previous", "next") and not changed)
            ):
                self.schedule_confirmation(now)
            if current is None:
                self.previous = self.following = None
                self.notice = "Esta vista muestra canciones de Spotify; el contenido actual no está disponible."
            elif self.details_pending:
                self.refresh_details(current, manual)
            self.error = None
            self.rate_retries = 0
        except SpotifyError as error:
            self.report(error)

    def schedule_confirmation(self, now: float) -> None:
        self.awaiting_confirmation = True
        self.next_poll = now + PLAYER_REFRESH_SECONDS

    def refresh_details(self, current: Track, manual: bool) -> None:
        shared = account_reads(self.account_key) if self.account_key is not None else None
        queue_key = (self.device_id or "", current.id)
        if self.queue_track_id != current.id:
            queued_next = self.queued[0] if self.queued else None
            if not self.history_loaded:
                if shared is None:
                    recent, queue = self.client.adjacent()
                else:
                    (recent, queue), _ = shared.adjacent.read(self.client.adjacent, fresh=manual, key=queue_key)
                self.previous = next(
                    (track for entry in recent
                     if (track := track_from(entry.get("track"))) and track.id != current.id),
                    None,
                )
                self.queued = tuple(track_from(item) for item in queue)
                self.history_loaded = True
            elif queued_next and queued_next.id == current.id and len(self.queued) > 1:
                self.queued = self.queued[1:]
            else:
                if shared is None:
                    queue = self.client.queue()
                else:
                    queue, _ = shared.queue.read(self.client.queue, fresh=manual, key=queue_key)
                self.queued = tuple(track_from(item) for item in queue)
            self.queue_track_id = current.id
        self.following = self.queued[0] if self.queued else None
        visible = dict.fromkeys(track.uri for track in (self.previous, current, self.following) if track)
        missing = [uri for uri in visible if manual or uri not in self.saved]
        if missing:
            # Fill the same request with upcoming songs, without a separate prefetch call.
            missing.extend(
                uri for uri in dict.fromkeys(track.uri for track in self.queued if track)
                if uri not in visible and uri not in self.saved
            )
            uris = missing[:MAX_SAVED_BATCH]
            if shared is None:
                updated = self.client.saved(uris)
            else:
                updated, _ = shared.saved.read(lambda: self.client.saved(uris), fresh=manual, key=tuple(uris))
            self.saved.update(updated)
            for uri in visible:
                if uri in self.saved:
                    self.saved[uri] = self.saved.pop(uri)
            self.saved = dict(list(self.saved.items())[-128:])
        self.details_pending = False

    def estimated_progress(self, now: float) -> int | None:
        if self.progress_ms is None or self.duration_ms is None:
            return None
        elapsed = max(0, now - self.last_updated) if self.playing and self.last_updated is not None else 0
        return min(self.duration_ms, self.progress_ms + int(elapsed * 1000))

    def report(self, error: SpotifyError) -> None:
        self.error = str(error)
        if self.awaiting_confirmation and isinstance(error, (AdmissionLimited, RateLimited)):
            self.error = f"Comando aceptado por Spotify; confirmación pendiente. {error}"
        self.notice = None
        now = time.monotonic()
        self.retry_at = now + max(5, error.retry_after)
        self.next_poll = float("inf")
        inactive = self.last_updated is not None and not (self.playing and self.device_id)
        if isinstance(error, (AdmissionLimited, RateLimited)):
            quota = isinstance(error, RateLimited) and error.quota_exceeded
            if not (quota or self.rate_retries or (inactive and not self.awaiting_confirmation)):
                self.next_poll = max(self.retry_at, now + MIN_POLL_SECONDS)
            self.rate_retries += 1
            if self.next_poll == float("inf"):
                self.error += " Después, pulsa «Actualizar reproducción»."
        self.needs_auth = isinstance(error, AuthorizationRequired)

    def request_refresh(self) -> None:
        now = time.monotonic()
        if self.needs_auth or now < max(self.retry_at, self.next_manual_refresh):
            return
        self.next_manual_refresh = now + MANUAL_REFRESH_SECONDS
        self.error = None
        self.rate_retries = 0
        self.refresh_requested = True
        self.next_poll = self.next_device_check = 0

    def can_control(self, action: str) -> bool:
        restriction = {
            "previous": "skipping_prev", "next": "skipping_next",
            "play": "resuming", "pause": "pausing",
        }[action]
        return bool(
            self.device_id and self.current and not self.restricted
            and not self.waiting_for_device
            and not self.error and (not self.resume_only or action == "play")
            and (self.resume_only or not self.disallowed.get(restriction))
        )

    def control(self, action: str) -> None:
        try:
            if not self.can_control(action) or self.device_id is None:
                raise SpotifyError("Este control no está disponible en el dispositivo actual.")
            snapshot = None
            if action == "pause":
                state = self.client.playback()
                device = state.get("device") if state else None
                track = track_from(state.get("item")) if state else None
                if (
                    state is None or not isinstance(device, dict)
                    or device.get("id") != self.device_id or track is None or track != self.current
                ):
                    raise SpotifyError("La reproducción ha cambiado. Actualiza antes de pausar.")
                context = state.get("context") or {}
                position = state.get("progress_ms")
                if (
                    not isinstance(context, dict)
                    or (context.get("uri") is not None and not isinstance(context["uri"], str))
                    or (position is not None and (type(position) is not int or position < 0))
                ):
                    raise SpotifyError("Spotify devolvió un contexto o posición no válidos.")
                queue = [] if context.get("uri") else [track_from(item) for item in self.client.queue()]
                snapshot = PlaybackSnapshot(
                    self.device_id, track.uri, position, context.get("uri"),
                    tuple(item.uri for item in queue if item)[:99],
                )
            if action == "play" and self.paused_snapshot:
                self.client.resume(self.paused_snapshot)
            else:
                self.client.control(action, self.device_id)
        except SpotifyError as error:
            if action == "play" and self.paused_snapshot and isinstance(error, DeviceUnavailable):
                self.error = None
                self.needs_auth = False
                self.resume_only = True
                self.waiting_for_device = True
                self.next_poll = self.next_device_check = time.monotonic() + 5
                self.notice = (
                    f"Spotify dejó de mostrar {self.device_name}. Abre Spotify en ese dispositivo "
                    "y pulsa Play. Después ve a Cuenta y pulsa «Ya abrí Spotify: comprobar». "
                    "La búsqueda automática está detenida."
                )
            else:
                self.report(error)
        else:
            # Do not retry commands or claim success before Spotify confirms the state.
            if self.account_key is not None:
                shared = account_reads(self.account_key)
                shared.player.invalidate()
                shared.adjacent.invalidate()
                shared.queue.invalidate()
            if action == "pause":
                self.paused_snapshot = snapshot
                self.pause_requested = True
            elif action != "play":
                self.paused_snapshot = None
                self.pause_requested = False
            self.pending_control = action
            self.awaiting_confirmation = True
            self.next_poll = 0

    def toggle_saved(self, track: Track) -> None:
        if self.error or self.resume_only or track.uri not in self.saved:
            raise SpotifyError("El favorito aún no se puede modificar. Actualiza la reproducción.")
        self._update_saved((track.uri,), not self.saved[track.uri])

    def save_library_items(self, uris: tuple[str, ...], confirmation: str) -> None:
        if self.error or self.resume_only:
            return
        pending = tuple(uri for uri in uris if not self.saved.get(uri))
        if pending:
            self._update_saved(pending, True, confirmation)

    def _update_saved(self, uris: tuple[str, ...], desired: bool, confirmation: str | None = None) -> None:
        try:
            for start in range(0, len(uris), MAX_SAVED_BATCH):
                batch = uris[start:start + MAX_SAVED_BATCH]
                self.client.set_saved(batch, desired)
                self.saved.update(dict.fromkeys(batch, desired))
                if self.account_key is not None and any(uri.startswith("spotify:track:") for uri in batch):
                    account_reads(self.account_key).saved.invalidate()
        except SpotifyError as error:
            self.report(error)
        else:
            if confirmation is not None:
                self.notice = confirmation


@st.cache_resource
def oauth_handoff() -> OAuthHandoff:
    return OAuthHandoff()


def process_callback() -> bool:
    if not any(key in st.query_params for key in ("code", "error")):
        return False
    state = st.query_params.get("state", "")
    code = st.query_params.get("code")
    denied = bool(st.query_params.get("error"))
    for key in ("state", "code", "error", "error_description"):
        if key in st.query_params:
            del st.query_params[key]
    try:
        oauth_handoff().complete(state, code, denied)
    except SpotifyError as error:
        st.error(str(error))
    else:
        st.success("Spotify autorizado. Vuelve a la pestaña desde la que pulsaste Conectar.")
        st.caption("Puedes cerrar esta pestaña. La cuenta solo se entrega a la sesión que inició la conexión.")
    return True


@st.fragment(run_every=2)
def render_connection(
    config: OAuthConfig,
    user_key: str | None = None,
    token_store: SpotifyTokenStore | None = None,
) -> None:
    st.subheader("Conectar tu Spotify")
    st.caption(
        "Autoriza en una nueva pestaña y vuelve aquí. Cada visitante controla su propia cuenta; "
        "necesitas Spotify Premium."
    )
    remember = False
    if user_key is not None and token_store is not None:
        remember = st.checkbox("Recordar mi conexión de Spotify", value=True, key="spotify_remember_connection")
    elif user_key is not None:
        st.info("La conexión solo durará esta sesión. Configura PostgreSQL y la clave de cifrado para recordarla.")
    owner = st.session_state.setdefault("spotify_oauth_owner", secrets.token_urlsafe(32))
    attempt = st.session_state.get("spotify_oauth_attempt")
    pending = st.session_state.get("spotify_pending_profile")
    try:
        if attempt:
            token = oauth_handoff().take(attempt[0], owner)
            if token:
                pending = (PlaybackClient(config, token), 0, "")
                st.session_state["spotify_pending_profile"] = pending
                del st.session_state["spotify_oauth_attempt"]
                attempt = None
        if pending:
            client, retry_at, message = pending
            if not message or st.button("Completar conexión", disabled=time.monotonic() < retry_at):
                try:
                    profile = client.profile()
                except (AdmissionLimited, RateLimited) as error:
                    message = str(error)
                    st.session_state["spotify_pending_profile"] = (
                        client, time.monotonic() + error.retry_after, message,
                    )
                else:
                    account_id = profile["id"]
                    display_name = str(profile.get("display_name") or account_id)
                    credentials = SpotifyCredentials(
                        account_id, display_name, client.token.refresh,
                        client.token.can_follow_artists,
                    )
                    if user_key is not None and token_store is not None:
                        try:
                            if remember:
                                client.set_refresh_handler(
                                    _refresh_handler(token_store, user_key, credentials)
                                )
                                token_store.save(user_key, credentials)
                            else:
                                token_store.delete(user_key)
                        except TokenStoreError:
                            st.session_state["spotify_store_notice"] = (
                                "No se pudo actualizar el acceso guardado; la sesión sigue activa, "
                                "pero no se garantiza la reconexión al cerrar."
                            )
                    st.session_state[SESSION_KEY] = PlaybackSession(
                        client, display_name, account_key=(config.client_id, account_id),
                    )
                    st.session_state["spotify_playback_user_key"] = user_key
                    del st.session_state["spotify_pending_profile"]
                    st.rerun()
            if message:
                st.warning(message)
            if st.button("Cancelar conexión"):
                del st.session_state["spotify_pending_profile"]
                st.rerun()
            return
    except SpotifyError as error:
        st.error(str(error))
        st.session_state.pop("spotify_oauth_attempt", None)
        st.session_state.pop("spotify_pending_profile", None)
        return
    if attempt:
        state, url = attempt
        st.link_button("Autorizar Spotify ↗", url)
        st.caption("La pestaña original debe permanecer abierta mientras autorizas.")
        if st.button("Cancelar conexión"):
            oauth_handoff().cancel(state, owner)
            del st.session_state["spotify_oauth_attempt"]
            st.rerun()
    elif st.button("Conectar Spotify", type="primary"):
        try:
            st.session_state["spotify_oauth_attempt"] = oauth_handoff().begin(owner, config)
        except SpotifyError as error:
            st.error(str(error))
        else:
            st.rerun()


def disconnect() -> None:
    st.session_state.pop(SESSION_KEY, None)
    st.session_state.pop("spotify_playback_user_key", None)
    st.session_state.pop(PLAYER_PROGRESS_KEY, None)
    st.session_state.pop("spotify_oauth_attempt", None)
    st.session_state.pop("spotify_oauth_owner", None)
    st.session_state.pop("spotify_pending_profile", None)


def disconnect_spotify(
    user_key: str | None,
    token_store: SpotifyTokenStore | None,
) -> None:
    if user_key is not None and token_store is None:
        raise TokenStoreError("Configura el almacén privado para borrar la conexión guardada.")
    if token_store is not None and user_key is not None:
        token_store.delete(user_key)
    disconnect()


def _refresh_handler(
    token_store: SpotifyTokenStore,
    user_key: str,
    credentials: SpotifyCredentials,
) -> Callable[[Token], None]:
    def persist(token: Token) -> None:
        try:
            token_store.save(
                user_key,
                replace(
                    credentials, refresh_token=token.refresh,
                    can_follow_artists=token.can_follow_artists,
                ),
            )
        except TokenStoreError:
            raise SpotifyError(
                "Spotify renovó el acceso, pero no se pudo guardar la nueva conexión. "
                "Vuelve a conectar antes de cerrar esta sesión."
            ) from None

    return persist


def playback_session() -> PlaybackSession:
    session = st.session_state[SESSION_KEY]
    client_type = type(session.client)
    stale_client = (
        client_type is not PlaybackClient
        and client_type.__name__ == PlaybackClient.__name__
        and client_type.__module__ == PlaybackClient.__module__
    )
    if type(session) is not PlaybackSession or stale_client:
        # Streamlit retains existing instances when their modules are reloaded.
        values = vars(session).copy()
        values.pop("next_details", None)
        if values.pop("confirm_control", False):
            values.setdefault("awaiting_confirmation", True)
        values.setdefault("retry_at", session.next_poll if session.error else 0)
        if "last_updated" not in values and not session.error:
            values["next_poll"] = 0
        client = PlaybackClient(session.client.config, session.client.token)
        client.set_refresh_handler(getattr(session.client, "_refresh_handler", None))
        values["client"] = client
        session = PlaybackSession(**values)
        st.session_state[SESSION_KEY] = session
    return session


def render_track(track: Track | None, position: str, session: PlaybackSession) -> None:
    action = ("pause" if session.playing else "play") if position == "current" else position
    label = {"previous": "<<", "current": ">||", "next": ">>"}[position]
    description = {
        "previous": "Anterior en Spotify (puede reiniciar la canción actual)",
        "current": "Pausar" if session.playing else "Reanudar",
        "next": "Siguiente en Spotify",
    }[position]

    def control() -> None:
        st.button(
            label, key=f"playback-command-{position}", help=description,
            disabled=not session.can_control(action),
            on_click=session.control, args=(action,),
        )

    def favorite() -> None:
        saved = session.saved.get(track.uri) if track else None
        if st.button(
            "♪", key=f"playback-favorite-{position}",
            type="primary" if saved else "secondary",
            help="Quitar de favoritos" if saved else "Guardar en favoritos",
            disabled=track is None or saved is None or bool(session.error) or session.resume_only,
        ) and track:
            session.toggle_saved(track)
            st.rerun()

    def library_button(
        kind: str, identifiers: tuple[str, ...], icon: str, help_text: str, confirmation: str,
    ) -> None:
        uris = tuple(f"spotify:{kind}:{identifier}" for identifier in identifiers)
        saved = all(session.saved.get(uri, False) for uri in uris)
        st.button(
            icon, key=f"playback-{kind}-{position}", type="primary" if saved else "secondary",
            help=confirmation if saved else help_text,
            disabled=saved or bool(session.error) or session.resume_only,
            on_click=session.save_library_items, args=(uris, confirmation),
        )

    def footer() -> None:
        if track is None:
            st.html('<div class="playback-card-meta"><span>Sin canción disponible</span></div>')
            return
        left, middle, right = st.columns(3, gap=None, vertical_alignment="center")
        with left:
            # A hot reload can leave cards from before artist IDs were stored as a tuple.
            if hasattr(track, "artist_ids") and track.artist_ids:
                library_button(
                    "artist", track.artist_ids, ":material/person:",
                    "Seguir a todos los artistas de la canción en Spotify",
                    "Artista seguido en Spotify." if len(track.artist_ids) == 1 else "Artistas seguidos en Spotify.",
                )
        with middle:
            artists, album = escape(track.artists), escape(track.album)
            st.html(
                f'<div class="playback-card-meta"><strong title="{artists}">{artists}</strong>'
                f'<span title="{album}">{album}</span></div>'
            )
        with right:
            if track.album_id:
                library_button(
                    "album", (track.album_id,), ":material/album:",
                    f"Guardar en Tu biblioteca: {track.album}", "Álbum guardado en Tu biblioteca.",
                )

    render_image_card(
        key=f"playback-card-{position}",
        title=track.title if track else {"previous": "Anterior", "current": "Sin reproducción", "next": "Siguiente"}[position],
        image_url=track.image if track else None, action=control, corner=favorite, footer=footer,
        blur=0 if position == "current" else 3,
    )


def render_player_progress(session: PlaybackSession, now: float) -> None:
    progress = session.estimated_progress(now)
    if session.current is None or progress is None or not session.duration_ms:
        st.session_state.pop(PLAYER_PROGRESS_KEY, None)
        return
    previous = st.session_state.get(PLAYER_PROGRESS_KEY)
    smooth = (
        session.playing and previous is not None
        and previous[0] == session.current.id and progress >= previous[1]
    )
    st.session_state[PLAYER_PROGRESS_KEY] = (session.current.id, progress)
    fraction = progress / session.duration_ms
    st.progress(fraction)
    # Preserve fractional positions: Streamlit rounds its native fill to whole percentages.
    st.html(f"""
    <style>
    .st-key-playback-shell [data-testid="stProgressBarTrack"] > div {{
        transform: translateX({(fraction - 1) * 100:.6f}%) !important;
        transition: transform {PLAYER_REFRESH_SECONDS if smooth else 0}s linear !important;
    }}
    @media (prefers-reduced-motion: reduce) {{
        .st-key-playback-shell [data-testid="stProgressBarTrack"] > div {{
            transition: none !important;
        }}
    }}
    </style>
    """)


def show_player_message(session: PlaybackSession) -> None:
    message = session.error or session.notice
    if message is None and session.restricted:
        message = "El dispositivo actual no permite control remoto."
    previous = st.session_state.get(PLAYER_TOAST_KEY)
    if message == previous:
        return
    st.session_state[PLAYER_TOAST_KEY] = message
    if message:
        st.toast(
            message,
            icon=":material/error:" if session.error else ":material/info:",
            duration=3,
        )


@st.fragment(run_every=PLAYER_REFRESH_SECONDS)
def render_player(
    navigation: Callable[[Callable[[], None]], None],
    user_key: str | None = None,
    token_store: SpotifyTokenStore | None = None,
    logout: Callable[[], None] | None = None,
) -> None:
    session = playback_session()
    session.poll()
    store_notice = st.session_state.pop("spotify_store_notice", None)
    if store_notice:
        st.warning(store_notice)
    st.html("""
    <style>
    [data-testid="stMain"]:has(.st-key-playback-shell) { overflow: hidden; }
    [data-testid="stMainBlockContainer"]:has(.st-key-playback-shell) {
        height: 100dvh; overflow: hidden;
    }
    .st-key-playback-shell [data-testid="stHorizontalBlock"] { flex-wrap: nowrap; gap: 0; }
    .st-key-playback-shell [data-testid="stColumn"] { min-width: 0; }
    .st-key-playback-shell [data-testid="stLayoutWrapper"]:has(> [class*="st-key-playback-card-"]),
    .st-key-playback-shell [class*="st-key-playback-card-"] { min-height: 0 !important; }
    .st-key-playback-grid { container-type: size; }
    @property --playback-command-size {
        syntax: "<length>"; inherits: true; initial-value: 0px;
    }
    .st-key-playback-grid {
        --playback-band-share: .2;
        --playback-band-background: rgba(0, 0, 0, .76);
    }
    .st-key-playback-grid > [data-testid="stLayoutWrapper"] {
        --playback-shortest-card-height: max(0px, calc(100cqh - 4px));
        --playback-command-max: clamp(48px, 18vmin, 86px);
        --playback-command-size: min(var(--playback-command-max),
            calc(var(--playback-shortest-card-height) * (1 - 2 * var(--playback-band-share))));
    }
    .st-key-playback-shell :is(.st-key-playback-card-previous, .st-key-playback-card-current, .st-key-playback-card-next) {
        container-type: size;
        --playback-band-size: calc(100cqh * var(--playback-band-share));
        --playback-band-button-width: min(var(--playback-band-size), 100cqw / 3);
    }
    .st-key-playback-shell [class*="st-key-playback-command-"] button {
        width: var(--playback-command-size); height: var(--playback-command-size);
        min-height: 0; min-width: 0; padding: 0;
    }
    .st-key-playback-shell [class*="st-key-playback-command-"] button p {
        font-size: min(38px, calc(var(--playback-command-size) * 0.48));
        line-height: 1;
        white-space: nowrap;
    }
    .st-key-playback-shell [data-testid="stElementContainer"]:has(> [data-testid="stHtml"] > .image-card-title) {
        position: static;
    }
    .st-key-playback-shell [class*="st-key-playback-card-"] .image-card-title {
        height: var(--playback-band-size); align-content: center;
        padding: 0 8px 0 calc(var(--playback-band-button-width) + 6px);
        font-size: min(16px, calc(var(--playback-band-size) * .5));
        line-height: 1;
        background: var(--playback-band-background);
    }
    .st-key-playback-shell [data-testid="stLayoutWrapper"]:has(> [class*="st-key-playback-card-"][class*="-corner"]) {
        width: var(--playback-band-button-width); height: var(--playback-band-size);
    }
    .st-key-playback-shell [class*="st-key-playback-card-"][class*="-corner"] {
        height: 100%; justify-content: center;
    }
    .st-key-playback-shell [data-testid="stLayoutWrapper"]:has(> [class*="st-key-playback-card-"][class*="-footer"]) {
        height: var(--playback-band-size); padding: 0; background: var(--playback-band-background);
    }
    .st-key-playback-shell [class*="st-key-playback-card-"][class*="-footer"] {
        height: 100%; justify-content: center; text-align: center;
    }
    .st-key-playback-shell [class*="st-key-playback-card-"][class*="-footer"] [data-testid="stHorizontalBlock"] {
        display: grid; grid-template-columns: var(--playback-band-button-width) minmax(0, 1fr) var(--playback-band-button-width);
        align-items: center;
    }
    .st-key-playback-shell [class*="st-key-playback-card-"][class*="-footer"] [data-testid="stColumn"] {
        width: auto;
    }
    .st-key-playback-shell :is([class*="st-key-playback-favorite-"] button,
        [class*="st-key-playback-artist-"] button, [class*="st-key-playback-album-"] button) {
        display: flex;
        width: var(--playback-band-button-width); height: var(--playback-band-size);
        min-height: 0; min-width: 0; padding: 0; border-radius: 8px;
    }
    .st-key-playback-shell [class*="st-key-playback-favorite-"] button p {
        font-size: calc(var(--playback-band-button-width) * .6); line-height: 1;
    }
    .st-key-playback-shell :is([class*="st-key-playback-artist-"], [class*="st-key-playback-album-"])
        button :is(span, p) {
        font-size: calc(var(--playback-band-button-width) * .45); line-height: 1;
    }
    .st-key-playback-shell :is([class*="st-key-playback-artist-"], [class*="st-key-playback-album-"])
        button p { display: flex; }
    .st-key-playback-shell .playback-card-meta {
        display: grid; grid-auto-rows: minmax(0, 1fr); height: var(--playback-band-size);
        padding: 0 6px; color: white;
        font-size: min(14px, calc(var(--playback-band-size) * .42));
        line-height: 1;
    }
    .st-key-playback-shell .playback-card-meta > * {
        align-content: center; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
    }
    .st-key-playback-shell [data-testid="stProgressBarTrack"] { background: #fed7aa; }
    .st-key-playback-shell [data-testid="stProgressBarTrack"] > div {
        background: #f97316 !important;
    }
    @media (orientation: portrait), (max-width: 600px) {
        .st-key-playback-grid > [data-testid="stLayoutWrapper"] {
            /* Size the controls against the shortest row, excluding the card borders. */
            --playback-shortest-card-height: max(0px, calc(25cqh - 4px));
        }
    }
    @media (max-height: 520px), (max-width: 360px) {
        .st-key-playback-grid > [data-testid="stLayoutWrapper"] {
            --playback-command-max: 48px;
        }
    }
    </style>
    """)

    def render_account() -> None:
        with st.popover("Cuenta", width="stretch"):
            st.write(session.name)
            st.caption(session.device_name or "Sin dispositivo activo")
            st.link_button("Abrir Spotify", "https://open.spotify.com")
            st.caption("Desconectar Spotify borra el acceso recordado; cerrar sesión de Google lo conserva.")

            def remove_spotify() -> None:
                try:
                    disconnect_spotify(user_key, token_store)
                except TokenStoreError as error:
                    st.error(str(error))
                else:
                    st.rerun()

            st.button("Desconectar Spotify", on_click=remove_spotify)
            if logout is not None:
                st.button("Cerrar sesión de Google", on_click=logout)
            if session.needs_auth and st.button("Volver a conectar"):
                try:
                    disconnect_spotify(user_key, token_store)
                except TokenStoreError as error:
                    st.error(str(error))
                else:
                    st.rerun()
            refresh_label = (
                "Ya abrí Spotify: comprobar"
                if session.waiting_for_device else "Actualizar reproducción"
            )
            st.button(
                refresh_label, key="playback-refresh",
                on_click=session.request_refresh,
                disabled=session.needs_auth or (
                    time.monotonic() < max(session.retry_at, session.next_manual_refresh)
                ),
            )

    def header() -> None:
        navigation(render_account)
        show_player_message(session)
        render_player_progress(session, time.monotonic())
        st.html(
            Path(__file__).with_name("assets") / "playback-text-fit.html",
            unsafe_allow_javascript=True,
        )

    render_layout(
        key="playback", horizontal=HORIZONTAL, vertical=VERTICAL, header=header,
        regions={
            "previous": lambda: render_track(session.previous, "previous", session),
            "current": lambda: render_track(session.current, "current", session),
            "next": lambda: render_track(session.following, "next", session),
        },
        style=STYLE,
    )

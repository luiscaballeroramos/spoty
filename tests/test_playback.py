import base64
import hashlib
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, call, patch
from urllib.parse import parse_qs, urlsplit

import requests
from streamlit.testing.v1 import AppTest

from playback_page import (
    PLAYER_TOAST_KEY, SESSION_KEY, PlaybackSession, _refresh_handler, disconnect_spotify, playback_session,
    render_player_progress, show_player_message, track_from,
)
from spotifyapi.oauth import OAuthHandoff
from spotifyapi.request_policy import AdmissionLimited, RequestPolicy
from spotifyapi.playback import (
    AuthorizationRequired, DeviceUnavailable, OAuthConfig, PlaybackClient, PlaybackSnapshot,
    RateLimited, SCOPES, SpotifyError, Token,
)
from spotifyapi.token_store import SpotifyCredentials, TokenStoreError


CONFIG = OAuthConfig("test-client", "http://127.0.0.1:8502/")
SONG = {
    "id": "testcurrent", "name": "Canción actual", "type": "track",
    "artists": [{"id": "artist1", "name": "Artista"}],
    "album": {"id": "album1", "name": "Álbum", "images": []},
}
STATE = {
    "is_playing": True, "item": SONG,
    "progress_ms": 72_000,
    "device": {"id": "device1", "name": "Dispositivo", "is_restricted": False, "is_active": True},
    "actions": {"disallows": {}},
}


def response(payload=None, status=200, headers=None):
    return Mock(status_code=status, content=b"json" if payload is not None else b"",
                json=lambda: payload, headers=headers or {})


def token_response(refresh="refresh-test", **kwargs):
    return response({
        "access_token": "access-test", "refresh_token": refresh, "expires_in": 3600,
        "token_type": "Bearer", "scope": " ".join(SCOPES), **kwargs,
    })


class AuthorizationTests(unittest.TestCase):
    def test_disconnect_keeps_session_when_persistent_deletion_is_unavailable(self):
        state = {SESSION_KEY: object(), "spotify_playback_user_key": "a" * 64}
        with patch("playback_page.st.session_state", state):
            with self.assertRaisesRegex(TokenStoreError, "almacén privado"):
                disconnect_spotify("a" * 64, None)
        self.assertIn(SESSION_KEY, state)

    def test_connection_can_remember_a_token_for_the_authenticated_user(self):
        app = AppTest.from_string("""
import streamlit as st
from unittest.mock import Mock
from playback_page import SESSION_KEY, render_connection
from tests.test_playback import CONFIG
if SESSION_KEY not in st.session_state:
    st.session_state.setdefault("spotify_oauth_attempt", ("state", "url"))
store = st.session_state.setdefault("token_store", Mock())
render_connection(CONFIG, "a" * 64, store)
""")
        with (
            patch("playback_page.oauth_handoff") as handoff,
            patch("playback_page.PlaybackClient.profile", return_value={"id": "spotify-user", "display_name": "User"}),
        ):
            handoff.return_value.take.return_value = Token("access", "refresh", 1000)
            app.run()
        self.assertFalse(app.exception)
        store = app.session_state["token_store"]
        store.save.assert_called_once()
        user_key, credentials = store.save.call_args.args
        self.assertEqual(user_key, "a" * 64)
        self.assertEqual(credentials.account_id, "spotify-user")
        self.assertEqual(credentials.refresh_token, "refresh")
        self.assertEqual(app.session_state["spotify_playback_user_key"], user_key)

    def test_profile_limit_keeps_authorized_client_for_manual_completion(self):
        app = AppTest.from_string("""
import streamlit as st
from playback_page import SESSION_KEY, render_connection
from tests.test_playback import CONFIG
if SESSION_KEY not in st.session_state:
    if "spotify_pending_profile" not in st.session_state:
        st.session_state.setdefault("spotify_oauth_attempt", ("state", "url"))
    render_connection(CONFIG)
""")
        token = Token("fake-access", "fake-refresh", 1000)
        with (
            patch("playback_page.oauth_handoff") as handoff,
            patch("playback_page.PlaybackClient") as factory,
            patch("playback_page.time", SimpleNamespace(monotonic=Mock(return_value=100))) as clock,
        ):
            handoff.return_value.take.return_value = token
            client = factory.return_value
            client.profile.side_effect = [AdmissionLimited("presupuesto", 45), {"id": "test-profile"}]
            app.run()
            app.run()
            self.assertFalse(app.exception)
            client.profile.assert_called_once()
            self.assertTrue(app.button[0].disabled)
            clock.monotonic.return_value = 145
            app.run()
            app.button[0].click().run()
            self.assertFalse(app.exception)
            self.assertEqual(app.session_state[SESSION_KEY].account_key, (CONFIG.client_id, "test-profile"))
            handoff.return_value.take.assert_called_once()
            factory.assert_called_once_with(CONFIG, token)

    def test_pkce_and_single_use_delivery_to_original_session_only(self):
        handoff = OAuthHandoff()
        state, url = handoff.begin("owner-a", CONFIG)
        params = parse_qs(urlsplit(url).query)
        with patch("spotifyapi.oauth.request", return_value=token_response()) as send:
            handoff.complete(state, "authorization-code")
        verifier = send.call_args.kwargs["data"]["code_verifier"]
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        self.assertEqual(params["code_challenge"], [challenge])
        self.assertIn("user-follow-modify", params["scope"][0].split())
        self.assertNotIn(verifier, url)
        with self.assertRaises(SpotifyError):
            handoff.take(state, "owner-b")
        token = handoff.take(state, "owner-a")
        self.assertEqual(token.access, "access-test")
        self.assertNotIn("access-test", repr(token))
        with self.assertRaises(SpotifyError):
            handoff.take(state, "owner-a")
        with self.assertRaises(SpotifyError):
            handoff.complete(state, "authorization-code")

    def test_missing_expired_and_denied_states_never_deliver_credentials(self):
        handoff = OAuthHandoff()
        with patch("spotifyapi.oauth.request") as send:
            with self.assertRaises(SpotifyError):
                handoff.complete("", "code")
            state, _ = handoff.begin("owner-a", CONFIG)
            with self.assertRaisesRegex(SpotifyError, "autorizado"):
                handoff.complete(state, None, denied=True)
            with self.assertRaisesRegex(SpotifyError, "autorizado"):
                handoff.take(state, "owner-a")
            state, _ = handoff.begin("owner-a", CONFIG)
            with patch("spotifyapi.oauth.time.monotonic", return_value=time.monotonic() + 601):
                with self.assertRaisesRegex(SpotifyError, "caducado"):
                    handoff.complete(state, "code")
            send.assert_not_called()

    def test_cancel_or_restart_invalidates_pending_authorization(self):
        handoff = OAuthHandoff()
        old, _ = handoff.begin("owner-a", CONFIG)
        new, _ = handoff.begin("owner-a", CONFIG)
        with self.assertRaises(SpotifyError):
            handoff.complete(old, "code")
        handoff.cancel(new, "owner-b")
        self.assertIsNone(handoff.take(new, "owner-a"))
        handoff.cancel(new, "owner-a")
        with self.assertRaises(SpotifyError):
            handoff.take(new, "owner-a")

    def test_refused_scopes_and_invalid_redirects_are_explicit(self):
        with self.assertRaises(AuthorizationRequired):
            Token.from_response(token_response(scope="user-read-private"))
        for url in ("http://example.test/", "http://localhost:8502/", "https://example.test/?state=1"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                OAuthConfig("client", url)


class RequestPolicyTests(unittest.TestCase):
    def test_sliding_budgets_and_failed_attempts(self):
        url = "https://api.spotify.com/v1/me/player"
        for count, step, window in ((15, 1, 30), (240, 2, 3600)):
            with self.subTest(count=count):
                clock = Mock(return_value=100)
                guard = RequestPolicy(clock=clock)
                transport = Mock(return_value=response(status=500))
                for index in range(count):
                    clock.return_value = 100 + index * step
                    guard.send(url, transport)
                clock.return_value = 100 + count * step
                with self.assertRaises(AdmissionLimited) as blocked:
                    guard.send(url, transport)
                self.assertEqual(blocked.exception.retry_after, window - count * step)
                self.assertEqual(transport.call_count, count)
                clock.return_value = 100 + window
                guard.send(url, transport)
                self.assertEqual(transport.call_count, count + 1)

    def test_in_flight_response_blocks_other_threads_and_registers_429_before_release(self):
        url = "https://api.spotify.com/v1/me/player"
        started, release = Event(), Event()
        guard = RequestPolicy()

        def limited_response():
            started.set()
            if not release.wait(5):
                raise AssertionError("Response was not released")
            return response(status=429, headers={"Retry-After": "45"})

        rejected = Mock()
        with ThreadPoolExecutor(max_workers=1) as pool:
            first = pool.submit(guard.send, url, limited_response)
            try:
                self.assertTrue(started.wait(1))
                with self.assertRaises(AdmissionLimited):
                    guard.send(url, rejected)
            finally:
                release.set()
            with self.assertRaises(RateLimited):
                first.result(timeout=2)
        with self.assertRaises(RateLimited):
            guard.send(url, rejected)
        rejected.assert_not_called()

    def test_start_spacing(self):
        clock = Mock(return_value=100)
        guard = RequestPolicy(clock=clock)
        url = "https://api.spotify.com/v1/me/player"
        transport = Mock(return_value=response(status=204))
        guard.send(url, transport)

        def advance(seconds):
            self.assertEqual(transport.call_count, 1)
            self.assertEqual(seconds, 1)
            clock.return_value += seconds

        with patch.object(guard._condition, "wait", side_effect=advance):
            guard.send(url, transport)
        self.assertEqual(transport.call_count, 2)


class PlaybackClientTests(unittest.TestCase):
    def setUp(self):
        cooldowns = patch("spotifyapi.request_policy.policy", RequestPolicy(min_interval=0))
        cooldowns.start()
        self.addCleanup(cooldowns.stop)

    def test_quota_cooldown_is_shared_across_clients_and_honors_retry_after(self):
        first = PlaybackClient(CONFIG, Token("a", "r", 1000))
        second = PlaybackClient(CONFIG, Token("b", "s", 1000))
        limited = response({"error": {"reason": "QUOTA_EXCEEDED"}}, status=429, headers={"Retry-After": "45"})
        with (
            patch("spotifyapi.playback.time.monotonic", return_value=100) as clock,
            patch("spotifyapi.playback.requests.request", side_effect=[limited, response(STATE)]) as send,
        ):
            with self.assertRaises(RateLimited) as error:
                first.playback()
            self.assertTrue(error.exception.quota_exceeded)
            clock.return_value = 110
            with self.assertRaises(RateLimited) as blocked:
                second.playback()
            self.assertEqual(blocked.exception.retry_after, 35)
            self.assertEqual(send.call_count, 1)
            clock.return_value = 145
            self.assertEqual(second.playback(), STATE)
            self.assertEqual(send.call_count, 2)

    def test_lost_playback_targets_original_device_and_restores_context_or_queue(self):
        client = PlaybackClient(CONFIG, Token("a", "r", time.monotonic() + 3600))
        for context in (None, "spotify:playlist:original"):
            with self.subTest(context=context):
                snapshot = PlaybackSnapshot(
                    "original-device", "spotify:track:original", 72_000,
                    context, ("spotify:track:next",),
                )
                with patch("spotifyapi.playback.requests.request", side_effect=[
                    response(status=204), response(status=404), response(status=204),
                    response({"devices": [{"id": "original-device", "is_active": True}]}),
                    response(status=204),
                ]) as send:
                    client.resume(snapshot)
                self.assertEqual(send.call_args_list[2].args,
                                 ("PUT", "https://api.spotify.com/v1/me/player"))
                self.assertEqual(send.call_args_list[2].kwargs["json"],
                                 {"device_ids": ["original-device"], "play": False})
                self.assertEqual(send.call_args_list[4].kwargs["params"],
                                 {"device_id": "original-device"})
                payload = {"position_ms": 72_000}
                if context:
                    payload.update(context_uri=context, offset={"uri": snapshot.uri})
                else:
                    payload["uris"] = ["spotify:track:original", "spotify:track:next"]
                self.assertEqual(send.call_args_list[4].kwargs["json"], payload)

    def test_activation_waits_for_original_device_and_never_uses_another(self):
        client = PlaybackClient(CONFIG, Token("a", "r", time.monotonic() + 3600))
        snapshot = PlaybackSnapshot("original", "spotify:track:original", 72_000, None, ())
        other = {"id": "other", "is_active": True}
        with patch("spotifyapi.playback.requests.request", side_effect=[
            response(status=204), response(status=404), response(status=204),
            response({"devices": [other, {"id": "original", "is_active": False}]}),
            response({"devices": [other, {"id": "original", "is_active": True}]}),
            response(status=204),
        ]) as send, patch("spotifyapi.playback.time.sleep") as sleep:
            client.resume(snapshot)
        sleep.assert_called_once_with(1)
        self.assertEqual(send.call_args.kwargs["params"], {"device_id": "original"})

        with patch("spotifyapi.playback.requests.request", side_effect=[
            response(status=204), response(status=404), response(status=204),
            *[response({"devices": [other]}) for _ in range(3)],
        ]) as send, patch("spotifyapi.playback.time.sleep"):
            with self.assertRaisesRegex(SpotifyError, "no confirmó"):
                client.resume(snapshot)
        self.assertEqual(send.call_count, 6)
        self.assertTrue(all(
            call.kwargs.get("params", {}).get("device_id", "original") == "original"
            for call in send.call_args_list
        ))

    def test_device_unavailable_falls_back_to_transfer_that_starts_original_device(self):
        client = PlaybackClient(CONFIG, Token("a", "r", time.monotonic() + 3600))
        snapshot = PlaybackSnapshot("original", "spotify:track:original", 72_000, None, ())
        with patch("spotifyapi.playback.requests.request", side_effect=[
            response(status=204), response(status=404), response(status=404),
            response(status=204), response({"devices": [{"id": "original", "is_active": True}]}),
            response(status=204),
        ]) as send:
            client.resume(snapshot)
        transfers = [
            call for call in send.call_args_list
            if call.args[0] == "PUT" and call.args[1] == "https://api.spotify.com/v1/me/player"
        ]
        self.assertEqual(len(transfers), 2)
        self.assertEqual(transfers[0].kwargs["json"], {"device_ids": ["original"], "play": False})
        self.assertEqual(transfers[1].kwargs["json"], {"device_ids": ["original"], "play": True})

    def test_failed_playing_transfer_does_not_target_a_different_device(self):
        client = PlaybackClient(CONFIG, Token("a", "r", time.monotonic() + 3600))
        snapshot = PlaybackSnapshot("original", "spotify:track:original", 72_000, None, ())
        with patch("spotifyapi.playback.requests.request", side_effect=[
            response(status=204), response(status=404), response(status=404), response(status=404),
        ]) as send:
            with self.assertRaises(DeviceUnavailable):
                client.resume(snapshot)
        self.assertEqual(send.call_count, 4)
        self.assertEqual(send.call_args.kwargs["json"], {"device_ids": ["original"], "play": True})

    def test_gateway_error_checks_state_before_retrying_or_resuming_the_original_device(self):
        client = PlaybackClient(CONFIG, Token("a", "r", time.monotonic() + 3600))
        snapshot = PlaybackSnapshot("device1", "spotify:track:testcurrent", 72_000, None, ())
        with patch("spotifyapi.playback.requests.request", side_effect=[
            response(STATE), response(status=502), response(STATE),
        ]) as send:
            client.resume(snapshot)
        self.assertEqual(send.call_count, 3)

        paused = {**STATE, "is_playing": False}
        with patch("spotifyapi.playback.requests.request", side_effect=[
            response(paused), response(status=502), response(paused), response(status=204),
        ]) as send:
            client.resume(snapshot)
        self.assertEqual(send.call_count, 4)
        self.assertEqual(send.call_args.args,
                         ("PUT", "https://api.spotify.com/v1/me/player/play"))
        self.assertNotIn("json", send.call_args.kwargs)

    def test_gateway_error_with_no_state_reactivates_only_original_device(self):
        client = PlaybackClient(CONFIG, Token("a", "r", time.monotonic() + 3600))
        snapshot = PlaybackSnapshot("original", "spotify:track:original", 72_000, None, ())
        with patch("spotifyapi.playback.requests.request", side_effect=[
            response(status=204), response(status=502), response(status=204),
            response(status=204), response({"devices": [{"id": "original", "is_active": True}]}),
            response(status=204),
        ]) as send:
            client.resume(snapshot)
        transfers = [
            call for call in send.call_args_list
            if call.args[0] == "PUT" and call.args[1] == "https://api.spotify.com/v1/me/player"
        ]
        self.assertEqual(len(transfers), 1)
        self.assertEqual(transfers[0].kwargs["json"], {"device_ids": ["original"], "play": False})

    def test_gateway_error_does_not_override_another_currently_playing_device(self):
        client = PlaybackClient(CONFIG, Token("a", "r", time.monotonic() + 3600))
        snapshot = PlaybackSnapshot("original", "spotify:track:original", 72_000, None, ())
        other = {**STATE, "device": {**STATE["device"], "id": "other"}}
        with patch("spotifyapi.playback.requests.request", side_effect=[
            response({**STATE, "is_playing": False}), response(status=502), response(other),
        ]) as send:
            with self.assertRaises(SpotifyError):
                client.resume(snapshot)
        self.assertEqual(send.call_count, 3)

    def test_resume_with_intact_state_does_not_transfer_or_replace_the_queue(self):
        client = PlaybackClient(CONFIG, Token("a", "r", time.monotonic() + 3600))
        snapshot = PlaybackSnapshot("device1", "spotify:track:testcurrent", 72_000, None, ())
        with patch("spotifyapi.playback.requests.request", side_effect=[
            response({**STATE, "is_playing": False}), response(status=204),
        ]) as send:
            client.resume(snapshot)
        self.assertEqual(send.call_count, 2)
        self.assertEqual(send.call_args.args,
                         ("PUT", "https://api.spotify.com/v1/me/player/play"))
        self.assertNotIn("json", send.call_args.kwargs)

    def test_failed_activation_never_starts_playback_on_another_device(self):
        client = PlaybackClient(CONFIG, Token("a", "r", time.monotonic() + 3600))
        snapshot = PlaybackSnapshot("original", "spotify:track:original", 72_000, None, ())
        for status in (404, 429):
            with self.subTest(status=status), patch(
                "spotifyapi.playback.requests.request", side_effect=[
                    response(STATE), response(status=status),
                    *([response(status=404), response(status=404)] if status == 404 else []),
                ],
            ) as send:
                with self.assertRaises(SpotifyError):
                    client.resume(snapshot)
                self.assertEqual(send.call_count, 4 if status == 404 else 2)
                if status == 404:
                    self.assertEqual(send.call_args.kwargs["json"],
                                     {"device_ids": ["original"], "play": True})

    def test_successful_commands_do_not_parse_acknowledgements_as_json(self):
        client = PlaybackClient(CONFIG, Token("a", "r", time.monotonic() + 3600))
        acknowledgement = Mock(status_code=200, content=b"OK", headers={})
        acknowledgement.json.side_effect = ValueError("Not JSON")
        with patch("spotifyapi.playback.requests.request", return_value=acknowledgement):
            for action in ("play", "pause", "previous", "next"):
                client.control(action, "speaker")
            client.set_saved(("spotify:track:example",), True)
            client.set_saved(("spotify:track:example",), False)
            acknowledgement.json.assert_not_called()
            with self.assertRaisesRegex(SpotifyError, "respuesta no válida"):
                client.playback()

    def test_refresh_is_local_to_each_account_and_keeps_unrotated_refresh_token(self):
        first = PlaybackClient(CONFIG, Token("a", "refresh-a", 0))
        second = PlaybackClient(CONFIG, Token("b", "refresh-b", time.monotonic() + 3600))
        with patch("spotifyapi.playback.requests.request", side_effect=[
            token_response(refresh=None), response(STATE), response(STATE),
        ]) as send:
            first.playback()
            second.playback()
        self.assertEqual(first.token.refresh, "refresh-a")
        self.assertEqual(send.call_args_list[1].kwargs["headers"]["Authorization"], "Bearer access-test")
        self.assertEqual(send.call_args_list[2].kwargs["headers"]["Authorization"], "Bearer b")

    def test_rotated_refresh_token_is_forwarded_to_persistence_handler(self):
        client = PlaybackClient(CONFIG, Token("a", "refresh-old", 0))
        persisted = []
        client.set_refresh_handler(lambda token: persisted.append(token.refresh))
        with patch("spotifyapi.playback.requests.request", side_effect=[
            token_response(refresh="refresh-new"), response(STATE),
        ]):
            client.playback()
        self.assertEqual(client.token.refresh, "refresh-new")
        self.assertEqual(persisted, ["refresh-new"])

    def test_refresh_handler_persists_rotated_token_and_scopes(self):
        store = Mock()
        credentials = SpotifyCredentials("spotify-id", "User", "old-refresh", False)
        handler = _refresh_handler(store, "a" * 64, credentials)

        handler(Token("access", "new-refresh", 1000, True))

        store.save.assert_called_once()
        user_key, saved = store.save.call_args.args
        self.assertEqual(user_key, "a" * 64)
        self.assertEqual(saved.refresh_token, "new-refresh")
        self.assertTrue(saved.can_follow_artists)

    def test_refresh_handler_surfaces_storage_failures(self):
        store = Mock()
        store.save.side_effect = TokenStoreError("database down")
        handler = _refresh_handler(
            store, "a" * 64, SpotifyCredentials("spotify-id", "User", "refresh", False),
        )
        with self.assertRaisesRegex(SpotifyError, "no se pudo guardar"):
            handler(Token("access", "rotated", 1000, False))

    def test_commands_not_retried_and_http_errors_are_explained(self):
        client = PlaybackClient(CONFIG, Token("a", "r", time.monotonic() + 3600))
        for status in (401, 403, 404, 429, 500):
            with self.subTest(status=status), patch("spotifyapi.request_policy.policy", RequestPolicy(min_interval=0)), patch(
                "spotifyapi.playback.requests.request",
                return_value=response(status=status, headers={"Retry-After": "45"}),
            ) as send:
                with self.assertRaises(SpotifyError) as error:
                    client.control("next", "speaker")
                self.assertEqual(send.call_count, 1)
                self.assertEqual(send.call_args.kwargs["params"], {"device_id": "speaker"})
                if status == 429:
                    self.assertEqual(error.exception.retry_after, 45)
                    self.assertIsInstance(error.exception, RateLimited)
        with patch("spotifyapi.playback.requests.request", side_effect=requests.Timeout):
            with self.assertRaisesRegex(SpotifyError, "contactar"):
                client.playback()

    def test_empty_player_and_saved_items(self):
        client = PlaybackClient(CONFIG, Token("a", "r", time.monotonic() + 3600))
        with patch("spotifyapi.playback.requests.request", side_effect=[
            response(status=204), response({"devices": [{"id": "device1"}]}),
            response([True, False]), response(status=200),
        ]) as send:
            self.assertIsNone(client.playback())
            self.assertEqual(client.devices(), [{"id": "device1"}])
            self.assertEqual(client.saved(["spotify:track:a", "spotify:track:b"]),
                             {"spotify:track:a": True, "spotify:track:b": False})
            client.set_saved(("spotify:track:b",), True)
        self.assertEqual(send.call_args.args[:2], ("PUT", "https://api.spotify.com/v1/me/library"))
        with patch("spotifyapi.playback.requests.request", return_value=response([True])):
            with self.assertRaises(SpotifyError):
                client.saved(["spotify:track:a", "spotify:track:b"])
        with patch("spotifyapi.playback.requests.request", return_value=response({"devices": "bad"})):
            with self.assertRaisesRegex(SpotifyError, "lista de dispositivos"):
                client.devices()

    def test_saving_artist_requires_its_own_scope_but_saving_album_does_not(self):
        basic_scopes = " ".join(SCOPES - {"user-follow-modify"})
        client = PlaybackClient(CONFIG, Token.from_response(token_response(scope=basic_scopes)))
        with patch("spotifyapi.playback.requests.request", return_value=response(status=204)) as send:
            with self.assertRaisesRegex(AuthorizationRequired, "Volver a conectar"):
                client.set_saved(("spotify:artist:artist1",), True)
            send.assert_not_called()
            client.set_saved(("spotify:album:album1",), True)
            authorized = Token.from_response(token_response())
            client.token = Token.from_response(token_response(scope=None), authorized)
            client.set_saved(("spotify:artist:artist1", "spotify:artist:artist2"), True)
        self.assertEqual(
            [(entry.args, entry.kwargs["params"]) for entry in send.call_args_list],
            [
                (("PUT", "https://api.spotify.com/v1/me/library"), {"uris": "spotify:album:album1"}),
                (("PUT", "https://api.spotify.com/v1/me/library"),
                 {"uris": "spotify:artist:artist1,spotify:artist:artist2"}),
            ],
        )


class PlaybackSessionTests(unittest.TestCase):
    def test_refresh_burst_and_blocked_confirmation_do_not_resend_command(self):
        session = self.make_session()
        with patch("playback_page.time.monotonic", return_value=100) as clock:
            session.poll()
            session.client.reset_mock()
            for _ in range(10):
                session.request_refresh()
                session.poll()
            session.client.playback.assert_called_once()

            session.control("next")
            session.client.playback.side_effect = AdmissionLimited("presupuesto", 45)
            session.poll()
            self.assertIn("confirmación pendiente", session.error)
            self.assertFalse(session.can_control("next"))
            clock.return_value = 145
            session.client.playback.side_effect = None
            session.poll()
            self.assertIsNone(session.error)
            session.client.control.assert_called_once_with("next", "device1")

    def test_progress_updates_locally_until_the_expected_end_of_the_track(self):
        session = self.make_session()
        session.client.playback.return_value = {
            **STATE, "item": {**SONG, "duration_ms": 192_000},
        }
        with patch("playback_page.time.monotonic", return_value=0) as clock:
            session.poll()
            self.assertEqual(session.estimated_progress(2), 74_000)
            self.assertEqual(session.estimated_progress(122), 192_000)
            session.client.reset_mock()
            for second in range(2, 122, 2):
                clock.return_value = second
                session.poll()
            self.assertEqual(session.client.mock_calls, [])
            clock.return_value = 122
            session.poll()
        self.assertEqual(session.client.mock_calls, [call.playback()])

    def test_visual_progress_keeps_fractional_updates_without_text_or_client_calls(self):
        session = self.make_session()
        session.client.playback.return_value = {
            **STATE, "item": {**SONG, "duration_ms": 200_000},
        }
        with patch("playback_page.time.monotonic", return_value=0):
            session.poll()
        session.client.reset_mock()
        with patch("playback_page.st.session_state", {}), \
                patch("playback_page.st.progress") as progress, \
                patch("playback_page.st.html") as html:
            render_player_progress(session, 0.1)
            self.assertIn("transform 0s linear", html.call_args.args[0])
            render_player_progress(session, 0.2)
            progress.assert_called_with(0.361)
            self.assertIn("translateX(-63.900000%)", html.call_args.args[0])
            self.assertIn("transform 2s linear", html.call_args.args[0])
            render_player_progress(session, 500)
            progress.assert_called_with(1.0)
        self.assertEqual(session.client.mock_calls, [])

    def test_visual_progress_snaps_on_pause_seek_and_track_change(self):
        session = self.make_session()
        session.current = track_from(SONG)
        session.playing = True
        session.progress_ms = 72_000
        session.duration_ms = 200_000
        session.last_updated = 0
        with patch("playback_page.st.session_state", {}), \
                patch("playback_page.st.progress"), \
                patch("playback_page.st.html") as html:
            render_player_progress(session, 0)
            session.playing = False
            render_player_progress(session, 2)
            self.assertIn("transform 0s linear", html.call_args.args[0])
            session.playing = True
            session.progress_ms = 10_000
            render_player_progress(session, 2)
            self.assertIn("transform 0s linear", html.call_args.args[0])
            session.current = track_from({**SONG, "id": "another"})
            render_player_progress(session, 4)
            self.assertIn("transform 0s linear", html.call_args.args[0])
        self.assertEqual(session.client.mock_calls, [])

    def test_tabs_share_nearby_reads_only_for_the_same_account(self):
        sessions = [self.make_session() for _ in range(3)]
        for session, account in zip(sessions, ("one", "one", "two")):
            session.account_key = ("test-tab-client", account)
        with patch("playback_page.time.monotonic", return_value=0) as clock:
            sessions[0].poll()
            clock.return_value = 2
            for session in sessions[1:]:
                session.poll()
            sessions[0].client.playback.assert_called_once()
            self.assertEqual(sessions[1].client.mock_calls, [])
            self.assertEqual(sessions[1].last_updated, 0)
            sessions[2].client.playback.assert_called_once()
            sessions[2].client.adjacent.assert_called_once()
            sessions[2].client.saved.assert_called_once()
            sessions[1].request_refresh()
            sessions[1].poll()
        sessions[1].client.playback.assert_called_once()
        sessions[1].client.queue.assert_called_once()
        sessions[1].client.saved.assert_called_once()

    def test_known_track_transition_reuses_queue_and_batched_favorites(self):
        session = self.make_session()
        following = {**SONG, "id": "following"}
        after = {**SONG, "id": "after"}
        session.client.adjacent.return_value = ([], [following, after])
        session.client.saved.side_effect = lambda uris: dict.fromkeys(uris, False)
        with patch("playback_page.time.monotonic", return_value=0) as clock:
            session.poll()
            session.client.saved.assert_called_once_with([
                f"spotify:track:{SONG['id']}", "spotify:track:following", "spotify:track:after",
            ])
            session.client.reset_mock()
            clock.return_value = 180
            session.client.playback.return_value = {**STATE, "item": following}
            session.poll()
        self.assertEqual(session.following.id, "after")
        self.assertEqual(session.client.mock_calls, [call.playback()])

    def test_prefetch_does_not_exceed_spotify_saved_batch_limit(self):
        session = self.make_session()
        queue = [{**SONG, "id": f"queued{index}"} for index in range(45)]
        session.client.adjacent.return_value = ([], queue)
        session.client.saved.side_effect = lambda uris: dict.fromkeys(uris, False)
        session.poll()
        session.client.saved.assert_called_once_with([
            f"spotify:track:{SONG['id']}", *(f"spotify:track:queued{index}" for index in range(39)),
        ])

    def test_track_changes_use_local_history_and_batch_only_uncached_favorites(self):
        session = self.make_session()
        following = {**SONG, "id": "following"}
        new_next = {**SONG, "id": "newnext"}
        session.client.saved.side_effect = lambda uris: dict.fromkeys(uris, False)
        with patch("playback_page.time.monotonic", return_value=0) as clock:
            session.poll()
            clock.return_value = 120
            session.client.playback.return_value = {**STATE, "item": following}
            session.client.queue.return_value = [new_next]
            session.poll()
        self.assertEqual(session.previous.id, SONG["id"])
        self.assertEqual(session.following.id, new_next["id"])
        session.client.adjacent.assert_called_once()
        session.client.saved.assert_called_with(["spotify:track:newnext"])

    def test_idle_and_paused_wait_for_manual_refresh(self):
        for state in (None, {**STATE, "is_playing": False}):
            with self.subTest(state=state):
                session = self.make_session()
                session.client.playback.return_value = state
                with patch("playback_page.time.monotonic", return_value=0) as clock:
                    session.poll()
                    session.client.reset_mock()
                    clock.return_value = 600
                    session.poll()
                    self.assertEqual(session.client.mock_calls, [])
                    session.request_refresh()
                    session.poll()
                    session.client.playback.assert_called_once()

    def test_resume_rechecks_promptly_if_first_confirmation_is_still_paused(self):
        session = self.make_session()
        session.client.playback.return_value = {**STATE, "is_playing": False}
        with patch("playback_page.time.monotonic", return_value=0) as clock:
            session.poll()
            session.client.reset_mock()
            session.control("play")
            session.poll()
            self.assertFalse(session.playing)
            session.client.playback.return_value = STATE
            clock.return_value = 2
            session.poll()
            self.assertTrue(session.playing)
            clock.return_value = 4
            session.poll()
        self.assertEqual(session.client.mock_calls, [
            call.control("play", "device1"), call.playback(), call.playback(),
        ])

    def test_skip_not_yet_reflected_only_triggers_one_extra_confirmation(self):
        session = self.make_session()
        with patch("playback_page.time.monotonic", return_value=0) as clock:
            session.poll()
            session.client.reset_mock()
            session.control("next")
            session.poll()
            for second in range(2, 30, 2):
                clock.return_value = second
                session.poll()
        self.assertEqual(session.client.mock_calls, [
            call.control("next", "device1"), call.playback(), call.playback(),
        ])

    def test_quota_waits_for_manual_refresh_and_rate_limit_only_retries_once(self):
        for quota, attempts in ((True, 1), (False, 2)):
            with self.subTest(quota=quota):
                session = self.make_session()
                session.client.playback.side_effect = RateLimited(45, quota_exceeded=quota)
                with patch("playback_page.time.monotonic", return_value=0) as clock:
                    session.poll()
                    clock.return_value = 10
                    session.request_refresh()
                    session.poll()
                    session.client.playback.assert_called_once()
                    for second in (45, 90, 180):
                        clock.return_value = second
                        session.poll()
                    self.assertEqual(session.client.playback.call_count, attempts)
                    session.client.playback.side_effect = None
                    session.request_refresh()
                    session.poll()
                    self.assertIsNone(session.error)
                    self.assertEqual(session.client.playback.call_count, attempts + 1)

    def test_details_rate_limit_preserves_player_state_and_waits_to_retry(self):
        session = self.make_session()
        session.client.saved.side_effect = RateLimited(45, quota_exceeded=False)
        with patch("playback_page.time.monotonic", return_value=0) as clock:
            session.poll()
            self.assertEqual(session.current.id, SONG["id"])
            self.assertTrue(session.playing)
            self.assertIn("limita", session.error)
            session.client.reset_mock()
            clock.return_value = 44
            session.poll()
            self.assertEqual(session.client.mock_calls, [])
            clock.return_value = 45
            session.client.saved.side_effect = None
            session.poll()
        self.assertIsNone(session.error)
        session.client.playback.assert_called_once()
        session.client.adjacent.assert_not_called()
        session.client.saved.assert_called_once()

    def test_reload_preserves_each_accounts_credentials_and_paused_snapshot(self):
        sessions = []
        for owner in ("one", "two"):
            stale_type = type(
                "PlaybackClient", (PlaybackClient,), {"__module__": PlaybackClient.__module__},
            )
            client = stale_type(CONFIG, Token(owner, owner, time.monotonic() + 3600))
            snapshot = PlaybackSnapshot(owner, "spotify:track:original", 72_000, None, ())
            original = PlaybackSession(client, owner, paused_snapshot=snapshot, pause_requested=True)
            legacy = SimpleNamespace(**vars(original))
            with patch("playback_page.st.session_state", {SESSION_KEY: legacy}):
                restored = playback_session()
                self.assertIsInstance(restored, PlaybackSession)
                self.assertIsNot(restored.client, client)
                self.assertIs(restored.client.token, client.token)
                self.assertIs(restored.paused_snapshot, snapshot)
                self.assertTrue(restored.pause_requested)
                self.assertIs(playback_session(), restored)
                sessions.append(restored)
        self.assertIsNot(sessions[0].client.token, sessions[1].client.token)

    def test_acknowledged_pause_without_player_state_keeps_only_resume_available(self):
        session = self.make_session()
        session.client.devices.return_value = [{"id": "device1", "is_active": False}]
        session.client.playback.return_value = {
            **STATE, "actions": {"disallows": {"resuming": True}},
        }
        session.poll()
        session.control("pause")
        session.client.playback.return_value = None
        session.poll()
        self.assertEqual(session.current.id, "testcurrent")
        self.assertEqual(session.device_id, "device1")
        self.assertFalse(session.playing)
        self.assertTrue(session.can_control("play"))
        self.assertFalse(session.can_control("pause"))
        self.assertFalse(session.can_control("next"))
        self.assertIn("Se detectó", session.notice)
        session.control("play")
        session.client.resume.assert_called_once_with(PlaybackSnapshot(
            "device1", "spotify:track:testcurrent", 72_000, None, ("spotify:track:following",),
        ))
        session.poll()
        self.assertIsNotNone(session.current)
        self.assertTrue(session.pause_requested)
        session.client.playback.return_value = STATE
        session.next_poll = 0
        session.poll()
        self.assertTrue(session.playing)
        self.assertFalse(session.resume_only)
        self.assertFalse(session.pause_requested)
        self.assertIsNone(session.paused_snapshot)
        self.assertIsNone(session.notice)

    def test_missing_paused_device_shows_guidance_and_waits_for_same_id(self):
        session = self.make_session()
        session.poll()
        session.control("pause")
        session.client.playback.return_value = None
        session.client.devices.return_value = [{"id": "another-device"}]
        session.next_poll = 0
        session.poll()
        self.assertTrue(session.waiting_for_device)
        self.assertFalse(session.can_control("play"))
        self.assertIn("Abre Spotify", session.notice)
        session.client.resume.assert_not_called()

        session.client.reset_mock()
        with patch("playback_page.time.monotonic", return_value=time.monotonic() + 600):
            for _ in range(10):
                session.poll()
        self.assertEqual(session.client.mock_calls, [])

        session.request_refresh()
        session.poll()
        self.assertTrue(session.waiting_for_device)
        session.client.playback.assert_called_once()
        session.client.devices.assert_called_once()
        session.client.resume.assert_not_called()

        session.client.devices.return_value = [{"id": "device1", "is_active": False}]
        with patch("playback_page.time.monotonic", return_value=session.next_manual_refresh):
            session.request_refresh()
            session.poll()
        self.assertFalse(session.waiting_for_device)
        self.assertTrue(session.can_control("play"))
        self.assertIn("Pulsa Reanudar aquí", session.notice)
        self.assertEqual(session.device_id, "device1")
        session.client.resume.assert_not_called()

    def test_manual_check_detects_playing_without_sending_a_command(self):
        session = self.make_session()
        session.poll()
        session.control("pause")
        session.client.playback.return_value = None
        session.client.devices.return_value = []
        session.next_poll = 0
        session.poll()
        self.assertTrue(session.waiting_for_device)

        session.client.playback.return_value = STATE
        session.request_refresh()
        session.poll()
        self.assertFalse(session.waiting_for_device)
        self.assertTrue(session.playing)
        self.assertIsNone(session.paused_snapshot)
        session.client.resume.assert_not_called()

    def test_waiting_page_only_queries_spotify_after_manual_check(self):
        app = AppTest.from_string("""
from unittest.mock import Mock
import streamlit as st
from playback_page import PlaybackSession, SESSION_KEY, render_player
from tests.test_playback import STATE
if SESSION_KEY not in st.session_state:
    client = Mock()
    client.playback.return_value = STATE
    client.adjacent.return_value = ([], [])
    client.queue.return_value = []
    client.saved.return_value = {"spotify:track:testcurrent": False}
    client.devices.return_value = []
    session = PlaybackSession(client, "Cuenta")
    session.poll()
    session.control("pause")
    client.playback.return_value = None
    session.poll()
    st.session_state[SESSION_KEY] = session
render_player(lambda account: account())
""").run(timeout=15)
        self.assertFalse(app.exception)
        client = app.session_state[SESSION_KEY].client
        client.reset_mock()
        app.run()
        self.assertEqual(client.mock_calls, [])
        self.assertTrue(app.button(key="playback-command-current").disabled)

        self.assertEqual(app.button(key="playback-refresh").label, "Ya abrí Spotify: comprobar")
        app.button(key="playback-refresh").click().run()
        self.assertFalse(app.exception)
        client.playback.assert_called_once()
        client.devices.assert_called_once()
        client.control.assert_not_called()
        client.resume.assert_not_called()
        app.run()
        client.playback.assert_called_once()
        client.devices.assert_called_once()

        client.playback.return_value = STATE
        deadline = app.session_state[SESSION_KEY].next_manual_refresh
        with patch("playback_page.time", SimpleNamespace(monotonic=lambda: deadline)):
            app.run()
            app.button(key="playback-refresh").click().run()
        self.assertFalse(app.exception)
        self.assertFalse(app.button(key="playback-command-current").disabled)
        self.assertNotIn("playback-check-device", [button.key for button in app.button])
        client.control.assert_not_called()
        client.resume.assert_not_called()

    def test_unavailable_resume_enters_guided_wait_instead_of_showing_api_error(self):
        session = self.make_session()
        session.poll()
        session.control("pause")
        session.client.resume.side_effect = DeviceUnavailable("No hay dispositivo")
        session.control("play")
        self.assertTrue(session.waiting_for_device)
        self.assertIsNone(session.error)
        self.assertIn("Abre Spotify en ese dispositivo", session.notice)
        self.assertFalse(session.can_control("play"))

    def test_rejected_pause_does_not_create_a_resume_target(self):
        session = self.make_session()
        session.poll()
        session.client.control.side_effect = SpotifyError("Comando rechazado")
        session.control("pause")
        self.assertFalse(session.pause_requested)
        self.assertIsNone(session.paused_snapshot)
        session.client.playback.return_value = None
        with patch("playback_page.time.monotonic", return_value=session.retry_at):
            session.request_refresh()
            session.poll()
        self.assertFalse(session.can_control("play"))
        self.assertIsNone(session.current)

    def test_resume_rejection_replaces_the_resume_notice_with_an_error(self):
        session = self.make_session()
        session.poll()
        session.control("pause")
        session.client.playback.return_value = None
        session.poll()
        session.client.resume.side_effect = SpotifyError("Dispositivo inactivo")
        session.control("play")
        self.assertEqual(session.error, "Dispositivo inactivo")
        self.assertIsNone(session.notice)
        self.assertFalse(session.can_control("play"))
        session.next_poll = 0
        session.poll()
        self.assertEqual(session.error, "Dispositivo inactivo")
        self.assertIsNone(session.notice)

    def test_control_that_becomes_unavailable_reports_instead_of_raising(self):
        session = self.make_session()
        session.poll()
        session.restricted = True
        session.control("pause")
        session.client.control.assert_not_called()
        self.assertIn("no está disponible", session.error)

    def make_session(self):
        client = Mock()
        client.playback.return_value = STATE
        client.adjacent.return_value = (
            [{"track": {**SONG, "id": "prior"}}], [{**SONG, "id": "following"}],
        )
        client.saved.return_value = {"spotify:track:testcurrent": False}
        client.queue.return_value = [{**SONG, "id": "following"}]
        client.devices.return_value = [{"id": "device1", "is_active": True}]
        return PlaybackSession(client, "Cuenta")

    def test_poll_caches_and_commands_are_routed_to_active_device(self):
        session = self.make_session()
        session.poll()
        session.poll()
        session.client.playback.assert_called_once()
        self.assertEqual(session.previous.id, "prior")
        self.assertEqual(session.following.id, "following")
        session.control("pause")
        session.client.control.assert_called_once_with("pause", "device1")
        self.assertEqual(session.next_poll, 0)
        session.toggle_saved(session.current)
        session.client.set_saved.assert_called_once_with(("spotify:track:testcurrent",), True)

    def test_pause_with_playlist_context_does_not_read_queue_to_save_resume_target(self):
        session = self.make_session()
        context = "spotify:playlist:original"
        session.client.playback.return_value = {**STATE, "context": {"uri": context}}
        session.poll()
        session.client.reset_mock()
        session.control("pause")
        self.assertEqual(session.client.mock_calls, [call.playback(), call.control("pause", "device1")])
        self.assertEqual(session.paused_snapshot.context_uri, context)

    def test_limits_and_restrictions_disable_commands_without_false_success(self):
        session = self.make_session()
        session.poll()
        session.client.control.side_effect = SpotifyError("Espera", retry_after=45)
        session.control("next")
        self.assertGreater(session.next_poll, time.monotonic() + 40)
        self.assertFalse(session.can_control("next"))
        session.poll()
        session.client.playback.assert_called_once()
        self.assertEqual(session.error, "Espera")
        session.error = None
        session.disallowed = {"pausing": True}
        self.assertFalse(session.can_control("pause"))
        self.assertTrue(session.can_control("next"))

    def test_failed_album_save_does_not_mark_it_as_saved(self):
        session = self.make_session()
        uri = "spotify:album:album1"
        session.client.set_saved.side_effect = AdmissionLimited("presupuesto", 45)
        session.save_library_items((uri,), "Álbum guardado")
        self.assertNotIn(uri, session.saved)
        self.assertIn("presupuesto", session.error)
        self.assertIsNone(session.notice)
        session.client.set_saved.assert_called_once_with((uri,), True)

    def test_following_many_artists_keeps_confirmed_batch_when_a_later_batch_fails(self):
        session = self.make_session()
        uris = tuple(f"spotify:artist:id{index}" for index in range(81))
        session.client.set_saved.side_effect = [None, AdmissionLimited("presupuesto", 45)]
        session.save_library_items(uris, "Artistas seguidos")
        self.assertEqual(session.client.mock_calls, [
            call.set_saved(uris[:40], True), call.set_saved(uris[40:80], True),
        ])
        self.assertEqual(session.saved, dict.fromkeys(uris[:40], True))
        self.assertIsNone(session.notice)
        self.assertIn("presupuesto", session.error)

        session.error = None
        session.client.reset_mock(side_effect=True)
        session.save_library_items(uris, "Artistas seguidos")
        self.assertEqual(session.client.mock_calls, [
            call.set_saved(uris[40:80], True), call.set_saved(uris[80:], True),
        ])
        self.assertEqual(session.saved, dict.fromkeys(uris, True))

    def test_no_playback_clears_old_cards_and_invalid_metadata_is_explicit(self):
        session = self.make_session()
        session.poll()
        session.client.playback.return_value = None
        session.next_poll = 0
        session.poll()
        self.assertIsNone(session.current)
        self.assertIsNone(session.previous)
        self.assertIsNone(session.following)
        self.assertFalse(session.can_control("play"))
        self.assertIn("No hay", session.notice)
        with self.assertRaises(SpotifyError):
            track_from({**SONG, "album": "bad"})

    def test_player_has_one_action_per_card_and_keeps_symbols(self):
        app = AppTest.from_string("""
from unittest.mock import Mock
import streamlit as st
from playback_page import PlaybackSession, SESSION_KEY, render_player
from tests.test_playback import STATE
if SESSION_KEY not in st.session_state:
    client = Mock()
    client.playback.return_value = STATE
    client.adjacent.return_value = ([], [])
    client.queue.return_value = []
    client.saved.return_value = {"spotify:track:testcurrent": False}
    st.session_state[SESSION_KEY] = PlaybackSession(client, "Mi cuenta")
render_player(lambda account: account())
""").run(timeout=15)
        self.assertFalse(app.exception)
        self.assertFalse(any("Último estado recibido" in caption.value for caption in app.caption))
        labels = [button.label for button in app.button]
        self.assertEqual(labels.count("<<"), 1)
        self.assertEqual(labels.count(">||"), 1)
        self.assertEqual(labels.count(">>"), 1)
        self.assertEqual(labels.count("♪"), 3)
        app.button(key="playback-command-current").click().run()
        self.assertFalse(app.exception)
        app.session_state[SESSION_KEY].client.control.assert_called_once_with("pause", "device1")

    def test_artist_and_album_buttons_only_write_to_the_library_on_click(self):
        app = AppTest.from_string("""
from unittest.mock import Mock
import streamlit as st
from playback_page import PlaybackSession, render_track, track_from
from tests.test_playback import SONG
if "session" not in st.session_state:
    st.session_state.session = PlaybackSession(Mock(), "Mi cuenta")
render_track(track_from({
    **SONG, "artists": [
        {"name": "Sin ID"}, *SONG["artists"], {"id": "artist2", "name": "Invitado"},
        *SONG["artists"],
    ],
}), "current", st.session_state.session)
render_track(track_from({"id": "missing"}), "next", st.session_state.session)
""").run()
        session = app.session_state.session
        self.assertFalse(app.exception)
        self.assertEqual(session.client.mock_calls, [])
        for kind in ("artist", "album"):
            key = f"playback-{kind}-current"
            self.assertFalse(any(button.key == f"playback-{kind}-next" for button in app.button))
            app.button(key=key).click().run()
            self.assertFalse(app.exception)
            self.assertTrue(app.button(key=key).disabled)
        self.assertEqual(session.client.mock_calls, [
            call.set_saved(("spotify:artist:artist1", "spotify:artist:artist2"), True),
            call.set_saved(("spotify:album:album1",), True),
        ])

    def test_player_messages_show_once_for_three_seconds(self):
        session = SimpleNamespace(error=None, notice="Abre Spotify", restricted=False)
        with patch("playback_page.st.session_state", {PLAYER_TOAST_KEY: None}), \
                patch("playback_page.st.toast") as toast:
            show_player_message(session)
            show_player_message(session)
            toast.assert_called_once_with(
                "Abre Spotify", icon=":material/info:", duration=3,
            )
            session.notice = None
            show_player_message(session)
            session.notice = "Abre Spotify"
            show_player_message(session)
            self.assertEqual(toast.call_count, 2)

    def test_control_uses_the_action_shown_before_the_next_poll(self):
        app = AppTest.from_string("""
from unittest.mock import Mock
import streamlit as st
from playback_page import PlaybackSession, SESSION_KEY, render_player
from tests.test_playback import STATE
if SESSION_KEY not in st.session_state:
    client = Mock()
    client.playback.return_value = STATE
    client.adjacent.return_value = ([], [])
    client.queue.return_value = []
    client.saved.return_value = {"spotify:track:testcurrent": False}
    st.session_state[SESSION_KEY] = PlaybackSession(client, "Cuenta")
render_player(lambda account: account())
""").run(timeout=15)
        self.assertFalse(app.exception)
        session = app.session_state[SESSION_KEY]
        session.next_poll = 0
        session.client.playback.return_value = {**STATE, "is_playing": False}
        app.button(key="playback-command-current").click().run()
        self.assertFalse(app.exception)
        session.client.control.assert_called_once_with("pause", "device1")

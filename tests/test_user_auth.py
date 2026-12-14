import hashlib
import unittest

from cryptography.fernet import Fernet

from spotifyapi.token_store import SpotifyCredentials, SpotifyTokenStore, TokenStoreError
from spotifyapi.user_auth import UserAuthError, authorize_google_user, google_auth_configured


class MemoryConnection:
    def __init__(self, database):
        self.database = database

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        del exc_type, exc_value, traceback
        return False

    def execute(self, query, parameters=()):
        normalized = " ".join(query.split()).upper()
        if normalized.startswith("SELECT"):
            payload = self.database.get(parameters[0])
            return MemoryCursor((payload,) if payload is not None else None)
        if normalized.startswith("INSERT"):
            self.database[parameters[0]] = parameters[1]
        elif normalized.startswith("DELETE"):
            self.database.pop(parameters[0], None)
        return MemoryCursor(None)


class MemoryCursor:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row


class SpotifyTokenStoreTests(unittest.TestCase):
    def setUp(self):
        self.database = {}
        self.connect_calls = []

        def connect(database_url, **kwargs):
            self.connect_calls.append((database_url, kwargs))
            return MemoryConnection(self.database)

        self.store = SpotifyTokenStore(
            "postgresql://private.example/spoty", Fernet.generate_key().decode(),
            connect=connect,
        )
        self.user_key = hashlib.sha256(b"user-one").hexdigest()

    def test_tokens_are_encrypted_and_isolated_by_user(self):
        credentials = SpotifyCredentials("spotify-id", "Luis", "secret-refresh", True)
        self.store.save(self.user_key, credentials)

        encrypted = self.database[self.user_key]
        self.assertNotIn(b"secret-refresh", encrypted)
        self.assertEqual(self.store.load(self.user_key), credentials)
        self.assertIsNone(self.store.load(hashlib.sha256(b"user-two").hexdigest()))
        self.assertEqual(self.connect_calls[0][1], {"connect_timeout": 5})

    def test_rotation_overwrites_credentials_and_disconnect_deletes_them(self):
        credentials = SpotifyCredentials("spotify-id", "Luis", "old-refresh", False)
        rotated = SpotifyCredentials("spotify-id", "Luis", "new-refresh", False)
        self.store.save(self.user_key, credentials)
        self.store.save(self.user_key, rotated)
        self.assertEqual(self.store.load(self.user_key), rotated)

        self.store.delete(self.user_key)
        self.assertIsNone(self.store.load(self.user_key))

    def test_wrong_encryption_key_and_invalid_user_key_fail_explicitly(self):
        self.store.save(
            self.user_key, SpotifyCredentials("spotify-id", "Luis", "secret-refresh", False),
        )
        def connect(_database_url, **_options):
            del _database_url, _options
            return MemoryConnection(self.database)

        wrong_key_store = SpotifyTokenStore(
            "postgresql://private.example/spoty", Fernet.generate_key().decode(),
            connect=connect,
        )
        with self.assertRaisesRegex(TokenStoreError, "descifrar"):
            wrong_key_store.load(self.user_key)
        with self.assertRaises(TokenStoreError):
            self.store.load("user@example.com")

    def test_invalid_fernet_key_is_rejected(self):
        with self.assertRaisesRegex(TokenStoreError, "Fernet"):
            SpotifyTokenStore("postgresql://private.example/spoty", "not-a-key")


class GoogleUserAuthTests(unittest.TestCase):
    def test_google_auth_requires_all_oidc_settings(self):
        self.assertFalse(google_auth_configured({}))
        self.assertTrue(google_auth_configured({
            "auth": {
                "redirect_uri": "https://example.test/oauth2callback",
                "cookie_secret": "long-secret",
                "client_id": "google-client",
                "client_secret": "google-secret",
                "server_metadata_url": "https://accounts.google.com/.well-known/openid-configuration",
            },
        }))

    def test_authorized_google_identity_is_verified_and_stable(self):
        claims = {
            "sub": "google-subject", "email": "User@Example.com", "email_verified": True,
        }
        first = authorize_google_user(
            claims, logged_in=True, allowed_email="user@example.com", client_id="google-client",
        )
        second = authorize_google_user(
            claims, logged_in=True, allowed_email="USER@example.com", client_id="google-client",
        )
        self.assertIsNotNone(first)
        self.assertEqual(first, second)
        self.assertEqual(len(first.key), 64)
        self.assertNotIn(claims["sub"], first.key)

    def test_unverified_or_non_allowlisted_google_accounts_are_denied(self):
        claims = {"sub": "subject", "email": "user@example.com", "email_verified": False}
        with self.assertRaisesRegex(UserAuthError, "verificada"):
            authorize_google_user(
                claims, logged_in=True, allowed_email="user@example.com", client_id="client",
            )
        claims["email_verified"] = True
        with self.assertRaisesRegex(UserAuthError, "no tiene acceso"):
            authorize_google_user(
                claims, logged_in=True, allowed_email="other@example.com", client_id="client",
            )
        self.assertIsNone(authorize_google_user(
            {}, logged_in=False, allowed_email="", client_id="",
        ))


if __name__ == "__main__":
    unittest.main()

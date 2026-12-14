import hashlib
import hmac
from collections.abc import Mapping
from dataclasses import dataclass, field


class UserAuthError(Exception):
    pass


@dataclass(frozen=True)
class AuthorizedUser:
    key: str = field(repr=False)


def google_auth_configured(secrets: Mapping[str, object]) -> bool:
    auth = secrets.get("auth")
    if not isinstance(auth, Mapping):
        return False
    required = (
        "redirect_uri", "cookie_secret", "client_id",
        "client_secret", "server_metadata_url",
    )
    return all(isinstance(auth.get(name), str) and bool(auth[name].strip()) for name in required)


def authorize_google_user(
    claims: Mapping[str, object],
    *,
    logged_in: bool,
    allowed_email: str,
    client_id: str,
) -> AuthorizedUser | None:
    if not logged_in:
        return None
    if not allowed_email.strip() or not client_id.strip():
        raise UserAuthError("Configura SPOTIFY_ALLOWED_EMAIL y la autenticación Google.")
    subject = claims.get("sub")
    email = claims.get("email")
    if (
        not isinstance(subject, str) or not subject
        or not isinstance(email, str) or claims.get("email_verified") is not True
    ):
        raise UserAuthError("Google no devolvió una identidad verificada.")
    if not hmac.compare_digest(email.casefold(), allowed_email.strip().casefold()):
        raise UserAuthError("Esta cuenta de Google no tiene acceso a Reproducción.")
    key = hashlib.sha256(f"{client_id}\0{subject}".encode()).hexdigest()
    return AuthorizedUser(key)

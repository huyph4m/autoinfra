"""Identity: local users, sessions, invitations and the identity-provider protocol (T40)."""

from cyberrange.identity.config import IdentityConfig
from cyberrange.identity.models import (
    Credential,
    Session,
    TokenPurpose,
    TokenRecord,
    User,
    UserStatus,
    normalise_login,
)
from cyberrange.identity.passwords import (
    PasswordHash,
    PasswordPolicy,
    ScryptParams,
    hash_password,
    verify_password,
)
from cyberrange.identity.provider import IdentityProvider, LocalIdentityProvider
from cyberrange.identity.service import (
    AuthenticatedSession,
    BootstrapResult,
    IdentityService,
    IssuedToken,
    SecretResolver,
    SignedIn,
)
from cyberrange.identity.stores import (
    InMemorySessionStore,
    InMemoryUserStore,
    SessionStore,
    SqliteSessionStore,
    SqliteUserStore,
    UserStore,
)
from cyberrange.identity.tokens import SecureTokenSource, TokenSource, hash_token

__all__ = [
    "AuthenticatedSession",
    "BootstrapResult",
    "Credential",
    "IdentityConfig",
    "IdentityProvider",
    "IdentityService",
    "InMemorySessionStore",
    "InMemoryUserStore",
    "IssuedToken",
    "LocalIdentityProvider",
    "PasswordHash",
    "PasswordPolicy",
    "ScryptParams",
    "SecretResolver",
    "SecureTokenSource",
    "Session",
    "SessionStore",
    "SignedIn",
    "SqliteSessionStore",
    "SqliteUserStore",
    "TokenPurpose",
    "TokenRecord",
    "TokenSource",
    "User",
    "UserStatus",
    "UserStore",
    "hash_password",
    "hash_token",
    "normalise_login",
    "verify_password",
]

from __future__ import annotations

from datetime import datetime

import sqlalchemy as sa
from sqlalchemy import Boolean, DateTime, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from models.base import Base, TimestampMixin


class EncryptedTotpSecret(sa.TypeDecorator[str]):
    """Keep plaintext at the ORM boundary and authenticated ciphertext in SQL."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        from core.security import encrypt_data

        return "enc1:" + encrypt_data(value) if value is not None else None

    def process_result_value(self, value, dialect):
        from core.security import decrypt_data

        if value is None:
            return None
        if not value.startswith("enc1:"):
            raise ValueError("Unmigrated TOTP credential")
        return decrypt_data(value[5:])


class UserModel(TimestampMixin, Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(50), primary_key=True)
    username: Mapped[str] = mapped_column(String(50), unique=True, nullable=False, index=True)
    email: Mapped[str] = mapped_column(String(255), unique=True, nullable=False, index=True)
    google_subject: Mapped[str | None] = mapped_column(String(255), unique=True)
    hashed_password: Mapped[str] = mapped_column(String(255), nullable=False)
    full_name: Mapped[str | None] = mapped_column(String(100))
    phone: Mapped[str | None] = mapped_column(String(20))
    roles: Mapped[str] = mapped_column(String(255), nullable=False, server_default=sa.text("'viewer'"))
    is_active: Mapped[bool] = mapped_column(Boolean, server_default=sa.text("true"))
    is_verified: Mapped[bool] = mapped_column(Boolean, server_default=sa.text("false"))
    last_login: Mapped[datetime | None] = mapped_column(DateTime)
    refresh_token: Mapped[str | None] = mapped_column(Text)
    metadata_: Mapped[str | None] = mapped_column("metadata", Text)

    # ── MFA / TOTP ──
    totp_secret: Mapped[str | None] = mapped_column(EncryptedTotpSecret(), nullable=True)
    totp_enabled: Mapped[bool] = mapped_column(Boolean, server_default=sa.text("false"))
    totp_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime)
    # Which MFA delivery method is active: "totp" | "email" | "telegram" | None
    # (None → falls back to "totp" for backward compatibility).
    mfa_method: Mapped[str | None] = mapped_column(String(16), nullable=True)
    # Per-user Telegram chat ID for MFA code delivery — enables multi-user
    # Telegram MFA (falls back to the global ``settings.telegram_chat_id``
    # when unset).
    telegram_chat_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Per-user Bale chat ID for alert/mfa-style delivery over the Bale Bot API
    # (bale.ai). Same linkage pattern as telegram_chat_id.
    bale_chat_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    updated_at: Mapped[datetime | None] = mapped_column(DateTime)


class UserSessionModel(Base):
    """One signed-in browser/device per row — multi-session support.

    A login inserts a row holding only the SHA-256 of that session's refresh
    token (raw tokens are never stored). Rotating a refresh token updates its
    row; logout revokes its own row; a password change revokes every row for
    the user. This replaces the old last-login-wins ``users.refresh_token``
    column semantics, where a second browser silently invalidated the first
    one and got the user kicked out.
    """

    __tablename__ = "user_sessions"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    created_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_refreshed_at: Mapped[datetime | None] = mapped_column(DateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, index=True)

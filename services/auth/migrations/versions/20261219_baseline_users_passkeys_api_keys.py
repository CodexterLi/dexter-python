"""Baseline: users, passkeys and api_keys

The schema the raw SQL baseline (migrations/00N_*.sql, before Alembic) created,
statement for statement. A database built from that SQL already has all of it:
mark it with `alembic stamp baseline` instead of running this.

Revision ID: baseline
Revises:
Create Date: 2026-12-19
"""

from collections.abc import Sequence
from datetime import datetime

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "baseline"
down_revision: str | Sequence[str] | None = None
# The auth service's branch; every service has one, and Procrastinate's revisions are the "procrastinate" branch.
branch_labels: str | Sequence[str] | None = ("auth",)
depends_on: str | Sequence[str] | None = None

# Every table with an updated_at column hangs a trigger on this function.
UPDATED_AT_FUNCTION = """
CREATE OR REPLACE FUNCTION update_updated_at_column()
RETURNS TRIGGER AS $$
BEGIN
    NEW.updated_at = NOW();
    RETURN NEW;
END;
$$ language 'plpgsql'
"""


def _updated_at_trigger(table: str) -> str:
    return (
        f"CREATE OR REPLACE TRIGGER update_{table}_updated_at BEFORE UPDATE ON {table} "
        "FOR EACH ROW EXECUTE FUNCTION update_updated_at_column()"
    )


def _created_at(comment: str | None = None) -> sa.Column[datetime]:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False, comment=comment
    )


def _updated_at(comment: str | None = None) -> sa.Column[datetime]:
    return sa.Column(
        "updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False, comment=comment
    )


def upgrade() -> None:
    op.execute(UPDATED_AT_FUNCTION)

    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), nullable=False, comment="Primary key (UUIDv7, application-generated)"),
        sa.Column("username", sa.String(50), nullable=False, comment="Username"),
        sa.Column("email", sa.String(255), nullable=False, comment="Email"),
        sa.Column("wallet_address", sa.String(42), nullable=True, comment="Wallet address (EVM, lowercase)"),
        sa.Column(
            "hashed_password", sa.String(255), nullable=True, comment="Password hash (nullable for wallet users)"
        ),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False, comment="Whether active"),
        sa.Column(
            "is_superuser", sa.Boolean(), server_default=sa.text("false"), nullable=False, comment="Whether superuser"
        ),
        sa.Column("totp_secret", sa.String(255), nullable=True, comment="TOTP secret (stored encrypted)"),
        sa.Column(
            "totp_enabled",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
            comment="Whether two-factor auth is enabled",
        ),
        _created_at(),
        _updated_at(),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id", name="users_pkey"),
        sa.UniqueConstraint("username", name="users_username_key"),
        sa.UniqueConstraint("email", name="users_email_key"),
        sa.UniqueConstraint("wallet_address", name="users_wallet_address_key"),
        comment="Core users table - password login + wallet login",
    )
    op.create_index("idx_users_username", "users", ["username"])
    op.create_index("idx_users_email", "users", ["email"])
    op.create_index(
        "idx_users_wallet_address",
        "users",
        ["wallet_address"],
        unique=True,
        postgresql_where=sa.text("wallet_address IS NOT NULL"),
    )
    op.execute(_updated_at_trigger("users"))

    op.create_table(
        "passkeys",
        sa.Column("id", sa.Uuid(), nullable=False, comment="Primary key (UUIDv7, application-generated)"),
        sa.Column("user_id", sa.Uuid(), nullable=False, comment="Owning user"),
        sa.Column("name", sa.String(50), nullable=False, comment="Passkey name (user-defined)"),
        sa.Column("credential_id", sa.LargeBinary(), nullable=False, comment="WebAuthn credential ID"),
        sa.Column(
            "credential",
            postgresql.JSONB(),
            nullable=False,
            comment="WebAuthn credential record: public key, signature counter and flags",
        ),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True, comment="Last used time"),
        _created_at("Creation time"),
        _updated_at("Update time"),
        sa.PrimaryKeyConstraint("id", name="passkeys_pkey"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="passkeys_user_id_fkey", ondelete="CASCADE"),
        sa.UniqueConstraint("credential_id", name="passkeys_credential_id_key"),
        comment="Passkeys table - WebAuthn credentials users sign in with",
    )
    # Listing a user's passkeys, and the exclusion list of a registration.
    op.create_index("idx_passkeys_user_id", "passkeys", ["user_id"])
    op.execute(_updated_at_trigger("passkeys"))

    op.create_table(
        "api_keys",
        sa.Column("id", sa.Uuid(), nullable=False, comment="Primary key (UUIDv7, application-generated)"),
        sa.Column("user_id", sa.Uuid(), nullable=False, comment="Owning user"),
        sa.Column("name", sa.String(50), nullable=False, comment="Key name (user-defined)"),
        sa.Column("key", sa.String(64), nullable=False, comment="API Key (dk_ prefix)"),
        sa.Column("secret_hash", sa.String(255), nullable=False, comment="bcrypt hash of the API Secret"),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False, comment="Whether enabled"),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True, comment="Expiration time"),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True, comment="Last used time"),
        _created_at(),
        _updated_at(),
        sa.PrimaryKeyConstraint("id", name="api_keys_pkey"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name="api_keys_user_id_fkey", ondelete="CASCADE"),
        sa.UniqueConstraint("key", name="api_keys_key_key"),
        comment="API Key table - programmatic API access credentials",
    )
    # Only active keys are ever looked up by their key.
    op.create_index("idx_api_keys_key", "api_keys", ["key"], postgresql_where=sa.text("is_active = true"))
    op.create_index("idx_api_keys_user_id", "api_keys", ["user_id"])
    op.execute(_updated_at_trigger("api_keys"))


def downgrade() -> None:
    op.drop_table("api_keys")
    op.drop_table("passkeys")
    op.drop_table("users")
    op.execute("DROP FUNCTION IF EXISTS update_updated_at_column()")

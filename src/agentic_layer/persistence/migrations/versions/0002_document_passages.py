"""searchable passages of approved documents

Revision ID: 0002
Revises: 0001
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import context, op
from pgvector.sqlalchemy import Vector

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def _create_extension() -> None:
    if context.is_offline_mode():
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")
        return
    from agentic_layer.persistence.migrate import SchemaError

    connection = op.get_bind()
    row = connection.execute(
        sa.text(
            "SELECT installed_version, coalesce(installed_version, default_version) AS version, "
            "(SELECT rolsuper FROM pg_roles WHERE rolname = current_user) AS superuser "
            "FROM pg_available_extensions WHERE name = 'vector'"
        )
    ).one_or_none()
    if row is None:
        raise SchemaError(
            "The pgvector extension is not installed on the PostgreSQL server. "
            "On Debian or Ubuntu: apt install postgresql-17-pgvector"
        )
    if tuple(int(part) for part in row.version.split(".")[:2]) < (0, 8):
        raise SchemaError(f"pgvector 0.8 or newer is required, found {row.version}")
    if row.installed_version is None:
        try:
            with connection.begin_nested():
                connection.execute(sa.text("CREATE EXTENSION vector"))
        except sa.exc.DBAPIError as exc:
            raise SchemaError(
                "This role may not enable pgvector. As an administrator, run "
                f"CREATE EXTENSION vector; in this database, then try again. ({exc.orig})"
            ) from exc


def upgrade() -> None:
    _create_extension()
    op.create_table(
        "document_passages",
        sa.Column("tenant_id", sa.String(length=128), nullable=False),
        sa.Column("document_id", sa.String(length=256), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("intelligence_id", sa.String(length=64), nullable=False),
        sa.Column("page_number", sa.Integer(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("document_type", sa.String(length=120), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("embedding_model", sa.String(length=120), nullable=False),
        sa.Column("embedding", Vector(1536), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["intelligence_id"],
            ["approved_document_intelligence.intelligence_id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("tenant_id", "document_id", "position"),
    )
    op.create_index(
        "ix_document_passages_intelligence_id", "document_passages", ["intelligence_id"]
    )
    op.create_index(
        "ix_document_passages_embedding",
        "document_passages",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )


def downgrade() -> None:
    # The extension stays: other tables in this database may use it.
    op.drop_table("document_passages")

"""Add server-owned AI provenance, product identity, idempotency, and indexes

Revision ID: 0003
Revises: 0002
"""

from alembic import op
import sqlalchemy as sa

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def _normalize(value: str | None) -> str:
    if not value:
        return ""
    return " ".join(value.strip().lower().split())


def upgrade():
    bind = op.get_bind()

    # --- 1. Product normalized identity (conflict-checked before constraint) ---
    op.add_column("products", sa.Column("normalized_name", sa.String(length=255), nullable=True))
    op.add_column(
        "products",
        sa.Column("normalized_strength", sa.String(length=100), nullable=True, server_default=""),
    )

    products = sa.table(
        "products",
        sa.column("id", sa.Integer),
        sa.column("name", sa.String),
        sa.column("strength_grade", sa.String),
        sa.column("normalized_name", sa.String),
        sa.column("normalized_strength", sa.String),
    )
    rows = bind.execute(sa.select(products.c.id, products.c.name, products.c.strength_grade)).fetchall()
    seen: dict[tuple[str, str], list[int]] = {}
    for row in rows:
        norm_name = _normalize(row.name)
        norm_strength = _normalize(row.strength_grade)
        key = (norm_name, norm_strength)
        seen.setdefault(key, []).append(row.id)
        bind.execute(
            products.update()
            .where(products.c.id == row.id)
            .values(normalized_name=norm_name, normalized_strength=norm_strength)
        )

    conflicts = {k: ids for k, ids in seen.items() if len(ids) > 1}
    if conflicts:
        details = "; ".join(f"{k!r}: ids={ids}" for k, ids in sorted(conflicts.items()))
        raise RuntimeError(
            "Cannot apply uq_product_normalized_identity due to conflicting legacy products. "
            f"Resolve manually before retrying migration: {details}"
        )

    with op.batch_alter_table("products") as batch_op:
        batch_op.alter_column("normalized_name", existing_type=sa.String(length=255), nullable=False)
        batch_op.alter_column(
            "normalized_strength",
            existing_type=sa.String(length=100),
            nullable=False,
            server_default="",
        )
        batch_op.create_unique_constraint(
            "uq_product_normalized_identity",
            ["normalized_name", "normalized_strength"],
        )

    # --- 2. Server-owned AI extraction provenance ---
    with op.batch_alter_table("ai_extractions") as batch_op:
        batch_op.alter_column("complaint_id", existing_type=sa.Integer(), nullable=True)
        batch_op.add_column(sa.Column("extraction_id", sa.String(length=36), nullable=True))
        batch_op.add_column(sa.Column("provenance_source", sa.String(length=32), nullable=True))
        batch_op.add_column(sa.Column("actor_user_id", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("session_token_hash", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("reasoning_model_used", sa.String(length=100), nullable=True))
        batch_op.add_column(sa.Column("prompt_version", sa.String(length=40), nullable=True))
        batch_op.add_column(sa.Column("source_sha256", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("source_text", sa.Text(), nullable=True))
        batch_op.add_column(
            sa.Column("requires_manual_review", sa.Boolean(), nullable=False, server_default=sa.false())
        )
        batch_op.add_column(sa.Column("review_reasons", sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column("expires_at", sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column("consumed_at", sa.DateTime(), nullable=True))

    # Preserve distinction: pre-existing rows were client-supplied snapshots.
    ai_extractions = sa.table("ai_extractions", sa.column("provenance_source", sa.String))
    bind.execute(
        ai_extractions.update()
        .where(ai_extractions.c.provenance_source.is_(None))
        .values(provenance_source="legacy_client_snapshot")
    )

    with op.batch_alter_table("ai_extractions") as batch_op:
        batch_op.alter_column(
            "provenance_source",
            existing_type=sa.String(length=32),
            nullable=False,
            server_default="server_extraction",
        )
        batch_op.create_foreign_key(
            "fk_ai_extractions_actor_user_id",
            "users",
            ["actor_user_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_index(op.f("ix_ai_extractions_extraction_id"), ["extraction_id"], unique=True)
        batch_op.create_index(op.f("ix_ai_extractions_actor_user_id"), ["actor_user_id"], unique=False)
        batch_op.create_index(
            op.f("ix_ai_extractions_session_token_hash"), ["session_token_hash"], unique=False
        )
        batch_op.create_index(op.f("ix_ai_extractions_expires_at"), ["expires_at"], unique=False)

    # --- 3. Complaint idempotency and justified query indexes ---
    with op.batch_alter_table("complaints") as batch_op:
        batch_op.add_column(sa.Column("idempotency_scope", sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column("idempotency_key", sa.String(length=128), nullable=True))
        batch_op.add_column(sa.Column("request_fingerprint", sa.String(length=64), nullable=True))
        batch_op.create_unique_constraint(
            "uq_complaint_idempotency",
            ["idempotency_scope", "idempotency_key"],
        )
        batch_op.create_index("ix_complaints_batch_id", ["batch_id"], unique=False)
        batch_op.create_index("ix_complaints_product_created_at", ["product_id", "created_at"], unique=False)
        batch_op.create_index("ix_complaints_status", ["status"], unique=False)
        batch_op.create_index("ix_complaints_severity", ["severity"], unique=False)
        batch_op.create_index("ix_complaints_created_at", ["created_at"], unique=False)


def downgrade():
    with op.batch_alter_table("complaints") as batch_op:
        batch_op.drop_index("ix_complaints_created_at")
        batch_op.drop_index("ix_complaints_severity")
        batch_op.drop_index("ix_complaints_status")
        batch_op.drop_index("ix_complaints_product_created_at")
        batch_op.drop_index("ix_complaints_batch_id")
        batch_op.drop_constraint("uq_complaint_idempotency", type_="unique")
        batch_op.drop_column("request_fingerprint")
        batch_op.drop_column("idempotency_key")
        batch_op.drop_column("idempotency_scope")

    bind = op.get_bind()
    ai_extractions = sa.table("ai_extractions", sa.column("complaint_id", sa.Integer))
    bind.execute(ai_extractions.delete().where(ai_extractions.c.complaint_id.is_(None)))

    with op.batch_alter_table("ai_extractions") as batch_op:
        batch_op.drop_index(op.f("ix_ai_extractions_expires_at"))
        batch_op.drop_index(op.f("ix_ai_extractions_session_token_hash"))
        batch_op.drop_index(op.f("ix_ai_extractions_actor_user_id"))
        batch_op.drop_index(op.f("ix_ai_extractions_extraction_id"))
        batch_op.drop_constraint("fk_ai_extractions_actor_user_id", type_="foreignkey")
        batch_op.drop_column("consumed_at")
        batch_op.drop_column("expires_at")
        batch_op.drop_column("review_reasons")
        batch_op.drop_column("requires_manual_review")
        batch_op.drop_column("source_text")
        batch_op.drop_column("source_sha256")
        batch_op.drop_column("prompt_version")
        batch_op.drop_column("reasoning_model_used")
        batch_op.drop_column("session_token_hash")
        batch_op.drop_column("actor_user_id")
        batch_op.drop_column("provenance_source")
        batch_op.drop_column("extraction_id")
        batch_op.alter_column("complaint_id", existing_type=sa.Integer(), nullable=False)

    with op.batch_alter_table("products") as batch_op:
        batch_op.drop_constraint("uq_product_normalized_identity", type_="unique")
        batch_op.drop_column("normalized_strength")
        batch_op.drop_column("normalized_name")

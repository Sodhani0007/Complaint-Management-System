"""Add complaint lifecycle fields, priority index, and status transition history

Revision ID: 0004
Revises: 0003
"""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("complaints") as batch_op:
        batch_op.add_column(
            sa.Column("version", sa.Integer(), nullable=False, server_default="1")
        )
        batch_op.add_column(sa.Column("investigation_notes", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("resolution_summary", sa.Text(), nullable=True))
        batch_op.add_column(sa.Column("resolved_at", sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column("closed_at", sa.DateTime(), nullable=True))
        batch_op.create_index("ix_complaints_priority", ["priority"], unique=False)

    op.create_table(
        "complaint_status_events",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("complaint_id", sa.Integer(), nullable=False),
        sa.Column("previous_status", sa.String(length=50), nullable=False),
        sa.Column("new_status", sa.String(length=50), nullable=False),
        sa.Column("actor_user_id", sa.Integer(), nullable=True),
        sa.Column("actor_email", sa.String(length=255), nullable=True),
        sa.Column("actor_role", sa.String(length=20), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["actor_user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["complaint_id"], ["complaints.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_complaint_status_events_complaint_id"),
        "complaint_status_events",
        ["complaint_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_complaint_status_events_created_at"),
        "complaint_status_events",
        ["created_at"],
        unique=False,
    )


def downgrade():
    op.drop_index(op.f("ix_complaint_status_events_created_at"), table_name="complaint_status_events")
    op.drop_index(op.f("ix_complaint_status_events_complaint_id"), table_name="complaint_status_events")
    op.drop_table("complaint_status_events")

    with op.batch_alter_table("complaints") as batch_op:
        batch_op.drop_index("ix_complaints_priority")
        batch_op.drop_column("closed_at")
        batch_op.drop_column("resolved_at")
        batch_op.drop_column("resolution_summary")
        batch_op.drop_column("investigation_notes")
        batch_op.drop_column("version")

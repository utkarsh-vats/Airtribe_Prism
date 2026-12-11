"""request_logs.escalated (refusal escalation)

Revision ID: 0004
Revises: 0003
"""
import sqlalchemy as sa
from alembic import op

revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('request_logs', sa.Column('escalated', sa.Boolean(), server_default='false', nullable=False))


def downgrade() -> None:
    op.drop_column('request_logs', 'escalated')

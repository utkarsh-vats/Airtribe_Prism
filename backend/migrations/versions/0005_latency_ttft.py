"""request_logs.ttft_ms and a (resolved_model, created_at) index for latency percentiles

Revision ID: 0005
Revises: 0004
"""
import sqlalchemy as sa
from alembic import op

revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('request_logs', sa.Column('ttft_ms', sa.Integer(), nullable=True))
    op.create_index('ix_request_logs_model_created', 'request_logs', ['resolved_model', sa.literal_column('created_at DESC')], unique=False)


def downgrade() -> None:
    op.drop_index('ix_request_logs_model_created', table_name='request_logs')
    op.drop_column('request_logs', 'ttft_ms')

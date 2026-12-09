"""service margin: provider_cost_usd (existing cost_usd = billed)

Revision ID: 0002
Revises: 0001
"""
import sqlalchemy as sa
from alembic import op

revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ('request_logs', 'usage_daily'):
        op.add_column(table, sa.Column('provider_cost_usd', sa.Numeric(precision=20, scale=9),
                                       server_default='0', nullable=False))
        # history had no markup: provider cost equals what was billed
        op.execute(f'UPDATE {table} SET provider_cost_usd = cost_usd')


def downgrade() -> None:
    for table in ('request_logs', 'usage_daily'):
        op.drop_column(table, 'provider_cost_usd')

"""virtual_keys.team unique

Revision ID: 0003
Revises: 0002
"""
from alembic import op

revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_unique_constraint('uq_virtual_keys_team', 'virtual_keys', ['team'])


def downgrade() -> None:
    op.drop_constraint('uq_virtual_keys_team', 'virtual_keys')

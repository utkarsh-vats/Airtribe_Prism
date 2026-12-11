"""initial schema (DESIGN §6)

Revision ID: 0001
Revises: 
"""
import pgvector.sqlalchemy
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = '0001'
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.create_table('cache_entries',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('key_id', sa.UUID(), nullable=False),
    sa.Column('alias', sa.Text(), nullable=False),
    sa.Column('sys_hash', sa.CHAR(length=64), nullable=False),
    sa.Column('guard_hash', sa.CHAR(length=64), nullable=False),
    sa.Column('embedding', pgvector.sqlalchemy.vector.VECTOR(dim=384), nullable=False),
    sa.Column('prompt_text', sa.Text(), nullable=False),
    sa.Column('response', postgresql.JSONB(astext_type=sa.Text()), nullable=False),
    sa.Column('served_by', sa.Text(), nullable=False),
    sa.Column('hit_count', sa.Integer(), server_default='0', nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('expires_at', postgresql.TIMESTAMP(timezone=True), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_cache_entries_embedding', 'cache_entries', ['embedding'], unique=False, postgresql_using='hnsw', postgresql_ops={'embedding': 'vector_cosine_ops'})
    op.create_index('ix_cache_entries_scope', 'cache_entries', ['key_id', 'alias', 'sys_hash', 'guard_hash'], unique=False)
    op.create_table('model_prices',
    sa.Column('model', sa.Text(), nullable=False),
    sa.Column('input_per_1m', sa.Numeric(precision=20, scale=9), nullable=False),
    sa.Column('output_per_1m', sa.Numeric(precision=20, scale=9), nullable=False),
    sa.Column('effective_from', sa.Date(), nullable=False),
    sa.PrimaryKeyConstraint('model', 'effective_from')
    )
    op.create_table('request_logs',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('key_id', sa.UUID(), nullable=True),
    sa.Column('key_fingerprint', sa.Text(), nullable=True),
    sa.Column('requested_model', sa.Text(), nullable=False),
    sa.Column('resolved_provider', sa.Text(), nullable=True),
    sa.Column('resolved_model', sa.Text(), nullable=True),
    sa.Column('status', sa.Text(), nullable=False),
    sa.Column('prompt_tokens', sa.Integer(), server_default='0', nullable=False),
    sa.Column('completion_tokens', sa.Integer(), server_default='0', nullable=False),
    sa.Column('cost_usd', sa.Numeric(precision=20, scale=9), server_default='0', nullable=False),
    sa.Column('cache', sa.Text(), nullable=False),
    sa.Column('fallback', sa.Boolean(), server_default='false', nullable=False),
    sa.Column('retries', sa.Integer(), server_default='0', nullable=False),
    sa.Column('route_reason', sa.Text(), nullable=True),
    sa.Column('stream', sa.Boolean(), server_default='false', nullable=False),
    sa.Column('latency_ms', sa.Integer(), nullable=False),
    sa.Column('upstream_ms', sa.Integer(), nullable=True),
    sa.Column('error_type', sa.Text(), nullable=True),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_request_logs_created', 'request_logs', [sa.literal_column('created_at DESC')], unique=False)
    op.create_index('ix_request_logs_key_created', 'request_logs', ['key_id', sa.literal_column('created_at DESC')], unique=False)
    op.create_table('usage_daily',
    sa.Column('key_id', sa.UUID(), nullable=False),
    sa.Column('day', sa.Date(), nullable=False),
    sa.Column('model', sa.Text(), nullable=False),
    sa.Column('requests', sa.Integer(), server_default='0', nullable=False),
    sa.Column('prompt_tokens', sa.BigInteger(), server_default='0', nullable=False),
    sa.Column('completion_tokens', sa.BigInteger(), server_default='0', nullable=False),
    sa.Column('cost_usd', sa.Numeric(precision=20, scale=9), server_default='0', nullable=False),
    sa.Column('cache_hits', sa.Integer(), server_default='0', nullable=False),
    sa.Column('rejections', sa.Integer(), server_default='0', nullable=False),
    sa.PrimaryKeyConstraint('key_id', 'day', 'model')
    )
    op.create_table('virtual_keys',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('key_hash', sa.CHAR(length=64), nullable=False),
    sa.Column('key_prefix', sa.Text(), nullable=False),
    sa.Column('team', sa.Text(), nullable=False),
    sa.Column('monthly_budget_usd', sa.Numeric(precision=20, scale=9), nullable=False),
    sa.Column('rpm', sa.Integer(), nullable=False),
    sa.Column('tpm', sa.Integer(), nullable=True),
    sa.Column('allowlist', postgresql.ARRAY(sa.Text()), nullable=False),
    sa.Column('cache_enabled', sa.Boolean(), nullable=False),
    sa.Column('cache_threshold', sa.Numeric(precision=4, scale=3), nullable=True),
    sa.Column('status', sa.Text(), server_default='active', nullable=False),
    sa.Column('created_at', postgresql.TIMESTAMP(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('key_hash')
    )


def downgrade() -> None:
    op.drop_table('virtual_keys')
    op.drop_table('usage_daily')
    op.drop_index('ix_request_logs_key_created', table_name='request_logs')
    op.drop_index('ix_request_logs_created', table_name='request_logs')
    op.drop_table('request_logs')
    op.drop_table('model_prices')
    op.drop_index('ix_cache_entries_scope', table_name='cache_entries')
    op.drop_index('ix_cache_entries_embedding', table_name='cache_entries', postgresql_using='hnsw', postgresql_ops={'embedding': 'vector_cosine_ops'})
    op.drop_table('cache_entries')

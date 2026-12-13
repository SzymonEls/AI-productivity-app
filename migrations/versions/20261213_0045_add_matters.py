"""Add matters: projects marked is_matter, with sessions needed, a postponement and a done time

Revision ID: 20261213_0045
Revises: 20261209_0044
Create Date: 2026-12-13

A matter is a row of ``projects`` with ``is_matter`` set, so its sessions, its
timer, its deadline and what it waits for are the project's own columns.
``sessions_needed`` is how many sessions it takes, ``postponed_until`` the day
before which it asks for nothing, ``done_at`` when it was marked done.
Nothing is backfilled: every existing project stays a project.
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '20261213_0045'
down_revision = '20261209_0044'
branch_labels = None
depends_on = None


def upgrade():
    columns = _column_names('projects')
    with op.batch_alter_table('projects', schema=None) as batch_op:
        if 'is_matter' not in columns:
            batch_op.add_column(sa.Column('is_matter', sa.Boolean(), nullable=False, server_default=sa.false()))
        if 'sessions_needed' not in columns:
            batch_op.add_column(sa.Column('sessions_needed', sa.Integer(), nullable=False, server_default='1'))
        if 'postponed_until' not in columns:
            batch_op.add_column(sa.Column('postponed_until', sa.Date(), nullable=True))
        if 'done_at' not in columns:
            batch_op.add_column(sa.Column('done_at', sa.DateTime(), nullable=True))


def downgrade():
    columns = _column_names('projects')
    with op.batch_alter_table('projects', schema=None) as batch_op:
        for name in ('done_at', 'postponed_until', 'sessions_needed', 'is_matter'):
            if name in columns:
                batch_op.drop_column(name)


def _column_names(table_name):
    return {column['name'] for column in sa.inspect(op.get_bind()).get_columns(table_name)}

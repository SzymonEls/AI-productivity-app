"""Let a project name a list group the All projects table gathers it under

Revision ID: 20261204_0041
Revises: 20261126_0040
Create Date: 2026-12-04

``projects.list_group`` is free text, empty for none. Nothing is backfilled.
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '20261204_0041'
down_revision = '20261126_0040'
branch_labels = None
depends_on = None


def upgrade():
    columns = _column_names('projects')
    with op.batch_alter_table('projects', schema=None) as batch_op:
        if 'list_group' not in columns:
            batch_op.add_column(
                sa.Column('list_group', sa.String(length=80), nullable=False, server_default='')
            )


def downgrade():
    columns = _column_names('projects')
    with op.batch_alter_table('projects', schema=None) as batch_op:
        if 'list_group' in columns:
            batch_op.drop_column('list_group')


def _column_names(table_name):
    return {column['name'] for column in sa.inspect(op.get_bind()).get_columns(table_name)}

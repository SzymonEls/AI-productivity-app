"""Count a mini-project's sessions done only from the sessions marked done

Revision ID: 20261209_0044
Revises: 20261209_0043
Create Date: 2026-12-09

``project_mini_projects.sessions_done_adjust`` was a correction set by hand on
top of the counted sessions. It goes: the count is the sessions alone.
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '20261209_0044'
down_revision = '20261209_0043'
branch_labels = None
depends_on = None


def upgrade():
    if 'sessions_done_adjust' in _column_names('project_mini_projects'):
        with op.batch_alter_table('project_mini_projects', schema=None) as batch_op:
            batch_op.drop_column('sessions_done_adjust')


def downgrade():
    if 'sessions_done_adjust' not in _column_names('project_mini_projects'):
        with op.batch_alter_table('project_mini_projects', schema=None) as batch_op:
            batch_op.add_column(
                sa.Column('sessions_done_adjust', sa.Integer(), nullable=False, server_default='0')
            )


def _column_names(table_name):
    return {column['name'] for column in sa.inspect(op.get_bind()).get_columns(table_name)}

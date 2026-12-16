"""Count how often a matter has been postponed

Revision ID: 20261216_0046
Revises: 20261213_0045
Create Date: 2026-12-16

``postpone_count`` goes up each time a matter is put off to a later day than
before; from the third time on the matter shows a "Close?" badge. Existing
matters start at 0: nothing kept count of their postponements until now.
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '20261216_0046'
down_revision = '20261213_0045'
branch_labels = None
depends_on = None


def upgrade():
    columns = _column_names('projects')
    if 'postpone_count' not in columns:
        with op.batch_alter_table('projects', schema=None) as batch_op:
            batch_op.add_column(sa.Column('postpone_count', sa.Integer(), nullable=False, server_default='0'))


def downgrade():
    if 'postpone_count' in _column_names('projects'):
        with op.batch_alter_table('projects', schema=None) as batch_op:
            batch_op.drop_column('postpone_count')


def _column_names(table_name):
    return {column['name'] for column in sa.inspect(op.get_bind()).get_columns(table_name)}

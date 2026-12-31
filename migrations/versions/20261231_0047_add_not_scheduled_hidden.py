"""Let the home page's Not scheduled widget be switched off

Revision ID: 20261231_0047
Revises: 20261216_0046
Create Date: 2026-12-31

``is_not_scheduled_hidden`` on the user, set from App settings. Off for every
existing account, so the widget stays until somebody hides it.
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '20261231_0047'
down_revision = '20261216_0046'
branch_labels = None
depends_on = None


def upgrade():
    if 'is_not_scheduled_hidden' not in _column_names('users'):
        with op.batch_alter_table('users', schema=None) as batch_op:
            batch_op.add_column(
                sa.Column('is_not_scheduled_hidden', sa.Boolean(), nullable=False, server_default=sa.false())
            )


def downgrade():
    if 'is_not_scheduled_hidden' in _column_names('users'):
        with op.batch_alter_table('users', schema=None) as batch_op:
            batch_op.drop_column('is_not_scheduled_hidden')


def _column_names(table_name):
    return {column['name'] for column in sa.inspect(op.get_bind()).get_columns(table_name)}

"""Let a session be planned for one mini-project of a project in new plan mode

Revision ID: 20261209_0043
Revises: 20261209_0042
Create Date: 2026-12-09

``project_day_slots.planned_mini_project_id`` names the mini-project a session
was booked for; None is a session of the whole project. Nothing is backfilled.
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '20261209_0043'
down_revision = '20261209_0042'
branch_labels = None
depends_on = None


def upgrade():
    columns = _column_names('project_day_slots')
    with op.batch_alter_table('project_day_slots', schema=None) as batch_op:
        if 'planned_mini_project_id' not in columns:
            batch_op.add_column(
                sa.Column(
                    'planned_mini_project_id',
                    sa.Integer(),
                    sa.ForeignKey('project_mini_projects.id', name='fk_project_day_slots_planned_mini_project'),
                    nullable=True,
                )
            )


def downgrade():
    columns = _column_names('project_day_slots')
    with op.batch_alter_table('project_day_slots', schema=None) as batch_op:
        if 'planned_mini_project_id' in columns:
            batch_op.drop_column('planned_mini_project_id')


def _column_names(table_name):
    return {column['name'] for column in sa.inspect(op.get_bind()).get_columns(table_name)}

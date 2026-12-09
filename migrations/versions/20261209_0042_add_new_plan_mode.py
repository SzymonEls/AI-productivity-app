"""Let a project's plan sections be mini-projects (new plan mode)

Revision ID: 20261209_0042
Revises: 20261204_0041
Create Date: 2026-12-09

``projects.is_new_plan_mode`` switches it on; ``project_mini_projects`` holds a
section's deadline and sessions; ``project_day_slots.mini_project_id`` says which
mini-project a done session counted towards. Nothing is backfilled: the mode
starts off everywhere.
"""
from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = '20261209_0042'
down_revision = '20261204_0041'
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if 'project_mini_projects' not in sa.inspect(bind).get_table_names():
        op.create_table(
            'project_mini_projects',
            sa.Column('id', sa.Integer(), nullable=False),
            sa.Column('user_id', sa.Integer(), nullable=False),
            sa.Column('project_id', sa.Integer(), nullable=False),
            sa.Column('position', sa.Integer(), nullable=False),
            sa.Column('title', sa.String(length=300), nullable=False),
            sa.Column('deadline', sa.Date(), nullable=True),
            sa.Column('sessions_needed', sa.Integer(), nullable=False, server_default='1'),
            sa.Column('sessions_done_adjust', sa.Integer(), nullable=False, server_default='0'),
            sa.Column('created_at', sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(['project_id'], ['projects.id']),
            sa.ForeignKeyConstraint(['user_id'], ['users.id']),
            sa.PrimaryKeyConstraint('id'),
        )
        op.create_index(
            'ix_project_mini_projects_project', 'project_mini_projects', ['project_id', 'position']
        )

    columns = _column_names('projects')
    with op.batch_alter_table('projects', schema=None) as batch_op:
        if 'is_new_plan_mode' not in columns:
            batch_op.add_column(
                sa.Column('is_new_plan_mode', sa.Boolean(), nullable=False, server_default=sa.false())
            )

    columns = _column_names('project_day_slots')
    with op.batch_alter_table('project_day_slots', schema=None) as batch_op:
        if 'mini_project_id' not in columns:
            batch_op.add_column(
                sa.Column(
                    'mini_project_id',
                    sa.Integer(),
                    sa.ForeignKey('project_mini_projects.id', name='fk_project_day_slots_mini_project'),
                    nullable=True,
                )
            )


def downgrade():
    columns = _column_names('project_day_slots')
    with op.batch_alter_table('project_day_slots', schema=None) as batch_op:
        if 'mini_project_id' in columns:
            batch_op.drop_column('mini_project_id')

    columns = _column_names('projects')
    with op.batch_alter_table('projects', schema=None) as batch_op:
        if 'is_new_plan_mode' in columns:
            batch_op.drop_column('is_new_plan_mode')

    if 'project_mini_projects' in sa.inspect(op.get_bind()).get_table_names():
        op.drop_index('ix_project_mini_projects_project', table_name='project_mini_projects')
        op.drop_table('project_mini_projects')


def _column_names(table_name):
    return {column['name'] for column in sa.inspect(op.get_bind()).get_columns(table_name)}

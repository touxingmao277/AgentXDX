"""为任务保存可展示的错误类别。"""

import sqlalchemy as sa
from alembic import op

revision = "0004_task_error_code"
down_revision = "0003_single_current_summary"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tasks", sa.Column("error_code", sa.String(40), nullable=True))


def downgrade() -> None:
    op.drop_column("tasks", "error_code")

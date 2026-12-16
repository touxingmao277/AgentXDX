"""将语义记忆向量改为 1024 维，不自动丢弃已有向量。"""

from alembic import op

revision = "0002_memory_vector_1024"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def _change_dimension(dimension: int) -> None:
    # 不同维度的向量无法直接转换；遇到旧数据时要求先处理，而不是静默删除。
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM memories WHERE embedding IS NOT NULL) "
        "THEN RAISE EXCEPTION 'Existing memory vectors must be backed up and regenerated "
        "before changing dimensions'; END IF; END $$"
    )
    op.execute(f"ALTER TABLE memories ALTER COLUMN embedding TYPE vector({dimension})")


def upgrade() -> None:
    _change_dimension(1024)


def downgrade() -> None:
    _change_dimension(1536)

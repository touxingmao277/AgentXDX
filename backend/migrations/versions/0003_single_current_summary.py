"""每个会话只保留一份当前摘要。"""

from alembic import op

revision = "0003_single_current_summary"
down_revision = "0002_memory_vector_1024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 旧版本可能为同一会话保存了多份摘要。
    # 迁移时保留最新一份，再增加唯一约束，之后只更新这一条记录。
    op.execute(
        """
        DELETE FROM summaries
        WHERE id IN (
            SELECT id
            FROM (
                SELECT
                    id,
                    ROW_NUMBER() OVER (
                        PARTITION BY session_id
                        ORDER BY created_at DESC, id DESC
                    ) AS row_number
                FROM summaries
            ) ranked
            WHERE ranked.row_number > 1
        )
        """
    )
    op.create_unique_constraint(
        "uq_summaries_session_id",
        "summaries",
        ["session_id"],
    )


def downgrade() -> None:
    op.drop_constraint(
        "uq_summaries_session_id",
        "summaries",
        type_="unique",
    )

"""kalamela seasons

Revision ID: m033
Revises: m032
"""

revision = "m033"
down_revision = "m032"
branch_labels = None
depends_on = None

import sqlalchemy as sa
from alembic import op

from app.common.datetime_utils import current_year_ist, now_ist


SEASONAL_TABLES = (
    "individual_event",
    "group_event",
    "registration_fee",
    "kalamela_rules",
    "kalamela_payments",
    "appeal",
    "group_event_score_card",
    "event_schedule",
    "kalamela_exclude_members",
)

MEMBER_FK = (
    ("individual_event_participation", "participant_id", "individual_event_participation_participant_id_fkey"),
    ("group_event_participation", "participant_id", "group_event_participation_participant_id_fkey"),
    ("individual_event_score_card", "participant_id", "individual_event_score_card_participant_id_fkey"),
    ("appeal", "added_by_id", "appeal_added_by_id_fkey"),
    ("kalamela_exclude_members", "members_id", "kalamela_exclude_members_members_id_fkey"),
)


def upgrade() -> None:
    # Stage 1: season table, nullable season_id, snapshot columns.
    op.create_table(
        "kalamela_season",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("year", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("opened_at", sa.DateTime(), nullable=False),
        sa.Column("closed_at", sa.DateTime(), nullable=True),
        sa.UniqueConstraint("year", name="uq_kalamela_season_year"),
    )
    op.create_index(
        "uq_kalamela_season_one_active",
        "kalamela_season",
        ["status"],
        unique=True,
        postgresql_where=sa.text("status = 'active'"),
    )

    for table in SEASONAL_TABLES:
        op.add_column(table, sa.Column("season_id", sa.Integer(), nullable=True))

    for table in ("individual_event_participation", "group_event_participation"):
        op.add_column(table, sa.Column("participant_name", sa.String(length=255), nullable=True))
        op.add_column(table, sa.Column("unit_name", sa.String(length=255), nullable=True))
        op.add_column(table, sa.Column("district_name", sa.String(length=255), nullable=True))
    op.add_column("appeal", sa.Column("appellant_name", sa.String(length=255), nullable=True))

    # Stage 2: one active season labeled with the current IST year, then backfill.
    op.execute(
        sa.text(
            "INSERT INTO kalamela_season (year, status, opened_at) "
            "VALUES (:year, 'active', :opened)"
        ).bindparams(year=current_year_ist(), opened=now_ist())
    )
    for table in SEASONAL_TABLES:
        op.execute(
            f"UPDATE {table} SET season_id = "
            "(SELECT id FROM kalamela_season WHERE status = 'active')"
        )
    op.execute(
        """
        UPDATE individual_event_participation AS p
        SET participant_name = m.name,
            unit_name = un.name,
            district_name = cd.name
        FROM unit_members AS m
        JOIN custom_user AS u ON u.id = m.registered_user_id
        LEFT JOIN unit_name AS un ON un.id = u.unit_name_id
        LEFT JOIN clergy_district AS cd ON cd.id = un.clergy_district_id
        WHERE p.participant_id = m.id
        """
    )
    op.execute(
        """
        UPDATE group_event_participation AS p
        SET participant_name = m.name,
            unit_name = un.name,
            district_name = cd.name
        FROM unit_members AS m
        JOIN custom_user AS u ON u.id = m.registered_user_id
        LEFT JOIN unit_name AS un ON un.id = u.unit_name_id
        LEFT JOIN clergy_district AS cd ON cd.id = un.clergy_district_id
        WHERE p.participant_id = m.id
        """
    )
    op.execute(
        """
        UPDATE appeal AS a
        SET appellant_name = m.name
        FROM unit_members AS m
        WHERE a.added_by_id = m.id
        """
    )
    # Leave existing fee rule values alone. Insert 50/100 only when the keys are absent
    # so the backfilled season keeps charging what it charges today.
    op.execute(
        """
        INSERT INTO kalamela_rules (
            rule_key, rule_category, rule_value, display_name, description,
            is_active, season_id, created_on, updated_on
        )
        SELECT 'individual_event_fee', 'fee', '50', 'Individual Event Fee',
               'Registration fee per individual event participation (in rupees)',
               true, s.id, now(), now()
        FROM kalamela_season AS s
        WHERE s.status = 'active'
          AND NOT EXISTS (
              SELECT 1 FROM kalamela_rules AS r WHERE r.rule_key = 'individual_event_fee'
          )
        """
    )
    op.execute(
        """
        INSERT INTO kalamela_rules (
            rule_key, rule_category, rule_value, display_name, description,
            is_active, season_id, created_on, updated_on
        )
        SELECT 'group_event_fee', 'fee', '100', 'Group Event Fee',
               'Registration fee per group event participation (in rupees)',
               true, s.id, now(), now()
        FROM kalamela_season AS s
        WHERE s.status = 'active'
          AND NOT EXISTS (
              SELECT 1 FROM kalamela_rules AS r WHERE r.rule_key = 'group_event_fee'
          )
        """
    )

    # Stage 3: NOT NULL, foreign keys, and per-season unique keys.
    for table in SEASONAL_TABLES:
        op.alter_column(table, "season_id", nullable=False)
        op.create_foreign_key(
            f"fk_{table}_season_id",
            table,
            "kalamela_season",
            ["season_id"],
            ["id"],
        )
        op.create_index(f"ix_{table}_season_id", table, ["season_id"])

    op.drop_constraint("individual_event_name_key", "individual_event", type_="unique")
    op.drop_constraint("group_event_name_key", "group_event", type_="unique")
    op.drop_constraint("registration_fee_name_key", "registration_fee", type_="unique")
    op.drop_index("ix_kalamela_rules_rule_key", table_name="kalamela_rules")
    op.drop_constraint(
        "kalamela_exclude_members_members_id_key",
        "kalamela_exclude_members",
        type_="unique",
    )

    op.create_unique_constraint(
        "uq_individual_event_season_name", "individual_event", ["season_id", "name"]
    )
    op.create_unique_constraint(
        "uq_group_event_season_name", "group_event", ["season_id", "name"]
    )
    op.create_unique_constraint(
        "uq_registration_fee_season_name", "registration_fee", ["season_id", "name"]
    )
    op.create_unique_constraint(
        "uq_kalamela_rules_season_key", "kalamela_rules", ["season_id", "rule_key"]
    )
    op.create_unique_constraint(
        "uq_kalamela_exclude_season_member",
        "kalamela_exclude_members",
        ["season_id", "members_id"],
    )

    for table, column, constraint in MEMBER_FK:
        op.drop_constraint(constraint, table, type_="foreignkey")
        op.alter_column(table, column, nullable=True)
        op.create_foreign_key(
            constraint,
            table,
            "unit_members",
            [column],
            ["id"],
            ondelete="SET NULL",
        )


def downgrade() -> None:
    bind = op.get_bind()
    count = bind.execute(sa.text("SELECT COUNT(*) FROM kalamela_season")).scalar()
    if count and count > 1:
        raise RuntimeError(
            "Refusing to downgrade kalamela seasons: more than one season exists, "
            "and global uniqueness cannot be restored."
        )

    for table, column, constraint in MEMBER_FK:
        op.drop_constraint(constraint, table, type_="foreignkey")
        op.alter_column(table, column, nullable=False)
        op.create_foreign_key(constraint, table, "unit_members", [column], ["id"])

    op.drop_constraint("uq_kalamela_exclude_season_member", "kalamela_exclude_members", type_="unique")
    op.drop_constraint("uq_kalamela_rules_season_key", "kalamela_rules", type_="unique")
    op.drop_constraint("uq_registration_fee_season_name", "registration_fee", type_="unique")
    op.drop_constraint("uq_group_event_season_name", "group_event", type_="unique")
    op.drop_constraint("uq_individual_event_season_name", "individual_event", type_="unique")

    op.create_unique_constraint("kalamela_exclude_members_members_id_key", "kalamela_exclude_members", ["members_id"])
    op.create_index("ix_kalamela_rules_rule_key", "kalamela_rules", ["rule_key"], unique=True)
    op.create_unique_constraint("registration_fee_name_key", "registration_fee", ["name"])
    op.create_unique_constraint("group_event_name_key", "group_event", ["name"])
    op.create_unique_constraint("individual_event_name_key", "individual_event", ["name"])

    for table in SEASONAL_TABLES:
        op.drop_index(f"ix_{table}_season_id", table_name=table)
        op.drop_constraint(f"fk_{table}_season_id", table, type_="foreignkey")
        op.drop_column(table, "season_id")

    op.drop_column("appeal", "appellant_name")
    for table in ("individual_event_participation", "group_event_participation"):
        op.drop_column(table, "district_name")
        op.drop_column(table, "unit_name")
        op.drop_column(table, "participant_name")

    op.drop_index("uq_kalamela_season_one_active", table_name="kalamela_season")
    op.drop_table("kalamela_season")

"""Idempotently reconcile schema objects with SQLAlchemy models.

Revision ID: c3a9f1e2d4b8
Revises: a4f8b2c1d9e0
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import logging
import re
from uuid import uuid4
import warnings

from alembic import op
import sqlalchemy as sa
from sqlalchemy.schema import CreateColumn, CreateIndex, CreateTable

from backend import models  # noqa: F401 - register all SQLAlchemy tables on Base.metadata
from backend.database import Base

revision = "c3a9f1e2d4b8"
down_revision = "a4f8b2c1d9e0"
branch_labels = None
depends_on = None

logger = logging.getLogger("alembic.runtime.migration")

_SAFE_NONNULL_EMPTY_OR_SYSTEM_DEFAULTS = {
    ("admins", "role"): ("'admin'", "admin"),
    ("cars", "description"): ("''", ""),
    ("cars", "additional_features"): ("'[]'", "[]"),
    ("cars", "maintenance_status"): ("'operational'", "operational"),
    ("bookings", "payment_status"): ("'not_recorded'", "not_recorded"),
    ("site_settings", "brand_name"): ("''", ""),
    ("site_settings", "phone"): ("''", ""),
    ("site_settings", "whatsapp_phone"): ("''", ""),
    ("site_settings", "email"): ("''", ""),
    ("site_settings", "address"): ("''", ""),
    ("site_settings", "maps_url"): ("''", ""),
    ("site_settings", "about_text"): ("''", ""),
    ("site_settings", "verified_advantages"): ("'[]'", "[]"),
    ("site_settings", "faq_items"): ("'[]'", "[]"),
    ("site_settings", "sms_notifications_enabled"): ("false", False),
    ("site_settings", "email_notifications_enabled"): ("false", False),
    ("notification_outbox", "channel"): ("'whatsapp'", "whatsapp"),
    ("booking_tracking_challenges", "delivery_channel"): ("'email'", "email"),
}

_DERIVED_BACKFILL_COLUMNS = {
    ("cars", "public_id"),
    ("bookings", "public_access_expires_at"),
    ("bookings", "daily_rate_snapshot"),
    ("bookings", "rental_duration_minutes"),
    ("bookings", "extra_charges_snapshot"),
    ("bookings", "discount_snapshot"),
    ("bookings", "security_deposit_snapshot"),
    ("bookings", "final_total_snapshot"),
}


def _as_utc(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _normalize_sql(text_value: str | None) -> str:
    if not text_value:
        return ""
    cleaned = re.sub(r"\s+", " ", str(text_value)).strip().lower()
    while cleaned.startswith("(") and cleaned.endswith(")"):
        cleaned = cleaned[1:-1].strip()
    return cleaned


def _expected_type_family(col_type) -> str:
    if isinstance(col_type, sa.Boolean):
        return "boolean"
    if isinstance(col_type, sa.Integer):
        return "integer"
    if isinstance(col_type, sa.Numeric):
        return "numeric"
    if isinstance(col_type, sa.Text):
        return "text"
    if isinstance(col_type, sa.String):
        return "string"
    if isinstance(col_type, sa.DateTime):
        return "datetime"
    if isinstance(col_type, sa.JSON):
        return "json"
    return type(col_type).__name__.lower()


def _actual_type_family(col_type, dialect_name: str) -> str:
    text_name = str(col_type).lower()
    if isinstance(col_type, sa.Boolean) or "bool" in text_name:
        return "boolean"
    if isinstance(col_type, sa.Integer) or any(tok in text_name for tok in ("int", "serial")):
        return "integer"
    if isinstance(col_type, sa.Numeric) or any(tok in text_name for tok in ("numeric", "decimal")):
        return "numeric"
    if isinstance(col_type, sa.JSON) or "json" in text_name:
        return "json"
    if isinstance(col_type, sa.DateTime) or "timestamp" in text_name or "datetime" in text_name:
        return "datetime"
    if isinstance(col_type, sa.Text) or text_name == "text":
        return "text"
    if isinstance(col_type, sa.String) or any(tok in text_name for tok in ("varchar", "char", "string")):
        return "string"
    if dialect_name == "sqlite" and "clob" in text_name:
        return "text"
    return text_name


def _pg_constraint_exists(connection, table_name: str, constraint_name: str, contype: str) -> bool:
    if connection.dialect.name != "postgresql":
        return False
    row = connection.execute(
        sa.text(
            "SELECT 1 FROM pg_constraint c "
            "JOIN pg_class r ON r.oid = c.conrelid "
            "JOIN pg_namespace n ON n.oid = r.relnamespace "
            "WHERE n.nspname = current_schema() "
            "AND r.relname = :table_name "
            "AND c.conname = :constraint_name "
            "AND c.contype = :contype"
        ),
        {"table_name": table_name, "constraint_name": constraint_name, "contype": contype},
    ).first()
    return row is not None


def _compile_sql_default(connection, expected_col: sa.Column) -> str | None:
    if expected_col.server_default is None:
        return None
    arg = getattr(expected_col.server_default, "arg", expected_col.server_default)
    if hasattr(arg, "compile"):
        return str(arg.compile(dialect=connection.dialect))
    raw = str(arg)
    return raw if raw.startswith("'") else f"'{raw}'"


def _pg_default_matches(actual_default: str | None, expected_col: sa.Column) -> bool:
    if expected_col.server_default is None:
        return True
    if actual_default is None:
        return False
    norm_actual = str(actual_default).strip().lower().strip("()")
    arg = getattr(expected_col.server_default, "arg", expected_col.server_default)
    class_name = type(arg).__name__.lower()
    if "false" in class_name:
        return norm_actual in {"false", "0", "'0'", "'false'::boolean", "false::boolean"}
    if "true" in class_name:
        return norm_actual in {"true", "1", "'1'", "'true'::boolean", "true::boolean"}
    expected_text = str(getattr(arg, "text", arg)).strip().strip("'").lower()
    return expected_text in norm_actual


def inspect_schema_discrepancies(connection, metadata=Base.metadata) -> dict[str, list[dict[str, object]]]:
    """Compare live schema against SQLAlchemy Base.metadata without modifying anything."""
    inspector = sa.inspect(connection)
    dialect_name = connection.dialect.name
    report: dict[str, list[dict[str, object]]] = {
        "missing_tables": [],
        "missing_columns": [],
        "missing_indexes": [],
        "missing_unique_constraints": [],
        "missing_foreign_keys": [],
        "missing_check_constraints": [],
        "incompatible_objects": [],
    }

    for table in metadata.sorted_tables:
        if not inspector.has_table(table.name):
            report["missing_tables"].append({"table": table.name})
            continue

        existing_cols = {col["name"]: col for col in inspector.get_columns(table.name)}
        for col in table.columns:
            if col.name not in existing_cols:
                report["missing_columns"].append({
                    "table": table.name,
                    "column": col.name,
                    "nullable": bool(col.nullable),
                })
                continue

            actual = existing_cols[col.name]
            exp_fam = _expected_type_family(col.type)
            act_fam = _actual_type_family(actual["type"], dialect_name)
            compatible_pair = {exp_fam, act_fam} == {"text", "string"} and exp_fam == "text"
            if exp_fam != act_fam and not compatible_pair:
                report["incompatible_objects"].append({
                    "kind": "column_type",
                    "table": table.name,
                    "column": col.name,
                    "expected": str(col.type),
                    "actual": str(actual["type"]),
                })
            elif exp_fam == "string" and getattr(col.type, "length", None):
                actual_len = getattr(actual["type"], "length", None)
                if actual_len is not None and actual_len < col.type.length:
                    report["incompatible_objects"].append({
                        "kind": "column_length",
                        "table": table.name,
                        "column": col.name,
                        "expected_min_length": col.type.length,
                        "actual_length": actual_len,
                    })
            elif exp_fam == "numeric" and isinstance(actual["type"], sa.Numeric):
                exp_p = getattr(col.type, "precision", None)
                exp_s = getattr(col.type, "scale", None)
                act_p = getattr(actual["type"], "precision", None)
                act_s = getattr(actual["type"], "scale", None)
                if (exp_p and act_p and act_p < exp_p) or (exp_s is not None and act_s is not None and act_s != exp_s):
                    report["incompatible_objects"].append({
                        "kind": "numeric_precision",
                        "table": table.name,
                        "column": col.name,
                        "expected": f"NUMERIC({exp_p},{exp_s})",
                        "actual": f"NUMERIC({act_p},{act_s})",
                    })
            elif exp_fam == "datetime" and dialect_name == "postgresql":
                if getattr(col.type, "timezone", False) and not getattr(actual["type"], "timezone", False):
                    report["incompatible_objects"].append({
                        "kind": "column_timezone",
                        "table": table.name,
                        "column": col.name,
                        "expected": "TIMESTAMP WITH TIME ZONE",
                        "actual": str(actual["type"]),
                    })

            if bool(actual.get("nullable")) != bool(col.nullable):
                if not (dialect_name == "sqlite" and col.primary_key):
                    report["incompatible_objects"].append({
                        "kind": "column_nullability",
                        "table": table.name,
                        "column": col.name,
                        "expected_nullable": bool(col.nullable),
                        "actual_nullable": bool(actual.get("nullable")),
                    })

            if col.server_default is not None and not _pg_default_matches(actual.get("default"), col):
                report["incompatible_objects"].append({
                    "kind": "column_server_default",
                    "table": table.name,
                    "column": col.name,
                    "expected": str(getattr(col.server_default, "arg", col.server_default)),
                    "actual": actual.get("default"),
                })

        existing_indexes = {idx["name"]: idx for idx in inspector.get_indexes(table.name) if idx.get("name")}
        for idx in sorted(table.indexes, key=lambda item: item.name):
            expected_cols = [c.name for c in idx.columns]
            if idx.name in existing_indexes:
                found = existing_indexes[idx.name]
                if list(found.get("column_names") or []) != expected_cols or bool(found.get("unique")) != bool(idx.unique):
                    report["incompatible_objects"].append({
                        "kind": "index_definition",
                        "table": table.name,
                        "index": idx.name,
                        "expected_columns": expected_cols,
                        "expected_unique": bool(idx.unique),
                        "actual_columns": found.get("column_names"),
                        "actual_unique": bool(found.get("unique")),
                    })
            else:
                report["missing_indexes"].append({
                    "table": table.name,
                    "index": idx.name,
                    "columns": expected_cols,
                    "unique": bool(idx.unique),
                })

        existing_unique_sets = {
            tuple(uc["column_names"])
            for uc in inspector.get_unique_constraints(table.name)
            if uc.get("column_names")
        } | {
            tuple(idx["column_names"])
            for idx in inspector.get_indexes(table.name)
            if idx.get("unique") and idx.get("column_names")
        }
        for constraint in table.constraints:
            if isinstance(constraint, sa.UniqueConstraint):
                cols_tuple = tuple(col.name for col in constraint.columns)
                if cols_tuple not in existing_unique_sets:
                    report["missing_unique_constraints"].append({
                        "table": table.name,
                        "columns": list(cols_tuple),
                    })

        existing_fk_sigs = {
            (
                tuple(fk.get("constrained_columns") or ()),
                fk.get("referred_table"),
                tuple(fk.get("referred_columns") or ()),
            )
            for fk in inspector.get_foreign_keys(table.name)
        }
        for constraint in table.constraints:
            if isinstance(constraint, sa.ForeignKeyConstraint):
                sig = (
                    tuple(constraint.column_keys),
                    constraint.referred_table.name,
                    tuple(elem.column.name for elem in constraint.elements),
                )
                if sig not in existing_fk_sigs:
                    report["missing_foreign_keys"].append({
                        "table": table.name,
                        "name": constraint.name or f"fk_{table.name}_{'_'.join(sig[0])}",
                        "columns": list(sig[0]),
                        "referred_table": sig[1],
                        "referred_columns": list(sig[2]),
                    })

        existing_checks = inspector.get_check_constraints(table.name)
        existing_ck_names = {ck.get("name") for ck in existing_checks if ck.get("name")}
        existing_ck_sql = {_normalize_sql(ck.get("sqltext")) for ck in existing_checks if ck.get("sqltext")}
        for constraint in table.constraints:
            if isinstance(constraint, sa.CheckConstraint) and constraint.name:
                norm_sql = _normalize_sql(str(constraint.sqltext))
                has_pg_ck = _pg_constraint_exists(connection, table.name, constraint.name, "c")
                if not has_pg_ck and constraint.name not in existing_ck_names and norm_sql not in existing_ck_sql:
                    report["missing_check_constraints"].append({
                        "table": table.name,
                        "name": constraint.name,
                        "sqltext": str(constraint.sqltext),
                    })

    return report


def _add_column_if_missing(connection, table: sa.Table, col: sa.Column, *, nullable_override: bool | None = None) -> None:
    prep = connection.dialect.identifier_preparer
    sd_arg = (
        col.server_default.arg
        if col.server_default is not None and (nullable_override is None or not nullable_override)
        else None
    )
    if connection.dialect.name == "postgresql":
        temp_col = sa.Column(
            col.name,
            col.type,
            nullable=col.nullable if nullable_override is None else nullable_override,
            server_default=sd_arg,
        )
        # Attach temporarily only via CreateColumn standalone compile.
        col_sql = str(CreateColumn(temp_col).compile(dialect=connection.dialect))
        connection.execute(sa.text(f"ALTER TABLE {prep.quote(table.name)} ADD COLUMN IF NOT EXISTS {col_sql}"))
        return

    existing_cols = {item["name"] for item in sa.inspect(connection).get_columns(table.name)}
    if col.name not in existing_cols:
        op.add_column(
            table.name,
            sa.Column(
                col.name,
                col.type,
                nullable=col.nullable if nullable_override is None else nullable_override,
                server_default=sd_arg,
            ),
        )


def _enforce_not_null(connection, table_name: str, col: sa.Column) -> None:
    if connection.dialect.name == "postgresql":
        prep = connection.dialect.identifier_preparer
        sql_default = _compile_sql_default(connection, col)
        if sql_default is not None:
            connection.execute(
                sa.text(f"ALTER TABLE {prep.quote(table_name)} ALTER COLUMN {prep.quote(col.name)} SET DEFAULT {sql_default}")
            )
        connection.execute(
            sa.text(f"ALTER TABLE {prep.quote(table_name)} ALTER COLUMN {prep.quote(col.name)} SET NOT NULL")
        )
    else:
        alter_kwargs: dict[str, object] = {"existing_type": col.type, "nullable": False}
        if col.server_default is not None:
            alter_kwargs["server_default"] = col.server_default.arg
        with op.batch_alter_table(table_name) as batch:
            batch.alter_column(col.name, **alter_kwargs)


def _backfill_derived_column(connection, table_name: str, col_name: str) -> None:
    if (table_name, col_name) == ("cars", "public_id"):
        rows = connection.execute(sa.text("SELECT id FROM cars WHERE public_id IS NULL")).all()
        for (car_id,) in rows:
            connection.execute(
                sa.text("UPDATE cars SET public_id = :pid WHERE id = :id"),
                {"pid": str(uuid4()), "id": car_id},
            )
    elif (table_name, col_name) == ("bookings", "public_access_expires_at"):
        rows = connection.execute(
            sa.text("SELECT id, created_at, return_datetime FROM bookings WHERE public_access_expires_at IS NULL")
        ).all()
        for booking_id, created_at, return_datetime in rows:
            expiry = max(_as_utc(created_at) + timedelta(days=90), _as_utc(return_datetime) + timedelta(days=30))
            connection.execute(
                sa.text("UPDATE bookings SET public_access_expires_at = :expiry WHERE id = :id"),
                {"expiry": expiry, "id": booking_id},
            )
    elif table_name == "bookings" and col_name in {
        "daily_rate_snapshot",
        "rental_duration_minutes",
        "extra_charges_snapshot",
        "discount_snapshot",
        "security_deposit_snapshot",
        "final_total_snapshot",
    }:
        prep = connection.dialect.identifier_preparer
        rows = connection.execute(
            sa.text(
                "SELECT b.id, b.pickup_datetime, b.return_datetime, b.rental_amount_estimate, "
                "c.price_per_day, c.security_deposit "
                f"FROM bookings b JOIN cars c ON c.id = b.car_id WHERE b.{prep.quote(col_name)} IS NULL"
            )
        ).all()
        for booking_id, pickup, returns, estimate, daily, deposit in rows:
            duration = max(0, int((_as_utc(returns) - _as_utc(pickup)).total_seconds() // 60))
            est_dec = Decimal(str(estimate))
            daily_dec = Decimal(str(daily))
            dep_dec = Decimal(str(deposit)) if deposit is not None else Decimal("0.00")
            value_map = {
                "daily_rate_snapshot": str(daily_dec),
                "rental_duration_minutes": duration,
                "extra_charges_snapshot": "0.00",
                "discount_snapshot": "0.00",
                "security_deposit_snapshot": str(dep_dec),
                "final_total_snapshot": str(est_dec + dep_dec),
            }
            connection.execute(
                sa.text(f"UPDATE bookings SET {prep.quote(col_name)} = :val WHERE id = :id"),
                {"val": value_map[col_name], "id": booking_id},
            )


def upgrade() -> None:
    connection = op.get_bind()
    prep = connection.dialect.identifier_preparer

    initial_report = inspect_schema_discrepancies(connection, Base.metadata)
    for issue in initial_report["incompatible_objects"]:
        msg = f"Schema compatibility notice (preserved without automatic overwrite): {issue}"
        logger.warning(msg)
        warnings.warn(msg, stacklevel=2)

    # 1. Create any missing tables idempotently in topological dependency order.
    for table in Base.metadata.sorted_tables:
        if not sa.inspect(connection).has_table(table.name):
            ddl = str(CreateTable(table, if_not_exists=True).compile(dialect=connection.dialect)).strip()
            connection.execute(sa.text(ddl))
            for idx in sorted(table.indexes, key=lambda item: item.name):
                idx_ddl = str(CreateIndex(idx, if_not_exists=True).compile(dialect=connection.dialect)).strip()
                connection.execute(sa.text(idx_ddl))

    # 2. Add missing columns to existing tables without overwriting existing data.
    inspector = sa.inspect(connection)
    for table in Base.metadata.sorted_tables:
        existing_cols = {col["name"] for col in inspector.get_columns(table.name)}
        missing = [col for col in table.columns if col.name not in existing_cols]
        if not missing:
            continue

        row_count = connection.execute(sa.text(f"SELECT COUNT(*) FROM {prep.quote(table.name)}")).scalar() or 0
        for col in missing:
            key = (table.name, col.name)
            if col.nullable or row_count == 0:
                _add_column_if_missing(connection, table, col)
                continue

            if key in _SAFE_NONNULL_EMPTY_OR_SYSTEM_DEFAULTS:
                sql_default, py_default = _SAFE_NONNULL_EMPTY_OR_SYSTEM_DEFAULTS[key]
                _add_column_if_missing(connection, table, col, nullable_override=True)
                connection.execute(
                    sa.text(f"UPDATE {prep.quote(table.name)} SET {prep.quote(col.name)} = :val WHERE {prep.quote(col.name)} IS NULL"),
                    {"val": py_default},
                )
                _enforce_not_null(connection, table.name, col)
            elif key in _DERIVED_BACKFILL_COLUMNS:
                _add_column_if_missing(connection, table, col, nullable_override=True)
                _backfill_derived_column(connection, table.name, col.name)
                remaining_null = connection.execute(
                    sa.text(f"SELECT COUNT(*) FROM {prep.quote(table.name)} WHERE {prep.quote(col.name)} IS NULL")
                ).scalar() or 0
                if remaining_null > 0:
                    raise RuntimeError(
                        f"Cannot enforce NOT NULL on {table.name}.{col.name}: {remaining_null} rows could not be deterministically backfilled."
                    )
                _enforce_not_null(connection, table.name, col)
            else:
                raise RuntimeError(
                    f"Refusing to invent data for missing NOT NULL business-critical column "
                    f"'{table.name}.{col.name}' on populated table ({row_count} existing rows)."
                )

    # 3. Ensure all expected indexes exist (skip existing, warn on name/shape conflicts).
    inspector = sa.inspect(connection)
    for table in Base.metadata.sorted_tables:
        existing_indexes = {idx["name"]: idx for idx in inspector.get_indexes(table.name) if idx.get("name")}
        for idx in sorted(table.indexes, key=lambda item: item.name):
            expected_cols = [c.name for c in idx.columns]
            if idx.name in existing_indexes:
                continue
            if idx.unique:
                cols_sql = ", ".join(prep.quote(c) for c in expected_cols)
                not_null_filter = " AND ".join(f"{prep.quote(c)} IS NOT NULL" for c in expected_cols)
                dup = connection.execute(
                    sa.text(
                        f"SELECT 1 FROM {prep.quote(table.name)} WHERE {not_null_filter} "
                        f"GROUP BY {cols_sql} HAVING COUNT(*) > 1 LIMIT 1"
                    )
                ).first()
                if dup:
                    raise RuntimeError(
                        f"Cannot create unique index '{idx.name}' on '{table.name} ({', '.join(expected_cols)})': duplicate values exist."
                    )
            idx_ddl = str(CreateIndex(idx, if_not_exists=True).compile(dialect=connection.dialect)).strip()
            connection.execute(sa.text(idx_ddl))

    # 4. Ensure model-declared unique constraints have backing uniqueness.
    inspector = sa.inspect(connection)
    for table in Base.metadata.sorted_tables:
        unique_sets = {
            tuple(uc["column_names"])
            for uc in inspector.get_unique_constraints(table.name)
            if uc.get("column_names")
        } | {
            tuple(idx["column_names"])
            for idx in inspector.get_indexes(table.name)
            if idx.get("unique") and idx.get("column_names")
        }
        for constraint in table.constraints:
            if isinstance(constraint, sa.UniqueConstraint):
                cols_tuple = tuple(c.name for c in constraint.columns)
                if cols_tuple in unique_sets:
                    continue
                cols_sql = ", ".join(prep.quote(c) for c in cols_tuple)
                not_null_filter = " AND ".join(f"{prep.quote(c)} IS NOT NULL" for c in cols_tuple)
                dup = connection.execute(
                    sa.text(
                        f"SELECT 1 FROM {prep.quote(table.name)} WHERE {not_null_filter} "
                        f"GROUP BY {cols_sql} HAVING COUNT(*) > 1 LIMIT 1"
                    )
                ).first()
                if dup:
                    raise RuntimeError(
                        f"Cannot add unique constraint on '{table.name} ({', '.join(cols_tuple)})': duplicate values exist."
                    )
                uq_name = constraint.name or f"uq_{table.name}_{'_'.join(cols_tuple)}"
                if connection.dialect.name == "postgresql":
                    if not _pg_constraint_exists(connection, table.name, uq_name, "u"):
                        connection.execute(
                            sa.text(f"ALTER TABLE {prep.quote(table.name)} ADD CONSTRAINT {prep.quote(uq_name)} UNIQUE ({cols_sql})")
                        )
                else:
                    connection.execute(
                        sa.text(f"CREATE UNIQUE INDEX IF NOT EXISTS {prep.quote(uq_name)} ON {prep.quote(table.name)} ({cols_sql})")
                    )

    # 5. Ensure missing foreign keys exist without touching existing constraints.
    inspector = sa.inspect(connection)
    for table in Base.metadata.sorted_tables:
        existing_fk_sigs = {
            (
                tuple(fk.get("constrained_columns") or ()),
                fk.get("referred_table"),
                tuple(fk.get("referred_columns") or ()),
            )
            for fk in inspector.get_foreign_keys(table.name)
        }
        for constraint in table.constraints:
            if not isinstance(constraint, sa.ForeignKeyConstraint):
                continue
            local_cols = tuple(constraint.column_keys)
            ref_table = constraint.referred_table.name
            ref_cols = tuple(elem.column.name for elem in constraint.elements)
            sig = (local_cols, ref_table, ref_cols)
            if sig in existing_fk_sigs:
                continue
            fk_name = constraint.name or f"fk_{table.name}_{'_'.join(local_cols)}"
            if _pg_constraint_exists(connection, table.name, fk_name, "f"):
                continue
            join_cond = " AND ".join(f"c.{prep.quote(lc)} = p.{prep.quote(rc)}" for lc, rc in zip(local_cols, ref_cols))
            not_null = " AND ".join(f"c.{prep.quote(lc)} IS NOT NULL" for lc in local_cols)
            missing_parent_check = f"p.{prep.quote(ref_cols[0])} IS NULL"
            orphan = connection.execute(
                sa.text(
                    f"SELECT 1 FROM {prep.quote(table.name)} c LEFT JOIN {prep.quote(ref_table)} p "
                    f"ON {join_cond} WHERE {not_null} AND {missing_parent_check} LIMIT 1"
                )
            ).first()
            if orphan:
                raise RuntimeError(
                    f"Cannot add foreign key '{fk_name}' on {table.name}({', '.join(local_cols)}) -> {ref_table}: orphan rows exist."
                )
            ondelete = constraint.ondelete
            if connection.dialect.name == "postgresql":
                op.create_foreign_key(fk_name, table.name, ref_table, list(local_cols), list(ref_cols), ondelete=ondelete)
            else:
                with op.batch_alter_table(table.name) as batch:
                    batch.create_foreign_key(fk_name, ref_table, list(local_cols), list(ref_cols), ondelete=ondelete)

    # 6. Ensure missing named check constraints exist after verifying row validity.
    inspector = sa.inspect(connection)
    for table in Base.metadata.sorted_tables:
        existing_checks = inspector.get_check_constraints(table.name)
        existing_ck_names = {ck.get("name") for ck in existing_checks if ck.get("name")}
        existing_ck_sql = {_normalize_sql(ck.get("sqltext")) for ck in existing_checks if ck.get("sqltext")}
        for constraint in table.constraints:
            if not isinstance(constraint, sa.CheckConstraint) or not constraint.name:
                continue
            sql_expr = str(constraint.sqltext)
            if _pg_constraint_exists(connection, table.name, constraint.name, "c"):
                continue
            if constraint.name in existing_ck_names or _normalize_sql(sql_expr) in existing_ck_sql:
                continue
            violation = connection.execute(
                sa.text(f"SELECT 1 FROM {prep.quote(table.name)} WHERE NOT ({sql_expr}) LIMIT 1")
            ).first()
            if violation:
                raise RuntimeError(
                    f"Cannot add check constraint '{constraint.name}' on '{table.name}': existing rows violate ({sql_expr})."
                )
            if connection.dialect.name == "postgresql":
                connection.execute(
                    sa.text(f"ALTER TABLE {prep.quote(table.name)} ADD CONSTRAINT {prep.quote(constraint.name)} CHECK ({sql_expr})")
                )
            else:
                with op.batch_alter_table(table.name) as batch:
                    batch.create_check_constraint(constraint.name, sql_expr)


def downgrade() -> None:
    raise NotImplementedError(
        "Forward-only schema reconciliation migration cannot be downgraded cleanly without risking data or constraint loss."
    )

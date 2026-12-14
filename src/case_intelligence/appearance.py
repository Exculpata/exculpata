"""Persist independent mode and accent choices, including the legacy theme upgrade."""
from importlib import resources

from .store_records import PrincipalPreferenceRecord

CHOICES = {"theme": ("dark", "light"), "accent": ("cyan", "green", "amber")}


def migrate_appearance(connection):
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        columns = {row[1] for row in connection.execute("PRAGMA table_info(workbench_principal_preference)")}
        if "accent" not in columns:
            sql = resources.files("case_intelligence").joinpath("migrations/sqlite/0043_appearance_accents.sql").read_text()
            for statement in sql.split(";"):
                if statement.strip():
                    connection.execute(statement)


def read_preference(workspace, principal_id):
    principal = workspace.get_principal(principal_id)
    with workspace._lock:
        row = workspace.connection.execute(
            "SELECT principal_id,theme,accent,updated_at FROM workbench_principal_preference WHERE principal_id=?",
            (principal.principal_id,),
        ).fetchone()
    return (PrincipalPreferenceRecord(**dict(row)) if row else
            PrincipalPreferenceRecord(principal.principal_id, "dark", principal.created_at))


def set_preference(workspace, principal_id, field, value):
    from .store_records import WorkspaceProblem
    selected = (value or "").strip().casefold()
    if field not in CHOICES or selected not in CHOICES[field]:
        raise WorkspaceProblem(f"Choose an available appearance {field}.")
    principal = workspace.get_principal(principal_id)
    with workspace._lock, workspace.connection:
        # Update only the selected field: changing mode never resets the accent,
        # and concurrent requests cannot overwrite the other preference.
        workspace.connection.execute(
            f"INSERT INTO workbench_principal_preference(principal_id,{field},updated_at) "
            f"VALUES (?,?,?) ON CONFLICT(principal_id) DO UPDATE SET {field}=excluded.{field},updated_at=excluded.updated_at",
            (principal.principal_id, selected, workspace._now()),
        )
        return read_preference(workspace, principal_id)

"""A generated take's row is deleted only with its post, persona or account (KRI-1866).

Deleting a `generated_media_operations` row queues its take folder for deletion (migration 0148).
The reference guard reads finished videos and library sources, not the post's Visuals, so a row
deleted while its Visual lives would take the Visual's file with it. Product code therefore
never deletes these rows itself: they go by cascade, together with the Visual. This scan fails
when new code under `app/` deletes them by SQL, by `delete(GeneratedMediaOperation)`, or by
`session.delete(...)` of a row read as one.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"
MODEL = "GeneratedMediaOperation"
RAW_DELETE = re.compile(r"\bDELETE\s+FROM\s+generated_media_operations\b", re.IGNORECASE)
# Each entry says why the rows it deletes have no live Visual.
ALLOWED = {
    # Clears the fake spend of its own runs, on a scratch database with storage in a folder.
    "cli/verify_cutaways.py",
}


def _names_model(node: ast.AST | None) -> bool:
    return node is not None and any(
        isinstance(child, ast.Name) and child.id == MODEL for child in ast.walk(node)
    )


def _operation_names(function: ast.AST) -> set[str]:
    """Names that hold an operation row in this function: a parameter annotated with the model,
    or a name assigned or iterated from an expression that names it."""
    names: set[str] = set()
    if isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
        arguments = function.args
        for argument in [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]:
            if _names_model(argument.annotation):
                names.add(argument.arg)
    for node in ast.walk(function):
        if isinstance(node, ast.Assign) and _names_model(node.value):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign) and (
            _names_model(node.annotation) or _names_model(node.value)
        ):
            targets = [node.target]
        elif isinstance(node, ast.For | ast.AsyncFor) and _names_model(node.iter):
            targets = [node.target]
        else:
            continue
        for target in targets:
            names.update(child.id for child in ast.walk(target) if isinstance(child, ast.Name))
    return names


def _deletes(call: ast.Call, operations: set[str]) -> bool:
    callee = call.func
    name = callee.attr if isinstance(callee, ast.Attribute) else getattr(callee, "id", "")
    if name != "delete":
        return False
    if isinstance(callee, ast.Attribute) and _names_model(callee.value):
        return True  # GeneratedMediaOperation.__table__.delete()
    first = call.args[0] if call.args else None
    return _names_model(first) or isinstance(first, ast.Name) and first.id in operations


def _deletions(source: str) -> list[int]:
    tree = ast.parse(source)
    found = {
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and RAW_DELETE.search(node.value)
        or isinstance(node, ast.Call)
        and _deletes(node, set())
    }
    for function in ast.walk(tree):
        if isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
            operations = _operation_names(function)
            found.update(
                node.lineno
                for node in ast.walk(function)
                if isinstance(node, ast.Call) and _deletes(node, operations)
            )
    return sorted(found)


def _scan() -> dict[str, list[int]]:
    found = {}
    for path in sorted(APP.rglob("*.py")):
        relative = path.relative_to(APP).as_posix()
        if relative.startswith("migrations/") or relative in ALLOWED:
            continue
        source = path.read_text()
        # A file that names neither the model nor its table deletes neither.
        if MODEL not in source and "generated_media_operations" not in source.lower():
            continue
        if lines := _deletions(source):
            found[relative] = lines
    return found


def test_operation_rows_are_only_deleted_with_their_post():
    assert _scan() == {}, "delete the post, persona or account instead: its Visuals go with it"


def test_every_allowed_file_still_deletes_operation_rows():
    """An entry that no longer deletes anything is removed, so the list stays short."""
    for relative in ALLOWED:
        assert _deletions((APP / relative).read_text()), relative


def test_the_scan_finds_each_way_of_deleting_a_row():
    deletions = """
from sqlalchemy import delete, text

async def by_core(db):
    await db.execute(delete(GeneratedMediaOperation).where(GeneratedMediaOperation.id == 1))

def by_table(db):
    db.execute(GeneratedMediaOperation.__table__.delete())

def by_sql(db):
    db.execute(text("delete from  generated_media_operations where id = :id"))

def by_parameter(db, operation: GeneratedMediaOperation | None):
    db.delete(operation)

async def by_lookup(db, operation_id):
    take = await db.get(GeneratedMediaOperation, operation_id)
    await db.delete(take)

def by_loop(db):
    for row in db.scalars(select(GeneratedMediaOperation)):
        db.delete(row)
"""
    assert len(_deletions(deletions)) == 6
    kept = """
def by_cascade(db, item, operation: GeneratedMediaOperation):
    db.delete(item)
    db.execute(update(GeneratedMediaOperation).values(state="failed"))
"""
    assert _deletions(kept) == []

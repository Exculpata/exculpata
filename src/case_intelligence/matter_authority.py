"""In-process matter capabilities, validated against the current control store.

A capability is an opaque reference, never a bearer string in an HTTP request,
file, job, or model argument. It is meaningful only with the issuing workspace.
Authorization remains the effective membership query on each admission.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Lock
from typing import Iterator
from weakref import WeakKeyDictionary, ref

from .store_records import MatterRecord


class AuthorizedMatterScope:
    __slots__ = ("__weakref__",)

    def __new__(cls):
        raise TypeError("Use authorize_matter with the authenticated principal.")

    def __reduce__(self):
        raise TypeError("A matter capability cannot be serialized.")


_grants = WeakKeyDictionary()
_grants_lock = Lock()
_transaction = ContextVar("matter_transaction", default=None)


def check_transaction_connection(connection: sqlite3.Connection | None = None) -> None:
    """Reject a second workspace connection in a protected unit of work."""
    active = _transaction.get()
    if active is not None and active is not connection:
        raise RuntimeError("Use the workspace connection bound to this transaction.")


def _current_matter(workspace, matter_id: str, actor_id: str) -> MatterRecord:
    # Never fall through to the store's internal unrestricted lookup for None.
    if type(matter_id) is not str or type(actor_id) is not str or not actor_id:
        raise PermissionError("Matter access unavailable.")
    check_transaction_connection(workspace.connection)
    try:
        return workspace.get_matter_by_id(matter_id, actor_id)
    except KeyError:
        raise PermissionError("Matter access unavailable.") from None


def authorize_matter(workspace, matter_id: str, actor_id: str) -> AuthorizedMatterScope:
    _current_matter(workspace, matter_id, actor_id)
    token = object.__new__(AuthorizedMatterScope)
    with _grants_lock:
        _grants[token] = ref(workspace), matter_id, actor_id
    return token


def require_scope(
    scope: AuthorizedMatterScope, workspace, matter_id: str, actor_id: str,
) -> MatterRecord:
    if type(scope) is not AuthorizedMatterScope:
        raise PermissionError("Matter access unavailable.")
    with _grants_lock:
        grant = _grants.get(scope)
    if not grant or grant[0]() is not workspace or grant[1:] != (matter_id, actor_id):
        raise PermissionError("Matter access unavailable.")
    return _current_matter(workspace, matter_id, actor_id)


def _preserve_boundary(operation, *_):
    if operation in {sqlite3.SQLITE_TRANSACTION, sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH}:
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


@contextmanager
def matter_unit_of_work(
    scope: AuthorizedMatterScope, workspace, matter_id: str, actor_id: str,
) -> Iterator[sqlite3.Connection]:
    """Own one short atomic write. Repositories must use the yielded connection.

    Never hold across an await, generation, processing, or external delivery.
    Refuse a nested commit, rollback, or database attachment by a collaborator.
    """
    check_transaction_connection()
    with workspace._lock:
        connection = workspace.connection
        if connection.in_transaction:
            raise RuntimeError("Cannot split a protected workspace transaction.")
        marker = _transaction.set(connection)
        try:
            with connection:
                connection.execute("BEGIN IMMEDIATE")
                connection.set_authorizer(_preserve_boundary)
                try:
                    require_scope(scope, workspace, matter_id, actor_id)
                    yield connection
                    require_scope(scope, workspace, matter_id, actor_id)
                finally:
                    connection.set_authorizer(None)
        finally:
            _transaction.reset(marker)

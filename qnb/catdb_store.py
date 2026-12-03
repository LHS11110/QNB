"""Where categorical database instances are materialized: the entry point the app uses.

The store is MySQL (``QNB_PERSISTENCE=mysql``), on the same side as the app database (see
dbbackend): each account and declared ``database <name>`` owns one MySQL database
``qnb_<account>_<name>``, and :mod:`qnb.catdb_mysql` builds the tables, the ``$violations`` view and
the catalog inside it. This module picks the connection URL and hands out per-account sessions.
"""
from __future__ import annotations

import os


class StoreError(Exception):
    pass


def dsn():
    """The categorical databases live on the same MySQL backend as the app database.

    Without an active backend (tools, tests): ``QNB_CATDB_URL``."""
    from . import dbbackend
    backend = dbbackend.active()
    if backend is not None:
        return backend.catdb_dsn
    return os.environ.get("QNB_CATDB_URL", "").strip()


def configured():
    return bool(dsn())


def Session(owner, url=None):  # noqa: N802 - kept as the constructor-like name callers use
    """The account's store (see :class:`qnb.catdb_mysql.Session`)."""
    from . import catdb_mysql
    return catdb_mysql.Session(owner, url)


def session_for(owner):
    """Return the account's store session, or None when no categorical database is designated."""
    return Session(owner) if configured() else None

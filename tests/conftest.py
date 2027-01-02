# -*- coding: utf-8 -*-
import atexit
import os
import pkgutil
import shutil
import tempfile
from contextlib import contextmanager
from importlib.metadata import distributions
from pathlib import Path

import pytest

os.environ.setdefault("BAZARR_VERSION", "v0.0.0-test")
os.environ.setdefault("SZ_USER_AGENT", "pytest")
os.environ["NO_CLI"] = "true"

# Reuse Bazarr's normal import bootstrap instead of maintaining a test-only
# sys.path setup in parallel.
import bazarr.app.libs  # noqa: F401

# Tests never read or write the developer's configuration and database. Each session gets its own data directory,
# created by the first process and inherited by the pytest-xdist workers.
if "BAZARR_TEST_DATA_DIR" not in os.environ:
    os.environ["BAZARR_TEST_DATA_DIR"] = tempfile.mkdtemp(prefix="bazarr-tests-")
    atexit.register(shutil.rmtree, os.environ["BAZARR_TEST_DATA_DIR"], ignore_errors=True)
TEST_DATA_DIR = os.environ["BAZARR_TEST_DATA_DIR"]

# The application imports the arguments under both names, which are two module objects.
from app.get_args import args  # noqa: E402
from bazarr.app.get_args import args as prefixed_args  # noqa: E402

args.config_dir = prefixed_args.config_dir = TEST_DATA_DIR

from sqlalchemy import create_engine, event
from sqlalchemy.pool import StaticPool
from sqlalchemy.orm import Session

PROJECT_ROOT = Path(__file__).resolve().parents[1]

pytest_plugins = ("tests.bazarr.wanted_search_fixtures",)



def pytest_configure(config):
    """Tests import bazarr modules directly, skipping the startup code that normally creates the
    database directory and schema. Do the minimum of it here so the suite also runs from a fresh
    checkout (e.g. CI).

    Each pytest-xdist worker runs this hook, and every worker shares the same data directory, binaries
    and config file. The bootstrap runs under an exclusive lock so the workers do not create the schema,
    download binaries or write the config file at the same time."""
    data_dir = TEST_DATA_DIR
    os.makedirs(os.path.join(data_dir, "db"), exist_ok=True)

    with _bootstrap_lock(data_dir):
        _bootstrap()


@contextmanager
def _bootstrap_lock(data_dir):
    """Hold an exclusive advisory lock on a file in the data directory while the block runs.

    Falls back to no locking where fcntl is unavailable (Windows); the bootstrap then runs unserialized there.
    """
    try:
        import fcntl
    except ImportError:
        yield
        return

    with open(os.path.join(data_dir, ".test-bootstrap.lock"), "w") as lock_file:
        fcntl.flock(lock_file, fcntl.LOCK_EX)
        yield


def _bootstrap():
    """Create the schema, seed languages and import ``init`` so its import-time side effects (database
    migrations, binary setup, config writes) happen once, inside the bootstrap lock."""
    from app.database import database, engine, metadata

    metadata.create_all(engine)

    from languages.get_languages import load_language_in_db

    load_language_in_db()
    database.commit()

    import init  # noqa: F401


def pytest_report_header(config):
    conflicting_packages = _get_conflicting("libs")
    if conflicting_packages:
        return f"Conflicting packages detected:\n{conflicting_packages}"


def _get_conflicting(path):
    libs_packages = []
    for _, package_name, _ in pkgutil.iter_modules([str(PROJECT_ROOT / path)]):
        libs_packages.append(package_name)

    installed_packages = distributions()
    package_names = [package.metadata["Name"].lower() for package in installed_packages if package.metadata.get("Name")]
    unique_package_names = set(package_names)

    conflicting = []
    for installed in unique_package_names:
        if installed in libs_packages:
            conflicting.append(installed)

    return conflicting


@pytest.fixture(scope="session")
def transactional_engine():
    engine = _create_transactional_engine()
    try:
        yield engine
    finally:
        engine.dispose()


def _create_transactional_engine():
    engine = create_engine(
        "sqlite://",
        future=True,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine, "connect")
    def disable_driver_transaction_control(connection, _record):
        connection.isolation_level = None

    @event.listens_for(engine, "begin")
    def begin_sqlite_transaction(connection):
        connection.exec_driver_sql("BEGIN")

    return engine


@pytest.fixture
def transactional_connection(transactional_engine):
    connection = transactional_engine.connect()
    transaction = connection.begin()
    try:
        yield connection
    finally:
        if transaction.is_active:
            transaction.rollback()
        connection.close()


@pytest.fixture
def transactional_session(transactional_connection):
    session = Session(
        bind=transactional_connection,
        future=True,
        join_transaction_mode="create_savepoint",
    )

    try:
        yield session
    finally:
        session.close()

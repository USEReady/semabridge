"""
Pytest fixtures for semabridge tests.

Provides reusable test data and mock objects for unit testing.
"""

import json
import os
import sys
import tempfile
from pathlib import Path

import pytest

# Tests are hermetic by default: no .env is loaded (a developer's .env holds
# real Fabric/Snowflake credentials and demo/mock switches such as
# SEMABRIDGE_MOCK_PARITY, which silently changed what tests exercised and
# sent real logins to login.microsoftonline.com). SEMABRIDGE_DISABLE_DOTENV
# is honoured by every .env loader in src/ and must be set before semabridge
# is imported. Live tests (SEMABRIDGE_LIVE_TESTS=1) load .env as before.
LIVE_TESTS_ENABLED = os.environ.get("SEMABRIDGE_LIVE_TESTS", "").strip().lower() in ("1", "true", "yes", "on")
LIVE_DB_ENABLED = os.environ.get("SEMABRIDGE_LIVE_DB", "").strip().lower() in ("1", "true", "yes", "on")
_worker_id = os.environ.get("PYTEST_XDIST_WORKER", str(os.getpid()))
_WORKER_SQLITE_URL = f"sqlite:///file:mem_{_worker_id}?mode=memory&cache=shared&uri=true"

if LIVE_TESTS_ENABLED:
    try:
        from dotenv import load_dotenv
        load_dotenv(Path(__file__).parent.parent / ".env", override=False)
    except ImportError:
        pass  # python-dotenv not installed; rely on shell environment
else:
    os.environ["SEMABRIDGE_DISABLE_DOTENV"] = "1"
    # The API test clients run without a login; auth tests set it explicitly.
    os.environ.setdefault("AUTH_ENABLED", "false")

# Keep tests on isolated in-memory SQLite even when SEMABRIDGE_LIVE_TESTS=1 loads .env,
# unless SEMABRIDGE_LIVE_DB=1 is explicitly requested.
if not LIVE_DB_ENABLED:
    os.environ["SEMABRIDGE_DATABASE_URL"] = _WORKER_SQLITE_URL
    os.environ["SEMABRIDGE_DB_BACKEND"] = "orm"
else:
    os.environ.setdefault("SEMABRIDGE_DATABASE_URL", _WORKER_SQLITE_URL)
    os.environ.setdefault("SEMABRIDGE_DB_BACKEND", "orm")

# Add src directory to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from semabridge.formats.sml.models import (
    SMLModel, SMLDataset, SMLColumn, SMLMetric, SMLRelationship,
    DataType, AggregationType, Cardinality
)


if not LIVE_TESTS_ENABLED:
    # pydantic-settings classes read ./.env themselves (env_file=".env");
    # point them at no file so running from a checkout that has a .env stays
    # hermetic too.
    try:
        from pydantic_settings import BaseSettings as _BaseSettings
        import semabridge.core.settings as _settings_module

        for _obj in vars(_settings_module).values():
            if isinstance(_obj, type) and issubclass(_obj, _BaseSettings) and _obj is not _BaseSettings:
                if _obj.model_config.get("env_file"):
                    _obj.model_config["env_file"] = None
    except Exception:  # pragma: no cover - settings import problems surface in tests
        pass


def _check_pbixray_support() -> tuple[bool, str]:
    """Check once whether pbixray and its native extensions are loadable."""
    try:
        import pbixray
        from pbixray import PBIXRay
        import pbixray.core
        return True, ""
    except Exception as exc:
        return False, f"pbixray native decoder is unavailable or blocked by Application Control ({exc})"


PBIXRAY_AVAILABLE, PBIXRAY_SKIP_REASON = _check_pbixray_support()


def pytest_collection_modifyitems(config: pytest.Config, items: list) -> None:
    """Skip ``live`` tests (real Fabric / Snowflake / login.microsoftonline.com)
    unless SEMABRIDGE_LIVE_TESTS=1, and ``slow`` (wall-clock) tests unless
    SEMABRIDGE_SLOW_TESTS=1.

    Also skip pbixray-dependent tests when native extensions are blocked, except in CI.
    """
    run_slow = os.environ.get("SEMABRIDGE_SLOW_TESTS", "").strip().lower() in ("1", "true", "yes", "on")
    skip_live = pytest.mark.skip(reason="live service test: set SEMABRIDGE_LIVE_TESTS=1 to run")
    skip_slow = pytest.mark.skip(reason="wall-clock timing test: set SEMABRIDGE_SLOW_TESTS=1 to run")

    is_ci = (
        os.getenv("CI") == "true"
        or os.getenv("GITHUB_ACTIONS") == "true"
        or os.getenv("SEMABRIDGE_REQUIRE_REAL_PBIX") == "1"
    )
    skip_pbixray = pytest.mark.skip(reason=PBIXRAY_SKIP_REASON) if (not PBIXRAY_AVAILABLE and not is_ci) else None

    if LIVE_DB_ENABLED:
        live_items = []
        non_live_items = []
        for item in items:
            norm_id = item.nodeid.replace("\\", "/")
            if "live" in item.keywords or "/edge_catalogue/" in norm_id:
                live_items.append(item)
            else:
                non_live_items.append(item)
        if non_live_items:
            if not live_items:
                raise pytest.UsageError(
                    "SEMABRIDGE_LIVE_DB=1 refuses to collect non-live-gated tests "
                    "(DB isolation is disabled under SEMABRIDGE_LIVE_DB=1)."
                )
            items[:] = live_items
            config.hook.pytest_deselected(items=non_live_items)

    for item in items:
        if not LIVE_TESTS_ENABLED and "live" in item.keywords:
            item.add_marker(skip_live)
        if not run_slow and "slow" in item.keywords:
            item.add_marker(skip_slow)

        if skip_pbixray is not None:
            nodeid = item.nodeid.replace("\\", "/")
            if "test_calculated_table_relationships.py" in nodeid:
                if any(target in nodeid for target in (
                    "test_a_keep_legitimate_calculated_table_relationship",
                    "test_b_exclude_actual_auto_date_time_relationships",
                    "test_c_inferred_column_name_fallback",
                    "test_d_missing_endpoint_diagnostic",
                )):
                    item.add_marker(skip_pbixray)
            elif "test_local_pbix_connector.py" in nodeid:
                item.add_marker(skip_pbixray)
            elif "pbixray" in item.keywords:
                item.add_marker(skip_pbixray)


def pytest_addoption(parser: pytest.Parser) -> None:
    """Register the ``--db-url`` CLI option.

    Allows running the test suite against any supported database dialect::

        pytest tests/ --db-url postgresql://user:pass@localhost/testdb
        pytest tests/ --db-url duckdb:///./test.db
        pytest tests/                     # defaults to SQLite in-memory
    """
    try:
        parser.addoption(
            "--db-url",
            action="store",
            default=None,
            help=(
                "SQLAlchemy connection URL for tests. "
                "Defaults to sqlite:///file::memory:?cache=shared&uri=true"
            ),
        )
    except ValueError:
        pass  # already registered by another conftest


def pytest_configure(config: pytest.Config) -> None:
    """Ensure pytest cache basetemp directory exists on clean checkouts."""
    Path(".pytest_cache/temp").mkdir(parents=True, exist_ok=True)

# -----------------------------------------------------------------------------
# Database environment — force in-memory SQLite for all tests
# -----------------------------------------------------------------------------

@pytest.fixture(autouse=True, scope="session")
def _set_test_database_env(request: pytest.FixtureRequest):
    """Override SEMABRIDGE_DATABASE_URL to in-memory SQLite for the test session.

    The URL can be overridden via ``pytest --db-url <url>`` to run the full
    suite against PostgreSQL, MySQL, or a persistent DuckDB file.
    """
    import os
    import sqlite3

    cli_url: str | None = request.config.getoption("--db-url", default=None)
    if cli_url:
        test_url = cli_url
    elif LIVE_DB_ENABLED:
        test_url = os.environ.get("SEMABRIDGE_DATABASE_URL") or _WORKER_SQLITE_URL
    else:
        test_url = _WORKER_SQLITE_URL

    _old_url = os.environ.get("SEMABRIDGE_DATABASE_URL")
    _old_backend = os.environ.get("SEMABRIDGE_DB_BACKEND")

    os.environ["SEMABRIDGE_DATABASE_URL"] = test_url
    os.environ["SEMABRIDGE_DB_BACKEND"] = "orm"

    # For shared in-memory SQLite, keep a connection alive for the entire session
    # so tables are never destroyed when individual test engines are disposed.
    keepalive_conn = None
    if "sqlite" in test_url and ("mode=memory" in test_url or ":memory:" in test_url):
        try:
            uri_part = test_url.replace("sqlite:///", "")
            keepalive_conn = sqlite3.connect(uri_part, uri=True)
        except Exception:
            keepalive_conn = None

    # Clear cached engine and db_resolver so they pick up the new URL.
    try:
        from semabridge.repository.orm.session_factory import db_manager
        db_manager.reset()
    except Exception:
        pass
    try:
        from semabridge.repository.orm.session_factory import reset_engine
        reset_engine()
    except Exception:
        pass
    try:
        from semabridge.core.db_resolver import clear_db_config_cache
        clear_db_config_cache()
    except Exception:
        pass

    # Eagerly initialize all tables on the worker database
    try:
        from semabridge.repository.orm.session_factory import db_manager
        from semabridge.repository.orm.base import Base
        import semabridge.repository.orm
        engine = db_manager.get_engine(test_url)
        Base.metadata.create_all(bind=engine)
    except Exception:
        pass

    yield

    if keepalive_conn is not None:
        try:
            keepalive_conn.close()
        except Exception:
            pass

    # Restore original values
    if _old_url is not None:
        os.environ["SEMABRIDGE_DATABASE_URL"] = _old_url
    else:
        os.environ.pop("SEMABRIDGE_DATABASE_URL", None)
    if _old_backend is not None:
        os.environ["SEMABRIDGE_DB_BACKEND"] = _old_backend
    else:
        os.environ.pop("SEMABRIDGE_DB_BACKEND", None)

    try:
        from semabridge.repository.orm.session_factory import db_manager
        db_manager.reset()
    except Exception:
        pass
    try:
        from semabridge.repository.orm.session_factory import reset_engine
        reset_engine()
    except Exception:
        pass
    try:
        from semabridge.core.db_resolver import clear_db_config_cache
        clear_db_config_cache()
    except Exception:
        pass


@pytest.fixture(autouse=True)
def _guard_worker_database_not_leaked(request: pytest.FixtureRequest):
    """Guard against tests leaking database configuration or engines.

    Fails the test if, after it runs, the app's database no longer points at
    the worker's database (so a leak names the leaking test).
    """
    from semabridge.repository.orm.session_factory import db_manager

    expected_url = os.environ.get("SEMABRIDGE_DATABASE_URL")

    yield

    current_env_url = os.environ.get("SEMABRIDGE_DATABASE_URL")
    if current_env_url != expected_url:
        pytest.fail(
            f"Test '{request.node.nodeid}' leaked SEMABRIDGE_DATABASE_URL: "
            f"expected '{expected_url}', but found '{current_env_url}'."
        )

    current_engine_url = db_manager._current_url
    if current_engine_url is not None and current_engine_url != expected_url:
        pytest.fail(
            f"Test '{request.node.nodeid}' leaked db_manager._current_url: "
            f"expected '{expected_url}', but found '{current_engine_url}'."
        )




# -----------------------------------------------------------------------------
# Compat store isolation — force a throwaway path for all tests
# -----------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _isolate_compat_store(tmp_path):
    """Redirect the legacy project/run compat-store JSON to a per-test throwaway path
    and reset in-memory compat state so project metadata never leaks across tests.
    """
    import sys

    def _reset_compat_memory():
        ps = sys.modules.get("semabridge.api.services.project_shared")
        if ps is None:
            return
        for attr in (
            "_compat_projects",
            "_compat_project_configs",
            "_compat_project_runs",
            "_compat_project_snapshots",
            "_compat_snapshot_groups",
            "_compat_run_snapshots",
            "_compat_folders",
            "_compat_mappings",
            "_compat_project_schedules",
            "_compat_deleted_project_ids",
        ):
            obj = getattr(ps, attr, None)
            if hasattr(obj, "clear"):
                obj.clear()
        if hasattr(ps, "_compat_store_loaded"):
            ps._compat_store_loaded = False
        if hasattr(ps, "_compat_bootstrapped"):
            ps._compat_bootstrapped = False

    fake_path = tmp_path / ".semabridge_compat_store.json"

    _old = os.environ.get("SEMABRIDGE_COMPAT_STORE_PATH")
    os.environ["SEMABRIDGE_COMPAT_STORE_PATH"] = str(fake_path)
    _reset_compat_memory()

    yield fake_path

    _reset_compat_memory()
    if _old is not None:
        os.environ["SEMABRIDGE_COMPAT_STORE_PATH"] = _old
    else:
        os.environ.pop("SEMABRIDGE_COMPAT_STORE_PATH", None)


# -----------------------------------------------------------------------------
# Tier-5 translation cache isolation — fresh, in-memory-only cache per test
# -----------------------------------------------------------------------------

def _assert_test_database_session(session, fixture_name: str) -> None:
    """Abort loudly if a destructive test fixture is pointed at a non-test database."""
    if LIVE_DB_ENABLED:
        raise RuntimeError(
            f"{fixture_name} refused to run: SEMABRIDGE_LIVE_DB=1 is enabled."
        )
    from urllib.parse import unquote
    from sqlalchemy.engine import make_url

    bound_url = str(getattr(getattr(session, "bind", None), "url", "") or "")
    expected_url = os.environ.get("SEMABRIDGE_DATABASE_URL") or _WORKER_SQLITE_URL
    bound_unquoted = unquote(bound_url)
    is_mem_sqlite = (
        bound_unquoted.startswith("sqlite:///file:mem_")
        or bound_unquoted.startswith("sqlite:///file::memory:")
        or bound_unquoted in ("sqlite:///:memory:", "sqlite://")
    )
    b_u = make_url(bound_unquoted)
    e_u = make_url(unquote(expected_url))
    same_target = (
        b_u.drivername == e_u.drivername
        and unquote(str(b_u.database or "")) == unquote(str(e_u.database or ""))
        and dict(b_u.query) == dict(e_u.query)
    )
    if not is_mem_sqlite or not same_target:
        raise RuntimeError(
            f"{fixture_name} refused to delete rows on non-test database: "
            f"bound_url={bound_url!r}, expected={expected_url!r}."
        )


@pytest.fixture(autouse=True)
def _isolate_drift_introspection_cache():
    """Clear the drift introspection cache and (on test DBs only) shared-DB rows before/after every test.

    WARNING: This autouse fixture deletes rows from DriftEventRow, DriftBaselineRow,
    DriftLastCheckRow, SnapshotRow, and Project on every test setup and teardown.
    `_assert_test_database_session` is the ONLY thing standing between these
    DELETEs and a live database — keep its guard tests tight and never bypass it.
    """
    def _clean():
        try:
            from semabridge.governance.drift.introspection_cache import clear_cache
            clear_cache()
        except Exception:
            pass
        if LIVE_DB_ENABLED:
            return
        from semabridge.repository.orm.session_factory import db_manager
        from semabridge.repository.orm.models import (
            DriftEventRow,
            DriftBaselineRow,
            DriftLastCheckRow,
            SnapshotRow,
            Project,
        )
        with db_manager.get_session() as session:
            if getattr(session, "bind", None) is None:
                return
            _assert_test_database_session(session, "_isolate_drift_introspection_cache")
            session.query(DriftEventRow).delete()
            session.query(DriftBaselineRow).delete()
            session.query(DriftLastCheckRow).delete()
            session.query(SnapshotRow).delete()
            session.query(Project).delete()
            session.commit()

    _clean()
    yield
    _clean()


@pytest.fixture(autouse=True)
def _isolate_tier5_translation_cache():
    """Replace Tier5Service's shared, process-wide, persistent translation
    cache (dax_translation/tier5/cache.py's default_persistent_cache()
    singleton) with a fresh, in-memory-only instance before every test.

    Real regression this closes: two tests in the same module mocked
    DIFFERENT LLM responses for the IDENTICAL DAX+dialect+schema shape (one
    exercising the success path, one exercising a rejection path). Because
    every real call site (DaxTranslationService, converter/dax_translator.py,
    connectors/databricks_publisher.py) shares ONE cache instance by design
    -- correct for a real run, where reusing a validated translation across
    projects is the whole point -- the success test's cached result silently
    satisfied the rejection test's cache lookup before its own mock was ever
    consulted, and (before this fixture existed) the same pollution could
    leak into ~/.semabridge/tier5_translation_cache.jsonl, the real per-user
    file, across separate pytest invocations too.

    Function-scoped (not session-scoped, unlike _isolate_compat_store above)
    because the pollution here happens WITHIN a session, between sibling
    tests — session-scoped isolation from the real file alone isn't enough.
    """
    from semabridge.dax_translation.tier5 import cache as tier5_cache_module

    tier5_cache_module.reset_default_persistent_cache_for_tests(
        tier5_cache_module.Tier5TranslationCache()  # cache_file=None -> in-memory only, never touches disk
    )
    yield
    tier5_cache_module.reset_default_persistent_cache_for_tests(None)


@pytest.fixture(autouse=True)
def _isolate_dax_engine_disk_cache(tmp_path, monkeypatch):
    """converter/dax_engine.DaxTranslationCache reads and appends
    ./.dax_translation_cache.jsonl -- a (gitignored) file in the repo root. Tests
    rewrote it on every run and read back translations cached by earlier
    tests or runs (order dependence). Point it at a per-test file."""
    from semabridge.converter import dax_engine

    original_init = dax_engine.DaxTranslationCache.__init__
    per_test_file = str(tmp_path / ".dax_translation_cache.jsonl")

    def _init(self, cache_file=None):
        original_init(self, cache_file or per_test_file)

    monkeypatch.setattr(dax_engine.DaxTranslationCache, "__init__", _init)
    yield


# -----------------------------------------------------------------------------
# SML Model Fixtures
# -----------------------------------------------------------------------------

@pytest.fixture
def sample_column():
    """Create a sample SML column."""
    return SMLColumn(
        unique_name="REVENUE",
        label="Revenue",
        data_type=DataType.DECIMAL,
        description="Total revenue amount",
        is_key=False
    )


@pytest.fixture
def sample_dataset(sample_column):
    """Create a sample SML dataset with columns."""
    return SMLDataset(
        unique_name="FACT_SALES",
        label="Sales Fact Table",
        description="Contains sales transactions",
        source_table="FACT_SALES",
        is_fact=True,
        columns=[
            sample_column,
            SMLColumn(unique_name="CUSTOMER_ID", data_type=DataType.INTEGER, is_key=True),
            SMLColumn(unique_name="PRODUCT_ID", data_type=DataType.INTEGER),
            SMLColumn(unique_name="ORDER_DATE", data_type=DataType.DATE),
        ]
    )


@pytest.fixture
def sample_dimension_dataset():
    """Create a sample dimension dataset."""
    return SMLDataset(
        unique_name="DIM_CUSTOMER",
        label="Customer Dimension",
        is_fact=False,
        columns=[
            SMLColumn(unique_name="ID", data_type=DataType.INTEGER, is_key=True),
            SMLColumn(unique_name="NAME", data_type=DataType.STRING),
            SMLColumn(unique_name="CITY", data_type=DataType.STRING),
        ]
    )


@pytest.fixture
def sample_metric():
    """Create a sample SML metric."""
    return SMLMetric(
        unique_name="Total Revenue",
        label="Total Revenue",
        dataset="FACT_SALES",
        source_column="REVENUE",
        aggregation=AggregationType.SUM,
        description="Sum of all revenue"
    )


@pytest.fixture
def sample_relationship():
    """Create a sample SML relationship."""
    return SMLRelationship(
        unique_name="REL_FACT_SALES_CUSTOMER_ID__DIM_CUSTOMER_ID",
        from_dataset="FACT_SALES",
        from_columns=["CUSTOMER_ID"],
        to_dataset="DIM_CUSTOMER",
        to_columns=["ID"],
        cardinality=Cardinality.MANY_TO_ONE,
        is_active=True
    )


@pytest.fixture
def sample_sml_model(sample_dataset, sample_dimension_dataset, sample_metric, sample_relationship):
    """Create a complete sample SML model."""
    return SMLModel(
        unique_name="test_model",
        label="Test Semantic Model",
        description="A test model for unit testing",
        datasets=[sample_dataset, sample_dimension_dataset],
        metrics=[sample_metric],
        relationships=[sample_relationship]
    )


# -----------------------------------------------------------------------------
# TMSL Fixtures
# -----------------------------------------------------------------------------

@pytest.fixture
def sample_tmsl_json():
    """Create a sample TMSL JSON structure (Fabric model.bim format)."""
    return {
        "model": {
            "name": "SalesModel",
            "description": "Sales analytics model",
            "tables": [
                {
                    "name": "Sales",
                    "columns": [
                        {"name": "Revenue", "dataType": "double"},
                        {"name": "Quantity", "dataType": "int64"},
                        {"name": "CustomerID", "dataType": "int64"},
                    ],
                    "measures": [
                        {
                            "name": "Total Revenue",
                            "expression": "SUM([Revenue])",
                            "description": "Sum of revenue"
                        }
                    ]
                },
                {
                    "name": "Customer",
                    "columns": [
                        {"name": "ID", "dataType": "int64"},
                        {"name": "Name", "dataType": "string"},
                    ]
                }
            ],
            "relationships": [
                {
                    "name": "REL_SALES_CUSTOMERID__CUSTOMER_ID",
                    "fromTable": "Sales",
                    "fromColumn": "CustomerID",
                    "toTable": "Customer",
                    "toColumn": "ID",
                    "cardinality": "ManyToOne",
                    "isActive": True
                }
            ]
        }
    }


# -----------------------------------------------------------------------------
# DuckDB Fixtures
# -----------------------------------------------------------------------------

@pytest.fixture
def temp_db_path():
    """Create a temporary database file path.
    
    Note: We don't pre-create the file to avoid Windows file locking issues.
    DuckDB will create it on first connection.
    """
    import uuid
    import tempfile
    # Generate unique path without creating/opening the file
    temp_dir = tempfile.gettempdir()
    db_path = os.path.join(temp_dir, f"semabridge_test_{uuid.uuid4().hex}.db")
    yield db_path
    # Cleanup after test (may fail if still open, that's ok)
    try:
        # Give DuckDB time to release the file
        import time
        time.sleep(0.1)
        if os.path.exists(db_path):
            os.unlink(db_path)
        # Also try to remove WAL and other temp files
        for ext in ['.wal', '.tmp']:
            if os.path.exists(db_path + ext):
                os.unlink(db_path + ext)
    except OSError:
        pass  # File cleanup is best-effort


@pytest.fixture
def model_repository():
    """Create a ModelRepository backed by an in-memory SQLite database."""
    from semabridge.repository.model_repository import ModelRepository
    repo = ModelRepository(url_override="sqlite:///:memory:")
    yield repo


@pytest.fixture
def duckdb_manager(model_repository):
    """Backward-compat alias — yields a ModelRepository backed by in-memory SQLite."""
    yield model_repository


# -----------------------------------------------------------------------------
# DAX Translation Fixtures
# -----------------------------------------------------------------------------

@pytest.fixture
def dax_expressions():
    """Sample DAX expressions for testing translation."""
    return {
        # Tier 1: Direct aggregations
        "tier1_sum": "SUM([Revenue])",
        "tier1_avg": "AVERAGE([Quantity])",
        "tier1_count": "COUNT([OrderID])",
        "tier1_distinctcount": "DISTINCTCOUNT([CustomerID])",
        "tier1_min": "MIN([Price])",
        "tier1_max": "MAX([Price])",
        "tier1_with_table": "SUM('Sales'[Revenue])",
        
        # Tier 2: CALCULATE (partial support)
        "tier2_calculate": "CALCULATE(SUM([Revenue]), Product[Color] = \"Red\")",
        
        # Tier 3: Complex (no translation)
        "tier3_time_intel": "TOTALYTD(SUM([Revenue]), 'Date'[Date])",
        "tier3_iterator": "SUMX(Sales, Sales[Quantity] * Sales[Price])",
    }





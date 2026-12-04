"""PR #48 review, group 4 (BI-Truth): B1 exact decimals, B2 one normaliser for every
side, B3 dates by column meaning, B4 no silent string conversion, B5 safe files."""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from semabridge.ai.bi_truth import storage
from semabridge.ai.bi_truth.base import TableResult
from semabridge.ai.bi_truth.scoring import compare
from semabridge.ai.bi_truth.values import DATE, NUMBER, TIMESTAMP, ValueNormalizer, infer_kind, kind_of_type

N = ValueNormalizer()


def table(rows, cols=("dim", "value")):
    return TableResult(columns=list(cols), rows=[dict(zip(cols, r)) for r in rows], query="q")


# --- B1 / B2: decimals -------------------------------------------------------------------------------

def test_decimal_value_is_kept_exact_and_json_safe():
    out = N(table([(None, Decimal("1250.50"))], ("x", "value")), sliced=False, kind=None)
    assert out.rows == [{"x": None, "value": "1250.50"}]
    json.dumps(out.rows)                                          # storable as is


def test_decimal_total_matches_power_bi_number():
    ref = N(TableResult(columns=["value"], rows=[{"value": 1250.5}]), sliced=False, kind=None)
    sql = N(TableResult(columns=["value"], rows=[{"value": Decimal("1250.50")}]), sliced=False, kind=None)
    assert compare(ref, sql, sliced=False, candidate_label="the metric view")["outcome"] == "pass"


def test_decimal_breakdown_groups_match_numbers_from_any_source():
    ref = N(table([(1.5, 10), (2, 20)]), sliced=True, kind=NUMBER)                    # Power BI
    sql = N(table([(Decimal("1.50"), Decimal("10.0")), (Decimal("2.00"), 20)]), sliced=True, kind=NUMBER)
    genie = N(table([("1.5", "10"), ("2.0", "20")]), sliced=True, kind=NUMBER)        # Genie: text
    assert compare(ref, sql, sliced=True, candidate_label="sql")["outcome"] == "pass"
    assert compare(ref, genie, sliced=True, candidate_label="ai")["outcome"] == "pass"


# --- B3: dates by column meaning --------------------------------------------------------------------

def test_midnight_datetime_equals_date_only_for_a_date_column():
    pbi = table([(datetime(2024, 1, 1), 5), (datetime(2024, 1, 2), 7)])            # Power BI: DateTime
    sql = table([(date(2024, 1, 1), 5), (date(2024, 1, 2), 7)])
    genie = table([("2024-01-01T00:00:00.000Z", 5), ("2024-01-02", 7)])
    as_date = [N(t, sliced=True, kind=DATE) for t in (pbi, sql, genie)]
    assert compare(as_date[0], as_date[1], sliced=True, candidate_label="sql")["outcome"] == "pass"
    assert compare(as_date[0], as_date[2], sliced=True, candidate_label="ai")["outcome"] == "pass"


def test_timestamp_column_keeps_the_time():
    a = N(table([(datetime(2024, 1, 1, 0, 0), 1)]), sliced=True, kind=TIMESTAMP)
    b = N(table([(datetime(2024, 1, 1, 9, 30), 1)]), sliced=True, kind=TIMESTAMP)
    assert a.rows[0]["dim"] == "2024-01-01 00:00:00" and b.rows[0]["dim"] == "2024-01-01 09:30:00"
    assert compare(a, b, sliced=True, candidate_label="x")["outcome"] == "fail"


def test_date_column_with_a_real_time_is_not_collapsed():
    out = N(table([(datetime(2024, 1, 1, 9, 30), 1)]), sliced=True, kind=DATE)
    assert out.rows[0]["dim"] == "2024-01-01 09:30:00"


def test_timezone_is_normalised_to_utc():
    out = N(table([("2024-01-01T02:00:00+02:00", 1)]), sliced=True, kind=TIMESTAMP)
    assert out.rows[0]["dim"] == "2024-01-01 00:00:00"
    aware = N(table([(datetime(2024, 1, 1, 0, 0, tzinfo=timezone.utc), 1)]), sliced=True, kind=DATE)
    assert aware.rows[0]["dim"] == "2024-01-01"


def test_kind_from_type_name_and_from_typed_values():
    assert kind_of_type("DATE") == DATE and kind_of_type("TIMESTAMP_NTZ") == TIMESTAMP
    assert kind_of_type("DECIMAL(18,2)") == NUMBER and kind_of_type("") is None
    assert infer_kind(table([(None, 1), (date(2024, 1, 1), 2)])) == DATE
    assert N.kind_for({"dimension": {"type": "DATE"}}, None) == DATE
    assert N.kind_for({"dimension": {}}, table([(Decimal("1"), 1)])) == NUMBER


def test_text_groups_are_left_alone():
    out = N(table([("007", 1), ("7", 2)]), sliced=True, kind="text")
    assert [r["dim"] for r in out.rows] == ["007", "7"]                # never treated as numbers


# --- B4: unknown types are explicit errors ----------------------------------------------------------------

def test_unknown_value_type_is_an_error_not_a_string():
    class DotNetThing:
        pass

    out = N(table([("a", DotNetThing())]), sliced=True, kind="text", label="Power BI Desktop")
    assert out.error and "unsupported value type DotNetThing" in out.error and out.rows == []
    res = compare(out, table([("a", 1)]), sliced=True, candidate_label="x")
    assert res["outcome"] == "error"


def test_errors_and_missing_sides_pass_through():
    assert N(None, sliced=True, kind=None) is None
    err = TableResult(error="boom")
    assert N(err, sliced=True, kind=None) is err


# --- B5: storage -------------------------------------------------------------------------------------

def test_write_is_atomic_and_read_back(tmp_path):
    p = tmp_path / "s.json"
    storage.write_json(p, {"a": 1})
    assert storage.read_json(p, dict) == {"a": 1}
    assert [f.name for f in tmp_path.iterdir()] == ["s.json"]          # no temp files left


def test_failed_write_keeps_the_old_file(tmp_path, monkeypatch):
    p = tmp_path / "s.json"
    storage.write_json(p, {"a": 1})
    monkeypatch.setattr(storage.json, "dumps", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        storage.write_json(p, {"a": 2})
    assert json.loads(p.read_text()) == {"a": 1}
    assert [f.name for f in tmp_path.iterdir()] == ["s.json"]


def test_damaged_file_is_an_error_and_untouched(tmp_path):
    p = tmp_path / "s.json"
    p.write_text('{"cases": [', encoding="utf-8")
    with pytest.raises(storage.StoreDamaged) as exc:
        storage.read_json(p, dict)
    assert "damaged" in str(exc.value)
    assert p.read_text(encoding="utf-8") == '{"cases": ['                 # not replaced by "empty"
    assert (tmp_path / "s.json.damaged").exists()
    assert storage.read_json(tmp_path / "missing.json", lambda: {"x": []}) == {"x": []}


def test_lock_is_reentrant_and_serialises_threads(tmp_path):
    p = tmp_path / "c.json"
    storage.write_json(p, {"n": 0})

    def bump():
        for _ in range(20):
            with storage.transaction(p, lambda: {"n": 0}) as data:
                with storage.lock_for(p):                              # reentrant
                    data["n"] += 1

    threads = [threading.Thread(target=bump) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert storage.read_json(p, dict)["n"] == 100                         # no lost update
    assert not (tmp_path / "c.json.lock").exists()


def test_other_process_lock_is_respected_and_stale_one_taken_over(tmp_path, monkeypatch):
    p = tmp_path / "d.json"
    lock_file = tmp_path / "d.json.lock"
    lock_file.write_text("12345 0")                                       # someone else holds it
    monkeypatch.setattr(storage, "WAIT_FOR", 0.2)
    fresh = storage.FileLock(p)
    with pytest.raises(storage.StoreBusy):
        fresh.acquire()
    old = time.time() - storage.STALE_AFTER - 5
    os.utime(lock_file, (old, old))                                       # its holder crashed long ago
    with storage.FileLock(p):
        assert lock_file.exists()
    assert not lock_file.exists()


def test_run_history_is_kept_per_project():
    runs = [{"id": f"a{i}", "project_id": "A"} for i in range(60)] + [{"id": "b0", "project_id": "B"}]
    kept = storage.trim_runs(runs, 50)
    assert sum(1 for r in kept if r["project_id"] == "A") == 50 and any(r["id"] == "b0" for r in kept)


def test_suite_store_raises_on_damage_and_shares_one_lock(tmp_path, monkeypatch):
    from semabridge.ai import bi_truth_service as svc
    from semabridge.ai.bi_truth import suite

    path = tmp_path / "bi_truth_suite.json"
    monkeypatch.setattr(svc, "_suite_path", lambda: path)
    path.write_text("{oops", encoding="utf-8")
    with pytest.raises(storage.StoreDamaged):
        svc._load_suite()
    path.unlink()
    assert svc.suite_lock() is storage.lock_for(path)
    with suite.STORE_LOCK:
        with svc.suite_lock():                                            # the same lock: no deadlock
            pass
    for i in range(55):
        suite.save_run({"id": f"r{i}", "project_id": "A", "model_key": "m"})
    suite.save_run({"id": "other", "project_id": "B", "model_key": "m"})
    runs = svc._load_suite()["runs"]
    assert len([r for r in runs if r["project_id"] == "A"]) == 50 and runs[0]["id"] == "other"


def test_baselines_raise_on_damage(tmp_path, monkeypatch):
    from semabridge.ai.bi_truth import baselines

    path = tmp_path / "bi_truth_baselines.json"
    monkeypatch.setattr(baselines, "_path", lambda: path)
    path.write_text("not json", encoding="utf-8")
    with pytest.raises(storage.StoreDamaged):
        baselines._load()

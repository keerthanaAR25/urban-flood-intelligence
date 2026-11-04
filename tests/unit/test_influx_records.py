"""Regression: Flux aggregates (count/mean/max...) return records without '_time'.
Previously rec.get_time() raised KeyError('_time') and broke temporal alignment."""
from datetime import datetime, timezone

from influxdb_client.client.flux_table import FluxRecord, FluxTable

import backend.database.influxdb.repository as repo


class _Q:
    def __init__(self, tables):
        self._t = tables

    def query(self, flux, org=None):
        return self._t


class _C:
    def __init__(self, tables):
        self._t = tables

    def query_api(self):
        return _Q(self._t)


def _table(*records):
    t = FluxTable()
    t.records.extend(records)
    return [t]


def test_run_handles_records_without_time(monkeypatch):
    rec = FluxRecord(table=0, values={"_value": 42, "site_id": "08074000", "parameter_code": "00065"})
    monkeypatch.setattr(repo, "client", lambda: _C(_table(rec)))
    rows, _ = repo._run("count")
    assert rows == [{"time": None, "site_id": "08074000", "parameter_code": "00065", "unit": None, "value": 42}]


def test_run_keeps_time_when_present(monkeypatch):
    ts = datetime(2025, 5, 3, 14, tzinfo=timezone.utc)
    rec = FluxRecord(table=0, values={"_value": 21.5, "_time": ts, "site_id": "08074000", "parameter_code": "00065"})
    monkeypatch.setattr(repo, "client", lambda: _C(_table(rec)))
    rows, _ = repo._run("max")
    assert rows[0]["time"] == ts and rows[0]["value"] == 21.5

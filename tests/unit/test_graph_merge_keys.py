"""Regression: OBSERVED_AT rows for water level AND discharge of the same event-station pair must not collapse."""
from backend.graph.builder import REL_MERGE_KEYS


def test_observed_at_merged_per_parameter():
    assert REL_MERGE_KEYS["OBSERVED_AT"] == "peak_parameter"


def test_builder_uses_merge_key_in_pattern():
    import inspect
    import backend.graph.builder as b
    src = inspect.getsource(b.sync_graph)
    assert "REL_MERGE_KEYS.get(rtype)" in src and "{key}: row.{key}" in src

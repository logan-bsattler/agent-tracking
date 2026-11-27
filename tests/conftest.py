"""The landing checks for Ben's queue (queue.check_landing, settle_landing,
2026-11-14) are on by default on a real board. Most tests here hand Ben
synthetic items ("step 0", "Approve the plan") to exercise something else, so
they run with those checks off; a test about the checks themselves takes the
`ben_checks` marker and gets the board's real defaults."""

from __future__ import annotations

import pytest

from coord_mcp import queue


def pytest_configure(config):
    config.addinivalue_line("markers", "pipeline_rule: enforce the pipeline-line rule on task creation")
    config.addinivalue_line("markers", "priority_rule: enforce the priority rule (P2) on task creation")
    config.addinivalue_line("markers", "commitment_link: enforce rule C1 (a commitment is linked when added)")
    config.addinivalue_line("markers", "ben_checks: run with the Ben-queue landing checks at their real defaults")


@pytest.fixture(autouse=True)
def _no_real_transcripts(tmp_path_factory, monkeypatch):
    """A test that starts report.serve runs its ingest loop, and usage.ingest
    would read every real transcript under ~/.claude (24 s+ of chunked
    writes, racing the test's own requests). Point it at an empty folder."""
    from coord_mcp import usage
    monkeypatch.setattr(usage, "PROJECTS_DIR", tmp_path_factory.mktemp("no-transcripts"))


@pytest.fixture(autouse=True)
def _ben_checks_off(request, monkeypatch):
    if request.node.get_closest_marker("pipeline_rule") is None:
        # The pipeline-line rule refuses root client tasks with no item; most
        # tests create bare tasks, so only tests marked pipeline_rule get it.
        from coord_mcp import pipeline
        real = pipeline._switch
        monkeypatch.setattr(pipeline, "_switch",
                            lambda conn, name: False if name == "require_pipeline" else real(conn, name))
    if request.node.get_closest_marker("priority_rule") is None:
        # Rule P2 (root client tasks name a priority) likewise: most tests create bare tasks.
        from coord_mcp import priority
        monkeypatch.setattr(priority, "_required", lambda conn: False)
    if request.node.get_closest_marker("commitment_link") is None:
        # Rule C1 likewise: older tests add bare commitments to test other things.
        from coord_mcp import commitments
        monkeypatch.setattr(commitments, "_link_required", lambda: False)
    if request.node.get_closest_marker("ben_checks") is None:
        monkeypatch.setattr(queue, "SWITCHES", {k: False for k in queue.SWITCHES})
    else:
        # auto_promote is on at its real default here: keep its copies out of
        # the real Documents folder.
        from coord_mcp import store
        monkeypatch.setattr(store, "DOCS_ROOT", request.getfixturevalue("tmp_path") / "docs")

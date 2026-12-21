"""The load measurement and requirement-provenance payload contracts."""

from __future__ import annotations

import copy

import pytest

from partest_atlas import artifacts


def _profile():
    return {
        "operation": {
            "method": "GET",
            "path": "/items/{itemId}",
            "canonicalPath": "/items/{}",
            "key": "GET /items/{}",
        },
        "profile": {"name": "steady-read", "type": "linear"},
        "run": {
            "id": "run-1",
            "startedAt": "2026-12-21T10:00:00+00:00",
            "finishedAt": "2026-12-21T10:05:00+00:00",
            "status": "completed",
        },
        "metrics": {
            "totalRequests": 100,
            "successRequests": 95,
            "errorRequests": 5,
            "server5xxRequests": 2,
            "actualRps": 19.5,
            "durationSec": 5.0,
            "successRatePct": 95.0,
            "errorRatePct": 5.0,
            "server5xxRatePct": 2.0,
            "latencyMs": {"p50": 20.0, "p95": 80.0, "p99": 120.0, "max": 150.0},
            "saturationPointConcurrency": 40,
            "degradationSlopePctPerMin": 1.5,
            "degradationStatus": "stable",
        },
        "events": [{"event": "phase_start", "phase": "plateau"}],
        "evidence": "measured",
    }


def _document():
    return {
        "version": artifacts.SCHEMA_VERSION,
        "kind": "load.profile",
        "scope": {"system": "default", "env": "default"},
        "collected_at": "2026-12-21T10:06:00+00:00",
        "collector": "partest-load",
        "profiles": [_profile()],
    }


def test_load_profile_roundtrip_validates_and_inspects(tmp_path):
    path = tmp_path / "load.json"
    artifacts.write(path, "load.profile", {"profiles": [_profile()]}, collector="partest-load")

    doc = artifacts.read(path)
    found = artifacts.inspect(path, "load.profile")

    assert artifacts.PAYLOAD_KEYS["load.profile"] == "profiles"
    assert artifacts.validate(doc) == []
    assert found.state == artifacts.OK and found.records == 1
    assert found.doc["profiles"][0]["metrics"]["latencyMs"]["p99"] == 120.0


def test_an_empty_load_measurement_set_is_explicitly_empty(tmp_path):
    path = tmp_path / "load.json"
    artifacts.write(path, "load.profile", {"profiles": []})
    found = artifacts.inspect(path, "load.profile")
    assert found.state == artifacts.OK and found.records == 0


def test_load_profile_events_are_redacted_before_writing(tmp_path):
    row = _profile()
    row["events"][0]["message"] = "token=very-secret"
    path = tmp_path / "load.json"
    written = artifacts.write(path, "load.profile", {"profiles": [row]})
    message = written["profiles"][0]["events"][0]["message"]
    assert "very-secret" not in message
    assert "very-secret" not in path.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "patch, needle",
    [
        (lambda d: d["profiles"][0]["operation"].update(key="POST /other"), "operation.key"),
        (lambda d: d["profiles"][0]["run"].update(startedAt="yesterday"), "startedAt"),
        (lambda d: d["profiles"][0]["run"].update(status="unknown"), "status"),
        (lambda d: d["profiles"][0]["metrics"].update(errorRequests=6), "successRequests + errorRequests"),
        (lambda d: d["profiles"][0]["metrics"].update(server5xxRequests=50), "server5xxRequests"),
        (lambda d: d["profiles"][0]["metrics"].update(errorRatePct=101), "errorRatePct"),
        (lambda d: d["profiles"][0]["metrics"].update(actualRps=10**400), "actualRps"),
        (lambda d: d["profiles"][0]["metrics"].update(degradationSlopePctPerMin=10**400), "degradationSlopePctPerMin"),
        (lambda d: d["profiles"][0]["metrics"]["latencyMs"].update(p95=None), "latencyMs.p95"),
        (lambda d: d["profiles"][0].update(evidence="probe"), "evidence"),
        (lambda d: d["profiles"][0].update(events=[{"phase": "x"}]), "event"),
        (lambda d: d["profiles"][0].update(rawResults=[]), "rawResults"),
    ],
)
def test_load_contract_rejects_unsafe_or_contradictory_measurements(patch, needle):
    doc = copy.deepcopy(_document())
    patch(doc)
    problems = artifacts.validate(doc)
    assert any(needle in problem for problem in problems), problems


def test_empty_run_has_null_latency_and_cancelled_run_has_no_finish_time():
    doc = _document()
    row = doc["profiles"][0]
    row["run"].update(status="cancelled", finishedAt=None)
    row["metrics"].update(
        totalRequests=0,
        successRequests=0,
        errorRequests=0,
        server5xxRequests=0,
        actualRps=0.0,
        successRatePct=0.0,
        errorRatePct=0.0,
        server5xxRatePct=0.0,
        latencyMs={"p50": None, "p95": None, "p99": None, "max": None},
        saturationPointConcurrency=None,
        degradationSlopePctPerMin=None,
        degradationStatus="not_measured",
    )
    assert artifacts.validate(doc) == []


def test_completed_run_cannot_hide_its_finish_time():
    doc = _document()
    doc["profiles"][0]["run"]["finishedAt"] = None
    assert any("finishedAt" in problem for problem in artifacts.validate(doc))


def _spec_document():
    return {
        "version": artifacts.SCHEMA_VERSION,
        "kind": "specs.requirements",
        "scope": {"system": "default", "env": "default"},
        "collected_at": "2026-12-21T10:06:00+00:00",
        "collector": "test",
        "requirements": [
            {
                "id": "REQ-1",
                "title": "A requirement",
                "links": [
                    {
                        "target": {"kind": "test", "id": "tests/test_api.py::test_item"},
                        "confidence": "direct",
                        "evidence": "declared",
                        "run": {"id": "run-1", "startedAt": "2026-12-21T10:00:00+00:00"},
                    },
                    {
                        "target": {"kind": "operation", "id": "GET /items/{}"},
                        "confidence": "anchor",
                        "evidence": "inferred",
                    },
                ],
            }
        ],
    }


def test_requirement_links_keep_confidence_evidence_and_freshness():
    assert artifacts.validate(_spec_document()) == []


def test_requirements_without_the_new_links_remain_valid():
    doc = _spec_document()
    del doc["requirements"][0]["links"]
    assert artifacts.validate(doc) == []


def test_requirement_link_rejects_unknown_provenance_and_stale_shape():
    doc = _spec_document()
    link = doc["requirements"][0]["links"][0]
    link["confidence"] = "perhaps"
    link["evidence"] = "guess"
    link["run"]["startedAt"] = "2026-12-21 10:00"
    problems = artifacts.validate(doc)
    assert any("confidence" in problem for problem in problems)
    assert any("evidence" in problem for problem in problems)
    assert any("startedAt" in problem for problem in problems)

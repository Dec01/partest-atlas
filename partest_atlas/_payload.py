"""Payload-level checks for artifact kinds whose records join several sources.

The header contract lives in ``artifacts.validate``. These checks stay in the same package
because a reader must not have to invent what a load measurement or a requirement link means.
They are additive within schema 2: kinds without these optional records remain unchanged.
"""

from __future__ import annotations

from datetime import datetime
import math
from typing import Any, Mapping

from partest_atlas.lang import t

_RUN_STATES = frozenset({"completed", "stopped", "breached", "cancelled", "interrupted"})
_DEGRADATION_STATES = frozenset({"stable", "minor", "moderate", "critical", "not_measured"})
_CONFIDENCE = frozenset({"direct", "anchor", "table", "feature"})
_EVIDENCE = frozenset({"measured", "inferred", "declared", "probe"})
_TARGETS = frozenset({"test", "operation", "table", "feature"})


def _text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _integer(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _finite(value: Any) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _number(value: Any) -> bool:
    return _finite(value) and value >= 0


def _timestamp(value: Any) -> bool:
    if not _text(value):
        return False
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, OverflowError):
        return False
    return parsed.tzinfo is not None


def _required_mapping(out: list[str], value: Any, where: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        out.append(t(f"{where}: ожидался объект", f"{where}: expected an object"))
        return {}
    return value


def _require_text(out: list[str], row: Mapping[str, Any], key: str, where: str) -> None:
    if not _text(row.get(key)):
        out.append(t(f"{where}.{key}: ожидалась непустая строка",
                     f"{where}.{key}: expected a non-empty string"))


def _validate_run(out: list[str], value: Any, where: str) -> None:
    run = _required_mapping(out, value, where)
    if not run:
        return
    _require_text(out, run, "id", where)
    if not _timestamp(run.get("startedAt")):
        out.append(t(f"{where}.startedAt: нужен ISO 8601 с часовым поясом",
                     f"{where}.startedAt: expected ISO 8601 with a timezone"))
    state = run.get("status")
    if state not in _RUN_STATES:
        out.append(t(f"{where}.status: неизвестное состояние {state!r}",
                     f"{where}.status: unknown state {state!r}"))
    finished = run.get("finishedAt")
    if finished is None:
        if state not in {"cancelled", "interrupted"}:
            out.append(t(f"{where}.finishedAt: null допустим только после отмены/прерывания",
                         f"{where}.finishedAt: null is allowed only after cancellation/interruption"))
    elif not _timestamp(finished):
        out.append(t(f"{where}.finishedAt: нужен ISO 8601 с часовым поясом",
                     f"{where}.finishedAt: expected ISO 8601 with a timezone"))


def _validate_metrics(out: list[str], value: Any, where: str) -> None:
    metrics = _required_mapping(out, value, where)
    if not metrics:
        return
    for key in ("totalRequests", "successRequests", "errorRequests", "server5xxRequests"):
        if not _integer(metrics.get(key)):
            out.append(t(f"{where}.{key}: ожидалось неотрицательное целое",
                         f"{where}.{key}: expected a non-negative integer"))
    for key in ("actualRps", "durationSec", "successRatePct", "errorRatePct", "server5xxRatePct"):
        if not _number(metrics.get(key)):
            out.append(t(f"{where}.{key}: ожидалось конечное неотрицательное число",
                         f"{where}.{key}: expected a finite non-negative number"))
    for key in ("successRatePct", "errorRatePct", "server5xxRatePct"):
        if _number(metrics.get(key)) and metrics[key] > 100:
            out.append(t(f"{where}.{key}: процент вне 0..100",
                         f"{where}.{key}: percentage outside 0..100"))

    total, success = metrics.get("totalRequests"), metrics.get("successRequests")
    errors, server = metrics.get("errorRequests"), metrics.get("server5xxRequests")
    if all(map(_integer, (total, success, errors, server))):
        if success + errors != total:
            out.append(t(f"{where}: successRequests + errorRequests != totalRequests",
                         f"{where}: successRequests + errorRequests != totalRequests"))
        if server > errors:
            out.append(t(f"{where}.server5xxRequests: больше общего числа ошибок",
                         f"{where}.server5xxRequests: exceeds total errors"))

    latency = _required_mapping(out, metrics.get("latencyMs"), f"{where}.latencyMs")
    for key in ("p50", "p95", "p99", "max"):
        value = latency.get(key)
        if value is None and total == 0:
            continue
        if not _number(value):
            out.append(t(f"{where}.latencyMs.{key}: нужно число; null — только без запросов",
                         f"{where}.latencyMs.{key}: expected a number; null only without requests"))
    saturation = metrics.get("saturationPointConcurrency")
    if saturation is not None and not _integer(saturation):
        out.append(t(f"{where}.saturationPointConcurrency: ожидалось целое или null",
                     f"{where}.saturationPointConcurrency: expected an integer or null"))
    slope = metrics.get("degradationSlopePctPerMin")
    if slope is not None and not _finite(slope):
        out.append(t(f"{where}.degradationSlopePctPerMin: ожидалось конечное число или null",
                     f"{where}.degradationSlopePctPerMin: expected a finite number or null"))
    if metrics.get("degradationStatus") not in _DEGRADATION_STATES:
        out.append(t(f"{where}.degradationStatus: неизвестный статус",
                     f"{where}.degradationStatus: unknown status"))


def validate_load(doc: Mapping[str, Any]) -> list[str]:
    """Validate every measured run under ``load.profile.profiles``."""
    out: list[str] = []
    profiles = doc.get("profiles")
    if profiles is None:
        return out  # `inspect` reports the absent payload key without duplicating it here
    if not isinstance(profiles, list):
        return [t("profiles: ожидался список", "profiles: expected a list")]
    for index, value in enumerate(profiles):
        where = f"profiles[{index}]"
        row = _required_mapping(out, value, where)
        if not row:
            continue
        operation = _required_mapping(out, row.get("operation"), f"{where}.operation")
        method, path = operation.get("method"), operation.get("path")
        canonical, key = operation.get("canonicalPath"), operation.get("key")
        if not _text(method) or method.upper() != method:
            out.append(t(f"{where}.operation.method: нужен HTTP method в верхнем регистре",
                         f"{where}.operation.method: expected an uppercase HTTP method"))
        for field, item in (("path", path), ("canonicalPath", canonical), ("key", key)):
            if not _text(item):
                out.append(t(f"{where}.operation.{field}: ожидалась непустая строка",
                             f"{where}.operation.{field}: expected a non-empty string"))
        if _text(method) and _text(canonical) and key != f"{method} {canonical}":
            out.append(t(f"{where}.operation.key: не совпадает с method + canonicalPath",
                         f"{where}.operation.key: does not equal method + canonicalPath"))

        profile = _required_mapping(out, row.get("profile"), f"{where}.profile")
        _require_text(out, profile, "name", f"{where}.profile")
        _require_text(out, profile, "type", f"{where}.profile")
        _validate_run(out, row.get("run"), f"{where}.run")
        _validate_metrics(out, row.get("metrics"), f"{where}.metrics")
        if row.get("evidence") != "measured":
            out.append(t(f"{where}.evidence: нагрузочный замер должен быть 'measured'",
                         f"{where}.evidence: a load measurement must be 'measured'"))
        events = row.get("events")
        if not isinstance(events, list):
            out.append(t(f"{where}.events: ожидался список", f"{where}.events: expected a list"))
        else:
            for event_index, event in enumerate(events):
                event_where = f"{where}.events[{event_index}]"
                event = _required_mapping(out, event, event_where)
                if event:
                    _require_text(out, event, "event", event_where)
        for forbidden in ("rawResults", "raw_results"):
            if forbidden in row:
                out.append(t(f"{where}.{forbidden}: сырые запросы не входят в load.profile",
                             f"{where}.{forbidden}: raw requests do not belong in load.profile"))
    return out


def validate_specs(doc: Mapping[str, Any]) -> list[str]:
    """Validate optional requirement → test/operation provenance links."""
    out: list[str] = []
    requirements = doc.get("requirements")
    if requirements is None:
        return out
    if not isinstance(requirements, list):
        return [t("requirements: ожидался список", "requirements: expected a list")]
    for req_index, requirement in enumerate(requirements):
        if not isinstance(requirement, Mapping) or "links" not in requirement:
            continue
        where = f"requirements[{req_index}].links"
        links = requirement["links"]
        if not isinstance(links, list):
            out.append(t(f"{where}: ожидался список", f"{where}: expected a list"))
            continue
        for link_index, value in enumerate(links):
            link_where = f"{where}[{link_index}]"
            link = _required_mapping(out, value, link_where)
            if not link:
                continue
            target = _required_mapping(out, link.get("target"), f"{link_where}.target")
            if target.get("kind") not in _TARGETS:
                out.append(t(f"{link_where}.target.kind: неизвестный тип цели",
                             f"{link_where}.target.kind: unknown target kind"))
            _require_text(out, target, "id", f"{link_where}.target")
            if link.get("confidence") not in _CONFIDENCE:
                out.append(t(f"{link_where}.confidence: ожидалось direct/anchor/table/feature",
                             f"{link_where}.confidence: expected direct/anchor/table/feature"))
            if link.get("evidence") not in _EVIDENCE:
                out.append(t(f"{link_where}.evidence: ожидалось measured/inferred/declared/probe",
                             f"{link_where}.evidence: expected measured/inferred/declared/probe"))
            if "run" in link:
                run = _required_mapping(out, link["run"], f"{link_where}.run")
                _require_text(out, run, "id", f"{link_where}.run")
                if not _timestamp(run.get("startedAt")):
                    out.append(t(f"{link_where}.run.startedAt: нужен ISO 8601 с часовым поясом",
                                 f"{link_where}.run.startedAt: expected ISO 8601 with a timezone"))
    return out

"""The RDF report: the run, its Use Case, Tests and Measures, as Turtle or JSON-LD.

Tests keep their ``bdqtest`` IRIs and ``bdqffdq`` classes, and carry the version IRI and
the implementation named, like the ``py_bdq_qc`` registry's RDF export. The run is a PROV
activity. Nothing uses blank nodes, and the serialization is sorted, so the bytes depend only on
the run summary and report information.
"""

import json
import uuid
from collections import Counter
from collections.abc import Mapping
from typing import Any

from rdflib import RDF, RDFS, XSD, Graph, Literal, Namespace, URIRef
from rdflib.namespace import DCTERMS, PROV

from ..report import ReportInfo
from ..run.summary import RunSummary
from ..terms import NAMESPACES
from .provenance import DATE, INPUT_HASH, INPUT_NAME

BDQFFDQ = Namespace("https://rs.tdwg.org/bdqffdq/terms/")
BDQTEST = Namespace("https://rs.tdwg.org/bdqtest/terms/")
WB = Namespace("https://github.com/FilteredPush/py_bdq_workbench/ns#")
WORKBENCH = URIRef("https://github.com/FilteredPush/py_bdq_workbench")
LIBRARY = URIRef("https://github.com/FilteredPush/py_bdq_qc")
_ID = uuid.UUID("5f0c1c5a-3d0f-4a53-9c0e-6f5a3a1f2b10")


def _term(term: str) -> URIRef:
    prefix, _, local = term.partition(":")
    return URIRef(NAMESPACES.get(prefix, "urn:term:" + prefix + "/") + local)


def _urn(*parts: str) -> URIRef:
    return URIRef(f"urn:uuid:{uuid.uuid5(_ID, '|'.join(parts))}")


def build_graph(summary: RunSummary, info: ReportInfo) -> Graph:
    graph = Graph()
    for prefix, namespace in (
        ("bdqffdq", BDQFFDQ),
        ("bdqtest", BDQTEST),
        ("dcterms", DCTERMS),
        ("prov", PROV),
        ("rdfs", RDFS),
        ("wb", WB),
        ("xsd", XSD),
    ):
        graph.bind(prefix, namespace)
    provenance: Mapping[str, str] = info.provenance
    run = _urn(
        "run",
        provenance.get(INPUT_HASH, summary.dataset),
        provenance.get(DATE, ""),
        *sorted(b.info.guid for b in summary.bindings),
        *sorted(u.guid for u in summary.unable),
        *sorted(m.guid for m in summary.measures),
    )

    def add(subject: URIRef, predicate: URIRef, value: Any) -> None:
        graph.add((subject, predicate, value if isinstance(value, URIRef) else Literal(value)))

    graph.add((run, RDF.type, PROV.Activity))
    graph.add((run, RDF.type, WB.Run))
    add(run, RDFS.label, f"BDQ run on {summary.dataset}")
    if DATE in provenance:
        add(run, DCTERMS.date, provenance[DATE])
    add(run, WB.recordCount, summary.records)
    add(run, WB.responseCount, summary.responses)
    for name, agent, key in (
        ("py_bdq_workbench", WORKBENCH, "py_bdq_workbench"),
        ("py_bdq_qc", LIBRARY, "py_bdq_qc"),
    ):
        graph.add((agent, RDF.type, PROV.SoftwareAgent))
        add(agent, RDFS.label, name)
        if key in provenance:
            add(agent, DCTERMS.hasVersion, provenance[key])
        graph.add((run, PROV.wasAssociatedWith, agent))
    dataset = _urn("dataset", provenance.get(INPUT_HASH, summary.dataset))
    graph.add((run, PROV.used, dataset))
    graph.add((dataset, RDF.type, PROV.Entity))
    add(dataset, DCTERMS.title, provenance.get(INPUT_NAME, summary.dataset))
    if INPUT_HASH in provenance:
        add(dataset, DCTERMS.identifier, f"sha256:{provenance[INPUT_HASH]}")
    if summary.markers is not None:
        add(run, WB.syntheticDataMarkers, summary.markers.summary_line())
        add(run, WB.syntheticOrModifiedRecords, summary.markers.marked)
    if info.use_case_iri:
        use_case = URIRef(info.use_case_iri)
        graph.add((use_case, RDF.type, BDQFFDQ.UseCase))
        add(use_case, RDFS.label, info.use_case_label or info.use_case or "")
        graph.add((run, PROV.used, use_case))
        for kind, count in info.policies:
            node = _urn("policy", str(use_case), kind)
            add(node, RDFS.label, kind)
            add(node, WB.testCount, count)
            graph.add((node, WB.policyOf, use_case))
            graph.add((run, WB.appliedPolicy, node))
    for key, value in sorted(info.parameters.items()):
        node = _urn("parameter", str(run), key)
        graph.add((node, RDF.type, WB.ParameterValue))
        graph.add((node, BDQFFDQ.hasParameter, _term(key)))
        add(node, BDQFFDQ.hasArgumentValue, value)
        graph.add((run, WB.usedParameterValue, node))

    def describe(guid: str, label: str, kind: str, version: str, resource: str | None) -> URIRef:
        test = BDQTEST[guid]
        graph.add((test, RDF.type, BDQFFDQ[kind]))
        add(test, RDFS.label, label)
        if version:
            graph.add((test, DCTERMS.hasVersion, URIRef(version)))
        graph.add(
            (test, URIRef("http://www.w3.org/2002/07/owl#sameAs"), URIRef(f"urn:uuid:{guid}"))
        )
        if resource:
            graph.add((test, BDQFFDQ.hasResourceType, BDQFFDQ[resource]))
        graph.add((run, WB.included, test))
        return test

    for binding in summary.bindings:
        test = describe(
            binding.info.guid,
            binding.label,
            binding.info.kind,
            binding.info.version,
            binding.info.resource_type,
        )
        graph.add((test, WB.implementedBy, LIBRARY))
        add(test, WB.bindingStatus, binding.status.value)
        for argument in binding.info.arguments:
            if argument.role == "Parameter":
                continue
            graph.add((test, WB[f"has{argument.role}Term"], _term(argument.term)))
        tables: dict[str, Mapping[str, Mapping[str, int]]] = {
            "PRE_AMENDMENT": summary.by_test,
            "POST_AMENDMENT": summary.post,
        }
        phases = {p: t.get(binding.label, Counter()) for p, t in tables.items()}
        phases.update(summary.counting.get(binding.label, {}))
        for phase, counts in phases.items():
            for outcome, n in sorted(counts.items()):
                node = _urn("count", str(run), binding.info.guid, phase, outcome)
                graph.add((node, RDF.type, WB.OutcomeCount))
                graph.add((node, WB.forTest, test))
                graph.add((node, WB.inRun, run))
                add(node, WB.phase, phase)
                add(node, WB.outcome, outcome)
                add(node, WB["count"], n)
    for unable in summary.unable:
        test = describe(unable.guid, unable.label, unable.kind, unable.version, None)
        add(test, WB.unableToRunReason, unable.reason)
    for measure in summary.measures:
        test = describe(measure.guid, measure.label, "Measure", measure.version, "MultiRecord")
        node = _urn("measure", str(run), measure.guid)
        graph.add((node, RDF.type, WB.MeasureResult))
        graph.add((node, WB.forMeasure, test))
        graph.add((node, WB.inRun, run))
        add(node, WB.phase, measure.phase)
        add(node, WB.status, measure.status)
        if measure.result is not None:
            result = measure.result
            if not isinstance(result, int | float | str):
                result = json.dumps(result, sort_keys=True)
            add(node, RDF["value"], result)
        add(node, WB.responsesAggregated, measure.inputs)
        add(node, RDFS.comment, measure.comment)
    return graph


_CONTEXT = {
    "bdqffdq": str(BDQFFDQ),
    "bdqtest": str(BDQTEST),
    "dcterms": str(DCTERMS),
    "prov": str(PROV),
    "rdfs": str(RDFS),
    "wb": str(WB),
    "xsd": str(XSD),
}


def render_turtle(summary: RunSummary, info: ReportInfo) -> str:
    return build_graph(summary, info).serialize(format="turtle")


def render_jsonld(summary: RunSummary, info: ReportInfo) -> str:
    """JSON-LD with a fixed key and node order."""
    text = build_graph(summary, info).serialize(format="json-ld", context=_CONTEXT, indent=2)
    return (
        json.dumps(_sorted(json.loads(text)), indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    )


def _sorted(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _sorted(v) for k, v in value.items()}
    if isinstance(value, list):
        items = [_sorted(v) for v in value]
        return sorted(items, key=lambda v: json.dumps(v, sort_keys=True, ensure_ascii=False))
    return value

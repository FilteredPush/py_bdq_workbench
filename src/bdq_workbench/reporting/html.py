"""The HTML report: one self-contained file with inline CSS and SVG charts.

It renders the same document model as the Markdown and text reports and adds charts. It
loads nothing from the network and contains no scripts, and its bytes depend only on the
run summary and report information.
"""

from collections.abc import Mapping
from html import escape

from ..report import ReportInfo, build_document
from ..run.summary import RunSummary
from . import svg

_CSS = (
    "body{font-family:sans-serif;max-width:64em;margin:1.5em auto;padding:0 1em;color:#222}"
    "table{border-collapse:collapse;margin:.5em 0 1em}"
    "th,td{border:1px solid #ccc;padding:.25em .6em;text-align:left;vertical-align:top}"
    "th{background:#f0f0f0}"
    ".warning{border:2px solid #b2182b;background:#fdecea;padding:.6em 1em;font-weight:bold}"
    ".legend{font-size:.85em}.key{margin-right:1em;white-space:nowrap}"
    "footer{margin-top:2em;border-top:1px solid #ccc;font-size:.85em}"
    "svg{max-width:100%;height:auto}"
)


def _order(counts: Mapping[str, int]) -> list[str]:
    known = list(svg.COLOURS)
    return sorted(counts, key=lambda k: (known.index(k) if k in known else len(known), k))


def _outcome_charts(summary: RunSummary) -> list[str]:
    out: list[str] = []
    for title, source in (
        ("Outcomes by Test before amendment", summary.by_test),
        ("Outcomes by Test after amendment", summary.post),
    ):
        rows = [(label, dict(counts)) for label, counts in sorted(source.items()) if counts]
        if not rows:
            continue
        keys = _order({k: 1 for _, counts in rows for k in counts})
        out += [f"<h3>{title}</h3>", svg.legend(keys), svg.stacked_bars(title, rows)]
    return out


def _amendment_chart(summary: RunSummary) -> list[str]:
    rows = [(label, sum(terms.values())) for label, terms in sorted(summary.amended_by.items())]
    title = "Changes applied by Amendment"
    return [svg.bars(title, rows)] if rows else []


def _measure_chart(summary: RunSummary) -> list[str]:
    rows = [
        (m.label, m.result)
        for m in summary.measures
        if isinstance(m.result, int) and not isinstance(m.result, bool)
    ]
    return [svg.bars("Count Measures", rows, "#1b7837")] if rows else []


def render_html(summary: RunSummary, info: ReportInfo) -> str:
    body: list[str] = []
    heading = ""
    title = f"BDQ data quality report: {summary.dataset}"
    for block in build_document(summary, info):
        kind = block[0]
        if kind == "title":
            body.append(f"<h1>{escape(block[1])}</h1>")
        elif kind == "h":
            heading = block[1]
            if heading == "Provenance":
                body.append("<footer>")
            body.append(f"<h2>{escape(heading)}</h2>")
        elif kind == "p":
            body.append(f"<p>{escape(block[1])}</p>")
        elif kind == "warning":
            body.append(f'<p class="warning" role="alert">Warning: {escape(block[1])}</p>')
        elif kind == "list":
            items = "".join(f"<li>{escape(item)}</li>" for item in block[1])
            body.append(f"<ul>{items}</ul>")
        elif kind == "table":
            head = "".join(f"<th>{escape(h)}</th>" for h in block[1])
            rows = "".join(
                "<tr>" + "".join(f"<td>{escape(str(c))}</td>" for c in row) + "</tr>"
                for row in block[2]
            )
            body.append(f"<table><thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table>")
            if heading == "Results by Test":
                body += _outcome_charts(summary)
            elif heading == "Amendments by Test":
                body += _amendment_chart(summary)
            elif heading.startswith("Measures"):
                body += _measure_chart(summary)
    if info.provenance:
        body.append("</footer>")
    return (
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
        f"<title>{escape(title)}</title><style>{_CSS}</style></head>\n<body>\n"
        + "\n".join(body)
        + "\n</body></html>\n"
    )

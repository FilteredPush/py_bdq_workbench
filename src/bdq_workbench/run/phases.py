"""BDQ phases and the application of Amendments to a working copy of a record.

Phases follow the implementers' guide: Validations and Issues run on the
original values (PRE_AMENDMENT); Amendments then run one at a time on a
working copy, each seeing the changes of the Amendments before it; the
Validations and Issues run again on the amended values (POST_AMENDMENT).
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from .binding import Binding

PRE_AMENDMENT = "PRE_AMENDMENT"
AMENDMENT = "AMENDMENT"
POST_AMENDMENT = "POST_AMENDMENT"
AMENDED_STATUSES = ("AMENDED", "FILLED_IN")


@dataclass(frozen=True)
class Change:
    """One term of one Amendment's proposal for one record.

    ``applied`` is false for a conflict: an earlier Amendment already changed
    the term to a different value in this run, so the earlier value is kept and
    the proposal is reported rather than silently chosen.
    """

    record: int
    label: str
    term: str
    old: str | None
    new: str
    applied: bool
    earlier: str | None = None  # the Amendment that already changed the term, for a conflict


def order_amendments(bindings: Sequence[Binding]) -> tuple[list[Binding], list[str]]:
    """Order Amendments so one that changes a term runs before any that reads it.

    B must precede A when B changes a term A reads and A does not change a term
    B reads. Amendments that depend on each other symmetrically (for example two
    that standardize the same term) keep their given order. The sort is stable;
    a longer cycle keeps the given order for its members and is reported.
    """
    remaining = list(bindings)
    ordered: list[Binding] = []

    def must_precede(first: Binding, second: Binding) -> bool:
        return bool(set(_changes(first)) & set(second.input_terms)) and not (
            set(_changes(second)) & set(first.input_terms)
        )

    while remaining:
        for candidate in remaining:
            if not any(must_precede(o, candidate) for o in remaining if o is not candidate):
                ordered.append(candidate)
                remaining.remove(candidate)
                break
        else:
            cycle = [b.label for b in remaining]
            ordered.extend(remaining)
            return ordered, cycle
    return ordered, []


def _changes(binding: Binding) -> tuple[str, ...]:
    """The terms an Amendment may change: its Acted Upon terms."""
    return tuple(a.term for a in binding.info.arguments if a.role == "ActedUpon")


def apply_proposal(
    record: int,
    label: str,
    proposal: Mapping[str, str],
    working: dict[str, str | None],
    changed_by: dict[str, tuple[str, str]],
) -> list[Change]:
    """Apply an Amendment's proposed terms to ``working``, reporting each term."""
    out: list[Change] = []
    for term, new in proposal.items():
        old = working.get(term)
        if old == new:
            continue
        if term in changed_by and changed_by[term][1] != new:
            out.append(Change(record, label, term, old, new, False, changed_by[term][0]))
            continue
        working[term] = new
        changed_by[term] = (label, new)
        out.append(Change(record, label, term, old, new, True))
    return out

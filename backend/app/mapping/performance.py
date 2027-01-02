"""Performance findings from a mapping's design, by fixed rules. No Claude call, and no promise of a gain:
only a measured run before and after a change shows one.

A rule rests on an Informatica page (`source` is its address) or, without one, on general knowledge.
Thread figures come from a session log and say which part of a run was busiest, nothing more."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from typing import Any

from .expression import ExpressionError, Node, parse
from .model import OPAQUE_KINDS, Mapping, Port, Transformation

_DOCS = "https://docs.informatica.com/data-integration/powercenter/"
JOINER = _DOCS + "10-5/performance-tuning-guide/optimizing-transformations/optimizing-joiner-transformations.html"
LOOKUP_ORDER = _DOCS + "10-5/performance-tuning-guide/optimizing-transformations/optimizing-lookup-transformations/optimizing-the-lookup-condition.html"
LOOKUP_TIPS = _DOCS + "10-4-0/transformation-guide/lookup-transformation/tips-for-lookup-transformations.html"
FILTERS = _DOCS + "10-5/performance-tuning-guide/optimizing-mappings/optimizing-filters.html"
TRACING = _DOCS + "10-5/performance-tuning-guide/optimizing-sessions/error-tracing.html"
THREADS = _DOCS + "10-5/performance-tuning-guide/bottlenecks/using-thread-statistics/example.html"

NOT_SEEN = [
    "Row counts, so a finding about a small table may not be worth a change.",
    "Indexes, statistics and the speed of the source and target databases.",
    "How values are spread over keys (data skew), and whether input is already sorted.",
    "Cache sizes, memory and partitions, unless the export holds the session.",
    "Whether the databases could do part of the work (pushdown): that depends on the connections and database versions.",
]


@dataclass
class Advice:
    rule: str
    transformation: str
    title: str
    current: str
    proposed: str
    reasoning: str
    benefit: str
    side_effects: str
    validation: str
    source: str = ""  # an Informatica page; empty: general knowledge
    line: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _prop(t: Transformation, name: str) -> str:
    return next((v for k, v in t.properties.items() if k.lower() == name), "").strip()


def _off(t: Transformation, name: str) -> bool:
    """Only when the export says NO. A missing property is not taken as one."""
    return _prop(t, name).upper() == "NO"


def _rule(t: Transformation, kind: str) -> str:
    return next((r.text.strip() for r in t.rules if r.kind == kind), "")


def _names(n: Node) -> set[str]:
    return ({n.text.lower()} if n.kind == "name" else set()).union(*(_names(a) for a in n.args))


def _ands(n: Node) -> list[Node]:
    return [x for a in n.args for x in _ands(a)] if n.kind == "operators" and n.operators and {o.upper() for o in n.operators} == {"AND"} else [n]


def _parsed(text: str) -> Node | None:
    try:
        return parse(text) if text else None
    except (ExpressionError, RecursionError):
        return None


_RANK = {"=": 0, "<": 1, ">": 1, "<=": 1, ">=": 1, "!=": 2, "<>": 2, "^=": 2}


class _Flow:
    """Who feeds whom, by transformation."""

    def __init__(self, m: Mapping) -> None:
        self.ts = {t.name: t for t in m.transformations}
        self.into: dict[str, dict[str, set[tuple[str, str]]]] = defaultdict(lambda: defaultdict(set))  # t -> port -> {(from t, port)}
        self.out: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
        for x in m.links:
            self.into[x.to_transformation][x.to_port.lower()].add((x.from_transformation, x.from_port.lower()))
            self.out[x.from_transformation][x.from_port.lower()].add(x.to_transformation)

    def before(self, t: str) -> set[str]:
        return {a for s in self.into[t].values() for a, _ in s}

    def after(self, t: str) -> set[str]:
        return set().union(*self.out[t].values()) if self.out[t] else set()


def _plain(t: Transformation, p: Port) -> bool:
    """The port hands on what comes in under the same name."""
    return p.is_input and p.is_output and p.expression.strip().lower() in ("", p.name.lower())


def advise(m: Mapping) -> list[Advice]:
    flow = _Flow(m)
    out: list[Advice] = []
    for t in m.transformations:
        if t.defined:
            for rule in _BY_KIND.get(t.kind, ()):
                out += rule(t, flow)
            out += _tracing(t)
    out += _same_lookup(m) + _session_tracing(m)
    return out


def _lookup_cache(t: Transformation, flow: _Flow) -> list[Advice]:
    if not _off(t, "lookup caching enabled"):
        return []
    return [Advice("lookup_not_cached", t.name, "The lookup asks the database for every row", "Lookup caching is off.",
                   "Turn lookup caching on if the table is small enough to be held in memory and does not change during the run.",
                   "Informatica advises caching small lookup tables. Without a cache, each row that arrives is a query.", "Fewer queries to the lookup database.",
                   "The cache needs memory and time to build. Changes made to the table during the run are no longer seen.",
                   "Compare the run time and the looked-up values of the same input with caching off and on.", LOOKUP_TIPS, t.line)]


def _lookup_order(t: Transformation, flow: _Flow) -> list[Advice]:
    n = _parsed(text := _rule(t, "lookup"))
    if n is None:
        return []
    parts = _ands(n)
    ops = [p.operators[0] if p.kind == "operators" and len(p.operators) == 1 else "" for p in parts]
    ranks = [_RANK.get(o, -1) for o in ops]
    if -1 in ranks or ranks == sorted(ranks):
        return []
    return [Advice("lookup_condition_order", t.name, "The lookup conditions are not in the advised order", f"Lookup condition: {text[:500]}",
                   "Put conditions with = first, then <, >, <= and >=, then !=.", "Informatica gives this order for a lookup with more than one condition.",
                   "Fewer rows to compare for each lookup.", "None expected: all conditions must still hold. With a policy of any or first match, check that the same row is returned.",
                   "Compare the looked-up values of the same input before and after.", LOOKUP_ORDER, t.line)]


def _lookup_ports(t: Transformation, flow: _Flow) -> list[Advice]:
    if _prop(t, "lookup sql override") or any(r.kind == "sql" for r in t.rules) or not flow.out[t.name]:  # an unconnected lookup returns through :LKP
        return []
    n = _parsed(text := _rule(t, "lookup"))
    if text and n is None:
        return []
    used = (_names(n) if n else set()) | set(flow.out[t.name])
    spare = [p.name for p in t.ports if "LOOKUP" in p.role.upper() and p.name.lower() not in used]
    if not spare:
        return []
    return [Advice("lookup_unused_ports", t.name, "The lookup reads columns that nothing uses", f"Not linked and not in the condition: {', '.join(spare[:20])}{' and more' if len(spare) > 20 else ''}.",
                   "Remove these lookup ports.", "Every lookup port is read from the table and, with a cache, kept in it.", "A smaller query and cache.",
                   "A reusable lookup may need them in another mapping. A dynamic cache may compare them.", "Check every mapping that uses this lookup, then compare the results.", "", t.line)]


def _joiner(t: Transformation, flow: _Flow) -> list[Advice]:
    out = []
    if _off(t, "sorted input"):
        out.append(Advice("joiner_not_sorted", t.name, "The Joiner works on unsorted input", "Sorted Input is off.",
                          "If both sides can be sorted on the join ports, for example in their Source Qualifiers, turn Sorted Input on.",
                          "Informatica advises joining sorted data when possible: it reduces disk use, most of all with large data sets.", "Less cache and disk use in the Joiner.",
                          "Input that is not sorted exactly on the join ports makes the run fail or gives wrong rows. Sorting itself costs time.",
                          "Compare row counts and values of the join before and after, with the same input.", JOINER, t.line))
    if _prop(t, "join type").lower() == "full outer join":
        out.append(Advice("full_outer_join", t.name, "Check whether the full outer join is needed", "Join Type is Full Outer Join.",
                          "If rows without a partner are dropped later or never occur, use the join type that gives just the rows needed.",
                          "A full outer join keeps every row of both sides and hands them all on.", "Fewer rows after the join, if the other rows are not needed.",
                          "Any other join type drops rows. This changes the result unless those rows are truly not needed.",
                          "Count the rows without a partner on each side, and ask the owner of the data.", "", t.line))
    feeding = [flow.ts[n] for n in flow.before(t.name) if n in flow.ts]
    if len(feeding) == 2 and all(f.kind == "source_qualifier" for f in feeding):
        types = {_prop(flow.ts[s], "database type").lower() for f in feeding for s in flow.before(f.name) if s in flow.ts and flow.ts[s].kind == "source"}
        if len(types) == 1 and types.isdisjoint({"", "flat file", "xml", "vsam"}) and not any(r.kind == "sql" for f in feeding for r in f.rules):
            out.append(Advice("join_in_database", t.name, "The join could be done by the database", f"{feeding[0].name} and {feeding[1].name} both read {types.pop()} tables and are joined here.",
                              "If both tables are in the same database, join them in one Source Qualifier.", "Informatica advises doing joins in the database when possible.",
                              "Less data to read and no Joiner cache.", "More load on the source database. The export does not show whether both tables can be reached over one connection.",
                              "Compare the rows of the new query with those of the Joiner, and look at the query plan.", JOINER, t.line))
    return out


_EXPENSIVE = {"sorter": "Sorter", "aggregator": "Aggregator", "joiner": "Joiner", "lookup": "Lookup"}


def _filter(t: Transformation, flow: _Flow) -> list[Advice]:
    n = _parsed(text := _rule(t, "filter"))
    names = _names(n) if n else set()
    origin = {x for name in names for x in flow.into[t.name].get(name, ())}
    before = {a for a, _ in origin}
    if not names or len(before) != 1 or any(name not in flow.into[t.name] for name in names) or flow.before(t.name) != before:
        return []
    b = flow.ts.get(before.pop())
    if b is None or not b.defined or flow.after(b.name) != {t.name}:  # rows also go elsewhere: filtering earlier would drop them there
        return []
    ports = [b.port(p) for _, p in origin]
    if b.kind in _EXPENSIVE:
        if any(p is None or not _plain(b, p) for p in ports):
            return []
        if b.kind == "aggregator" and not all("GROUPBY" in p.role.upper() for p in ports):
            return []  # before grouping, the filter would change the totals
        if b.kind == "joiner" and _prop(b, "join type").lower() != "normal join":
            return []
        if b.kind == "sorter" and _prop(b, "distinct").upper() == "YES":
            return []
        where = f"before the {_EXPENSIVE[b.kind]} {b.name}"
    elif b.kind == "source_qualifier" and not any(r.kind == "sql" for r in b.rules):
        types = {_prop(flow.ts[s], "database type").lower() for s in flow.before(b.name) if s in flow.ts}
        if not types or not types.isdisjoint({"", "flat file", "xml", "vsam"}):
            return []
        where = f"into the source filter of {b.name}, written in the SQL of the database"
    else:
        return []
    return [Advice("filter_late", t.name, "Rows could be dropped earlier", f"The filter comes after {b.name}. Condition: {text[:500]}", f"Move the condition {where}.",
                   "The condition uses only values that pass through unchanged. Informatica advises filtering early in the data flow.", f"Fewer rows to handle in {b.name}.",
                   "In SQL, NULL and letter case can be compared differently. Other uses of the same rows must not need the dropped ones.",
                   "Compare row counts after the filter, and the target rows, with the same input.", FILTERS, t.line)]


def _sorter(t: Transformation, flow: _Flow) -> list[Advice]:
    after = [flow.ts[n] for n in flow.after(t.name) if n in flow.ts]
    if not after or any(a.kind not in ("aggregator", "joiner") or not _off(a, "sorted input") for a in after):
        return []
    names = ", ".join(sorted(a.name for a in after))
    distinct = _prop(t, "distinct").upper() == "YES"
    return [Advice("sort_not_used", t.name, "The sort order is not used", f"{t.name} sorts, and {names} is set to unsorted input.",
                   f"Turn Sorted Input on in {names} if the sort keys match its group or join ports" + ("." if distinct else ". Otherwise remove the Sorter."),
                   "With Sorted Input off, the next transformation builds its own cache and gains nothing from the order.", "One of two expensive steps less.",
                   "Sorted Input with the wrong keys makes the run fail or gives wrong groups." + (" This Sorter also removes duplicate rows, so it can't just be taken out." if distinct else ""),
                   "Compare the groups or joined rows before and after, with the same input.", "", t.line)]


def _aggregator(t: Transformation, flow: _Flow) -> list[Advice]:
    if not _off(t, "sorted input") or not any("GROUPBY" in p.role.upper() for p in t.ports) or any(flow.ts[b].kind == "sorter" for b in flow.before(t.name) if b in flow.ts):
        return []
    return [Advice("aggregator_not_sorted", t.name, "The Aggregator works on unsorted input", "Sorted Input is off.",
                   "If the rows can arrive sorted on the group ports, for example from the Source Qualifier, turn Sorted Input on.",
                   "Without sorted input, all groups stay in the cache until the last row was read.", "Less cache and disk use in the Aggregator.",
                   "Input that is not sorted exactly on the group ports makes the run fail or gives wrong groups. Sorting itself costs time.",
                   "Compare the groups and totals before and after, with the same input.", "", t.line)]


def _expression(t: Transformation, flow: _Flow) -> list[Advice]:
    out = []
    if t.ports and all(_plain(t, p) for p in t.ports) and flow.before(t.name) and flow.after(t.name):
        out.append(Advice("does_nothing", t.name, "This Expression only hands values on", "No port has an expression of its own.", "Link its neighbours directly and remove it.",
                          "Every value leaves as it came in.", "One step less for each row, usually a small gain.", "Datatypes, lengths or default values of its ports may still convert or replace values.",
                          "Compare datatypes and lengths of the ports on both sides, then the target rows.", "", t.line))
    same = Counter(re.sub(r"\s+", " ", p.expression.strip()) for p in t.ports if "(" in p.expression and len(p.expression.strip()) >= 20)
    for text, n in same.items():
        if n > 1:
            where = [p.name for p in t.ports if re.sub(r"\s+", " ", p.expression.strip()) == text]
            out.append(Advice("same_expression_twice", t.name, "The same expression is worked out more than once", f"{', '.join(where[:10])}: {text[:500]}",
                              "Work it out once in a variable port and use that port.", "Each port is worked out on its own for each row.", "Less work for each row, usually a small gain.",
                              "The variable port must come before the ports that use it, and needs a datatype that is large enough.", "Compare these ports for the same input.", "",
                              next(p.line for p in t.ports if p.name == where[0])))
    return out


def _verbose(value: str) -> bool:
    return value.strip().lower().startswith("verbose")


def _trace_advice(name: str, where: str, value: str, line: int) -> Advice:
    return Advice("verbose_tracing", name, "Verbose tracing is on", f"{where}: {value}.", "Set the tracing level to Normal once the investigation is over.",
                  "Informatica advises against Verbose tracing when tuning, and for fewer log events in general.", "Less writing to the session log.",
                  "Row details are no longer in the log when something fails.", "Compare the run time and the size of the session log.", TRACING, line)


def _tracing(t: Transformation) -> list[Advice]:
    return [_trace_advice(t.name, "Tracing Level", v, t.line)] if _verbose(v := _prop(t, "tracing level")) else []


def _session_tracing(m: Mapping) -> list[Advice]:
    return [_trace_advice("", k, v, 0) for k, v in m.settings.items() if "tracing" in k.lower() and _verbose(v)]


def _same_lookup(m: Mapping) -> list[Advice]:
    tables: dict[tuple[str, str], list[Transformation]] = defaultdict(list)
    for t in m.transformations:
        if t.kind == "lookup" and (table := _prop(t, "lookup table name")):
            tables[table.lower(), re.sub(r"\s+", "", _rule(t, "lookup").lower())].append(t)
    return [Advice("same_lookup_twice", ts[0].name, "The same table is looked up in the same way more than once", f"{', '.join(t.name for t in ts[:10])} look up {_prop(ts[0], 'lookup table name')} with the same condition.",
                   "Check whether one lookup can serve all of them, or whether they can share a cache.", "Each lookup may read the table and build a cache of its own.",
                   "Fewer reads of the same table.", "The inputs may differ although the conditions look the same. Different SQL overrides or match policies give different rows.",
                   "Compare the looked-up values of the same input before and after.", "", ts[0].line) for ts in tables.values() if len(ts) > 1]


_BY_KIND = {"lookup": (_lookup_cache, _lookup_order, _lookup_ports), "joiner": (_joiner,), "filter": (_filter,), "sorter": (_sorter,), "aggregator": (_aggregator,), "expression": (_expression,)}


# --- thread figures from a session log -------------------------------------------------------------------

_THREAD = re.compile(r"Thread \[([A-Z_0-9*]+)\] created for \[the (\w+) stage\] of partition point \[([^\]]*)\]")
_FIGURE = re.compile(r"(Total Run Time|Total Idle Time|Busy Percentage)\s*=\s*\[(\d+(?:\.\d+)?)\]")
_KEY = {"Total Run Time": "run_seconds", "Total Idle Time": "idle_seconds", "Busy Percentage": "busy_percent"}


def threads(text: str) -> list[dict[str, Any]]:
    """Run time, idle time and busy percentage of each thread, as the log states them."""
    out: list[dict[str, Any]] = []
    for line in text.splitlines():
        if m := _THREAD.search(line):
            out.append({"thread": m[1], "stage": m[2], "point": m[3]})
        for name, value in _FIGURE.findall(line):
            if out:
                out[-1].setdefault(_KEY[name], float(value))
    return [t for t in out if "busy_percent" in t][:200]


def busiest(found: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The thread to look at first, or None when no thread stands out. A thread that ran under a second says little."""
    real = sorted((t for t in found if t.get("run_seconds", 0) >= 1), key=lambda t: -t["busy_percent"])
    if not real or (len(real) > 1 and real[0]["busy_percent"] - real[1]["busy_percent"] < 10):
        return None
    return real[0]


def not_seen(m: Mapping) -> list[str]:
    out = list(NOT_SEEN)
    if x := [t.name for t in m.transformations if not t.defined]:
        out.append(f"What is inside {', '.join(x[:10])}: the export does not contain their definition.")
    if x := [f"{t.name} ({t.native_type})" for t in m.transformations if t.defined and t.kind in OPAQUE_KINDS]:
        out.append(f"What happens inside {', '.join(x[:10])}.")
    if x := [t.name for t in m.transformations if any(r.kind == "sql" for r in t.rules)]:
        out.append(f"The SQL of {', '.join(x[:10])}: it is not analysed.")
    if not any(d.kind == "session" for d in m.dependencies):
        out.append("The session: export the workflow with the mapping to have its settings checked.")
    return out

"""Works out an Informatica expression for given inputs, to compare a repair with what it should give.

Only behaviour that Informatica's Transformation Language Reference states is used. Anything else, and
anything that depends on a server setting (comparing with NULL), raises NotWorkedOut: a case is then
reported as not checked, never as passed. This is not PowerCenter and does not replace a test run."""

from __future__ import annotations

import re
from datetime import datetime
from decimal import ROUND_HALF_UP, Context, Decimal, InvalidOperation

from ..expression import DATE, NUMBER, ExpressionError, Node, date_fits, date_format_problem, parse, type_of
from ..model import Port, Transformation

Value = str | Decimal | datetime | None
_MATH = Context(prec=40)
_NUMBER_START = re.compile(r"[+-]?(?:\d+\.?\d*|\.\d+)")
_DATE = {"YYYY": "%Y", "MM": "%m", "DD": "%d", "HH24": "%H", "MI": "%M", "SS": "%S"}
_DATE_PART = re.compile(r"YYYY|HH24|MM|DD|MI|SS|[-/.: ]", re.IGNORECASE)


class NotWorkedOut(ValueError):
    """CrossSight can't say what PowerCenter would give."""


class RowError(ValueError):
    """PowerCenter would reject the row with an error."""


def to_date(text: str, fmt: str) -> datetime:
    parts = [p.upper() for p in _DATE_PART.findall(fmt)]
    if "".join(parts) != fmt.upper() or date_format_problem(fmt) or not {"YYYY", "MM", "DD"} <= set(parts):
        raise NotWorkedOut(f"dates in the format '{fmt}'")
    if not date_fits(text, fmt):
        raise RowError(f"'{text}' does not fit '{fmt}'")
    try:
        return datetime.strptime(text, "".join(_DATE.get(p, p) for p in parts))
    except ValueError as exc:
        raise RowError(f"'{text}' is not a date") from exc


def show(v: Value) -> str | None:
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(v, Decimal):
        text = format(v, "f")
        return (text.rstrip("0").rstrip(".") if "." in text else text) or "0"
    return v


def read(text: str | None, datatype: str) -> Value:
    """A value a person typed, as the datatype of its port."""
    if text is None:
        return None
    family = type_of(datatype)
    try:
        if family == NUMBER:
            value = Decimal(text.strip())
            if not value.is_finite() or abs(value.adjusted()) > 40:
                raise InvalidOperation
            return value
        if family == DATE:
            return datetime.fromisoformat(text.strip()).replace(tzinfo=None)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{text!r} is not a {family}." + (" Write dates as 2026-12-31 or 2026-12-31 23:59:00." if family == DATE else "")) from exc
    return text


class Evaluator:
    def __init__(self, t: Transformation, inputs: dict[str, str | None]) -> None:
        self.ports = t.by_name()
        self.given = {k.lower(): v for k, v in inputs.items()}
        self.open: set[str] = set()

    def port(self, p: Port) -> Value:
        low = p.name.lower()
        if p.is_input or not p.expression.strip():
            if low not in self.given:
                raise NotWorkedOut(f"{p.name}, which has no value in this case")
            return read(self.given[low], p.datatype)
        if low in self.open:
            raise NotWorkedOut(f"{p.name}, which uses its own value from the row before")
        self.open.add(low)
        try:
            value = self.value(parse(p.expression))
        except ExpressionError as exc:
            raise NotWorkedOut(f"the expression of {p.name}, which can't be read") from exc
        finally:
            self.open.discard(low)
        family = type_of(p.datatype)
        if value is not None and family and {str: "string", Decimal: NUMBER, datetime: DATE}[type(value)] != family:
            raise NotWorkedOut(f"the conversion of {p.name} into a {family}")
        return value

    def number(self, n: Node) -> Decimal | None:
        v = self.value(n)
        if v is not None and not isinstance(v, Decimal):
            raise NotWorkedOut("text or dates used as numbers")
        return v

    def text(self, n: Node) -> str | None:
        v = self.value(n)
        if v is not None and not isinstance(v, str):
            raise NotWorkedOut("numbers or dates used as text")
        return v

    def truth(self, n: Node) -> bool | None:
        v = self.number(n)
        return None if v is None else v != 0

    def compare(self, a: Value, op: str, b: Value) -> bool:
        if a is None or b is None:
            raise NotWorkedOut("comparing with NULL, which depends on a setting of the Integration Service")
        if type(a) is not type(b):
            raise NotWorkedOut("comparing different datatypes")
        if isinstance(a, str) and op not in ("=", "<>", "!=", "^="):
            raise NotWorkedOut("the sort order of text")
        return {"=": a == b, "<>": a != b, "!=": a != b, "^=": a != b, "<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}[op]

    def value(self, n: Node) -> Value:
        if n.kind == "string":
            if n.text[1:-1].strip().startswith("$"):
                raise NotWorkedOut("parameters inside text")
            return n.text[1:-1]
        if n.kind == "number":
            return Decimal(n.text)
        if n.kind == "name":
            p = self.ports.get(n.text.lower())
            if p is None:
                raise NotWorkedOut(f"{n.text}, which is not a port")
            return self.port(p)
        if n.kind == "constant" and n.text.upper() in ("NULL", "TRUE", "FALSE"):
            return {"NULL": None, "TRUE": Decimal(1), "FALSE": Decimal(0)}[n.text.upper()]
        if n.kind == "sign":
            v = self.number(n.args[0])
            return None if v is None else -v if n.text == "-" else v
        if n.kind == "not":
            b = self.truth(n.args[0])
            return None if b is None else Decimal(not b)
        if n.kind == "operators":
            return self.operators(n)
        if n.kind == "call":
            return self.call(n.text.upper(), n.args)
        raise NotWorkedOut(n.text)

    def operators(self, n: Node) -> Value:
        op = n.operators[0]
        if op in ("AND", "OR"):  # as the ANSI standard says: NULL AND FALSE is FALSE, NULL AND TRUE is NULL
            found = [self.truth(a) for a in n.args]
            ends = op == "OR"
            return Decimal(ends) if ends in found else None if None in found else Decimal(not ends)
        if op == "||":  # ignores NULL unless everything is NULL
            texts = [x for a in n.args if (x := self.text(a)) is not None]
            return "".join(texts) if texts else None
        if op in ("+", "-", "*", "/", "%"):
            values = [self.number(a) for a in n.args]
            if None in values:
                return None
            out = values[0]
            for o, v in zip(n.operators, values[1:], strict=True):
                if o in ("/", "%") and v == 0:
                    raise RowError("division by zero")
                if o == "%":
                    raise NotWorkedOut("%")
                out = {"+": _MATH.add, "-": _MATH.subtract, "*": _MATH.multiply, "/": _MATH.divide}[o](out, v)
            return out
        if len(n.args) != 2:
            raise NotWorkedOut("several comparisons in a row")
        return Decimal(self.compare(self.value(n.args[0]), op, self.value(n.args[1])))

    def call(self, name: str, args: list[Node]) -> Value:
        if name == "ISNULL" and len(args) == 1:
            return Decimal(self.value(args[0]) is None)
        if name == "IIF" and len(args) == 3:
            b = self.truth(args[0])
            if b is None:
                raise NotWorkedOut("IIF with a condition that is NULL")
            return self.value(args[1] if b else args[2])
        if name == "DECODE" and len(args) >= 4 and len(args) % 2 == 0:
            wanted = self.value(args[0])
            for search, result in zip(args[1:-1:2], args[2:-1:2], strict=True):
                if self.compare(wanted, "=", self.value(search)):
                    return self.value(result)
            return self.value(args[-1])
        if name in ("ERROR", "ABORT") and len(args) == 1:
            raise RowError(f"the expression calls {name}")
        if name == "TO_DATE" and len(args) == 2 and args[1].kind == "string":
            text = self.text(args[0])
            return None if text is None else to_date(text, args[1].text[1:-1])
        if name == "TO_DECIMAL" and len(args) in (1, 2) and (len(args) == 1 or (args[1].kind == "number" and args[1].text.isdigit())):
            v = self.value(args[0])
            if v is None:
                return None
            if isinstance(v, datetime):
                raise NotWorkedOut("TO_DECIMAL of a date")
            if isinstance(v, str):  # the part up to the first character that is not numeric, or 0
                m = _NUMBER_START.match(v)
                v = Decimal(m.group()) if m else Decimal(0)
                if len(v.as_tuple().digits) > 28:
                    raise RowError("more than 28 digits")
                return v.quantize(Decimal(1).scaleb(-int(args[1].text)), ROUND_HALF_UP, _MATH) if len(args) == 2 and int(args[1].text) <= 28 else v
            if len(args) == 2:
                raise NotWorkedOut("TO_DECIMAL of a number with a scale")
            return v
        if name in ("UPPER", "LOWER", "LTRIM", "RTRIM", "LENGTH") and len(args) == 1:
            text = self.text(args[0])
            if text is None:
                return None
            return {"UPPER": text.upper(), "LOWER": text.lower(), "LTRIM": text.lstrip(" "), "RTRIM": text.rstrip(" "), "LENGTH": Decimal(len(text))}[name]
        if name == "CONCAT" and len(args) == 2:
            return self.operators(Node("operators", "||", 0, args, ["||"]))
        if name == "ABS" and len(args) == 1:
            v = self.number(args[0])
            return None if v is None else abs(v)
        raise NotWorkedOut(f"{name} with these arguments")


def evaluate(t: Transformation, port: str, inputs: dict[str, str | None]) -> dict[str, str | None]:
    """{"kind": value | null | error | not_checked, "value", "why"} for one output or variable port."""
    p = t.port(port)
    if p is None:
        return {"kind": "not_checked", "value": None, "why": f"{t.name} has no port {port}."}
    try:
        v = Evaluator(t, inputs).port(p)
    except RowError as exc:
        return {"kind": "error", "value": None, "why": f"{exc}."}
    except (NotWorkedOut, ValueError, ArithmeticError, RecursionError) as exc:
        return {"kind": "not_checked", "value": None, "why": f"CrossSight does not work out {exc}." if isinstance(exc, NotWorkedOut) else str(exc)}
    return {"kind": "null" if v is None else "value", "value": show(v), "why": ""}

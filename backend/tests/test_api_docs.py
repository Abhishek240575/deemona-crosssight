"""docs/api.md lists every route with the permission it checks. Written from the routes themselves:

    API_DOCS_WRITE=1 pytest tests/test_api_docs.py"""

import os
from pathlib import Path

from fastapi.routing import APIRoute

from app.main import app
from app.security.deps import current_context

DOC = Path(__file__).resolve().parents[2] / "docs/api.md"
START, END = "<!-- routes: written by backend/tests/test_api_docs.py -->", "<!-- end of routes -->"


def needs(route):
    found = []
    def walk(d):
        for x in d.dependencies:
            if x.call is not None and x.call.__qualname__.startswith("require."):
                found.append("`" + next(c.cell_contents for c in x.call.__closure__ if hasattr(c.cell_contents, "value")).value + "`")
            elif x.call is current_context:
                found.append("signed in")
            walk(x)
    walk(route.dependant)
    perms = [f for f in found if f != "signed in"]
    if route.path.startswith("/api/ingest/v1/"):
        return "ingestion token"
    return ", ".join(dict.fromkeys(perms)) or ("signed in" if found else "nothing")


def every_route(routes):
    for r in routes:
        if isinstance(r, APIRoute):
            yield r
        elif hasattr(r, "original_router"):  # newer FastAPI keeps included routers whole
            yield from every_route(r.original_router.routes)


def table():
    groups = {}
    for r in every_route(app.routes):
        for m in sorted(r.methods - {"HEAD"}):
            tag = str(r.tags[0]) if r.tags else "health"
            first = (r.endpoint.__doc__ or "").strip().split("\n\n")[0].replace("\n", " ").replace("|", "\\|")
            groups.setdefault(tag, []).append((r.path, m, needs(r), " ".join(first.split())))
    out = [START]
    for tag in sorted(groups):
        out += ["", f"### {tag.replace('-', ' ').capitalize()}", "", "| Method | Path | Needs | Notes |", "|---|---|---|---|"]
        out += [f"| {m} | `{p}` | {n} | {d} |" for p, m, n, d in sorted(groups[tag])]
    return "\n".join([*out, "", END])


def test_the_api_reference_is_current():
    text, new = DOC.read_text(), table()
    body = text[:text.index(START)] + new + text[text.index(END) + len(END):]
    if os.environ.get("API_DOCS_WRITE"):
        DOC.write_text(body)
    assert DOC.read_text() == body, "run this test with API_DOCS_WRITE=1"

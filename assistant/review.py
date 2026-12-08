"""Export an explicitly selected study project to a private, offline review page."""
from __future__ import annotations
import argparse
import json
import sqlite3
import tempfile
from pathlib import Path
from contextlib import closing
from assistant.db.store import Store

MAX_TURNS = 1000
TEMPLATE = Path(__file__).with_name("review.html")

def connect_readonly(path: Path):
    if not path.is_file():
        raise FileNotFoundError(path)
    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only=ON")
    return connection

def list_projects(path: Path):
    with closing(connect_readonly(path)) as db:
        return [dict(r) for r in db.execute("SELECT id, name, status FROM projects ORDER BY created_at DESC")]

def read_project(path: Path, project_id: str):
    with closing(connect_readonly(path)) as db:
        db.execute("BEGIN")
        row = db.execute("SELECT id, name, status FROM projects WHERE id=?", (project_id,)).fetchone()
        if row is None:
            raise ValueError("Project not found")
        groups = [dict(r) for r in db.execute(
            "SELECT id, label, created_at FROM question_groups WHERE project_id=? ORDER BY created_at, id", (project_id,))]
        turns = [dict(r) for r in db.execute("""
            SELECT t.id, t.question_group_id, t.kind, t.status, t.user_text, t.answer, t.image_count, t.created_at
            FROM turns t JOIN question_groups g ON g.id=t.question_group_id
            WHERE g.project_id=? ORDER BY t.created_at, t.id LIMIT ?
            """, (project_id, MAX_TURNS+1))]
        if len(turns) > MAX_TURNS:
            raise ValueError(f"Project exceeds {MAX_TURNS} turns; export refused rather than silently truncating.")
        return {"project": dict(row), "groups": groups, "turns": turns, "demo": False}

def example_project():
    # This creates a real database using the application's Store, not a live LLM call.
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "study.db"
        store = Store(path)
        p = store.create_project("Introduction to probability")
        group = p["group"]["id"]
        store.insert_turn(question_group_id=group, kind="capture", status="success",
                          answer="Conditional probability measures the chance of an event given that another event has occurred. Restrict the sample space to the known condition.",
                          image_count=1)
        store.insert_turn(question_group_id=group, kind="followup", status="success",
                          user_text="How does the denominator change?",
                          answer="The denominator is the probability of the condition. For P(A | B), divide the probability of A and B occurring together by P(B).")
        store.insert_turn(question_group_id=group, kind="note", status="success",
                          user_text="Revisit the difference between P(A | B) and P(B | A).")
        second = store.create_question_group(p["id"], "Independent events")
        store.insert_turn(question_group_id=second["id"], kind="capture", status="success",
                          answer="Independent events do not change one another's probability. For independent A and B, P(A and B) = P(A) × P(B).", image_count=1)
        store.close()
        result = read_project(path, p["id"])
        result["groups"][0]["label"] = "Conditional probability"
        result["demo"] = True
        return result

def render_report(payload, output: Path):
    # JSON embedded as inert text; escape tag openers and Unicode line separators.
    data = json.dumps(payload, ensure_ascii=True).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8") as stream:
        stream.write(TEMPLATE.read_text(encoding="utf-8").replace("__REPORT_DATA__", data, 1))

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, default=Path("memory/assistant.db"))
    parser.add_argument("--project")
    parser.add_argument("--list", action="store_true", dest="list_only")
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if sum((bool(args.project), args.list_only, args.demo)) != 1:
        parser.error("Choose exactly one of --list, --project ID or --demo.")
    if args.list_only:
        print(json.dumps(list_projects(args.database), ensure_ascii=False, indent=2))
        return
    if not args.output:
        parser.error("Specify an output path; the report contains private study text.")
    result = example_project() if args.demo else read_project(args.database, args.project)
    render_report(result, args.output)
    print(f"Saved offline review: {args.output}")

if __name__ == "__main__":
    main()

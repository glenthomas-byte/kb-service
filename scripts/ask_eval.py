"""Ask questions of the `samples` memory the way a client AI does (D-031): query_schema → retrieve → record_answer.
Runs the same service functions the MCP tools call.

  python scripts/ask_eval.py schema                         # the breakdown format and vocabulary
  python scripts/ask_eval.py retrieve <plan.json> [--wide]  # the material (prints JSON)
  python scripts/ask_eval.py record <material_id> <answer.json>   # {answer, cited, confidence, needs_clarification}"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
USER = "samples"


def main(a):
    if a[0] == "schema":
        from kb.services.misc import query_schema
        print(json.dumps(query_schema(USER), indent=1))
    elif a[0] == "retrieve":
        from kb.retrieve.retrieve import retrieve
        m = retrieve(USER, json.loads(Path(a[1]).read_text()), wide="--wide" in a)
        print(m.model_dump_json(indent=1, exclude={"plan"}))
    elif a[0] == "record":
        from kb.retrieve.answers import record_answer
        x = json.loads(Path(a[2]).read_text())
        out = record_answer(USER, a[1], x["answer"], x["cited"], x["confidence"], x.get("needs_clarification"),
                            model="claude-subagent")
        print(json.dumps({"answer_id": out.answer_id, "caveats": out.caveats,
                          "learn_tasks": len(out.learn_tasks) + out.learn_tasks_waiting}))
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])

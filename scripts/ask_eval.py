"""Ask questions of the `samples` memory the way a client AI does (D-031): query_schema → retrieve → record_answer.
Runs the same service functions the MCP tools call.

  python scripts/ask_eval.py schema                         # the breakdown format and vocabulary
  python scripts/ask_eval.py retrieve <plan.json> [--wide]  # the material (prints JSON)
  python scripts/ask_eval.py record <material_id> <answer.json>   # {answer, cited, confidence, needs_clarification}
  python scripts/ask_eval.py find <name>                    # entries by name (ids)
  python scripts/ask_eval.py node <id>                      # one entry with all its facts (link ids, status)
  python scripts/ask_eval.py unconfirmed                    # unconfirmed claims
  python scripts/ask_eval.py correction_schema              # the correction format
  python scripts/ask_eval.py correct <words.txt> [--answer <id>] [--node <id>] [--changes <changes.json>]
  python scripts/ask_eval.py undo <proposal_id>
  python scripts/ask_eval.py timeline [--since D] [--until D] [--entity NAME] [--kinds k1,k2]"""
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
    elif a[0] == "find":
        from kb.services.read import find
        print(find(USER, " ".join(a[1:])).model_dump_json(indent=1))
    elif a[0] == "node":
        from kb.services.read import get_node
        print(get_node(USER, a[1], include_closed_links=True).model_dump_json(indent=1))
    elif a[0] == "unconfirmed":
        from kb.services.review import unconfirmed
        print(unconfirmed(USER, limit=50).model_dump_json(indent=1))
    elif a[0] == "correction_schema":
        from kb.correct.changes import schema_for
        print(json.dumps(schema_for(USER), indent=1))
    elif a[0] == "correct":
        from kb.services.review import correct
        opt = lambda k: a[a.index(k) + 1] if k in a else None
        words = Path(a[1]).read_text().strip()
        changes = json.loads(Path(opt("--changes")).read_text()) if opt("--changes") else None
        out = correct(USER, words, opt("--answer"), opt("--node"), changes=changes)
        print(out.model_dump_json(indent=1))
    elif a[0] == "timeline":
        from kb.timeline.timeline import timeline
        opt = lambda k: a[a.index(k) + 1] if k in a else None
        kinds = opt("--kinds").split(",") if opt("--kinds") else None
        print(timeline(USER, opt("--since"), opt("--until"), kinds, opt("--entity")).model_dump_json(indent=1))
    elif a[0] == "undo":
        from kb.services.review import undo_proposal
        print(undo_proposal(USER, a[1]).model_dump_json(indent=1))
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])

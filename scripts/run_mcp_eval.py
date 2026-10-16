"""Run the MCP evaluation (plan 2.10) with Claude Code in headless mode against a throwaway fixture user.

    .venv/bin/python scripts/run_mcp_eval.py            # needs the `claude` CLI; uses your Claude account
    .venv/bin/python scripts/run_mcp_eval.py --dry-run  # set up the server and print the commands only

The agent may use only read-only tools. Pass mark: ≥ 9 of 10.
"""
import argparse
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
READ_TOOLS = ["find", "get_node", "schema_get", "pending", "get_proposal", "feed_read", "query_schema"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--model", default=None, help="claude --model value (default: your Claude Code default)")
    args = ap.parse_args()
    tmp = Path(tempfile.mkdtemp(prefix="kb-eval-"))
    env = {**os.environ, "KB_USERS_ROOT": str(tmp / "users"), "KB_AUTH_MODE": "local", "KB_LOCAL_USER": "eval"}
    sys.path.insert(0, str(ROOT))
    os.environ.update(env)
    from kb.embed.base import get_embedder
    from kb.store.users import init_user
    from tests.mcp import fixture
    emb = get_embedder()
    init_user("eval", embedder=emb)
    fixture.build("eval", emb)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = subprocess.Popen([str(ROOT / ".venv/bin/kb"), "serve", "--port", str(port)], env=env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(100):
            try:
                import urllib.request
                urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1)
                break
            except Exception:
                time.sleep(0.2)
        cfg = tmp / "mcp.json"
        cfg.write_text(json.dumps({"mcpServers": {"kbeval": {"type": "http", "url": f"http://127.0.0.1:{port}/mcp"}}}))
        allowed = ",".join(f"mcp__kbeval__{t}" for t in READ_TOOLS)
        qa = [(q.findtext("question"), q.findtext("answer")) for q in
              ET.parse(ROOT / "tests" / "mcp" / "evaluation.xml").getroot()]
        passed = 0
        for i, (q, want) in enumerate(qa, 1):
            prompt = (f"Use only the kbeval tools to answer from the user's knowledge base. Question: {q}\n"
                      "Finish with one line: ANSWER: <answer>")
            cmd = ["claude", "-p", prompt, "--mcp-config", str(cfg), "--allowedTools", allowed,
                   "--strict-mcp-config", "--output-format", "json"] + (["--model", args.model] if args.model else [])
            if args.dry_run:
                print(" ".join(cmd[:3]) + " …")
                continue
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
            text = json.loads(r.stdout).get("result", "") if r.stdout.strip().startswith("{") else r.stdout
            m = re.search(r"ANSWER:\s*(.+)", text)
            got = (m.group(1) if m else text).strip().strip(".").lower()
            ok = got == want.lower()
            passed += ok
            print(f"{'PASS' if ok else 'FAIL'} {i:2}. {q}\n        expected {want!r}, got {got!r}")
        if not args.dry_run:
            print(f"\n{passed}/{len(qa)} correct — {'PASS' if passed >= 9 else 'FAIL'} (need ≥ 9)")
            return 0 if passed >= 9 else 1
        return 0
    finally:
        server.terminate()


if __name__ == "__main__":
    sys.exit(main())

"""Prototype configuration. Disposable code (see DECISIONS.md D-013)."""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT.parent / ".env")

DATA_DIR = Path(os.environ.get("KB_PROTO_DATA", ROOT / "data"))
SAMPLES_DIR = ROOT.parent.parent / "samples"
PROMPTS_DIR = ROOT / "prompts"

ME_NAME = "Glen Thomas"

# Groq free tier; limits are per model, so tasks are spread across models.
# Each task lists fallbacks used when a model's daily token budget is exhausted.
MODELS = {
    "triage": ["openai/gpt-oss-20b", "qwen/qwen3.8-27b"],
    "extract": ["openai/gpt-oss-120b", "qwen/qwen3.8-27b"],
    "answer": ["qwen/qwen3.8-27b", "openai/gpt-oss-120b"],
    "decompose": ["openai/gpt-oss-20b", "qwen/qwen3.8-27b"],
}
REASONING_EFFORT = {"triage": "low", "extract": "medium", "answer": "low", "decompose": "low"}

# "auto": proposals are applied immediately and flagged ones queued for review.
# "approve": proposals wait for accept() before touching the graph.
MODE = os.environ.get("KB_PROTO_MODE", "auto")

# Plan policy (config.yaml auto_confirm) — used to compute would_auto_confirm.
AUTO_CONFIRM_MIN_LINK_CONFIDENCE = 0.90
# Alternative policy (D-015 option B): only these need review.
REVIEW_B_MIN_CONFIDENCE = 0.70

MAX_CANDIDATES = 40
MAX_EXISTING_LINKS = 60

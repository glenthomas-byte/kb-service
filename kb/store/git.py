"""Git for the knowledge area only (plan 1.11, D-019). Plain subprocess calls; git >= 2.30."""
import subprocess
from pathlib import Path

from kb import config


class GitError(RuntimeError):
    pass


GC_EVERY = 500                                  # Phase 13 finding: history was never packed between daily jobs


def _proc(repo: Path, *args: str) -> subprocess.CompletedProcess:
    author = config.get("git", "author", default="kb-service <kb@local>")
    name, _, email = author.partition(" <")
    env_args = ["-c", f"user.name={name}", "-c", f"user.email={email.rstrip('>')}",
                "-c", "commit.gpgsign=false", "-c", "core.quotepath=false"]
    return subprocess.run(["git", "-C", str(repo), *env_args, *args], capture_output=True, text=True)


def _run(repo: Path, *args: str, check: bool = True) -> str:
    r = _proc(repo, *args)
    if check and r.returncode != 0:
        raise GitError(f"git {' '.join(args)}: {r.stderr.strip() or r.stdout.strip()}")
    return r.stdout


def enabled() -> bool:
    return bool(config.get("git", "enabled", default=True))


def init(repo: Path, gitignore: str) -> str | None:
    if not enabled():
        return None
    repo.mkdir(parents=True, exist_ok=True)
    _run(repo, "init", "-q", "-b", "main")
    tune(repo)
    (repo / ".gitignore").write_text(gitignore)
    return commit(repo, "init user")


TUNING = (("core.splitIndex", "true"), ("core.untrackedCache", "true"), ("index.version", "4"))


def tune(repo: Path) -> None:
    """A commit rewrites git's index of every file (10 MB at 75k messages); with a split index only the changes are
    written (D-039 item 5). Set on new repositories and by rebuild on older ones."""
    if not enabled():
        return
    for k, v in TUNING:
        _run(repo, "config", k, v)


def commit(repo: Path, message: str, paths: list[Path] | None = None) -> str | None:
    """Stage `paths` (or everything not ignored) and commit. Returns the sha, or None if nothing changed."""
    if not enabled():
        return None
    if paths:
        rel = [str(Path(p).resolve().relative_to(repo.resolve())) for p in paths]
        for i in range(0, len(rel), 500):
            _run(repo, "add", "-A", "--", *rel[i:i + 500])
    else:
        _run(repo, "add", "-A")
    r = _proc(repo, "commit", "-q", "-m", message)
    if r.returncode != 0:
        if "nothing to commit" in r.stdout or "nothing added to commit" in r.stdout:
            return None
        raise GitError(f"git commit: {r.stderr.strip() or r.stdout.strip()}")
    sha = _head_file(repo) or _run(repo, "rev-parse", "HEAD").strip()
    if int(sha[:6], 16) % GC_EVERY == 0:           # about one commit in GC_EVERY: pack loose objects if many
        _proc(repo, "gc", "--auto", "--quiet")
    return sha


def _head_file(repo: Path) -> str | None:
    """HEAD's sha read from .git directly (a branch just committed to has a loose ref): one process fewer per
    commit (Phase 13 finding). None when it cannot be read that way (packed refs, detached HEAD)."""
    try:
        head = (repo / ".git" / "HEAD").read_text().strip()
        if not head.startswith("ref: "):
            return None
        sha = (repo / ".git" / head[5:]).read_text().strip()
        return sha if len(sha) == 40 else None
    except OSError:
        return None


def head(repo: Path) -> str | None:
    r = _run(repo, "rev-parse", "HEAD", check=False).strip()
    return r or None


def log(repo: Path, n: int = 20) -> list[dict]:
    out = _run(repo, "log", f"-n{n}", "--pretty=format:%H%x09%aI%x09%s")
    return [dict(zip(("sha", "date", "message"), line.split("\t", 2))) for line in out.splitlines() if line]


def count(repo: Path) -> int:
    return int(_run(repo, "rev-list", "--count", "HEAD").strip())


def bundle(repo: Path, out_path: Path) -> Path:
    out_path = Path(out_path).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    _run(repo, "bundle", "create", str(out_path), "--all")
    return out_path

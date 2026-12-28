"""Audit Git's index, including staged contents. Never print matched credentials."""
import re
import subprocess
from pathlib import PurePosixPath
from urllib.parse import unquote

PRIVATE = {".env", ".compose.env", ".venv", "analysis_logs", "data", "notes", "private",
           "backend-walkthrough.md", "__pycache__", ".DS_Store"}
SECRET = re.compile(rb"(?<![\w-])(?:sk-[A-Za-z0-9_-]{24,}|gh[pousr]_[a-zA-Z0-9]{30,}|"
                    rb"github_pat_\w{40,}|-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----)")
LINK = re.compile(r"\]\(([^\s)]+)\)")


def git(*args):
    return subprocess.check_output(["git", *args])


def excluded(name):
    path = PurePosixPath(name)
    return (bool(PRIVATE.intersection(path.parts)) or path.match("*-study*.md")
            or path.suffix in {".key", ".pem", ".db", ".sqlite", ".sqlite3", ".log", ".zip", ".pyc"}
            or (path.name.startswith(".env.") and path.name != ".env.example"))


def check():
    import posixpath
    paths = set(git("ls-files", "-z").decode().strip("\0").split("\0"))
    issues = []
    for name in sorted(paths):
        if excluded(name):
            issues.append(f"private path {name}")
            continue
        content = git("show", ":" + name)
        if SECRET.search(content):
            issues.append(f"possible credential in {name}")
        if name.endswith(".md") and not name.startswith("evals/"):
            for url in LINK.findall(content.decode()):
                target = unquote(url.split("#")[0])
                if not target or "://" in target or target.startswith("mailto:"):
                    continue
                key = posixpath.normpath(posixpath.join(posixpath.dirname(name), target))
                if key not in paths and not any(p.startswith(key + "/") for p in paths):
                    issues.append(f"broken link in {name} to {key}")
    if issues:
        raise SystemExit("\n".join(issues))
    print(f"Checked {len(paths)} staged files and documentation links")


if __name__ == "__main__":
    check()

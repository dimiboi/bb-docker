"""Flag newly embedded programs without blocking unrelated edits to legacy files."""
import ast
from collections import Counter
from pathlib import Path
import re
import subprocess
import sys


# Match script syntax, not every multiline string (e.g. JSON and test data).
SCRIPT = re.compile(
    r"^\s*(?:#!|set -[a-z]*[eu]|(?:if|for|while|case|test|def|class|import|from)\s+"
    r"|(?:FROM|RUN|COPY|CMD|ENTRYPOINT)\s+|(?:docker|exec|echo|printf|exit|return|const|function)\s+)",
    re.MULTILINE,
)
HEREDOC = re.compile(
    r"^[^#\n]*\b(?:bash|sh|python3?|node|docker build)\b[^\n]*?(?<!<)<<-?(?!<)\s*['\"]?(\w+)['\"]?"
    r"[^\n]*\n.*?^\s*\1\s*$", re.MULTILINE | re.DOTALL,
)
INLINE = re.compile(r"""\b(?:sh|bash|python3?|node)\s+-\w*[ce]\s+(['"])(.*?)\1""", re.DOTALL)


def programs(path, source):
    if path.suffix == ".py":
        tree = ast.parse(source, filename=str(path))
        docs = {node.value for node in ast.walk(tree) if isinstance(node, ast.Expr)}
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and node not in docs:
                value = node.value.strip()
                if "\n" in value and SCRIPT.search(value):
                    yield node.lineno, value
    elif (path.suffix in (".sh", ".Dockerfile") or path.name == "Dockerfile"
          or source.startswith(("#!/bin/sh", "#!/bin/bash"))):
        for pattern in (HEREDOC, INLINE):
            for match in pattern.finditer(source):
                if "\n" in match[0]:
                    yield source.count("\n", 0, match.start()) + 1, match[0]


def additions(path, before, after):
    existing = Counter(code for _, code in programs(path, before))
    for line, code in programs(path, after):
        if existing[code]:
            existing[code] -= 1
        else:
            yield line


def git(*args):
    return subprocess.check_output(["git", *args])


def main(base):
    base = git("rev-parse", "--verify", base + "^{commit}").decode().strip()
    old = set(git("ls-tree", "-r", "--name-only", "-z", base).decode().split("\0"))
    paths = git("diff", "--no-renames", "--diff-filter=AM", "--name-only", "-z", base, "--")
    failed = False
    for name in paths.decode().split("\0"):
        path = Path(name)
        if not name or path.is_symlink() or not path.is_file():
            continue
        data = path.read_bytes()
        if b"\0" in data:
            continue
        before = git("show", f"{base}:{name}") if name in old else b""
        for line in additions(path, before.decode(errors="replace"), data.decode(errors="replace")):
            print(f"{name}:{line}: Move the embedded program to a standalone file.")
            failed = True
    return failed


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))

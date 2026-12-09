"""Pre-review verification gates.

A run once shipped a storefront whose JavaScript loaded an ES module over
``file://``, so the page rendered blank while every other check reported the
files as present. Nothing in the loop ever *ran* the delivered code: the
reviewer read it. These gates close that hole by executing each change before
review, so a syntactic or structural defect is caught by a command rather than
by an opinion.

Every check records the command it ran and its exit code, so a failure is
reproducible and the feedback a worker receives can say exactly what failed.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess  # nosec B404: subprocess imported for internal verification checks; values not user-controlled
import sys
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

#: Extensions this module can gate, and the checker that runs them.
_SYNTAX_CHECKERS = {
    ".py": "python-compile",
    ".js": "node-check",
    ".mjs": "node-check",
    ".cjs": "node-check",
    ".json": "json-parse",
}


@dataclass
class FileCheck:
    """The outcome of gating one delivered file.

    ``ok`` is three-valued, like a criterion verdict: ``True`` = an executed
    check passed, ``False`` = it failed, ``None`` = no executed check applied
    (unchecked file type, or the checker's tool is unavailable). A ``None``
    must never be rendered as a pass, and never as a failure: the gate only
    fails on ``False``.
    """

    path: str
    ok: Optional[bool]
    kind: str                       # missing | empty | syntax | parsed | unchecked | skipped
    command: str = ""
    exit_code: Optional[int] = None
    detail: str = ""
    checker: str = ""

    def as_event_data(self) -> Dict[str, Any]:
        """Payload for a recorded event, with no sensitive content."""

        return {
            "path": self.path,
            "kind": self.kind,
            "checker": self.checker,
            "command": self.command,
            "exit_code": self.exit_code,
            "ok": self.ok,
        }


@dataclass
class VerificationResult:
    """Every gate run for one task's changes, plus the overall verdict.

    ``failures`` are checks that ran and failed — the only ones that force
    rework. ``unverified`` are files no executed check applied to: they are
    reported by name so the verdict never rests on a check that did not run.
    """

    checks: List[FileCheck] = field(default_factory=list)
    failures: List[str] = field(default_factory=list)
    unverified: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.failures

    def as_event_data(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "checks": [check.as_event_data() for check in self.checks],
            "failures": self.failures,
            "unverified": self.unverified,
        }


def _normalise(path: str) -> str:
    # Strip the exact "./" prefix, never leading dots: ".agent_tasks/task.json"
    # is a real dot-directory, not a redundant one (lstrip once mangled it).
    cleaned = path.replace("\\", "/")
    if cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned


def _run(command: Sequence[str], timeout: float = 30.0) -> Tuple[int, str]:
    """Run *command*, returning its exit code and combined output."""

    try:
        completed = subprocess.run(
            list(command),
            capture_output=True,
            text=True,
            timeout=timeout,
        )  # nosec B603 B404: argv is fixed list from parameter, values not user-controlled
    except (subprocess.TimeoutExpired, OSError) as exc:
        return 124, f"{type(exc).__name__}: {exc}"
    output = ""
    for stream in (completed.stdout, completed.stderr):
        if stream:
            output += stream
    return completed.returncode, output[:2000]


def check_path(path: str) -> FileCheck:
    """Gate one file: it must exist, be non-empty, and parse."""

    if not os.path.isfile(path):
        return FileCheck(path=path, ok=False, kind="missing",
                         detail=f"{os.path.basename(path)} does not exist")

    try:
        with open(path, "rb") as handle:
            payload = handle.read()
    except OSError as exc:
        return FileCheck(path=path, ok=False, kind="unreadable",
                         detail=f"{type(exc).__name__}: {exc}")

    if not payload.strip():
        return FileCheck(path=path, ok=False, kind="empty",
                         detail="file is empty")

    extension = os.path.splitext(path)[1].lower()
    checker = _SYNTAX_CHECKERS.get(extension)

    if checker == "python-compile":
        code, output = _run([sys_python(), "-m", "py_compile", path])
        return FileCheck(
            path=path, ok=code == 0, kind="syntax" if code else "parsed",
            command=f"{sys_python()} -m py_compile {os.path.basename(path)}",
            exit_code=code, detail=output, checker=checker,
        )

    if checker == "node-check":
        node = shutil.which("node")
        if node is None:
            return FileCheck(path=path, ok=None, kind="skipped",
                             checker=checker,
                             detail="node is not installed; syntax not gated")
        code, output = _run([node, "--check", path])
        return FileCheck(
            path=path, ok=code == 0, kind="syntax" if code else "parsed",
            command=f"node --check {os.path.basename(path)}",
            exit_code=code, detail=output, checker=checker,
        )

    if checker == "json-parse":
        import json

        try:
            json.loads(payload.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            return FileCheck(path=path, ok=False, kind="syntax",
                             command="json-parse", exit_code=1,
                             detail=str(exc), checker=checker)
        return FileCheck(path=path, ok=True, kind="parsed",
                         command="json-parse", exit_code=0, checker=checker)

    # No checker exists for this file type: nothing ran, so nothing passed.
    return FileCheck(path=path, ok=None, kind="unchecked", checker="",
                     detail=f"no syntax checker for {extension or 'no extension'}")


def sys_python() -> str:
    return sys.executable


def verify_scope(
    scope: Sequence[str],
    *,
    workspace: str,
    changed: Sequence[str],
) -> List[FileCheck]:
    """Gate every changed file, reporting a result for each one.

    A declared file that does not exist is reported, never silently skipped:
    the point of the gate is that "the worker said it wrote this" gets checked.
    """

    results: List[FileCheck] = []
    for relative in changed:
        normalised = _normalise(relative)
        path = os.path.join(workspace, normalised)
        results.append(check_path(path))
    return results


def verify_changes(
    scope: Sequence[str],
    *,
    workspace: str,
    changed: Sequence[str],
) -> VerificationResult:
    """Gate a task's changes and fold them into one verdict."""

    checks = verify_scope(scope, workspace=workspace, changed=changed)
    result = VerificationResult(checks=checks)
    for check in checks:
        if check.ok is False:
            if check.kind == "missing":
                result.failures.append(
                    f"declared file {os.path.basename(check.path)} does not exist"
                )
            elif check.kind == "empty":
                result.failures.append(
                    f"declared file {os.path.basename(check.path)} is empty"
                )
            elif check.kind == "syntax":
                result.failures.append(
                    f"{os.path.basename(check.path)} failed its syntax check"
                    f" ({check.command}, exit {check.exit_code}): {check.detail.strip()[:400]}"
                )
            elif check.kind == "unreadable":
                result.failures.append(
                    f"{os.path.basename(check.path)} could not be read:"
                    f" {check.detail.strip()[:200]}"
                )
            else:
                result.failures.append(
                    f"{os.path.basename(check.path)} failed its"
                    f" {check.kind or 'delivery'} check"
                )
        elif check.ok is None:
            # Nothing executed for this file. Report it by name rather than
            # letting the gate's silence read as a pass.
            result.unverified.append(
                f"{os.path.basename(check.path)} was not checked"
                f" ({check.kind}: {check.detail.strip()[:120]})"
            )
    return result


# --------------------------------------------------------------------- criteria
#
# Criterion patterns that can be decided from the delivered files alone. Each
# entry is (matcher, description); the first pattern that matches wins.
#
# A criterion that no pattern decides returns ok=None (kind "unverified") and is
# never reported as a pass. That distinction is the whole point: a reviewer that
# reads code invents results, so silence must not look like success.


@dataclass
class CriterionCheck:
    """The deterministic verdict on one acceptance criterion."""

    criterion: str
    ok: Optional[bool]
    kind: str                       # met | unmet | unverified
    evidence: str = ""
    command: str = ""

    def as_event_data(self) -> Dict[str, Any]:
        return {
            "criterion": self.criterion[:300],
            "ok": self.ok,
            "kind": self.kind,
            "evidence": self.evidence[:600],
            "command": self.command,
        }


def _read(workspace: str, relative: str) -> tuple:
    path = os.path.join(workspace, _normalise(relative))
    if not os.path.isfile(path):
        return None, f"{_normalise(relative)} does not exist"
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            return handle.read(), ""
    except OSError as exc:
        return None, f"{type(exc).__name__}: {exc}"


def _files_text(workspace: str, files: Sequence[str]) -> tuple:
    """Concatenate the delivered files, for criteria that span them."""

    text = ""
    seen = 0
    for relative in files:
        content, error = _read(workspace, relative)
        if content is None:
            return None, error
        text += content + "\n"
        seen += 1
    if seen == 0:
        return None, "no files to check"
    return text, ""


def check_criterion(
    criterion: str,
    *,
    workspace: str,
    files: Sequence[str],
) -> CriterionCheck:
    """Decide one acceptance criterion mechanically where possible.

    ``text`` is the criterion, ``body`` is the delivered code. Mixing the two
    up is how a checker ends up searching a criterion for its own keywords.
    """

    # Extract paths from the ORIGINAL criterion text so that snake_case
    # paths like "docs/simon_game_prd.md" are preserved whole.  The
    # _criterion_text() normalization is still used for keyword matching
    # (e.g. "exist"/"present" token detection).
    paths = _extract_paths(criterion)

    text = _criterion_text(criterion)
    if paths and ("exist" in text or "present" in text):
        missing = [
            candidate for candidate in paths
            if not os.path.isfile(os.path.join(workspace, _normalise(candidate)))
            and not any(
                _normalise(f).lower() == _normalise(candidate).lower() or
                os.path.basename(_normalise(f)).lower() == os.path.basename(_normalise(candidate)).lower() or
                _normalise(f).lower().endswith("/" + _normalise(candidate).lower())
                for f in files or []
            )
        ]
        if missing:
            return CriterionCheck(
                criterion, False, "unmet",
                evidence=f"{_normalise(missing[0])} does not exist",
                command="exists",
            )
        return CriterionCheck(
            criterion, True, "met",
            evidence=f"all named files exist: {', '.join(_normalise(p) for p in paths)}",
            command="exists",
        )

    body, error = _files_text(workspace, files) if files else (None, "no files supplied")
    if body is None:
        # No delivered text to decide against; do not pretend otherwise.
        return CriterionCheck(criterion, None, "unverified",
                              evidence=error or "no files supplied",
                              command="read-files")

    low = body.lower()

    # "at least N <things>"
    match = re.search(r"at least\s+(\d+)\s+([a-z_ ]+?)\b", text)
    if match:
        wanted = int(match.group(1))
        found = _count_noun(body, match.group(2).strip())
        if found is not None:
            return CriterionCheck(
                criterion, found >= wanted,
                "met" if found >= wanted else "unmet",
                evidence=f"found {found}, needed at least {wanted}",
                command="count",
            )

    # "unique" ids / names
    if "unique" in text:
        duplicates = _duplicate_ids(body)
        if duplicates is not None:
            if duplicates:
                return CriterionCheck(
                    criterion, False, "unmet",
                    evidence="duplicate values: " + ", ".join(duplicates[:5]),
                    command="unique-check",
                )
            return CriterionCheck(criterion, True, "met",
                                  evidence="all id values are distinct",
                                  command="unique-check")

    # "imports X" / "import from X"
    if "import" in text:
        modules = [
            os.path.splitext(os.path.basename(path))[0]
            for path in paths
            if os.path.splitext(path)[1] in (".js", ".mjs", ".cjs", ".ts", ".tsx")
        ]
        imported = [
            module for module in modules
            if re.search(rf"from\s+['\"][^'\"]*{re.escape(module)}", body)
            or re.search(rf"require\(\s*['\"][^'\"]*{re.escape(module)}", body)
        ]
        if imported:
            return CriterionCheck(
                criterion, True, "met",
                evidence=f"found an import of {', '.join(sorted(set(imported)))}",
                command="grep import",
            )
        if modules:
            return CriterionCheck(
                criterion, False, "unmet",
                evidence=f"no import of {', '.join(sorted(set(modules)))}"
                         " in the delivered files",
                command="grep import",
            )

    # "defines/def <name>" / "<name> function"
    match = re.search(
        r"\b(?:def|defines|define)\s+(?:a\s+|an\s+|the\s+)?([A-Za-z_][A-Za-z0-9_]*)\b", text
    )
    if match:
        name = match.group(1)
        defined = bool(re.search(rf"\b(?:def|function)\s+{re.escape(name)}\b", body))
        return CriterionCheck(
            criterion, defined, "met" if defined else "unmet",
            evidence=f"'{name}' {'is' if defined else 'is not'} defined"
                     " in the delivered files",
            command=f"grep definition {name}",
        )

    # media queries / responsive
    if "media quer" in text or "responsive" in text or "@media" in text:
        found = "@media" in body
        return CriterionCheck(
            criterion, found, "met" if found else "unmet",
            evidence="@media found in the delivered CSS" if found
                     else "no @media rule in the delivered files",
            command="grep @media",
        )

    # "contains/includes/has <something>"
    match = re.search(
        r"\b(?:contains?|includes?|has)\s+(?:an?\s+|the\s+)?([A-Za-z0-9_ \-/.'\"=]{2,80})", text
    )
    if match:
        captured = match.group(1)
        quoted = re.findall(r"['\"`]([^'\"`]{1,60})['\"`]", captured)
        if len(quoted) >= 2:
            # Several literals named at once ("the literal \"name\" and
            # \"price\" keys") means all of them must be present.
            missing = [
                item for item in quoted if item.lower() not in low
            ]
            found = not missing
            return CriterionCheck(
                criterion, found, "met" if found else "unmet",
                evidence=(
                    f"all named literals present: {', '.join(quoted)}"
                    if found
                    else f"missing: {', '.join(missing)}"
                ),
                command=f"grep {', '.join(quoted)}",
            )
        needle = _clean_needle(captured)
        # "includes sections: Overview, Hero Section, Footer" — and every other
        # "contains X: a, b, c" list — names several literals after a colon.
        # The capture above stops at the colon, so without this the checker
        # greps for the bare category noun ("sections") and fails correct
        # work that names each section as a heading.
        list_match = re.search(
            r"\b(?:contains?|includes?|has)\s+(?:an?\s+|the\s+)?"
            r"[A-Za-z0-9_ \-/]{1,40}\s*:\s*(.+)",
            text,
        )
        if list_match:
            items = [
                item.strip().strip(".\"'`")
                for item in re.split(r",|\band\b", list_match.group(1))
            ]
            items = [item for item in items if len(item) >= 3]
            if items:
                missing = [item for item in items if item.lower() not in low]
                found = not missing
                return CriterionCheck(
                    criterion, found, "met" if found else "unmet",
                    evidence=(
                        f"all named items present: {', '.join(items)}"
                        if found
                        else f"missing: {', '.join(missing)}"
                    ),
                    command=f"grep {', '.join(items)}",
                )
        if needle and re.match(
            r"(zero|one|two|three|four|five|six|seven|eight|nine|ten|\d+)(\b|-)",
            needle,
        ):
            # "a three-item menu list" trims down to the numeral: a bare count
            # word is not a literal any file can contain, so it describes the
            # work rather than naming it — unverified, never unmet.
            return CriterionCheck(
                criterion, None, "unverified",
                evidence=(
                    f"'{needle}' is a count, not a literal;"
                    " no mechanical check can decide it"
                ),
                command="none",
            )
        if needle and _is_prose_needle(needle):
            # "contains a short haiku about a cat" describes the file's content,
            # not a literal: no file can ever contain that exact phrase, so
            # grepping for it fails correct work on every attempt. A live run
            # stopped on exactly that dead end. Prose stays unverified for a
            # human, never unmet.
            return CriterionCheck(
                criterion, None, "unverified",
                evidence=(
                    f"'{needle}' describes content, not a literal;"
                    " no mechanical check can decide it"
                ),
                command="none",
            )
        if needle and not re.match(
            r"(at least|at most|exactly|no more than|no fewer than)\b", needle
        ):
            # Case-sensitive first: an identifier like 'const menuItems' must
            # match its real spelling, and a needle that only differs in case
            # is reported as such instead of being silently lower-cased away.
            found = needle in body
            if found:
                how = "found in"
            elif needle.lower() in low:
                found = True
                how = "found in (case-insensitively) in"
            else:
                # Never report a miss as a hit: the evidence must match the
                # verdict, or a rework loop cannot trust what it is told.
                how = "not found in"
            return CriterionCheck(
                criterion, found, "met" if found else "unmet",
                evidence=f"'{needle}' {how} the delivered files",
                command=f"grep {needle}",
            )

    return CriterionCheck(criterion, None, "unverified",
                          evidence="no deterministic check matches this criterion",
                          command="none")


_TRAILING_NOUNS = (
    "button", "element", "block", "section", "page", "file", "module",
    "function", "rule", "field", "form", "list", "grid", "style", "s",
    # "contains an addEventListener call" means the identifier, not the noun.
    "call",
)

#: Filler words a planner puts between "contains" and the thing itself.
_NEEDLE_FILLER = ("literal", "text", "string", "value", "exact", "word")

#: Words too generic to search for: a needle this weak would "match" almost
#: anything and turn an unverifiable criterion into a false pass.
_NEEDLE_STOPWORDS = frozenset(
    {"the", "and", "for", "with", "from", "that", "this", "an", "a", "of", "in"}
)


def _is_prose_needle(needle: str) -> bool:
    """True when a "contains" object is a description of content, not a literal.

    Articles and connectives that survive cleaning ("short haiku about a cat",
    "a page with a header") mark the object as the planner's English rather
    than a string the delivered file can contain. Searching for such a phrase
    can only produce a false failure, so the criterion stays unverified.
    """

    words = [word.lower().strip(",.;:!?\"'()") for word in needle.split()]
    words = [word for word in words if word]
    if not words:
        return True
    prose_markers = set(_NEEDLE_STOPWORDS) | {"about"}
    return any(word in prose_markers for word in words)


def _clean_needle(raw: str) -> str:
    """Extract the thing a criterion says a file contains.

    A planner writes ``contains the literal 'const menuItems'`` and means the
    identifier, not the English around it: the filler word and the quoting
    characters are prose, so they are stripped before the search. Without this
    the checker searches for ``literal 'const menuitems'`` and every rework
    attempt fails identically on work that is actually correct.
    """

    needle = _trim_trailing_nouns(raw.strip())
    words = needle.split()
    while words and words[0].lower() in _NEEDLE_FILLER:
        words = words[1:]
    needle = " ".join(words).strip()
    # A phrase ending in a literal ("a form with id=\"contact-form\"") means
    # that literal: the words before it are the planner's prose, not the
    # search target.
    trailing_literal = re.search(
        r"([A-Za-z_][\w.-]*\s*=\s*['\"][^'\"]{1,60}['\"])$", needle
    ) or re.search(r"(['\"][^'\"]{1,60}['\"])$", needle)
    if trailing_literal:
        needle = trailing_literal.group(1).strip()
    if len(needle) >= 2 and needle[0] == needle[-1] and needle[0] in "'\"`":
        needle = needle[1:-1].strip()
    elif needle.startswith(("'", '"', "`")):
        needle = needle[1:].strip()
        if needle.endswith(("'", '"', "`")):
            needle = needle[:-1].strip()
    if len(needle) < 3 or needle.lower() in _NEEDLE_STOPWORDS:
        # Nothing searchable survived the cleanup; the caller reports the
        # criterion as unverified rather than "matching" a stop word.
        return ""
    return needle


def _trim_trailing_nouns(needle: str) -> str:
    words = needle.split()
    while len(words) > 1 and words[-1] in _TRAILING_NOUNS:
        words.pop()
    return " ".join(words).lower()


def _criterion_text(criterion: str) -> str:
    return str(criterion).lower().replace("_", " ").strip()


# ---------------------------------------------------------------------------
# Criterion classifier: categorises acceptance criteria into three kinds.
# ---------------------------------------------------------------------------
#
# Kind (a): Mechanically checkable — `check_criterion` can decide True/False.
#   Examples: file existence, "at least N functions", unique IDs, etc.
#
# Kind (b): Agent-verifiable — the auditor can evidence from delivered files
#   (e.g. footer text, link targets).  These are not auto-checked by
#   `check_criterion` but can be verified by inspection of the code.
#
# Kind (c): NOT agent-verifiable — requires human / manual verification.
#   Phrases like "manual", "visual", "renders correctly in a browser",
#   "user experience", "subjective", "look and feel", "ux", "display".
#   These MUST NEVER set acceptance_blocked or force rework.
#   The classifier errs on the side of kind (c) (false-negative safe).
#
_KW_C = frozenset(
    {
        "manual",
        "visual",
        "renders correctly in a browser",
        "user experience",
        "subjective",
        "look and feel",
        "ux",
        "display",
    }
)


def classify_criterion(criterion: str) -> str:
    """Return the kind of an acceptance criterion: 'a', 'b', or 'c'.

    - Kind (a): mechanically checkable by ``check_criterion``.
    - Kind (b): agent-verifiable by inspecting delivered files.
    - Kind (c): human / manual verification required — never blocks acceptance.

    The function prefers kind (c) (false-negative safe): if any kind-(c)
    keyword is present, the criterion is classified as 'c' regardless of
    other signals.
    """
    text = _criterion_text(criterion)
    # Check kind-(c) keywords first (false-negative safe)
    for kw in _KW_C:
        if kw in text:
            return "c"
    # Check kind (a) patterns that check_criterion handles.
    # "at least N <noun>"
    if re.search(r"at least\s+\d+\s+[a-z_ ]+", text):
        return "a"
    # "exists" / "present" with a file path token
    if ("exist" in text or "present" in text) and re.search(
        r"[a-zA-Z0-9_][a-zA-Z0-9_./\\-]*\.[a-zA-Z0-9]{1,5}", text
    ):
        return "a"
    # "unique" ids / names
    if "unique" in text:
        return "a"
    # Fall through to 'b' for agent-verifiable or 'c' for human-only.
    return "b"


def _extract_paths(text: str) -> List[str]:
    """Every file-like token in the criterion, most specific first."""

    found = re.findall(r"([A-Za-z0-9_][A-Za-z0-9_./\\-]*\.[A-Za-z0-9]{1,5})", text)
    seen, ordered = set(), []
    for candidate in found:
        if candidate not in seen:
            seen.add(candidate)
            ordered.append(candidate)
    return ordered


def _count_noun(body: str, noun: str) -> Optional[int]:
    noun = _singular(noun)
    if noun in ("function",):
        return len(re.findall(r"\b(?:def|function)\s+[A-Za-z_]", body))
    if noun in ("test", "spec"):
        return len(re.findall(r"\bdef\s+test_", body))
    if noun in ("product", "item", "entry", "record"):
        return len(re.findall(r"\bid\s*[:=]", body)) or _count_name_keys(body)
    if noun in ("id",):
        return len(re.findall(r"\bid\s*[:=]", body))
    if noun in ("component", "class", "interface"):
        return len(re.findall(r"\b(?:class|interface)\s+[A-Za-z_]", body))
    return None


def _singular(word: str) -> str:
    word = word.strip().lower()
    if word.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if word.endswith("ses") and len(word) > 4:
        return word[:-2]
    if word.endswith("s") and not word.endswith("ss") and len(word) > 3:
        return word[:-1]
    return word


def _count_name_keys(body: str) -> int:
    return len(re.findall(r"^\s{2,4}name\s*:", body, re.MULTILINE))


def _duplicate_ids(body: str) -> Optional[List[str]]:
    values = re.findall(r"\bid\s*[:=]\s*['\"]([^'\"]+)['\"]", body)
    if not values:
        return None
    seen = set()
    duplicates = []
    for value in values:
        if value in seen and value not in duplicates:
            duplicates.append(value)
        seen.add(value)
    return duplicates


__all__ = ["CriterionCheck", "FileCheck", "VerificationResult", "check_criterion",
           "classify_criterion", "check_path", "verify_changes", "verify_scope"]
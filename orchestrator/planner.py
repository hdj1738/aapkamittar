"""Task analysis and plan generation.

Planning is a model call performed by the existing ``task_planner`` role.
Output is validated against the plan contract before anything executes, and a
rejected plan is returned to the planner with the exact validation errors,
within a bounded number of attempts.

Fallback: when the planner exhausts its attempts, a deterministic single-task
plan is constructed from the request text instead of raising
ModelResponseError.  The fallback inferrs the target directory from path-like
tokens in the request, then picks the first PLAN_ROLES role whose writable set
(per the permission manifest) covers that scope.  If no role covers the scope,
the original raise is preserved (never invents an out-of-envelope plan).
The feature is controlled by the ORCHESTRATOR_PLAN_FALLBACK environment variable
(default on = fallback active; "0"/"false" disables and restores the old raise).
"""

from __future__ import annotations

import os
import posixpath
import re
from dataclasses import dataclass, field
from typing import List, Optional, Sequence, cast

from .agents import AgentRegistry, Dispatcher
from .capabilities import PlanViolation, reassign_plan
from .contracts import Plan, PlannedTask, normalize_plan
from .errors import ConfigurationError, ModelResponseError
from .models import ModelResponse, extract_json

_MAX_PLAN_TASKS = 12


@dataclass
class TaskAnalysis:
    complexity: str
    candidate_roles: List[str]
    requires_implementation: bool
    notes: List[str] = field(default_factory=list)


def _contains_any(text: str, words: Sequence[str]) -> bool:
    lowered = text.lower()
    return any(word in lowered for word in words)


def analyze_task(task: str) -> TaskAnalysis:
    """Deterministic first-pass analysis of the request.

    This determines the review depth and a conservative set of roles. It never
    decides permissions; the manifest does that.
    """

    text = task.lower()
    notes: List[str] = []
    requires_implementation = _contains_any(
        text,
        (
            "implement",
            "build",
            "create",
            "add",
            "fix",
            "refactor",
            "component",
            "endpoint",
            "api",
            "feature",
            "page",
            "function",
            "bug",
        ),
    )
    architecture = _contains_any(
        text, ("architecture", "contract", "schema", "interface", "design", "migration")
    )
    planning = _contains_any(text, ("plan", "break down", "dependencies", "multi-step"))

    candidate_roles: List[str] = []
    if architecture:
        candidate_roles.append("system_architect")
    if requires_implementation:
        if _contains_any(text, ("frontend", "ui", "component", "page", "react", "css", "style")):
            candidate_roles.append("frontend_engineer")
        if _contains_any(text, ("backend", "api", "server", "endpoint", "database", "service")):
            candidate_roles.append("backend_engineer")
        if not candidate_roles:
            candidate_roles.append("frontend_engineer")
    if not candidate_roles:
        candidate_roles.append("task_planner")

    complexity = "complex" if architecture or planning or len(task) > 1200 else "moderate"
    notes.append(f"implementation requested: {requires_implementation}")
    notes.append(f"architecture work requested: {architecture}")
    notes.append(f"candidate roles: {', '.join(candidate_roles)}")

    return TaskAnalysis(
        complexity=complexity,
        candidate_roles=candidate_roles,
        requires_implementation=requires_implementation,
        notes=notes,
    )


def _normalize_scope_entry(entry: str) -> str:
    value = entry.replace("\\", "/").strip()
    value = value.rstrip("/")
    if value.endswith("/**"):
        value = value[:-3].rstrip("/")
    return posixpath.normpath(value) if value else ""


def scope_within_writable(scope: Sequence[str], writable: Sequence[str]) -> List[str]:
    """Return scope entries that are not covered by any writable path."""

    normalized_writable = [_normalize_scope_entry(item) for item in writable if item.strip()]
    problems: List[str] = []
    for entry in scope:
        cleaned = _normalize_scope_entry(entry)
        if not cleaned:
            problems.append(f"empty scope entry '{entry}'")
            continue
        if cleaned in (".", "*", "**"):
            problems.append(f"scope '{entry}' is too broad")
            continue
        if not any(
            cleaned == allowed or cleaned.startswith(allowed + "/")
            for allowed in normalized_writable
        ):
            problems.append(
                f"scope '{entry}' is outside the role's writable paths"
                f" ({', '.join(normalized_writable) or 'none'})"
            )
    return problems


def validate_plan_roles(
    plan: Plan, registry: AgentRegistry, test_commands: Sequence[str] = (), request_text: str = ""
) -> List[str]:
    """Every reason this plan must be rejected, as actionable strings.

    Two independent layers run for each task: the capability model decides
    whether the role may be assigned this kind of work at all, and the manifest
    decides whether the declared scope is inside the paths the role may write.
    """

    errors: List[str] = []
    for violation in validate_plan_assignments(plan, registry):
        errors.append(violation.message())
    for task in plan.tasks:
        try:
            registry.validate_plan_role(task.role)
        except ConfigurationError as exc:
            errors.append(f"task '{task.task_id}': {exc.message}")
            continue
        spec = registry.spec(task.role)
        # Every role that may write files has its scope checked against the
        # manifest, not just the implementation roles: a product manager scoped
        # to docs/ must not be able to plan a write outside it.
        if registry.may_deliver_files(task.role):
            if not task.scope:
                errors.append(
                    f"task '{task.task_id}': role '{task.role}' must declare a non-empty scope"
                )
                continue
            writable = spec.writable
            for problem in scope_within_writable(task.scope, writable):
                errors.append(f"task '{task.task_id}': {problem}")
            if not spec.may_create:
                errors.append(
                    f"task '{task.task_id}': role '{task.role}' cannot create files under"
                    " the current permission manifest"
                )
        # **NEW**: reject tasks whose scope falls inside a governance path from the
        # manifest.  This prevents the interceptor from later blocking writes that
        # the planner should have caught early, giving the planner a chance to re-plan
        # with better feedback.
        ws_root = getattr(registry.config, "workspace", "") or ""
        if task.scope and ws_root:
            scope_inside_gov = _scope_within_governance(task.scope, registry.manifest, ws_root)
            if scope_inside_gov:
                errors.append(
                    f"task '{task.task_id}': scope '{task.scope}' is inside a governance "
                    f"path (manifest governance_paths) and is rejected at write time; "
                    f"re-plan with a scope outside governance directories"
                )

        # **NEW**: when request_text is given and names no exact file path, flag
        # acceptance criteria or expected_output that demand an exact unnamed file
        # path (one with a file extension).  Such criteria must check content/
        # behaviour instead; the planner should re-plan with content-based criteria.
        if request_text:
            request_paths = _extract_request_paths(request_text)
            if not request_paths["file_paths"]:  # request names no exact file path
                _check_criteria_demand_unnamed_path(task, errors)

        if task.run_tests and not spec.may_test:
            errors.append(
                f"task '{task.task_id}': role '{task.role}' may not run tests under the"
                " current permission manifest"
            )
        if task.run_tests and task.test_command:
            from .tools import validate_test_command

            problem = validate_test_command(task.test_command, test_commands)
            if problem:
                errors.append(f"task '{task.task_id}': {problem}")
    return errors


def _governance_path_expanded(path: str, ws_root: str) -> str:
    """Expand ${WORKSPACE_ROOT} in a governance path and normalize to absolute path.

    Returns the normalized absolute path, or empty string if expansion fails.
    Does not require the path to exist on disk.
    """
    expanded = path.replace("${WORKSPACE_ROOT}", ws_root)
    expanded = os.path.expandvars(expanded)
    if not os.path.isabs(expanded) and ws_root:
        expanded = os.path.join(ws_root, expanded)
    # Normalize without requiring existence: just resolve separators and dots
    normalized = os.path.normpath(expanded)
    # Ensure it's treated as a directory prefix for matching
    return normalized


def _scope_within_governance(scope: Sequence[str], manifest: dict, ws_root: str) -> bool:
    """Return True if any scope entry is inside a governance path from the manifest.

    Checks if any scope entry (prepended with workspace root for comparison)
    starts with or exactly matches a resolved governance path.
    """
    governance_paths = manifest.get("security", {}).get("governance_paths", [])
    if not governance_paths:
        return False

    # Normalize governance paths (already expanded to absolute paths)
    normalized_gov: List[str] = []
    for gp in governance_paths:
        gp_expanded = _governance_path_expanded(gp, ws_root)
        if not gp_expanded:
            continue
        gp_normalized = _normalize_scope_entry(gp_expanded)
        normalized_gov.append(gp_normalized)

    # Normalize scope entries, prepending workspace root for absolute comparison
    normalized_scope = [
        _normalize_scope_entry(ws_root + "/" + entry if not entry.startswith("/") else entry)
        for entry in scope
        if entry.strip()
    ]

    for gp in normalized_gov:
        for s in normalized_scope:
            # Check if scope entry is within governance path
            if s == gp or s.startswith(gp + "/"):
                return True

    return False


def _check_criteria_demand_unnamed_path(
    task: "PlannedTask", errors: List[str]
) -> None:
    """Check if acceptance criteria demand an exact unnamed path.

    When the request names no exact file path (per _extract_request_paths),
    flag any CRITERION that references a path with a file extension that was
    not stated in the request. Only acceptance_criteria are checked:
    expected_output is plan metadata (the artifact the task will produce) and
    never gates the run, so flagging it blocked legitimate plans.
    """
    import re as _re

    # Gather the criteria texts (expected_output deliberately excluded)
    criteria_texts: List[str] = []
    if task.acceptance_criteria:
        criteria_texts.extend(task.acceptance_criteria)

    # Extract basenames (tokens with a dot+extension) from the criteria texts
    for text in criteria_texts:
        # Find tokens that look like file paths with extensions
        # Pattern: word/word/.../filename.ext
        file_mentions = _re.findall(r"[a-zA-Z_][a-zA-Z0-9_/.-]*\.\w+", text)
        # Normalized scope entries: a criterion naming a path INSIDE the task's
        # own scope is coherent planning, not a contradiction.
        scope_entries = [
            _normalize_scope_entry(entry)
            for entry in (task.scope or [])
            if entry
        ]
        for mention in file_mentions:
            # Normalize the mention (strip whitespace, resolve slashes)
            normalized = mention.strip().replace("\\", "/")
            # Only full paths (with a directory component) can contradict the
            # scope; a bare filename is scope-relative and legitimate.
            if "/" not in normalized:
                continue
            parts = normalized.rsplit("/", 1)
            mention_dir = _normalize_scope_entry(parts[0])
            basename = parts[-1]
            ext = basename.rsplit(".", 1)[-1] if "." in basename else ""
            if not ext or not ext.isalpha():
                continue
            covered = any(
                entry == mention_dir or entry.startswith(mention_dir + "/")
                or mention_dir.startswith(entry + "/")
                or mention_dir == entry.rstrip("/")
                for entry in scope_entries
            )
            if covered:
                continue
            # A criterion demanding an exact path OUTSIDE the task's own scope
            # is a plan contradiction the worker cannot satisfy.
            errors.append(
                f"task '{task.task_id}': acceptance criterion "
                f"'{text}' names '{normalized}' outside the task scope "
                f"'{task.scope}'; the request named no exact path and the worker "
                f"cannot write there — check content instead or widen the scope"
            )
            # Only report the first such mention per text to avoid flooding


def validate_plan_assignments(
    plan: Plan, registry: AgentRegistry
) -> List[PlanViolation]:
    """Structured capability violations for a whole plan, in task order."""

    model = registry.capability_model()
    violations: List[PlanViolation] = []
    for task in plan.tasks:
        violations.extend(model.validate_task(task))
    return violations


def rejections_for_planner(violations: Sequence[PlanViolation]) -> List[str]:
    """Render capability violations as the feedback the planner gets."""

    return [violation.message() for violation in violations]


#: Roots a token must start with (or carry a file extension) to count as a
#: project path.  Bare tech-stack tokens like "HTML/CSS/JS" match the
#: path-like pattern but are language names, not deliverables — scoping a
#: task at one makes every fallback plan unbuildable.
_PROJECT_PATH_ROOTS = ("src/", "tests/", "docs/", "tools/", ".agent_tasks/", "games/")


def _looks_like_project_path(token: str) -> bool:
    lowered = token.lower()
    if lowered.startswith(_PROJECT_PATH_ROOTS):
        return True
    basename = lowered.rsplit("/", 1)[-1]
    return "." in basename and basename.rsplit(".", 1)[-1].isalpha()


def _infer_scope_from_request(request: str) -> str:
    """Infer a target directory scope from path-like tokens in the request text.

    Looks for path tokens that look like directory trees (e.g. ``src/components/games/``)
    and returns the longest matching prefix (as a directory, not including filenames).
    If none are found, returns the lowercased request stripped of punctuation as a best-effort token.
    """


    # Find path-like tokens: sequences of word chars and slashes that look like directories
    path_tokens = re.findall(r"[a-zA-Z_][a-zA-Z0-9_/@\\-]*/+[a-zA-Z0-9_./-]+", request)
    # Also look for "src/..." or "components/..." patterns
    src_patterns = re.findall(r"(?:src|components|api|tests|docs)/[^\s]+", request.lower())
    all_candidates = path_tokens + src_patterns

    # Deduplicate and score by length (longer = more specific)
    seen = set()
    ranked: List[str] = []
    for c in all_candidates:
        norm = c.replace("\\", "/").rstrip("/")
        # Sentence-final punctuation is not part of the path.
        norm = norm.rstrip(".,;:!?)")
        if not norm or norm in seen:
            continue
        # Language/tech tokens ("HTML/CSS/JS") are not deliverables.
        if not _looks_like_project_path(norm):
            continue
        seen.add(norm)
        ranked.append(norm)
    # Sort by length descending (most specific first), then alphabetically for stability
    # First-named path wins: requests name their deliverable first; anything
    # named later is context (e.g. a pattern-reference file). Length-ranking
    # here picked the reference file and scoped the task at the wrong path.
    # ranked is already in first-occurrence order.

    if ranked:
        # Return the full path as the scope; the matching logic below will
        # check it against the manifest writable paths using startswith.
        return ranked[0]
    # Fallback: try to find any capitalized word sequence that looks like a path
    fallback = re.sub(r"[^\w/]", " ", request).split()
    if fallback:
        return "/".join(fallback[:3])
    return ""


def _extract_request_paths(request: str) -> dict:
    """Extract exact file paths and directories from request text.

    Returns a dict with two keys:
      - "file_paths": list of tokens that have a file extension (e.g. index.html)
      - "directories": list of tokens ending with a trailing slash (e.g. src/components/)

    Only tokens that look like project-relative paths are returned; free-form
    prose is ignored.  The intent is to detect when the user explicitly names
    a file or directory so that the plan can be validated against it.
    """

    # Pattern for directory tokens: ends with a trailing slash followed by
    # whitespace or end-of-string (not a substring of a file path like "src/foo/bar.txt").
    # The trailing slash is included in the captured group.
    directory_pattern = r"(?:^|\s)((?:[a-zA-Z_][a-zA-Z0-9_/@\\-]*/)+[a-zA-Z_][a-zA-Z0-9_./-]+/)(?=[\s.,;:!?)\]]|$)"

    # Pattern for file-path tokens: has a dot+extension at the end, no trailing slash.
    # The extension is the last dot-separated component and consists of alpha-numeric chars.
    # Must not be immediately followed by a non-whitespace character.
    file_path_pattern = r"(?:^|\s)((?:[a-zA-Z_][a-zA-Z0-9_/@\\-]*/)*[a-zA-Z_][a-zA-Z0-9_./-]+\.\w+)(?![a-zA-Z0-9_/-])"

    dir_matches = re.findall(directory_pattern, request)
    file_matches = re.findall(file_path_pattern, request)

    # Clean leading whitespace that the regex capture group preserves
    directories = [d.lstrip() for d in dir_matches]
    file_paths = [f.lstrip() for f in file_matches]

    # Deduplicate while preserving order
    seen_dirs = set()
    unique_directories: List[str] = []
    for d in directories:
        norm = d.replace("\\", "/").rstrip("/")
        if norm not in seen_dirs:
            seen_dirs.add(norm)
            unique_directories.append(d)

    seen_files = set()
    unique_file_paths: List[str] = []
    for f in file_paths:
        norm = f.replace("\\", "/").rstrip("/")
        if norm not in seen_files:
            seen_files.add(norm)
            unique_file_paths.append(f)

    return {
        "file_paths": unique_file_paths,
        "directories": unique_directories,
    }


def _check_request_path_consistency(
    plan: "Plan", request_paths: dict, registry: "AgentRegistry"
) -> List[str]:
    """Validate that planned tasks respect the exact file paths named in the request.

    Returns a list of error strings.  If request_paths has no file_paths (i.e.
    the request names only free-form text or directories), the returned list is
    always empty — free-form builds are unaffected.

    For each exact file path named in the request:
      1. Let <dir> be the file's parent directory and <basename> be the file stem+ext.
      2. For every task in the plan:
         a. If the task's scope does NOT contain <dir>, produce a rejection:
            "task '<task_id>': scope '<scope>' does not contain request file directory '<dir>' (request had '<file_path>')"
         b. If the task's acceptance_criteria or expected_output contains a path
            whose basename matches <basename> but at a different directory than <dir>,
            produce a rejection:
            "task '<task_id>': acceptance criterion/expected_output '<text>' names '<basename>' at '<other_dir>' instead of '<dir>' (request had '<file_path>')"
    """
    file_paths: List[str] = request_paths.get("file_paths", [])
    if not file_paths:
        # No exact file paths named in the request → nothing to check
        return []

    errors: List[str] = []
    # Build a set of basenames that appear in each file path
    # e.g. src/components/games/simon/index.html → basename = index.html, dir = src/components/games/simon
    request_path_info: List[dict] = []
    for fp in file_paths:
        # Normalize: strip leading/trailing whitespace and trailing slashes for processing
        normalized = fp.strip().rstrip("/")
        # Split into directory portion and basename
        # Use posixpath to handle the path correctly


        # Find the last occurrence of "/" to split dir/basename
        last_slash = normalized.rfind("/")
        if last_slash <= 0:
            # Not a deep path; treat the whole thing as basename with empty dir
            request_path_info.append(
                {"file_path": normalized, "directory": "", "basename": normalized}
            )
            continue
        dir_part = normalized[:last_slash]
        basename = normalized[last_slash + 1 :]
        request_path_info.append(
            {"file_path": normalized, "directory": dir_part, "basename": basename}
        )

    # For each task in the plan, check against each request file path
    for task in plan.tasks:
        task_scope = task.scope if task.scope else []
        # Normalize scope entries for comparison
        normalized_scope = [
            _normalize_scope_entry(entry) for entry in task_scope
        ]

        for req_info in request_path_info:
            req_dir = req_info["directory"]
            req_basename = req_info["basename"]
            req_file_path = req_info["file_path"]

            # ---- Check 1: task scope must contain the file's directory ----
            # Check if any normalized scope entry is the request dir or a parent of it
            dir_covered = any(
                s == req_dir or s.startswith(req_dir + "/") if req_dir else False
                for s in normalized_scope
            )

            if not dir_covered:
                errors.append(
                    f"task '{task.task_id}': scope '{task_scope}' does not contain "
                    f"request file directory '{req_dir}' (request had '{req_file_path}')"
                )

            # ---- Check 2: acceptance_criteria / expected_output must not name
            # the same basename at a different location ----
            # Gather all text fields that could contain a path reference
            criteria_texts: List[str] = []
            if task.acceptance_criteria:
                criteria_texts.extend(task.acceptance_criteria)
            if task.expected_output:
                criteria_texts.extend(task.expected_output)

            for text in criteria_texts:
                # Search for a path with the same basename in the text
                # Look for patterns like "src/..." or "path/to/basename"
                # We'll find any substring that looks like a path ending with the basename
                import re as _re

                # Escape basename for regex, but handle potential special chars
                escaped_basename = _re.escape(req_basename)
                # Match paths that look like dir/basename or just basename
                # This pattern looks for path-like segments ending with the basename
                path_in_text_pattern = (
                    r"(?:^|[\\s(])"
                    + r"(?:[a-zA-Z_][a-zA-Z0-9_/@\\-]*/)*"
                    + r"[a-zA-Z_][a-zA-Z0-9_./-]*"
                    + escaped_basename
                    + r"(?![a-zA-Z0-9_])"
                )
                matches = _re.findall(path_in_text_pattern, text)
                for match in matches:
                    matched_path = match.strip().lstrip()
                    # Determine the directory of the matched path
                    # (strip the basename to get the dir part)
                    if matched_path == req_basename:
                        # The match is just the filename, no directory component
                        matched_dir = ""
                    else:
                        # Find last slash in the matched path to get its directory
                        m_last = matched_path.rfind("/")
                        matched_dir = matched_path[: m_last if m_last > 0 else ""]

                    # If the matched path has a different directory than the request dir,
                    # and the matched dir is not empty (i.e. it's at a different location)
                    if matched_dir and matched_dir != req_dir:
                        # Normalize both dirs for comparison
                        norm_matched = _normalize_scope_entry(matched_dir) if matched_dir else ""
                        norm_req = _normalize_scope_entry(req_dir) if req_dir else ""
                        if norm_matched != norm_req:
                            errors.append(
                                f"task '{task.task_id}': acceptance criterion/expected_output "
                                f"'{text}' names '{req_basename}' at '{matched_dir}' instead of "
                                f"'{req_dir}' (request had '{req_file_path}')"
                            )
                    # If matched_dir is empty or equals req_dir, it's not a conflict

    return errors


def _fallback_plan(
    request: str,
    registry: "AgentRegistry",
) -> Plan:
    """Construct a deterministic single-task fallback plan from *request*.

    The plan uses one task only.  The role is the first ``PLAN_ROLES`` entry
    whose manifest writable paths cover the inferred scope.  The scope and
    deliverable are derived from the request text itself.
    """
    from orchestrator.contracts import PLAN_ROLES, normalize_plan

    # 1️⃣ Infer scope from the request
    inferred_scope = _infer_scope_from_request(request)

    # If we couldn't infer anything sensible, give up and let the caller raise
    if not inferred_scope:
        raise ModelResponseError(
            "planner failed to produce a valid plan after 1 attempt: "
            "could not infer scope from request",
            detail={"role": "fallback_planner", "last_response_preview": request[:400]},
        )

    # 2️⃣ Find the first PLAN_ROLES role whose writable set covers the inferred scope
    selected_role: Optional[str] = None
    selected_scope: List[str] = [inferred_scope]

    # Normalize the inferred scope for matching
    cleaned_scope = inferred_scope.replace("\\", "/").strip().rstrip("/")
    if cleaned_scope in (".", "*", "**"):
        # Too broad – fall through to raise
        raise ModelResponseError(
            f"planner failed to produce a valid plan after 1 attempt: "
            f"inferred scope '{inferred_scope}' is too broad",
            detail={"role": "fallback_planner", "last_response_preview": request[:400]},
        )

    for role in PLAN_ROLES:
        spec = registry.spec(role)
        # Normalize writable paths: strip '**' wildcards and normalize
        writable = [
            _normalize_scope_entry(item).rstrip("/") for item in spec.writable if item.strip()
        ]
        # Check if any writable path covers the inferred scope
        if any(
            cleaned_scope == allowed or cleaned_scope.startswith(allowed + "/")
            for allowed in writable
        ):
            selected_role = role
            selected_scope = [cleaned_scope]
            break

    # 3️⃣ If no role covers the scope, raise (never invent out-of-envelope)
    if selected_role is None:
        raise ModelResponseError(
            f"planner failed to produce a valid plan after 1 attempt: "
            f"no PLAN_ROLES role covers scope '{inferred_scope}'",
            detail={"role": "fallback_planner", "last_response_preview": request[:400]},
        )

    # 4️⃣ Derive acceptance criteria and expected output from the request
    # Look for common checkable patterns in the request
    criteria: List[str] = []
    lower = request.lower()
    if "index.html" in lower or "<html>" in lower or "</html>" in lower:
        criteria.append("HTML file generated at inferred path")
    if "component" in lower:
        criteria.append("frontend component implemented")
    if "api" in lower or "/api/" in lower:
        criteria.append("API endpoint created")
    if "test" in lower:
        criteria.append("related tests pass")
    if not criteria:
        # One criterion naming the inferred deliverable path
        criteria.append(f"deliverable created at {inferred_scope}")

    expected_output: List[str] = [f"artifact at {inferred_scope}"]

    # 5️⃣ Build and normalize the plan
    payload = {
        "tasks": [
            {
                "task_id": "T1",
                "description": f"Implement the requested deliverable from: {request[:80]}",
                "role": selected_role,
                "dependencies": [],
                "scope": selected_scope,
                "acceptance_criteria": criteria,
                "expected_output": expected_output,
                "run_tests": False,
                "test_command": None,
                "verification": "inspect the result",
            }
        ]
    }

    plan, errors = normalize_plan(payload, workspace="", max_tasks=12)
    if plan is None or errors:
        # If normalization fails, raise with the errors
        raise ModelResponseError(
            f"planner failed to produce a valid plan after 1 attempt: "
            f"fallback plan normalization failed: {errors}",
            detail={"role": "fallback_planner", "last_response_preview": request[:400]},
        )

    return plan


@dataclass
class PlanningOutcome:
    plan: Plan
    response: ModelResponse
    attempts: int
    warnings: List[str] = field(default_factory=list)


class Planner:
    def __init__(
        self,
        dispatcher: Dispatcher,
        registry: AgentRegistry,
        workspace: str,
        test_commands: Sequence[str] = (),
    ) -> None:
        self.dispatcher = dispatcher
        self.registry = registry
        self.workspace = workspace
        self.test_commands = tuple(test_commands)

    def plan(
        self,
        task: str,
        context_render: str,
        *,
        max_attempts: int = 2,
        max_tasks: int = _MAX_PLAN_TASKS,
        lessons: str = "",
    ) -> PlanningOutcome:
        feedback: Optional[List[str]] = None
        last_errors: List[str] = []
        last_response: Optional[ModelResponse] = None
        registry_summary = self.registry.summary()

        for attempt in range(1, max_attempts + 1):
            response = self.dispatcher.planner(
                task,
                context_render,
                registry_summary,
                feedback=feedback,
                max_tasks=max_tasks,
                lessons=lessons,
            )
            last_response = response
            payload, parse_error = extract_json(response.text)
            if payload is None:
                last_errors = [parse_error or "planner output was not valid JSON"]
                feedback = last_errors
                continue

            plan, errors = normalize_plan(payload, workspace=self.workspace, max_tasks=max_tasks)
            if plan is not None:
                errors = validate_plan_roles(plan, self.registry, self.test_commands, request_text=task)
                # Reject plans that deliver request-named files at the wrong
                # path (live failure: scope set to the pattern-reference file).
                errors = errors + _check_request_path_consistency(
                    plan, _extract_request_paths(task), self.registry
                )
                if errors:
                    # Offer a concrete, recorded reassignment proposal alongside
                    # the rejection: the planner re-plans with it as feedback, so
                    # an eligible role is named instead of a bare "no".
                    decisions = reassign_plan(
                        plan, self.registry, self.registry.capability_model()
                    )[1]
                    errors.extend(f"reassignment proposal: {item}" for item in decisions)
                else:
                    return PlanningOutcome(
                        plan=plan,
                        response=response,
                        attempts=attempt,
                        warnings=[],
                    )
            last_errors = errors or ["plan validation failed"]
            feedback = last_errors

        # **FALLBACK POINT** – before raising, try to construct a deterministic
        # single-task plan from the request text.
        if self.registry and getattr(self.registry.config, "orchestrator_plan_fallback", True):
            try:
                fallback = _fallback_plan(task, self.registry)
                return PlanningOutcome(
                    plan=fallback,
                    response=cast(ModelResponse, last_response),
                    attempts=max_attempts,
                    warnings=["plan fell back to deterministic construction from request"],
                )
            except ModelResponseError:
                # Fallback failed (e.g. scope out of envelope); re-raise the original
                raise
            except Exception:
                # Unexpected error in fallback – still raise the original
                raise

        raise ModelResponseError(
            f"planner failed to produce a valid plan after {max_attempts} attempt(s): "
            + "; ".join(last_errors[:6]),
            detail={
                "errors": last_errors,
                "role": "task_planner",
                "last_response_preview": (last_response.text[:400] if last_response else ""),
            },
        )
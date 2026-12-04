"""The domain registry: discover packs, select one, render its guidance.

Discovery is explicit and honest: packs come from declarative descriptors
under the repository's ``domains/`` directory. A missing directory or a
malformed descriptor is reported, never invented, and a pack that tries to
carry permissions or overrides is refused at load time.

Selection is deterministic: the pack whose declared task types (or its
domain vocabulary) match the task text wins; ties break by the fixed pack
order, then id. The built-in ``software`` pack is the default, because
software engineering is the project's proving ground — a task that matches
no other domain still gets the software checks rather than no checks.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

from .models import DomainError, DomainPack, ValidationError, validate_pack_payload

#: ``orchestrator/domains/registry.py`` → repository root is three levels up.
_KIT_ROOT = Path(__file__).resolve().parent.parent.parent

#: Pack load order. The first matching pack wins ties, so the software pack is
#: deliberately last: it is the default, not the preference.
_PACK_ORDER = (
    "data_science",
    "research_writing",
    "software",
)

_WORD_MIN = 3


def _tokens(text: str) -> Tuple[str, ...]:
    words = {
        word
        for word in "".join(
            char if char.isalnum() else " " for char in (text or "").lower()
        ).split()
        if len(word) >= _WORD_MIN
    }
    return tuple(sorted(words))


class DomainRegistry:
    """The loaded packs plus deterministic selection over them."""

    def __init__(self, packs: Sequence[DomainPack], notes: Sequence[str] = ()) -> None:
        self.packs: Tuple[DomainPack, ...] = tuple(packs)
        self.notes: Tuple[str, ...] = tuple(notes)

    # ----------------------------------------------------------------- build
    @classmethod
    def discover(cls, directory: Optional[Path] = None) -> "DomainRegistry":
        root = directory if directory is not None else (_KIT_ROOT / "domains")
        packs: List[DomainPack] = []
        notes: List[str] = []
        if not root.is_dir():
            notes.append(f"no domain directory at {root}; only the built-in packs apply")
            return cls([], notes)
        for path in sorted(root.glob("*.json")):
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                notes.append(f"{path.name}: unreadable descriptor ({exc})")
                continue
            try:
                packs.append(validate_pack_payload(data, source=str(path)))
            except ValidationError as exc:
                notes.append(f"{path.name}: {exc}")
        return cls(packs, notes)

    def add_builtin(self, pack: DomainPack) -> None:
        self.packs = tuple(list(self.packs) + [pack])

    # ----------------------------------------------------------------- query
    def get(self, pack_id: str) -> Optional[DomainPack]:
        for pack in self.packs:
            if pack.pack_id == pack_id:
                return pack
        return None

    def ordered(self) -> Tuple[DomainPack, ...]:
        """Packs in the fixed preference order, unknown packs last by id."""

        def rank(pack: DomainPack) -> Tuple[int, str]:
            try:
                return (_PACK_ORDER.index(pack.pack_id), pack.pack_id)
            except ValueError:
                return (len(_PACK_ORDER), pack.pack_id)

        return tuple(sorted(self.packs, key=rank))

    # -------------------------------------------------------------- selection
    def select(self, task_text: str) -> Tuple[Optional[DomainPack], str]:
        """Choose the pack for a task, with the reason recorded.

        Matching is exact token overlap against each pack's declared task
        types and vocabulary. A task that matches nothing selects the
        ``software`` pack when it exists (the documented default) and says so;
        when even that pack is missing, selection refuses honestly instead of
        rendering an empty block.
        """

        wanted = _tokens(task_text)
        if not wanted:
            return None, "task text carried no matchable words"
        scored: List[Tuple[int, int, DomainPack]] = []
        for order, pack in enumerate(self.ordered()):
            pack_words = {
                word
                for item in list(pack.task_types) + list(pack.terminology)
                for word in _tokens(item)
            }
            matched = [word for word in wanted if word in pack_words]
            if matched:
                scored.append((len(matched), order, pack))
        if scored:
            scored.sort(key=lambda item: (-item[0], item[1]))
            best = scored[0]
            return best[2], (
                f"matched {best[0]} declared term(s) of pack '{best[2].pack_id}'"
            )
        software = self.get("software")
        if software is not None:
            return software, "no domain matched; the software pack is the default"
        return None, "no pack matched and no software default is configured"

    def render_for(self, task_text: str) -> Tuple[str, Optional[DomainPack], str]:
        """The prompt block for a task, plus the pack and the reason."""

        pack, reason = self.select(task_text)
        if pack is None:
            return "", None, reason
        return pack.render(), pack, reason


__all__ = ["DomainRegistry", "DomainPack", "DomainError", "ValidationError"]
"""Modular domain expansion for CAT.

The core stays domain-neutral; domain behaviour arrives as versioned packs
under the repository's ``domains/`` directory. A pack declares task types,
validation rules, acceptance-criteria templates, terminology and constraints.
It can add checks and vocabulary; it can never grant a permission or override
the manifest, the capability model or an explicit task constraint.

Selection is deterministic: the pack whose declared terms match the task text
wins; the ``software`` pack is the documented default when nothing matches.
"""
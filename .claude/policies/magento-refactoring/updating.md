# Updating the framework

The hooks of the framework fail closed: a broken `hook.py`, or anything it imports, blocks editing and Bash in every session where they are active. So never edit the live files one by one. `UPDATE` means `python3 .claude/hooks/magento-refactoring/framework_update.py`.

1. `UPDATE prepare <new empty folder>` copies the live framework: hooks, policies, skills, agents.
2. Edit and test only the copy. All its scripts find each other inside it.
3. `UPDATE verify <folder>`: syntax, definitions and the files they name, imports, the active hook for every role, then all tests. Each stage runs only if the previous one passed.
4. `UPDATE apply <folder>` verifies again, keeps a copy of the live version, and replaces the files: policies, skills and agents, then scripts, `hook.py` last. Then it checks the live version; on any problem it restores the last working one by itself. It refuses while a refactoring run is active.

`UPDATE versions` lists the kept versions. `UPDATE rollback` restores the newest working version that differs from the live one, `UPDATE rollback --to <id>` a given one. A new component is added to `COMPONENTS` in `framework_update.py`.

If the live hooks already block everything, Claude must not go around them. The user runs the rollback in a terminal, or in the chat with `!` in front:

    ! python3 .claude/hooks/magento-refactoring/framework_update.py rollback

If that file is broken too, the same command works with the copy in `~/.local/state/magento-refactoring/versions/<id>/tree/hooks/magento-refactoring/framework_update.py`, with `--live .claude` before `rollback`.

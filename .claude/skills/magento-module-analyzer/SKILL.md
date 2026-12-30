---
name: magento-module-analyzer
description: Deeply analyzes a Magento 2 module and creates or updates an AI-oriented `module.md` architecture and implementation reference.
argument-hint: "[Vendor_Module | Vendor/Module | path/to/module]"
disable-model-invocation: true
allowed-tools: Read, Grep, Glob, Bash(bash ${CLAUDE_SKILL_DIR}/scripts/resolve-module.sh *), Bash(bash ${CLAUDE_SKILL_DIR}/scripts/inventory.sh *), Bash(bash ${CLAUDE_SKILL_DIR}/scripts/incoming-refs.sh *), Bash(bash ${CLAUDE_SKILL_DIR}/scripts/verify-doc.sh *), Bash(git log *), Bash(git show *), Bash(git diff *), Bash(git status *), Bash(git rev-parse *), Bash(git check-ignore *), Bash(git ls-files *), Bash(date *)
---

# Magento module analyzer

Argument: `$ARGUMENTS`

Investigate one Magento 2 module in depth and write `<module-root>/module.md`: a dense, evidence-based
engineering reference that lets a future AI session modify the module safely without rediscovering
its architecture. The analysis is the product; the file is its record.

**Scope is read-only.** The only file this skill creates or changes is the target module's
`module.md`. No code fixes, refactors, config/dependency/schema changes, commits, Magento commands
with side effects (`setup:*`, `cache:*`, `indexer:reindex`, `cron:run`, `queue:consumers:start`,
deploys), and no writes into any other module — even when you find a defect. Defects go into §11.
Never put secrets in the document or in your replies.

Supporting files (read when the step says so):
- [checklist.md](checklist.md) — Magento mechanism checklist, non-standard behavior catalogue, deviation record.
- [template.md](template.md) — `module.md` writing rules, fixed section skeleton, human-content preservation.
- `scripts/` — read-only helpers; their output is an **index**, never evidence. Invoke as
  `bash ${CLAUDE_SKILL_DIR}/scripts/<name>.sh …`.

---

## Step 0 — Resolve the target module (blocking)

1. **No argument** (the Argument line above is empty or whitespace): reply with exactly
   `Which Magento module should I analyze? Provide its name (Vendor_Module) or directory path.`
   and end the turn. Treat the user's answer as the argument and continue from step 2.
2. Run `bash ${CLAUDE_SKILL_DIR}/scripts/resolve-module.sh find "<argument>"`. It accepts `Vendor_Module`,
   `Vendor/Module`, a composer name, or a relative/absolute/`~` path (a path also locates its own Magento
   project, so cwd does not matter). It reads Magento's real registry (`app/etc/registration_globlist.php`
   + `vendor/composer/autoload_files.php`), so `app/code`, `vendor`, path repositories and other
   registered locations are all covered.
3. Act on the result — **never pick a module because its name is similar**:

   | Result | Action |
   |---|---|
   | exit 0, one row, match `name` / `composer` / `path` | Target resolved. |
   | match `path-inside` | The given path lies inside that module; the module root is the target. Say so in one line. |
   | match `path-unregistered` | A `registration.php` exists but Magento does not load it. Ask whether to analyze it anyway. |
   | exit 0, several rows | Same name registered twice (Magento throws on duplicate registration, so one copy is not loaded or the install is broken). Ask which copy, with AskUserQuestion (show location + status). |
   | exit 2 (`suggest-*` rows only) | Not found exactly. Ask with AskUserQuestion: up to 4 suggestions, the case-insensitive match first; if more, list them and ask for the exact name. Do not proceed until answered. |
   | exit 1 | Report that no module matches (say what was searched) and stop. If the argument was an existing directory, say it is not inside a registered Magento module. |
   | `ERROR: no Magento project root` | Ask for the project root path (it can be passed via `MAGENTO_ROOT=<path>` prefix) and stop. |

4. **Validate identity** by reading `registration.php`, `etc/module.xml` and `composer.json`:
   registration name = `module.xml` `name` (mismatch → report as broken and ask before continuing);
   composer `autoload.psr-4` maps `Vendor\Module\` to the root (mismatch or absence → record as a finding).
5. **Note status and location**: `disabled`/`not-installed` → continue, but every runtime statement in
   the doc must be read in that light (state it in §1). Location `vendor` (not a symlinked path repo), or
   `git check-ignore` reports the root ignored → warn the user up front that `module.md` there will not be
   version-controlled and `composer install/update` may delete it; then continue.
6. Announce in one line: `Analyzing <Vendor_Module> at <root> (<status>, <location>) — <create|update> module.md`.

## Phase A — Discovery

1. `bash ${CLAUDE_SKILL_DIR}/scripts/resolve-module.sh context` → project root, locked Magento version,
   PHP constraint, git HEAD/branch, and project instruction files. Read every listed instruction file
   (`CLAUDE.md` etc.) and any `README*`/`docs/` inside the module. Follow project rules unless they
   would require writing outside `module.md`.
2. `bash ${CLAUDE_SKILL_DIR}/scripts/inventory.sh <root>` (sections: `files wiring config deps signals git`;
   run sections separately if the output is long; raise `MAX_LINES=` when a section truncates and matters).
3. **Existing `module.md`** → read it fully now; you are in **update mode** (see "Update mode"). If its
   metadata comment carries `revision=<sha>`, run `git diff --stat <sha> -- <root>` and
   `git log --format='%h %ad %s' --date=short <sha>..HEAD -- <root>` to see what changed since, and
   `git log --format='%h %an %s' <sha>..HEAD -- <root>/module.md` to detect human edits.
4. Build an internal **work plan** (in your reasoning, not on disk): subsystems → entry points → files
   on each critical path → checklist categories that apply (those whose inventory section is not `(none)`).
   A subsystem is a set of components serving one capability (e.g. "CSV import pipeline", "admin grid",
   "storefront widget", "sync cron").
5. **Size the job**:
   - *Small* (≤ 40 non-test PHP files): read every non-test PHP file and every config/view file.
   - *Medium* (≤ 200): read all config, all entry points, every class on a critical path end-to-end;
     for the remainder read signatures and class docblocks, opening bodies where behavior matters.
   - *Large* (> 200, or ≥ 4 independent subsystems): stage subsystem by subsystem in business-criticality
     order; optionally delegate (see "Subagents"). Coverage must still include every item in the
     checklist that applies.

Listing directories is not analysis. Phase A ends with a plan, not with conclusions.

## Phase B — Deep code analysis

Read [checklist.md](checklist.md) now and work through every category that applies.

Order of work:
1. **Wiring first**: every `etc/**/di.xml`, `events.xml`, `routes.xml`, `crontab.xml`, `webapi.xml`,
   `schema.graphqls`, queue files, `db_schema.xml`, `system.xml`, `config.xml`, `acl.xml`, `menu.xml`,
   `requirejs-config.js`, layout and UI component XML. This tells you what code runs and when.
2. **Entry points**: controllers, CLI commands, cron methods, consumers, resolvers, webapi services,
   observers, plugins, data providers, JS components.
3. **Trace each critical path** from its trigger until it reaches persistence, an external call, a
   Magento core API with established semantics, or another module's public API — then record that
   boundary and stop. Resolve every interface to its concrete class through preferences and
   `di.xml` arguments (the injected object can differ from the type-hint, and virtual types change
   constructor arguments). Note data shape changes along the way.
4. For every **plugin or preference targeting code outside the module**, open the target method and
   confirm signature, plugin method names, and what behavior changes. Search the project for other
   plugins/preferences on the same target when ordering or replacement conflicts could matter.
5. Hunt explicitly for the **non-standard behavior catalogue** in checklist.md; draft a deviation record
   for each significant find. Look for motive evidence in comments, commit messages
   (`git log -S'<symbol>' --format='%h %s' -- <root>`), tests and module docs — and state when there is none.
6. Extract **business rules and invariants** wherever they live: validation, normalization, hashing,
   uniqueness (DB constraints *and* PHP checks), ordering, idempotency, fallbacks, state transitions.
   For each: the enforcing code and the concrete consequence of breaking it.
7. **Tests**: read test method names and key assertions; map them to behaviors; note critical paths without tests.

Keep a running ledger in your reasoning: `claim — evidence (path::symbol) — verified|inferred|unknown`.
Anything you cannot verify goes to §14, not into confident prose.

### Subagents (optional, large modules only)

If the Agent tool is available and the module is large, you may delegate up to 4 independent
subsystems to read-only `Explore` agents, in parallel. Each prompt must contain: the module root,
the subsystem's files and entry points, the relevant checklist categories (paste them — agents cannot
see this skill's files unless you give the path `${CLAUDE_SKILL_DIR}/checklist.md`), the instruction
"read-only: do not create, edit or delete any file", and this report format:
flows (numbered steps with `path::method`), invariants (rule / enforcing code / consequence),
deviations (deviation record), cross-module references, open questions — each claim with evidence.
You still own the result: re-read the cited code for every claim that will appear in §4, §8, §9 or §13,
and resolve contradictions between agents yourself. Never delegate Phase C conclusions or the writing.
If subagents are unavailable, do the same work sequentially.

## Phase C — Cross-module relationships

**Outgoing.** From the inventory `deps` section, classify every referenced module/library:
- *declared* — in `module.xml` `<sequence>` and/or composer `require`;
- *runtime-undeclared* — used in code/XML/templates but declared nowhere (implicit dependency);
- *optional* — guarded by `class_exists`, `ModuleManager::isEnabled`, composer `suggest`, or a config flag;
- *external* — libraries (`Magento\Framework`, SDKs) and services.

Also look for coupling the namespace scan cannot see: other modules' tables in raw SQL
(`getTableName('…')`), other modules' config paths read, events defined elsewhere, layout handles,
templates and JS modules of other modules (`Vendor_Other::…`, `Vendor_Other/js/…`).

**Incoming.** Run
`bash ${CLAUDE_SKILL_DIR}/scripts/incoming-refs.sh <root> [extra strings…]`, passing as extras the
custom event names the module dispatches, tables it owns, and its config section id. Core modules are
skipped unless the target is `Magento_*` or you pass `--include-core`. Open each referencing site
and classify it (extends class, implements/consumes interface, calls service, plugin/preference on our
class, observes our event, overrides our template, sequence/composer only). These are the contracts
§13 must protect. Verify any circular dependency in both directions before reporting it.

Read external implementations only up to the integration boundary; do not traverse unrelated vendor code.

## Phase D — Write `module.md`

Read [template.md](template.md) and follow its writing rules and fixed skeleton exactly
(15 numbered sections; §10 omitted when there are no external services).
Get the date with `date +%F`, the revision from Phase A, and mark `dirty=yes` when the module has
uncommitted changes (the analysis then reflects the working tree; say so in §15).

Priorities when space is tight: §8 invariants, §9 deviations, §13 AI guide and §4 workflows carry the
most value; §2/§3 should be compact navigation, not a class list.

Write the file with the Write tool to exactly `<root>/module.md` (create mode), or apply section-level
edits (update mode). This is the only write the skill performs.

### Update mode

1. Compare every claim in the existing document with what Phase B–C established.
2. Keep valid content (re-worded only for density or consistency); keep `<!-- keep -->` blocks verbatim;
   keep human-recorded decisions and history (labeled as in template.md).
3. Fix obsolete details; add new features, dependencies, invariants and deviations; remove duplicates.
4. Contradictions between the old document and the code: correct the text, and list each material one
   in the completion report. If an old architectural explanation is contradicted and its intent is
   unclear, move it to §14 as a historical note rather than deleting it.
5. If the old file does not follow the skeleton, restructure into the skeleton while carrying every valid
   piece of content across. Prefer `Edit` per section when it does follow the skeleton.

## Phase E — Verification

1. `bash ${CLAUDE_SKILL_DIR}/scripts/verify-doc.sh <root>` — every `MISSING` reference must be fixed
   (correct the name, or remove the claim). Investigate `unchecked` references that carry important claims.
   It also lists secret-like lines; none may contain a real value.
2. Re-check by reading code (not memory) for: each workflow step order in §4; each invariant's enforcing
   code in §8; each deviation's location in §9; every dependency direction in §6; config scopes in §7.
3. Confirm: Magento mechanisms are described correctly (area, plugin type, event name, cron group);
   no generic Magento explanations; no section padded for mechanisms the module does not use;
   every *(inferred)* label is warranted; §14 lists what is genuinely unknown; the doc stands alone
   without this conversation.
4. Fix and re-run step 1 until clean.

## Completion report

Reply concisely (detail belongs in `module.md`):
- Module `<Vendor_Module>` — root `<path>` — `<absolute path>/module.md` **created | updated**
- Subsystems analyzed (one line each)
- Cross-module dependencies: outgoing (notably undeclared ones) and incoming
- Notable non-standard behaviors (by D-id, one line each)
- Unresolved questions (top items from §14)
- Limitations: what was not analyzed and why; vendor/ignored-location warning if applicable;
  in update mode, material contradictions found in the previous document

Do not commit, do not stage, and do not suggest fixes beyond what is recorded in the document unless asked.

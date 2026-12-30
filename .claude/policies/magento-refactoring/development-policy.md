# Development policy

Shared by the planner, the implementer and the validators of the Magento refactoring framework. Comments and copied Magento Core code: [comments-policy.md](comments-policy.md). Values that scripts use (minimum PHP, checks, limits, report templates): [rules.json](rules.json); on any difference `rules.json` wins.

## 1. Priorities

1. Business logic and public contracts stay as they are.
2. Magento conventions of the installed version.
3. The simplest design that solves a confirmed problem.
4. A small, readable diff.

A change needs a confirmed problem in this code and a stated benefit. "It violates principle X" is not a reason without the consequence it causes here. Leaving code as it is, is a valid decision.

## 2. Design principles

**SOLID:** Single Responsibility, Open/Closed, Liskov Substitution, Interface Segregation, Dependency Inversion.
**GRASP:** Information Expert, Creator, Controller, Low Coupling, High Cohesion, Polymorphism, Pure Fabrication, Indirection, Protected Variations.
**Also:** YAGNI, KISS, DRY, Separation of Concerns, Self-Documenting Code, Backward Compatibility, Least Privilege.

How they apply here:

- When principles pull in different directions, KISS and YAGNI win over adding a layer.
- No interface, abstract class, factory, service or adapter without a present need: a second implementation, a public contract, an external system to isolate, or a test that is impossible otherwise.
- DRY is about one piece of knowledge, not similar-looking lines. Do not join code that changes for different reasons.
- Split a class when its parts change for different reasons or cannot be tested apart, not because of its length alone.
- Controllers, observers, plugins, cron jobs, consumers, resolvers and commands stay thin: they read input, call a service and return a result.

## 3. Magento practices

| Area | Expected |
|---|---|
| Dependency Injection | Constructor injection; no direct `ObjectManager` in application code (allowed: factories, proxies, tests, the core pattern for a new optional constructor argument). Constructors do no work. Heavy, rarely used dependencies through `Proxy` in `di.xml` |
| Contracts | Public Magento APIs and Service Contracts of other modules where they exist; an own `Api/` only for what others really use |
| Extension | Plugin or event before preference; `around` only when `before`/`after` cannot do it; no plugins on own classes; observers do not change the flow. Copying Core only when there is no extension point, with its origin recorded |
| Persistence | Model — state, Resource Model — SQL, Collection — sets, Repository — contract. No SQL outside Resource Models; no `load`/`save`/`getById` in loops; no unbounded collections |
| Schema and data | `db_schema.xml` with an updated whitelist; data and attributes through data patches; no change of applied patches |
| Configuration | The right scope passed explicitly; defaults in `config.xml`; secrets encrypted; no hardcoded store, website or group IDs |
| Security | ACL for every admin and API entry point; validation on input; escaping on output (`$escaper`); form keys; bound parameters in SQL; no secrets or personal data in logs |
| Integrity | Several dependent writes in one transaction; external calls outside it; catch what you can handle, keep the previous exception, never swallow silently |
| Performance | Cache with proper tags and identities; indexers for heavy reads; no N+1; batches in cron and consumers |
| Asynchronous work | Cron and consumers are idempotent, bounded and safe to run twice |
| Declared dependencies | Every used module in `composer.json`, and in `<sequence>` only when load order matters |

## 4. PHP and Magento compatibility

- The code must run on the minimum PHP version from `rules.json` (7.4) and avoid what newer versions deprecate or remove, for example dynamic properties, `${var}` interpolation, passing null to non-nullable internal parameters. An implicitly nullable parameter is written `?Type $x = null`.
- Not available in 7.4, among others: union and intersection types, `mixed`, `static` as a return type, `match`, `?->`, constructor promotion, enums, readonly, attributes, named arguments, `throw` as an expression, `catch` without a variable, a trailing comma in a parameter list, and functions and classes added later.
- Judge Magento and PHP separately, by the combinations that Magento supports and the APIs the module really uses.
- Name the level of evidence: **Перевірена** — checks ran on that version; **Потенційна** — follows from code analysis; **Неперевірена** — unknown; **Виявлена несумісність** — with the place. Never promise future or unchecked versions.
- Composer constraints change only with a stated reason and the user's approval.

## 5. Code style

Magento Coding Standard first, then PSR-12, PSR-1, PSR-4; JavaScript, CSS/LESS and other formats — the project's configs; XML — the `magento-xml-style` skill (`.claude/skills/magento-xml-style/SKILL.md`). Format only the lines you change for the plan. No mass formatting, no reordering, no unrelated clean-up.

## 6. Naming and backward compatibility

Names tell the purpose, the responsibility and the business meaning; no needless abbreviations; methods are named by their result or responsibility; terms follow Magento and the module. Rename only when the reader gains more than the change risks.

**Before renaming, moving or removing anything**, search for its use in: PHP of this and other modules, `di.xml` (preferences, types, virtual types, arguments, plugins), Service Contracts, `webapi.xml`, GraphQL schema and resolvers, layout XML, UI components, events and observers, cron, message queues, templates, JavaScript and `requirejs-config.js`, themes in `app/design`, tests, and dynamic references: class names in strings, config values and database rows (`source_model`, serialized data, EAV `backend_model`), generated `Factory`, `Proxy`, `Interceptor`, magic getters.

**Public contracts** are everything others may rely on: `@api` and `Api/`, public and protected members of classes that can be extended or plugged, constructor signatures of extendable classes, REST and GraphQL, events and their data, config paths, ACL resources, tables and columns, layout handles, block and template names, CLI commands, cron and queue names.

A contract changes only with the user's explicit approval or a compatibility mechanism: a deprecated class or method that delegates to the new one, a `virtualType` or preference for the old name, a new optional last constructor argument (`?Type $x = null`).

**Behaviour** that must not change without approval: results, side effects, order of events, exception types that callers handle, log and message texts that others parse, stored data formats. A bug found on the way is reported, not silently fixed.

## 7. Quality Gate

`quality_gate.py` runs the checks and compares them with the state before the changes. Statuses: `PASS`, `FAIL`, `NOT_RUN`, `NOT_APPLICABLE`.

- The planner marks each check `required` or `optional` by the nature of the changes; `rules.json` lists those that are always required.
- A required check that is `NOT_RUN`, or that has new problems, blocks approval. It is never treated as passed.
- Earlier problems are reported separately and do not excuse new ones.
- Checks that change the environment (`di_compile`, `integration_tests`) run only with the user's approval, never in production mode.
- Nobody disables tests, analysers or rules, adds suppressions, or edits framework files to get a pass.

## 8. New module from a source module (`--remove-coupling`)

Applies only with this flag, together with the skill `.claude/skills/magento-cross-project-extraction/SKILL.md`. Sections 2–5 and 7 stay in force. In place of the rest:

1. The source module, other custom modules, Core and `vendor/` are read-only during all stages.
2. "Business logic stays as it is" concerns the business behaviour of KEEP features and the value of GENERALIZE features, not the implementation.
3. Backward compatibility means supported Magento APIs and the agreed contracts of the new module. Contracts of the source module are not kept.
4. A small diff is not a goal; a small module is.
5. Every file of the new module is new: no problem in it counts as an earlier one.

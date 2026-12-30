# Magento module analysis checklist

Work through every category. For each one, the inventory (`inventory.sh`) tells you whether the
mechanism exists; `(none)` means it is absent — record nothing about it in `module.md`.
For each mechanism that exists, **open the files** and answer the "record" questions.
Grep output is a pointer, never evidence.

Recording format while you work (keep in context, not on disk):
`claim — evidence (path::symbol or path:line) — verified | inferred | unknown`

---

## 1. Registration and identity

| Check | Where | Record |
|---|---|---|
| Registered name and dir expression | `registration.php` | name; anything other than `__DIR__` is unusual |
| `module.xml` name matches registration | `etc/module.xml` | mismatch = broken module, stop and report |
| `setup_version` present | `etc/module.xml` | legacy install/upgrade scripts likely if present |
| `<sequence>` | `etc/module.xml` | declared load-order deps (affects config merge + plugin/observer order, not runtime availability) |
| composer `name`, `type`, `require`, `suggest`, `autoload.psr-4` | `composer.json` | PSR-4 prefix must equal `Vendor\Module\` mapped to the module root (or `src/`) |
| Enabled status | `resolve-module.sh` `status` column | disabled/not-installed changes every runtime claim |

## 2. Dependency injection

| Mechanism | Find | Record |
|---|---|---|
| `<preference for= type=>` | `etc/**/di.xml` | area; what it replaces; whether replacement **extends** the original or reimplements; other modules preferring the same `for` (grep project) — last loaded wins |
| `<plugin>` on a `<type>` | `etc/**/di.xml` | target class + **every intercepted method** (open plugin class: `before*/after*/around*`); `sortOrder`; `disabled="true"` entries that switch off **someone else's** plugin; whether an `around` can skip `$proceed` |
| `<virtualType>` | `etc/**/di.xml` | base type + the argument that makes it different; who consumes it (grep the virtual name) |
| `<type><arguments>` | `etc/**/di.xml` | injected collections/pools/strategies (e.g. `xsi:type="array"` of handlers) — these are extension points; scalar/config args |
| Area scoping | path `etc/<area>/di.xml` | `global` vs `frontend`/`adminhtml`/`webapi_rest`/`graphql`/`crontab` — behavior differs per area |
| Proxies / lazy | `\Proxy` in di.xml or constructors | why (circular dep, heavy object, session) |
| Shared=false | `shared="false"` | per-request instances; stateful services |
| ObjectManager direct | inventory `signals` | location + whether it is a factory-like legit use or a workaround |
| Generated code | Factory/Interceptor/ExtensionInterface | requires `setup:di:compile` in production; not in source tree |

For every plugin and preference on a **class outside the module**: open the target method in its
owning module, confirm the signature, and state exactly what changes in its behavior.

## 3. Events and observers

| Check | Record |
|---|---|
| Observed events (`etc/**/events.xml`) | event name, area, observer class, what it mutates; `disabled="true"` overrides of other modules' observers |
| Who dispatches each observed event | core or custom; the payload keys the observer reads |
| Events the module dispatches (`->dispatch('name'` ) | name, payload keys, consumers elsewhere (incoming refs with the event name as an extra pattern) — this is a public contract |
| Observer ordering assumptions | Magento does not order observers of one event; any reliance on order is a risk |

## 4. Service contracts and API surface

- `Api/` interfaces and `Api/Data/` DTOs: which have preferences, which are used by other modules
  (incoming refs). Treat every interface consumed outside the module as a compatibility contract.
- Repositories: whether `save/getById/getList` go through ResourceModel or raw SQL; SearchCriteria support.
- `etc/webapi.xml`: route, method, service class::method, ACL resource (`anonymous`/`self` = security note).
- GraphQL: `etc/schema.graphqls` types and `@resolver` classes; `@cache(cacheIdentity:)`; resolver auth checks.
- Public PHP constants or static helpers used by other modules (e.g. a shared hash) are contracts too.

## 5. Routing and controllers

- `etc/<area>/routes.xml`: router id, frontName, `before=`/`after=` module overrides of another
  module's controllers (non-standard).
- Each controller: HTTP verb interface (`HttpGet/PostActionInterface`), `ADMIN_RESOURCE` (admin),
  CSRF handling (`CsrfAwareActionInterface`, form key), input params read, result type, redirects.
- Custom routers (`RouterInterface` in di.xml `RouterList`) — record match rules and order.

## 6. Persistence

| Check | Record |
|---|---|
| `etc/db_schema.xml` | tables, PK, unique keys (= business uniqueness), FKs and `onDelete`, notable indexes; columns only when a rule depends on them |
| `db_schema_whitelist.json` | present and consistent with schema (missing = cannot drop columns safely) |
| Data/schema patches (`Setup/Patch`) | what data they seed, `getDependencies`, `revert` support, idempotency |
| Legacy `Setup/InstallSchema`, `UpgradeData` | version-gated logic still relevant? |
| ResourceModels and collections | `_construct` table + id field; overridden `_beforeSave/_afterLoad`; custom joins |
| Raw SQL (`getConnection`, `insertOnDuplicate`, `insertMultiple`) | which tables, why repositories are bypassed, atomicity, whether caches/indexers are notified |
| Transactions and locks | `beginTransaction` scope, `forUpdate`, `LockManagerInterface`, `GET_LOCK`; what concurrency they guard against |
| Idempotency | re-running an import/cron/consumer: duplicate rows? upsert keys? |
| EAV attributes / extension attributes | entity, attribute code, backend model, how values load (plugin on repository `afterGet`?) |
| Serialized/JSON columns, hashes | format, who reads them, migration cost |
| Tables of **other** modules written to | coupling: list explicitly |

## 7. Configuration

- `system.xml` paths (inventory gives `section/group/field` + scopes) and `config.xml` defaults.
- Where each path is **read** (`scopeConfig->getValue`, config model constants) and with which scope
  — a field shown at store scope but read at default scope is a bug-shaped finding.
- Encrypted (`backend_model` `Encrypted`) and sensitive (`di.xml` `sensitive`/`environment` paths) fields:
  name them, never values.
- `canRestore`, `depends`, custom `frontend_model`/`backend_model`/`source_model` behaviors.
- Feature flags that gate whole subsystems.

## 8. Asynchronous and scheduled work

- Cron (`etc/crontab.xml`, `cron_groups.xml`): job code, schedule or `config_path`, group, method;
  overlap protection; batch size; what happens on partial failure.
- Queues (`communication.xml`, `queue_*.xml`): topic → publisher → consumer → handler; payload type;
  connection (db/amqp); `maxMessages`; retry/poison handling; consumers must be started by
  `cron_consumers_runner` or supervisor — say which applies if configured.
- CLI (`CommandList` in di.xml): command name, options, side effects, safety.
- Indexers / mview: indexer id, subscriptions (tables), full vs partial reindex, dependent indexers.
- Cache: custom cache types (`cache.xml`), tags, `IdentityInterface` on blocks/models, explicit
  `cleanType`/`clean` calls; full-page-cache implications (`cacheable="false"`, private content).

## 9. Frontend and admin UI

- Layout handles (inventory lists files); blocks/view models; templates and what data they render.
- Templates overriding core (`Magento_X::` paths in the module's `view/*/templates/` mirror) and
  theme overrides of this module (incoming-refs).
- UI components: listing/form XML → data provider class → collection; mass actions; inline edit;
  buttons; JS components referenced.
- `requirejs-config.js`: `map` (replacement), `mixins` (wraps core JS), `paths`, `shim`; each mixin's
  target and what it changes.
- KnockoutJS components, `customer-data` sections (`sections.xml` invalidation), checkout layout
  processors and `LayoutProcessor` plugins.
- AJAX endpoints: JS caller → controller → response format.
- Admin: menu, ACL tree, grids, forms, config sections.

## 10. External integrations

- Client classes (HTTP/SOAP/SDK), base URLs (config paths, not values), auth method (key file, OAuth,
  token) — never copy credentials or key-file contents.
- Request/response mapping, pagination, rate limits, timeouts, retry/backoff, idempotency keys.
- Failure behavior: exception types caught, what is logged, what the user/admin sees, partial-state cleanup.
- Inbound webhooks/callbacks: route, signature/auth verification, replay protection.
- SSRF/URL handling if URLs come from config or user input.

## 11. Cross-cutting

- ACL resources and where each is enforced (controller `ADMIN_RESOURCE`, `_isAllowed`, webapi `resource`).
- Input validation and escaping in templates (`$escaper`), file uploads (allowed extensions, storage path).
- Logging: logger class/virtualType, handler file name (`var/log/<name>.log`), log levels, PII in logs.
- Multistore: store/website resolution, `ScopeInterface` usage, store emulation, per-store data in tables.
- Localization: `i18n/*.csv`, translated strings in JS.
- Performance: loops with queries, full-collection loads, large imports in one transaction, missing indexes for filters used.
- Compatibility: PHP version features used vs composer constraint; Magento APIs deprecated in the locked version.

## 12. Tests

- `Test/Unit`, `Test/Integration`, `Test/Mftf`, `Test/Api-functional`, JS tests.
- Map test classes to behaviors (read test method names and key assertions, not just file names).
- Gaps: critical paths (sections 4–8) with no test.
- How to run, only if the project has it: `phpunit.xml(.dist)` under `dev/tests/unit` or the module,
  `vendor/bin/phpunit` present, container wrappers (warden/docker/ddev) noted in project docs.

---

## Non-standard behavior catalogue

Look for these explicitly. Each found instance becomes an entry in `module.md` §9 using the
**deviation record**. Detection hints point at inventory sections or greps.

| Pattern | Detection hint |
|---|---|
| Preference on a core class or interface (global replacement) | di.xml `preference for="Magento\…"` |
| `around` plugin that can skip `$proceed()` or changes argument/return types | read every `around*` |
| Plugin disabling another module's plugin / observer `disabled="true"` | di.xml / events.xml |
| Controller override via `routes.xml` `before=` | routes.xml |
| Repository bypass with raw SQL / `insertOnDuplicate` | signals: direct DB |
| Writes to another module's tables | raw SQL table names |
| Direct `ObjectManager` use | signals |
| Custom locking / `forUpdate` / advisory locks | signals |
| Custom hashing, normalization, serialization that other code or stored data depends on | signals: hashing |
| Business rules inside generic infrastructure (plugins on framework classes, observers on generic save events) | wiring |
| Static state, singletons holding request data, registry (`Magento\Framework\Registry`) | grep `static \$`, `Registry` |
| Initialization-order dependence (needs another module's config/plugins first; relies on `sequence`) | module.xml sequence + plugin sortOrder |
| Area emulation / store emulation inside cron or CLI | signals: scope |
| Custom routers, URL rewrites generated by code | di.xml RouterList, `url_rewrite` writes |
| JS `map` replacement or mixins on checkout/customer-data | requirejs-config |
| Template overrides of core modules | `view/*/templates/` paths mirroring `Magento_*` |
| Config read at a different scope than declared in system.xml | config section |
| Backward-compatibility shims, deprecated paths kept alive, legacy setup scripts alongside patches | markers, Setup/ |
| Exceptions swallowed (catch without rethrow/log) on critical paths | read catch blocks on critical paths |
| Behavior gated by environment (`deploy mode`, `env.php` keys, hard-coded hosts) | grep `getMode`, `DeploymentConfig`, hostnames |

### Deviation record (one per significant deviation)

```
#### <short title>
- What: <behavior that differs from standard Magento practice>
- Where: <path::symbol, config file + node>
- Why: <evidence-backed reason | "No evidence of intent in code/commits" | (inferred) …>
- Effect: <what behavior changes for callers/core/other modules>
- Preserve: <what must stay true when modifying>
- Risk: <side effects, upgrade/compat risk>
- Classification: deliberate design | workaround | probable technical debt | unclear
```

Evidence for "Why" may come from code comments, commit messages (`git log -S'<symbol>' --format='%h %s' -- <root>`),
module docs, or tests. Without such evidence, say so — do not supply a motive.

---
name: magento-cross-project-extraction
description: Method for turning a project-specific Magento 2 module into requirements for a new independent cross-project module — finds the universal purpose, sorts every feature into KEEP, GENERALIZE or EXCLUDE, and defines when the user must choose, how the new module is designed and when it counts as independent. Used by the magento-refactoring-orchestrator skill and its agents when the flag --remove-coupling is given. It only defines requirements; it does not create the module.
---

# Cross-project extraction

The existing module (the **source module**) is a source of knowledge: what problem is solved, by which rules, in which scenarios. The result is a **new module** that does the universal part of that job in any Magento, knows nothing about the source project, and is designed anew. The source module is never changed.

Replacing hard dependencies with interfaces or adapters is not the goal. What belongs only to the source project is not carried over in any form.

**Inputs:** the code of the source module; its reports 01–04 in `.dev/<Source_Module>/`; the project components needed to understand the logic; the user's requirements; the policies in `.claude/policies/magento-refactoring/`. Reports describe the present, they are not requirements. Reconsider `04-reusability.md` critically: its advice to move an integration into an adapter does not mean the adapter should exist. The user's explicit requirements come first.

## 1. Purpose

1. What problem does the module solve, and what is its main business purpose?
2. List all its present responsibilities.
3. Find the project-specific ones (section 3) and separate them from the universal ones.
4. State the target purpose in one or two sentences, and the limits of responsibility.

The purpose must be clear to someone who has never seen the source project, its modules, processes or infrastructure. A missing custom dependency does not make a feature universal: ask whether another shop would need the feature at all.

## 2. Classification

Every feature of the source module gets exactly one category:

| Category | When | What happens |
|---|---|---|
| **KEEP** | universal and part of the target purpose | business behaviour is preserved, the implementation may be new |
| **GENERALIZE** | part of the purpose, but implemented through the source project | its business value is preserved through a universal mechanism |
| **EXCLUDE** | specific to the source project, or outside the purpose | not carried over, rewritten, abstracted, or offered as an optional adapter |

Typical ways to generalize: settings from an external system → Magento Admin configuration; a check of a custom attribute → configurable Magento Conditions; a particular theme → standard storefront mechanisms; hardcoded values → configuration, but only where someone really needs to change them.

A feature is not kept because it exists. A feature is not excluded because generalizing it is laborious: then it is GENERALIZE, or a question to the user.

## 3. What to look at

Custom modules; CRM, ERP and other project integrations; custom entities and attributes; project tables; business rules, statuses and constants of the project; hardcoded identifiers; codes of shipping and payment methods; store views; themes; custom GraphQL schemas and API contracts; data structures of external systems; infrastructure; checkout changes; cron jobs, observers, plugins and consumers of the project; responsibilities that do not belong to the main purpose.

A dependency is not project-specific just because it is external. Magento Core, public libraries, and the external service that the module exists for are natural dependencies when they are justified: a payment module depends on the API of its payment system, but not on the CRM of one shop.

## 4. When to ask the user

**Several purposes.** If two or more purposes remain that could each be a module of its own, do not choose. Give for each: its name, how it differs, the features that would remain; then a recommendation, and ask. Features that naturally support the main purpose are not separate purposes.

**Critical rules.** If business rules, security, payments or other critical operations are unclear, ask before the implementation. Never invent such rules.

**Do not ask** about each obvious project dependency. With one clear purpose, go on.

## 5. Name

`Vendor_<ModuleName>` in `app/code/Vendor/<ModuleName>/`, namespace `Vendor\<ModuleName>`. If the user gave no name, derive it from the actual target purpose, in PascalCase, without the name of the source project. `Vendor` here and in the other files of the framework is the value of `extraction.vendor` in `rules.json`; if it was changed, use that value.

## 6. Design of the new module

- Design it from the purpose. Do not copy directories, classes, methods, interfaces, properties, constants, constructors, attributes, tables, configuration paths, API contracts, events, routes or frontend components mechanically. A name, an algorithm or a technical solution may be reused when it fits the new design and is correct.
- Leave behind outdated decisions, defects and unjustified limits of the source module.
- No compatibility layer for the source module and no data migration from it, unless the user asks.
- **Native first.** For every mechanism look for the Magento one before designing your own: System Configuration, Dynamic Rows, Conditions and Rule Models, UI Components, Service Contracts, Data Providers, Source and Backend Models, configuration validation, payment and other integration frameworks, cron and queues. Check that it exists in the target Magento versions. Do not copy whole Core classes without a proven need.
- For an external service read the official documentation of the provider. The source module is not proof that its use of the API is complete or current. What could not be checked is stated as such.
- **Minimal:** the smallest data model, no settings for imagined needs, no extension points without a present need. Universal does not mean supporting every scenario.

## 7. Independence

The new module:

- installs without the source module and works in a clean Magento;
- has no dependency, direct or through others, on custom modules, attributes, entities, tables or themes of the source project;
- has no hardcoded project values, secrets, test credentials or data of the project;
- declares everything it uses in `composer.json` (`vendor/…`, type `magento2-module`, PSR-4, `registration.php`), and load order in `<sequence>` where it matters;
- has its own table names, configuration paths and contracts; sharing them with the source module needs a stated reason, for example a standard Magento section;
- keeps in Magento Admin what an administrator must be able to change.

The validator confirms this by the criteria `I-01`…`I-13` in `extraction.criteria` of `.claude/policies/magento-refactoring/rules.json`. Scripts find names and references; behaviour, DI, frontend and data structure are judged by reading.

## 8. README.md

In the root of the new module, in English, short (the limit is in `rules.json`), with exactly these headings:

```
# <Module title>          the text names Vendor_<ModuleName>
## Overview
## Features
## Requirements
## Installation
## Configuration
## Usage
## License                only if the user or the repository defines a licence; never invent one
```

It describes only what works now: real Magento and PHP requirements, relevant installation commands, the main Admin settings, one short practical example. Nothing about the source project, its integrations or the refactoring; no secrets; no internal documentation from `.dev/`. Claim no version or installation method that was not confirmed.

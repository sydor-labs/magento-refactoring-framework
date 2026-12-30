---
name: magento-xml-style
description: Formatting, comment and naming policy for XML files, primarily Magento 2 (di.xml, db_schema.xml, layout, system.xml, ui_component, module.xml, etc.). Use whenever an XML file is created, edited, reviewed or reformatted — including adding a node, column, plugin, preference or config field to an existing XML file — even when the user does not ask for formatting.
---

# Magento XML style

Applies to every XML file Claude creates or changes. Rules are grouped by section so new
ones can be added without rewriting the rest.

## 1. Priorities

When rules pull in different directions, the higher one wins:

1. Magento 2 conventions and Magento Core coding style.
2. Minimalism — no redundant elements, attributes or comments.
3. Clarity and consistency.
4. Preservation of existing behavior and compatibility.
5. Minimal, focused diffs.

When `vendor/magento/` exists, use the equivalent core file (same file type, same
subsystem) as the style reference, within the explicit rules below. A project-level
instruction or skill that is stricter about XML takes precedence over this one.

## 2. Comments

Only these XML comments (`<!-- ... -->`) are allowed:

- **Copyright header** — immediately after the `<?xml ...?>` declaration. Keep existing
  copyright and license headers; never remove a mandatory legal notice. Do not add one
  where the project's files don't carry one.
- **Section comment** — a short label for a group of related elements, named after the
  elements or configuration section it groups: `<!-- Cms Page -->`,
  `<!-- Product Attributes -->`, `<!-- Shipping Methods -->`. Add one only when the
  grouping is not already obvious from the structure.

Everything else is prohibited in new or modified XML: explanations of what an element or
attribute does, implementation notes, TODO/FIXME, comments stating obvious behavior,
commented-out XML. The only exception is a legal or tooling-generated comment that cannot
safely be removed.

This section is about XML comments only. Attributes named `comment` (e.g. in
`db_schema.xml`) are data, governed by section 4.

## 3. Formatting

- 4-space indentation, never tabs. UTF-8, LF line endings, no trailing whitespace.
- Keep or add `<?xml version="1.0"?>` as Magento core does.
- Double-quoted attribute values.
- Self-closing tags for empty elements (`<column .../>`, `<plugin .../>`).
- Short tags on one line. When an opening tag gets long, wrap remaining attributes onto
  continuation lines indented one level deeper than the tag, as core does:
  ```xml
  <column xsi:type="smallint" name="block_id" unsigned="false" nullable="false" identity="true"
          comment="Entity ID"/>
  ```
  No fixed line-length limit — wrap only when it helps readability.
- No unnecessary blank lines; at most one blank line between sibling groups.
- Keep existing attribute order unless a change is clearly justified.

## 4. db_schema.xml columns

Applies only to `<column>` elements inside `<table>` in `db_schema.xml`.

**`comment` attribute** — at most 5 words. A concise English noun phrase that keeps the
column's real meaning, uses Magento terminology, and doesn't verbosely restate the name.
- Bad: `comment="Requests repeated after the service reported itself busy"`
- Good: `comment="Service busy retry count"`

**`name` attribute** — lowercase `snake_case`, at most 4 underscore-separated words.
Meaningful and unambiguous; no filler words or redundant prefixes (e.g. the table name);
no abbreviations unless established in Magento or the project (`id`, `qty`, `sku`, `url`).
- Bad: `name="number_of_retries_after_service_busy"`
- Good: `name="service_busy_retry_count"`

**Compatibility**
- These limits apply to newly introduced columns.
- Never rename an existing column, table, index or constraint just to meet these rules,
  and never introduce a schema migration silently. Non-conforming existing names stay.
- If a new name cannot meet the limits without becoming ambiguous, keep the clear name
  and report the exception to the user.

## 5. Naming and structure

- Follow Magento's naming for the file type and subsystem; reuse names the subsystem
  already establishes.
- Identifiers are descriptive but concise; don't abbreviate at the cost of clarity.
- No unnecessary nesting, no redundant elements or attributes (e.g. attributes restating
  the XSD default where core omits them).
- Do not reorder elements where order can affect behavior (layout instructions, `sortOrder`
  -less lists, `<sequence>`, argument arrays).
- Preserve namespaces, `xsi:noNamespaceSchemaLocation`, and Magento URNs exactly.
- The column limits in section 4 do not apply to any other element or attribute.

## 6. Editing existing files

- Follow the file's existing structure where reasonable.
- Apply these rules to new elements and to the elements you modify — nothing else.
- Do not reformat, clean up, or rename unrelated parts of the file; reformat a whole file
  only when explicitly asked.
- Prefer the smallest diff that does the job and preserves behavior and compatibility.

## 7. Validation

Before finishing an XML change:

- Syntax: `xmllint --noout <file>`.
- XSD: validate when practical, resolving the `urn:magento:...` schema to its file under
  `vendor/magento/` (or `lib/internal/`), e.g. `xmllint --noout --schema <xsd> <file>`.
  Use existing project tooling; don't add dependencies for this.
- Namespaces, URNs and required attributes are intact.
- No prohibited comments were introduced (section 2).
- New `db_schema.xml` columns: comment ≤ 5 words, name ≤ 4 segments (section 4).
- `git diff` shows no unintended structural or semantic changes.

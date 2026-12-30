# Comments policy

Used by the hooks (through `comment_check.py`), the implementer and both validators. The limits, patterns, formats and guarded annotations that scripts apply are in [rules.json](rules.json).

## 1. Self-documenting code

The goal is few comments, because structure and names already explain the code. The rules cover every source file of the module whose format allows comments. XML follows the stricter `magento-xml-style` skill for new and modified elements.

1. A descriptive comment has at most three meaningful lines.
2. It says what the code does or why a non-obvious decision is needed. It does not retell the implementation.
3. No comment when structure, signature and names make the purpose clear.
4. Improve a name before adding a comment.
5. Do not repeat what a type or a name already says.
6. A comment does not excuse needless complexity; simplify the code.
7. Keep explanations of non-obvious business rules, limits, exceptions, external requirements and workarounds.
8. No outdated, wrong or misleading comments.
9. Do not split a long comment into several blocks, or hide text in annotations, to get around the limit.
10. Comments in code are in English.
11. In a module created with `--remove-coupling` no comment mentions the source project, the source module or the extraction.

**The length limit does not apply to:** copyright and license notices; original comments of inherited or copied Magento Core code; required PHPDoc annotations; necessary documentation of public APIs and Service Contracts; types that PHP 7.4 cannot express; directives of analysers, IDEs and other tools.

An exception is judged by the actual purpose of the comment, not by its syntax: `@api` on a class does not make a retelling of its code necessary.

Never remove functional annotations: `@api`, `@deprecated`, `@see`, and the parameter and return types that signatures cannot express, including those that Magento reads by reflection for Web API.

## 2. What the script decides and what people and agents decide

The script finds facts: length, split blocks, language, lost protected comments and annotations, unsupported formats. It never deletes or rewrites text. Whether a comment is needed, true and well worded, and whether a name is good, is decided by `comments-validator`.

Violations in comments that existed before the refactoring are warnings; the plan decides whether they are in scope.

## 3. Origin of Magento Core code

**Finding it.** For a file that may be copied or adapted:

1. Look at the namespace, class structure, methods, copyright and other signs. A copyright alone proves nothing: it is often pasted into custom files.
2. Find the original in the installed Magento packages: `provenance.py --module <module> <file>` gives the candidate, its package version, the similarity, and for each member `original`, `modified` or `custom`.
3. If it finds nothing but the signs remain, compare with another available version of Magento: the Composer cache, another local project, the public Magento repository.
4. Record the version and the path of the original.
5. Compare by classes, methods, properties and constants, not by the whole file.

**Handling it.**

- Copyright and license notices stay unchanged.
- Comments of unchanged original methods stay unchanged.
- Original comments of methods that kept their name but changed their body stay unchanged too; a short note on the custom behaviour may be added next to them.
- If an original comment became wrong after the behaviour changed, do not edit it: report it, and the user approves the correction.
- New custom classes, methods, properties and constants follow section 1. Core origin of the file does not exempt them.
- If the origin cannot be established reliably, do not change comments that may be protected.
- Files in `vendor/` are only read and compared.

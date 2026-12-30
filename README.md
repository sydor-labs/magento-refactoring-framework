# Magento Refactoring Framework

**English** | [Українська](README.uk.md)

A set of agents and skills for Claude Code that analyses a Magento 2 module, plans its refactoring, carries out the changes and verifies them independently. A separate mode turns a module tied to one project into a plan, or the code, of a new reusable module.

## Contents

- [The problem it solves](#the-problem-it-solves)
- [Features](#features)
- [Agents](#agents)
- [How it works](#how-it-works)
- [Installation](#installation)
- [Steps and commands](#steps-and-commands)
- [Example: a reusable payment module](#example-a-reusable-payment-module)
- [Outputs](#outputs)
- [Value for the business and the team](#value-for-the-business-and-the-team)
- [Limitations](#limitations)

## The problem it solves

| Problem | Solution |
| --- | --- |
| Nobody remembers how an old module works | Reports on its purpose, architecture, scenarios and risks, with references to the code |
| A module works in one store only | Reusable functionality is separated from project-specific logic, and a new module is planned |
| Refactoring silently breaks behaviour | The initial state is kept, and changes are compared with it and pass a Quality Gate |
| An AI agent changes too much | Hooks limit which files each role may change |
| Authors review their own work | Changes are judged by separate agents that did not write the code |

## Features

- Analysis of a module of any size, based on its code
- A plan with numbered steps and acceptance criteria
- Separation of reusable and project-specific features
- Implementation within the agreed scope, without commits or pushes
- Checks of comments, compatibility, coding standards, tests and DI
- A final verdict: `APPROVED` or `BLOCKED`

## Agents

The `magento-refactoring-orchestrator` skill manages the process but does not analyse or change code itself.

| Agent | Responsibility | May write |
| --- | --- | --- |
| `magento-module-analyzer` | Investigates the module | Reports 01–04 |
| `refactoring-planner` | Prepares a plan from the reports and the code | Plan 05 |
| `refactoring-implementer` | Carries out the approved plan | Code within the scope of the run |
| `comments-validator` | Reviews comments, names and readability | Nothing |
| `refactoring-validator` | Compares the result with the plan and the original behaviour | Validation report 06 |

For the agents, the reports are a map, not evidence. Every conclusion the plan relies on is checked in the code. If the two disagree, the code wins.

## How it works

1. **Analysis.** An agent describes the module in four reports. Reports that are still current are reused.
2. **Plan.** The planner checks the conclusions in the code and defines the steps.
3. **Approval.** Changes that break compatibility or behaviour are put to a person for a decision.
4. **Implementation.** The implementer carries out the steps of the plan.
5. **Verification.** Comments are checked first, then the Quality Gate runs, and an independent validator comes last.
6. **Corrections.** Remarks go back to the implementer, for up to three rounds by default.

The `analyze` and `plan` modes do not change code.

## Installation

**Requirements:** Linux, [Claude Code](https://code.claude.com/docs) with access to Opus and Sonnet models, Python 3.12+, PHP CLI, Git, Bash and Perl. Some checks need PHPCS, PHPUnit or PHPStan in the project. If a required tool is missing, its check gets `NOT_RUN` and blocks approval.

1. Copy the contents of `.claude/` into the `.claude/` directory of a Magento project.
2. Run `claude` in the project root and accept the trust dialog. Without this, the guard hooks do not work.
3. If needed, change the vendor of new modules: `extraction.vendor` in `.claude/policies/magento-refactoring/rules.json`. The default is `Vendor`.

To check the installation, run this from the project root:

```bash
python3 .claude/hooks/magento-refactoring/framework_update.py verify .claude
```

## Steps and commands

Commands are run inside a Claude Code session:

```text
/magento-refactoring-orchestrator <mode> <module path> [arguments] [constraints]
```

### Typical sequence

```text
# 1. Understand the module: reports 01–04
/magento-refactoring-orchestrator analyze app/code/Vendor/Module

# 2. Get a plan without changing code
/magento-refactoring-orchestrator plan app/code/Vendor/Module

# 3. Refactor, approving the plan before any change
/magento-refactoring-orchestrator refactor app/code/Vendor/Module --confirm-plan

# 4. Review the diff and commit it yourself
```

Step 1 is optional: if there are no current reports, the orchestrator runs the analysis itself.

### Modes

| Mode | What it does | Changes code |
| --- | --- | --- |
| `analyze` | Creates reports 01–04 | No |
| `plan` | Analyses the module and prepares a plan | No |
| `refactor` | Runs the full cycle and preserves behaviour | Yes |
| `generalize` | Removes ties to the project | Yes |
| `validate` | Checks changes that were already made | Only corrects remarks, if there is a plan |

### Arguments

| Argument | Modes | Purpose |
| --- | --- | --- |
| `--confirm-plan` | `refactor`, `generalize` | Show the whole plan and wait for approval |
| `--max-iterations <n>` | `refactor`, `generalize`, `validate` | Limit the number of correction rounds |
| `--allow <path>` | `refactor`, `generalize` | Allow changes in one more path. Cannot be combined with `--remove-coupling` |
| `--base <revision>` | `validate` | Git revision before the changes. `HEAD` by default |
| `--remove-coupling` | `plan`, `generalize` | Leave the source module unchanged and design or create a new one based on it |
| `--target-name <name>` | With `--remove-coupling` | Name of the new module |
| `--purpose "<text>"` | With `--remove-coupling` | Purpose of the new module. Everything else is excluded |

Any text after the arguments is passed to the agents as additional constraints.

### Running the analyser on its own

```bash
# Reports 01–04, also for a module given as a repository link
claude --agent magento-module-analyzer "Analyse app/code/Vendor/Module"
```

```text
# One concise module.md in English: context for AI-assisted development
/magento-module-analyzer Vendor_Module
```

## Example: a reusable payment module

This example is based on a real run. The names of the project, its modules and internal systems have been replaced.

**Starting point.** The `Project_LiqPay` module accepted payments in one store only: keys and payment recipients came from an internal CRM, while the checkout and the checks depended on other modules of the project.

**Goal.** Get a plan of a reusable `Vendor_LiqPay` module for standard Magento without changing the source module.

```text
/magento-refactoring-orchestrator plan app/code/Project/LiqPay --remove-coupling --target-name LiqPay --purpose "Accept LiqPay payments in the standard checkout and split a payment between merchants when needed"
```

**What the agents did**

1. The analyser described the module and rated it `Project-Specific`.
2. The planner checked the reports against the code and sorted 29 features into three categories.
3. A person approved the critical business rules, including those for splitting and refunding payments.
4. The planner designed the new module and prepared a plan of 17 steps.

| Category | Features | Example decision |
| --- | --- | --- |
| `KEEP` | 10 | Payment method, widget, signature check, invoice |
| `GENERALIZE` | 8 | Keys from the CRM → encrypted settings in Magento Admin |
| `EXCLUDE` | 11 | Confirmation in the CRM, synchronisation with the accounting system, regional rules of the store |

**How the planned architecture differs**

| Before | Planned |
| --- | --- |
| The CRM decides who receives the payment | Merchants and standard Magento Conditions in the admin panel |
| The checkout depends on modules of the project | Standard checkout and Magento Payment Gateway |
| Custom order statuses | Standard Magento statuses |
| Not every payment notification has its signature checked | A signature is required for every part of a payment |

**Result.** A complete plan for rewriting the module on standard Magento infrastructure: architecture, steps, risks, tests and acceptance criteria. The source module was not changed. No new code was created at this stage.

**Next step.** Create the module from this plan and check that it is independent of the project:

```text
/magento-refactoring-orchestrator generalize app/code/Project/LiqPay --remove-coupling --target-name LiqPay --confirm-plan
```

In this mode the framework searches the new code for traces of the source project, checks that the source module has not changed, and compiles the new one in a temporary clean Magento.

## Outputs

Reports are saved to `.dev/<Module_Name>/` in Ukrainian:

| File | Content |
| --- | --- |
| `01-business.md` | Purpose, rules and users |
| `02-technical.md` | Architecture, data, integrations and risks |
| `03-usage.md` | Configuration, scenarios and troubleshooting |
| `04-reusability.md` | Ties to the project and potential for reuse |
| `05-refactoring-plan.md` | Target architecture, steps, tests and acceptance criteria |
| `06-refactoring-validation.md` | Results of the checks and the verdict |

For a new module, files 01–04 are in the folder of the source module, and files 05–06 are in the folder of the new one.

## Value for the business and the team

- The decision to move, rewrite or keep a module is based on facts
- Work done for one project can be reused in others
- Risks and disputed rules are visible before development starts
- Every change can be traced to a step of the plan and the result of a check

## Limitations

- One run handles one module. Several modules are analysed and planned separately.
- The hooks protect against agent mistakes but are not full isolation.
- `APPROVED` does not replace code review or testing in a staging environment. Interaction with external services has to be checked separately.

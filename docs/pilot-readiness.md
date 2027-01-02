# Production-readiness assessment

**CrossSight is not ready for production, and it does not yet meet the specification's definition of an enterprise pilot,** because that
definition needs IDMC mapping repair, which isn't built. It is ready for a **supervised trial outside production** with one team's PowerCenter
exports and logs, once the four steps below are done.

## The definition of done, step by step

| The user can | State |
|---|---|
| Upload an IDMC session log | Works. Synthetic logs only |
| Get a root cause analysis with evidence | Built, and citations are checked by code. Claude's quality on real logs isn't measured |
| Retrieve the original mapping | PowerCenter: by upload. **IDMC: not built** |
| Understand its structure | PowerCenter: works. **IDMC: not built** |
| Get a justified correction | PowerCenter: works on the ten synthetic faults. **IDMC: not built** |
| Get a complete corrected mapping | PowerCenter: works on synthetic files. **IDMC: not built** |
| Validate the changes | PowerCenter: static checks work. Import and run evidence not tried with a real server |
| Compare the versions | Works |
| Get human approval | Works, enforced by the database |
| Deploy through supported IDMC APIs | **Not built.** PowerCenter: import by hand |
| Verify the outcome | PowerCenter: from an export. Not tried with a real server |

| The product must | State |
|---|---|
| Keep the original recoverable | Yes, byte for byte, as long as the encryption key is kept |
| Keep every change traceable | Yes |
| Have every deployment approved | Yes inside CrossSight. An import outside it can't be stopped |
| Back every claim of validation with evidence | Yes |
| Be reliable, secure and cost-efficient | Security is tested by the project only, and load isn't tested. Budgets cap the Claude cost |

Scores against the specification's targets are in [benchmark-results.md](benchmark-results.md), and open points in
[known-limitations.md](known-limitations.md).

## Before a supervised trial

1. **Hosting and backup.** Paid API and database plans, a daily dump, a restore that was tried, and a copy of the encryption key.
2. **Agreement on data.** Which logs may be used, that selected lines go to Claude, how long data is kept, and how it is deleted.
3. **Real files.** Three to five PowerCenter exports from a test repository, each with a log of a failed run.
4. **One full round in the test repository.** Repair, import by hand, run, export again. Correct the import check if it refuses a
   harmless difference.

## The trial

| | |
|---|---|
| People | One engineer, one approver, one administrator |
| Length | Four weeks |
| Scope | Logs of real failures. Mapping repairs in the test repository only |
| Record | For each log: the true cause, whether CrossSight named it, whether the cited lines support it, and the time taken with and without it |
| Stop at once if | Data of another tenant appears, a file changes outside the listed changes, or a deployment shows success without an import |

Judge it on the recorded cases and keep them separate from the synthetic scores.

## Before production use

- The trial's results meet the targets on real logs and mappings.
- An outside penetration test, with its findings fixed.
- A way to delete a customer's data (B6) and monitoring (O3).
- A load test on the hosting that will be used.

## For IDMC

A non-production organisation with a user who may export, import and run mappings. The first step there is small: export one mapping, change
one expression, import it, and see whether IDMC accepts it. The size of the remaining work depends on that answer.

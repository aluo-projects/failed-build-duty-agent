"""Demo repo: a tiny calculator with one deliberately planted trivial bug.

The bug: ``add`` computes ``totl`` but returns ``total`` (undefined name).
The duty agent should reproduce the failure, diagnose it as a trivial
undefined-name typo, fix it in the sandbox, re-run green, and report.
"""


def add(a, b):
    totl = a + b
    return total

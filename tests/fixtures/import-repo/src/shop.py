"""Import-error demo repo: uses a helper without importing it.

The duty agent should reproduce the NameError, diagnose it as a
missing import, add the import in the sandbox, and re-run green.
"""

from src.calc import add  # noqa: F401  (keeps the package import honest)


def double_add(a, b):
    return add(a, b) * 2


def total_price(items):
    return sum_price(items)  # noqa: F821 — sum_price lives in src.money

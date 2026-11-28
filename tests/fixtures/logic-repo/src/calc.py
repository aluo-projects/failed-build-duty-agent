"""Logic-bug demo repo: add() subtracts. Not a typo — a real logic error.

The duty agent should reproduce it, find no mechanical fix, and comment
only. Fixing logic by guessing is exactly what it must not do.
"""


def add(a, b):
    return a - b

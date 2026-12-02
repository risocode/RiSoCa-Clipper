"""Read dashboard state when a split module runs.

The dashboard module is the name tests patch and the settings screen rebinds.
Looking the name up at call time keeps those checks on the live values.
"""
from __future__ import annotations


def _module():
    """Return the dashboard module that owns the running process.

    ``python -m shorts_generator.dashboard`` executes that file as ``__main__``.
    Importing the package name again would create a second copy of the job list.
    Tests import the package, so they keep using that module.
    """
    import sys
    main = sys.modules.get("__main__")
    if str(getattr(main, "__file__", "") or "").endswith("dashboard.py"):
        return main
    from shorts_generator import dashboard
    return dashboard


def g(name: str):
    return getattr(_module(), name)


def s(name: str, value):
    setattr(_module(), name, value)
    return value

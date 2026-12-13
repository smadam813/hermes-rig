"""Unit tests for the open-factory plugin.

Plugin modules (cli, loader, ...) and the test helpers are imported as top-level modules.
"""
import os
import sys

_TESTS = os.path.dirname(os.path.abspath(__file__))
_PLUGIN = os.path.dirname(_TESTS)
for _p in (_TESTS, _PLUGIN):
    if _p not in sys.path:
        sys.path.insert(0, _p)

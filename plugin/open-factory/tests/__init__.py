"""Unit tests for the open-factory plugin. Plugin modules are imported as top-level modules."""
import os
import sys

_PLUGIN = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PLUGIN not in sys.path:
    sys.path.insert(0, _PLUGIN)

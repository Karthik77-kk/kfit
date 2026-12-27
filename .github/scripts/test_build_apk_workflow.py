"""Re-export BuildApkWorkflowTest for .github/workflows/pr-quality-gate.yml discovery.

Run: python3 -m unittest discover -s .github/scripts -p 'test_*.py' -v
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tests.test_build_apk_workflow import BuildApkWorkflowTest

__all__ = ["BuildApkWorkflowTest"]

if __name__ == "__main__":
    unittest.main()

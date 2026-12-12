# -*- coding: utf-8 -*-
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGINS = os.path.join(ROOT, "PythonPlugins")
FIXTURES = os.path.join(ROOT, "tests", "fixtures")
if PLUGINS not in sys.path:
    sys.path.insert(0, PLUGINS)

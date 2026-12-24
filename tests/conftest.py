"""Load the plugin folder as the package `agentry_browser` (its directory name has a dash, as Hermes plugins do)."""
import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

if "agentry_browser" not in sys.modules:
    spec = importlib.util.spec_from_file_location("agentry_browser", ROOT / "__init__.py", submodule_search_locations=[str(ROOT)])
    module = importlib.util.module_from_spec(spec)
    sys.modules["agentry_browser"] = module
    spec.loader.exec_module(module)

"""FlightInsight AI assistant: ASRS vector search, chatbot tools and the Streamlit UI.

The ASRS parsing and embedding code lives in functions/etl/ (the Function App deploys only that
folder) and is shared with the app, so functions/ is put on the import path here.
"""

import sys
from pathlib import Path

_FUNCTIONS = str(Path(__file__).resolve().parents[1] / "functions")
if _FUNCTIONS not in sys.path:
    sys.path.insert(0, _FUNCTIONS)

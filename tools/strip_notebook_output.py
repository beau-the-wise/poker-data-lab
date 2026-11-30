"""Git clean filter: removes outputs from Jupyter notebooks as they are committed.

Your notebooks on disk keep their outputs (charts, tables, results). Only the copy stored in git
is stripped, so personal results and hand IDs never reach GitHub.

Wired up in .gitattributes (*.ipynb filter=stripoutput) and this repo's git config:
    git config filter.stripoutput.clean "python tools/strip_notebook_output.py"
    git config filter.stripoutput.smudge cat
Reads a notebook on stdin, writes the stripped notebook to stdout. Standard library only.
"""
import json
import sys

raw = sys.stdin.buffer.read()
try:
    nb = json.loads(raw.decode("utf-8-sig"))
except ValueError:                       # not valid JSON: pass through unchanged
    sys.stdout.buffer.write(raw)
    sys.exit(0)

for cell in nb.get("cells", []):
    if cell.get("cell_type") == "code":
        cell["outputs"] = []
        cell["execution_count"] = None
    cell.get("metadata", {}).pop("execution", None)

sys.stdout.buffer.write((json.dumps(nb, indent=1, ensure_ascii=False) + "\n").encode("utf-8"))

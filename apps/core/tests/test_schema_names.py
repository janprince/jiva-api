"""Each API schema needs its own class name.

django-ninja names OpenAPI schemas after the class alone, so two classes
called `OrderOut` in different files share one entry, and the last one read
wins. Clients built from openapi.json (the staff portal's types) then see the
wrong shape. Give a new schema a name no other file uses.
"""

import ast
import collections
from pathlib import Path

API = Path(__file__).resolve().parents[3] / "api"

# Names used in more than one file before this check. Each should be renamed
# in time; don't add to the list.
KNOWN = {
    "AccessRequestOut", "AccountOut", "CentreRef", "ContactPointOut", "DecideIn", "Filters", "MembershipOut",
    "MessageIn", "Money", "PersonOut", "ProgressIn", "ProgressOut", "UploadOut",
}


def test_schema_class_names_are_unique():
    files = collections.defaultdict(set)
    for path in API.rglob("*.py"):
        for node in ast.parse(path.read_text()).body:
            if isinstance(node, ast.ClassDef):
                files[node.name].add(str(path.relative_to(API.parent)))
    clashes = {name: sorted(paths) for name, paths in files.items() if len(paths) > 1 and name not in KNOWN}
    assert not clashes, f"Give these schemas names of their own: {clashes}"

"""Execute only the fixed data verifier in a resource-limited process."""
import json
from .isolation import isolated
from .workspace import encode, digest

def test_source(raw, spec):
    payload = encode({"text": raw.decode("utf8"), "contract": spec}).encode()
    result = json.loads(isolated(payload))
    return {"source": digest(raw), "contract": digest(spec), "passed": result["passed"]}

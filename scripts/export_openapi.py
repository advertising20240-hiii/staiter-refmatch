"""Write docs/openapi.json and docs/openapi.yaml from the running application definition."""
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from refmatch.api import create_app  # noqa: E402

spec = create_app(":memory:").openapi()
(ROOT / "docs" / "openapi.json").write_text(json.dumps(spec, ensure_ascii=False, indent=1), encoding="utf-8")
(ROOT / "docs" / "openapi.yaml").write_text(yaml.safe_dump(spec, allow_unicode=True, sort_keys=False), encoding="utf-8")
print("paths:", len(spec["paths"]))

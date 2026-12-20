"""Export the MaintAI v2.1 OpenAPI 3.x schema for typed TypeScript client generation.

Usage:
    uv run python scripts/export_openapi.py
    uv run python scripts/export_openapi.py --output ../frontend/openapi.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.core.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Export MaintAI OpenAPI JSON schema")
    parser.add_argument(
        "--output",
        type=Path,
        default=ROOT / "openapi.json",
        help="Destination file path (default: openapi.json)",
    )
    args = parser.parse_args()

    settings = Settings(_env_file=None, app_env="dev")
    app = create_app(settings=settings)
    schema = app.openapi()

    output_path: Path = args.output
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(schema, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    op_count = sum(
        1
        for path_item in schema.get("paths", {}).values()
        for op in path_item.values()
        if isinstance(op, dict) and "operationId" in op
    )
    print(f"Exported OpenAPI {schema.get('openapi')} ({op_count} operations) -> {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

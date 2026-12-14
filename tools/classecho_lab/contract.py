"""Export the v1 wire inputs from the real router without importing credentials or starting the server."""

import argparse
import json
import tempfile
from pathlib import Path

from _paths import report_path, scratch_root

from tools.isolated_environment import guard_dotenv_loading, isolate_sqlite_environment


def describe():
    from fastapi import FastAPI

    from classroom_app.routers.classecho import router

    app = FastAPI(title="ClassEcho classroom protocol", version="1.0.0")
    app.include_router(router)
    spec = app.openapi()
    spec["components"]["securitySchemes"] = {
        "ClassEcho": {"type": "http", "scheme": "bearer", "description": "Short-lived device token"},
        "MiniProgram": {
            "type": "http",
            "scheme": "bearer",
            "description": "Existing bound WeChat mini-program session",
        },
    }
    for path, operations in spec["paths"].items():
        part = path.split("/v1/")[1]
        for operation in operations.values():
            if part.startswith("mobile/") or part in ("device-login/inspect", "device-login/confirm"):
                operation["security"] = [{"MiniProgram": []}]
            elif not part.startswith("device-login/") and part != "capabilities":
                operation["security"] = [{"ClassEcho": []}]
            if "422" in operation["responses"]:
                operation["responses"]["422"] = {
                    "description": "Invalid input. Submitted values are never echoed."
                }
    return spec


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    out = report_path(parser.parse_args().output)
    guard_dotenv_loading()
    with tempfile.TemporaryDirectory(dir=scratch_root(), prefix="ce-contract-") as root:
        isolate_sqlite_environment(Path(root))
        spec = describe()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(spec, ensure_ascii=False, indent=2), encoding="utf8")
        print(len(spec["paths"]), "paths")

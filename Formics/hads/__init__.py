import os

# Controller version, MAJOR.MINOR.PATCH (semantic versioning). Shown in the Monitor and reported to MCP clients.
# MAJOR: an existing project, ledger, binding or lead tool call stops working without migration.
# MINOR: new backward-compatible capability (a tool, setting, page or workflow).
# PATCH: fixes and visual changes with no new capability. Record every bump in CHANGELOG.md.
VERSION='4.10.0'
for flag in ("LANGSMITH_TRACING","LANGCHAIN_TRACING_V2","LANGCHAIN_TRACING"):
    os.environ[flag]="false"

import os

# Controller version. Shown in the Monitor and reported to MCP clients. Bump it with every change.
VERSION='3.8.0'
for flag in ("LANGSMITH_TRACING","LANGCHAIN_TRACING_V2","LANGCHAIN_TRACING"):
    os.environ[flag]="false"

"""MCP tool input schemas: capture at enrollment, compact display, argument checks. 3.20.0.

Only a common JSON Schema subset is checked: type, properties, required, additionalProperties false,
enum, string minLength/maxLength, numeric minimum/maximum, array items/maxItems. Other keywords are
ignored and reported as 'partly checked', never as a pass of the whole schema. The tool server remains
the authority; this only catches obvious mistakes before the operator is asked to pay for a call."""
import json

MAX_SCHEMA = 8000      # bytes of JSON kept per operation
CHECKED = {'type', 'properties', 'required', 'additionalProperties', 'enum', 'minLength', 'maxLength',
           'minimum', 'maximum', 'items', 'maxItems', 'description', 'title', 'default', '$schema'}
TYPES = {'object': dict, 'array': list, 'string': str, 'boolean': bool}


def capture(listing, operations):
    """{operation: {description, input}} for allowed operations from a tools/list result."""
    out = {}
    for tool in listing if isinstance(listing, list) else []:
        name = tool.get('name') if isinstance(tool, dict) else None
        if name in operations:
            schema = tool.get('inputSchema')
            text = json.dumps(schema) if isinstance(schema, dict) else ''
            out[name] = dict(description=str(tool.get('description') or '')[:400],
                             input=schema if text and len(text) <= MAX_SCHEMA else None,
                             truncated=bool(text) and len(text) > MAX_SCHEMA)
    return out


def _kind(value, want):
    if want == 'integer':
        return isinstance(value, int) and not isinstance(value, bool)
    if want == 'number':
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if want == 'null':
        return value is None
    return isinstance(value, TYPES.get(want, object))


def check(schema, value, where='arguments', problems=None, partial=None):
    """Returns (problems, partly_checked)."""
    problems = [] if problems is None else problems
    partial = [] if partial is None else partial
    if not isinstance(schema, dict) or len(problems) >= 8:
        return problems, bool(partial)
    if set(schema) - CHECKED:
        partial.append(where)
    want = schema.get('type')
    wants = want if isinstance(want, list) else [want] if want else []
    if wants and not any(_kind(value, w) for w in wants):
        problems.append(f'{where} should be {" or ".join(map(str, wants))}')
        return problems, bool(partial)
    if 'enum' in schema and value not in schema['enum']:
        problems.append(f'{where} must be one of {json.dumps(schema["enum"])[:200]}')
    if isinstance(value, str):
        if len(value) < schema.get('minLength', 0) or len(value) > schema.get('maxLength', 1 << 30):
            problems.append(f'{where} has the wrong length')
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if ('minimum' in schema and value < schema['minimum']) or ('maximum' in schema and value > schema['maximum']):
            problems.append(f'{where} is out of range')
    if isinstance(value, list):
        if len(value) > schema.get('maxItems', 1 << 30):
            problems.append(f'{where} has too many items')
        for i, x in enumerate(value[:32]):
            check(schema.get('items'), x, f'{where}[{i}]', problems, partial)
    if isinstance(value, dict):
        props = schema.get('properties') or {}
        for key in schema.get('required') or []:
            if key not in value:
                problems.append(f'{where}.{key} is required')
        if schema.get('additionalProperties') is False:
            for key in value:
                if key not in props:
                    problems.append(f'{where}.{key} is not accepted')
        for key, sub in props.items():
            if key in value:
                check(sub, value[key], f'{where}.{key}', problems, partial)
    return problems[:8], bool(partial)


def for_operation(cap, operation):
    return ((cap or {}).get('schemas') or {}).get(operation)


def validate(cap, operation, arguments):
    """Problems as text, or '' when the arguments fit (or no schema was captured)."""
    entry = for_operation(cap, operation)
    if not entry or not entry.get('input'):
        return ''
    problems, _ = check(entry['input'], arguments)
    return '; '.join(problems)


def summary(cap, operation):
    """Short text for prompts and the operator: property names, types and required flags."""
    entry = for_operation(cap, operation)
    if not entry:
        return 'No input schema captured. Re-read tool schemas in Monitor > Tools.'
    schema = entry.get('input') or {}
    props = schema.get('properties') or {}
    required = set(schema.get('required') or [])
    parts = [f"{k}{'*' if k in required else ''}:{v.get('type', 'any') if isinstance(v, dict) else 'any'}"
             + (f" one of {json.dumps(v['enum'])[:120]}" if isinstance(v, dict) and 'enum' in v else '')
             for k, v in list(props.items())[:24]]
    text = (entry.get('description') + ' · ' if entry.get('description') else '') + (
        'arguments ' + ', '.join(parts) + ' (* required)' if parts else 'no declared arguments')
    return text[:1200] + (' · schema too large to keep' if entry.get('truncated') else '')

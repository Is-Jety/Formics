"""Fixed, data-only test interpreter. No imports from the managed repository."""
import ast
import json
import operator
import sys

OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
       ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod,
       ast.Eq: operator.eq, ast.Lt: operator.lt, ast.Gt: operator.gt,
       ast.LtE: operator.le, ast.GtE: operator.ge, ast.NotEq: operator.ne}


def check(ok, why):
    if not ok:
        raise ValueError(why)


def integer(value):
    check(type(value) is int and value.bit_length() <= 128, "Integer outside supported range")
    return value


def evaluate(node, env):
    if isinstance(node, ast.Name):
        return env[node.id]
    if isinstance(node, ast.Constant):
        return integer(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        return -integer(evaluate(node.operand, env))
    if isinstance(node, ast.BinOp):
        return integer(OPS[type(node.op)](integer(evaluate(node.left, env)), integer(evaluate(node.right, env))))
    if isinstance(node, ast.Compare) and len(node.ops) == 1:
        return OPS[type(node.ops[0])](evaluate(node.left, env), evaluate(node.comparators[0], env))
    if isinstance(node, ast.IfExp):
        return evaluate(node.body if evaluate(node.test, env) else node.orelse, env)
    raise ValueError("Unsupported expression")


def contract(spec):
    check(isinstance(spec, dict), "Expected contract object")
    if set(spec) == {"contains", "excludes"}:
        check(all(isinstance(v,list) and len(v)<=64 and all(isinstance(x,str) and x for x in v)
                  for v in spec.values()) and spec["contains"], "Invalid text checks")
    elif set(spec) == {"json_fields"}:
        check(isinstance(spec["json_fields"], dict) and spec["json_fields"], "Require JSON fields")
    else:
        check(set(spec) == {"function", "cases"} and isinstance(spec["function"], str)
              and spec["function"].isidentifier(), "Unknown acceptance contract")
        cases = spec["cases"]
        check(isinstance(cases, list) and 0 < len(cases) <= 100, "Require 1 to 100 examples")
        for args, expected in cases:
            check(isinstance(args, list) and len(args) <= 16, "Invalid case arguments")
            for n in args:
                integer(n)
            if type(expected) is not bool:
                integer(expected)
    check(len(json.dumps(spec)) <= 16384, "Contract too large")


def unique(pairs):
    check(len(dict(pairs)) == len(pairs), "Duplicate keys")
    return dict(pairs)


def verify(text, spec):
    contract(spec)
    if "contains" in spec:
        check(all(x in text for x in spec["contains"]) and not any(x in text for x in spec["excludes"]),
              "Text requirements failed")
        return len(spec["contains"])+len(spec["excludes"])
    if "json_fields" in spec:
        actual = json.loads(text, object_pairs_hook=unique)
        check(isinstance(actual, dict), "Expected JSON object")
        for k, v in spec["json_fields"].items():
            check(k in actual and json.dumps(actual[k], sort_keys=True, allow_nan=False) ==
                  json.dumps(v, sort_keys=True, allow_nan=False), "JSON field mismatch")
        return len(spec["json_fields"])
    tree = ast.parse(text)
    check(len(list(ast.walk(tree))) <= 256 and len(tree.body) == 1, "Expected one small function")
    fn = tree.body[0]
    check(isinstance(fn, ast.FunctionDef) and fn.name == spec["function"] and not fn.decorator_list
          and not fn.returns and not fn.type_params and len(fn.body) == 1
          and isinstance(fn.body[0], ast.Return), "Unsupported function")
    a = fn.args
    check(not (a.vararg or a.kwarg or a.kwonlyargs or a.defaults or a.posonlyargs)
          and not any(x.annotation for x in a.args), "Only plain arguments allowed")
    names = [x.arg for x in a.args]
    check(len(set(names)) == len(names), "Duplicate argument")
    allowed = (ast.Name, ast.Load, ast.Constant, ast.UnaryOp, ast.USub, ast.BinOp, ast.Compare,
               ast.IfExp, *OPS.keys())
    for node in ast.walk(fn.body[0].value):
        check(isinstance(node, allowed), "Unsupported expression")
        if isinstance(node, ast.Name):
            check(node.id in names, "Unknown argument")
        if isinstance(node, ast.Constant):
            integer(node.value)
    for i, (args, expected) in enumerate(spec["cases"]):
        got = evaluate(fn.body[0].value, dict(zip(names, args, strict=True)))
        check(type(got) is type(expected) and got == expected, f"Case {i+1} failed")
    return len(spec["cases"])


if __name__ == "__main__":
    # Imports are complete. The verifier needs only its inherited pipes.
    def deny_external_access(event, args):
        if event.startswith(("open", "socket.", "subprocess.", "ctypes.", "os.", "winreg.", "import", "exec")):
            raise PermissionError("External access disabled")
    sys.addaudithook(deny_external_access)
    try:
        data = json.loads(sys.stdin.buffer.read(131072))
        print(json.dumps({"passed": verify(data["text"], data["contract"])}))
    except Exception as exc:
        # No candidate bytes, filenames or exception messages in the result.
        print(json.dumps({"failure": type(exc).__name__}))
        sys.exit(1)

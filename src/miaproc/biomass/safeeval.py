from __future__ import annotations

import ast
from functools import lru_cache
from types import SimpleNamespace
from typing import Any, Callable

import numpy as np


_ALLOWED_NP_ATTRS = {
    "exp", "log", "power", "sqrt",
    "maximum", "minimum", "where",
    "abs"
}

_ALLOWED_NAMES = {"np", "diam", "alt"}


def _numeric_function(name: str) -> Callable:
    function = getattr(np, name)

    def apply(*args):
        # NumPy emits floating-point warnings using its caller's Python
        # frame. Keep that machinery outside the restricted equation frame.
        return function(*args)

    return apply


_NUMPY_FUNCTIONS = SimpleNamespace(**{name: _numeric_function(name) for name in _ALLOWED_NP_ATTRS})


class UnsafeExpressionError(ValueError):
    pass


def _validate_ast(node: ast.AST) -> None:
    """Reject anything not in a small safe subset."""
    functions = {call.func for call in ast.walk(node) if isinstance(call, ast.Call)}
    namespaces = {func.value for func in functions if isinstance(func, ast.Attribute)}
    for n in ast.walk(node):
        if isinstance(n, ast.Name):
            if n.id not in _ALLOWED_NAMES or (n.id == "np" and n not in namespaces):
                raise UnsafeExpressionError(f"Name not allowed: {n.id}")

        elif isinstance(n, ast.Attribute):
            # allow np.exp / np.log / ...
            if not (isinstance(n.value, ast.Name) and n.value.id == "np"):
                raise UnsafeExpressionError("Only np.<func> attributes are allowed")
            if n.attr not in _ALLOWED_NP_ATTRS or n not in functions:
                raise UnsafeExpressionError(f"np.{n.attr} not allowed")

        elif isinstance(n, ast.Call):
            # calls must be np.<allowed>(...)
            if not isinstance(n.func, ast.Attribute) or n.func.attr not in _ALLOWED_NP_ATTRS:
                raise UnsafeExpressionError("Only calls to np.<func>(...) are allowed")
            arity = 3 if n.func.attr == "where" else getattr(np, n.func.attr).nin
            if n.keywords or len(n.args) != arity:
                raise UnsafeExpressionError(f"np.{n.func.attr} needs {arity} positional inputs")

        elif isinstance(n, ast.Constant):
            if type(n.value) not in (int, float):
                raise UnsafeExpressionError("Equation constants must be numeric")

        elif not isinstance(n, (ast.BinOp, ast.UnaryOp, ast.Load, ast.Expression,
                                ast.Add, ast.Sub, ast.Mult, ast.Div, ast.Pow,
                                ast.USub, ast.UAdd, ast.Compare, ast.Gt, ast.GtE,
                                ast.Lt, ast.LtE, ast.Eq, ast.NotEq, ast.BoolOp,
                                ast.And, ast.Or, ast.IfExp)):
            raise UnsafeExpressionError(f"Unsupported equation syntax: {type(n).__name__}")


@lru_cache(maxsize=2048)
def compile_numpy_expr(expr: str) -> Callable[[Any, Any], Any]:
    """
    Compile a numpy expression like:
      "np.exp(-10 + 1.9*np.log(diam) + 1.0*np.log(alt))"
    into a callable f(diam, alt).
    """
    parsed = ast.parse(expr, mode="eval")
    _validate_ast(parsed)

    code = compile(parsed, filename="<ecuacion_numpy>", mode="eval")

    def _f(diam, alt):
        # no builtins, only the locals we provide
        return eval(code, {"__builtins__": {}}, {"np": _NUMPY_FUNCTIONS, "diam": diam, "alt": alt})

    return _f

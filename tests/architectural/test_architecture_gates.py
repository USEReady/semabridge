"""Automated Architectural Guardrails for SemaBridge.

Enforces:
1. 400-line hard ceiling on every source file (.py, .js, .jsx, .ts, .tsx).
2. Strict compiler layer dependency rules (SIR knows zero endpoint plugins;
   plugins never cross-import; governance/API never branch on endpoint names).
3. Zero runtime os.environ mutation inside src/semabridge/.
4. Zero fabricated/mock production result rows.
"""

from __future__ import annotations

import ast
import pathlib
import re

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC_ROOT = REPO_ROOT / "src" / "semabridge"
FE_SRC_ROOT = REPO_ROOT / "frontend" / "src"
MAX_FILE_LINES = 400


def _iter_python_files() -> list[pathlib.Path]:
    return sorted(
        p for p in SRC_ROOT.rglob("*.py") if "_ui" not in p.parts and "__pycache__" not in p.parts
    )


def _iter_frontend_files() -> list[pathlib.Path]:
    if not FE_SRC_ROOT.exists():
        return []
    return sorted(
        p
        for p in FE_SRC_ROOT.rglob("*")
        if p.is_file() and p.suffix in {".js", ".jsx", ".ts", ".tsx", ".css"}
    )


def test_every_module_respects_400_line_ceiling() -> None:
    violations: list[str] = []
    for path in [*_iter_python_files(), *_iter_frontend_files()]:
        line_count = sum(1 for _ in path.open("rb"))
        if line_count > MAX_FILE_LINES:
            rel = path.relative_to(REPO_ROOT)
            violations.append(f"{rel}: {line_count} lines (max {MAX_FILE_LINES})")
    assert not violations, "Modules exceeding 400-line modularity limit:\n" + "\n".join(violations)


def _imported_modules(py_file: pathlib.Path) -> set[str]:
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    imports: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imports.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imports.add(node.module)
    return imports


def test_compiler_layer_boundaries() -> None:
    violations: list[str] = []
    for path in _iter_python_files():
        rel_parts = path.relative_to(SRC_ROOT).parts
        top_pkg = rel_parts[0]
        imports = _imported_modules(path)

        if top_pkg == "sir":
            forbidden = ("semabridge.endpoints", "semabridge.api", "semabridge.store", "semabridge.engine")
            for imp in imports:
                if imp.startswith(forbidden):
                    violations.append(f"{path.relative_to(REPO_ROOT)} imports forbidden {imp}")

        if top_pkg == "endpoints" and len(rel_parts) >= 3:
            family, plugin_name = rel_parts[1], rel_parts[2]
            if family in {"bi", "data"}:
                for imp in imports:
                    if imp.startswith("semabridge.endpoints.bi.") and not imp.startswith(
                        f"semabridge.endpoints.bi.{plugin_name}"
                    ):
                        violations.append(f"{path.relative_to(REPO_ROOT)} cross-imports {imp}")
                    if imp.startswith("semabridge.endpoints.data.") and not imp.startswith(
                        f"semabridge.endpoints.data.{plugin_name}"
                    ) and not imp.startswith("semabridge.endpoints.data.core"):
                        violations.append(f"{path.relative_to(REPO_ROOT)} cross-imports {imp}")

        if top_pkg in {"governance", "api"}:
            for imp in imports:
                if imp.startswith(("semabridge.endpoints.bi.", "semabridge.endpoints.data.snowflake", "semabridge.endpoints.data.databricks")):
                    violations.append(
                        f"{path.relative_to(REPO_ROOT)} must dispatch via SPI registry, not concrete plugin {imp}"
                    )

    assert not violations, "Layer boundary violations:\n" + "\n".join(violations)


def test_zero_runtime_os_environ_mutations() -> None:
    violations: list[str] = []
    for path in _iter_python_files():
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign, ast.Delete)):
                targets = (
                    node.targets
                    if isinstance(node, (ast.Assign, ast.Delete))
                    else [node.target]
                )
                for target in targets:
                    segment = ast.unparse(target)
                    if "environ" in segment:
                        violations.append(f"{path.relative_to(REPO_ROOT)}:{node.lineno} mutates {segment}")
            elif isinstance(node, ast.Call):
                fn = ast.unparse(node.func)
                if fn in {"os.putenv", "os.unsetenv"} or fn.startswith("os.environ."):
                    method = fn.split(".")[-1]
                    if method in {"pop", "clear", "update", "setdefault"}:
                        violations.append(f"{path.relative_to(REPO_ROOT)}:{node.lineno} calls {fn}()")
    assert not violations, "Runtime os.environ mutation is banned:\n" + "\n".join(violations)


def test_zero_fabricated_mock_rows_in_production_code() -> None:
    banned_patterns = [
        re.compile(r"\bis_simulated\s*=\s*True\b"),
        re.compile(r"\brandom\.(randint|uniform|choice|random)\b"),
        re.compile(r"\bMOCK_BI_REPORTS\b"),
    ]
    violations: list[str] = []
    for path in [*_iter_python_files(), *_iter_frontend_files()]:
        text = path.read_text(encoding="utf-8")
        for pat in banned_patterns:
            for match in pat.finditer(text):
                lineno = text[: match.start()].count("\n") + 1
                violations.append(f"{path.relative_to(REPO_ROOT)}:{lineno} matched banned mock pattern '{pat.pattern}'")
    assert not violations, "Fabricated/mock data patterns detected:\n" + "\n".join(violations)


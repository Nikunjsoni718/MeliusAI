"""Conservative, zero-network repository signals for JS/TS audits.

This module deliberately reports uncertain syntax as a coverage gap; it is not
a parser, a security proof, or a substitute for executing the application.
"""
from __future__ import annotations

import json
import posixpath
import re
from typing import Any

CONFIG_NAMES = frozenset({"package.json", "tsconfig.json", "jsconfig.json"})
MAX_CONFIG_BYTES = 32 * 1024
JS_EXTENSIONS = (".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs")
PUBLIC_ROUTE_SEGMENTS = frozenset({"register", "signup", "sign-up", "login", "signin", "sign-in", "logout", "refresh", "forgot-password", "reset-password", "verify-email", "health", "healthz", "ready", "metrics", "oauth", "callback", "webhook"})
SECRET_ASSIGNMENT = re.compile(r"\b(?P<name>[\w$]*(?:secret|api[_-]?key|password|passwd)[\w$]*)['\"]?\s*[:=]\s*(?P<quote>['\"`])(?P<value>[^'\"`\r\n]+)(?P=quote)", re.I)
SECRET_LITERAL_ASSIGNMENT = re.compile(r"\b(?P<name>[\w$]*(?:secret|token|api[_-]?key|password|passwd)[\w$]*)['\"]?\s*\]?\s*[:=]\s*(?P<quote>['\"`])(?P<value>(?:\\.|(?!(?P=quote))[^\\\r\n])*)(?P=quote)", re.I)
KNOWN_SECRET_LITERAL = re.compile(r"(?P<quote>['\"`])(?P<value>(?:sk_live_|sk_test_|ghp_|gho_|github_pat_|glpat-|xox[baprs]-|AIza)[A-Za-z0-9_\-]{12,})(?P=quote)")
CRYPTO_CALL = re.compile(r"\b(?:(?:crypto\.)?(?:createHash|createHmac|scrypt(?:Sync)?|pbkdf2(?:Sync)?)|(?:bcrypt|argon2)\.(?:hash|hashSync))\s*\(", re.I)


def redact_secret_literals(source: str) -> str:
    """Redact secret values, leaving dynamic expressions and other literals intact."""
    def replace(match: re.Match[str]) -> str:
        if "${" in match.group("value"):
            return match.group(0)
        start = match.start("value") - match.start()
        end = match.end("value") - match.start()
        return match.group(0)[:start] + "[redacted]" + match.group(0)[end:]
    return KNOWN_SECRET_LITERAL.sub(replace, SECRET_LITERAL_ASSIGNMENT.sub(replace, source))


def _closing_brace(executable: str, opening: int) -> int:
    depth = 0
    for pos in range(opening, len(executable)):
        if executable[pos] == "{":
            depth += 1
        elif executable[pos] == "}":
            depth -= 1
            if depth == 0:
                return pos
    return -1


def _hashing_functions(executable: str) -> tuple[list[tuple[int, int]], list[tuple[str, int, bool]]]:
    """Collect local function scopes and helpers with an executable crypto call."""
    scopes: list[tuple[int, int]] = []
    helpers: list[tuple[str, int, bool]] = []
    definitions: list[tuple[str, int, int, int]] = []
    definition = re.compile(r"\b(?:function\s+(?P<fn>[\w$]+)\s*\([^)]*\)|(?:const|let|var)\s+(?P<arrow>[\w$]+)\s*=\s*(?:async\s*)?(?:\([^)]*\)|[\w$]+)\s*=>)\s*\{")
    for match in definition.finditer(executable):
        opening = match.end() - 1
        end = _closing_brace(executable, opening)
        if end < 0:
            continue
        scopes.append((opening, end))
        definitions.append((match.group("fn") or match.group("arrow"), match.start(), opening, end))
    for name, start, opening, end in definitions:
        calls = (opening + 1 + call.start() for call in CRYPTO_CALL.finditer(executable[opening + 1:end]))
        direct_hash = any(not any(opening < inner_start < call < inner_end < end for inner_start, inner_end in scopes) for call in calls)
        helpers.append((name, start, direct_hash))
    expression = re.compile(r"\b(?:const|let|var)\s+([\w$]+)\s*=\s*(?:async\s*)?(?:\([^)]*\)|[\w$]+)\s*=>\s*([^;\n{}]+)")
    for match in expression.finditer(executable):
        helpers.append((match.group(1), match.start(), bool(CRYPTO_CALL.search(match.group(2)))))
    return scopes, helpers


def _call_body(code: str, executable: str, opening: int) -> str:
    """Return a balanced call body using the string-masked source for delimiters."""
    depth = 0
    for i in range(opening, len(executable)):
        if executable[i] == "(":
            depth += 1
        elif executable[i] == ")":
            depth -= 1
            if depth == 0:
                return code[opening + 1:i]
    return ""


def _plaintext_token_writes(code: str, executable: str):
    """Find raw credential variables passed to SQL or ORM writes, across lines."""
    token_name = r"(?:\w*(?:session|refresh|reset|auth)[_]*token\w*|\w*api[_]*key\w*|\w*password\w*)"
    generated = set(re.findall(r"\b(?:const|let|var)\s+(\w+)\s*=\s*(?:crypto\.)?(?:randomBytes|randomUUID|uuid)\s*\(", code, re.I))
    scopes, helpers = _hashing_functions(executable)

    def scope_at(offset: int) -> tuple[int, int] | None:
        return min((scope for scope in scopes if scope[0] < offset < scope[1]), key=lambda scope: scope[1] - scope[0], default=None)

    def secure_expression(expression: str, offset: int) -> bool:
        if CRYPTO_CALL.search(expression) or re.search(r"\b(?:encrypt|createCipheriv)\s*\(", expression, re.I):
            return True
        for name in {item[0] for item in helpers}:
            if not re.search(r"(?<![\w$.])" + re.escape(name) + r"\s*\(", expression):
                continue
            visible = [(scope_at(pos), pos, hashed) for helper_name, pos, hashed in helpers
                       if helper_name == name and (scope_at(pos) is None or scope_at(pos)[0] < offset < scope_at(pos)[1])]
            if visible and min(visible, key=lambda item: (item[0][1] - item[0][0]) if item[0] else len(executable) + 1)[2]:
                return True
        return False

    assignments: dict[str, list[tuple[int, str]]] = {}
    for assignment in re.finditer(r"(?<![\w$.])([A-Za-z_$][\w$]*)\s*=(?!=|>)", executable):
        depth = 0
        end = assignment.end()
        while end < len(executable):
            char = executable[end]
            if char in "([":
                depth += 1
            elif char in ")]":
                depth = max(0, depth - 1)
            if depth == 0 and char in ";\n}":
                break
            end += 1
        assignments.setdefault(assignment.group(1), []).append((assignment.start(), executable[assignment.end():end]))

    def securely_assigned(value: str, offset: int) -> bool:
        eligible = [(pos, expression) for pos, expression in assignments.get(value, [])
                    if pos < offset and (scope_at(pos) is None or scope_at(pos) == scope_at(offset))]
        if not eligible:
            return False
        # A local assignment shadows a global one; later assignments win within a scope.
        pos, expression = max(eligible, key=lambda item: (scope_at(item[0]) is not None, item[0]))
        return secure_expression(expression, pos)

    calls = re.finditer(r"\b(?:(?:db|pool)\.(?:query|raw)|execute|[\w.]+\.(?:create|insert|upsert|update))\s*\(", executable, re.I)
    for call in calls:
        body = _call_body(code, executable, call.end() - 1)
        is_sql = bool(re.search(r"\b(?:INSERT\s+INTO|UPDATE)\b", body, re.I))
        if is_sql:
            params = re.search(r",\s*\[([\s\S]*?)\]", body)
            if not params or not re.search(r"token|api[_-]?key|password", body[:params.start()], re.I):
                continue
            values = params.group(1)
            columns_match = re.search(r"\bINSERT\s+INTO\s+[\w.]+\s*\(([^)]*)\)", body, re.I)
            columns = [column.strip() for column in columns_match.group(1).split(",")] if columns_match else []
        elif re.search(r"\.(?:create|insert|upsert|update)\s*\($", call.group(), re.I):
            values = body
        else:
            continue
        for index, part in enumerate(values.split(",")):
            if secure_expression(mask_strings(part), call.start()):
                continue
            # For object properties inspect the value, not the key.
            value = part.split(":", 1)[-1].strip().strip("{} \t\r\n")
            if not re.fullmatch(r"[A-Za-z_$][\w$]*", value):
                continue
            column = columns[index] if is_sql and index < len(columns) else ""
            generated_credential = value in generated and bool(re.search(r"token|api[_-]?key|password", part + " " + column, re.I))
            sensitive_column = bool(re.search(r"token|api[_-]?key|password", column if is_sql else part, re.I))
            if not securely_assigned(value, call.start()) and (generated_credential or sensitive_column or re.fullmatch(token_name, value, re.I)):
                table_match = re.search(r"\b(?:INSERT\s+INTO|UPDATE)\s+([\w.]+)", body, re.I) if is_sql else None
                table = table_match.group(1) if table_match else call.group().rsplit(".", 1)[0].strip()
                credential_type = "password" if re.search(r"password|passwd", value + " " + part + " " + column, re.I) else "token"
                yield call.start(), value, table, credential_type
                break


def is_allowed_config(path: str) -> bool:
    return posixpath.basename(path).lower() in CONFIG_NAMES


def strip_comments(source: str) -> str:
    """Remove JS comments while retaining source offsets and quoted strings."""
    out = list(source)
    state, i = "code", 0
    while i < len(source):
        char = source[i]
        following = source[i + 1] if i + 1 < len(source) else ""
        if state == "code":
            if char in "'\"`":
                state = char
            elif char == "/" and following in {"/", "*"}:
                state = "line" if following == "/" else "block"
                out[i] = out[i + 1] = " "
                i += 1
        elif state == "line":
            if char == "\n":
                state = "code"
            else:
                out[i] = " "
        elif state == "block":
            if char == "*" and following == "/":
                out[i] = out[i + 1] = " "
                state = "code"
                i += 1
            elif char != "\n":
                out[i] = " "
        elif char == "\\":
            i += 1
        elif char == state:
            state = "code"
        i += 1
    return "".join(out)


def mask_strings(source: str) -> str:
    """Blank literals while preserving offsets for executable-token checks."""
    result = list(source)
    state = None
    index = 0
    while index < len(source):
        char = source[index]
        if state is None:
            if char in "'\"`":
                state = char
                result[index] = " "
        else:
            if char == "\\" and index + 1 < len(source):
                result[index] = result[index + 1] = " "
                index += 1
            elif char == state:
                result[index] = " "
                state = None
            elif char != "\n":
                result[index] = " "
        index += 1
    return "".join(result)


def _resolve(source: str, specifier: str, paths: set[str], aliases: list[tuple[str, str]] | None = None) -> str | None:
    bases = []
    if specifier.startswith("."):
        bases.append(posixpath.normpath(posixpath.join(posixpath.dirname(source), specifier)))
    else:
        for pattern, target in aliases or []:
            prefix, marker, suffix = pattern.partition("*")
            if (marker and specifier.startswith(prefix) and specifier.endswith(suffix)) or (not marker and specifier == pattern):
                wildcard = specifier[len(prefix):len(specifier)-len(suffix) if suffix else None]
                bases.append(posixpath.normpath(target.replace("*", wildcard)))
    for base in bases:
        if base.startswith("../") or base == "..":
            continue
        choices = [base, *(base + ext for ext in JS_EXTENSIONS), *(posixpath.join(base, "index" + ext) for ext in JS_EXTENSIONS)]
        resolved = next((candidate for candidate in choices if candidate in paths), None)
        if resolved:
            return resolved
    return None


def analyze_repository(files: dict[str, str], *, coverage_gaps: list[str] | None = None) -> dict[str, Any]:
    gaps = list(coverage_gaps or [])
    paths = {path for path in files if isinstance(path, str) and not path.startswith("/") and ".." not in path.split("/")}
    source_paths = sorted(path for path in paths if path.lower().endswith(JS_EXTENSIONS))
    for path in sorted(paths):
        if path not in source_paths and not is_allowed_config(path) and not path.lower().endswith((".md", ".txt")):
            gaps.append(f"Static analysis unsupported for file: {path}")
    clean = {path: strip_comments(files[path]) for path in source_paths}
    signals: list[dict[str, Any]] = []
    incoming: dict[str, int] = {path: 0 for path in source_paths}
    edges: dict[str, set[str]] = {path: set() for path in source_paths}
    bindings: dict[str, dict[str, str]] = {path: {} for path in source_paths}
    exports: dict[str, set[str]] = {}
    configurations: dict[str, dict[str, Any]] = {}
    aliases: list[tuple[str, str]] = []
    for path in sorted(paths):
        if not is_allowed_config(path):
            continue
        raw = files[path]
        if len(raw.encode("utf-8")) > MAX_CONFIG_BYTES:
            gaps.append(f"Configuration exceeds 32 KB: {path}")
            continue
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                configurations[path] = parsed
                options = parsed.get("compilerOptions") or {}
                if isinstance(options, dict) and isinstance(options.get("paths"), dict):
                    base = posixpath.join(posixpath.dirname(path), str(options.get("baseUrl") or "."))
                    for pattern, targets in options["paths"].items():
                        if isinstance(pattern, str) and isinstance(targets, list):
                            aliases.extend((pattern, posixpath.join(base, target)) for target in targets if isinstance(target, str))
        except (ValueError, TypeError):
            gaps.append(f"Configuration could not be parsed: {path}")

    def add(path: str, rule: str, tier: str, offset: int, text: str, category: str = "security", symbol: str = "", **details: Any) -> None:
        line = clean[path].count("\n", 0, offset) + 1
        signals.append({"stable_id": f"{rule}:{path}:{line}", "rule": rule, "file_path": path, "line": line,
                        "severityTier": tier, "category": category, "text": text, "confidence": "confirmed", "symbol": symbol, **details})

    def candidate(path: str, rule: str, tier: str, offset: int, text: str, symbol: str = "") -> None:
        add(path, rule, tier, offset, text, symbol=symbol)
        signals[-1]["confidence"] = "candidate"
        gaps.append(f"Manual verification required: {rule}: {path}:{signals[-1]['line']}")

    for path, code in clean.items():
        names = set(re.findall(r"\bexport\s+(?:async\s+)?(?:function|class|const|let|var)\s+(\w+)", code))
        names.update(re.findall(r"\b(?:module\.)?exports\.(\w+)\s*=", code))
        for match in re.finditer(r"\bmodule\.exports\s*=\s*\{([^{}]*)\}", code, re.S):
            for entry in match.group(1).split(","):
                name = re.match(r"\s*(\w+)\s*(?::|$)", entry)
                if name:
                    names.add(name.group(1))
        for match in re.finditer(r"\bexport\s*\{([^{}]*)\}", code):
            for entry in match.group(1).split(","):
                name = re.match(r"\s*(\w+)(?:\s+as\s+(\w+))?", entry)
                if name:
                    names.add(name.group(2) or name.group(1))
        exports[path] = names

    for path, code in clean.items():
        executable = mask_strings(code)
        for match in re.finditer(r"\b(?:import\s+(?:[^;\n]*?\s+from\s*)?|require\s*\(\s*)[\"']([^\"']+)[\"']", code):
            specifier = match.group(1)
            target = _resolve(path, specifier, paths, aliases)
            if target in incoming:
                incoming[target] += 1
                edges[path].add(target)
            elif specifier.startswith("."):
                gaps.append(f"Unresolved import: {path}: {specifier}")
        for match in re.finditer(r"\b(?:const|let|var)\s+(\w+)\s*=\s*require\s*\(\s*[\"']([^\"']+)[\"']\s*\)", code):
            alias, specifier = match.group(1), match.group(2)
            target = _resolve(path, specifier, paths, aliases)
            if target in incoming:
                bindings[path][alias] = target
            if target not in exports or not exports[target]:
                continue
            for call in re.finditer(r"\b" + re.escape(alias) + r"\.(\w+)\b", executable):
                if call.group(1) not in exports[target]:
                    add(path, "missing_export", "critical", call.start(), f"Referenced export {call.group(1)} is absent from {target}.", "wiring", call.group(1), target_path=target)
        for match in re.finditer(r"\bimport\s+(?:\*\s+as\s+)?(\w+)\s+from\s*[\"']([^\"']+)[\"']", code):
            target = _resolve(path, match.group(2), paths, aliases)
            if target in incoming:
                bindings[path][match.group(1)] = target
        for match in re.finditer(r"\bimport\s*\{([^{}]+)\}\s*from\s*[\"']([^\"']+)[\"']", code):
            target = _resolve(path, match.group(2), paths, aliases)
            if target not in exports or not exports[target]:
                continue
            for item in match.group(1).split(","):
                name = re.match(r"\s*(\w+)", item)
                if name and name.group(1) not in exports[target]:
                    add(path, "missing_export", "critical", match.start(), f"Imported export {name.group(1)} is absent from {target}.", "wiring", name.group(1), target_path=target)
        for match in re.finditer(r"\b(?:eval\s*\(|new\s+Function\s*\()", executable):
            symbol = "eval" if match.group().startswith("eval") else "Function"
            add(path, "dynamic_execution", "critical", match.start(), f"{symbol} executes dynamically constructed code.", symbol=symbol)
        for match in re.finditer(r"\b(?:exec|execSync)\s*\(\s*`[^`]*\$\{[^}]*(?:req\.|request\.|input)[^}]*\}", code, re.I):
            if executable[match.start()] != " ":
                add(path, "command_injection", "critical", match.start(), "Request input is interpolated into a shell command.")
        for match in re.finditer(r"\b(?:db\.query|db\.raw|sequelize\.query|execute)\s*\(\s*(?:`[^`]*\$\{|['\"][^'\"]*['\"]\s*\+)", code, re.I):
            if executable[match.start()] != " ":
                symbol = match.group().split("(", 1)[0].strip()
                add(path, "interpolated_query", "critical", match.start(), f"{symbol} constructs a raw SQL query using interpolation or concatenation.", symbol=symbol)
        for match in SECRET_ASSIGNMENT.finditer(code):
            value = match.group("value").lower()
            quoted_key = match.start() > 0 and code[match.start() - 1] in "'\"" and code[match.end("name")] == code[match.start() - 1]
            colon = re.search(r":", code[match.end("name"):match.start("value")])
            quoted_key = bool(quoted_key and colon and executable[match.end("name") + colon.start()] == ":")
            if (executable[match.start()] != " " or quoted_key) and "${" not in value and value not in {"example", "placeholder", "replace", "dummy", "test"}:
                name = match.group("name")
                add(path, "hardcoded_secret", "critical", match.start(), f"A static credential literal is assigned to {name}.", symbol=name,
                    actionable_fix=f"Remove the literal assigned to {name}, load it from environment variables or a secret manager, and rotate the exposed credential.")
        for offset, symbol, table, credential_type in _plaintext_token_writes(code, executable):
            target = f" in {table}" if table else " in the database"
            guidance = ("Hash passwords with bcrypt or argon2" if credential_type == "password" else "Hash opaque tokens with crypto.createHash('sha256') or HMAC")
            add(path, "plaintext_token_storage", "critical", offset, f"{symbol} is stored without hashing{target}.", symbol=symbol, table=table, credential_type=credential_type,
                actionable_fix=f"{guidance} before persisting {symbol}{target}; compare the resulting hashes during verification.")
        for match in re.finditer(r"\b(?:price|amount|total|tax|payment)\w*\s*[*\-/+]\s*(?:\w+|\d)", mask_strings(code), re.I):
            if not re.search(r"\b(?:Decimal|BigNumber|dinero|cents|minorUnits)\b", code, re.I):
                gaps.append(f"Review financial precision: {path}:{code.count(chr(10), 0, match.start()) + 1}")
                add(path, "financial_precision", "high", match.start(), "Financial arithmetic may use binary floating-point values.", "correctness")
                signals[-1]["confidence"] = "candidate"
        if re.search(r"\bimport\s*\(|\brequire\s*\(\s*[^\"'\s]", code):
            gaps.append(f"Dynamic module resolution: {path}")
        for match in re.finditer(r"\b(?:router|app)\.(?:post|put|patch|delete)\s*\(\s*([\"'])([^\"']+)\1\s*,([^;\n]*)", code, re.I):
            route, handlers = match.group(2), match.group(3)
            public_route = any(segment.lower() in PUBLIC_ROUTE_SEGMENTS for segment in route.split("/"))
            if not public_route and not re.search(r"auth|protect|session|permission", handlers, re.I) and not re.search(r"\b(?:router|app)\.use\s*\([^\n]*(?:auth|protect|session|permission)", code, re.I):
                candidate(path, "missing_auth", "high", match.start(), f"Write route {route} has no visible authentication middleware; verify upstream protection.", route)
            if re.search(r":(?:id|userId|accountId)\b", route, re.I) and not re.search(r"owner|ownership|user\.id|userId|accountId|authorize", handlers, re.I):
                candidate(path, "possible_idor", "high", match.start(), f"Route {route} requires an ownership check in its handler or service.", route)
        if re.search(r"jwt\.verify\s*\(", code) and re.search(r"session", " ".join(source_paths), re.I) and not re.search(r"session", code, re.I):
            candidate(path, "disconnected_auth", "high", 0, "JWT verification has no visible session linkage; verify revocation and authentication wiring.")

    for path, config in configurations.items():
        if posixpath.basename(path).lower() != "package.json":
            continue
        entry = config.get("main")
        if not isinstance(entry, str) or not entry:
            continue
        target = _resolve(path, "./" + entry.lstrip("./"), paths)
        dependencies = config.get("dependencies") or {}
        if target in clean and isinstance(dependencies, dict) and "express" in dependencies:
            if not re.search(r"\b(?:express\s*\(|createServer\s*\(|\.listen\s*\(|\.use\s*\(|module\.exports|export\s+default)", clean[target]):
                add(target, "broken_entrypoint", "critical", 0, f"Entrypoint {target} does not create or export an Express application.", "boot")
    # A high score needs affirmative evidence, not merely an absence of
    # findings: start from a bootable entrypoint and follow resolved imports.
    entrypoints = set()
    for config_path, config in configurations.items():
        if posixpath.basename(config_path).lower() == "package.json" and isinstance(config.get("main"), str):
            resolved = _resolve(config_path, "./" + config["main"].lstrip("./"), paths)
            if resolved in clean:
                entrypoints.add(resolved)
    declared_entrypoints = entrypoints.copy()
    if not entrypoints:
        entrypoints = {path for path in source_paths if posixpath.basename(path).lower() in {"server.js", "server.ts", "app.js", "app.ts", "index.js", "index.ts"}}
    if any("routes" in path.lower().split("/") for path in source_paths):
        for path in entrypoints:
            code = mask_strings(clean[path])
            if not re.search(r"\b(?:express|fastify|koa|createServer)\s*\(|\b(?:app|server)\.(?:use|listen)\s*\(", code, re.I):
                if not any(s["rule"] == "broken_entrypoint" and s["file_path"] == path for s in signals):
                    add(path, "broken_entrypoint", "critical", 0, f"Entrypoint {path} neither creates an application/server nor mounts routes.", "boot")
    def has_route(path: str) -> bool:
        code = clean[path]
        executable = mask_strings(code)
        match = re.search(r"\b(?:app|router)\.(?:get|post|put|patch|delete)\s*\(\s*([\"'])/[^\"']*\1\s*,", code, re.I)
        return bool(match and executable[match.start()] != " ")

    def imports_route(start: str) -> bool:
        seen = set()
        pending = [start]
        while pending:
            current = pending.pop()
            if current in seen:
                continue
            seen.add(current)
            if has_route(current):
                return True
            pending.extend(edges[current] - seen)
        return False

    roots = set()
    for path in entrypoints:
        code = clean[path]
        executable = mask_strings(code)
        app_initialized = bool(re.search(r"\b(?:const|let|var)\s+app\s*=\s*(?:express|fastify|koa)\s*\(", executable, re.I))
        boots = app_initialized and bool(re.search(r"\bapp\.listen\s*\(|\bcreateServer\s*\(\s*app\s*\)", executable))
        inline_routes = has_route(path)
        linked_routes = any(re.search(r"\.use\s*\(\s*(?:,\s*)?" + re.escape(binding) + r"\b", executable) and imports_route(target) for binding, target in bindings[path].items())
        if boots and (inline_routes or linked_routes):
            roots.add(path)
    reachable = set(roots)
    pending = list(roots)
    while pending:
        for target in edges[pending.pop()] - reachable:
            reachable.add(target)
            pending.append(target)
    wiring_verified = bool(roots) and not any(s["confidence"] == "confirmed" and s["rule"] in {"missing_export", "broken_entrypoint"} for s in signals)
    security_verified = False
    for path in reachable:
        code = clean[path]
        executable = mask_strings(code)
        query_match = re.search(r"\b(?:db\.query|execute)\s*\(\s*([\"'`])[^\n]*?(?:\$\d+|\?)[^\n]*?\1\s*,\s*\[", code, re.I)
        parameterized = bool(query_match and executable[query_match.start()] != " ")
        hashing = bool(re.search(r"\b(?:createHash|createHmac|scrypt|bcrypt|argon2|pbkdf2)\s*\(", executable, re.I))
        guard = bool(re.search(r"\b(?:app|router)\.use\s*\([^\n]*(?:auth|validat|schema|protect)", executable, re.I))
        if parameterized or hashing or guard:
            security_verified = True
            break
    unreferenced = sorted(path for path, count in incoming.items() if not count)
    if any(posixpath.basename(path).lower().startswith("logger.") for path in unreferenced):
        for path, code in clean.items():
            if re.search(r"(?:errorhandler|error_handler)", path, re.I):
                for match in re.finditer(r"\bconsole\.(?:error|log)\s*\(", mask_strings(code)):
                    symbol = match.group().split("(", 1)[0].strip()
                    add(path, "logging_bypassed", "medium", match.start(), f"The error handler uses {symbol} while the custom logger is not imported.", "maintainability", symbol)
    # Package roots and their src/ convention can be launched directly. A
    # nested index.js elsewhere still needs an import, a manifest, or boot evidence.
    package_dirs = {""} | {posixpath.dirname(p) for p in configurations if posixpath.basename(p).lower() == "package.json"}
    root_dirs = package_dirs | {posixpath.join(p, "src") for p in package_dirs}
    conventional_names = {"server.js", "server.ts", "app.js", "app.ts", "index.js", "index.ts", "main.py"}
    conventional = {p for p in paths if posixpath.dirname(p) in root_dirs and posixpath.basename(p).lower() in conventional_names}
    return {"signals": signals, "coverage_gaps": sorted(set(gaps)), "coverage_complete": not gaps,
            "active_entrypoints": sorted(declared_entrypoints | roots | conventional),
            "wiring_verified": wiring_verified, "security_verified": security_verified,
            "imported_files": sorted(path for path, count in incoming.items() if count),
            "unreferenced_files": unreferenced,
            "untrusted_comment_files": sorted(path for path in source_paths if re.search(r"(?i)(ignore\s+(?:all|previous)|good\s+pattern|replaces\s+console\.error)", files[path]) and files[path] != clean[path]),
            "configurations": configurations}

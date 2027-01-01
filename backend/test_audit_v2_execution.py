"""Exercise the actual V2 orchestration without unrelated document dependencies."""
import ast
import asyncio
from pathlib import Path
import unittest
import logging
import json
import os
import re
import subprocess
import time
from types import SimpleNamespace
from typing import Any, Callable, Dict, List
from unittest import mock

import httpx
from backend import audit_engine_v2, audit_static_analyzer, github_diff_service


class V2ExecutionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        tree = ast.parse(Path("backend/main.py").read_text(encoding="utf-8"))
        node = next(item for item in tree.body if isinstance(item, ast.AsyncFunctionDef) and item.name == "run_repository_audit_v2")
        captured = self.prompts = []
        systems = self.systems = []
        response_data = self.response_data = {"executive_summary": "Review completed.", "strengths": [], "findings": [],
                        "security_verified": False,
                        "rubric": {key: 100 for key in ("security", "correctness", "architecture", "readiness")}}

        class Response:
            def model_dump(self):
                return response_data

        async def provider(_schema, _system, prompt, **_kwargs):
            captured.append(prompt)
            systems.append(_system)
            return Response()

        def views(pros, cons, directives, **_kwargs):
            return {"pros": [x["text"] for x in pros], "weaknesses": [x["text"] for x in cons],
                    "recommendations": [x["text"] for x in directives],
                    "finding_impacts": {"pros": pros, "cons": cons, "recommendations": directives},
                    "full_finding_impacts": {"pros": pros, "cons": cons, "recommendations": directives}}

        namespace = {"Dict": Dict, "List": List, "Any": Any, "Callable": Callable, "audit_engine_v2": audit_engine_v2,
                     "audit_static_analyzer": audit_static_analyzer, "LLM_AUDIT_SEMAPHORE": asyncio.Semaphore(1),
                     "RepositoryAuditResponseV2": object, "generate_gemini_structured_audit": provider,
                     "build_audit_report_views": views, "re": re,
                     "logger": logging.getLogger("audit-v2-test")}
        path_filters = [item for item in tree.body if isinstance(item, ast.FunctionDef)
                        and item.name in {"is_non_production_test_path", "finding_references_non_production_test"}]
        exec(compile(ast.Module(body=[*path_filters, node], type_ignores=[]), "backend/main.py", "exec"), namespace)
        self.run_v2 = namespace["run_repository_audit_v2"]

    async def test_full_audit_uses_calibrated_static_findings_and_excludes_json(self):
        result = await self.run_v2({"app.js": "eval(input)", "package.json": '{"sensitive":"json-only-data"}'},
                                   paths=["app.js", "package.json"], coverage_gaps=[])
        self.assertLessEqual(result["folder_score"], 68)
        self.assertNotIn("json-only-data", self.prompts[0])
        self.assertTrue(result["folder_audit"]["engine_version"])
        self.assertIn("/register", self.systems[0])
        self.assertIn("/login", self.systems[0])

    async def test_paraphrased_missing_export_does_not_make_duplicate_card(self):
        self.response_data["findings"] = [{"file_path": "routes.js", "text": "registerUser is not exported by users", "severityTier": "high", "category": "wiring"}]
        files = {"routes.js": "const users = require('./users'); users.registerUser();",
                 "users.js": "exports.lookup = () => {};"}
        result = await self.run_v2(files, paths=list(files), coverage_gaps=[])
        self.assertEqual(len(result["folder_audit"]["finding_impacts"]["cons"]), 1)
        self.assertEqual(result["folder_audit"]["audit_calibration"]["critical_count"], 1)
        self.assertLessEqual(result["folder_score"], 55)

    async def test_target_module_missing_exports_match_route_static_signals(self):
        route = "routes/userRoutes.js"
        target = "controllers/userController.js"
        files = {route: "const user = require('../controllers/userController'); user.registerUser(); user.getUserProfile();",
                 target: "exports.listUsers = () => {};"}
        self.response_data["findings"] = [
            {"file_path": target, "text": f"{symbol} is not exported by userController", "rule": "missing_export",
             "symbol": symbol, "severityTier": "high", "category": "wiring", "actionable_fix": f"Export {symbol}."}
            for symbol in ("registerUser", "getUserProfile")
        ]
        result = await self.run_v2(files, paths=list(files), coverage_gaps=[])
        findings = result["folder_audit"]["finding_impacts"]["cons"]
        self.assertEqual(len(findings), 2)
        self.assertEqual(result["folder_audit"]["audit_calibration"]["critical_count"], 2)
        self.assertEqual(result["folder_score"], 49)

    async def test_cross_file_identity_normalizes_broken_imports(self):
        from backend.audit_score_calibration import canonical_finding_key, calibrate_score
        first = {"file_path": "routes/users.js", "rule": "broken_import", "symbol": "registerUser", "severityTier": "critical", "category": "wiring"}
        second = {"file_path": "controllers/users.js", "rule": "broken_import", "symbol": "REGISTERUSER", "severityTier": "critical", "category": "wiring"}
        self.assertEqual(canonical_finding_key(first), canonical_finding_key(second))
        rubric = {key: 100 for key in ("security", "correctness", "architecture", "readiness")}
        self.assertEqual(calibrate_score(rubric, [first, second], coverage_complete=True, security_verified=True)["critical_count"], 1)

    async def test_llm_token_misclassification_is_repaired(self):
        self.response_data["findings"] = [{"file_path": "auth.js", "text": "Hardcoded credential sessionToken is stored",
            "severityTier": "critical", "category": "security", "rule": "hardcoded_secret", "symbol": "sessionToken",
            "actionable_fix": "Move sessionToken to environment variables or a secret manager."}]
        code = "const sessionToken = crypto.randomBytes(32);\ndb.raw(\n 'INSERT INTO user_sessions (session_token) VALUES (?)',\n [sessionToken]\n);"
        result = await self.run_v2({"auth.js": code}, paths=["auth.js"], coverage_gaps=[])
        impacts = result["folder_audit"]["finding_impacts"]
        self.assertEqual(len(impacts["cons"]), 1)
        title, fix = impacts["cons"][0]["text"], impacts["recommendations"][0]["text"]
        self.assertIn("sessionToken", title)
        self.assertIn("user_sessions", fix)
        self.assertIn("sha256", fix)
        self.assertNotIn("hardcoded", title.lower())
        self.assertNotIn("environment", fix.lower())
        self.response_data["findings"][0].update(text="Hardcoded credential stored in the database", symbol="", actionable_fix="Use environment variables.")
        result = await self.run_v2({"auth.js": code}, paths=["auth.js"], coverage_gaps=[])
        impacts = result["folder_audit"]["finding_impacts"]
        self.assertEqual(len(impacts["cons"]), 1)
        self.assertIn("sessionToken", impacts["cons"][0]["text"])
        self.assertIn("sha256", impacts["recommendations"][0]["text"])

    async def test_prompt_excerpts_are_bounded_redacted_and_diff_only(self):
        secret = "SUPERPRIVATE_LITERAL_84721"
        code = f"const jwtSecret = '{secret}';\nconst sessionToken = crypto.randomBytes(32);\ndb.raw(\n 'INSERT INTO user_sessions (session_token) VALUES (?)',\n [sessionToken]\n);\nconst unchangedPrivate = 'DO_NOT_SEND_UNCHANGED';"
        result = await self.run_v2({"auth.js": code, "data.json": '{"secret":"JSON_CONTENT"}'}, paths=["auth.js", "data.json"], coverage_gaps=[])
        self.assertNotIn(secret, self.prompts[-1])
        self.assertNotIn("JSON_CONTENT", self.prompts[-1])

        self.assertNotIn(secret, str(result))
        with self.assertLogs("audit-v2-telemetry", level="INFO") as records:
            audit_engine_v2.log_repository_audit(logging.getLogger("audit-v2-telemetry"), mode="full",
                internal_score=68, published_score=68, cap_triggered=68, coverage_status="complete", static_signals_count=2, latency_ms=1)
        self.assertNotIn(secret, str(records.output))
        static = audit_static_analyzer.analyze_repository({"auth.js": code, "data.json": '{"secret":"JSON_CONTENT"}'})
        audit_engine_v2.attach_signal_excerpts(static, {"auth.js": code, "data.json": '{}'}, None)
        self.assertTrue(any(signal.get("excerpt") for signal in static["signals"]))
        for signal in static["signals"]:
            self.assertLessEqual(len(signal.get("excerpt", [])), 5)
            self.assertNotIn(secret, str(signal.get("excerpt", [])))
            self.assertNotIn("JSON_CONTENT", str(signal.get("excerpt", [])))
        delta = {"files": [{"filename": "auth.js", "patch": "@@ -2,0 +2,2 @@\n+const sessionToken = crypto.randomBytes(32);\n+db.raw("},
                           {"filename": "data.json", "patch": "+JSON_CONTENT"}]}
        await self.run_v2({"auth.js": code, "data.json": '{}'}, paths=["auth.js", "data.json"], coverage_gaps=[], delta=delta, previous={})
        self.assertIn("3: db.raw(", self.prompts[-1])
        self.assertNotIn("DO_NOT_SEND_UNCHANGED", self.prompts[-1])
        self.assertNotIn(secret, self.prompts[-1])
        self.assertNotIn("JSON_CONTENT", self.prompts[-1])

    async def test_dynamic_token_code_is_not_redacted(self):
        code = """const jwtSecret = process.env.JWT_SECRET;
function hashToken(value) { return crypto.createHash('sha256').update(value).digest('hex'); }
const rawSessionToken = crypto.randomBytes(32).toString('hex');
const tokenHash = hashToken(rawSessionToken);
eval(payload);
db.query('INSERT INTO sessions (session_token) VALUES (?)', [tokenHash]);"""
        static = audit_static_analyzer.analyze_repository({"auth.js": code})
        self.assertNotIn("plaintext_token_storage", {s["rule"] for s in static["signals"]})
        audit_engine_v2.attach_signal_excerpts(static, {"auth.js": code}, None)
        excerpt = "\n".join(line for signal in static["signals"] for line in signal.get("excerpt", []))
        self.assertIn("crypto.randomBytes(32).toString('hex')", excerpt)
        self.assertIn("hashToken(rawSessionToken)", excerpt)
        await self.run_v2({"auth.js": code}, paths=["auth.js"], coverage_gaps=[])
        for text in ("process.env.JWT_SECRET", "crypto.randomBytes(32).toString('hex')", "hashToken(rawSessionToken)"):
            self.assertIn(text, self.prompts[-1])
        sanitized = audit_engine_v2._safe_text("const secret = process.env.JWT_SECRET; const sessionToken = crypto.randomBytes(32).toString('hex'); const tokenHash = hashToken(rawSessionToken); const apiKey = 'sk_live_1234567890ABCDEFGHI';")
        self.assertIn("process.env.JWT_SECRET", sanitized)
        self.assertIn("crypto.randomBytes(32).toString('hex')", sanitized)
        self.assertIn("hashToken(rawSessionToken)", sanitized)
        self.assertNotIn("sk_live_1234567890ABCDEFGHI", sanitized)
        self.assertIn("const mode = 'oauth'", audit_engine_v2._safe_text("const mode = 'oauth';"))
        self.assertNotIn("hardcodedPass123", audit_engine_v2._safe_text("config['password'] = 'hardcodedPass123';"))
        delta = {"files": [{"filename": "auth.js", "patch": "@@ -0,0 +1,6 @@\n" + "\n".join("+" + line for line in code.splitlines())}]}
        await self.run_v2({"auth.js": code}, paths=["auth.js"], coverage_gaps=[], delta=delta, previous={})
        self.assertIn("crypto.randomBytes(32).toString('hex')", self.prompts[-1])
        self.assertIn("hashToken(rawSessionToken)", self.prompts[-1])

    async def test_incremental_does_not_send_unchanged_source_or_json(self):
        await self.run_v2({"unchanged.js": "UNCHANGED_PRIVATE_SOURCE", "changed.js": "let x=1"},
                          paths=["unchanged.js", "changed.js"], coverage_gaps=[],
                          delta={"files": [{"filename": "changed.js", "patch": "+let x=1"},
                                           {"filename": "data.json", "patch": "+JSON_FILE_SECRET"},
                                           {"filename": "package-lock.json", "patch": "+LOCKFILE_SECRET"}]}, previous={})
        self.assertNotIn("UNCHANGED_PRIVATE_SOURCE", self.prompts[0])
        self.assertNotIn("JSON_FILE_SECRET", self.prompts[0])
        self.assertNotIn("LOCKFILE_SECRET", self.prompts[0])
        self.assertIn("+let x=1", self.prompts[0])

    async def test_incremental_preserves_untouched_receipts_and_retires_patched_issue(self):
        handler = "middleware/errorHandler.js"
        routes = "routes/userRoutes.js"
        files = {handler: "exports.handle = err => console.error(err); // UNCHANGED_SOURCE",
                 routes: "router.get('/users', requireAuth, listUsers);",
                 "server.js": "const express = require('express'); const app = express(); app.use(require('./routes/userRoutes')); app.listen(3000);"}
        prior = {"finding_impacts": {
            "cons": [
                {"findingId": "F1", "file_path": r".\middleware\errorHandler.js", "severityTier": "high",
                 "text": "handle bypasses the structured logger.", "rule": "logging_bypassed", "symbol": "handle"},
                {"findingId": "F2", "file": routes, "severityTier": "critical", "text": "Unprotected user list."}],
            "recommendations": [
                {"findingId": "F2", "text": "Protect listUsers with requireAuth."},
                {"findingId": "F1", "text": "Use logger.error in handle."}],
            "pros": [{"file": "server.js", "text": "The server creates one Express application."}]}}
        delta = {"files": [{"filename": "./" + routes, "status": "modified",
                            "patch": "@@ -1 +1 @@\n-router.get('/users', listUsers);\n+" + files[routes]}]}
        # The judge omits both old findings and the verified strength.
        result = await self.run_v2(files, paths=list(files), coverage_gaps=[], delta=delta, previous=prior)
        prompt = self.prompts[-1]
        self.assertIn("file_path=middleware/errorHandler.js", prompt)
        self.assertIn("file_path=routes/userRoutes.js", prompt)
        self.assertIn("Previous recommendation (file_path=middleware/errorHandler.js): Use logger.error in handle.", prompt)
        self.assertIn("Previous strength (file_path=server.js)", prompt)
        self.assertNotIn("UNCHANGED_SOURCE", prompt)
        self.assertIn("only when the patch genuinely resolves", prompt)
        report = result["folder_audit"]
        impacts = report["finding_impacts"]
        self.assertEqual([f["file_path"] for f in impacts["cons"]], [handler])
        self.assertEqual(impacts["cons"][0]["severityTier"], "high")
        self.assertEqual(impacts["cons"][0]["rule"], "logging_bypassed")
        self.assertEqual(impacts["recommendations"][0]["findingId"], impacts["cons"][0]["findingId"])
        self.assertEqual(report["recommendations"], ["Use logger.error in handle."])
        self.assertEqual(impacts["pros"][0]["file_path"], "server.js")
        self.assertLessEqual(result["folder_score"], 82)
        self.assertNotIn("No verified findings", report["executive_summary"])
        self.assertEqual(prior["finding_impacts"]["cons"][0]["findingId"], "F1")

    async def test_positive_static_evidence_unlocks_score_despite_model_flag(self):
        files = {"server.js": "const express = require('express'); const app = express(); const routes = require('./routes'); app.use(routes); app.listen(3000);",
                 "routes.js": "const express = require('express'); const router = express.Router(); const auth = require('./auth'); router.get('/health', auth.guard); module.exports = router;",
                 "auth.js": "const crypto = require('crypto'); const db = require('./db'); exports.guard = function guard(req,res,next) { const sessionToken = crypto.createHash('sha256').update(req.headers.authorization).digest('hex'); db.query('INSERT INTO user_sessions(session_token) VALUES ($1)', [sessionToken]); next(); };",
                 "db.js": "exports.query = function query(sql, values) {};"}
        result = await self.run_v2(files, paths=list(files), coverage_gaps=[])
        self.assertEqual(result["folder_audit"]["coverage_status"], "complete")
        self.assertEqual(result["folder_score"], 98)

    async def test_clean_receipts_fix_score_summary_and_count_drops(self):
        self.response_data.update(executive_summary="Critical failures must be fixed immediately.",
            rubric={key: 10 for key in ("security", "correctness", "architecture", "readiness")},
            findings=[{"file_path": "missing.js", "text": "A critical defect", "severityTier": "critical", "category": "security"},
                      {"file_path": "tests/server.test.js", "text": "A test fixture problem.", "severityTier": "high"}],
            strengths=[{"file_path": "./server.js", "text": "Entry module is present."},
                       {"file_path": "orphan.js", "text": "An unused module."}])
        files = {"server.js": "const app = 1;", "orphan.js": "const orphan = 1;", "tests/server.test.js": "test()"}
        result = await self.run_v2(files, paths=list(files), coverage_gaps=[], full_snapshot=True)
        report = result["folder_audit"]
        self.assertEqual(report["evaluated_score"], 85)
        self.assertNotIn("Critical failures", report["executive_summary"])
        self.assertIn("No verified findings", report["executive_summary"])
        self.assertEqual(report["audit_calibration"]["dropped_findings_count"], 2)
        self.assertEqual(report["finding_impacts"]["pros"][0]["file_path"], "server.js")
        self.assertEqual(report["audit_calibration"]["dropped_strengths_count"], 1)
        self.assertIn("server.js", self.prompts[-1])
        self.assertIn("exact file_path", self.systems[-1])
        with self.assertLogs("audit-drop-counts", level="INFO") as records:
            audit_engine_v2.log_repository_audit(logging.getLogger("audit-drop-counts"), mode="full",
                internal_score=85, published_score=85, cap_triggered=None, coverage_status="complete", static_signals_count=0,
                latency_ms=1, dropped_findings_count=1, dropped_strengths_count=1)
        self.assertIn('"dropped_findings_count":1', records.output[0])
        self.assertIn('"dropped_strengths_count":1', records.output[0])

    def refresh_workflow(self, finalize_rpc=None):
        self.response_data["findings"] = [{"file_path": "missing.js", "text": "Missing receipt", "severityTier": "high", "category": "other"}]
        self.response_data["strengths"] = [{"file_path": "missing.js", "text": "Missing strength receipt"}]
        tree = ast.parse(Path("backend/main.py").read_text(encoding="utf-8"))
        node = next(item for item in tree.body if isinstance(item, ast.AsyncFunctionDef) and item.name == "_run_repository_verification")
        head = "a" * 40
        remote_head = {"sha": head}
        state = {"repository": "owner/repo", "user_id": "owner", "baseline_version": 2, "branch": "main", "last_verified_commit_sha": head,
                 "previous_verified_report": {"score": 80, "engine_version": "repository-audit-v2.2.4", "executive_summary": "STALE_SUMMARY",
                     "finding_impacts": {"pros": ["STALE_PROS"], "cons": ["STALE_CONS"], "recommendations": ["STALE_RECOMMENDATIONS"]}}}
        calls = []
        saves, snapshots = [], []

        class Query:
            def __init__(self, name): self.name = name
            def select(self, *_): return self
            def eq(self, *_): return self
            def maybe_single(self): return self
            def execute(self): return SimpleNamespace(data={"id": "folder"} if self.name == "project_folders" else [])

        class Reader:
            def __init__(self, *_): pass
            async def commit(self, *_): return {"sha": remote_head["sha"]}

        class HTTP:
            async def __aenter__(self): return self
            async def __aexit__(self, *_): pass

        async def get_state(*_): return state
        async def snapshot(*_):
            files = {"app.js": "// " + "a" * 110000 + "\nconst freshSnapshot = 'FRESH_HEAD_CODE';",
                     "later.js": "const later = 'SECOND_HEAD_FILE';", "tests/app.test.js": "const testProof = 'TEST_HEAD_FILE';",
                     "data.json": '{"private":"JSON_ONLY"}'}
            return {"files": files, "paths": list(files), "coverage_gaps": []}
        async def save(*_, **kwargs):
            saves.append(kwargs)
            if kwargs["audit_kind"] == "baseline":
                return {"id": "diff", "files": [{"filename": "app.js", "patch": "+STALE_DIFF"}], "total_insertions": 1, "total_deletions": 0}
            return {"id": "diff-new", "files": [{"filename": "later.js", "patch": "+const later = 'DIFF_ONLY_NEW';"}], "total_insertions": 1, "total_deletions": 0}
        async def calculate(*_, **__): return object()
        async def finalize(_service, _state, _id, report):
            committed = await github_diff_service.finalize_verified_audit(_service, _state, _id, report)
            state["previous_verified_report"] = committed
            state["last_verified_commit_sha"] = remote_head["sha"]
            return committed

        def rpc(name, params):
            self.assertEqual(name, "finalize_verified_audit")
            def execute():
                committed = finalize_rpc(params) if finalize_rpc else params["p_report"]
                return SimpleNamespace(data=committed)
            return SimpleNamespace(execute=execute)

        class HTTPException(Exception):
            def __init__(self, status_code, detail):
                self.status_code, self.detail = status_code, detail
        async def v2(_files, **kwargs):
            calls.append(kwargs)
            self.run_v2.__globals__["is_non_production_test_path"] = lambda path: path.startswith("tests/")
            return await self.run_v2(_files, **kwargs)
        async def async_value(value): return value
        async def run_thread(fn): return fn()
        async def no_op(*_, **__): return []
        async def record_snapshot(*_, **__):
            snapshots.append(True)
            return []
        diffs = SimpleNamespace(get_repository_state=get_state, GitHubReader=Reader, validate_sha=lambda sha: sha,
                                load_analysis_snapshot=snapshot, CumulativeDiff=lambda *x: x, calculate_cumulative_diff=calculate,
                                save_workspace_diff=save, finalize_verified_audit=finalize, mark_diff_failed=no_op,
                                DiffServiceError=github_diff_service.DiffServiceError)
        namespace = {"AuditRequest": object, "Request": object, "audit_engine_v2": audit_engine_v2,
                     "time": time, "asyncio": asyncio, "PROJECT_AUDIT_SEMAPHORE": asyncio.Semaphore(1),
                     "AUDIT_QUEUE_TIMEOUT_SECONDS": 5, "get_request_supabase_client": lambda _: SimpleNamespace(table=Query),
                     "_tracking_service_client": lambda: SimpleNamespace(rpc=rpc), "run_in_audit_thread": run_thread,
                     "_response_rows": lambda response: response.data, "has_structured_finding_impacts": lambda _: True,
                     "github_diffs": diffs, "httpx": SimpleNamespace(AsyncClient=HTTP),
                     "get_request_github_access_token": lambda _: async_value("token"),
                     "is_trackable_github_asset": lambda _: True, "run_repository_audit_v2": v2,
                     "Dict": Dict, "Any": Any, "_tracking_error_response": lambda error: {"code": error.code},
                     "_repository_audit_response": lambda report, **kwargs: {"report": report, **kwargs},
                     "_record_completed_repository_audit_notification": no_op, "persist_folder_audit_snapshots": record_snapshot,
                     "logger": logging.getLogger("audit-v2-test"), "HTTPException": HTTPException}
        project = next(item for item in tree.body if isinstance(item, ast.FunctionDef) and item.name == "build_verified_repository_report")
        exec(compile(ast.Module(body=[project, node], type_ignores=[]), "backend/main.py", "exec"), namespace)
        run = namespace["_run_repository_verification"]
        payload = SimpleNamespace(folder_id="folder", user_id="owner")
        return SimpleNamespace(run=lambda: run(payload, object(), "owner"), remote_head=remote_head, state=state,
                               calls=calls, saves=saves, snapshots=snapshots, namespace=namespace)

    @unittest.skipUnless(os.getenv("PGLITE_MODULE_PATH"), "Set PGLITE_MODULE_PATH to run the disposable PostgreSQL test")
    async def test_refresh_report_commits_through_database_rpc(self):
        def execute(params):
            result = subprocess.run(["node", "backend/test_repository_score_history_migration.mjs", "--refresh-report"],
                                    input=json.dumps(params["p_report"]), text=True, capture_output=True, timeout=120)
            self.assertEqual(result.returncode, 0, result.stderr[-2500:])
            return json.loads(result.stdout)

        flow = self.refresh_workflow(execute)
        with mock.patch.dict(os.environ, AUDIT_ENGINE_V2_ENABLED="true", GEMINI_API_KEY="offline-test",
                             OPENAI_API_KEY="offline-test"):
            from backend import main
            flow.namespace["run_repository_audit_v2"] = main.run_repository_audit_v2
            self.response_data.update(
                strengths=[{"file_path": "app.js", "text": "The entrypoint initializes freshSnapshot."}],
                findings=[{"file_path": "later.js", "text": "The later constant is unused.", "category": "other",
                           "severityTier": "low", "actionable_fix": "Remove the unused later constant."}])
            reply = SimpleNamespace(parsed=None, text=json.dumps(self.response_data))
            generate = mock.AsyncMock(return_value=reply)
            with mock.patch.object(main, "gemini_client", SimpleNamespace(aio=SimpleNamespace(
                    models=SimpleNamespace(generate_content=generate)))):
                refreshed = await flow.run()
                cached = await flow.run()
                generate.assert_awaited_once()
                # Round-trip the stored receipts through the production normalizer on a later commit.
                self.response_data.update(findings=[], strengths=[])
                files = {"app.js": "const freshSnapshot = true;", "later.js": "const later = 1;", "other.js": "const ok = 1;"}
                reply.text = json.dumps(self.response_data)
                result = await main.run_repository_audit_v2(files, paths=list(files), coverage_gaps=[],
                    delta={"files": [{"filename": "other.js", "patch": "+const ok = 1;"}]}, previous=cached["report"])
            saved = main.build_verified_repository_report(result["folder_audit"])["finding_impacts"]
            self.assertEqual([receipt["file_path"] for receipt in saved["pros"]], ["app.js"])
            self.assertEqual([receipt["file_path"] for receipt in saved["cons"]], ["later.js"])
            self.assertEqual(saved["recommendations"][0]["findingId"], saved["cons"][0]["findingId"])
            self.assertEqual(saved["recommendations"][0]["text"], "Remove the unused later constant.")
        self.assertEqual(refreshed["report"]["finding_impacts"]["cons"][0]["file_path"], "later.js")
        self.assertEqual(refreshed["report"]["engine_version"], "repository-audit-v2.2.5")
        self.assertEqual(cached["report"], refreshed["report"])
        self.assertTrue(cached["no_changes"])
        self.assertEqual(generate.await_count, 2)

    async def test_finalization_error_logs_stage_code_and_database_cause(self):
        def reject(_params):
            raise RuntimeError("VERIFY_CONFLICT: baseline version changed")

        flow = self.refresh_workflow(reject)
        with mock.patch.dict(os.environ, AUDIT_ENGINE_V2_ENABLED="true"), self.assertLogs("audit-v2-test", "ERROR") as logs:
            response = await flow.run()
        self.assertEqual(response["code"], "VERIFY_CONFLICT")
        event = json.loads(logs.records[-1].getMessage())
        self.assertEqual((event["audit_mode"], event["failure_stage"], event["error_code"]),
                         ("version_refresh", "finalize_verified_audit", "VERIFY_CONFLICT"))
        self.assertEqual(event["detail"], "Verify conflict.")
        self.assertEqual(event["cause"], "VERIFY_CONFLICT: baseline version changed")
        self.assertEqual(flow.state["previous_verified_report"]["engine_version"], "repository-audit-v2.2.4")
        self.assertIsNone(event["published_score"])

    async def test_lost_finalization_response_replays_same_transaction(self):
        requests = []
        def execute(params):
            requests.append(params)
            if len(requests) == 1:
                raise httpx.ReadTimeout("RPC response was lost")
            return params["p_report"]
        flow = self.refresh_workflow(execute)
        with mock.patch.dict(os.environ, AUDIT_ENGINE_V2_ENABLED="true"):
            result = await flow.run()
        self.assertEqual(result["report"]["engine_version"], "repository-audit-v2.2.5")
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[0], requests[1])
        self.assertEqual(len(self.prompts), 1)

    async def test_http_error_and_cancellation_preserve_exception_and_log_reason(self):
        for cancelled in (False, True):
            flow = self.refresh_workflow()
            error = (asyncio.CancelledError("request disconnected") if cancelled else
                     flow.namespace["HTTPException"](503, {"code": "PROVIDER_BUSY", "detail": "try later"}))
            async def abort(*args, **kwargs):
                kwargs["set_stage"]("parse_gemini_response")
                raise error from RuntimeError("upstream reason")
            flow.namespace["run_repository_audit_v2"] = abort
            with mock.patch.dict(os.environ, AUDIT_ENGINE_V2_ENABLED="true"), self.assertLogs("audit-v2-test", "ERROR") as logs:
                with self.assertRaises(type(error)):
                    await flow.run()
            event = json.loads(logs.records[-1].getMessage())
            self.assertEqual(event["failure_stage"], "parse_gemini_response")
            self.assertEqual(event["error_code"], "AUDIT_CANCELLED" if cancelled else "PROVIDER_BUSY")
            self.assertEqual(event["cause"], "upstream reason")

    async def test_same_head_old_version_runs_once_then_uses_cache(self):
        flow = self.refresh_workflow()
        calls, saves, snapshots = flow.calls, flow.saves, flow.snapshots
        with mock.patch.dict("os.environ", {"AUDIT_ENGINE_V2_ENABLED": "true"}):
            with self.assertLogs("audit-v2-test", level="INFO") as records:
                first = await flow.run()
                second = await flow.run()
                flow.remote_head["sha"] = "b" * 40
                third = await flow.run()
        self.assertEqual(len(calls), 2)
        self.assertEqual([save["audit_kind"] for save in saves], ["baseline", "incremental"])
        self.assertEqual(len(snapshots), 2)
        self.assertIsNone(calls[0]["delta"])
        self.assertIsNone(calls[0]["previous"])
        self.assertTrue(calls[0]["full_snapshot"])
        self.assertIn("FRESH_HEAD_CODE", self.prompts[0])
        self.assertIn("SECOND_HEAD_FILE", self.prompts[0])
        self.assertIn("TEST_HEAD_FILE", self.prompts[0])
        for stale in ("STALE_SUMMARY", "STALE_PROS", "STALE_CONS", "STALE_RECOMMENDATIONS", "STALE_DIFF", "JSON_ONLY", "Previous summary:"):
            self.assertNotIn(stale, self.prompts[0])
        refresh_log = next(line for line in records.output if '"audit_mode":"version_refresh"' in line)
        self.assertIn('"dropped_findings_count":1', refresh_log)
        self.assertIn('"dropped_strengths_count":1', refresh_log)
        self.assertFalse(calls[1]["full_snapshot"])
        self.assertIn("DIFF_ONLY_NEW", self.prompts[1])
        for unchanged in ("FRESH_HEAD_CODE", "SECOND_HEAD_FILE", "TEST_HEAD_FILE", "JSON_ONLY"):
            self.assertNotIn(unchanged, self.prompts[1])
        self.assertFalse(first["no_changes"])
        self.assertTrue(second["no_changes"])
        self.assertFalse(third["no_changes"])


if __name__ == "__main__":
    unittest.main()

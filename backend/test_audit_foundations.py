"""Offline checks for the new audit primitives; no AI or network required."""
import unittest
import logging
from unittest import mock

from backend.audit_score_calibration import calibrate_score
from backend.audit_static_analyzer import analyze_repository
from backend.audit_engine_v2 import build_incremental_prompt, engine_v2_enabled, finalize_report, guard_model_prompt, log_repository_audit


class AuditFoundationTests(unittest.TestCase):
    def test_caps_extra_critical_and_deduplication(self):
        rubric = {key: 100 for key in ("security", "correctness", "architecture", "readiness")}
        findings = [
            {"stable_id": "missing-handler", "severityTier": "critical", "category": "wiring"},
            {"stable_id": "token-storage", "severityTier": "critical", "category": "security"},
            {"stable_id": "token-storage", "severityTier": "critical", "category": "security"},
        ]
        result = calibrate_score(rubric, findings, coverage_complete=True, security_verified=True)
        self.assertEqual(result["score"], 49)
        self.assertEqual(result["critical_count"], 2)

    def test_coverage_and_storage_bounds(self):
        high = {key: 100 for key in ("security", "correctness", "architecture", "readiness")}
        low = {key: 0 for key in high}
        self.assertEqual(calibrate_score(high, [], coverage_complete=False, security_verified=True)["score"], 92)
        self.assertEqual(calibrate_score(high, [], coverage_complete=True, security_verified=True, wiring_verified=True)["score"], 98)
        self.assertEqual(calibrate_score(high, [], coverage_complete=True, security_verified=True, wiring_verified=False)["score"], 92)
        self.assertEqual(calibrate_score(high, [], coverage_complete=True, security_verified=False, wiring_verified=True)["score"], 92)
        self.assertEqual(calibrate_score(low, [], coverage_complete=True, security_verified=True)["score"], 15)

    def test_different_model_ids_do_not_duplicate_the_same_finding(self):
        rubric = {key: 100 for key in ("security", "correctness", "architecture", "readiness")}
        findings = [{"findingId": "one", "file_path": "a.js", "text": "SQL injection", "severityTier": "critical"},
                    {"findingId": "two", "file_path": "a.js", "text": "SQL injection", "severityTier": "critical"}]
        self.assertEqual(calibrate_score(rubric, findings, coverage_complete=True, security_verified=True)["score"], 68)

    def test_missing_export_and_injection(self):
        result = analyze_repository({
            "routes.js": "const user = require('./user'); user.registerUser(); db.query(`SELECT * FROM users WHERE id = ${id}`);",
            "user.js": "exports.lookup = function lookup() {};",
        })
        self.assertEqual({item["rule"] for item in result["signals"]}, {"missing_export", "interpolated_query"})
        self.assertEqual(result["imported_files"], ["user.js"])

    def test_comments_and_string_literals_do_not_execute(self):
        result = analyze_repository({"main.js": "// eval(payload)\nconst label = 'eval(payload)';"})
        self.assertFalse(result["signals"])

    def test_local_typescript_path_aliases(self):
        result = analyze_repository({"tsconfig.json": '{"compilerOptions":{"paths":{"@/*":["src/*"]}}}',
                                     "src/routes.ts": "import { handler } from '@/handler'; handler();",
                                     "src/handler.ts": "export function handler() {}"})
        self.assertIn("src/handler.ts", result["imported_files"])

    def test_json_diffs_are_excluded_from_incremental_prompt(self):
        prompt = build_incremental_prompt({"files": [
            {"filename": "package.json", "patch": '+"private": "json-only-secret"'},
            {"filename": "src/main.ts", "patch": "+console.log('changed'); const data = {\"outer\":{\"key\":\"nested-secret\"}}"},
        ]}, {"executive_summary": "A summary"}, {"signals": []})
        self.assertNotIn("json-only-secret", prompt)
        self.assertIn('const data = {"outer":{"key":"nested-secret"}}', prompt)
        self.assertIn("console.log('changed')", prompt)

    def test_final_guard_strips_json_diff_sections_and_warns(self):
        prompt = ('diff --git a/package-lock.json b/package-lock.json\n'
                  '--- a/package-lock.json\n+++ b/package-lock.json\n+LOCK_SECRET\n'
                  'diff --git a/data.json b/data.json\n--- a/data.json\n+++ b/data.json\n+DATA_SECRET\n'
                  'diff --git a/src/main.js b/src/main.js\n--- a/src/main.js\n+++ b/src/main.js\n+run();\n'
                  '+const payload = {\n+  "value": "MULTILINE_JSON_SECRET"\n+};\n+after();\n'
                  'Previous summary: {"nested":{"secret":"RAW_JSON_SECRET"}}\n')
        with self.assertLogs("prompt-guard-test", level="WARNING") as records:
            filtered = guard_model_prompt(prompt, logging.getLogger("prompt-guard-test"))
        for forbidden in ("LOCK_SECRET", "DATA_SECRET", "RAW_JSON_SECRET"):
            self.assertNotIn(forbidden, filtered)
        self.assertIn('+  "value": "MULTILINE_JSON_SECRET"', filtered)
        self.assertIn("+run();", filtered)
        self.assertIn("+after();", filtered)
        self.assertEqual(len(records.output), 1)

    def test_hashed_tokens_do_not_trigger_plaintext_finding(self):
        for digest in ("crypto.createHash('sha256').update(raw).digest('hex')",
                       "crypto.createHmac('sha256', key).update(raw).digest('hex')"):
            code = f"const sessionToken = {digest}; db.query('INSERT INTO user_sessions(session_token) VALUES ($1)', [sessionToken]);"
            self.assertNotIn("plaintext_token_storage", {s["rule"] for s in analyze_repository({"auth.js": code})["signals"]})

    def test_raw_session_token_is_critical_and_capped(self):
        code = "db.query('INSERT INTO user_sessions(session_token) VALUES ($1)', [sessionToken]);"
        static = analyze_repository({"auth.js": code})
        self.assertIn("plaintext_token_storage", {s["rule"] for s in static["signals"]})
        model = {"findings": [], "strengths": [], "rubric": {key: 100 for key in ("security", "correctness", "architecture", "readiness")}}
        self.assertLessEqual(finalize_report(model, static, {"auth.js"})["calibration"]["score"], 68)

    def test_unknown_finding_paths_are_discarded(self):
        model = {"findings": [{"file_path": "missing.js", "text": "bad"}], "strengths": [],
                 "rubric": {key: 100 for key in ("security", "correctness", "architecture", "readiness")}}
        result = finalize_report(model, {"signals": [], "coverage_complete": False}, {"present.js"})
        self.assertEqual(result["findings"], [])
        self.assertEqual(result["calibration"]["score"], 92)

    def test_unverified_wiring_or_medium_static_finding_caps_score(self):
        model = {"findings": [], "strengths": [], "security_verified": True,
                 "rubric": {key: 100 for key in ("security", "correctness", "architecture", "readiness")}}
        base = {"coverage_complete": True, "security_verified": True, "wiring_verified": False, "signals": []}
        self.assertEqual(finalize_report(model, base, {"app.js"})["calibration"]["score"], 92)
        medium = {"rule": "logging_bypassed", "file_path": "app.js", "text": "Logging is bypassed.",
                  "severityTier": "medium", "confidence": "confirmed"}
        base.update(wiring_verified=True, signals=[medium])
        self.assertEqual(finalize_report(model, base, {"app.js"})["calibration"]["score"], 92)

    def test_feature_flag_and_safe_telemetry(self):
        with mock.patch.dict("os.environ", {"AUDIT_ENGINE_V2_ENABLED": "false"}):
            self.assertFalse(engine_v2_enabled())
        with mock.patch.dict("os.environ", {}, clear=True):
            self.assertFalse(engine_v2_enabled())
        with mock.patch.dict("os.environ", {"AUDIT_ENGINE_V2_ENABLED": "true"}):
            self.assertTrue(engine_v2_enabled())
        with self.assertLogs("audit-foundation", level="INFO") as records:
            log_repository_audit(logging.getLogger("audit-foundation"), mode="cache_hit", internal_score=None,
                                 published_score=88, cap_triggered=None, coverage_status="unknown",
                                 static_signals_count=0, latency_ms=7)
        self.assertIn('"audit_mode":"cache_hit"', records.output[0])


class SnapshotInventoryTests(unittest.IsolatedAsyncioTestCase):
    async def test_json_allowlist_size_limit_and_fatal_blob_error(self):
        from backend.github_diff_service import DiffServiceError, load_analysis_snapshot

        class Reader:
            async def tree(self, _sha):
                return {
                    "package.json": {"type": "blob", "size": 2, "mode": "100644", "body": b"{}"},
                    "package-lock.json": {"type": "blob", "size": 2, "mode": "100644", "body": b"{}"},
                    "big.ts": {"type": "blob", "size": 9999, "mode": "100644", "body": b"ignored"},
                    "app.ts": {"type": "blob", "size": 2, "mode": "100644", "body": b"ok"},
                }

            async def blob(self, entry):
                return entry["body"]

        reader = Reader()
        result = await load_analysis_snapshot(reader, "a" * 40, lambda path: path.endswith(".ts"), max_file_bytes=20)
        self.assertEqual(set(result["files"]), {"app.ts", "package.json"})
        self.assertFalse(result["coverage_complete"])
        with mock.patch.object(reader, "blob", side_effect=DiffServiceError("GITHUB_UNAVAILABLE", "offline")):
            with self.assertRaises(DiffServiceError):
                await load_analysis_snapshot(reader, "a" * 40, lambda path: path.endswith(".ts"))


if __name__ == "__main__":
    unittest.main()

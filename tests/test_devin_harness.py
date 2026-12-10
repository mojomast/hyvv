"""devin task kind: Devin CLI (Cognition) bees that run the free SWE models headless in a Cua sandbox.
Run: python3 -m unittest tests.test_devin_harness -v   (no cua, no Docker, no network, no real devin)

The credential is the file `devin auth login` writes (credentials.toml), named by launcher config
`devin_credentials_file`. It is uploaded into the attempt's sandbox, used for one `devin --print`
run, and deleted when the run ends. It must never reach events, results, logs or the attempt record."""
import asyncio, json, os, shlex, stat, subprocess, sys, tempfile, time, unittest
from pathlib import Path
from unittest import mock
ROOT = Path(__file__).resolve().parents[1]; sys.path.insert(0, str(ROOT))
sys.modules.setdefault("cua", mock.MagicMock())
import launcher, devin_harness as dh  # noqa: E402

SECRET = b'[auth]\napi_key = "cog_TESTONLYnotarealtoken_0123456789abcdef"\n'
POSIX = os.name != "nt"
# The run script executes inside the Linux bee sandbox (GNU coreutils `timeout`, `stat -c`); macOS and
# Windows hosts only run the pure tests.
LINUX = sys.platform.startswith("linux")

FAKE_DEVIN = r'''#!/bin/sh
# fake devin: records what it saw, never prints the credential
cred="$XDG_DATA_HOME/devin/credentials.toml"
seen="$(dirname "$XDG_DATA_HOME")/seen.txt"
{ echo "args=$*"; echo "cwd=$(pwd)";
  if [ -f "$cred" ]; then echo "cred=yes"; echo "mode=$(stat -c %a "$cred")"; else echo "cred=no"; fi
  if [ -t 0 ]; then echo "stdin=tty"; else echo "stdin=notty"; fi
} > "$seen"
export_path=""; prev=""
for a in "$@"; do [ "$prev" = "--export" ] && export_path="$a"; prev="$a"; done
ts="$(date -u +%Y-%m-%dT%H:%M:%S.%NZ)"
[ -n "$export_path" ] && printf '{"steps":[{"source":"user","timestamp":"%s","message":"hi"},{"source":"agent","step_id":2,"timestamp":"%s","message":"cog_ABCDEFshouldberedacted99","metrics":{"prompt_tokens":11,"completion_tokens":3,"cached_tokens":4},"tool_calls":[{"name":"exec"}]}],"final_metrics":{"total_prompt_tokens":11,"total_completion_tokens":3}}' "$ts" "$ts" > "$export_path"
case "${FAKE_DEVIN_MODE:-ok}" in
  ok) echo "edited src/app.py; leaked cog_ABCDEFshouldberedacted99" ; exit 0 ;;
  auth) echo "Error: Login canceled" >&2 ; exit 1 ;;
  boom) echo "kaput" >&2 ; exit 3 ;;
  slow) sleep 30 ; exit 0 ;;
esac
'''


class BriefSchema(unittest.TestCase):
    def test_devin_kind_in_brief_schema(self):
        kinds = json.loads((ROOT / "brief.schema.json").read_text())["properties"]["kind"]["enum"]
        self.assertIn("devin", kinds); self.assertIn("opencode", kinds); self.assertIn("agy-cua", kinds)


class Models(unittest.TestCase):
    def test_default_free_models_and_override(self):
        # ids from `devin models` (3000.17.16) listed as Free; "-lightning" (Ultrafast) variants are paid
        self.assertEqual(dh.DEVIN_MODELS, ("swe-2-1", "swe-2-1-low", "swe-2-1-medium", "swe-2-1-high", "swe-2-1-xhigh", "swe-2-1-max",
                                           "swe-2-medium", "swe-2-high", "swe-2-max",
                                           "swe-2-flash-medium", "swe-2-flash-high", "swe-2-flash-max"))
        self.assertEqual(dh.DEVIN_DEFAULT_MODEL, "swe-2-1")
        self.assertEqual(dh.resolve_devin_model({}, None), "swe-2-1")
        self.assertEqual(dh.resolve_devin_model({}, "swe-2-flash-high"), "swe-2-flash-high")
        for bad in ("claude-opus-5-5-high", "swe-2-1-lightning", "swe-2-1-max-lightning", "swe-2-high-lightning", "swe-2.1", "swe-2-1 --cloud", ""):
            with self.assertRaises(ValueError): dh.resolve_devin_model({}, bad)
        self.assertEqual(dh.devin_models({"devin_models": ["swe-2-1"]}), ("swe-2-1",))
        with self.assertRaises(ValueError): dh.resolve_devin_model({"devin_models": ["swe-2-1"]}, "swe-2-high")
        for bad_cfg in ({"devin_models": []}, {"devin_models": ["a b"]}, {"devin_models": "swe-2-1"}, {"devin_models": [3]},
                        {"devin_models": ["swe-2-1-lightning"]}, {"devin_models": ["claude-opus-5-5-high-fast"]}):
            with self.assertRaises(ValueError): dh.devin_models(bad_cfg)

    def test_timeout_clamped(self):
        self.assertEqual(dh.DEVIN_TIMEOUT_S, (60, 1800, 3600))
        self.assertEqual(dh.devin_timeout({}), 1800)
        self.assertEqual(dh.devin_timeout({"budget": {"timeout_s": 5}}), 60)
        self.assertEqual(dh.devin_timeout({"budget": {"timeout_s": 99999}}), 3600)
        self.assertEqual(dh.devin_timeout({"budget": {"timeout_s": "x"}}), 1800)


class Argv(unittest.TestCase):
    def test_headless_print_argv(self):
        v = dh.devin_argv("swe-2-1", "/r/prompt.md", "/r/export.json")
        self.assertEqual(v, ["devin", "--print", "--prompt-file", "/r/prompt.md", "--model", "swe-2-1",
                             "--permission-mode", "dangerous", "--respect-workspace-trust", "false",
                             "--process-model", "in-process", "--export", "/r/export.json"])
        self.assertEqual(dh.devin_argv("swe-2", "p", "e", binary="/opt/devin")[0], "/opt/devin")
        for flag in ("--cloud", "--sandbox", "--continue", "--resume"): self.assertNotIn(flag, v)
        with self.assertRaises(ValueError): dh.devin_argv("swe-2-1;rm -rf /", "p", "e")


class Credential(unittest.TestCase):
    def test_missing_config_and_file_refused(self):
        with self.assertRaises(ValueError) as c: dh.load_devin_credential({})
        self.assertIn("devin_credentials_file", str(c.exception))
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ValueError): dh.load_devin_credential({"devin_credentials_file": str(Path(d, "nope.toml"))})
            p = Path(d, "empty.toml"); p.write_bytes(b"  \n")
            if POSIX: os.chmod(p, 0o600)
            with self.assertRaises(ValueError): dh.load_devin_credential({"devin_credentials_file": str(p)})

    @unittest.skipUnless(POSIX, "file modes are POSIX-only")
    def test_mode_must_be_owner_only_and_message_has_no_secret(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "credentials.toml"); p.write_bytes(SECRET)
            os.chmod(p, 0o644)
            with self.assertRaises(ValueError) as c: dh.load_devin_credential({"devin_credentials_file": str(p)})
            self.assertIn("600", str(c.exception)); self.assertNotIn("cog_", str(c.exception))
            os.chmod(p, 0o600)
            self.assertEqual(dh.load_devin_credential({"devin_credentials_file": str(p)}), SECRET)


class Redact(unittest.TestCase):
    def test_tokens_and_toml_values_hidden(self):
        s = dh.redact_devin('tok cog_ABCdef123_-x end\napi_key = "sekrit-value"\ntoken="t0ken"')
        self.assertIn("cog_[REDACTED]", s); self.assertNotIn("ABCdef123", s)
        self.assertNotIn("sekrit-value", s); self.assertNotIn("t0ken", s)
        self.assertEqual(dh.redact_devin(None), "")


class Classify(unittest.TestCase):
    def test_exit_mapping(self):
        self.assertEqual(dh.classify_devin_exit(0, "PONG", ""), {"status": "succeeded", "reason": None})
        self.assertIn("no response", dh.classify_devin_exit(0, "  \n", "")["reason"])
        for rc in (124, 137):
            r = dh.classify_devin_exit(rc, "", ""); self.assertEqual(r["status"], "failed"); self.assertIn("timed out", r["reason"])
        for err in ("Error: Login canceled", "Error: Not logged in. Run `devin auth login`", "Error: Failed to exchange code for host x"):
            r = dh.classify_devin_exit(1, "", err); self.assertEqual(r["status"], "failed"); self.assertTrue(r["reason"].startswith("devin_auth_failed"), r)
        r = dh.classify_devin_exit(3, "", "boom cog_SECRETSECRET1234"); self.assertIn("devin exit code 3", r["reason"]); self.assertNotIn("SECRETSECRET", r["reason"])
        self.assertIn("no exit code", dh.classify_devin_exit(None, "", "")["reason"])


class Export(unittest.TestCase):
    def test_parse(self):
        m = dh.parse_devin_export('{"steps":[{},{}],"final_metrics":{"total_prompt_tokens":5}}')
        self.assertEqual((m["parsed"], m["turns"], m["usage"]), (True, 2, {"total_prompt_tokens": 5}))
        m = dh.parse_devin_export("garbage"); self.assertEqual((m["parsed"], m["turns"], m["usage"]), (False, None, None))
        self.assertFalse(dh.parse_devin_export("")["parsed"])

    EXPORT = {"steps": [
        {"step_id": 1, "source": "system", "timestamp": "2026-12-10T01:21:18.173793881+00:00", "message": "SYSTEM PROMPT"},
        {"step_id": 7, "source": "user", "timestamp": "2026-12-10T01:21:18.292228782+00:00", "message": "do it"},
        {"step_id": 9, "source": "agent", "timestamp": "2026-12-10T01:21:18.295489476+00:00", "model_name": "swe-2-1-medium",
         "message": "", "reasoning_content": "cog_REASONINGSECRET0123456789", "metrics": {"prompt_tokens": 13392, "completion_tokens": 117},
         "tool_calls": [{"function_name": "exec", "arguments": {"command": "echo api_key=hunter2hunter2"}}]},
        {"step_id": 10, "source": "agent", "timestamp": "2026-12-10T01:21:20.969340667+00:00",
         "metrics": {"prompt_tokens": 16748, "completion_tokens": 1305, "cached_tokens": 13344}, "tool_calls": [{"function_name": "edit"}]},
        {"step_id": 11, "source": "agent", "timestamp": "2026-12-10T01:21:50.193067888Z",
         "metrics": {"prompt_tokens": 18204, "completion_tokens": 282, "cached_tokens": 16704}, "tool_calls": [],
         "message": "done; token cog_FINALSECRET0123456789"}],
        "final_metrics": {"total_prompt_tokens": 48344, "total_completion_tokens": 1704, "total_cached_tokens": 30048, "total_steps": 11}}

    def test_steps_timing(self):
        import datetime
        end = datetime.datetime(2026, 12, 10, 1, 21, 57, 818000, tzinfo=datetime.timezone.utc).timestamp()
        m = dh.parse_devin_export(json.dumps(self.EXPORT), ended_at=end)
        self.assertEqual(m["turns"], 5); self.assertEqual(m["usage"]["total_completion_tokens"], 1704)
        st = m["steps"]; self.assertEqual(m["steps_dropped"], 0)
        self.assertEqual([x["step"] for x in st], [9, 10, 11])  # agent steps only
        self.assertEqual(st[0], {"step": 9, "ts": "2026-12-10T01:21:18.295489476+00:00", "dur_s": 2.674,
                                 "prompt": 13392, "cached": None, "completion": 117, "tool": True})
        self.assertEqual((st[1]["dur_s"], st[1]["cached"], st[1]["tool"]), (29.224, 13344, True))
        self.assertEqual((st[2]["ts"], st[2]["dur_s"], st[2]["tool"]), ("2026-12-10T01:21:50.193067888Z", 7.625, False))
        blob = json.dumps(m)
        for leak in ("SECRET", "hunter2", "api_key", "SYSTEM PROMPT", "swe-2-1-medium", "echo"):
            self.assertNotIn(leak, blob)

    def test_steps_last_duration_unknown_without_end(self):
        st = dh.parse_devin_export(json.dumps(self.EXPORT))["steps"]
        self.assertEqual(st[1]["dur_s"], 29.224); self.assertIsNone(st[2]["dur_s"])

    def test_steps_are_sanitised(self):
        bad = {"steps": [
            {"source": "agent", "step_id": "x", "timestamp": "cog_NOTATIMESTAMP0123456789", "metrics": {"prompt_tokens": "9", "completion_tokens": True}},
            {"source": "agent", "step_id": 3, "timestamp": 12345, "metrics": "nope", "tool_calls": "nope"},
            {"source": "agent"}, "not-a-step", None,
            {"source": "agent", "step_id": 4, "timestamp": "2026-12-10T01:00:05Z", "metrics": {"completion_tokens": 5}},
            {"source": "agent", "step_id": 5, "timestamp": "2026-12-10T01:00:01Z", "metrics": {"completion_tokens": 5}}]}
        m = dh.parse_devin_export(json.dumps(bad), ended_at="soon")
        st = m["steps"]; self.assertEqual(len(st), 5)
        self.assertEqual(st[0], {"step": None, "ts": None, "dur_s": None, "prompt": None, "cached": None, "completion": None, "tool": False})
        self.assertEqual((st[1]["step"], st[1]["ts"], st[1]["tool"]), (3, None, False))
        self.assertIsNone(st[3]["dur_s"])  # clock went backwards: no negative durations
        self.assertIsNone(st[4]["dur_s"])  # non-numeric ended_at is ignored
        self.assertNotIn("NOTATIMESTAMP", json.dumps(m))
        self.assertEqual(dh.parse_devin_export("garbage")["steps"], [])
        self.assertEqual(dh.parse_devin_export('{"final_metrics":{}}')["steps"], [])

    def test_steps_are_capped(self):
        steps = [{"source": "agent", "step_id": i, "timestamp": "2026-12-10T01:00:00Z", "message": "x" * 5000,
                  "metrics": {"prompt_tokens": 1, "completion_tokens": 1}} for i in range(1000)]
        m = dh.parse_devin_export(json.dumps({"steps": steps}))
        self.assertEqual(len(m["steps"]), dh.DEVIN_STEP_CAP); self.assertEqual(dh.DEVIN_STEP_CAP, 200)
        self.assertEqual(m["steps_dropped"], 800); self.assertEqual(m["steps"][0]["step"], 0)
        self.assertLess(len(json.dumps(m)), 40000)


@unittest.skipUnless(LINUX, "runs the generated sh script with GNU coreutils, as in the Linux sandbox")
class RunScript(unittest.TestCase):
    def _run(self, mode="ok", timeout_s=60):
        d = tempfile.mkdtemp(); wd = Path(d, "work dir"); wd.mkdir(); rd = Path(d, "run"); rd.mkdir(mode=0o700)
        fake = Path(d, "devin"); fake.write_text(FAKE_DEVIN); fake.chmod(0o755)
        (rd / "credentials.toml").write_bytes(SECRET); (rd / "prompt.md").write_text("do it")
        s = dh.devin_run_script(str(wd), "swe-2-1", timeout_s, str(rd), binary=str(fake))
        r = subprocess.run(["sh", "-c", s], env=dict(os.environ, FAKE_DEVIN_MODE=mode), capture_output=True, timeout=120)
        return d, wd, rd, s, r

    def test_script_runs_devin_once_and_removes_credential(self):
        d, wd, rd, s, r = self._run()
        self.assertIn("umask 077", s); self.assertIn("timeout -k 30 60", s)
        self.assertEqual((rd / "exit_code").read_text().strip(), "0")
        self.assertTrue((rd / "done").exists())
        seen = Path(rd, "seen.txt").read_text()
        self.assertIn("cred=yes", seen); self.assertIn("mode=600", seen); self.assertIn("stdin=notty", seen)
        self.assertIn(f"cwd={wd}", seen); self.assertIn("--model swe-2-1", seen); self.assertIn("--print", seen)
        self.assertFalse((rd / "credentials.toml").exists()); self.assertFalse((rd / "data" / "devin" / "credentials.toml").exists())
        self.assertIn("edited src/app.py", (rd / "stdout.log").read_text())
        self.assertTrue((rd / "export.json").exists())
        self.assertNotIn(b"cog_TESTONLY", s.encode())

    def test_nonzero_exit_recorded_and_credential_still_removed(self):
        d, wd, rd, s, r = self._run(mode="boom")
        self.assertEqual((rd / "exit_code").read_text().strip(), "3")
        self.assertFalse((rd / "data" / "devin" / "credentials.toml").exists())

    def test_timeout_kills_run(self):
        t0 = time.time(); d, wd, rd, s, r = self._run(mode="slow", timeout_s=1)
        self.assertLess(time.time() - t0, 25)
        self.assertEqual((rd / "exit_code").read_text().strip(), "124")
        self.assertFalse((rd / "data" / "devin" / "credentials.toml").exists())


class _LocalSd:
    async def upload(self, path, data, mode=None):
        Path(path).parent.mkdir(parents=True, exist_ok=True); Path(path).write_bytes(data)


@unittest.skipUnless(LINUX, "fake sandbox shell runs the Linux run script")
class Runner(unittest.TestCase):
    """DevinRunner against a fake backend whose sandbox shell is the local sh."""
    def _be(self, d, cred=True, image="cua-bee-devin:test"):
        be = mock.MagicMock()
        cp = Path(d, "credentials.toml")
        if cred: cp.write_bytes(SECRET); os.chmod(cp, 0o600)
        fake = Path(d, "devin"); fake.write_text(FAKE_DEVIN); fake.chmod(0o755)
        wd = Path(d, "wd"); wd.mkdir()
        be.cfg = {"data_dir": d, "runtime": "runc", "memory_mb": 4096, "cpus": 2, "devin_image": image,
                  "devin_credentials_file": str(cp), "devin_bin": str(fake), "devin_run_root": str(Path(d, "runs")),
                  "projects": {"web": {"path": d}}}
        sb = mock.MagicMock(); sb.id.return_value = "sbx-devin"
        sbs = mock.MagicMock(); sbs.create = mock.AsyncMock(return_value=sb); sbs.delete = mock.AsyncMock()
        be.client.sandboxes.return_value = sbs; be._sb = {}
        be._seed_project = mock.AsyncMock(return_value=(str(wd), "a" * 40, "b" * 40))
        async def sh(sb_, line, timeout_ms=120000):
            p = await asyncio.create_subprocess_exec("sh", "-c", line, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
            o, e = await p.communicate(); return o.decode(), e.decode(), p.returncode
        be._sh = sh
        be._sd = mock.AsyncMock(return_value=_LocalSd())
        be._sandbox = mock.AsyncMock(return_value=sb)
        runner = dh.DevinRunner(be, lambda a: "devin-" + a["attempt_id"][-10:], lambda b: "PROMPT: " + b.get("objective", ""))
        return be, sbs, runner, wd

    def _go(self, mode="ok", **kw):
        d = tempfile.mkdtemp(); be, sbs, runner, wd = self._be(d, **kw)
        a = {"attempt_id": "att_devin0123456789", "kind": "devin", "model": "swe-2-1",
             "brief": {"objective": "fix it", "project": "web", "budget": {"timeout_s": 120}}}
        async def go():
            with mock.patch.dict(os.environ, {"FAKE_DEVIN_MODE": mode}):
                ids = await runner.start(a); a.update(ids); cur, evs = 0, []
                for _ in range(400):
                    e, cur = await runner.events(a, cur); evs += e
                    if any(x["kind"] in ("turn_ended", "exited") for x in e): break
                    await asyncio.sleep(0.05)
                res = await runner.result(a); env = await runner.environment(a); await runner.cleanup(a)
                return ids, evs, res, env
        ids, evs, res, env = asyncio.run(go())
        return d, be, sbs, a, ids, evs, res, env

    def test_success_lifecycle(self):
        d, be, sbs, a, ids, evs, res, env = self._go()
        opts_kwargs = be.cua.SandboxCreateOptions.call_args.kwargs
        self.assertEqual((opts_kwargs["image"], opts_kwargs["memory_mb"], opts_kwargs["cpus"]), ("cua-bee-devin:test", 4096, 2))
        self.assertEqual(ids["sandbox"], "devin-0123456789"); self.assertEqual(ids["workdir"], str(Path(d, "wd")))
        self.assertEqual((ids["local_base_rev"], ids["seed_commit"]), ("a" * 40, "b" * 40))
        self.assertTrue(ids["run_id"].startswith("devin-"))
        self.assertEqual([e["kind"] for e in evs], ["turn_started", "message", "turn_ended"])
        self.assertEqual([e["seq"] for e in evs], [1, 2, 3])
        self.assertEqual(res["status"], "completed"); self.assertIsNone(res["error"])
        self.assertIn("edited src/app.py", res["text"]); self.assertNotIn("shouldberedacted", res["text"])
        self.assertEqual(res["usage"]["harness"], "devin"); self.assertEqual(res["usage"]["model"], "swe-2-1")
        self.assertEqual(res["usage"]["export"]["turns"], 2)
        self.assertIn("steps", res["transcript"])
        st = res["usage"]["export"]["steps"]
        self.assertEqual(len(st), 1); self.assertEqual(res["usage"]["export"]["steps_dropped"], 0)
        self.assertEqual((st[0]["step"], st[0]["prompt"], st[0]["cached"], st[0]["completion"], st[0]["tool"]), (2, 11, 4, 3, True))
        # last step duration comes from the run's done marker, so it is known and small
        self.assertIsInstance(st[0]["dur_s"], float); self.assertGreaterEqual(st[0]["dur_s"], 0.0); self.assertLess(st[0]["dur_s"], 60.0)
        self.assertNotIn("shouldberedacted", json.dumps(res["usage"]))
        sbs.delete.assert_awaited_with("devin-0123456789")
        blob = json.dumps([ids, evs, res, env, a], default=str)
        self.assertNotIn("cog_TESTONLY", blob); self.assertNotIn("api_key", blob)
        runs = Path(d, "runs")
        self.assertEqual([p for p in runs.rglob("credentials.toml")], [])
        prompt = next(runs.rglob("prompt.md")).read_text(); self.assertIn("PROMPT: fix it", prompt)

    def test_auth_failure_is_named(self):
        d, be, sbs, a, ids, evs, res, env = self._go(mode="auth")
        self.assertEqual(evs[-1]["kind"], "exited"); self.assertEqual(res["status"], "failed")
        self.assertTrue(res["error"].startswith("devin_auth_failed"), res["error"])
        sbs.delete.assert_awaited()

    def test_nonzero_exit_fails(self):
        d, be, sbs, a, ids, evs, res, env = self._go(mode="boom")
        self.assertEqual(res["status"], "failed"); self.assertIn("devin exit code 3", res["error"])

    def test_refuses_before_sandbox_without_credential_or_image(self):
        for kw in ({"cred": False}, {"image": None}):
            d = tempfile.mkdtemp(); be, sbs, runner, wd = self._be(d, **kw)
            a = {"attempt_id": "att_devin00000000ff", "kind": "devin", "model": "swe-2-1", "brief": {"objective": "x", "project": "web"}}
            with self.assertRaises(ValueError): asyncio.run(runner.start(a))
            sbs.create.assert_not_awaited()

    def test_refuses_non_free_model_and_projectless_brief(self):
        d = tempfile.mkdtemp(); be, sbs, runner, wd = self._be(d)
        for a in ({"attempt_id": "att_devin00000000aa", "kind": "devin", "model": "claude-opus-5", "brief": {"objective": "x", "project": "web"}},
                  {"attempt_id": "att_devin00000000bb", "kind": "devin", "model": "swe-2-1", "brief": {"objective": "x"}}):
            with self.assertRaises(ValueError): asyncio.run(runner.start(a))
        sbs.create.assert_not_awaited()


class Wiring(unittest.TestCase):
    def _L(self, d, extra=None):
        cfg = {"bind": "127.0.0.1", "data_dir": d, "projects": {"web": {"path": d}, "remote": {"repo": "https://x/y.git"}}}
        cfg.update(extra or {})
        cp = Path(d, "c.json"); cp.write_text(json.dumps(cfg))
        L = launcher.Launcher(launcher.load_config(cp), launcher.FakeBackend(None)); L.kick = lambda: None; return L

    def test_kind_registered_and_config_defaults(self):
        self.assertIn("devin", launcher.KINDS)
        with tempfile.TemporaryDirectory() as d:
            L = self._L(d)
            for k in ("devin_image", "devin_credentials_file"): self.assertIn(k, L.cfg); self.assertIsNone(L.cfg[k])

    def test_submit_rules(self):
        with tempfile.TemporaryDirectory() as d:
            L = self._L(d)
            a, _ = L.submit("att_devin00000001", {"objective": "x", "project": "web"}, None, "devin")
            self.assertEqual((a["kind"], a["model"]), ("devin", "swe-2-1"))
            self.assertEqual(L.public(a)["kind"], "devin")
            b, _ = L.submit("att_devin00000002", {"objective": "x", "project": "web", "model": "swe-2-flash-medium"}, None, "devin")
            self.assertEqual(b["model"], "swe-2-flash-medium")
            for i, (brief, model) in enumerate((({"objective": "x", "project": "web"}, "deepseek-v4.1-flash"),
                                                ({"objective": "x"}, None), ({"objective": "x", "project": "remote"}, None))):
                with self.assertRaises(ValueError): L.submit(f"att_devin0000001{i}", brief, model, "devin")

    def test_devin_does_not_need_provider_key_and_reaches_backend(self):
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {}, clear=False):
            for k in ("ORBIT_WORKER_GO_KEY", "ORBIT_WORKER_NOUS_KEY", "DEEPSEEK_API_KEY"): os.environ.pop(k, None)
            L = self._L(d)
            seen = {}
            async def start(a, key): seen["key"] = key; raise RuntimeError("stop-here")
            L.backend.start = start
            a, _ = L.submit("att_devin00000009", {"objective": "x", "project": "web"}, None, "devin")
            L._set(a, "starting", "x"); asyncio.run(L._control(a))
            self.assertEqual(seen.get("key"), "")
            self.assertNotIn("provider key not configured", a.get("detail") or "")

    def test_cua_backend_delegates_devin(self):
        be = launcher.CuaBackend.__new__(launcher.CuaBackend)
        be.devin = mock.MagicMock()
        for m in ("start", "events", "result", "interrupt", "cleanup", "environment"): setattr(be.devin, m, mock.AsyncMock(return_value=m))
        a = {"attempt_id": "att_devin000000aa", "kind": "devin"}
        self.assertEqual(asyncio.run(be.start(a, "")), "start")
        self.assertEqual(asyncio.run(be.events(a, 0)), "events")
        self.assertEqual(asyncio.run(be.result(a)), "result")
        self.assertEqual(asyncio.run(be.environment(a)), "environment")
        asyncio.run(be.interrupt(a)); asyncio.run(be.cleanup(a))
        be.devin.interrupt.assert_awaited_with(a); be.devin.cleanup.assert_awaited_with(a)

    def test_landed_event_harness_is_devin(self):
        a = {"attempt_id": "att_devin000000bb", "kind": "devin", "model": "swe-2-1", "state": "succeeded", "brief": {"objective": "x"}}
        with tempfile.TemporaryDirectory() as d:
            e = launcher.build_landed_event(a, {}, str(Path(d, "missing.result.json")))
        self.assertEqual(e["data"]["backend"]["harness"], "devin")

    def test_wheel_ships_devin_harness(self):
        txt = (ROOT / "pyproject.toml").read_text()
        self.assertIn('"devin_harness.py" = "devin_harness.py"', txt)
        self.assertIn('  "devin_harness.py",', txt)


if __name__ == "__main__":
    unittest.main()

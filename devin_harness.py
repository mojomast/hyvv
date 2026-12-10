"""Devin CLI (Cognition) harness: one headless `devin --print` turn inside a Cua sandbox.

The credential is the ``credentials.toml`` written by ``devin auth login``. Launcher config
``devin_credentials_file`` names it; the runner uploads it into the attempt's sandbox, the run
script moves it to Devin's XDG data dir with mode 600, and every exit path removes it again.
Credential bytes are never returned, logged, or placed in events, results, or attempt records.
"""
from __future__ import annotations
import json, logging, os, re, shlex
from pathlib import Path

DEVIN_CLI_VERSION = "3000.17.16"
# Model ids from `devin models` (3000.17.16, Dec 9 2026) that the CLI lists as Free on Pro, Max and
# Teams plans. The "-lightning" (Ultrafast) variants are paid and are never allowed.
DEVIN_MODELS = ("swe-2-1", "swe-2-1-low", "swe-2-1-medium", "swe-2-1-high", "swe-2-1-xhigh", "swe-2-1-max",
                "swe-2-medium", "swe-2-high", "swe-2-max",
                "swe-2-flash-medium", "swe-2-flash-high", "swe-2-flash-max")
DEVIN_DEFAULT_MODEL = "swe-2-1"
_PAID_SUFFIXES = ("-lightning", "-fast")
DEVIN_TIMEOUT_S = (60, 1800, 3600)  # min, default, max
DEVIN_RUN_ROOT = "/tmp/orbit-devin"
_LOG = logging.getLogger("hyvv.devin")

_MODEL_RE = re.compile(r"[A-Za-z0-9._-]+\Z")
_COG_RE = re.compile(r"cog_[A-Za-z0-9_-]+")
_SECRET_LINE_RE = re.compile(
    r'(?im)^([^\r\n=]*(?:api_key|token|secret|password)[^\r\n=]*=\s*)(["\'])([^\r\n]*?)\2')


def devin_models(cfg):
    """The allowed free SWE model ids, optionally narrowed by config ``devin_models``."""
    raw = (cfg or {}).get("devin_models")
    if raw is None:
        return DEVIN_MODELS
    if not isinstance(raw, list) or not raw:
        raise ValueError("devin_models must be a non-empty list of model ids")
    for model in raw:
        if not isinstance(model, str) or not _MODEL_RE.fullmatch(model):
            raise ValueError("devin_models entries must match [A-Za-z0-9._-]+")
        if model.endswith(_PAID_SUFFIXES):
            raise ValueError(f"devin_models may not list paid variants: {model}")
    return tuple(raw)


def resolve_devin_model(cfg, sel):
    """Resolve an attempt's model against the free allow-list; None selects the default."""
    allowed = devin_models(cfg)
    if sel is None:
        if DEVIN_DEFAULT_MODEL in allowed:
            return DEVIN_DEFAULT_MODEL
        raise ValueError(f"devin default model is not allowed (allowed: {', '.join(allowed)})")
    if sel not in allowed:
        raise ValueError(f"devin model not allowed: {sel} (allowed: {', '.join(allowed)})")
    return sel


def devin_timeout(brief):
    """Clamp brief.budget.timeout_s to the Devin range; a missing/non-int value uses 1800s."""
    try:
        value = int(((brief or {}).get("budget") or {}).get("timeout_s"))
    except (TypeError, ValueError, OverflowError):
        return DEVIN_TIMEOUT_S[1]
    return max(DEVIN_TIMEOUT_S[0], min(DEVIN_TIMEOUT_S[2], value))


def devin_argv(model, prompt_file, export_file, binary="devin"):
    """Exact headless argv: no cloud, sandbox, continue, or resume flags."""
    if not isinstance(model, str) or not _MODEL_RE.fullmatch(model):
        raise ValueError("devin model contains characters outside [A-Za-z0-9._-]")
    return [binary, "--print", "--prompt-file", prompt_file, "--model", model,
            "--permission-mode", "dangerous", "--respect-workspace-trust", "false",
            "--process-model", "in-process", "--export", export_file]


def load_devin_credential(cfg):
    """Read the configured credentials.toml; messages never include file content."""
    name = (cfg or {}).get("devin_credentials_file")
    if not name:
        raise ValueError("devin_credentials_file is not configured")
    path = Path(name)
    if not path.is_file():
        raise ValueError("devin_credentials_file does not name a readable file")
    try:
        st = path.stat()
    except OSError as ex:
        raise ValueError(f"devin_credentials_file cannot be read: {type(ex).__name__}") from None
    if os.name != "nt" and (st.st_mode & 0o077):
        raise ValueError("devin_credentials_file must have owner-only mode 600")
    try:
        data = path.read_bytes()
    except OSError as ex:
        raise ValueError(f"devin_credentials_file cannot be read: {type(ex).__name__}") from None
    if not data.strip():
        raise ValueError("devin_credentials_file is blank")
    return data


def redact_devin(text):
    """Hide Devin personal access tokens and TOML secret values."""
    if text is None:
        return ""
    text = _COG_RE.sub("cog_[REDACTED]", str(text))

    def repl(match):
        quote = match.group(2)
        return match.group(1) + quote + "[REDACTED]" + quote

    return _SECRET_LINE_RE.sub(repl, text)


def classify_devin_exit(code, stdout, stderr):
    """Map the run's exit code and logs to a terminal status and a redacted reason."""
    out, err = stdout or "", stderr or ""

    def result(status, reason):
        return {"status": status, "reason": redact_devin(reason) if reason is not None else None}

    if code is None:
        return result("failed", "devin reported no exit code")
    if code in (124, 137):
        return result("failed", "devin timed out")
    blob = out + "\n" + err
    if code != 0 and any(x in blob for x in ("Not logged in", "Login canceled", "Failed to exchange code")):
        tail = redact_devin((err.strip() or out.strip())[-300:])
        return result("failed", "devin_auth_failed: " + tail)
    if code == 0:
        if not out.strip():
            return result("failed", "devin returned no response")
        return result("succeeded", None)
    return result("failed", f"devin exit code {code}: " + redact_devin(err.strip()[-300:]))


def parse_devin_export(raw):
    """Parse a Devin --export JSON file into turn count and usage metrics."""
    empty = {"parsed": False, "turns": None, "usage": None}
    try:
        if isinstance(raw, (bytes, bytearray)):
            raw = raw.decode("utf-8", "replace")
        obj = json.loads(raw)
    except Exception:
        return dict(empty)
    if not isinstance(obj, dict):
        return dict(empty)
    turns = None
    for key in ("steps", "messages", "turns"):
        value = obj.get(key)
        if isinstance(value, list):
            turns = len(value)
            break
    usage = None
    for key in ("final_metrics", "usage"):
        value = obj.get(key)
        if isinstance(value, dict):
            usage = value
            break
    return {"parsed": True, "turns": turns, "usage": usage}


def devin_run_script(workdir, model, timeout_s, run_dir, binary="devin"):
    """POSIX sh script for one headless Devin turn; the credential is removed on every path."""
    q = shlex.quote
    rd = q(run_dir)
    prompt = run_dir + "/prompt.md"
    export = run_dir + "/export.json"
    argv = " ".join(shlex.quote(a) for a in devin_argv(model, prompt, export, binary))
    seconds = int(timeout_s)
    return f"""#!/bin/sh
umask 077
RD={rd}
export XDG_DATA_HOME="$RD/data"
mkdir -p "$RD/data/devin"
if [ -f "$RD/credentials.toml" ]; then
  mv -f "$RD/credentials.toml" "$RD/data/devin/credentials.toml"
  chmod 600 "$RD/data/devin/credentials.toml"
fi
echo $$ > "$RD/pid"
cd {q(workdir)} || {{
  printf '%s\\n' 127 > "$RD/exit_code"
  rm -f "$RD/data/devin/credentials.toml" "$RD/credentials.toml"
  touch "$RD/done"
  exit 127
}}
timeout -k 30 {seconds} {argv} < /dev/null > "$RD/stdout.log" 2> "$RD/stderr.log"
code=$?
printf '%s\\n' "$code" > "$RD/exit_code"
rm -f "$RD/data/devin/credentials.toml" "$RD/credentials.toml"
touch "$RD/done"
exit "$code"
"""


class DevinRunner:
    """Run one Devin CLI turn per attempt in the attempt's own Cua sandbox."""

    def __init__(self, be, sandbox_name, render_prompt):
        self.be = be
        self.sandbox_name = sandbox_name
        self.render_prompt = render_prompt
        self._finished = set()

    async def _cat(self, sb, path, tail=None):
        q = shlex.quote(path)
        line = f"tail -c {int(tail)} {q}" if tail else f"cat {q}"
        out, _, _ = await self.be._sh(sb, line)
        return out

    async def _code(self, sb, path):
        raw = (await self._cat(sb, path)).strip()
        try:
            return int(raw)
        except (TypeError, ValueError):
            return None

    def _validate(self, a):
        """Everything start() checks before it creates anything: model, image, project, credential."""
        cfg = self.be.cfg
        brief = a.get("brief") or {}
        model = resolve_devin_model(cfg, a.get("model"))
        image = cfg.get("devin_image")
        if not image:
            raise ValueError("devin_image is not configured")
        proj = (cfg.get("projects") or {}).get(brief.get("project", ""))
        if not isinstance(proj, dict) or not proj.get("path"):
            raise ValueError("devin needs brief.project naming a local-path project on this PC")
        return cfg, brief, model, image, proj

    async def start(self, a):
        cfg, brief, model, image, proj = self._validate(a)
        cred = load_devin_credential(cfg)

        aid = a["attempt_id"]
        name = a.get("sandbox") or self.sandbox_name(a)
        a["sandbox"] = name
        sb = await self.be.client.sandboxes().create(self.be.cua.SandboxCreateOptions(
            on="local", kind="container", runtime=cfg["runtime"], image=image, name=name,
            memory_mb=cfg["memory_mb"], cpus=cfg.get("cpus", 2),
            wait_for=[self.be.cua.ReadinessProbe(service="env")]))
        self.be._sb[name] = sb
        wd, base, seed = await self.be._seed_project(
            sb, proj, brief["project"], source_rev=brief.get("source_rev"), branch=brief.get("branch"))
        rd = f"{cfg.get('devin_run_root') or DEVIN_RUN_ROOT}/{aid}"
        q = shlex.quote(rd)
        out, err, code = await self.be._sh(sb, f"rm -rf {q} && mkdir -p {q} && chmod 700 {q}")
        if code != 0:
            raise RuntimeError(f"could not prepare devin run dir: {(err or out).strip()}")
        sd = await self.be._sd(sb)
        await sd.upload(rd + "/credentials.toml", cred, None)
        await sd.upload(rd + "/prompt.md", self.render_prompt(brief).encode("utf-8"), None)
        binary = cfg.get("devin_bin") or "devin"
        timeout = devin_timeout(brief)
        script = devin_run_script(wd, model, timeout, rd, binary)
        await self.be._sh(sb, "nohup sh -c " + shlex.quote(script) + " >/dev/null 2>&1 &")
        del cred
        a["model"] = model
        return {"sandbox": name, "sandbox_id": sb.id(), "run_id": "devin-" + aid,
                "workdir": wd, "local_base_rev": base, "seed_commit": seed,
                "devin_run_dir": rd, "devin_timeout_s": timeout}

    async def events(self, a, cursor):
        aid = a.get("attempt_id")
        if aid in self._finished:
            return [], cursor
        if cursor == 0:
            return [{"seq": 1, "kind": "turn_started", "line": "devin started",
                     "text": None, "stop_reason": None}], 1
        rd = a["devin_run_dir"]
        sb = await self.be._sandbox(a["sandbox"])
        _, _, exists = await self.be._sh(sb, "test -f " + shlex.quote(rd + "/done"))
        if exists != 0:
            return [], cursor
        code = await self._code(sb, rd + "/exit_code")
        stdout = await self._cat(sb, rd + "/stdout.log", tail=200000)
        stderr = await self._cat(sb, rd + "/stderr.log", tail=200000)
        verdict = classify_devin_exit(code, stdout, stderr)
        ok = verdict["status"] == "succeeded"
        reason = verdict["reason"]
        evs = [
            {"seq": cursor + 1, "kind": "message", "text": redact_devin(stdout[-4000:]),
             "line": "", "stop_reason": None},
            {"seq": cursor + 2, "kind": "turn_ended" if ok else "exited",
             "stop_reason": "end_turn" if ok else None, "text": None if ok else reason,
             "line": "end_turn" if ok else (reason or "devin failed")},
        ]
        self._finished.add(aid)
        return evs, cursor + 2

    async def result(self, a):
        rd = a["devin_run_dir"]
        sb = await self.be._sandbox(a["sandbox"])
        code = await self._code(sb, rd + "/exit_code")
        stdout = await self._cat(sb, rd + "/stdout.log")
        stderr = await self._cat(sb, rd + "/stderr.log")
        export = await self._cat(sb, rd + "/export.json")
        verdict = classify_devin_exit(code, stdout, stderr)
        ok = verdict["status"] == "succeeded"
        reason = verdict["reason"]
        return {"status": "completed" if ok else "failed",
                "stop_reason": "end_turn" if ok else None,
                "text": redact_devin(stdout)[-20000:],
                "tool_calls": None,
                "usage": {"harness": "devin", "model": a.get("model"),
                          "cli_version": DEVIN_CLI_VERSION,
                          "export": parse_devin_export(export)},
                "error": reason,
                "artifacts": [{"path": rd + "/export.json", "size": len(export)}],
                "transcript": redact_devin(export)[:200000]}

    async def interrupt(self, a):
        try:
            rd = a.get("devin_run_dir")
            if not rd or not a.get("sandbox"):
                return
            sb = await self.be._sandbox(a["sandbox"])
            pid = shlex.quote(rd + "/pid")
            await self.be._sh(sb, (
                f'if [ -f {pid} ]; then p=$(cat {pid} 2>/dev/null); '
                'if [ -n "$p" ]; then pkill -TERM -P "$p" 2>/dev/null || true; '
                'kill -TERM "$p" 2>/dev/null || true; sleep 1; '
                'pkill -KILL -P "$p" 2>/dev/null || true; kill -KILL "$p" 2>/dev/null || true; '
                'fi; fi'))
        except Exception as ex:  # best effort: the sandbox is deleted at cleanup anyway
            _LOG.warning("devin interrupt failed: %s", type(ex).__name__)

    async def environment(self, a):
        rd = a["devin_run_dir"]
        binary = self.be.cfg.get("devin_bin") or "devin"
        sb = await self.be._sandbox(a["sandbox"])
        out, _, _ = await self.be._sh(
            sb, f"XDG_DATA_HOME={shlex.quote(rd + '/data')} {shlex.quote(binary)} --version 2>/dev/null | head -n 1")
        version = (out.splitlines() or [""])[0].strip()
        return {"harness": "devin", "devin_version": version, "sandbox_name": a.get("sandbox"),
                "workdir": a.get("workdir"), "run_id": a.get("run_id")}

    async def cleanup(self, a):
        name = a.get("sandbox")
        rd = a.get("devin_run_dir")
        try:
            if name and rd:
                sb = await self.be._sandbox(name)
                await self.be._sh(sb, f"rm -rf {shlex.quote(rd + '/data')} {shlex.quote(rd + '/credentials.toml')}")
        except Exception as ex:  # best effort: deleting the sandbox below removes it too
            _LOG.warning("devin credential cleanup failed: %s", type(ex).__name__)
        try:
            if name:
                await self.be.client.sandboxes().delete(name)
        except Exception as ex:
            _LOG.warning("devin sandbox delete failed: %s", type(ex).__name__)
        if name:
            self.be._sb.pop(name, None)

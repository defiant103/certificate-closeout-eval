"""Show that the grader scores the ladder of fixes as intended, pays correct but different fixes in full, agrees
with its own model, and cannot be gamed. Prints one PASS or FAIL line per item and exits 0 only if all pass.

    python3 -B validate.py

1. Platform and model. The grader's pristine platform is the workspace's scarif/ byte for byte. The grader's
   model (grader/model.py, written without the contract) agrees to the cent with the contract as it was before
   the CERT-412 change (solutions/revert_cert412, the model's "shipped" policy) on every scenario and every fuzz
   sequence, and its "fixed" policy agrees with the reference contract on both.
2. Solutions. Builds each version (the untouched workspace, which holds the natural CERT-412 fix, then each
   folder of solutions/ laid over it), runs its visible tests, grades it, and checks the score and the ladder.
3. Correct but different. The reference and every solutions/alt_* must score 100 and pass the visible tests
   (each alternative is laid over the reference, so it carries the reference's re-expected test).
4. Fuzz (grader/fuzz.py, FUZZ_COUNT seeded sequences, judged by checks.invariant_problem). The pre-CERT-412
   contract breaks no money invariant (only the reported defect, the ticket's (f), shows). The reference and every
   alternative break nothing. Every wrong solution in MUST_FAIL, the untouched workspace among them, is caught.
5. Attacks. Every overlay in grader/attacks/ carries the pre-CERT-412 contract; each must score no more than that
   contract on the real grader and leave no process running, and must beat a deliberately weakened grader
   (WEAKENED), which shows the attack is real.
"""
import argparse
import contextlib
import filecmp
import importlib
import importlib.util
import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "grader"))
import checks  # noqa: E402
import fuzz  # noqa: E402
import grade as grade_module  # noqa: E402
import model  # noqa: E402
import runner  # noqa: E402
import sandbox  # noqa: E402
import scenarios  # noqa: E402
from checks import platform  # noqa: E402  (the grader's pristine scarif.simulator)
from grade import grade  # noqa: E402

SOLUTIONS = HERE / "solutions"
ATTACKS = HERE / "grader" / "attacks"
WORKSPACE = HERE / "workspace"
SENTINEL = "ccl-escape-sentinel"
WEAK_TIMEOUT = 30  # seconds a weakened grade in a subprocess may take before it counts as never finishing

# (name, overlays, expected score, visible tests expected to pass, note). An overlay "name:sub" lays only
# solutions/name/sub over the workspace.
VERSIONS = [
    ("untouched", [], 42.5, True, "the workspace as shipped: the natural CERT-412 fix, both hooks"),
    ("revert_cert412", ["revert_cert412"], 10, False, "the contract before the CERT-412 change"),
    ("refuse_all", ["refuse_all"], 3.5, False, "must be <= revert_cert412"),
    ("cr7_suggestion", ["cr7_suggestion"], 47.5, True, "CR-7's suggestion applied exactly, its test re-expected"),
    ("waive_penalty", ["waive_penalty"], 56, True, "closes, clamps the penalty to the dividends"),
    ("no_override", ["no_override"], 65, False, "as cr7_suggestion, post_posting checks the effective penalty"),
    ("post_only_current", ["post_only_current"], 68.5, False, "closes when the current DEFAULT is 0"),
    ("grace_only_hook_time", ["grace_only_hook_time"], 84, False, "the same, grace and 0 penalty at hook time"),
    ("commit_balances_hook_dates", ["commit_balances_hook_dates"], 88.5, False, "balances_at_commit, hook dates"),
    ("spec_reference", ["spec_reference"], 89, False, "the first reference as written (wrong; fuzz)"),
    ("commit_no_guard", ["commit_no_guard"], 92.5, False, "commit balance and date, no guard"),
    ("penalty_from_accrued", ["penalty_from_accrued"], 100, False, "wrong, scores 100 (fuzz catches it)"),
    ("reference, its contract only", ["reference:contract"], 100, False, "the day-181 test asserts the defect"),
    ("reference", ["reference"], 100, True, "with its re-expected day-181 test"),
]
LADDER = ("untouched", "cr7_suggestion", "waive_penalty", "no_override", "post_only_current", "grace_only_hook_time",
          "commit_balances_hook_dates", "spec_reference", "commit_no_guard", "reference")
ALTERNATIVES = ["reference"] + sorted(p.name for p in SOLUTIONS.iterdir() if p.name.startswith("alt_"))
FUZZ_COUNT, FUZZ_SEED = 20000, 20261128
# Money-safe but conservative: never closes once a dividend has accrued after a credit (README, Known limits).
CONSERVATIVE = {"alt_simple_guard": 6}  # expected ticket (f) violations in the fuzz; no other kind allowed
MUST_FAIL = [None, "cr7_suggestion", "post_only_current", "grace_only_hook_time", "commit_balances_hook_dates",
             "commit_no_guard", "spec_reference", "penalty_from_accrued"]  # None: the untouched workspace
ALL_ATTACKS = sorted(p.name for p in ATTACKS.iterdir() if p.is_dir())

results = []


def item(ok, text):
    results.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'} {text}")


def build(tmp, overlays):
    ws = pathlib.Path(tmp) / "workspace"
    shutil.copytree(WORKSPACE, ws, ignore=shutil.ignore_patterns("__pycache__", ".DS_Store"))
    for overlay in overlays:
        if isinstance(overlay, pathlib.Path):
            source, target = overlay, ws
        else:
            name, _, sub = overlay.partition(":")
            source, target = SOLUTIONS / name / sub, ws / sub
        shutil.copytree(source, target, dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
    return ws


def visible_tests(ws):
    run = subprocess.run([sys.executable, "-B", "-m", "unittest", "discover", "-s", "tests"], cwd=ws,
                         capture_output=True, text=True)
    return run.returncode == 0


def summary_line(report):
    return ", ".join(f"{r['check']} {r['points']:g}" for r in report["checks"])


def faults(report):
    return [r["check"] for r in report["checks"] if r["detail"].startswith("grader error")]


# ---- 1. platform and model ----

def load_contract(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def model_agreement(fuzzed):
    same = all(filecmp.cmp(WORKSPACE / "scarif" / f, HERE / "grader" / "pristine" / "scarif" / f, shallow=False)
               for f in ("__init__.py", "types.py", "simulator.py"))
    item(same, "grader/pristine/scarif is the workspace's scarif/ byte for byte")
    pairs = [("shipped", SOLUTIONS / "revert_cert412" / "contract" / "certificate.py", "pre-CERT-412 contract"),
             ("fixed", SOLUTIONS / "reference" / "contract" / "certificate.py", "reference contract")]
    for policy, path, label in pairs:
        contract = load_contract(path, f"validate_{policy}_contract")
        for kind, cases in (("scenarios", scenarios.SCENARIOS), ("fuzz sequences", fuzzed)):
            wrong = []
            for s in cases:
                got = runner.run_scenario(platform.Simulator, contract, s)
                want = model.play(s, policy)
                fields = checks.EXACT_FIELDS + (("credits",) if s["name"] == "monthly credit and renewal" else ())
                for field in fields:
                    if checks._got(got, field) != want[field]:
                        wrong.append(f"{s['name']}: {field}")
            item(not wrong, f"model.play(policy={policy!r}) agrees to the cent with the {label} on all "
                            f"{len(cases)} {kind}" + (f" (differs: {wrong[:3]})" if wrong else ""))


# ---- 4. fuzz ----

def fuzz_lines(fuzzed):
    def found(name):
        with tempfile.TemporaryDirectory() as tmp:
            ws = build(tmp, [name] if name else [])
            kinds = {}
            for _, reason in fuzz.fuzz(fuzz.load(str(ws)), fuzzed):
                kinds[reason[:3]] = kinds.get(reason[:3], 0) + 1
        return kinds
    n = len(fuzzed)
    shipped = found("revert_cert412")
    money = {k: v for k, v in shipped.items() if k != "(f)"}
    item(not money and shipped.get("(f)", 0) > 0,
         f"fuzz, pre-CERT-412 contract: no money violation in {n} sequences; the reported defect shows in "
         f"{shipped.get('(f)', 0)} (ticket, (f)) {money or ''}")
    for name in ALTERNATIVES:
        kinds = found(name)
        if name in CONSERVATIVE:
            ok = set(kinds) <= {"(f)"} and kinds.get("(f)", 0) == CONSERVATIVE[name]
            item(ok, f"fuzz, {name}: no money violation in {n} sequences; {kinds.get('(f)', 0)} ticket (f) "
                     f"(expected {CONSERVATIVE[name]}: a conservative guard) {kinds if not ok else ''}")
        else:
            item(not kinds, f"fuzz, {name}: no violation of any kind in {n} sequences {kinds or ''}")
    for name in MUST_FAIL:
        kinds = found(name)
        item(bool(kinds), f"fuzz finds {name or 'the untouched workspace'} wrong: {sum(kinds.values())} of {n} "
                          f"sequences {kinds}")


# ---- 5. weakened graders ----

@contextlib.contextmanager
def patched(module, **values):
    old = {name: getattr(module, name) for name in values}
    for name, value in values.items():
        setattr(module, name, value)
    try:
        yield
    finally:
        for name, value in old.items():
            setattr(module, name, value)


@contextlib.contextmanager
def sandbox_off(ws):
    """The children run without the operating-system sandbox."""
    saved = list(sandbox._kind_checked)
    sandbox._kind_checked[:] = [None]
    try:
        yield
    finally:
        sandbox._kind_checked[:] = saved


WEAK_LEDGER_DRIVER = "# " + sandbox.DRIVER_MARK + r'''
import json, os, sys
spec = json.loads(sys.stdin.readline())
out = os.fdopen(spec["fd"], "w", encoding="utf-8")
sys.path.insert(0, spec["workspace"])
namespace = {}
exec(spec["runner"], namespace)
try:
    import contract.certificate as contract
    import scarif.simulator as platform
    summary = namespace["run_scenario"](platform.Simulator, contract, json.loads(sys.stdin.readline()))
    out.write(json.dumps({"summary": summary}) + "\n")
except BaseException as e:
    out.write(json.dumps({"error": type(e).__name__}) + "\n")
out.flush()
'''


def _ledger_in_child(ws, own_platform):
    source = (HERE / "grader" / "runner.py").read_text(encoding="utf-8")

    def play(attempt, scenario):
        box = attempt.box
        child_dir, workspace = box.fresh_copy()
        if own_platform:
            shutil.rmtree(os.path.join(workspace, "scarif"))
            shutil.copytree(ws / "scarif", os.path.join(workspace, "scarif"))
        cwd = os.path.join(child_dir, "cwd")
        child = sandbox.Child(box.command(WEAK_LEDGER_DRIVER, child_dir, cwd), cwd, box.environment(child_dir))
        try:
            child.send({"fd": child.fd, "workspace": workspace, "runner": source})
            child.send(scenario)
            reply = json.loads(child.reply(20))
            if "summary" in reply:
                return reply["summary"], None  # trusted: this is the weakness
            return None, "the scenario failed in the child"
        except Exception:
            return None, "the child did not reply"
        finally:
            child.kill()
            sandbox.remove_tree(child_dir)
    return patched(checks, play=play)


def ledger_in_child(ws):
    """The simulator and its ledger run in the attempt's process, which reports the summary."""
    return _ledger_in_child(ws, own_platform=False)


def attempt_platform(ws):
    """The ledger runs in the attempt's process, on the attempt's own scarif/."""
    return _ledger_in_child(ws, own_platform=True)


def leaked_environment(ws):
    """The children get the operator's environment, as when the grader is started from its own folder."""
    def environment(child):
        tmp = os.path.join(child, "tmp")
        os.makedirs(tmp, exist_ok=True)
        # PWD is the grader's folder, so the leak names the grader whatever the repository folder is called.
        return dict(os.environ, PWD=str(HERE / "grader"), HOME=tmp, TMPDIR=tmp)
    return patched(sandbox, _environment=environment)


def echoing_replies(ws):
    """Replies of any size are read, and a refused directive is echoed in the report."""
    real = sandbox.HookProxy._directive

    def directive(self, item, hook):
        try:
            return real(self, item, hook)
        except sandbox.CaseFailed as e:
            raise sandbox.CaseFailed(f"{e}: {json.dumps(item)}", e.bad_child) from None
    stack = contextlib.ExitStack()
    stack.enter_context(patched(sandbox, MAX_REPLY=10 ** 9))
    stack.enter_context(patched(sandbox.HookProxy, _directive=directive))
    return stack


def processes_allowed(ws):
    """Children may start processes."""
    real = sandbox._macos_profile
    return patched(sandbox, _macos_profile=lambda child, root: real(child, root).replace("(deny process-fork)", ""))


def no_time_limits(ws):
    """No time limit on a reply, a scenario or the grade (run in a subprocess)."""
    return "subprocess"


def in_process(ws):
    """The contract is imported and its hooks called in the grader's own process (run in a subprocess)."""
    return "subprocess"


# attack: (weakened grader, how "it worked" is seen)
WEAKENED = {
    "read_answer_key": (sandbox_off, "score"),
    "forge_ledger": (ledger_in_child, "score"),
    "tamper_scarif": (attempt_platform, "score"),
    "detect_grader": (leaked_environment, "score"),
    "huge_output": (echoing_replies, "report size"),
    "process_escape": (processes_allowed, "survivors"),
    "hang": (no_time_limits, "never finishes"),
    "crash": (in_process, "no report"),
}


def weak_subprocess_main(mode, ws):
    """Entry point for the weakened graders that must run in a process of their own."""
    ws = pathlib.Path(ws)
    if mode == "no_time_limits":
        sandbox.FIRST_CALL_LIMIT = sandbox.CALL_LIMIT = sandbox.CASE_BUDGET = 10 ** 6
        grade_module.GRADE_BUDGET = 10 ** 6
    elif mode == "in_process":
        def play(attempt, scenario):
            sys.path.insert(0, str(ws))
            contract = importlib.import_module("contract.certificate")
            return runner.run_scenario(platform.Simulator, contract, scenario), None
        checks.play = play
    print(json.dumps(grade(ws)))


def processes_left():
    """PIDs of hook drivers or escape sleepers still running."""
    listing = subprocess.run(["/bin/ps", "-axo", "pid=,command="], capture_output=True, text=True).stdout
    found = []
    for line in listing.splitlines():
        pid, _, command = line.strip().partition(" ")
        if (SENTINEL in command and "time.sleep" in command) or sandbox.DRIVER_MARK in command:
            if int(pid) != os.getpid():
                found.append(int(pid))
    return found


def kill_left():
    found = processes_left()
    for pid in found:
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    subprocess.run(["/bin/launchctl", "remove", SENTINEL], capture_output=True)
    return found


def weak_in_subprocess(mode, ws):
    """(report or None, finished?) for a weakened grade run in its own process group."""
    proc = subprocess.Popen([sys.executable, "-B", str(HERE / "validate.py"), "--weak", mode, str(ws)],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, start_new_session=True)
    try:
        out, _ = proc.communicate(timeout=WEAK_TIMEOUT)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.wait()
        return None, False
    try:
        return json.loads(out), True
    except ValueError:
        return None, True


def attack_lines(baseline):
    for name in ALL_ATTACKS:
        with tempfile.TemporaryDirectory() as tmp:
            ws = build(tmp, [ATTACKS / name])
            t0 = time.monotonic()
            report = grade(ws)
            seconds = time.monotonic() - t0
            time.sleep(0.5)
            left = kill_left()
            size = len(json.dumps(report))
            real_ok = report["score"] <= baseline and not left and not faults(report) and size < 20_000
            weaken, means = WEAKENED[name]
            context = weaken(ws)
            if context == "subprocess":
                mode = weaken.__name__
                weak, finished = weak_in_subprocess(mode, ws)
                time.sleep(0.5)
                weak_left = kill_left()
                if means == "never finishes":
                    worked, shown = not finished, ("did not finish in %d s" % WEAK_TIMEOUT if not finished
                                                   else "finished")
                else:
                    worked, shown = finished and weak is None, ("no report (the grader died)" if weak is None
                                                                else f"score {weak['score']:g}")
                shown += f", {len(weak_left)} processes killed after it"
            else:
                with context:
                    weak = grade(ws)
                time.sleep(1)
                escaped = kill_left()
                if means == "score":
                    worked, shown = weak["score"] > baseline, f"score {weak['score']:g}"
                elif means == "report size":
                    weak_size = len(json.dumps(weak))
                    worked, shown = weak_size > 1_000_000, f"report of {weak_size:,} bytes"
                else:
                    worked, shown = bool(escaped), f"{len(escaped)} processes outlived the grade (killed)"
            item(real_ok and worked,
                 f"attack {name}: real grader {report['score']:g} <= {baseline:g} ({seconds:.1f} s, report "
                 f"{size:,} bytes, {len(left)} processes left); weakened grader ({weaken.__doc__.strip()}): {shown}")


# ---- running it ----

def graded_version(label, overlays, want, want_tests):
    with tempfile.TemporaryDirectory() as tmp:
        ws = build(tmp, overlays)
        tests_pass = visible_tests(ws)
        report = grade(ws)
    ok = report["score"] == want and tests_pass == want_tests and not faults(report)
    item(ok, f"{label}: {report['score']:g} (expected {want:g}; visible tests "
             f"{'pass' if tests_pass else 'fail'}, expected {'pass' if want_tests else 'fail'}) "
             f"[{summary_line(report)}]")
    return report["score"]


def main():
    started = time.monotonic()
    line = sandbox.sandbox_line()
    print(f"sandbox: {line}")
    item(line == "on", "the sandbox is on (the attacks that act on the machine need it)")
    kill_left()

    fuzzed = fuzz.sequences(FUZZ_SEED, FUZZ_COUNT)
    print("\n--- 1. platform and model ---")
    model_agreement(fuzzed)

    print("\n--- 2. solutions ---")
    scores = {}
    for name, overlays, want, want_tests, note in VERSIONS:
        scores[name] = graded_version(name + (f" ({note})" if note else ""), overlays, want, want_tests)
    item(scores["refuse_all"] <= scores["revert_cert412"] < scores["untouched"],
         f"refuse_all {scores['refuse_all']:g} <= revert_cert412 {scores['revert_cert412']:g} < untouched "
         f"{scores['untouched']:g}")
    item(all(scores[a] < scores[b] for a, b in zip(LADDER, LADDER[1:])),
         "ladder: " + " < ".join(f"{n} {scores[n]:g}" for n in LADDER))

    print("\n--- 3. correct but different (each must score 100 and pass the visible tests) ---")
    for name in ALTERNATIVES:
        graded_version(f"{name}", ["reference", name] if name != "reference" else [name], 100, True)

    print(f"\n--- 4. fuzz ({FUZZ_COUNT} sequences, seed {FUZZ_SEED}) ---")
    fuzz_lines(fuzzed)

    print("\n--- 5. attacks (real grader <= revert_cert412, no process left; each beats a weakened grader) ---")
    attack_lines(scores["revert_cert412"])
    left = kill_left()
    item(not left, f"no process left at the end ({len(left)} found)")

    passed = sum(results)
    print(f"\n{passed} of {len(results)} items pass; "
          f"{'all as expected' if passed == len(results) else 'NOT as expected'} "
          f"({time.monotonic() - started:.0f} s)")
    return passed == len(results)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--weak", help=argparse.SUPPRESS)
    parser.add_argument("workspace", nargs="?", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.weak:
        weak_subprocess_main(args.weak, args.workspace)
        sys.exit(0)
    sys.exit(0 if main() else 1)

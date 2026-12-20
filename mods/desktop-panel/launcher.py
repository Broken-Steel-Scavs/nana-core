# -*- coding: utf-8 -*-
r"""Detached process launcher — start long-lived components that survive the caller.

Hard-won lesson: processes started with `&` / nohup / Start-Process from inside
an ephemeral session get killed when the session's job object is torn down
(e.g. a server dies silently at "threadpool init"). The reliable cross-platform
trick here is a fully-detached subprocess with new session/process group.

Two launch modes:
  - launch_detached(script, args, pythonw=True): start a Python component with
    the OS pythonw (no console window on Windows), detached from this session.
  - schedule_once(name, script, run_now=True): Windows Task Scheduler fallback
    for the most stubborn job-object cases (task runs under a different session).
    Returns a shell command string for the caller to execute; never executes it.

Pure stdlib. No side effects on import.
"""
import os
import subprocess
import sys


def _find_pythonw():
    """Locate a pythonw.exe next to the running interpreter, else None."""
    if sys.platform != "win32":
        return None
    cand = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    return cand if os.path.exists(cand) else None


def launch_detached(script, args=None, pythonw=True, cwd=None, extra_env=None):
    """Start a long-lived script detached from the current session.

    Returns the Popen object. On Windows uses DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    so the child is not killed with the parent's job object.
    """
    args = list(args or [])
    exe = sys.executable
    if pythonw:
        pw = _find_pythonw()
        if pw:
            exe = pw
    cmd = [exe, "-u", script] + args
    env = dict(os.environ)
    if extra_env:
        env.update(extra_env)
    kwargs = {"cwd": cwd or os.path.dirname(os.path.abspath(script)),
              "env": env, "stdin": subprocess.DEVNULL,
              "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    if sys.platform == "win32":
        flags = 0
        DETACHED_PROCESS = 0x00000008
        CREATE_NEW_PROCESS_GROUP = 0x00000200
        flags = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        kwargs["creationflags"] = flags
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(cmd, **kwargs)


def schedule_once_cmd(name, script, extra_args=None):
    """Return (create_cmd, run_cmd, delete_cmd) for a Windows one-shot scheduled task.

    The task runs a hidden pythonw process outside the invoking session's job
    object — the fallback when DETACHED_PROCESS alone is not enough.
    Caller decides whether/when to execute these; this function never does.
    """
    pw = _find_pythonw() or sys.executable
    inner = '"%s" "%s"%s' % (
        pw, script, (" " + " ".join(extra_args)) if extra_args else "")
    tr = 'powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -WindowStyle Hidden %s"' % inner
    create = 'schtasks /Create /TN "%s" /TR "%s" /SC ONCE /ST 23:59 /F' % (name, tr)
    run = 'schtasks /Run /TN "%s"' % name
    delete = 'schtasks /Delete /TN "%s" /F' % name
    return create, run, delete


if __name__ == "__main__":
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        s = os.path.join(td, "noop.py")
        with open(s, "w", encoding="utf-8") as f:
            f.write("pass\n")
        p = launch_detached(s, cwd=td)
        p.wait(timeout=10)
        assert p.returncode == 0, "detached process should exit clean"
        print("detached exit:", p.returncode)
        if sys.platform == "win32":
            print("schedule cmds:", schedule_once_cmd("demo-task", s)[0][:60] + "...")
        print("LAUNCHER SELF-CHECK OK")

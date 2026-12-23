"""Which lines of roost the tests actually run -- with the standard library.

Python loads a module called sitecustomize at start-up, from anywhere on its
path. With this folder on PYTHONPATH and ROOST_COV naming a file, every
Python the harnesses start -- the unit tests, and each throwaway server --
appends the lines it executes in roost's own files to that file, once each.
tests/coverage.sh sets both; tests/cov_report.py reads the result.

sys.monitoring (3.12) rather than a tracer: a line reports once and is then
switched off, so the servers under test run at their usual speed and the
timing harnesses still mean something. Without ROOST_COV this does nothing.
"""
import os
import sys

OUT = os.environ.get("ROOST_COV")
OURS = ("server.py", "ccmsg", "roost-guard", "roost-watch", "roost-handoff")

if OUT and hasattr(sys, "monitoring"):
    import threading

    mon = sys.monitoring
    TOOL = mon.COVERAGE_ID
    buf, lock = [], threading.Lock()
    which = {}                       # code object's file -> our name for it, or None

    def flush():
        with lock:
            if not buf:
                return
            data, buf[:] = "".join(buf), []
        try:
            fd = os.open(OUT, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
            try:
                os.write(fd, data.encode())
            finally:
                os.close(fd)
        except OSError:
            pass

    def line(code, lineno):
        name = which.get(code.co_filename)
        if name is None and code.co_filename not in which:
            base = os.path.basename(code.co_filename)
            name = which[code.co_filename] = base if base in OURS else None
        if name:
            with lock:
                buf.append("%s:%d\n" % (name, lineno))
            if len(buf) >= 200:
                flush()
        return mon.DISABLE           # this line, in this code, never again

    try:
        mon.use_tool_id(TOOL, "roost-cov")
        mon.register_callback(TOOL, mon.events.LINE, line)
        mon.set_events(TOOL, mon.events.LINE)
    except ValueError:
        pass                         # another tool has the slot: no coverage, no harm
    else:
        # A server under test is ended with a signal, which runs no exit
        # handler: what it executed is written as it goes, at most a second
        # behind.
        def tick():
            import time
            while True:
                time.sleep(1.0)
                flush()

        threading.Thread(target=tick, daemon=True).start()
        import atexit
        atexit.register(flush)

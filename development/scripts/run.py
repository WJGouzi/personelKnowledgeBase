"""Start local services; Ctrl+C stops only the processes started by this launcher."""

import shutil
import socket
import subprocess
import time
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
RUNTIME = Path.home() / "Library/Application Support/KnowledgeBase"
PYTHON = RUNTIME / "venv/bin/python"


def occupied(port):
    with socket.socket() as connection:
        connection.settimeout(1)
        return connection.connect_ex(("127.0.0.1", port)) == 0


def main():
    npm = shutil.which("npm")
    if not npm:
        raise SystemExit("npm is unavailable")
    RUNTIME.mkdir(parents=True, exist_ok=True, mode=0o700)
    backend_configured = (PROJECT / ".env").exists() and PYTHON.exists()
    processes = {}
    failed = False
    commands = [
        (
            8766,
            [
                str(PYTHON),
                "-m",
                "uvicorn",
                "kb.app:create_app",
                "--factory",
                "--host",
                "127.0.0.1",
                "--port",
                "8766",
            ],
            PROJECT,
            "backend.log",
        ),
        (5173, [npm, "run", "dev"], PROJECT / "frontend", "frontend.log"),
    ]
    try:
        for port, command, directory, name in commands:
            if occupied(port):
                print(f"Port {port} is already occupied; not starting or replacing that service.")
                continue
            if port == 8766 and not backend_configured:
                print("Backend requires the private configuration and Python environment; see README.", flush=True)
                failed = True
                continue
            try:
                with (RUNTIME / name).open("a") as logfile:
                    process = subprocess.Popen(command, cwd=directory, stdout=logfile, stderr=logfile)
            except OSError as error:
                print(f"Could not start service on port {port}: {error}", flush=True)
                failed = True
                continue
            processes[process] = name
        print("Local console: http://127.0.0.1:5173", flush=True)
        print(f"Logs: {RUNTIME}; only one backend process may access embedded Qdrant.", flush=True)
        while processes:
            for process, name in list(processes.items()):
                if process.poll() is not None:
                    del processes[process]
                    failed = True
                    print(f"Service exited with code {process.returncode}; see {RUNTIME / name}.", flush=True)
            if processes:
                time.sleep(1)
        if failed:
            raise SystemExit(1)
    except KeyboardInterrupt:
        pass
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate()
        for process in processes:
            try:
                process.wait(timeout=75)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


if __name__ == "__main__":
    main()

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
    if not (PROJECT / ".env").exists() or not PYTHON.exists():
        raise SystemExit(
            "Initialize the private configuration and Python environment first; see README."
        )
    npm = shutil.which("npm")
    if not npm:
        raise SystemExit("npm is unavailable")
    processes, logs = [], []
    commands = [
        (
            8765,
            [
                str(PYTHON),
                "-m",
                "uvicorn",
                "kb.app:create_app",
                "--factory",
                "--host",
                "127.0.0.1",
                "--port",
                "8765",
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
            logfile = (RUNTIME / name).open("a")
            logs.append(logfile)
            processes.append(
                subprocess.Popen(command, cwd=directory, stdout=logfile, stderr=logfile)
            )
        print("Local console: http://127.0.0.1:5173")
        print(f"Logs: {RUNTIME}; only one backend process may access embedded Qdrant.")
        while processes:
            for process in processes:
                if process.poll() is not None:
                    raise SystemExit(
                        f"Service exited with code {process.returncode}; check local logs."
                    )
            time.sleep(1)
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
        for logfile in logs:
            logfile.close()


if __name__ == "__main__":
    main()

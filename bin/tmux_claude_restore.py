#!/usr/bin/env python3
import argparse
import json
import os
import subprocess
import uuid
from pathlib import Path

HOME = Path.home()
MAPPING = HOME / ".claude/tmux-resume.json"
SESSIONS = HOME / ".claude/sessions"
SOCKET = None


def tmux(*args, check=True):
    command = ["tmux"]
    if SOCKET:
        command.extend(["-S", SOCKET])
    return subprocess.run(
        command + list(args), check=check, text=True, capture_output=True
    )


def current_panes():
    output = tmux(
        "list-panes", "-a", "-F",
        "#{session_name}:#{window_index}.#{pane_index}\t#{pane_id}\t#{pane_current_command}\t#{pane_pid}"
    ).stdout
    panes = {}
    for line in output.splitlines():
        target, pane, command, pid = line.split("\t")
        panes[target] = {"pane": pane, "command": command, "pid": int(pid)}
    return panes


def descendants(root_pid, processes):
    children = {}
    for pid, ppid, command in processes:
        children.setdefault(ppid, []).append((pid, command))
    found = []
    queue = [root_pid]
    while queue:
        parent = queue.pop(0)
        for pid, command in children.get(parent, []):
            found.append(pid)
            queue.append(pid)
    return found


def live_sessions():
    processes = []
    for line in subprocess.check_output(
        ["ps", "-axo", "pid=,ppid=,command="], text=True
    ).splitlines():
        pid, ppid, command = line.strip().split(None, 2)
        processes.append((int(pid), int(ppid), command))
    commands = {pid: command for pid, ppid, command in processes}
    sessions = {}
    for target, pane in current_panes().items():
        shell = commands.get(pane["pid"], "")
        if not shell or Path(shell.split()[0]).name.lstrip("-") not in {"bash", "zsh", "sh"}:
            continue
        for pid in descendants(pane["pid"], processes):
            if commands[pid] != "claude":
                continue
            path = SESSIONS / f"{pid}.json"
            metadata = json.loads(path.read_text())
            if metadata["pid"] != pid:
                continue
            sessions[target] = {
                "session_id": str(uuid.UUID(metadata["sessionId"])),
                "cwd": metadata["cwd"],
                "pid": pid
            }
    return sessions


def record(mapping_path=MAPPING):
    sessions = live_sessions()
    mapping = {
        "version": 1,
        "socket": os.path.realpath(tmux("display-message", "-p", "#{socket_path}").stdout.strip()),
        "panes": sessions
    }
    temporary = MAPPING.with_suffix(".tmp")
    temporary.parent.mkdir(parents=True, exist_ok=True)
    temporary.write_text(json.dumps(mapping, indent=2) + "\n")
    os.chmod(temporary, 0o600)
    os.replace(temporary, MAPPING)
    tmux("display-message", f"Saved {len(sessions)} Claude sessions")


def restore(execute, mapping_path):
    if not mapping_path.is_file():
        if not execute:
            print("No Claude sessions have been saved yet")
        return
    mapping = json.loads(mapping_path.read_text())
    if mapping["version"] != 1 or not isinstance(mapping["panes"], dict):
        raise ValueError("Invalid Claude restore mapping")
    socket = tmux("display-message", "-p", "#{socket_path}").stdout.strip()
    if os.path.realpath(mapping["socket"]) != os.path.realpath(socket):
        raise RuntimeError("The Claude mapping belongs to a different tmux server")
    panes = current_panes()
    live = live_sessions()
    plans = []
    for target, session in mapping["panes"].items():
        pane = panes.get(target)
        if not pane:
            continue
        session_id = str(uuid.UUID(session["session_id"]))
        if target in live:
            if live[target]["session_id"] != session_id:
                raise RuntimeError(f"A different Claude session is already running in {target}")
            continue
        cwd = Path(session["cwd"])
        if not cwd.is_dir():
            raise RuntimeError(f"Claude working directory is unavailable for {target}")
        if pane["command"] not in {"bash", "zsh", "sh"}:
            raise RuntimeError(f"Cannot resume Claude in occupied pane {target}")
        plans.append((target, str(cwd), session_id))
    if not execute:
        for plan in plans:
            print(plan)
        return
    for target, cwd, session_id in plans:
        command = os.environ.get("CLAUDE_COMMAND", "claude")
        tmux("respawn-pane", "-k", "-t", target, "-c", cwd, f"{command} --resume {session_id}")


def fit():
    windows = tmux(
        "list-windows", "-a", "-F",
        "#{session_name}:#{window_index}\t#{window_width}\t#{window_height}\t#{window_size_flag}"
    ).stdout
    manual = [line.split("\t") for line in windows.splitlines() if line.split("\t")[3]]
    sizes = {target: (width, height) for target, width, height, flag in manual}
    for target, width, height, flag in manual:
        tmux("resize-window", "-A", "-t", target)
    for target, width, height, flag in manual:
        tmux("set-window-option", "-u", "-t", target, "window-size")
        if flag == "latest" and (width, height) == tmux(
            "display-message", "-p", "-t", target, "#{window_width}\t#{window_height}"
        ).stdout.strip().split("\t"):
            tmux("select-layout", "-E", "-t", target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--record", action="store_true")
    parser.add_argument("--socket")
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--fit", action="store_true")
    parser.add_argument("--mapping", type=Path, default=MAPPING)
    args = parser.parse_args()
    SOCKET = os.path.realpath(args.socket.strip("'\"")) if args.socket else None
    if args.record:
        record()
    elif args.fit:
        fit()
    else:
        restore(args.execute, args.mapping)

"""Local RPC for the two native applications. Uses the current install's private cluster."""
import contextlib
import fcntl
import json
import os
import re
import socket
import subprocess
import sys
from pathlib import Path

from collections import defaultdict
from datetime import datetime

import classifier
from local import ROOT, STATE, PG, REGISTRY, preflight, cluster, runtime_env, owner_id

SETTINGS = STATE / "desktop-settings.json"
PREVIEW_SOCKET = STATE / "preview.sock"
PREVIEW_DAEMON_IDLE_SECONDS = 300.0


def save(path, value):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, indent=2))
    tmp.replace(path)


TREE_ROOTS = ("physical", "mental", "financial", "social")


def tree(payload, tasks, links, totals):
    """The shared Soul Tree rollup as the native app draws it: whole points, and each task as a leaf.

    ``payload`` is ``build_skill_tree_payload`` and ``totals`` is ``task_point_totals``, so the numbers
    are the bridge's. A task on several tags shows its share under each, as the rollup counts it."""
    fields = ("points", "verified_points", "self_verified_points", "unverified_points")
    by_tag, untagged, tags_of = defaultdict(list), defaultdict(list), defaultdict(list)
    for link in links:
        tags_of[link["task_id"]].append(link["tag_id"])
    for task in tasks:
        for tag_id in tags_of[task["id"]]:
            by_tag[tag_id].append(task)
        if not tags_of[task["id"]]:
            untagged[task["category"]].append(task)

    def leaf(parent, task):
        share = len(tags_of[task["id"]]) or 1
        return dict(id=f"{parent}-task-{task['id']}", title=task["title"],
                    **{key: round(totals[task["id"]][key] / share) for key in fields})

    def branch(node_id, node, own):
        return dict(id=node_id, title=node["name"], **{key: round(node[key]) for key in fields},
                    children=[branch(f"tag-{child['tag_id']}", child, by_tag[child["tag_id"]])
                              for child in node["children"]] + [leaf(node_id, task) for task in own])

    roots = {node["category"]: node for node in payload["children"]}
    empty = dict.fromkeys(fields, 0)
    shown = [*TREE_ROOTS, *(["unclassified"] if any(t["category"] == "unclassified" for t in tasks) else [])]
    return [branch(root, roots.get(root) or dict(empty, name=root.title(), children=[]), untagged[root])
            for root in shown]


def suggested_tag(choice, governance, router, db):
    """The tag for a suggestion the owner picked: an existing tag, or a Soul Tree path made one."""
    category, path = (choice or {}).get("category"), (choice or {}).get("path")
    if not router.tree_has_path(category, path):
        raise ValueError("That suggestion is no longer in the Soul Tree. Choose another tag.")
    with db.cursor() as cur:
        cur.execute(governance.LOCK)
        return router.resolve_tree_tag(cur, category, list(path))


def _query_preview_daemon(payload, *, socket_path=None, timeout=1.5):
    """Query the warm local Unix-socket preview daemon if running; None on miss."""
    sock_path = Path(socket_path) if socket_path is not None else PREVIEW_SOCKET
    if not sock_path.exists():
        return None
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(timeout)
            client.connect(str(sock_path))
            client.sendall((json.dumps(payload) + "\n").encode("utf-8"))
            chunks = []
            while True:
                part = client.recv(65536)
                if not part:
                    break
                chunks.append(part)
                if b"\n" in part:
                    break
        raw = b"".join(chunks).decode("utf-8").strip()
        if not raw:
            return None
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) and "error" not in parsed else None
    except OSError:
        return None
    except ValueError:
        return None


def _reset_preview_daemon(socket_path=None):
    """Tell any running warm preview daemon to reload feedback memory / tree cache."""
    sock_path = Path(socket_path) if socket_path is not None else PREVIEW_SOCKET
    if not sock_path.exists():
        return
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(0.3)
            client.connect(str(sock_path))
            client.sendall(b'{"__reset__": true}\n')
    except OSError:
        pass


def _maybe_spawn_preview_daemon():
    """Start the idle-expiring warm preview daemon in the background when ONNX assets exist."""
    if os.environ.get("ATMA_DESKTOP_NO_DAEMON") == "1":
        return
    if PREVIEW_SOCKET.exists() or not (STATE / "nlp" / "encoder.onnx").is_file():
        return
    try:
        subprocess.Popen(
            [sys.executable, str(Path(__file__).resolve()), "preview-daemon"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        pass


def _stop_preview_daemon(socket_path=None):
    """Ask any running local preview daemon to shut down cleanly."""
    sock_path = Path(socket_path) if socket_path is not None else PREVIEW_SOCKET
    if not sock_path.exists():
        return
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(0.5)
            client.connect(str(sock_path))
            client.sendall(b'{"__shutdown__": true}\n')
    except OSError:
        pass
    try:
        sock_path.unlink(missing_ok=True)
    except OSError:
        pass


def serve_preview_daemon(*, socket_path=None, idle_seconds=PREVIEW_DAEMON_IDLE_SECONDS):
    """Serve lock-free read-only task previews over a private Unix socket with warm Odin models."""
    sock_path = Path(socket_path) if socket_path is not None else PREVIEW_SOCKET
    if len(os.fsencode(sock_path)) >= 104:
        return
    lock_path = sock_path.with_suffix(".lock")
    sock_path.parent.mkdir(parents=True, exist_ok=True)
    with lock_path.open("a") as guard:
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        os.environ.update(runtime_env())
        sys.path.insert(0, str(ROOT / "atma/api"))
        from utils import governance, router

        # Pre-warm classifier + the node vectors once before accepting requests.
        if router.enabled():
            try:
                clf, tree_view = router._load()
                if hasattr(clf, "index"):
                    clf.index(tree_view)
            except Exception:
                pass

        try:
            sock_path.unlink(missing_ok=True)
        except OSError:
            pass
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as srv:
            os.umask(0o077)
            srv.bind(str(sock_path))
            srv.listen(16)
            srv.settimeout(float(idle_seconds))
            try:
                while True:
                    try:
                        conn, _ = srv.accept()
                    except socket.timeout:
                        break
                    with conn:
                        conn.settimeout(2.0)
                        data = b""
                        while b"\n" not in data and len(data) < 65536:
                            chunk = conn.recv(65536)
                            if not chunk:
                                break
                            data += chunk
                        try:
                            req = json.loads(data.decode("utf-8").strip() or "{}")
                        except ValueError:
                            conn.sendall(b'{"error":"invalid_json"}\n')
                            continue
                        try:
                            if req.get("__shutdown__"):
                                conn.sendall(b'{"ok":true}\n')
                                break
                            if req.get("__reset__"):
                                router.reset()
                                conn.sendall(b'{"ok":true}\n')
                                continue
                            title = str(req.get("title") or "").strip()
                            description = str(req.get("description") or "").strip() or None
                            try:
                                res = governance.preview(title[:500], description and description[:2000])
                            except Exception as exc:
                                res = {"error": str(exc)}
                            conn.sendall((json.dumps(res) + "\n").encode("utf-8"))
                        except OSError:
                            continue
            finally:
                try:
                    sock_path.unlink(missing_ok=True)
                except OSError:
                    pass


def preview(payload):
    """Read-only: what automatic tagging would do for a draft task. Takes no desktop lock."""
    warm = _query_preview_daemon(payload)
    if warm is not None:
        return warm
    os.environ.update(runtime_env())
    sys.path.insert(0, str(ROOT/"atma/api"))
    from utils import governance
    title = str(payload.get("title") or "").strip()
    description = str(payload.get("description") or "").strip() or None
    return governance.preview(title[:500], description and description[:2000])


def operation(action, data):
    os.environ.update(runtime_env())
    _, bindir = preflight()
    running = subprocess.run([bindir/"pg_ctl","-D",PG,"status"],stdout=subprocess.DEVNULL).returncode == 0
    cfg = json.loads(SETTINGS.read_text()) if SETTINGS.exists() else {"autoStart":True}
    registry = json.loads(REGISTRY.read_text()) if REGISTRY.exists() else {
        "version":1,"harnesses":{"script":{"kind":"script"}},"domains":{"atma":{"workdir":str(ROOT)}},"jobs":{}}
    # Retire only the exact demo job generated by the previous local installer.
    demo = {"domain":"atma","harness":"script","command":[str(STATE/"base/bin/python"),str(ROOT/"mindmap.py")]}
    if registry["jobs"].get("mindmap") == demo:
        del registry["jobs"]["mindmap"]
        save(REGISTRY, registry)
    if action == "installNLP":
        from nlp_assets import install
        install(STATE/"nlp")
    if action=="classifierSave":
        classifier.configure(data)
    if action=="classify":
        if not running:
            raise ValueError("Start Omni first.")
        subprocess.Popen([sys.executable,str(ROOT/"scripts/classifier.py"),"manual"],
                         stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,start_new_session=True)
    if action == "autoStart":
        cfg["autoStart"] = bool(data["enabled"])
        save(SETTINGS, cfg)
    if action in ("start","startAtma") or (action == "openAtma" and cfg["autoStart"]):
        if not running:
            cluster(bindir, os.environ.copy())
            running = True
    if action == "stop" and running:
        with (STATE/"jobs.lock").open("a") as guard:
            try:
                fcntl.flock(guard,fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError("An automation is running. Stop Omni after it finishes.")
            _stop_preview_daemon()
            subprocess.run([bindir/"pg_ctl","-w","-D",PG,"stop"],check=True)
        running = False
    if action in ("domain","job","enable","run","removeJob","removeDomain"):
        name = data["name"].strip()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _.-]{0,59}",name):
            raise ValueError("Use a name of 1–60 letters, numbers, spaces, dots, underscores or dashes.")
        if action == "domain":
            if name in registry["domains"]:
                raise ValueError("That domain already exists.")
            registry["domains"][name] = {"workdir":str(ROOT)}
        if action == "job":
            path = Path(data["path"])
            if name in registry["jobs"] or data["domain"] not in registry["domains"]:
                raise ValueError("Choose a unique automation name and an existing domain.")
            if not path.is_absolute() or not path.is_file() or not os.access(path,os.X_OK):
                raise ValueError("Choose an executable file.")
            registry["jobs"][name] = {"domain":data["domain"],"harness":"script","command":[str(path)],"workdir":str(path.parent),"enabled":True}
        if action == "removeJob":
            del registry["jobs"][name]
        if action == "removeDomain":
            if name == "atma" or any(job["domain"] == name for job in registry["jobs"].values()):
                raise ValueError("Only empty custom domains can be removed.")
            del registry["domains"][name]
        if action == "enable":
            registry["jobs"][name]["enabled"] = bool(data["enabled"])
        save(REGISTRY,registry)
        if action == "run":
            if not running:
                raise ValueError("Start Omni first.")
            if not registry["jobs"][name].get("enabled",True):
                raise ValueError("Enable this automation first.")
            with (STATE/"jobs.lock").open("a") as guard, (STATE/"automations.log").open("ab") as log:
                fcntl.flock(guard,fcntl.LOCK_SH)
                subprocess.Popen([STATE/"base/bin/omni","--registry",REGISTRY,"run",name], stdout=log,
                                 stderr=log,stdin=subprocess.DEVNULL,start_new_session=True,pass_fds=(guard.fileno(),))
    platform = {"classifier":classifier.public(),"running":running,"autoStart":cfg["autoStart"],"domains":sorted(registry["domains"]),
                "jobs":[dict(name=k,domain=v["domain"],enabled=v.get("enabled",True)) for k,v in registry["jobs"].items()]}
    if action == "classify":
        platform["classifier"]["report"]["state"] = "running"
    if not running or action not in ("openAtma","startAtma","tasks","add","edit","complete","archive","accept","reclassify"):
        if running and platform["jobs"]:
            import psycopg2
            conn = psycopg2.connect("dbname=omni")
            try:
                with conn.cursor() as cur:
                    cur.execute("select distinct on (job) job,status from core.runs order by job,id desc")
                    states = dict(cur.fetchall())
                for job in platform["jobs"]:
                    job["status"] = states.get(job["name"],"Never run")
            finally:
                conn.close()
        return platform
    sys.path.insert(0,str(ROOT/"atma/api"))
    from utils import governance, router
    from utils.data import TaskCreate, CompletionData
    from utils.routines import Routine
    from utils.daily import tag_paths
    from utils.db import db
    from utils.dharma import complete_task_record, fetch_completion_rows, fetch_tasks, transform_completion_rows
    from utils.skill_tree import build_skill_tree_payload, task_point_totals
    if action in ("add","edit") and not data["title"].strip():
        raise ValueError("Enter a task title.")
    uid = owner_id()
    if action in ("edit", "complete", "archive"):
        tid = int(data["id"])
        if not db.query("select id from tasks where id=%s and is_active and (assigned_to=%s or assigned_to is null)",(tid,uid)):
            raise ValueError("This task is no longer active.")
    if action in ("add","edit") and data.get("tag_path"):
        data = dict(data, tag_id=suggested_tag(data["tag_path"], governance, router, db))
    if action == "add":
        governance.create(TaskCreate(title=data["title"].strip(), description=data.get("description") or None,
                                   tag_id=data.get("tag_id"), routine=data.get("routine")), uid, uid)
        _reset_preview_daemon()
    elif action in ("reclassify", "accept"):
        # Only classification can change after completion. Governance checks ownership under lock.
        if data.keys() - {"id", "action", "tag_id", "index"}:
            raise ValueError("Only classification fields are allowed.")
        choice = "accept" if action == "accept" else data["action"]
        if not governance.reclassify(int(data["id"]), choice, tag_id=data.get("tag_id"),
                                     index=int(data.get("index", 0)), owner=uid, actor="desktop"):
            raise ValueError("Unknown task.")
        _reset_preview_daemon()
    elif action == "complete":
        complete_task_record(tid,CompletionData(notes=data.get("notes", "")))
    elif action == "edit":
        changes = {key:data[key] for key in ("title","description","tag_id","routine") if key in data}
        if changes.get("routine"):
            changes["routine"] = Routine.model_validate(changes["routine"])
        if not governance.edit(tid, changes, owner=uid, reporter="desktop"):
            raise ValueError("This task is no longer active.")
        if "tag_id" in data or "category" in data:
            _reset_preview_daemon()
    elif action == "archive":
        governance.edit(tid, {"is_active":False}, owner=uid, reporter="desktop")
    if action in ("openAtma", "startAtma"):
        _maybe_spawn_preview_daemon()
    from utils.change_feed import revision
    with db.cursor() as cur:
        snapshot_revision = revision(cur)
    tasks = fetch_tasks(owner_id=uid)[::-1]  # newest first
    links = db.query("select task_id,tag_id from task_tags")
    paths = {r["id"]:" → ".join([r["category"].title(), *r["path"]]) for r in tag_paths()}
    labels = defaultdict(list)
    for link in links:
        if link["tag_id"] in paths:
            labels[link["task_id"]].append(paths[link["tag_id"]])
    completions = fetch_completion_rows(owner_id=uid)
    totals = task_point_totals(tasks, completions)
    history = []
    for row, event in zip(completions, transform_completion_rows(completions)):
        local_day = (row.get("check_in") or {}).get("local_day")
        history.append(dict(id=event["id"], task_id=event["task_id"], completed_at=event["completed_at"],
                            points=row["points"], credit_state=row["credit_state"], notes=event["notes"],
                            check_in=event["check_in"], title=event["task_title"],
                            day=local_day or datetime.fromisoformat(event["completed_at"]).astimezone().date().isoformat()))
    for task in tasks:
        total = totals[task["id"]]
        task.update(points=round(total["booked"]), labels=sorted(labels[task["id"]]))
        decision = task.pop("classification", None)
        task["classification_method"] = (decision or {}).get("method")
        task["suggestions"] = [] if task["labels"] else [
            dict(label=governance.path_label(item["category"], item["path"]), confidence=item.get("confidence"))
            for item in governance.suggested_paths(decision)]
    rollup = build_skill_tree_payload(owner_id=uid)
    return dict(platform,revision=snapshot_revision,tasks=tasks,tree=tree(rollup,tasks,links,totals),history=history,
                tag_options=[dict(id=i,label=label) for i,label in sorted(paths.items(),key=lambda pair:pair[1])])


if __name__ == "__main__":
    output = os.fdopen(os.dup(sys.stdout.fileno()), "w")
    os.dup2(sys.stderr.fileno(),sys.stdout.fileno())
    try:
        os.umask(0o077)
        action, payload = sys.argv[1], json.load(sys.stdin)
        if action == "watch":
            os.environ.update(runtime_env())
            sys.path.insert(0, str(ROOT/"atma/api"))
            from utils.change_feed import wait
            result = {"revision": wait(int(payload["revision"]), 25)}
        elif action == "preview":
            with contextlib.redirect_stdout(sys.stderr):
                result = preview(payload)
        elif action == "preview-daemon":
            with contextlib.redirect_stdout(sys.stderr):
                serve_preview_daemon()
                result = {"ok": True}
        else:
            with (STATE/"desktop.lock").open("a") as lock, contextlib.redirect_stdout(sys.stderr):
                fcntl.flock(lock,fcntl.LOCK_EX)
                result = operation(action, payload)
        print(json.dumps(result),file=output,flush=True)
    except Exception as exc:
        print(json.dumps({"error":str(exc)}),file=output,flush=True)
        sys.exit(1)

"""Omni's daily Atma maintenance. Owns settings, scheduling and run summaries."""
import fcntl
import json
import os
import plistlib
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from local import ROOT, STATE, runtime_env

_LIB_SRC = str(ROOT / "lib" / "src")
if _LIB_SRC not in sys.path:
    sys.path.insert(0, _LIB_SRC)

from omnikit.classifier_settings import (  # noqa: E402
    DEFAULTS,
    apply_desktop_update,
    load,
    paid_mode,
    public_desktop,
    runtime_mode,
    save,
)

CONFIG = STATE / "classifier.json"
REPORT = STATE / "classification-report.json"
DEFAULT = dict(DEFAULTS)
LABEL = "dev.omni.atma-classifier"


def write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w") as handle:
        json.dump(data, handle)
    os.replace(handle.name, path)


def config():
    return load(CONFIG)


def public():
    cfg = config()
    from nlp_assets import ASSETS, active_profile
    nlp_dir = STATE / "nlp"
    ready = all((nlp_dir / name).is_file() for name in ASSETS)
    payload = public_desktop(cfg)
    payload.update({
        "nlpReady": ready,
        "nlpProfile": active_profile(nlp_dir),
        "hasKey": bool(cfg.get("key")),
        "report": json.loads(REPORT.read_text()) if REPORT.exists() else {},
    })
    return payload


def configure(data):
    stored = load(CONFIG, migrate=False) if CONFIG.exists() else dict(DEFAULT)
    save(CONFIG, apply_desktop_update(stored, data))


def install_schedule():
    path = Path.home()/"Library/LaunchAgents"/(LABEL+".plist")
    path.parent.mkdir(parents=True,exist_ok=True)
    spec = {"Label":LABEL,"ProgramArguments":[str(STATE/"api/bin/python"),str(Path(__file__).resolve()),"scheduled"],
            "StartCalendarInterval":{"Hour":3,"Minute":0},"RunAtLoad":True}
    path.write_bytes(plistlib.dumps(spec))
    domain = f"gui/{os.getuid()}"
    if subprocess.run(["launchctl","print",domain],capture_output=True).returncode==0:
        if subprocess.run(["launchctl","print",domain+"/"+LABEL],capture_output=True).returncode==0:
            subprocess.run(["launchctl","bootout",domain+"/"+LABEL],check=True)
        subprocess.run(["launchctl","bootstrap",domain,str(path)],check=True)


def run(manual):
    cfg=config()
    if not manual and not cfg["daily"]:
        return
    os.environ.update(runtime_env())
    # Postgres stopped by the user stays stopped.
    with (STATE/"classifier.lock").open("a") as lock,(STATE/"jobs.lock").open("a") as jobs:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
            fcntl.flock(jobs,fcntl.LOCK_SH|fcntl.LOCK_NB)
        except BlockingIOError:
            return
        today=datetime.now().date().isoformat()
        last = public()["report"]
        if not manual and last.get("day")==today and last.get("state")=="finished":
            return
        if not (STATE/"postgres/postmaster.pid").exists():
            return
        sys.path.insert(0,str(ROOT/"atma/api"))
        from utils import router
        from utils.daily import run as classify
        from omnikit.providers import complete
        mode = runtime_mode(cfg["mode"])
        os.environ.update(OMNI_AI_PROVIDER="compatible" if paid_mode(cfg["mode"]) else "offline",OMNI_AI_BASE_URL=cfg["endpoint"],
                          OMNI_AI_MODEL=cfg["model"],OMNI_AI_KEY=cfg.get("key",""))
        if cfg["mode"] == "static":
            # Static mode stays strictly lexical/offline without neural ONNX assets.
            os.environ["ATMA_CLASSIFIER_NLP_DIR"] = ""
            router.reset()
        backend_name = router._backend() if router.enabled() else "catalog"
        status=dict(day=today,state="running",backend=backend_name)
        write(REPORT,status)
        try:
            profile = {key: cfg[key] for key in ("currentState","idealState") if cfg[key]}
            paid = paid_mode(cfg["mode"])
            stats = classify(complete if paid else None, cfg["model"], cfg["max_calls_per_pass"],
                             mode=mode, profile=profile, share_context=cfg["share_growth_context"])
            write(REPORT,dict(status,**stats,state="finished"))
        except Exception as exc:
            write(REPORT,dict(status,state="failed",error=type(exc).__name__))
            raise


if __name__=="__main__":
    os.umask(0o077)
    run(sys.argv[1]=="manual")

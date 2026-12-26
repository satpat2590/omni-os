"""Omni's daily Atma maintenance. Owns settings, scheduling and run summaries."""
import json
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from filelock import locked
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
    from host_service import install_classifier
    install_classifier()


def run(manual):
    cfg=config()
    if not manual and not cfg["daily"]:
        return
    os.environ.update(runtime_env())
    # Postgres stopped by the user stays stopped.
    try:
        with locked(STATE/"classifier.lock", exclusive=True, blocking=False), locked(STATE/"jobs.lock", exclusive=False, blocking=False):
            _run_locked(manual, cfg)
    except BlockingIOError:
        return


def _run_locked(manual, cfg):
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
    if hasattr(os, "umask"):
        os.umask(0o077)
    run(sys.argv[1]=="manual")

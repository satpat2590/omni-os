"""Provider behavior shared by both plugin hosts."""
import subprocess
import sys
from pathlib import Path
from unittest.mock import Mock

from omnikit.plugins import HealthResult, PluginConfig, SyncResult, run_sync
from omnikit.plugins.runtime import SyncStorage


def test_dry_run_announces_missing_credentials_without_recording_a_skip():
    storage = Mock(spec=SyncStorage, sync_run_id=None)
    plugin = Mock()
    plugin.pull.return_value = SyncResult("sample", ok=False)
    plugin.health_check.return_value = HealthResult(ok=False, status="auth_missing")
    result = run_sync(plugin, PluginConfig("sample"), {}, since=None, storage=storage)
    assert result["ok"] and result["skipped"] and result["announce"]
    assert result["health_status"] == "not_configured"
    assert not storage.method_calls


def test_expired_credentials_are_a_failure_even_if_the_provider_requests_a_retry():
    storage = Mock(spec=SyncStorage, sync_run_id=42)
    storage.fail.return_value = {}
    plugin = Mock()
    plugin.pull.return_value = SyncResult("sample", ok=False, errors=["expired"], retry_after_s=60)
    plugin.health_check.return_value = HealthResult(ok=False, status="auth_expired")
    result = run_sync(plugin, PluginConfig("sample"), {}, since=None, storage=storage)
    assert not result["ok"] and result["errors"] == ["expired"]
    assert storage.fail.call_args.args[0].status == "auth_expired"
    storage.save_skip.assert_not_called()


def test_sdk_finds_checkout_plugins_with_an_incomplete_cached_package(tmp_path):
    package = tmp_path / "omnikit"
    package.mkdir()
    (package / "__init__.py").write_text("")
    src = Path(__file__).resolve().parents[1] / "src"
    subprocess.run(
        [sys.executable, "-I", "-S", "-c", """
import sys
sys.path.insert(0, sys.argv[1])
import omnikit
sys.path.insert(0, sys.argv[2])
from omni_plugin_sdk import _sdk
assert 'omnikit.plugins' not in sys.modules
assert callable(_sdk().run_sync)
assert _sdk() is omnikit.plugins
""", str(tmp_path), str(src)],
        check=True,
    )

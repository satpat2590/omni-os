"""The registry rejects anything it does not understand, and the shipped file is valid."""
import textwrap

import pytest


from omni_core.registry import DEFAULT_PATH, RegistryError, load

BASE = """
version: 1
harnesses:
  script: {kind: script}
  hermes: {kind: hermes, bin: /bin/echo}
domains:
  omni: {workdir: /tmp}
jobs:
"""


def _write(tmp_path, jobs: str):
    path = tmp_path / "registry.yaml"
    path.write_text(BASE + textwrap.indent(textwrap.dedent(jobs), "  "))
    return path




def test_script_and_agent_jobs_load(tmp_path):
    registry = load(_write(tmp_path, """
        a: {domain: omni, harness: script, command: [/bin/echo, hi]}
        b: {domain: omni, harness: hermes, prompt: "say ok", monthly_usd: 1}
    """))
    assert registry.jobs["a"].command == ("/bin/echo", "hi")
    assert registry.jobs["b"].monthly_usd == 1.0
    assert registry.jobs["b"].enabled and registry.jobs["b"].rules


def test_prompt_file_is_read_relative_to_the_registry(tmp_path):
    (tmp_path / "p.md").write_text("from a file")
    registry = load(_write(tmp_path, "b: {domain: omni, harness: hermes, prompt_file: p.md}"))
    assert registry.jobs["b"].prompt == "from a file"


@pytest.mark.parametrize("jobs, message", [
    ("a: {domain: omni, harness: script, command: [/bin/echo], monthly_usdd: 1}", "unknown key"),
    ("a: {domain: nope, harness: script, command: [/bin/echo]}", "unknown domain"),
    ("a: {domain: omni, harness: nope, command: [/bin/echo]}", "unknown harness"),
    ("a: {domain: omni, harness: script}", "needs `command`"),
    ("a: {domain: omni, harness: script, command: [/bin/echo], prompt: x}", "no prompt or model"),
    ("a: {domain: omni, harness: hermes}", "needs `prompt`"),
    ("a: {domain: omni, harness: hermes, prompt: x, command: [ls]}", "only for script jobs"),
    ("a: {domain: omni, harness: hermes, prompt: x, timeout_s: 0}", "timeout_s"),
    ("a: {domain: omni, harness: hermes, prompt: x, monthly_usd: -1}", "monthly_usd"),
    ("a: {domain: omni, harness: hermes, prompt: x, enabled: 'yes'}", "true or false"),
])
def test_invalid_jobs_are_rejected(tmp_path, jobs, message):
    with pytest.raises(RegistryError, match=message):
        load(_write(tmp_path, jobs))


def test_a_job_named_like_a_yaml_boolean_is_rejected_not_lost(tmp_path):
    with pytest.raises(RegistryError, match="not a string; quote it"):
        load(_write(tmp_path, "off: {domain: omni, harness: script, command: [/bin/echo]}"))


def test_unknown_job_names_the_known_ones(tmp_path):
    registry = load(_write(tmp_path, "a: {domain: omni, harness: script, command: [/bin/echo]}"))
    with pytest.raises(RegistryError, match="known: a"):
        registry.job("b")


def test_missing_file_and_bad_version(tmp_path):
    with pytest.raises(RegistryError, match="cannot read"):
        load(tmp_path / "absent.yaml")
    path = tmp_path / "r.yaml"
    path.write_text("version: 2\n")
    with pytest.raises(RegistryError, match="version must be 1"):
        load(path)


def test_the_default_is_this_machines_registry_else_the_base_example(tmp_path, monkeypatch):
    from omni_core import registry
    real = tmp_path / "registry.yaml"
    monkeypatch.setattr(registry, "REAL_PATH", real)
    assert registry.default_path() == registry.EXAMPLE_PATH          # fresh Omni OS checkout
    real.write_text("version: 1\n")
    assert registry.default_path() == real                           # an instance's own registry wins


def test_the_shipped_base_example_is_a_valid_atma_only_registry():
    from omni_core import registry
    reg = registry.load(registry.EXAMPLE_PATH)
    assert set(reg.domains) == {"atma"}
    assert set(reg.harnesses) == {"script"}
    assert not reg.jobs


def test_a_domain_may_declare_a_plugin_consumer_command(tmp_path):
    path = tmp_path / "registry.yaml"
    path.write_text(textwrap.dedent("""\
        version: 1
        harnesses: {script: {kind: script}}
        domains:
          atma: {workdir: /tmp/atma}
          music: {workdir: /tmp/music, consume: [bin/music, ingest], consume_env: [MUSIC_DATABASE_URL]}
        jobs: {}
    """))
    reg = load(path)
    assert reg.domains["music"].consume == ("bin/music", "ingest")
    assert reg.domains["music"].consume_env == ("MUSIC_DATABASE_URL",)
    assert reg.domains["atma"].consume is None


@pytest.mark.parametrize("domain, message", [
    ("music: {workdir: /tmp, consume: []}", "non-empty list"),
    ("music: {workdir: /tmp, consume: bin/music}", "non-empty list"),
    ("atma: {workdir: /tmp, consume: [bin/atma]}", "built in"),
    ("music: {workdir: /tmp, consume: [x], consume_env: [lower]}", "environment variable names"),
    ("music: {workdir: /tmp, consume_env: [MUSIC_DB]}", "needs `consume`"),
])
def test_bad_consumer_commands_are_rejected(tmp_path, domain, message):
    path = tmp_path / "registry.yaml"
    path.write_text("version: 1\nharnesses: {script: {kind: script}}\ndomains:\n  " + domain + "\njobs: {}\n")
    with pytest.raises(RegistryError, match=message):
        load(path)


def test_pi_harness_and_job_provider_field(tmp_path):
    path = tmp_path / "registry.yaml"
    path.write_text(textwrap.dedent("""\
        version: 1
        harnesses:
          script: {kind: script}
          pi: {kind: pi, bin: /bin/echo, provider: openrouter}
        domains:
          omni: {workdir: /tmp}
        jobs:
          j1: {domain: omni, harness: pi, prompt: "hi", model: "deepseek/deepseek-v4.1-flash-1214"}
          j2: {domain: omni, harness: pi, prompt: "hi", model: "m", provider: "deepseek"}
    """))
    reg = load(path)
    assert reg.harnesses["pi"].provider == "openrouter"
    assert reg.jobs["j1"].provider is None
    assert reg.jobs["j2"].provider == "deepseek"


@pytest.mark.parametrize("snippet, message", [
    ("harnesses:\n  script: {kind: script, provider: openrouter}\ndomains: {omni: {workdir: /tmp}}\njobs: {}", "script harness takes no provider"),
    ("harnesses:\n  pi: {kind: pi, bin: /bin/echo, provider: ''}\ndomains: {omni: {workdir: /tmp}}\njobs: {}", "non-empty string"),
    ("harnesses:\n  script: {kind: script}\ndomains: {omni: {workdir: /tmp}}\njobs:\n  a: {domain: omni, harness: script, command: [/bin/echo], provider: openrouter}", "script job takes no provider"),
    ("harnesses:\n  pi: {kind: pi, bin: /bin/echo}\ndomains: {omni: {workdir: /tmp}}\njobs:\n  a: {domain: omni, harness: pi, prompt: hi, provider: '  '}", "non-empty string"),
])
def test_invalid_provider_values_are_rejected(tmp_path, snippet, message):
    path = tmp_path / "registry.yaml"
    path.write_text("version: 1\n" + snippet + "\n")
    with pytest.raises(RegistryError, match=message):
        load(path)

"""Tests for resolve(spec, config, host)."""

from pathlib import Path

import pytest

from hpc_runner.core.array import ArrayRange
from hpc_runner.core.config import HPCConfig
from hpc_runner.core.dependency import Dependency
from hpc_runner.core.exceptions import ConfigError, NotSupportedError
from hpc_runner.core.resolve import combine_layers, module_name, modules_conflict, resolve
from hpc_runner.core.spec import JobSpec
from hpc_runner.core.units import Duration, Memory
from tests.fakes import make_host, make_job


def _config(defaults=None, tools=None, types=None) -> HPCConfig:
    return HPCConfig(defaults=defaults or {}, tools=tools or {}, types=types or {})


class TestBasics:
    def test_command_string_kept_raw(self):
        job = make_job("echo 'a b' | wc")
        assert job.command == "echo 'a b' | wc"

    def test_list_command_is_shell_quoted(self):
        """B3: list commands keep their quoting."""
        job = make_job(["bash", "-c", "echo hello world"])
        assert job.command == "bash -c 'echo hello world'"

    def test_list_command_keeps_its_words(self):
        job = make_job(["make", "-j${hpc.cpus}", "a b"])
        assert job.command_words == ("make", "-j${hpc.cpus}", "a b")
        assert job.command == "make '-j${hpc.cpus}' 'a b'"

    def test_string_command_has_no_words(self):
        job = make_job("make -j${hpc.cpus}")
        assert job.command_words is None
        assert job.command == "make -j${hpc.cpus}"

    @pytest.mark.parametrize(
        "command", ["echo ${hpc.nosuch}", ["echo", "-j${hpc.nosuch}"], ["echo", "${hpc.}"]]
    )
    def test_unknown_hpc_name_in_command(self, command):
        with pytest.raises(ConfigError) as info:
            make_job(command)
        name = "hpc." if command == ["echo", "${hpc.}"] else "hpc.nosuch"
        assert str(info.value) == (
            f"spec: command: unknown ${{{name}}}; valid names are ${{hpc.cpus}}, "
            "${hpc.job_id}, ${hpc.task_id}, ${hpc.tmpdir}, ${hpc.job_name}, ${hpc.host}"
        )

    def test_spec_values(self):
        job = make_job(cpu=4, mem="16G", time="2:00:00", queue="gpu", project="proj1")
        assert (job.cpu, job.mem, job.time, job.queue, job.project) == (
            4,
            Memory.parse("16G"),
            Duration(7200),
            "gpu",
            "proj1",
        )

    def test_package_defaults(self):
        job = make_job()
        assert job.inherit_env is True
        assert job.interactive is False
        assert job.cpu is None
        assert job.array is None

    def test_spec_list_modules(self):
        job = make_job("python script.py", modules=["python/3.11", "cuda/12.0"])
        assert job.modules == ("python/3.11", "cuda/12.0")

    def test_licenses_devices_features(self):
        licenses = {"xcelium": 1}
        job = make_job(licenses=licenses, devices={"gpu": 2}, features=["bigmem"])
        assert job.licenses == {"xcelium": 1}
        assert job.licenses is not licenses
        assert job.devices == {"gpu": 2}
        assert job.features == ("bigmem",)

    def test_none_requested_by_default(self):
        job = make_job()
        assert (job.licenses, job.devices, job.features) == ({}, {}, ())
        assert job.provenance["licenses"] == ()
        assert job.provenance["devices"] == ()
        assert job.provenance["features"] == ()

    @pytest.mark.parametrize("field", ["licenses", "devices"])
    @pytest.mark.parametrize("count", [0, -1, 1.5, "2", True, None])
    def test_count_must_be_a_whole_number_of_one_or_more(self, field, count):
        with pytest.raises(ConfigError, match=rf"spec: {field}\.x: expected a whole number"):
            make_job(**{field: {"x": count}})

    @pytest.mark.parametrize("field", ["licenses", "devices"])
    def test_empty_name_is_error(self, field):
        with pytest.raises(ConfigError, match=f"spec: {field}: '' is not a name"):
            make_job(**{field: {"": 1}})

    def test_scheduler_args(self):
        job = make_job(scheduler_args=["-l", "scratch=10G"])
        assert job.scheduler_args == ("-l", "scratch=10G")

    def test_dependencies_carried(self):
        job = make_job(dependencies=[Dependency("1")])
        assert job.dependencies == (Dependency("1"),)

    def test_array_parsed(self):
        job = make_job(array="1-10:2", interactive=False)
        assert job.array == ArrayRange(1, 10, 2)

    def test_interactive_array_is_not_supported(self):
        with pytest.raises(NotSupportedError, match="array"):
            make_job(array="1-10", interactive=True)

    def test_spec_is_not_mutated(self):
        spec = JobSpec("echo hi", modules=["a"])
        resolve(spec, HPCConfig(), make_host())
        assert spec.modules == ["a"]
        assert spec.name is None


class TestName:
    def test_generated_from_host_user(self):
        job = make_job("python script.py", host=make_host(user="bob"))
        assert job.name == "bob_python"
        assert job.provenance["name"] == "host"

    def test_skips_env_assignments_and_paths(self):
        job = make_job("FOO=1 /usr/bin/make all")
        assert job.name == "alice_make"

    def test_explicit(self):
        job = make_job(name="my_job")
        assert job.name == "my_job"
        assert job.provenance["name"] == "spec"

    def test_from_config(self):
        job = make_job(config=_config(defaults={"name": "cfg_name"}))
        assert job.name == "cfg_name"
        assert job.provenance["name"] == "defaults"


def _venv(root, name="venv"):
    """A directory that passes the bin/activate check."""
    venv = root / name
    (venv / "bin").mkdir(parents=True)
    (venv / "bin" / "activate").write_text("")
    return str(venv)


class TestVenv:
    """D4: unset captures VIRTUAL_ENV, a path is used, False is none."""

    def test_captured_from_host(self, tmp_path):
        venv = _venv(tmp_path)
        job = make_job(host=make_host(env={"VIRTUAL_ENV": venv}))
        assert job.venv == venv
        assert job.provenance["venv"] == "captured from VIRTUAL_ENV"

    def test_none_without_host_venv(self):
        job = make_job()
        assert job.venv is None
        assert job.provenance["venv"] == "package"

    def test_explicit_path(self, tmp_path):
        a, b = _venv(tmp_path, "a"), _venv(tmp_path, "b")
        job = make_job(venv=b, host=make_host(env={"VIRTUAL_ENV": a}))
        assert job.venv == b
        assert job.provenance["venv"] == "spec"

    def test_false_disables_capture(self, tmp_path):
        job = make_job(venv=False, host=make_host(env={"VIRTUAL_ENV": _venv(tmp_path)}))
        assert job.venv is None
        assert job.provenance["venv"] == "spec (disabled)"

    def test_config_beats_capture(self, tmp_path):
        cfg_venv = _venv(tmp_path, "cfg")
        job = make_job(
            "python x.py",
            config=_config(tools={"python": {"venv": cfg_venv}}),
            host=make_host(env={"VIRTUAL_ENV": _venv(tmp_path, "a")}),
        )
        assert job.venv == cfg_venv
        assert job.provenance["venv"] == "tools.python"

    def test_type_disables(self, tmp_path):
        cfg = _config(defaults={"venv": _venv(tmp_path)}, types={"lint": {"venv": False}})
        job = make_job("make lint", type="lint", config=cfg)
        assert job.venv is None
        assert job.provenance["venv"] == "types.lint (disabled)"

    def test_path_is_expanded(self, tmp_path):
        _venv(tmp_path, ".venv")
        job = make_job(venv="${PROJ}/.venv", host=make_host(env={"PROJ": str(tmp_path)}))
        assert job.venv == f"{tmp_path}/.venv"

    def test_missing_activate_is_error(self, tmp_path):
        with pytest.raises(ConfigError, match=r"has no bin/activate \(stale VIRTUAL_ENV\?\)"):
            make_job(venv=str(tmp_path / "gone"))

    def test_stale_captured_venv_is_error(self, tmp_path):
        host = make_host(env={"VIRTUAL_ENV": str(tmp_path / "gone")})
        with pytest.raises(ConfigError, match="captured from VIRTUAL_ENV has no bin/activate"):
            make_job(host=host)


class TestConfigLayers:
    def test_defaults_applied(self):
        job = make_job(config=_config(defaults={"cpu": 2, "mem": "8G", "queue": "batch"}))
        assert (job.cpu, job.mem, job.queue) == (2, Memory.parse("8G"), "batch")

    def test_tool_auto_detected(self):
        cfg = _config(tools={"python": {"cpu": 4, "modules": ["python/3.11"]}})
        job = make_job("python train.py", config=cfg)
        assert job.cpu == 4
        assert job.modules == ("python/3.11",)

    def test_tool_with_path_stripped(self):
        job = make_job("/usr/bin/python script.py", config=_config(tools={"python": {"cpu": 8}}))
        assert job.cpu == 8

    def test_type_config_applied(self):
        cfg = _config(types={"gpu": {"queue": "gpu.q", "devices": {"gpu": 1}}})
        job = make_job("python train.py", type="gpu", config=cfg)
        assert job.queue == "gpu.q"
        assert job.devices == {"gpu": 1}
        assert job.type == "gpu"

    def test_type_skips_tool_matching(self):
        cfg = _config(tools={"python": {"cpu": 99}}, types={"sim": {"cpu": 2}})
        job = make_job("python run.py", type="sim", config=cfg)
        assert job.cpu == 2

    def test_unknown_type_is_error(self):
        with pytest.raises(ConfigError, match="unknown job type 'nope'"):
            make_job(type="nope", config=_config(defaults={"cpu": 3}))

    def test_spec_overrides_config(self):
        job = make_job(cpu=16, mem="64G", config=_config(defaults={"cpu": 2, "mem": "4G"}))
        assert (job.cpu, job.mem) == (16, Memory.parse("64G"))

    def test_config_overrides_package_defaults(self):
        cfg = _config(defaults={"inherit_env": False})
        job = make_job(config=cfg)
        assert job.inherit_env is False

    def test_config_command_key_ignored(self):
        job = make_job("echo real", config=_config(defaults={"command": "nope", "cpu": 2}))
        assert job.command == "echo real"
        assert job.cpu == 2

    def test_unknown_tool_gets_defaults_only(self):
        cfg = _config(defaults={"cpu": 1}, tools={"python": {"cpu": 8}})
        assert make_job("unknown_tool arg1", config=cfg).cpu == 1

    def test_tool_option_specialisation(self):
        cfg = _config(tools={"make": {"cpu": 2, "options": {"sim": {"cpu": 8}}}})
        job = make_job("make sim", config=cfg)
        assert job.cpu == 8
        assert job.provenance["cpu"] == "tools.make.options.sim"

    def test_licenses_from_config(self):
        cfg = _config(defaults={"licenses": {"xcelium": 1}})
        job = make_job(config=cfg)
        assert job.licenses == {"xcelium": 1}
        assert job.provenance["licenses"] == ((("xcelium", 1), "defaults"),)

    @pytest.mark.parametrize("field", ["licenses", "devices"])
    def test_spec_name_replaces_the_same_name_from_config(self, field):
        cfg = _config(defaults={field: {"a": 1, "b": 1}}, types={"t": {field: {"b": 2}}})
        job = make_job(type="t", config=cfg, **{field: {"a": 4, "c": 1}})
        assert getattr(job, field) == {"a": 4, "b": 2, "c": 1}
        assert job.provenance[field] == (
            (("a", 4), "spec"),
            (("b", 2), "types.t"),
            (("c", 1), "spec"),
        )

    def test_interactive_never_from_config(self):
        """interactive is per invocation; the schema rejects it and resolve ignores it."""
        cfg = _config(tools={"xterm": {"interactive": True}})
        assert make_job("xterm", config=cfg).interactive is False
        assert make_job("xterm", config=cfg, interactive=True).interactive is True

    def test_array_never_from_config(self):
        """array is per invocation; the schema rejects it and resolve ignores it."""
        cfg = _config(types={"sweep": {"array": "1-4"}})
        assert make_job(type="sweep", config=cfg).array is None

    def test_env_unset_from_config(self):
        cfg = _config(defaults={"env_unset": ["https_proxy"]})
        assert make_job(config=cfg).env_unset == ("https_proxy",)


class TestProvenance:
    def test_layers_recorded(self):
        cfg = _config(
            defaults={"cpu": 1, "mem": "4G"},
            tools={"python": {"cpu": 4}},
        )
        job = make_job("python x.py", config=cfg, queue="q")
        assert job.provenance["cpu"] == "tools.python"
        assert job.provenance["mem"] == "defaults"
        assert job.provenance["queue"] == "spec"
        assert job.provenance["inherit_env"] == "package"
        assert job.provenance["time"] == "package"
        assert job.provenance["command"] == "spec"

    def test_type_layer_name(self):
        job = make_job(type="gpu", config=_config(types={"gpu": {"queue": "g"}}))
        assert job.provenance["queue"] == "types.gpu"

    def test_every_field_recorded(self):
        import dataclasses

        from hpc_runner.core.job import Job

        job = make_job()
        fields = {f.name for f in dataclasses.fields(Job)} - {"provenance"}
        assert fields <= set(job.provenance)


def _chain(field: str, values: list) -> tuple[HPCConfig, object]:
    """*field* set to one of four *values* in defaults, a tool, a type and the spec."""
    defaults, tool, type_, spec = values
    cfg = _config(
        defaults={field: defaults},
        tools={"sim": {field: tool}},
        types={"regress": {"tools": ["sim"], field: type_}},
    )
    return cfg, spec


class TestKeysThatAdd:
    """modules, licenses and devices add up: defaults, tool, type, spec."""

    def test_modules_append_and_keep_the_first_of_a_duplicate(self):
        cfg, spec = _chain(
            "modules", [["site/1", "gcc/12"], ["xcelium/23"], ["gcc/12", "cov/2"], ["dbg/1"]]
        )
        job = make_job(type="regress", config=cfg, modules=spec)
        assert job.modules == ("site/1", "gcc/12", "xcelium/23", "cov/2", "dbg/1")
        assert job.provenance["modules"] == (
            ("site/1", "defaults"),
            ("gcc/12", "defaults"),
            ("xcelium/23", "tools.sim"),
            ("cov/2", "types.regress"),
            ("dbg/1", "spec"),
        )

    @pytest.mark.parametrize("field", ["licenses", "devices"])
    def test_counts_add_by_name_and_the_later_count_wins(self, field):
        cfg, spec = _chain(field, [{"a": 1, "b": 1}, {"c": 1}, {"b": 2, "d": 1}, {"a": 4, "e": 1}])
        job = make_job(type="regress", config=cfg, **{field: spec})
        assert getattr(job, field) == {"a": 4, "b": 2, "c": 1, "d": 1, "e": 1}
        assert job.provenance[field] == (
            (("a", 4), "spec"),
            (("b", 2), "types.regress"),
            (("c", 1), "tools.sim"),
            (("d", 1), "types.regress"),
            (("e", 1), "spec"),
        )

    def test_a_type_with_two_tools_gets_both_tools_modules_and_licences(self):
        cfg = _config(
            tools={
                "xrun": {"modules": ["xcelium/23"], "licenses": {"xcelium": 1}},
                "slang": {"modules": ["slang/0.9"], "licenses": {"slang": 2}},
            },
            types={"lint": {"tools": ["xrun", "slang"]}},
        )
        job = make_job("make lint", type="lint", config=cfg)
        assert job.modules == ("xcelium/23", "slang/0.9")
        assert job.licenses == {"xcelium": 1, "slang": 2}

    @pytest.mark.parametrize(
        ("field", "start", "empty"),
        [("modules", ["a", "b"], []), ("licenses", {"a": 1}, {}), ("devices", {"a": 1}, {})],
    )
    def test_an_empty_value_adds_nothing_and_drops_nothing(self, field, start, empty):
        cfg = _config(defaults={field: start}, types={"t": {field: empty}})
        job = make_job(type="t", config=cfg, **{field: empty})
        assert getattr(job, field) == (tuple(start) if field == "modules" else start)

    def test_config_modules_kept_without_spec(self):
        job = make_job(config=_config(defaults={"modules": ["a", "b"]}))
        assert job.modules == ("a", "b")


class TestModuleVersions:
    """A module replaces an earlier one of the same name, as a modulefile
    ``conflict`` would."""

    @pytest.mark.parametrize(
        ("module", "name"),
        [
            ("xcelium/23.09", ("xcelium",)),
            ("eda/cadence/xcelium/23.09", ("eda", "cadence", "xcelium")),
            ("slang", ("slang",)),
            ("python/v3.11", ("python",)),
            ("site/tools", ("site", "tools")),
            ("gcc-arm/10", ("gcc-arm",)),
        ],
    )
    def test_name_drops_a_trailing_version(self, module, name):
        assert module_name(module) == name

    @pytest.mark.parametrize(
        ("a", "b", "expected"),
        [
            ("xcelium/24.03", "xcelium/23.09", True),
            ("xcelium/24.03", "eda/xcelium/23.09", True),
            ("eda/xcelium/24.03", "xcelium/23.09", True),
            ("slang", "slang/0.9", True),
            ("gcc/12", "gcc-arm/10", False),
            ("eda/x/1", "other/x/2", False),
            ("site/tools", "site/1", False),
        ],
    )
    def test_conflict_matches_whole_names_right_to_left(self, a, b, expected):
        assert modules_conflict(a, b) is expected

    def test_a_type_replaces_a_tools_version_in_place(self):
        cfg = _config(
            tools={"slang": {"modules": ["gcc/12", "slang/0.9", "cov/1"]}},
            types={"lint": {"tools": ["slang"], "modules": ["slang/1.0"]}},
        )
        job = make_job("make lint", type="lint", config=cfg)
        assert job.modules == ("gcc/12", "slang/1.0", "cov/1")
        assert job.provenance["modules"] == (
            ("gcc/12", "tools.slang"),
            ("slang/1.0", "types.lint"),
            ("cov/1", "tools.slang"),
        )

    def test_the_spec_replaces_a_configs_version(self):
        cfg = _config(defaults={"modules": ["eda/xcelium/23.09"]})
        job = make_job(config=cfg, modules=["xcelium/24.03"])
        assert job.modules == ("xcelium/24.03",)

    def test_the_comparison_is_on_expanded_values(self):
        cfg = _config(
            defaults={"modules": ["xcelium/23.09"]}, tools={"xrun": {"modules": ["xcelium/$XV"]}}
        )
        job = make_job("xrun", config=cfg, host=make_host(env={"XV": "24.03"}))
        assert job.modules == ("xcelium/24.03",)

    def test_two_versions_in_one_layer_is_an_error(self):
        cfg = _config(tools={"xrun": {"modules": ["xcelium/23.09", "xcelium/24.03"]}})
        with pytest.raises(ConfigError, match=r"tools\.xrun.*'xcelium/24\.03'.*'xcelium/23\.09'"):
            make_job("xrun", config=cfg)

    def test_combine_layers_replaces_a_version(self):
        merged = combine_layers(
            {"modules": ["a/1", "xcelium/23.09"]}, {"modules": ["xcelium/24.03"]}
        )
        assert merged["modules"] == ["a/1", "xcelium/24.03"]


class TestKeysThatOverride:
    """Every other key: the last layer that sets it supplies the whole value."""

    @pytest.mark.parametrize(
        ("field", "values", "expected"),
        [
            ("env_unset", [["http_proxy"], ["https_proxy"]], ("https_proxy",)),
            ("env_prepend", [{"PATH": "/a"}, {"LD": "/b"}], {"LD": "/b"}),
            ("env_append", [{"PATH": "/a"}, {"LD": "/b"}], {"LD": "/b"}),
        ],
    )
    def test_each_later_layer_replaces_the_whole_value(self, field, values, expected):
        first, second = values
        tool = _config(defaults={field: first}, tools={"sim": {field: second}})
        job = make_job("sim", config=tool)
        assert (getattr(job, field), job.provenance[field]) == (expected, "tools.sim")

        type_ = _config(
            defaults={field: second},
            tools={"sim": {field: second}},
            types={"t": {"tools": ["sim"], field: first}},
        )
        job = make_job(type="t", config=type_, **{field: second})
        assert (getattr(job, field), job.provenance[field]) == (expected, "spec")

    def test_additive_keys_combine_across_layers(self):
        cfg = _config(
            defaults={
                "features": ["bigmem"],
                "env_vars": {"A": "1", "B": "2"},
                "scheduler_args": ["-p", "-500"],
            },
            tools={
                "sim": {
                    "features": ["avx2", "bigmem"],
                    "env_vars": {"B": "20", "C": "3"},
                    "scheduler_args": ["-l", "gpu=1"],
                }
            },
        )
        job = make_job(
            "sim",
            config=cfg,
            features=["fast"],
            env_vars={"D": "4"},
            scheduler_args=["-l", "scratch=10G"],
        )
        assert job.features == ("bigmem", "avx2", "fast")
        assert job.provenance["features"] == (
            ("bigmem", "defaults"),
            ("avx2", "tools.sim"),
            ("fast", "spec"),
        )
        assert job.env_vars == {"A": "1", "B": "20", "C": "3", "D": "4"}
        assert job.provenance["env_vars"] == (
            (("A", "1"), "defaults"),
            (("B", "20"), "tools.sim"),
            (("C", "3"), "tools.sim"),
            (("D", "4"), "spec"),
        )
        assert job.scheduler_args == ("-p", "-500", "-l", "gpu=1", "-l", "scratch=10G")
        assert job.provenance["scheduler_args"] == (
            ("-p", "defaults"),
            ("-500", "defaults"),
            ("-l", "tools.sim"),
            ("gpu=1", "tools.sim"),
            ("-l", "spec"),
            ("scratch=10G", "spec"),
        )

    def test_a_layer_that_does_not_set_the_key_inherits_it(self):
        cfg = _config(
            defaults={"features": ["bigmem"], "env_vars": {"A": "1"}},
            tools={"sim": {"cpu": 2}},
        )
        job = make_job("sim", config=cfg, queue="q")
        assert (job.features, job.provenance["features"]) == (
            ("bigmem",),
            (("bigmem", "defaults"),),
        )
        assert (job.env_vars, job.provenance["env_vars"]) == (
            {"A": "1"},
            ((("A", "1"), "defaults"),),
        )

    @pytest.mark.parametrize(
        ("field", "start", "empty", "expected"),
        [
            ("env_unset", ["http_proxy"], [], ()),
            ("env_prepend", {"PATH": "/a"}, {}, {}),
            ("env_append", {"PATH": "/a"}, {}, {}),
        ],
    )
    def test_an_empty_value_clears(self, field, start, empty, expected):
        cfg = _config(defaults={field: start}, types={"t": {field: empty}})
        job = make_job(type="t", config=cfg)
        assert (getattr(job, field), job.provenance[field]) == (expected, "types.t")
        job = make_job(config=_config(defaults={field: start}), **{field: empty})
        assert (getattr(job, field), job.provenance[field]) == (expected, "spec")

    def test_env_passthrough_is_replaced_and_cleared(self):
        cfg = _config(defaults={"env_passthrough": ["DISPLAY"]})
        host = make_host(env={"LM_LICENSE_FILE": "1@lic"})
        job = make_job(
            config=cfg, inherit_env=False, env_passthrough=["LM_LICENSE_FILE"], host=host
        )
        assert job.env_passthrough == {"LM_LICENSE_FILE": "1@lic"}
        assert job.provenance["env_passthrough"] == (("LM_LICENSE_FILE", "spec"),)
        job = make_job(config=cfg, inherit_env=False, env_passthrough=[])
        assert (job.env_passthrough, job.provenance["env_passthrough"]) == ({}, ())

    def test_a_replaced_value_is_never_expanded(self):
        """$VAR in a value a later layer replaced is not an error."""
        cfg = _config(
            defaults={"env_prepend": {"PATH": "$TEST_UNSET_REPLACED"}},
            types={"t": {"env_prepend": {"LD": "/b"}}},
        )
        assert make_job(type="t", config=cfg).env_prepend == {"LD": "/b"}

    def test_scheduler_args_keep_repeated_flags(self):
        job = make_job(scheduler_args=["-l", "b=2", "-l", "c=3"])
        assert job.scheduler_args == ("-l", "b=2", "-l", "c=3")


class TestModulePaths:
    """modules_path and modules_path_append: [defaults], or the spec."""

    @pytest.mark.parametrize("field", ["modules_path", "modules_path_append"])
    def test_from_defaults(self, field):
        job = make_job(config=_config(defaults={field: ["/site/mf"]}))
        assert (getattr(job, field), job.provenance[field]) == (("/site/mf",), "defaults")

    @pytest.mark.parametrize("field", ["modules_path", "modules_path_append"])
    def test_a_spec_value_replaces_the_defaults_one(self, field):
        cfg = _config(defaults={field: ["/site/mf", "/site/more"]})
        job = make_job(config=cfg, **{field: ["/mine"]})
        assert (getattr(job, field), job.provenance[field]) == (("/mine",), "spec")

    @pytest.mark.parametrize("field", ["modules_path", "modules_path_append"])
    @pytest.mark.parametrize(
        ("section", "layer"),
        [
            ("tools", "tools.sim"),
            ("options", "tools.sim.options.-gui"),
            ("types", "types.sim"),
        ],
    )
    def test_refused_in_a_tool_and_in_a_type(self, field, section, layer):
        entry = {field: ["/proj/mf"]}
        cfg = {
            "tools": _config(tools={"sim": entry}),
            "options": _config(tools={"sim": {"options": {"-gui": entry}}}),
            "types": _config(types={"sim": entry}),
        }[section]
        with pytest.raises(ConfigError) as err:
            make_job("sim -gui", type="sim" if section == "types" else None, config=cfg)
        assert str(err.value) == f"[{layer}] {field}: unknown key"


class TestCombineLayers:
    """One section held by the project file and the local file."""

    def test_adding_keys_add_and_every_other_key_is_the_later_one(self):
        earlier = {
            "cpu": 2,
            "mem": "4G",
            "modules": ["a", "b"],
            "licenses": {"x": 1, "y": 1},
            "devices": {"gpu": 1},
            "features": ["bigmem"],
            "env_vars": {"A": "1"},
            "scheduler_args": ["-p", "-500"],
        }
        later = {
            "cpu": 4,
            "modules": ["b", "c"],
            "licenses": {"x": 2},
            "devices": {},
            "features": [],
            "env_vars": {"B": "2"},
            "scheduler_args": ["-l", "gpu=1"],
        }
        assert combine_layers(earlier, later) == {
            "cpu": 4,
            "mem": "4G",
            "modules": ["a", "b", "c"],
            "licenses": {"x": 2, "y": 1},
            "devices": {"gpu": 1},
            "features": ["bigmem"],
            "env_vars": {"A": "1", "B": "2"},
            "scheduler_args": ["-p", "-500", "-l", "gpu=1"],
        }
        assert earlier["modules"] == ["a", "b"] and earlier["licenses"] == {"x": 1, "y": 1}


class TestTypeComposition:
    """D2: types compose from tools; the chain is fixed."""

    CFG = _config(
        defaults={"cpu": 1, "modules": ["site/1"]},
        tools={
            "xrun": {
                "modules": ["xcelium/23"],
                "licenses": {"xcelium_lic": 1},
                "options": {"-gui": {"queue": "gui.q"}},
            },
            "slang": {"modules": ["slang/0.9"], "mem": "8G"},
            "python": {"modules": ["python/3.11"], "cpu": 4},
        },
        types={"lint": {"tools": ["xrun", "slang"], "cpu": 2}},
    )

    def test_chain_without_type(self):
        names = [n for n, _ in self.CFG.layers_for(JobSpec("xrun -gui top.f"))]
        assert names == ["defaults", "tools.xrun", "tools.xrun.options.-gui"]

    def test_chain_with_type(self):
        names = [n for n, _ in self.CFG.layers_for(JobSpec("python x.py", type="lint"))]
        assert names == ["defaults", "tools.xrun", "tools.slang", "types.lint"]

    def test_type_pulls_in_tools_in_order(self):
        job = make_job("make lint", type="lint", config=self.CFG)
        assert job.modules == ("site/1", "xcelium/23", "slang/0.9")
        assert job.provenance["modules"] == (
            ("site/1", "defaults"),
            ("xcelium/23", "tools.xrun"),
            ("slang/0.9", "tools.slang"),
        )
        assert (job.cpu, job.provenance["cpu"]) == (2, "types.lint")
        assert (job.mem, job.provenance["mem"]) == (Memory.parse("8G"), "tools.slang")
        assert (dict(job.licenses), job.provenance["licenses"]) == (
            {"xcelium_lic": 1},
            ((("xcelium_lic", 1), "tools.xrun"),),
        )

    def test_type_ignores_argv_tool(self):
        job = make_job("python x.py", type="lint", config=self.CFG)
        assert "python/3.11" not in job.modules
        assert job.cpu == 2

    def test_type_does_not_apply_tool_options(self):
        job = make_job("xrun -gui top.f", type="lint", config=self.CFG)
        assert job.queue is None

    def test_without_type_options_applied(self):
        job = make_job("xrun -gui top.f", config=self.CFG)
        assert (job.queue, job.provenance["queue"]) == ("gui.q", "tools.xrun.options.-gui")
        assert job.provenance["modules"] == (("site/1", "defaults"), ("xcelium/23", "tools.xrun"))

    def test_spec_is_the_last_layer(self):
        job = make_job("x", type="lint", config=self.CFG, cpu=8, modules=["extra/1"])
        assert job.provenance["cpu"] == "spec"
        assert job.provenance["modules"][-1] == ("extra/1", "spec")

    def test_type_with_unknown_tool(self):
        cfg = _config(types={"t": {"tools": ["missing"]}})
        with pytest.raises(ConfigError, match=r"\[types.t\] tools: no tool 'missing'"):
            make_job(type="t", config=cfg)


class TestEnvVarExpansion:
    """D5: $VAR in env_* values is resolved from host.env; undefined is an error."""

    def _job(self, field, value, env):
        return make_job(config=_config(defaults={field: value}), host=make_host(env=env))

    def test_env_vars_expanded(self):
        job = self._job("env_vars", {"MY_HOME": "$TEST_HPC_VAR"}, {"TEST_HPC_VAR": "/p"})
        assert job.env_vars["MY_HOME"] == "/p"

    def test_braced_syntax(self):
        job = self._job("env_vars", {"H": "${TEST_HPC_VAR}/sub"}, {"TEST_HPC_VAR": "/p"})
        assert job.env_vars["H"] == "/p/sub"

    def test_undefined_is_error(self):
        with pytest.raises(ConfigError, match=r"defaults: env_vars.H: undefined variable \$UNDEF"):
            self._job("env_vars", {"H": "$UNDEF_XYZ"}, {})

    def test_braced_undefined_is_error(self):
        with pytest.raises(ConfigError, match=r"undefined variable \$UNDEF_XYZ"):
            self._job("env_vars", {"H": "${UNDEF_XYZ}"}, {})

    def test_env_prepend_expanded(self):
        job = self._job("env_prepend", {"PATH": "$T/bin"}, {"T": "/tools"})
        assert job.env_prepend["PATH"] == "/tools/bin"

    def test_env_append_expanded(self):
        job = self._job("env_append", {"PYTHONPATH": "$T/lib"}, {"T": "/tools"})
        assert job.env_append["PYTHONPATH"] == "/tools/lib"

    def test_plain_values_unchanged(self):
        job = self._job("env_vars", {"FOO": "/a/plain/path", "BAR": "literal"}, {})
        assert dict(job.env_vars) == {"FOO": "/a/plain/path", "BAR": "literal"}

    def test_multiple_vars_in_one_value(self):
        job = self._job("env_vars", {"C": "$TEST_A/$TEST_B"}, {"TEST_A": "foo", "TEST_B": "bar"})
        assert job.env_vars["C"] == "foo/bar"

    def test_dollar_dollar_is_literal(self):
        job = self._job("env_vars", {"M": "$$HOME"}, {"HOME": "/home/a"})
        assert job.env_vars["M"] == "$HOME"

    def test_hpc_runtime_kept(self):
        job = self._job("env_vars", {"MAKEFLAGS": "-j${hpc.cpus}"}, {})
        assert job.env_vars["MAKEFLAGS"] == "-j${hpc.cpus}"

    def test_runtime_variable_hint(self):
        with pytest.raises(ConfigError, match=r"did you mean \$\{hpc.cpus\}\?"):
            self._job("env_vars", {"MAKEFLAGS": "-j$NSLOTS"}, {})

    def test_not_read_from_process_environment(self, monkeypatch):
        monkeypatch.setenv("TEST_HPC_PROCESS_ONLY", "leak")
        with pytest.raises(ConfigError, match="TEST_HPC_PROCESS_ONLY"):
            self._job("env_vars", {"X": "$TEST_HPC_PROCESS_ONLY"}, {})

    def test_resolver_variables(self):
        host = make_host(cwd=Path("/work/proj"), user="bob")
        job = make_job(env_vars={"A": "${CWD}:${USER}"}, host=host)
        assert job.env_vars["A"] == "/work/proj:bob"

    def test_resolver_variable_beats_host_env(self):
        host = make_host(env={"USER": "root"}, user="bob")
        assert make_job(env_vars={"U": "$USER"}, host=host).env_vars["U"] == "bob"

    def test_config_dir_in_spec_is_error(self):
        with pytest.raises(ConfigError, match=r"only defined for values set in a config file"):
            make_job(env_vars={"P": "${CONFIG_DIR}/bin"})

    def test_git_root(self, tmp_path):
        (tmp_path / ".git").mkdir()
        (tmp_path / "sub").mkdir()
        job = make_job(env_vars={"R": "${GIT_ROOT}"}, host=make_host(cwd=tmp_path / "sub"))
        assert job.env_vars["R"] == str(tmp_path.resolve())

    def test_git_root_outside_repo_is_error(self, tmp_path):
        with pytest.raises(ConfigError, match="not inside a git repository"):
            make_job(env_vars={"R": "${GIT_ROOT}"}, host=make_host(cwd=tmp_path))


class TestExpandedFields:
    """D5.4: every string that reaches the script or the scheduler is expanded."""

    ENV = {"V": "val"}

    @pytest.mark.parametrize("field", ["name", "queue", "project", "stdout", "stderr", "workdir"])
    def test_scalar(self, field):
        job = make_job(host=make_host(env=self.ENV), **{field: "x-$V"})
        expected = "/work/x-val" if field == "workdir" else "x-val"
        assert getattr(job, field) == expected

    def test_mem_time_expanded_then_parsed(self):
        job = make_job(host=make_host(env={"M": "16", "T": "4"}), mem="${M}G", time="${T}h")
        assert (job.mem, job.time) == (Memory.parse("16G"), Duration(4 * 3600))

    def test_modules(self):
        job = make_job(host=make_host(env=self.ENV), modules=["x/$V"])
        assert job.modules == ("x/val",)
        assert job.provenance["modules"] == (("x/val", "spec"),)

    @pytest.mark.parametrize("field", ["modules_path", "modules_path_append"])
    def test_module_paths(self, field):
        job = make_job(host=make_host(env=self.ENV), **{field: ["x/$V"]})
        assert (getattr(job, field), job.provenance[field]) == (("x/val",), "spec")

    @pytest.mark.parametrize("field", ["env_vars", "env_prepend", "env_append"])
    def test_env_dicts(self, field):
        job = make_job(host=make_host(env=self.ENV), **{field: {"K": "$V"}})
        assert getattr(job, field) == {"K": "val"}

    def test_scheduler_args(self):
        job = make_job(host=make_host(env=self.ENV), scheduler_args=["-l", "x=$V"])
        assert job.scheduler_args == ("-l", "x=val")
        assert job.provenance["scheduler_args"] == (("-l", "spec"), ("x=val", "spec"))

    def test_command_not_expanded(self):
        job = make_job("echo $V", host=make_host(env=self.ENV))
        assert job.command == "echo $V"

    def test_undefined_variable_in_command_is_the_shells(self):
        job = make_job(["echo", "$NOT_SET", "${NOT_SET}", "$$", "${a:-b}"])
        assert job.command_words == ("echo", "$NOT_SET", "${NOT_SET}", "$$", "${a:-b}")

    def test_env_unset_names_not_expanded(self):
        assert make_job(env_unset=["http_proxy"]).env_unset == ("http_proxy",)

    def test_error_names_the_layer(self):
        with pytest.raises(ConfigError, match=r"^types.t: queue: undefined variable \$NOPE"):
            make_job(type="t", config=_config(types={"t": {"queue": "$NOPE"}}))


class TestEnvConflicts:
    def test_same_key_set_and_prepend_in_spec_is_error(self):
        with pytest.raises(ConfigError, match="PATH is both set"):
            make_job(env_vars={"PATH": "/a"}, env_prepend={"PATH": "/b"})

    def test_across_layers_allowed(self):
        cfg = _config(defaults={"env_prepend": {"PATH": "/b"}})
        job = make_job(config=cfg, env_vars={"PATH": "/a"})
        assert (job.env_vars["PATH"], job.env_prepend["PATH"]) == ("/a", "/b")

    def test_spec_env_name_validated(self):
        with pytest.raises(ConfigError, match="not a valid environment variable name"):
            make_job(env_vars={"A B": "x"})

    def test_spec_env_unset_name_validated(self):
        with pytest.raises(ConfigError, match="not a valid environment variable name"):
            make_job(env_unset=["a;rm"])


class TestEnvPassthrough:
    """D3: inherit_env = false passes only the named submit-host variables."""

    def test_resolved_from_host(self):
        host = make_host(env={"DISPLAY": ":0", "OTHER": "x"})
        job = make_job(inherit_env=False, env_passthrough=["DISPLAY"], host=host)
        assert job.env_passthrough == {"DISPLAY": ":0"}
        assert job.provenance["env_passthrough"] == (("DISPLAY", "spec"),)

    def test_missing_is_error(self):
        with pytest.raises(ConfigError, match="defaults: env_passthrough: DISPLAY is not set"):
            make_job(
                inherit_env=False,
                config=_config(defaults={"env_passthrough": ["DISPLAY"]}),
            )

    def test_ignored_with_inherit_env(self):
        job = make_job(env_passthrough=["DISPLAY"])  # not on the host: no error
        assert job.inherit_env is True
        assert job.env_passthrough == {}
        assert job.provenance["env_passthrough"] == (("DISPLAY", "spec"),)


class TestModuleExpansion:
    """$VAR in modules / modules_path is expanded from host.env and validated."""

    def test_modules_expanded(self):
        cfg = _config(types={"xrun": {"modules": ["$TEST_XCELIUM_MODULE", "vipcat/11.30"]}})
        host = make_host(env={"TEST_XCELIUM_MODULE": "xcelium/26.03.006"})
        job = make_job("xrun -f top.f", type="xrun", config=cfg, host=host)
        assert job.modules == ("xcelium/26.03.006", "vipcat/11.30")

    def test_braced_syntax(self):
        cfg = _config(defaults={"modules": ["xcelium/${TEST_XCELIUM_VER}"]})
        job = make_job(config=cfg, host=make_host(env={"TEST_XCELIUM_VER": "26.03.006"}))
        assert job.modules == ("xcelium/26.03.006",)

    def test_modules_path_expanded(self):
        cfg = _config(defaults={"modules_path": ["$TEST_MODULEFILES"]})
        job = make_job(config=cfg, host=make_host(env={"TEST_MODULEFILES": "/site/mf"}))
        assert job.modules_path == ("/site/mf",)

    def test_plain_names_unchanged(self):
        job = make_job(config=_config(defaults={"modules": ["python/3.13.3", "uv/0.7.18"]}))
        assert job.modules == ("python/3.13.3", "uv/0.7.18")

    def test_undefined_variable_raises(self):
        cfg = _config(types={"xrun": {"modules": ["$TEST_UNSET_VIPCAT_MODULE"]}})
        with pytest.raises(ConfigError, match=r"\$TEST_UNSET_VIPCAT_MODULE"):
            make_job("xrun", type="xrun", config=cfg)

    def test_empty_variable_raises(self):
        cfg = _config(types={"xrun": {"modules": ["$TEST_EMPTY_MODULE"]}})
        with pytest.raises(ConfigError, match="empty"):
            make_job("xrun", type="xrun", config=cfg, host=make_host(env={"TEST_EMPTY_MODULE": ""}))

    def test_error_reports_original_entry_and_key(self):
        cfg = _config(defaults={"modules_path": ["$TEST_UNSET_MODULE_PATH"]})
        with pytest.raises(ConfigError) as excinfo:
            make_job(config=cfg)
        msg = str(excinfo.value)
        assert "modules_path" in msg
        assert "'$TEST_UNSET_MODULE_PATH'" in msg

    def test_spec_modules_expanded(self):
        job = make_job(
            modules=["$TEST_KW_MODULE"], host=make_host(env={"TEST_KW_MODULE": "cuda/12"})
        )
        assert job.modules == ("cuda/12",)

    def test_modules_path_append_expanded(self):
        host = make_host(env={"TEST_LOCAL_MODULEFILES": "/home/me/mf"})
        job = make_job(modules_path_append=["$TEST_LOCAL_MODULEFILES"], host=host)
        assert job.modules_path_append == ("/home/me/mf",)

    def test_modules_path_append_undefined_raises(self):
        with pytest.raises(ConfigError, match="modules_path_append"):
            make_job(modules_path_append=["$TEST_UNSET_APPEND_PATH"])


class TestOutputPaths:
    """D9: the default output pattern, and what an output path may use."""

    def test_default_stdout_pattern(self):
        job = make_job()
        assert job.stdout == "${hpc.job_name}.${hpc.job_id}.out"
        assert job.provenance["stdout"] == "package"
        assert job.stderr is None
        assert job.merge_output is True

    def test_config_stdout_wins(self):
        job = make_job(config=_config(defaults={"stdout": "logs/${hpc.job_id}.log"}))
        assert (job.stdout, job.provenance["stdout"]) == ("logs/${hpc.job_id}.log", "defaults")

    @pytest.mark.parametrize("field", ["stdout", "stderr"])
    @pytest.mark.parametrize("name", ["cpus", "tmpdir"])
    def test_runtime_only_values_rejected(self, field, name):
        with pytest.raises(
            ConfigError, match=rf"spec: {field}: \$\{{hpc.{name}\}} is not available in output"
        ):
            make_job(**{field: f"out.${{hpc.{name}}}"})

    def test_config_layer_named_in_error(self):
        config = _config(tools={"make": {"stdout": "make.${hpc.cpus}.out"}})
        with pytest.raises(ConfigError, match=r"^tools.make: stdout:"):
            make_job("make all", config=config)

    @pytest.mark.parametrize("name", ["job_name", "job_id", "task_id", "host"])
    def test_path_values_allowed(self, name):
        pattern = f"logs/o.${{hpc.{name}}}"
        assert make_job(stdout=pattern).stdout == pattern

    @pytest.mark.parametrize("field", ["stdout", "stderr"])
    @pytest.mark.parametrize("name", ["job_name", "job_id", "task_id", "host"])
    def test_runtime_value_in_directory_rejected(self, field, name):
        with pytest.raises(
            ConfigError,
            match=rf"spec: {field}: the directory part of {field} cannot depend on "
            r"\$\{hpc\.\*\}; SGE discards output to a missing directory",
        ):
            make_job(**{field: f"logs/${{hpc.{name}}}/x.out"})

    @pytest.mark.parametrize(
        ("field", "hint"),
        [("stdout", "omit the key to use the default"), ("stderr", "omit the key to merge")],
    )
    def test_empty_rejected(self, field, hint):
        with pytest.raises(ConfigError, match=rf"^spec: {field}: empty; {hint}"):
            make_job(**{field: ""})

    def test_empty_after_expansion_rejected(self):
        config = _config(defaults={"stdout": "${OUT}"})
        with pytest.raises(ConfigError, match=r"^defaults: stdout: empty"):
            make_job(config=config, host=make_host(env={"OUT": ""}))


class TestWorkdir:
    def test_defaults_to_host_cwd(self):
        job = make_job(host=make_host(cwd=Path("/work/proj")))
        assert (job.workdir, job.provenance["workdir"]) == ("/work/proj", "host")

    def test_relative_made_absolute(self):
        job = make_job(host=make_host(cwd=Path("/work/proj")), workdir="sub/../run")
        assert (job.workdir, job.provenance["workdir"]) == ("/work/proj/run", "spec")

    def test_absolute_kept(self):
        assert make_job(workdir="/scratch/x").workdir == "/scratch/x"


class TestUnits:
    """D10: mem and time are parsed after expansion."""

    def test_spec_accepts_value_types(self):
        job = make_job(mem=Memory.parse("2G"), time=Duration(60))
        assert (job.mem, job.time) == (Memory.parse("2G"), Duration(60))

    def test_unset_is_none(self):
        job = make_job()
        assert (job.mem, job.time) == (None, None)

    def test_mem_parse_error_names_layer(self):
        config = _config(tools={"sim": {"mem": "${M}"}})
        with pytest.raises(ConfigError, match=r"^tools.sim: mem: invalid memory 'lots'"):
            make_job("sim", config=config, host=make_host(env={"M": "lots"}))

    def test_time_parse_error_names_layer(self):
        with pytest.raises(ConfigError, match=r"^spec: time: .*ambiguous: use 90s or 90m"):
            make_job(time="90")

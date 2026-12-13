"""Tests for Runner, the high-level Python API."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from hpc_runner import (
    DependencyType,
    Host,
    HPCConfig,
    JobInfo,
    JobResult,
    JobSpec,
    JobStatus,
    Runner,
)


def _host(tmp_path: Path) -> Host:
    return Host(env={"PATH": "/usr/bin"}, cwd=tmp_path, user="alice")


def _config(tmp_path: Path) -> HPCConfig:
    stub = tmp_path / "modules.sh"
    stub.write_text("module() { :; }\n")
    return HPCConfig(
        scheduler="local",
        module_init_script=str(stub),
        defaults={"cpu": 2},
    )


class TestRunner:
    def test_submit_and_wait_local(self, tmp_path: Path):
        hpc = Runner(config=_config(tmp_path), host=_host(tmp_path))
        result = hpc.submit("echo hello from runner")
        assert result.wait(poll_interval=0.02) is JobStatus.COMPLETED
        assert result.exit_code == 0
        assert "hello from runner" in (result.read_stdout() or "")

    def test_submit_list_command_and_spec_kwargs(self, tmp_path: Path):
        hpc = Runner(config=_config(tmp_path), host=_host(tmp_path))
        job = hpc.resolve(["echo", "hi there"], cpu=4, name="greet")
        assert job.cpu == 4
        assert job.name == "greet"
        assert job.command_words == ("echo", "hi there")

    def test_submit_with_config_path(self, tmp_path: Path):
        stub = tmp_path / "modules.sh"
        stub.write_text("module() { :; }\n")
        cfg = tmp_path / "hpc-runner.toml"
        cfg.write_text(f'config_version = 1\nscheduler = "local"\nmodule_init_script = "{stub}"\n')
        hpc = Runner(config=cfg, host=_host(tmp_path))
        assert hpc.scheduler.name == "local"

    def test_submit_with_after_dependency(self, tmp_path: Path):
        sched = MagicMock()
        parent = JobResult(scheduler=sched, job_id="100")
        hpc = Runner(config=HPCConfig(scheduler="sge"), scheduler=sched, host=_host(tmp_path))

        hpc.submit("make test", after=parent, cpu=2)
        submitted_job = sched.submit.call_args.args[0]
        assert len(submitted_job.dependencies) == 1
        assert submitted_job.dependencies[0].job_id == "100"
        assert submitted_job.dependencies[0].type is DependencyType.AFTEROK

    def test_submit_resolved_job_rejects_extra_kwargs(self, tmp_path: Path):
        hpc = Runner(config=_config(tmp_path), host=_host(tmp_path))
        job = hpc.resolve("echo hi")
        with pytest.raises(TypeError, match="cannot pass JobSpec arguments"):
            hpc.submit(job, cpu=4)

    def test_preview_and_preview_command(self, tmp_path: Path):
        hpc = Runner(config=HPCConfig(scheduler="sge"), scheduler="sge", host=_host(tmp_path))
        script = hpc.preview(JobSpec("echo hi", cpu=4))
        assert "#$ -pe smp 4" in script
        assert hpc.preview_command("echo hi") == ["qsub", "<script>"]
        assert hpc.preview_command("echo hi", wait=True) == ["qsub", "-sync", "y", "<script>"]

        slurm = Runner(config=HPCConfig(scheduler="slurm"), scheduler="slurm", host=_host(tmp_path))
        assert slurm.preview_command("echo hi") == ["sbatch", "<script>"]
        assert slurm.preview_command("echo hi", wait=True) == ["sbatch", "--wait", "<script>"]
        srun_cmd = slurm.preview_command("echo hi", interactive=True, cpu=4)
        assert srun_cmd[0] == "srun"
        assert "--cpus-per-task=4" in srun_cmd
        assert srun_cmd[-1] == "<script>"

    def test_passthrough_helpers(self, tmp_path: Path):
        sched = MagicMock()
        info = JobInfo(job_id="7", name="sim", user="alice", status=JobStatus.RUNNING)
        sched.list_active_jobs.return_value = [info]
        sched.list_completed_jobs.return_value = [info]
        sched.cancel.return_value = True
        sched.result.return_value = JobResult(scheduler=sched, job_id="7")

        hpc = Runner(config=HPCConfig(scheduler="sge"), scheduler=sched, host=_host(tmp_path))
        assert hpc.active_jobs(user="alice") == [info]
        assert hpc.completed_jobs(user="alice", limit=10) == [info]
        assert hpc.cancel("7") is True
        assert hpc.result("7").job_id == "7"

    def test_pipeline_factory_inherits_runner_bindings(self, tmp_path: Path):
        sched = MagicMock()
        sched.submit.return_value = JobResult(scheduler=sched, job_id="1")
        cfg = HPCConfig(scheduler="sge")
        host = _host(tmp_path)
        hpc = Runner(config=cfg, scheduler=sched, host=host)

        with hpc.pipeline("nightly") as p:
            p.add("make build", name="build", cpu=4)
        assert p.config is cfg
        assert sched.submit.called

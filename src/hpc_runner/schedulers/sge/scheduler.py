"""SGE scheduler implementation."""

from __future__ import annotations

import logging
import os
import re
import time
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, cast

from hpc_runner.core.dependency import DependencyType
from hpc_runner.core.exceptions import (
    AccountingNotAvailable,
    ConfigError,
    JobNotFoundError,
    NotSupportedError,
    SchedulerCommandError,
    SchedulerUnavailableError,
    SubmissionError,
)
from hpc_runner.core.job import RENDER_ORDER, SCHEDULER_OPTIONS
from hpc_runner.core.job_info import JobInfo
from hpc_runner.core.result import (
    HPC_EXIT_DEP_FAILED,
    ArrayJobResult,
    JobResult,
    JobStatus,
    reduce_statuses,
)
from hpc_runner.schedulers.base import (
    MAPS,
    REJECTS,
    BaseScheduler,
    NotApplicable,
    Support,
    array_job_info,
    get_script_dir,
    refuse_interactive_dependencies,
)
from hpc_runner.schedulers.sge.args import (
    MEMORY_PER,
    SGEArrayArg,
    SGEArrayConcurrencyArg,
    SGECpuArg,
    SGEErrorArg,
    SGEHoldArg,
    SGEInheritEnvArg,
    SGEJobNameArg,
    SGEMemArg,
    SGEMergeOutputArg,
    SGEOutputArg,
    SGEProjectArg,
    SGEQueueArg,
    SGETimeArg,
    sanitise_job_name,
)
from hpc_runner.schedulers.sge.parser import (
    _leading_int,
    parse_qacct_records,
    parse_qstat_j_xml,
    parse_qstat_xml,
    parse_qstat_xml_states,
    parse_qsub_output,
    qacct_status,
    qacct_to_job_info,
    qstat_unreachable,
    state_to_status,
)
from hpc_runner.templates import render_template
from hpc_runner.trace import recorder

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from hpc_runner.core.config import HPCConfig
    from hpc_runner.core.job import Job

# Dependency types the script guard emulates from the parents' exit sentinels.
_GUARDED = frozenset({DependencyType.AFTEROK, DependencyType.AFTERNOTOK})

# Script path shown by preview(); never written or deleted.
_PREVIEW_SCRIPT_PATH = "<script>"


#: Default for ``[schedulers.sge] sentinel_ttl_days``: how long an exit
#: sentinel is kept before the sweep at scheduler construction removes it.
DEFAULT_SENTINEL_TTL_DAYS = 30

#: Any whitespace: a #$ directive line is split on it (BUG-T1).
_WHITESPACE = re.compile(r"\s")


def get_exit_dir(sweep_ttl_days: float = DEFAULT_SENTINEL_TTL_DAYS) -> Path:
    """Get directory for exit-code sentinel files.

    Each job publishes ``<exit_dir>/<JOB_ID>.rc`` (``<JOB_ID>.<TASK>.rc``
    for an array task) containing its exit code, so that afterok and
    afternotok dependents can test how their parents finished — SGE's
    ``-hold_jid`` is afterany (it releases dependents on parent failure too),
    so we emulate both in the job script.

    Uses ``HPC_EXIT_DIR`` if set, otherwise ``~/.cache/hpc-runner/exit/``
    (sibling of the script dir, on the shared/NFS home as required so the
    dependent can read what the parent wrote).

    Sentinels are for the dependency guard only. Status and exit codes come
    from the scheduler's own records, qstat and qacct (D19).

    Sentinels whose mtime is older than *sweep_ttl_days* are removed, so the
    directory does not grow without bound. The sweep looks only at mtimes,
    never at the scheduler: a sentinel is written when its job exits, so one
    older than the TTL belongs to a job that finished that long ago, and a
    dependent submitted after the sweep would read a missing sentinel as
    "not satisfied" and skip. Sites whose dependency chains span longer
    than the default raise ``[schedulers.sge] sentinel_ttl_days``.

    Returns:
        Path to exit-sentinel directory (created if needed).
    """
    if env_dir := os.environ.get("HPC_EXIT_DIR"):
        exit_dir = Path(env_dir)
    else:
        exit_dir = Path.home() / ".cache" / "hpc-runner" / "exit"

    exit_dir.mkdir(parents=True, exist_ok=True)

    # Opportunistic cleanup so the directory does not grow without bound.
    cutoff = time.time() - sweep_ttl_days * 86400
    try:
        for rc in exit_dir.glob("*.rc"):
            try:
                if rc.stat().st_mtime < cutoff:
                    rc.unlink()
            except OSError:
                pass
    except OSError:
        pass

    return exit_dir


def _final_records(records: Iterable[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    """The final record of each job and task, keyed by (job number, task).

    A requeued job has several records for one task; only the last one
    :func:`qacct_status` can decide is its end (``failed 24``/``25`` is a
    migration, not a result). The task is ``""`` for a plain job. Not keyed
    by submit time: gridengine writes the reschedule record with
    ``qsub_time`` at the epoch. Order is that of each key's first record.
    """
    final: dict[tuple[str, str], dict[str, Any]] = {}
    for record in records:
        task = record.get("taskid", "undefined")
        key = (str(record.get("jobnumber", "")), "" if task == "undefined" else str(task))
        if qacct_status(record) is not None or key not in final:
            final[key] = record
    return final


_TO_THE_TERMINAL = NotApplicable("an interactive job's output is the terminal; no file is named")


class SGEScheduler(BaseScheduler):
    """Sun Grid Engine scheduler implementation."""

    name = "sge"

    CONFIG_KEYS = {
        "parallel_environment": str,
        "memory_resource": str,
        "time_resource": str,
        "memory_per": str,
        "emulate_afterok": bool,
        "sentinel_ttl_days": int,
    }

    BATCH_OPTIONS: ClassVar[Mapping[str, Support]] = dict.fromkeys(SCHEDULER_OPTIONS, MAPS)
    INTERACTIVE_OPTIONS: ClassVar[Mapping[str, Support]] = {
        **BATCH_OPTIONS,
        # qrsh takes -o and -e and writes no file (run on soge, 2026-11-17),
        # so they are not sent (``interactive_ok=False`` in sge/args.py).
        "stdout": _TO_THE_TERMINAL,
        "stderr": _TO_THE_TERMINAL,
        "array": REJECTS,  # resolve() already refuses an interactive array
        "dependencies": REJECTS,
    }

    HPC_VARS = {
        "cpus": "$NSLOTS",
        "job_id": "$JOB_ID",
        "task_id": "$SGE_TASK_ID",
        "tmpdir": "$TMPDIR",
        "job_name": "$JOB_NAME",
        "host": "$HOSTNAME",
    }
    # SGE expands -o/-e paths itself, where the task id is $TASK_ID.
    HPC_PATH_VARS = {"task_id": "$TASK_ID"}

    # Seconds the dependency guard waits for a parent's sentinel to appear
    # (the NFS directory-entry cache), per sentinel it cannot yet see.
    DEP_WAIT_SECONDS: int = 15

    def __init__(self, config: HPCConfig) -> None:
        """Initialize SGE scheduler with config-driven settings."""
        super().__init__(config)
        sge_config = config.get_scheduler_config("sge")

        # Extract config values (also stored as attributes for testing/introspection)
        self.pe_name = sge_config.get("parallel_environment", "smp")
        self.mem_resource = sge_config.get("memory_resource", "mem_free")
        self.time_resource = sge_config.get("time_resource", "h_rt")
        # How the site's memory resource is consumed. ``mem`` is always per
        # job (D10) and is requested as given by default: a stock SGE
        # ``mem_free`` is a requestable, not a consumable, so SGE does not
        # multiply it by the slots. A site whose resource is a per-slot
        # consumable sets "slot" and the request is divided by cpu.
        self.memory_per: str = sge_config.get("memory_per", "job")
        if self.memory_per not in MEMORY_PER:
            raise ConfigError(
                "[schedulers.sge] memory_per: expected one of "
                f"{', '.join(repr(m) for m in MEMORY_PER)}, got {self.memory_per!r}"
            )

        # afterok/afternotok emulation: SGE -hold_jid is afterany, so each
        # job publishes its exit code to a sentinel file and a guard in the
        # dependent tests its parents' codes before running. With
        # [schedulers.sge] emulate_afterok = false, only afterany is
        # supported (the others raise NotSupportedError).
        self.emulate_afterok: bool = sge_config.get("emulate_afterok", True)
        # Sentinels older than this are swept here, once per scheduler
        # instance, not on every submit (see get_exit_dir).
        self.sentinel_ttl_days: int = sge_config.get("sentinel_ttl_days", DEFAULT_SENTINEL_TTL_DAYS)
        if self.sentinel_ttl_days < 1:
            raise ConfigError(
                "[schedulers.sge] sentinel_ttl_days: expected a whole number of days, "
                f"1 or more, got {self.sentinel_ttl_days!r}"
            )
        self.exit_dir = str(get_exit_dir(self.sentinel_ttl_days)) if self.emulate_afterok else ""

        # Build the argument renderer registry
        # Maps Job attribute names -> SGE argument renderer instances
        self.ARG_RENDERERS = {
            # Basic attributes
            "inherit_env": SGEInheritEnvArg(),
            "name": SGEJobNameArg(),
            "queue": SGEQueueArg(),
            "project": SGEProjectArg(),
            "stdout": SGEOutputArg(),
            "stderr": SGEErrorArg(),
            # Resource attributes (config-driven)
            "cpu": SGECpuArg(pe_name=self.pe_name),
            "mem": SGEMemArg(resource_name=self.mem_resource, memory_per=self.memory_per),
            "time": SGETimeArg(resource_name=self.time_resource),
        }

        # Keep references for special-case rendering
        self._mem_arg = cast(SGEMemArg, self.ARG_RENDERERS["mem"])
        self._array_arg = SGEArrayArg()
        self._array_concurrency_arg = SGEArrayConcurrencyArg()
        self._hold_arg = SGEHoldArg()
        self._merge_output_arg = SGEMergeOutputArg()

    # =========================================================================
    # Script Generation
    # =========================================================================

    def job_name(self, job: Job) -> str:
        """*job*'s name as SGE accepts it: the base rules, then :func:`sanitise_job_name`."""
        return sanitise_job_name(super().job_name(job))

    def render_value(self, job: Job, attr_name: str) -> Any:
        """SGE's view of *attr_name*: sanitised name, ``-o``/``-e`` paths, per-slot mem.

        Output paths are rendered absolute (joined onto ``job.workdir``), so
        they match the recorded ``stdout_path``. SGE expands them: ``${hpc.job_name}`` becomes
        ``$JOB_NAME``, ``${hpc.task_id}`` ``$TASK_ID`` (see
        :meth:`~hpc_runner.schedulers.base.BaseScheduler.output_pattern`
        for arrays).
        """
        if attr_name == "name":
            return self.job_name(job)
        if attr_name in ("stdout", "stderr"):
            pattern = self.output_pattern(job, "stdout" if attr_name == "stdout" else "stderr")
            if pattern is None:
                return None
            path = str(Path(job.workdir) / pattern)
            return self.render_hpc_vars(path, job=job, context="path")
        if attr_name == "mem" and job.mem is not None:
            return self._mem_arg.for_job(job.mem, job.cpu)
        return super().render_value(job, attr_name)

    def render_directives(self, job: Job) -> list[str]:
        """The base directives after the two every SGE job gets.

        The job script is bash and runs in ``job.workdir`` (qsub is run
        there), so ``-S /bin/bash`` and ``-cwd`` are always sent.
        """
        return ["#$ -S /bin/bash", "#$ -cwd", *super().render_directives(job)]

    def _render_interactive_args(self, job: Job) -> list[str]:
        """The base arguments after ``-cwd``; qrsh has no ``-S``."""
        return ["-cwd", *super()._render_interactive_args(job)]

    def preview(self, job: Job, *, verbose: bool = False) -> str:
        """Return the script :meth:`submit` would write for *job*.

        Rendered as with ``keep_script=True`` (no self-delete line), so it
        is byte-for-byte what ``submit(job, keep_script=True)`` writes.

        Raises:
            NotSupportedError: A dependency SGE cannot honour (see
                :meth:`_check_dependencies`).
        """
        self._check_dependencies(job)
        self.check_options(job)
        if job.interactive:
            return self._render_interactive(
                job, _PREVIEW_SCRIPT_PATH, keep_script=True, verbose=verbose
            )
        return self._render_batch(job, _PREVIEW_SCRIPT_PATH, keep_script=True, verbose=verbose)

    def preview_command(self, job: Job, *, wait: bool = False) -> list[str]:
        """Return the ``qsub`` or ``qrsh`` command line :meth:`submit` would run."""
        self._check_dependencies(job)
        self.check_options(job)
        if job.interactive:
            return self._build_qrsh_command(job, "<script>")
        if wait:
            return ["qsub", "-sync", "y", "<script>"]
        return ["qsub", "<script>"]

    def _check_dependencies(self, job: Job) -> None:
        """Refuse a dependency SGE cannot honour rather than degrade it.

        Raises:
            NotSupportedError: An interactive job with dependencies (qrsh
                cannot honour them); an ``after`` (start-after) dependency,
                which ``-hold_jid`` cannot express; or an afterok/afternotok
                dependency with ``emulate_afterok`` off.
        """
        refuse_interactive_dependencies(job)
        for dep in job.dependencies:
            if dep.type is DependencyType.AFTER:
                raise NotSupportedError("SGE cannot express 'after' (start-after); use afterany")
            if dep.type in _GUARDED and not self.emulate_afterok:
                raise NotSupportedError(
                    f"SGE cannot express '{dep.type}' without emulation; set "
                    "[schedulers.sge] emulate_afterok = true or use afterany"
                )

    @staticmethod
    def _dependency_guards(job: Job) -> list[dict[str, object]]:
        """One guard per afterok/afternotok parent.

        An array parent (``tasks`` known) lists every task's sentinel; all
        must pass. A parent with ``tasks`` None (e.g. a bare id from the
        CLI, which may be an array) carries its ``job_id`` instead, and the
        script checks ``<id>.rc`` or, failing that, every ``<id>.*.rc``.
        """
        guards: list[dict[str, object]] = []
        for dep in job.dependencies:
            if dep.type not in _GUARDED:
                continue
            if dep.tasks is None:
                guards.append({"type": dep.type.value, "job_id": dep.job_id, "sentinels": None})
            else:
                sentinels = [f"{dep.job_id}.{task}.rc" for task in dep.tasks]
                guards.append({"type": dep.type.value, "job_id": None, "sentinels": sentinels})
        return guards

    def _render_batch(
        self, job: Job, script_path: str, keep_script: bool, verbose: bool = False
    ) -> str:
        """Render the qsub script: every option is a ``#$`` directive."""
        return render_template(
            "sge/templates/batch.sh.j2",
            job=job,
            scheduler=self,
            command=self.render_command(job),
            environment=self.environment_context(job, verbose=verbose),
            directives=self._build_directives(job),
            guards=self._dependency_guards(job),
            dep_failed_exit=HPC_EXIT_DEP_FAILED,
            dep_wait_seconds=self.DEP_WAIT_SECONDS,
            script_path=script_path,
            keep_script=keep_script,
        )

    def _render_interactive(
        self, job: Job, script_path: str, keep_script: bool, verbose: bool = False
    ) -> str:
        """Render the wrapper script qrsh runs (no directives)."""
        return render_template(
            "sge/templates/interactive.sh.j2",
            job=job,
            scheduler=self,
            command=self.render_command(job),
            environment=self.environment_context(job, verbose=verbose),
            script_path=script_path,
            keep_script=keep_script,
        )

    def _build_directives(self, job: Job) -> list[str]:
        """Build complete list of #$ directives for the job.

        Uses the rendering protocol from BaseScheduler, then adds
        special cases that aren't simple attribute mappings.
        """
        directives: list[str] = []
        self._check_directive_values(job)

        # 1. Render standard attributes via protocol
        directives.extend(self.render_directives(job))

        # 2. Handle output merging (derived from stderr being None)
        if job.merge_output:
            if d := self._merge_output_arg.to_directive(True):
                directives.append(d)

        # 3. Array job: SGE spells the task range as -t and the concurrency
        #    limit as a separate -tc (there is no %N suffix as in Slurm).
        if job.array is not None:
            if d := self._array_arg.to_directive(job.array.task_range):
                directives.append(d)
            if d := self._array_concurrency_arg.to_directive(job.array.max_concurrent):
                directives.append(d)

        # 4. Dependencies: one -hold_jid for every parent (it is afterany and
        #    guarantees the parents have exited); afterok/afternotok are
        #    guarded in the script. 'after' was refused by _check_dependencies.
        if job.dependencies:
            hold = ",".join(dict.fromkeys(dep.job_id for dep in job.dependencies))
            if d := self._hold_arg.to_directive(hold):
                directives.append(d)

        # 5. Licences, devices and features: each a complex the site names.
        directives.extend(f"#$ -l {request}" for request in self._requests(job))

        # 6. Raw passthrough arguments, as one directive line: SGE parses a
        #    directive line like a qsub command line, so "-q batch.q -l gpu=2"
        #    must stay together.
        passthrough = self._passthrough_args(job)
        if passthrough:
            directives.append("#$ " + " ".join(passthrough))

        return directives

    @staticmethod
    def _requests(job: Job) -> list[str]:
        """The ``-l`` value for each licence, device and feature of *job*.

        A licence or a device is ``name=N``. A feature is ``name=1``, which
        SGE reads as ``TRUE`` for a boolean complex.
        """
        return [
            *(f"{name}={count}" for name, count in job.licenses.items()),
            *(f"{name}={count}" for name, count in job.devices.items()),
            *(f"{name}=1" for name in job.features),
        ]

    def _check_directive_values(self, job: Job) -> None:
        """Refuse a value a ``#$`` line cannot carry (BUG-T1, decision D-T41).

        SGE parses a directive line like a command line and has no quoting,
        so ``#$ -o /data/my run/x.out`` becomes two arguments and qsub fails
        with "Unknown option". Every option stays in the script (the script
        is the record of how a job was submitted), so a value with
        whitespace is refused here with a message that names it, instead of
        qsub's.

        Raises:
            SubmissionError: A rendered attribute, or the name of a licence,
                device or feature, contains whitespace.
        """
        offending: list[str] = []
        for attr_name in RENDER_ORDER:
            value = self.render_value(job, attr_name)
            if isinstance(value, str) and _WHITESPACE.search(value):
                offending.append(f"{attr_name} = {value!r}")
        for field in ("licenses", "devices", "features"):
            for name in getattr(job, field):
                if _WHITESPACE.search(name):
                    offending.append(f"{field} name {name!r}")
        if offending:
            raise SubmissionError(
                "SGE cannot take a value with whitespace in a job script directive "
                "(#$ lines are split on spaces and have no quoting): " + "; ".join(offending),
            )

    # =========================================================================
    # Job Submission
    # =========================================================================

    def submit(
        self,
        job: Job,
        *,
        keep_script: bool = False,
        verbose: bool = False,
        wait: bool = False,
        on_submit: Callable[[JobResult], None] | None = None,
    ) -> JobResult:
        """Submit a job to SGE: qrsh when ``job.interactive``, else qsub.

        Args:
            job: Job to submit.
            keep_script: If True, don't delete the job script after submission.
                         Useful for debugging.
            verbose: If True, module commands in the script print their
                output rather than only on failure.
            wait: Submit with ``qsub -sync y``, which prints the job id at
                once and exits when the job ends, with the job's exit code.
            on_submit: Called with the batch job's handle once qsub has
                printed its id.

        Raises:
            NotSupportedError: A dependency SGE cannot honour; nothing is
                written or submitted.
        """
        self._check_dependencies(job)
        self.check_options(job)
        if job.interactive:
            return self._submit_interactive(job, keep_script=keep_script, verbose=verbose)
        return self._submit_batch(
            job, keep_script=keep_script, verbose=verbose, wait=wait, on_submit=on_submit
        )

    def _submit_batch(
        self,
        job: Job,
        keep_script: bool = False,
        verbose: bool = False,
        *,
        wait: bool = False,
        on_submit: Callable[[JobResult], None] | None = None,
    ) -> JobResult:
        """Submit via ``qsub <script>``; all options are in the script.

        With *wait* the command is ``qsub -sync y <script>`` and the result
        is of a job that has ended (:meth:`_waited`).
        """
        # Determine script path first (needed for self-deletion in template)
        script_dir = get_script_dir()
        script_name = f"hpc_batch_{uuid.uuid4().hex[:8]}.sh"
        script_path = script_dir / script_name

        # Generate script with cleanup instruction
        script = self._render_batch(job, str(script_path), keep_script=keep_script, verbose=verbose)

        script_path.write_text(script)
        script_path.chmod(0o755)
        recorder.note_script(script_path, script)

        if keep_script:
            logger.debug("Script saved: %s", script_path)

        self.make_output_dirs(job)

        try:
            if wait:
                result, returncode = self._qsub_sync(
                    ["qsub", "-sync", "y", str(script_path)],
                    script=script,
                    job=job,
                    on_submit=on_submit,
                )
            else:
                job_id = self._qsub(
                    ["qsub", str(script_path)], script=script, cwd=Path(job.workdir)
                )
        finally:
            # Clean up locally after qsub (script is copied to spool)
            # The script inside the job will also self-delete unless keep_script
            if not keep_script:
                script_path.unlink(missing_ok=True)
        if wait:
            return self._waited(result, returncode)
        result = self._batch_result(job, job_id)
        if on_submit is not None:
            on_submit(result)
        return result

    def _batch_result(self, job: Job, job_id: str) -> JobResult:
        """The handle on *job*, submitted as *job_id*."""
        stdout_path, stderr_path = self.output_paths(job, job_id)
        if job.array is not None:
            return ArrayJobResult(
                scheduler=self,
                job_id=job_id,
                job=job,
                array=job.array,
                stdout_path=stdout_path,
                stderr_path=stderr_path,
            )
        return JobResult(
            scheduler=self,
            job_id=job_id,
            job=job,
            stdout_path=stdout_path,
            stderr_path=stderr_path,
        )

    def _submit_interactive(
        self, job: Job, keep_script: bool = False, verbose: bool = False
    ) -> JobResult:
        """Run via qrsh and wait for it.

        Creates a wrapper script with full environment setup (modules, venv, etc.)
        and executes it via qrsh. The script self-deletes after execution unless
        keep_script is True.

        Note: Script is written to ~/.cache/hpc-runner/scripts/ (shared filesystem)
        rather than /tmp (which is node-local).
        """
        # Generate unique script path in shared script directory
        script_dir = get_script_dir()
        script_name = f"hpc_interactive_{uuid.uuid4().hex[:8]}.sh"
        script_path = script_dir / script_name

        # Generate wrapper script with the actual path (for self-deletion)
        script = self._render_interactive(
            job, str(script_path), keep_script=keep_script, verbose=verbose
        )

        # Write script to shared filesystem
        script_path.write_text(script)
        script_path.chmod(0o755)
        recorder.note_script(script_path, script)

        if keep_script:
            logger.debug("Script saved: %s", script_path)

        # Build qrsh command with script path
        cmd = self._build_qrsh_command(job, str(script_path))

        # Run and capture exit code.  qrsh blocks for the job's lifetime, so
        # no timeout, and its output streams straight to the terminal.
        result = self._run(cmd, timeout=None, check=False, capture=False, cwd=Path(job.workdir))

        # Clean up if script still exists and we're not keeping it
        if not keep_script:
            script_path.unlink(missing_ok=True)

        return JobResult(scheduler=self, job_id=None, job=job, exit_code=result.returncode)

    def _build_qrsh_command(self, job: Job, script_path: str) -> list[str]:
        """Build the qrsh argv that runs the wrapper script.

        qrsh has no directives, so options go on its command line; flags
        qrsh rejects are skipped via ``interactive_ok``.
        """
        # -now no: queue until a slot is free instead of failing at once
        # (qrsh's default -now yes).  A later passthrough -now overrides it.
        cmd = ["qrsh", "-now", "no"]
        cmd.extend(self._render_interactive_args(job))
        # Without -V, variables named in env_passthrough are passed one by one.
        for name, value in job.env_passthrough.items():
            cmd.extend(["-v", f"{name}={value}"])
        for request in self._requests(job):
            cmd.extend(["-l", request])
        cmd.extend(self._passthrough_args(job))
        cmd.append(script_path)
        return cmd

    def _qsub_sync(
        self,
        argv: list[str],
        *,
        script: str,
        job: Job,
        on_submit: Callable[[JobResult], None] | None,
    ) -> tuple[JobResult, int]:
        """Run ``qsub -sync y``; returns the job's handle and qsub's exit status.

        qsub runs for the job's lifetime, so there is no timeout. Its
        ``Your job <id> ... has been submitted`` line is read as it is
        printed.

        Raises:
            SubmissionError: qsub ended without printing a job id (message
                is its stderr when it exited non-zero).
        """
        results: list[JobResult] = []

        def on_line(line: str) -> None:
            job_id = parse_qsub_output(line)
            if job_id is not None and not results:
                results.append(self._batch_result(job, job_id))
                if on_submit is not None:
                    on_submit(results[0])

        done = self._run(
            argv, timeout=None, check=False, cwd=Path(job.workdir), on_stdout_line=on_line
        )
        if not results:
            if done.returncode != 0:
                raise SubmissionError(done.stderr, script=script, argv=argv)
            raise SubmissionError(
                f"could not parse job id from qsub output: {done.stdout.strip()!r}",
                script=script,
                argv=argv,
                stderr=done.stderr,
            )
        return results[0], done.returncode

    def _qsub(self, argv: list[str], *, script: str, cwd: Path | None) -> str:
        """Run qsub and return the job id.

        Raises:
            SubmissionError: qsub exited non-zero (message is its stderr) or
                its output carried no job id.
        """
        try:
            result = self._run(argv, cwd=cwd)
        except SchedulerCommandError as exc:
            raise SubmissionError(exc.stderr, script=script, argv=exc.argv) from exc
        job_id = parse_qsub_output(result.stdout)
        if job_id is None:
            raise SubmissionError(
                f"could not parse job id from qsub output: {result.stdout.strip()!r}",
                script=script,
                argv=argv,
                stderr=result.stderr,
            )
        return job_id

    # =========================================================================
    # Job Management
    # =========================================================================

    def cancel(self, job_id: str) -> bool:
        """Cancel a job via qdel.

        Returns False when qdel refuses; a missing qdel raises
        ``SchedulerUnavailableError``.
        """
        try:
            self._run(["qdel", job_id])
            return True
        except SchedulerCommandError:
            return False

    def _qstat_xml(self, user: str = "*") -> str:
        """The output of ``qstat -xml -u <user>``, ``""`` when qstat says there is nothing.

        Some sites' qstat exits non-zero when there are no jobs, so a
        non-zero exit is "nothing active" unless its stderr says the master
        could not be reached: a down scheduler must not look like an empty
        queue, or a lost job reads as aged out and ``wait()`` polls on.

        Raises:
            SchedulerUnavailableError: qstat could not contact the qmaster
                (stderr names qmaster, commlib or a connection failure).
        """
        result = self._run(["qstat", "-xml", "-u", user], check=False)
        if result.returncode == 0:
            return result.stdout
        if qstat_unreachable(result.stderr):
            detail = result.stderr.strip() or result.stdout.strip()
            raise SchedulerUnavailableError(f"qstat cannot reach the SGE qmaster: {detail}")
        return ""

    def _active_states(self) -> dict[str, str]:
        """State code of every active job and array task, from one ``qstat -xml``."""
        output = self._qstat_xml()
        return parse_qstat_xml_states(output) if output else {}

    def _qacct(self, job_id: str) -> dict[str, dict[str, Any]]:
        """The final qacct record of each task of *job_id*, keyed by task.

        ``qacct -j <base>`` prints one record per array task (``taskid``
        1, 2, ...) and, for a plain job, one record with ``taskid
        undefined``; ``-t <n>`` narrows to one task. A job that was
        requeued has more than one record for the same task, of which only
        the last that :func:`qacct_status` can decide is its end (a
        ``failed 24``/``25`` record is a migration, not a result). The
        keys are the task ids as strings, ``""`` for a plain job; empty
        when qacct has no record.
        """
        base, _, task = job_id.partition(".")
        argv = ["qacct", "-j", base] + (["-t", task] if task else [])
        result = self._run(argv, check=False)
        if result.returncode != 0:
            return {}
        return {
            task: record
            for (_, task), record in _final_records(parse_qacct_records(result.stdout)).items()
        }

    def get_statuses(self, job_ids: Sequence[str]) -> dict[str, JobStatus]:
        """Statuses from one ``qstat -xml``, then qacct.

        Only the scheduler's own records count (D19): qstat for active jobs
        and tasks, then qacct, looked up one id at a time (it has no
        bulk-by-id form). A job gone from qstat whose record qmaster has not
        written yet is UNKNOWN until it is (``wait()`` rides that out with
        ``unknown_after``). An exit code of ``HPC_EXIT_DEP_FAILED`` (113) is
        SKIPPED; the qacct ``failed`` code is read first (see
        :func:`~hpc_runner.schedulers.sge.parser.qacct_status`).

        Raises:
            SchedulerUnavailableError: qstat cannot reach the qmaster.

        An array task id (``123.4``) reports that task's own state. The base
        id of an array reports the array as a whole, the reduction of its
        tasks (:func:`~hpc_runner.core.result.reduce_statuses`): active
        while any task is, COMPLETED only when every task is. Once no task
        is active it reduces the task records qacct has, which cannot say
        how many tasks there were: until qmaster has written every task's
        record the answer can be premature. A caller that knows the range
        (``ArrayJobResult``) asks per task instead.
        """
        active = self._active_states()
        statuses: dict[str, JobStatus] = {}
        for job_id in job_ids:
            states = self._active_task_states(active, job_id)
            if states:
                statuses[job_id] = reduce_statuses(state_to_status(s) for s in states)
                continue
            finished = [qacct_status(record) for record in self._qacct(job_id).values()]
            decided = [status for status in finished if status is not None]
            statuses[job_id] = reduce_statuses(decided) if decided else JobStatus.UNKNOWN
        return statuses

    def task_job_id(self, base: str, index: int) -> str:
        """SGE names an array task ``<base>.<index>``."""
        return f"{base}.{index}"

    @staticmethod
    def _active_task_states(active: dict[str, str], job_id: str) -> list[str]:
        """The qstat state codes behind *job_id* in *active* (see
        :meth:`_active_states`); empty when nothing of it is active.

        A plain id or a task id is its own entry. A task id with no task
        entry falls back to its base id's entry (an entry without a task
        list). The base id of an array is every one of its task entries.
        """
        if job_id in active:
            return [active[job_id]]
        base, _, task = job_id.partition(".")
        if task:
            state = active.get(base)
            return [state] if state is not None else []
        return [state for key, state in active.items() if key.startswith(f"{job_id}.")]

    def get_exit_code(self, job_id: str) -> int | None:
        """The exit code qacct recorded; None until it has a record (D19).

        A guard-skipped job returns 113 (``HPC_EXIT_DEP_FAILED``). The base
        id of an array returns 0 when every task recorded exited 0, else the
        first non-zero task code.
        """
        # qacct writes "137 (Killed)" for a signal death; take the number.
        codes = [_leading_int(r.get("exit_status")) for r in self._qacct(job_id).values()]
        known = [code for code in codes if code is not None]
        if not known:
            return None
        # One task's code for a plain job; for an array the first task's
        # non-zero code, 0 when every task exited 0 (see ArrayJobResult.exit_code).
        return next((code for code in known if code != 0), 0)

    # =========================================================================
    # TUI Monitor API
    # =========================================================================

    def list_active_jobs(
        self,
        user: str | None = None,
        status: set[JobStatus] | None = None,
        queue: str | None = None,
    ) -> list[JobInfo]:
        """List active SGE jobs using qstat -xml.

        Args:
            user: Filter by username. None = all users.
            status: Filter by status set. None = all active statuses.
            queue: Filter by queue name. None = all queues.

        Returns:
            List of JobInfo for matching active jobs.
        """
        # A missing qstat or an unreachable qmaster raises
        # SchedulerUnavailableError; "no jobs" is an empty list.
        output = self._qstat_xml(user or "*")
        if not output:
            return []
        parsed_jobs = parse_qstat_xml(output)

        # Convert to JobInfo and apply filters
        jobs: list[JobInfo] = []
        for job_id, job_data in parsed_jobs.items():
            # Convert state to JobStatus
            state_str = job_data.get("state", "")
            job_status = state_to_status(state_str)

            # Apply status filter
            if status is not None and job_status not in status:
                continue

            # Apply queue filter
            job_queue = job_data.get("queue")
            if queue is not None and job_queue != queue:
                continue

            # Build JobInfo
            job_info = JobInfo(
                job_id=job_id,
                name=job_data.get("name", job_id),
                user=job_data.get("user", "unknown"),
                status=job_status,
                queue=job_queue,
                cpu=job_data.get("slots"),
                node=job_data.get("node"),
            )

            # Add timing info if available
            if "submit_time" in job_data:
                job_info.submit_time = datetime.fromtimestamp(job_data["submit_time"])
            if "start_time" in job_data:
                job_info.start_time = datetime.fromtimestamp(job_data["start_time"])
                # Calculate runtime for running jobs
                if job_info.status == JobStatus.RUNNING:
                    job_info.runtime = datetime.now() - job_info.start_time

            # Array task ID
            if "array_task_id" in job_data:
                try:
                    job_info.array_task_id = int(job_data["array_task_id"])
                except ValueError:
                    pass  # Could be a range like "1-10"

            jobs.append(job_info)

        return jobs

    def list_completed_jobs(
        self,
        user: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        exit_code: int | None = None,
        queue: str | None = None,
        limit: int = 100,
    ) -> list[JobInfo]:
        """List completed SGE jobs from qacct.

        Args:
            user: Filter by username. None = all users.
            since: Only jobs ending after this time.
            until: Only jobs ending before this time.
            exit_code: Filter by exit code. None = all.
            queue: Filter by queue name. None = all.
            limit: Maximum number of results to return.

        Returns:
            List of JobInfo sorted by end_time descending.

        Raises:
            AccountingNotAvailable: If qacct is not installed.
        """
        # Build qacct command
        cmd = ["qacct", "-j"]
        if user:
            cmd.extend(["-o", user])

        # qacct -b/-e use [[CC]YYMMDDhhmm[.SS] format
        time_fmt = "%Y%m%d%H%M.%S"
        if since:
            cmd.extend(["-b", since.strftime(time_fmt)])
        if until:
            cmd.extend(["-e", until.strftime(time_fmt)])

        try:
            result = self._run(cmd, check=False)
        except SchedulerUnavailableError as exc:
            raise AccountingNotAvailable(
                "qacct not found. SGE accounting is not available on this system."
            ) from exc
        if result.returncode != 0:
            # No matching records
            return []

        # One row per job (per task of an array): a requeued job's reschedule
        # record is not its end, the same rule as _qacct.
        records = _final_records(parse_qacct_records(result.stdout)).values()
        jobs = [qacct_to_job_info(r) for r in records]

        # Post-filter: qacct doesn't natively filter on exit_code or queue
        if exit_code is not None:
            jobs = [j for j in jobs if j.exit_code == exit_code]
        if queue is not None:
            jobs = [j for j in jobs if j.queue == queue]

        # Most recent first. A job that never ran to its end (a lost node
        # records "end_time -/-", and "start_time -/-" too) is placed by the
        # time it has, so it is not pushed past `limit` behind older jobs.
        jobs.sort(
            key=lambda j: j.end_time or j.start_time or j.submit_time or datetime.min,
            reverse=True,
        )

        return jobs[:limit]

    def has_accounting(self) -> bool:
        """Check if SGE accounting is available."""
        return True

    def get_job_details(self, job_id: str) -> tuple[JobInfo, dict[str, object]]:
        """Get detailed information for an SGE job using qstat -j -xml.

        Parses the full job details including output paths, resources, etc.
        A job qstat no longer knows is looked up in qacct instead (status,
        exit code, ``failed`` code and reason; no extra details). The base
        id of a finished array gives the array as a whole (status and exit
        code reduced over the tasks, see
        :func:`~hpc_runner.core.result.reduce_statuses`) and every task's
        own ``JobInfo`` under ``extra["tasks"]``.

        Returns:
            Tuple of (JobInfo, extra_details dict).
            The extra_details dict contains resources, pe_name, pe_range,
            cwd, script_file, dependencies, project, department; ``tasks``
            for a finished array.
        """
        cmd = ["qstat", "-j", job_id, "-xml"]
        result = self._run(cmd, check=False)
        output = result.stdout
        if result.returncode != 0:
            output = result.stdout or result.stderr or ""
            if not output:
                raise JobNotFoundError(f"job {job_id} not found")

        # Parse XML output. qstat -j of an id it no longer knows exits 0 with
        # <unknown_jobs>; a finished job is then described by its accounting
        # record, which carries the exit code and SGE's failed code and reason.
        job_data = parse_qstat_j_xml(output)
        if not job_data and output:
            records = self._qacct(job_id)
            if not records:
                raise JobNotFoundError(f"job {job_id} not found")
            tasks = [qacct_to_job_info(r) for _, r in sorted(records.items(), key=_task_order)]
            # A plain job, or one task asked for by its own id (<base>.<n>).
            if len(tasks) == 1 and (not tasks[0].array_task_id or "." in job_id):
                return tasks[0], {}
            return array_job_info(job_id, tasks), {"tasks": tasks}

        # Separate extra details from JobInfo fields
        extra_details: dict[str, object] = {}
        for key in (
            "resources",
            "pe_name",
            "pe_range",
            "cwd",
            "script_file",
            "dependencies",
            "project",
            "department",
            "job_args",
            "command",
        ):
            if key in job_data:
                extra_details[key] = job_data[key]

        # Get basic info from qstat -xml first
        basic_jobs = self.list_active_jobs()
        basic_info = next((j for j in basic_jobs if j.job_id == job_id), None)

        if basic_info:
            # Merge detailed info with basic info
            if job_data.get("stdout_path"):
                basic_info.stdout_path = cast(Path, job_data["stdout_path"])
            if job_data.get("stderr_path"):
                basic_info.stderr_path = cast(Path, job_data["stderr_path"])
            if job_data.get("node"):
                basic_info.node = cast(str, job_data["node"])
            if job_data.get("cwd"):
                basic_info.working_dir = Path(cast(str, job_data["cwd"]))

            # Always use timing from detailed qstat -j output (more reliable)
            if job_data.get("submit_time"):
                ts = cast(float, job_data["submit_time"])
                basic_info.submit_time = datetime.fromtimestamp(ts)
            if job_data.get("start_time"):
                ts = cast(float, job_data["start_time"])
                basic_info.start_time = datetime.fromtimestamp(ts)
                # Calculate runtime if running
                if basic_info.status == JobStatus.RUNNING:
                    basic_info.runtime = datetime.now() - basic_info.start_time

            return basic_info, extra_details
        else:
            # Build from scratch using qstat -j data
            job_info = JobInfo(
                job_id=job_id,
                name=cast(str, job_data.get("name", job_id)),
                user=cast(str, job_data.get("user", "unknown")),
                status=cast(JobStatus, job_data.get("status", JobStatus.UNKNOWN)),
                queue=cast("str | None", job_data.get("queue")),
                stdout_path=cast("Path | None", job_data.get("stdout_path")),
                stderr_path=cast("Path | None", job_data.get("stderr_path")),
                node=cast("str | None", job_data.get("node")),
                working_dir=Path(cast(str, job_data["cwd"])) if job_data.get("cwd") else None,
            )
            # Add timing info
            if job_data.get("submit_time"):
                job_info.submit_time = datetime.fromtimestamp(cast(float, job_data["submit_time"]))
            if job_data.get("start_time"):
                job_info.start_time = datetime.fromtimestamp(cast(float, job_data["start_time"]))
                if job_info.status == JobStatus.RUNNING:
                    job_info.runtime = datetime.now() - job_info.start_time
            return job_info, extra_details


def _task_order(item: tuple[str, dict[str, Any]]) -> int:
    key, _ = item
    return int(key) if key.isdigit() else 0

"""Runner: high-level entry point for submitting and managing HPC jobs."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Sequence
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from hpc_runner.core.config import HPCConfig, load_config
from hpc_runner.core.dependency import DependencyType, dependency_on
from hpc_runner.core.host import Host
from hpc_runner.core.job import Job
from hpc_runner.core.resolve import resolve
from hpc_runner.core.result import JobResult, JobStatus
from hpc_runner.core.spec import JobSpec
from hpc_runner.schedulers import get_scheduler

if TYPE_CHECKING:
    from hpc_runner.core.job_info import JobInfo
    from hpc_runner.schedulers.base import BaseScheduler
    from hpc_runner.workflow.pipeline import Pipeline


def _build_spec(
    spec_or_command: JobSpec | str | Sequence[str],
    *,
    after: JobResult | Sequence[JobResult] | None = None,
    spec_kwargs: dict[str, Any],
) -> JobSpec:
    if isinstance(spec_or_command, JobSpec):
        spec = (
            dataclasses.replace(spec_or_command, **spec_kwargs) if spec_kwargs else spec_or_command
        )
    else:
        spec = JobSpec(spec_or_command, **spec_kwargs)

    if after is not None:
        parents = [after] if isinstance(after, JobResult) else list(after)
        extra = [dependency_on(parent, DependencyType.AFTEROK) for parent in parents]
        spec = dataclasses.replace(spec, dependencies=[*spec.dependencies, *extra])

    return spec


class Runner:
    """High-level entry point for submitting and managing jobs from Python.

    Holds a loaded :class:`HPCConfig`, a :class:`BaseScheduler`, and an
    optional :class:`Host` so scripts can submit jobs in one line without
    wiring ``load_config()``, ``get_scheduler()``, ``Host.capture()``, and
    ``resolve()`` on every call::

        from hpc_runner import Runner

        hpc = Runner()
        r1 = hpc.submit("make build", cpu=4, mem="16G")
        r2 = hpc.submit("make test", after=r1)
        r2.result()

    ``config``, ``scheduler``, and ``host`` remain accessible on the runner
    for lower-level control.
    """

    def __init__(
        self,
        *,
        config: HPCConfig | str | Path | None = None,
        scheduler: BaseScheduler | str | None = None,
        host: Host | None = None,
    ) -> None:
        if isinstance(config, str | Path):
            self.config = load_config(config)
        elif config is None:
            self.config = load_config()
        else:
            self.config = config

        if isinstance(scheduler, str) or scheduler is None:
            self.scheduler: BaseScheduler = get_scheduler(scheduler, config=self.config)
        else:
            self.scheduler = scheduler

        self._host = host

    @property
    def host(self) -> Host:
        """The submitting host: fixed if passed to ``__init__``, else captured now."""
        return self._host if self._host is not None else Host.capture()

    def _to_job(
        self,
        spec_or_command: JobSpec | Job | str | Sequence[str],
        *,
        after: JobResult | Sequence[JobResult] | None = None,
        spec_kwargs: dict[str, Any],
    ) -> Job:
        if isinstance(spec_or_command, Job):
            if after is not None or spec_kwargs:
                raise TypeError("cannot pass JobSpec arguments or 'after' with a resolved Job")
            return spec_or_command
        spec = _build_spec(spec_or_command, after=after, spec_kwargs=spec_kwargs)
        return resolve(spec, self.config, self.host)

    def resolve(
        self,
        spec_or_command: JobSpec | str | Sequence[str],
        /,
        *,
        after: JobResult | Sequence[JobResult] | None = None,
        **spec_kwargs: Any,
    ) -> Job:
        """Resolve a command or :class:`JobSpec` into a frozen :class:`Job`."""
        return self._to_job(spec_or_command, after=after, spec_kwargs=spec_kwargs)

    def submit(
        self,
        spec_or_command: JobSpec | Job | str | Sequence[str],
        /,
        *,
        after: JobResult | Sequence[JobResult] | None = None,
        keep_script: bool = False,
        verbose: bool = False,
        wait: bool = False,
        on_submit: Callable[[JobResult], None] | None = None,
        **spec_kwargs: Any,
    ) -> JobResult:
        """Resolve and submit a job.

        Args:
            spec_or_command: Command string, list of command words,
                :class:`JobSpec`, or an already-resolved :class:`Job`.
            after: One :class:`JobResult` or a sequence of them to depend on
                with ``AFTEROK``.
            keep_script: Keep the generated job script after submission.
            verbose: Print module command output inside the job.
            wait: Submit with the scheduler's waiting submit command.
            on_submit: Callback invoked with the handle as soon as submitted.
            **spec_kwargs: Fields forwarded to :class:`JobSpec` (e.g. ``cpu=4``,
                ``mem="16G"``, ``type="gpu"``).
        """
        job = self._to_job(spec_or_command, after=after, spec_kwargs=spec_kwargs)
        return self.scheduler.submit(
            job,
            keep_script=keep_script,
            verbose=verbose,
            wait=wait,
            on_submit=on_submit,
        )

    def preview(
        self,
        spec_or_command: JobSpec | Job | str | Sequence[str],
        /,
        *,
        after: JobResult | Sequence[JobResult] | None = None,
        verbose: bool = False,
        **spec_kwargs: Any,
    ) -> str:
        """Return the job script :meth:`submit` would generate."""
        job = self._to_job(spec_or_command, after=after, spec_kwargs=spec_kwargs)
        return self.scheduler.preview(job, verbose=verbose)

    def preview_command(
        self,
        spec_or_command: JobSpec | Job | str | Sequence[str],
        /,
        *,
        after: JobResult | Sequence[JobResult] | None = None,
        wait: bool = False,
        **spec_kwargs: Any,
    ) -> list[str]:
        """Return the scheduler command line :meth:`submit` would invoke."""
        job = self._to_job(spec_or_command, after=after, spec_kwargs=spec_kwargs)
        return self.scheduler.preview_command(job, wait=wait)

    def result(self, job_id: str) -> JobResult:
        """Return a :class:`JobResult` handle for an existing job id."""
        return self.scheduler.result(job_id)

    def cancel(self, job_id: str) -> bool:
        """Cancel a job by id."""
        return self.scheduler.cancel(job_id)

    def active_jobs(
        self,
        *,
        user: str | None = None,
        status: set[JobStatus] | None = None,
        queue: str | None = None,
    ) -> list[JobInfo]:
        """List active jobs on the scheduler."""
        return self.scheduler.list_active_jobs(user=user, status=status, queue=queue)

    def completed_jobs(
        self,
        *,
        user: str | None = None,
        since: datetime | None = None,
        until: datetime | None = None,
        exit_code: int | None = None,
        queue: str | None = None,
        limit: int = 100,
    ) -> list[JobInfo]:
        """List recently completed jobs from scheduler accounting."""
        return self.scheduler.list_completed_jobs(
            user=user,
            since=since,
            until=until,
            exit_code=exit_code,
            queue=queue,
            limit=limit,
        )

    def pipeline(self, name: str = "pipeline") -> Pipeline:
        """Create a :class:`Pipeline` bound to this runner's config, scheduler and host."""
        from hpc_runner.workflow.pipeline import Pipeline

        return Pipeline(name, config=self.config, scheduler=self.scheduler, host=self._host)

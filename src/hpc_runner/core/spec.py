"""JobSpec: exactly what the caller asked for, before any config is applied."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import KW_ONLY, dataclass, field
from typing import TYPE_CHECKING

from hpc_runner.core.dependency import Dependency, DependencyType, dependency_on
from hpc_runner.core.units import Duration, Memory

if TYPE_CHECKING:
    from hpc_runner.core.result import JobResult


@dataclass
class JobSpec:
    """A job request as the caller wrote it.

    ``None`` means "not specified": ``resolve()`` fills it from config, then
    from the package default. The spec is the last layer and combines with
    config as a config layer does: ``modules``, ``licenses``, ``devices``,
    ``features``, ``env_vars`` and ``scheduler_args`` add to the config's;
    any other field that is set replaces the config's value whole, and an
    empty list or dict clears it.
    A spec does no config or environment access and no validation beyond
    types; it may be built up incrementally.

    Example::

        spec = JobSpec("python train.py", cpu=4, mem="16G")
        job = resolve(spec, config, Host.capture())
    """

    command: str | Sequence[str]
    _: KW_ONLY
    type: str | None = None

    name: str | None = None
    cpu: int | None = None
    # A string is expanded (D5) then parsed by resolve(); see core.units.
    mem: str | Memory | None = None
    time: str | Duration | None = None
    queue: str | None = None
    project: str | None = None
    stdout: str | None = None
    stderr: str | None = None
    inherit_env: bool | None = None
    workdir: str | None = None

    # None = unspecified (capture the submit host's venv), str = that venv,
    # False = no venv.
    venv: str | bool | None = None

    env_vars: dict[str, str] | None = None
    env_prepend: dict[str, str] | None = None
    env_append: dict[str, str] | None = None
    env_unset: list[str] | None = None
    # Submit-host variables passed explicitly when inherit_env is false.
    env_passthrough: list[str] | None = None

    # Added to the config's modules.
    modules: list[str] | None = None
    # Where modules are read from; a value here replaces the one in
    # [defaults], the only config section that sets it.
    modules_path: list[str] | None = None
    modules_path_append: list[str] | None = None

    # Licences and devices by name, each with a count (a whole number, 1 or
    # more), added to the config's; a name here replaces the same name's
    # count from config.
    licenses: dict[str, int] | None = None
    devices: dict[str, int] | None = None
    # Node features by name.
    features: list[str] | None = None

    # Raw arguments for the scheduler, e.g. ["-l", "gpu=2"]. The local
    # scheduler ignores them.
    scheduler_args: list[str] | None = None

    dependencies: list[Dependency] = field(default_factory=list)
    array: str | None = None  # "1-100", "1-100:10", "1-100%5"; arrays are always batch
    interactive: bool | None = None

    def after(
        self,
        *results: JobResult,
        type: DependencyType = DependencyType.AFTEROK,
    ) -> JobSpec:
        """Depend on *results* with dependency *type*; returns self for chaining.

        Each call appends, so ``spec.after(a).after(b, type=AFTERANY)`` keeps
        ``a`` afterok and makes ``b`` afterany. An array job's result records
        its task indices, so the dependent checks every task.

        Raises:
            ValueError: A result is a finished interactive run (no job id).
        """
        self.dependencies.extend(dependency_on(result, type) for result in results)
        return self

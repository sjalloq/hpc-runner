"""Run command - submit jobs to the scheduler."""

import shlex
from typing import TYPE_CHECKING

import rich_click as click
from click.exceptions import Exit
from rich.console import Console
from rich.markup import escape
from rich.panel import Panel
from rich.syntax import Syntax

from hpc_runner.cli._context import Context, pass_context
from hpc_runner.core.result import ArrayJobResult, JobResult, JobStatus

if TYPE_CHECKING:
    from hpc_runner.core.dependency import Dependency
    from hpc_runner.core.job import Job
    from hpc_runner.schedulers.base import BaseScheduler

console = Console()


def _cpu_count(ctx: click.Context, param: click.Parameter, value: str | None) -> int | None:
    """``--cpu`` as a whole number, with an error that says where a range goes.

    Raises:
        click.BadParameter: *value* is not a whole number.
    """
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        raise click.BadParameter(
            "--cpu takes one whole number; a slot range is SGE's own and goes in "
            "--scheduler-args, e.g. -S '-pe <pe> 8-16'"
        ) from None


@click.command(context_settings={"allow_interspersed_args": False})
@click.argument("command", nargs=-1, type=click.UNPROCESSED)
@click.option("-N", "--name", "job_name", help="Job name")
@click.option("-c", "--cpu", callback=_cpu_count, metavar="INTEGER", help="Number of CPUs")
@click.option("-m", "--mem", help="Memory for the whole job (e.g., 16G, 1.5GiB)")
@click.option("-T", "--time", "time_limit", help="Time limit (e.g., 4:00:00, 4h, 1h30m)")
@click.option("-q", "--queue", help="Queue/partition name")
@click.option("-p", "--project", help="Project/account name")
@click.option("-d", "--directory", type=click.Path(exists=True), help="Working directory")
@click.option("-t", "--type", "job_type", help="Job type from config")
@click.option("-e", "--stderr", help="Separate stderr file pattern (default: merged into stdout)")
@click.option(
    "-o",
    "--stdout",
    "stdout",
    help="Stdout file pattern (default: ${hpc.job_name}.${hpc.job_id}.out)",
)
@click.option("-a", "--array", help="Array job specification (e.g., 1-100)")
@click.option(
    "-E",
    "--env",
    "env",
    multiple=True,
    metavar="KEY=VALUE",
    help="Set an environment variable in the job (repeatable)",
)
@click.option(
    "--license",
    "license_",
    multiple=True,
    metavar="NAME=N",
    help="Request N of a licence, e.g. xcelium=1 (repeatable)",
)
@click.option(
    "--device",
    "device",
    multiple=True,
    metavar="NAME=N",
    help="Request N of a device, e.g. gpu=2 (repeatable)",
)
@click.option(
    "--feature",
    "feature",
    multiple=True,
    metavar="NAME",
    help="Request a node feature, e.g. bigmem (repeatable)",
)
@click.option(
    "-D",
    "--depend",
    multiple=True,
    help="Job dependency, repeatable: ID (afterok) or TYPE:ID[:ID...][,TYPE:ID...] "
    "(e.g. afterok:123:124,afterany:125)",
)
@click.option(
    "-S",
    "--scheduler-args",
    "scheduler_args",
    multiple=True,
    metavar="'FLAGS'",
    help="Raw flags for the scheduler, one quoted string (repeatable), "
    "e.g. -S '-l gpu=2 -P proj' or -S '--gres=gpu:2'",
)
@click.option(
    "-b",
    "--batch",
    is_flag=True,
    help="Submit as a batch job and return immediately (default: run interactively)",
)
@click.option("--dry-run", "dry_run", is_flag=True, help="Show what would be submitted")
@click.option("-w", "--wait", is_flag=True, help="With --batch: block until the job completes")
@click.option("--keep-script", "keep_script", is_flag=True, help="Keep job script for debugging")
@pass_context
def run(
    ctx: Context,
    command: tuple[str, ...],
    job_name: str | None,
    cpu: int | None,
    mem: str | None,
    time_limit: str | None,
    queue: str | None,
    project: str | None,
    directory: str | None,
    job_type: str | None,
    stderr: str | None,
    stdout: str | None,
    array: str | None,
    env: tuple[str, ...],
    license_: tuple[str, ...],
    device: tuple[str, ...],
    feature: tuple[str, ...],
    depend: tuple[str, ...],
    scheduler_args: tuple[str, ...],
    batch: bool,
    dry_run: bool,
    wait: bool,
    keep_script: bool,
) -> None:
    """Run a command on the cluster.

    By default the job runs interactively (qrsh/srun): the command's output
    streams to this terminal and hpc waits for it to finish. Use --batch
    to submit and return immediately.

    An interactive run, and --batch --wait, exit with the command's exit
    code. An array with --wait exits 0 only if every task completed.

    COMMAND is the command to execute, including any flags it needs. The
    first word that is not an hpc option starts it, so its own flags are
    never interpreted:

    \b
        hpc run xterm
        hpc run -t xcelium make sim
        hpc run -b -c 4 make -j4 sim

    Nothing in COMMAND is expanded by hpc, except a ${hpc.NAME} reference
    (see the configuration docs), which becomes the job's own value when it
    runs. Single quotes keep your shell from reading it first:

    \b
        hpc run -c 8 cargo build -j '${hpc.cpus}'

    Raw scheduler flags go in one quoted string with --scheduler-args:

    \b
        hpc run -S '-q batch.q -l gpu=2' python train.py
        hpc run -c 4 -S '--gres=gpu:2' mpirun -N 4 ./sim
    """
    from hpc_runner.core.array import ArrayRange
    from hpc_runner.core.host import Host
    from hpc_runner.core.resolve import resolve
    from hpc_runner.core.spec import JobSpec
    from hpc_runner.schedulers import get_scheduler

    command_parts = list(command)
    if not command_parts:
        raise click.UsageError("Command is required")
    # Each --scheduler-args value is one shell-quoted string of raw flags; split
    # like a shell would and keep the typed order.
    passthrough = [tok for text in scheduler_args for tok in shlex.split(text)]
    if array is not None:
        try:
            ArrayRange.parse(array)
        except ValueError as exc:
            raise click.BadParameter(str(exc), param_hint="--array") from exc
    if wait and not batch and array is None:
        raise click.UsageError(
            "--wait needs --batch: an interactive run already waits for the command"
        )
    dependencies = _parse_depend(depend)
    env_vars = dict(_parse_pairs(env, "--env", "KEY=VALUE"))
    licenses = _parse_counts(license_, "--license")
    devices = _parse_counts(device, "--device")

    scheduler = get_scheduler(config=ctx.config)

    # Array jobs can only be batch; everything else is interactive unless
    # --batch was given.
    spec = JobSpec(
        command_parts,  # each word stays one shell word in the script
        type=job_type,
        name=job_name,
        cpu=cpu,
        mem=mem,
        time=time_limit,
        queue=queue,
        project=project,
        workdir=directory,
        stderr=stderr,
        stdout=stdout,
        array=array,
        env_vars=env_vars or None,
        licenses=licenses or None,
        devices=devices or None,
        features=list(feature) or None,
        dependencies=dependencies,
        scheduler_args=passthrough or None,
        interactive=not batch and not array,
    )
    job = resolve(spec, ctx.config, Host.capture())

    if dry_run:
        _show_dry_run(job, scheduler, verbose=ctx.verbose, wait=wait)
        return

    if job.interactive:
        result = scheduler.submit(job, keep_script=keep_script, verbose=ctx.verbose)
        code = _shell_code(result.exit_code)
        if code == 0:
            console.print("[green]Job completed successfully[/green]")
        else:
            console.print(f"[red]Job failed with exit code: {code}[/red]")
        _exit_as_job(result.status, code)
        return

    def announce(result: JobResult) -> None:
        """Say what was submitted, as soon as the scheduler has said so."""
        if isinstance(result, ArrayJobResult):
            console.print(f"Submitted array job [bold cyan]{result.job_id}[/bold cyan]")
            console.print(f"  Tasks: {result.array.count} ({result.array.range_str})")
        else:
            console.print(f"Submitted job [bold cyan]{result.job_id}[/bold cyan]")
        if ctx.verbose:
            console.print(f"  Scheduler: {scheduler.name}")
            console.print(f"  Job name: {job.name}")
            console.print(f"  Command: {job.command}")
            if passthrough:
                console.print(f"  Passthrough args: {' '.join(passthrough)}")
        if wait:
            console.print("[dim]Waiting for job completion...[/dim]")

    result = scheduler.submit(
        job, keep_script=keep_script, verbose=ctx.verbose, wait=wait, on_submit=announce
    )
    if not wait:
        return

    # The job has ended: the scheduler's own waiting submit returned.
    status = result.final_status or result.status
    if isinstance(result, ArrayJobResult):
        tasks = result.final_tasks or result.task_statuses()
        not_ok = len(tasks.failed) + len(tasks.unfinished)
        console.print(
            f"Array job completed with status: [bold]{status.name}[/bold] "
            f"({len(tasks.tasks) - not_ok} ok, {not_ok} not ok)"
        )
        # An array has no one exit code: 0 when every task completed, else 1.
        _exit_as_job(status, None)
    else:
        console.print(f"Job completed with status: [bold]{status.name}[/bold]")
        _exit_as_job(status, result.exit_code)


def _shell_code(returncode: int | None) -> int | None:
    """*returncode* as a shell reports it: death by signal N is ``128 + N``.

    ``subprocess`` gives ``-N`` for a launcher (qrsh, srun) killed by a signal.
    """
    if returncode is not None and returncode < 0:
        return 128 - returncode
    return returncode


def _exit_as_job(status: JobStatus, exit_code: int | None) -> None:
    """Make ``hpc run`` exit as the job did, so ``$?`` is the command's.

    Returns for a COMPLETED job (exit 0). Any other status exits with the
    job's exit code, or 1 when it has none or the code is 0: a job
    cancelled while pending, or one the scheduler cannot report on. A
    SKIPPED job exits 1 on every scheduler: its command never ran, and the
    code on record (``HPC_EXIT_DEP_FAILED`` on SGE) is hpc-runner's own.

    Raises:
        click.exceptions.Exit: The job did not complete; carries the exit code.
    """
    if status is JobStatus.COMPLETED:
        return
    if status is JobStatus.SKIPPED:
        raise Exit(1)
    raise Exit(exit_code or 1)


def _parse_pairs(values: tuple[str, ...], option: str, form: str) -> list[tuple[str, str]]:
    """Split each ``NAME=VALUE`` in *values* at the first ``=``.

    Raises:
        click.BadParameter: A value has no ``=`` or an empty name.
    """
    pairs: list[tuple[str, str]] = []
    for text in values:
        name, sep, value = text.partition("=")
        if not sep or not name:
            raise click.BadParameter(f"expected {form}, got {text!r}", param_hint=option)
        pairs.append((name, value))
    return pairs


def _parse_counts(values: tuple[str, ...], option: str) -> dict[str, int]:
    """Parse repeated ``NAME=N`` options into ``{name: count}``; a repeated name keeps the last.

    Raises:
        click.BadParameter: A value has no ``=`` or an empty name, or N is
            not a whole number, 1 or more.
    """
    counts: dict[str, int] = {}
    for name, text in _parse_pairs(values, option, "NAME=N"):
        if not text.isascii() or not text.isdigit() or int(text) < 1:
            raise click.BadParameter(
                f"{name}: expected a whole number, 1 or more, got {text!r}", param_hint=option
            )
        counts[name] = int(text)
    return counts


def _parse_depend(values: tuple[str, ...]) -> list["Dependency"]:
    """Parse every ``--depend`` value into one Dependency list.

    Raises:
        click.UsageError: A value is not in the grammar of
            :func:`~hpc_runner.core.dependency.parse_dependency_string`.
    """
    from hpc_runner.core.dependency import parse_dependency_string

    dependencies: list[Dependency] = []
    for text in values:
        try:
            dependencies.extend(parse_dependency_string(text))
        except ValueError as exc:
            raise click.UsageError(f"Invalid --depend: {exc}") from None
    return dependencies


def _format_preview_command(argv: list[str]) -> str:
    """Format a scheduler preview argv, leaving the ``<script>`` placeholder unquoted."""
    parts = [tok if tok == "<script>" else shlex.quote(tok) for tok in argv]
    return " ".join(parts)


def _show_dry_run(
    job: "Job", scheduler: "BaseScheduler", *, verbose: bool = False, wait: bool = False
) -> None:
    """Display what would be submitted."""
    script = scheduler.preview(job, verbose=verbose)  # raises before printing if unsupported
    is_local = scheduler.name == "local"
    mode = "interactive" if job.interactive else "batch"
    lines = [
        f"[bold]Scheduler:[/bold] {scheduler.name}",
        f"[bold]Mode:[/bold] {mode}",
    ]
    if not is_local:
        submit_cmd = _format_preview_command(scheduler.preview_command(job, wait=wait))
        lines.append(f"[bold]Submit:[/bold] {escape(submit_cmd)}")
    lines.extend(
        [
            f"[bold]Job name:[/bold] {escape(job.name)}",
            f"[bold]Command:[/bold] {escape(job.command)}",
            f"[bold]venv:[/bold] {escape(job.venv) if job.venv else 'none'}",
        ]
    )
    if job.cpu is not None:
        lines.append(f"[bold]cpu:[/bold] {job.cpu}")
    note = " [dim](ignored by local)[/dim]" if is_local else ""
    if job.queue is not None:
        lines.append(f"[bold]queue:[/bold] {escape(job.queue)}{note}")
    if job.project is not None:
        lines.append(f"[bold]project:[/bold] {escape(job.project)}{note}")
    if job.mem is not None:
        lines.append(f"[bold]mem:[/bold] {job.mem}{note}")
    if job.time is not None:
        lines.append(f"[bold]time:[/bold] {job.time}{note}")
    if job.licenses:
        lic = ", ".join(f"{k}={v}" for k, v in job.licenses.items())
        lines.append(f"[bold]licenses:[/bold] {escape(lic)}{note}")
    if job.devices:
        dev = ", ".join(f"{k}={v}" for k, v in job.devices.items())
        lines.append(f"[bold]devices:[/bold] {escape(dev)}{note}")
    if job.features:
        lines.append(f"[bold]features:[/bold] {escape(', '.join(job.features))}{note}")
    if job.array is not None:
        lines.append(f"[bold]Array job:[/bold] {job.array.range_str} ({job.array.count} tasks)")
    passthrough = job.scheduler_args
    if passthrough:
        lines.append(f"[bold]Scheduler passthrough:[/bold] {escape(' '.join(passthrough))}{note}")
    console.print(
        Panel.fit(
            "\n".join(lines),
            title="Dry Run",
            border_style="blue",
        )
    )

    console.print("\n[bold]Generated script:[/bold]")
    syntax = Syntax(script, "bash", theme="monokai", line_numbers=True)
    console.print(syntax)

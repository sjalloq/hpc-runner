"""hpc-runner: HPC job submission across multiple schedulers."""

try:
    from hpc_runner._version import __version__
except ImportError:
    __version__ = "0.0.0.dev0"

from hpc_runner.core.array import ArrayRange
from hpc_runner.core.config import HPCConfig, check_config, load_config
from hpc_runner.core.dependency import Dependency, DependencyType, parse_dependency_string
from hpc_runner.core.exceptions import (
    AccountingNotAvailable,
    ConfigError,
    DependencyCycleError,
    DuplicateStepError,
    HPCToolsError,
    JobFailedError,
    JobNotFoundError,
    NotSubmittedError,
    NotSupportedError,
    PipelineError,
    SchedulerCommandError,
    SchedulerError,
    SchedulerOutputError,
    SchedulerTimeoutError,
    SchedulerUnavailableError,
    SubmissionError,
    UnknownStepError,
)
from hpc_runner.core.host import Host
from hpc_runner.core.job import Job
from hpc_runner.core.job_info import JobInfo
from hpc_runner.core.resolve import resolve
from hpc_runner.core.result import (
    ArrayJobResult,
    ArrayJobStatus,
    JobResult,
    JobStatus,
    reduce_statuses,
)
from hpc_runner.core.runner import Runner
from hpc_runner.core.spec import JobSpec
from hpc_runner.core.units import Duration, Memory
from hpc_runner.schedulers import get_scheduler, list_schedulers, register_scheduler
from hpc_runner.schedulers.base import BaseScheduler
from hpc_runner.workflow import Pipeline, PipelineJob

__all__ = [
    # Version
    "__version__",
    # High-level entry point
    "Runner",
    # Core
    "JobSpec",
    "Job",
    "Host",
    "resolve",
    "Memory",
    "Duration",
    "ArrayRange",
    "Dependency",
    "DependencyType",
    "parse_dependency_string",
    "JobResult",
    "ArrayJobResult",
    "ArrayJobStatus",
    "JobStatus",
    "JobInfo",
    "reduce_statuses",
    # Config
    "load_config",
    "check_config",
    "HPCConfig",
    # Schedulers
    "BaseScheduler",
    "get_scheduler",
    "register_scheduler",
    "list_schedulers",
    # Workflow
    "Pipeline",
    "PipelineJob",
    # Exceptions
    "AccountingNotAvailable",
    "ConfigError",
    "DependencyCycleError",
    "DuplicateStepError",
    "HPCToolsError",
    "JobFailedError",
    "JobNotFoundError",
    "NotSubmittedError",
    "NotSupportedError",
    "PipelineError",
    "SchedulerCommandError",
    "SchedulerError",
    "SchedulerOutputError",
    "SchedulerTimeoutError",
    "SchedulerUnavailableError",
    "SubmissionError",
    "UnknownStepError",
]

Programmatic API
================

Use the Python API to submit jobs, chain dependencies, run arrays, and inspect
results from scripts.

Quick start with ``Runner``
---------------------------

``Runner`` loads config, picks the configured scheduler, and captures the
submit host so you can submit jobs in one line:

.. code-block:: python

   # doctest: local
   from hpc_runner import Runner

   hpc = Runner()
   result = hpc.submit("python train.py", cpu=4, mem="16G")
   result.result()                 # waits; raises JobFailedError if not COMPLETED
   print(result.read_stdout())

You can also pass an explicit config path, scheduler name, or ``Host``:

.. code-block:: python

   from hpc_runner import Host, Runner

   hpc = Runner(config="./hpc-runner.toml", scheduler="sge", host=Host.capture())

Commands, config types, and options
-----------------------------------

``submit()`` accepts a string, a list of words (shell-quoted automatically), a
``JobSpec``, or a resolved ``Job``. Keyword arguments map directly to
``JobSpec`` fields and combine with your config layers (:ref:`layer-rules`):

.. code-block:: python

   # doctest: local
   from hpc_runner import Runner

   hpc = Runner()

   # List command: each word is shell-quoted; ${hpc.*} is expanded at runtime
   result = hpc.submit(["python", "train.py"], cpu=4, name="train_list")
   result.wait()

.. code-block:: python

   from hpc_runner import JobSpec, Runner

   hpc = Runner()

   # Use a named [types.gpu] profile and override cpu
   r1 = hpc.submit("python train.py", type="gpu", cpu=8)

   # Add licences, devices, features, env vars, or raw scheduler flags
   r2 = hpc.submit(
       "xrun top.f",
       licenses={"xcelium_lic": 1},
       devices={"gpu": 1},
       features=["bigmem"],
       env_vars={"DEBUG": "1"},
       scheduler_args=["-p", "-500"],
   )

   # Interactive run (blocks until finished; job_id is None, exit_code is set)
   r3 = hpc.submit("make sim", interactive=True)
   print(r3.exit_code)

   # Submit and wait via the scheduler's own waiting command (qsub -sync y / sbatch --wait)
   r4 = hpc.submit(
       JobSpec("python train.py", cpu=4),
       wait=True,
       on_submit=lambda r: print("submitted", r.job_id),
   )
   print(r4.status, r4.exit_code)

Previewing without submitting
-----------------------------

.. code-block:: python

   # doctest: local
   from hpc_runner import Runner

   hpc = Runner()
   print(hpc.preview_command("python train.py", cpu=4))
   print(hpc.preview("python train.py", cpu=4))

Dependencies
------------

Pass ``after=`` to ``submit()`` for ``AFTEROK`` dependencies, or use
``JobSpec.after()`` for other dependency types (``AFTEROK``, ``AFTERANY``,
``AFTERNOTOK``, ``AFTER``):

.. code-block:: python

   from hpc_runner import DependencyType, JobSpec, Runner

   hpc = Runner()
   pre = hpc.submit("python preprocess.py", name="pre")
   train = hpc.submit("python train.py", name="train", after=pre)

   notify_spec = JobSpec("python notify.py").after(train, type=DependencyType.AFTERANY)
   hpc.submit(notify_spec)

Pipelines
---------

``Pipeline`` manages multi-step workflows with named dependencies. Used as a
context manager, it submits automatically on exit:

.. code-block:: python

   from hpc_runner import DependencyType, Pipeline

   with Pipeline("ml") as p:
       p.add("python preprocess.py", name="preprocess", cpu=8, mem="32G")
       p.add("python train.py", name="train", type="gpu", depends_on=["preprocess"])
       p.add(
           ["python", "evaluate.py"],
           name="evaluate",
           depends_on=["train"],
           dependency_type=DependencyType.AFTERANY,
       )

   for step, res in p.results.items():
       print(step, res.job_id)

   statuses = p.wait()             # {step_name: JobStatus}

You can also create a pipeline bound to a ``Runner`` (``with hpc.pipeline("ml") as p:``)
or submit manually without a context manager:

.. code-block:: python

   from hpc_runner import Pipeline, SchedulerError

   p = Pipeline("etl")
   p.add("python extract.py", name="extract")
   p.add("python transform.py", name="transform", depends_on=["extract"])

   try:
       p.submit()
   except SchedulerError:
       # Already-submitted steps are skipped on retry
       p.submit()

   statuses = p.wait()

Step job names default to ``<pipeline>_<step>`` unless ``JobSpec(name=...)`` is
set explicitly.

Array jobs
----------

Set ``array="START-END[:STEP][%MAX]"`` (always batch). ``submit()`` returns an
``ArrayJobResult``:

.. code-block:: python

   from hpc_runner import JobStatus, Runner

   hpc = Runner()
   arr = hpc.submit("python work.py", cpu=2, time="30m", array="1-100%10")

   if arr.wait() is not JobStatus.COMPLETED:
       tasks = arr.task_statuses()
       print("failed tasks:", tasks.failed, tasks.counts)

   print(arr.read_task_stdout(3, tail=20))

``arr.result()`` waits for every task and raises ``JobFailedError`` (with
``failed_tasks``) if any task did not complete.

Job handles, statuses, and output
---------------------------------

``submit()`` returns a ``JobResult`` handle:

.. code-block:: python

   from hpc_runner import JobStatus, Runner

   hpc = Runner()
   res = hpc.submit("python train.py")

   status = res.wait(poll_interval=5.0, timeout=3600, unknown_after=60.0)
   if status is JobStatus.COMPLETED:
       print("exit:", res.exit_code)
       print(res.read_stdout(tail=20))
   else:
       print("failed:", status, res.exit_code)

- **Statuses (``JobStatus``):** active (``PENDING``, ``RUNNING``,
  ``SUSPENDED``), terminal (``COMPLETED``, ``FAILED``, ``CANCELLED``,
  ``TIMEOUT``, ``KILLED``, ``SKIPPED``), and ``UNKNOWN``.
- **In-memory caching:** once ``status`` or ``wait()`` observes a terminal
  status, it is cached on the handle so follow-up checks (``status``,
  ``is_complete``) do not re-query the scheduler. ``exit_code`` queries
  the scheduler once on its first read after completion and caches the
  answer (interactive and ``wait=True`` runs already know it at return).
- **Output files:** ``stdout_path`` / ``stderr_path`` are ``Path`` objects
  recorded at submit time (``None`` for interactive runs, merged stderr,
  ``${hpc.host}`` patterns, or reconnected handles). Use ``read_stdout(tail=N)``
  / ``read_stderr(tail=N)``, or ``read_task_stdout(n)`` for arrays.
- **Reconnect or cancel by id:**

.. code-block:: python

   from hpc_runner import Runner

   hpc = Runner()
   handle = hpc.result("12345")
   print(handle.status)
   hpc.cancel("12345")

Querying active and completed jobs
----------------------------------

``active_jobs()`` and ``completed_jobs()`` return ``JobInfo`` records (the same
data behind ``hpc status`` and ``hpc monitor``):

.. code-block:: python

   from datetime import datetime, timedelta
   from hpc_runner import Runner

   hpc = Runner()
   for job in hpc.active_jobs():
       print(job.job_id, job.name, job.status.name)

   recent = hpc.completed_jobs(since=datetime.now() - timedelta(hours=2))

Low-level API: ``JobSpec`` -> ``resolve()`` -> ``Job``
------------------------------------------------------

For full control (or unit tests with a synthetic ``Host`` and ``HPCConfig``),
use the three stages directly:

.. code-block:: python

   # doctest: local
   from hpc_runner import Host, JobSpec, get_scheduler, load_config, resolve

   config = load_config()
   scheduler = get_scheduler(config=config)
   spec = JobSpec("python train.py", cpu=4, mem="16G", time="4:00:00")
   job = resolve(spec, config, Host.capture())

   print(job.cpu, job.provenance["cpu"])   # 4 spec
   print(job.mem, job.time)                # 16 GiB (17179869184 bytes) 4:00:00 (14400 s)

   result = scheduler.submit(job)
   result.result()

``Memory`` and ``Duration`` are also importable from ``hpc_runner``:

.. code-block:: python

   from hpc_runner import Duration, Memory

   Memory.parse("1.5G").to_sge()       # '1536M'
   Memory.parse("16G") / 4             # per-slot share, rounded up
   Duration.parse("1h30m").to_sge()    # '1:30:00'

Errors
------

Every deliberate error inherits from ``HPCToolsError`` (all importable from
``hpc_runner``):

.. code-block:: text

   HPCToolsError
   ├── ConfigError                bad config or unknown scheduler (.path, .line)
   ├── SchedulerError
   │   ├── SchedulerUnavailableError   scheduler binary missing or daemon unreachable
   │   ├── SchedulerCommandError       command exited non-zero (.argv, .returncode, .stdout, .stderr)
   │   ├── SchedulerOutputError        unparseable scheduler output
   │   ├── SchedulerTimeoutError       command timed out (.argv, .timeout)
   │   ├── SubmissionError             job rejected (.stderr, .script, .argv)
   │   ├── JobNotFoundError            unknown job id
   │   ├── NotSupportedError           feature not supported by this scheduler
   │   ├── JobFailedError              from result() (.status, .job_id, .exit_code, .failed_tasks)
   │   └── AccountingNotAvailable      job accounting unavailable
   └── PipelineError
       ├── DuplicateStepError
       ├── UnknownStepError
       ├── DependencyCycleError
       └── NotSubmittedError

.. code-block:: python

   from hpc_runner import Runner, SubmissionError

   hpc = Runner()
   try:
       hpc.submit("python train.py", queue="gpu.q")
   except SubmissionError as exc:
       print("rejected:", exc)
       print(exc.stderr)
       print(exc.script)

All scheduler commands log at ``DEBUG`` on ``hpc_runner.schedulers``; call
``logging.basicConfig(level=logging.DEBUG)`` to inspect them.

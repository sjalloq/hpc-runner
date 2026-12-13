Slurm Guide
===========

How hpc-runner maps jobs to Slurm (``sbatch``, ``srun``, ``sacct``, ``squeue``,
``scontrol``, ``scancel``).

Requirements
------------

- **Slurm 22.05 or later** (tested against 22.05 and 24.11 in CI).
- **Accounting enabled** (``sacct`` usable on the submit host).
- **Shared filesystem** for scripts, working directories, and output files.

.. code-block:: toml

   config_version = 1
   scheduler = "slurm"

   [schedulers.slurm]
   memory_per = "job"              # or "cpu" for --mem-per-cpu
   kill_invalid_dependents = true

How each option reaches Slurm
-----------------------------

Batch jobs submit with ``sbatch <script>`` (all options are ``#SBATCH`` lines).
Interactive jobs run ``srun ... <script>`` (adding ``--pty`` only when stdin
and stdout are terminals). ``--chdir`` is always sent.

.. list-table::
   :header-rows: 1
   :widths: 22 38 40

   * - Option
     - Slurm flag
     - Notes
   * - ``name``
     - ``--job-name=NAME``
     - Sanitised (whitespace, ``/``, quotes, ``\``, ``#`` -> ``_``).
   * - ``cpu``
     - ``--cpus-per-task=N --ntasks=1``
     - Always sent (``N = 1`` if unset). For MPI, pass ``--nodes``/``--ntasks``
       via ``scheduler_args``.
   * - ``mem``
     - ``--mem=MB``
     - Rounded up to whole MB (never 0). With ``memory_per = "cpu"``, divided
       by ``cpu`` and sent as ``--mem-per-cpu=MB``.
   * - ``time``
     - ``--time=D-HH:MM:SS``
     - ``4h`` -> ``0-04:00:00``; ``24h`` -> ``1-00:00:00``.
   * - ``queue``
     - ``--partition=NAME``
     -
   * - ``project``
     - ``--account=NAME``
     -
   * - ``workdir``
     - ``--chdir=PATH``
     - Always sent.
   * - ``stdout``
     - ``--output=PATH``
     - Batch only; always absolute. Without ``stderr``, Slurm merges both.
   * - ``stderr``
     - ``--error=PATH``
     - Batch only.
   * - ``inherit_env``
     - ``--export=ALL`` when true, ``--export=NONE`` when false
     -
   * - ``env_passthrough``
     - ``--export=NAME=value,...``
     - Used only with ``inherit_env = false``. Values containing ``,`` are refused.
   * - ``licenses``
     - ``-L name:N,name:N``
     -
   * - ``devices``
     - ``--gres=name:N,name:N``
     -
   * - ``features``
     - ``-C name&name``
     -
   * - ``array``
     - ``--array=START-END[:STEP][%MAX]``
     - Batch only.
   * - ``dependencies``
     - ``--dependency=TYPE:ID[:ID...][,TYPE:ID...]``
     - Batch only.
   * - ``scheduler_args``
     - the arguments as given
     - After hpc-runner's own flags.

Scheduler settings
------------------

.. list-table::
   :header-rows: 1
   :widths: 28 20 12 40

   * - Key
     - Values
     - Default
     - Meaning
   * - ``memory_per``
     - ``"job"`` or ``"cpu"``
     - ``"job"``
     - ``"job"`` sends ``--mem``; ``"cpu"`` divides by ``cpu`` and sends
       ``--mem-per-cpu``.
   * - ``kill_invalid_dependents``
     - ``true`` or ``false``
     - ``true``
     - ``true`` sends ``--kill-on-invalid-dep=yes`` with dependencies so
       unsatisfiable dependents are cancelled and reported as ``SKIPPED``.

``${hpc.*}`` variables
----------------------

.. list-table::
   :header-rows: 1
   :widths: 22 48 30

   * - Variable
     - In the script
     - In an output path
   * - ``${hpc.cpus}``
     - ``$SLURM_CPUS_PER_TASK``
     - not allowed
   * - ``${hpc.job_id}``
     - ``${SLURM_ARRAY_JOB_ID:-$SLURM_JOB_ID}``
     - ``%j``; ``%A`` for an array
   * - ``${hpc.task_id}``
     - ``$SLURM_ARRAY_TASK_ID``
     - ``%a``
   * - ``${hpc.job_name}``
     - ``$SLURM_JOB_NAME``
     - ``%x``
   * - ``${hpc.tmpdir}``
     - ``$TMPDIR``
     - not allowed
   * - ``${hpc.host}``
     - ``$SLURMD_NODENAME``
     - ``%N``

``${hpc.tmpdir}`` is plain ``$TMPDIR``; hpc-runner creates and removes no
scratch directory.

Notes and quirks
----------------

- **``#SBATCH`` characters:** batch values (``workdir``, ``queue``, ``project``,
  output paths, ``env_passthrough``, licence/device/feature names) containing
  whitespace, quotes, ``\``, or ``#`` are refused before ``sbatch`` with
  ``SubmissionError``. Interactive ``srun`` accepts them.
- **Environment:** batch scripts export ``SRUN_CPUS_PER_TASK=$SLURM_CPUS_PER_TASK``
  and ``SLURM_EXPORT_ENV=ALL`` for any ``srun`` inside your command. Do not
  combine hpc-runner with ``SBATCH_*`` variables in your shell profile. For
  interactive jobs with ``inherit_env = false``, include ``HOME``, ``USER``,
  and ``LOGNAME`` in ``env_passthrough`` if your tools need them.
- **MPI / multi-node:** pass Slurm flags via ``scheduler_args``:

.. code-block:: toml

   [types.mpi]
   scheduler_args = ["--nodes=2", "--ntasks=32"]

- **Arrays:** task ids are ``<id>_<index>``. ``hpc status`` and ``hpc monitor``
  list an array as one row; ``hpc status <id>`` lists every task (including
  pending/running); ``hpc status --history`` lists one row per task.
- **Dependencies:** all four types (``afterok``, ``afterany``, ``afternotok``,
  ``after``) map directly to ``--dependency``. Skipped jobs are not returned by
  ``hpc status --history`` (a ``sacct -S`` behaviour), but ``hpc status <id>``
  shows them.

Job status
----------

Status comes from ``sacct`` (retrying up to 10 s for a newly submitted job not
yet in accounting; ``hpc status <id>`` checks ``scontrol`` + ``sacct`` once
each without waiting):

.. list-table::
   :header-rows: 1
   :widths: 62 38

   * - Slurm state
     - hpc-runner status
   * - ``PENDING``, ``REQUEUED``, ``REQUEUE_HOLD``, ``REQUEUE_FED``,
       ``RESV_DEL_HOLD``
     - ``PENDING``
   * - ``RUNNING``, ``CONFIGURING``, ``COMPLETING``, ``SIGNALING``,
       ``STAGE_OUT``, ``RESIZING``
     - ``RUNNING``
   * - ``SUSPENDED``, ``STOPPED``
     - ``SUSPENDED``
   * - ``COMPLETED``
     - ``COMPLETED``
   * - ``FAILED``, ``NODE_FAIL``, ``BOOT_FAIL``, ``SPECIAL_EXIT``
     - ``FAILED``
   * - ``CANCELLED by <uid>``, ``PREEMPTED``, ``REVOKED``
     - ``CANCELLED``
   * - ``CANCELLED``
     - ``SKIPPED``
   * - ``TIMEOUT``, ``DEADLINE``
     - ``TIMEOUT``
   * - ``OUT_OF_MEMORY``
     - ``KILLED``
   * - anything else
     - ``UNKNOWN``

Slurm's exact state (e.g. ``OUT_OF_MEMORY``, ``CANCELLED by 1003``,
``NODE_FAIL``) is shown in ``hpc status <id> --verbose`` and under ``details``
in ``--json``.

Exit codes
----------

Slurm stores ``exit:signal`` (``N:S``). hpc-runner reports ``N`` when ``S == 0``
and ``128 + S`` otherwise (``None`` for jobs that never ran). Two Slurm quirks
cause numbers to differ depending on where you look—**test ``status``, not the
exit code**, to tell why a job ended:

.. list-table::
   :header-rows: 1
   :widths: 46 13 13 15 13

   * - Where you look
     - Time limit
     - Over memory
     - Cancelled while running
     - Script exits 137
   * - ``hpc run --batch --wait``, ``submit(job, wait=True)``
     - 1
     - 1
     - 1
     - 137
   * - ``result.wait()`` then ``result.exit_code``; ``hpc status <id>``
       while controller remembers job
     - 143
     - 253
     - 143
     - 137
   * - ``hpc status <id>`` after that; ``hpc status --history``
     - 143
     - 253
     - 143
     - 9

(``sacct`` subtracts 128 when printing exit statuses >= 128; ``sbatch --wait``
returns 1 for scheduler-terminated jobs.)

Out of scope
------------

Not supported or tested: heterogeneous jobs, federated clusters, ``salloc``,
``srun --x11``, ``hpc run`` from inside a running job, and dependencies on jobs
the controller no longer remembers.

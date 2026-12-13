SGE Guide
=========

How hpc-runner maps jobs to Sun Grid Engine / Open Grid Scheduler (``qsub``,
``qrsh``, ``qstat``, ``qacct``, ``qdel``).

Requirements
------------

- **Accounting enabled** (``qacct`` usable on the submit host).
- **Shared filesystem** for scripts, working directories, output files, and
  exit sentinels.

.. code-block:: toml

   config_version = 1
   scheduler = "sge"

   [schedulers.sge]
   parallel_environment = "smp"
   memory_resource = "mem_free"
   time_resource = "h_rt"
   memory_per = "job"           # or "slot" for a per-slot consumable like h_vmem

How each option reaches SGE
---------------------------

Batch jobs submit with ``qsub <script>`` (all options are ``#$`` directives in
the script). Interactive jobs run ``qrsh -now no ... <script>`` with options on
the command line. ``-cwd`` is always sent (and ``#$ -S /bin/bash`` for batch).

.. list-table::
   :header-rows: 1
   :widths: 22 38 40

   * - Option
     - SGE flag
     - Notes
   * - ``name``
     - ``-N NAME``
     - Sanitised (leading digit prefixed with ``j``; invalid chars -> ``_``).
   * - ``cpu``
     - ``-pe <pe> N``
     - PE from ``[schedulers.sge].parallel_environment`` (default ``smp``).
   * - ``mem``
     - ``-l <mem_res>=SIZE``
     - Largest exact binary unit (``1.5G`` -> ``1536M``). Divided by ``cpu``
       when ``memory_per = "slot"``.
   * - ``time``
     - ``-l <time_res>=H:MM:SS``
     - Unbounded hours (``2d`` -> ``48:00:00``).
   * - ``queue``
     - ``-q NAME``
     -
   * - ``project``
     - ``-P NAME``
     -
   * - ``workdir``
     - ``-cwd``
     - Always sent (``qsub``/``qrsh`` runs in ``workdir``).
   * - ``stdout``
     - ``-o PATH``
     - Batch only; always absolute. Without ``stderr``, ``-j y`` merges stderr.
   * - ``stderr``
     - ``-e PATH``
     - Batch only; disables ``-j y``.
   * - ``inherit_env``
     - ``-V`` when true
     - Omitted when false.
   * - ``env_passthrough``
     - ``-v NAME=value``
     - Used only with ``inherit_env = false``.
   * - ``licenses``
     - ``-l name=N``
     - One ``-l`` per entry.
   * - ``devices``
     - ``-l name=N``
     - One ``-l`` per entry.
   * - ``features``
     - ``-l name=1``
     - SGE reads ``=1`` on a boolean complex as ``TRUE``.
   * - ``array``
     - ``-t START-END[:STEP]`` (+ ``-tc MAX``)
     - Batch only.
   * - ``dependencies``
     - ``-hold_jid ID,...``
     - Batch only; ``afterok``/``afternotok`` emulated via exit sentinels.
   * - ``scheduler_args``
     - passed as given
     - Appended after hpc-runner's own flags.

Scheduler settings
------------------

.. list-table::
   :header-rows: 1
   :widths: 26 16 12 46

   * - Key
     - Values
     - Default
     - Meaning
   * - ``parallel_environment``
     - string
     - ``"smp"``
     - PE for ``-pe <pe> <cpu>``.
   * - ``memory_resource``
     - string
     - ``"mem_free"``
     - Complex name for ``mem`` (e.g. ``h_vmem``, ``virtual_free``).
   * - ``time_resource``
     - string
     - ``"h_rt"``
     - Complex name for ``time``.
   * - ``memory_per``
     - ``"job"`` or ``"slot"``
     - ``"job"``
     - ``"slot"`` divides ``mem`` by ``cpu`` (rounded up) for per-slot
       consumables.
   * - ``emulate_afterok``
     - boolean
     - ``true``
     - Write exit sentinels and guard ``afterok``/``afternotok`` dependents.
       With ``false``, only ``afterany`` is accepted.
   * - ``sentinel_ttl_days``
     - integer >= 1
     - ``30``
     - Days after which old exit sentinels are swept on scheduler init.

``${hpc.*}`` variables
----------------------

.. list-table::
   :header-rows: 1
   :widths: 22 48 30

   * - Variable
     - In the script
     - In an output path
   * - ``${hpc.cpus}``
     - ``$NSLOTS``
     - not allowed
   * - ``${hpc.job_id}``
     - ``$JOB_ID``
     - ``$JOB_ID``
   * - ``${hpc.task_id}``
     - ``$SGE_TASK_ID``
     - ``$TASK_ID``
   * - ``${hpc.job_name}``
     - ``$JOB_NAME``
     - ``$JOB_NAME``
   * - ``${hpc.tmpdir}``
     - ``$TMPDIR``
     - not allowed
   * - ``${hpc.host}``
     - ``$HOSTNAME``
     - ``$HOSTNAME``

Directive quoting and names
---------------------------

``#$`` lines do not support arbitrary whitespace, so batch values with spaces
(e.g. a working directory or queue containing a space) are refused before
``qsub`` with ``SubmissionError``.

Job names are sanitised automatically: a leading digit gets a ``j`` prefix and
disallowed characters (whitespace, ``/``, ``:``, ``@``, ``\``, ``*``, ``?``)
become ``_``.

Interactive jobs
----------------

Interactive jobs pass ``qrsh -now no`` so they queue until a slot is free
instead of failing immediately. Pass ``-S '-now y'`` to restore SGE's
immediate-fail behaviour.

Dependencies and exit sentinels
-------------------------------

SGE's ``-hold_jid`` is ``afterany``. With ``emulate_afterok = true`` (default):

- Every batch job writes its exit code to ``<exit_dir>/<JOB_ID>.rc``
  (``<JOB_ID>.<TASK>.rc`` for arrays), where ``exit_dir`` is ``$HPC_EXIT_DIR``
  or ``~/.cache/hpc-runner/exit``.
- ``afterok`` and ``afternotok`` dependents run a guard at the top of their
  script (waiting up to 15 s per sentinel for NFS visibility). If a dependency
  is unsatisfied, the job exits with reserved code **113** and reports
  ``JobStatus.SKIPPED`` (propagating to downstream ``afterok`` dependents).
- ``after`` (start-after) cannot be expressed with ``-hold_jid`` and raises
  ``NotSupportedError``.

Job status and waited submission
--------------------------------

- Active status comes from ``qstat -xml -u '*'`` (batched); finished jobs come
  from ``qacct``.
- Between leaving ``qstat`` and appearing in ``qacct`` (``flush_time``), a job
  briefly reports ``UNKNOWN``; ``wait()`` rides this out (``unknown_after``).
- ``qacct`` ``failed`` codes 37 (or 100 with ``deleted_by execd@<host>`` on
  Open Cluster Scheduler) map to ``KILLED``; signal deaths report
  ``128 + signal`` and ``FAILED``; other non-zero failure codes (e.g. node loss
  ``failed 19``) map to ``FAILED``.
- ``hpc run --batch --wait`` and ``submit(job, wait=True)`` use
  ``qsub -sync y``. Interrupting ``qsub -sync y`` deletes the job; on Open
  Cluster Scheduler 9, an ordinary user's ``qsub -sync y`` can take ~30 s
  after job exit to return.

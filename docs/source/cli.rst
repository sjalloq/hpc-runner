CLI Reference
=============

The entry point is ``hpc``. Errors print as ``error: <message>`` and exit 1
(usage errors exit 2).

Global options
--------------

Placed before the subcommand:

- ``--config PATH``: read this config file only (skips discovery)
- ``--verbose``: log every scheduler command to stderr and show full scheduler
  errors and module output
- ``--trace DIR``: write JSON records of this command, its config, environment,
  scheduler calls, and generated script under ``DIR`` (not supported for
  ``hpc monitor``; nothing is scrubbed—review before sharing)
- ``--version``: print version and exit

``hpc run``
-----------

Run a command on the cluster. Interactive by default (``qrsh`` / ``srun``);
use ``--batch`` to submit and return immediately. Array jobs are always batch.

.. code-block:: bash

   hpc run xterm
   hpc run --batch --cpu 4 --mem 16G --time 2:00:00 python train.py
   hpc run --batch --wait -t lint make lint
   hpc run --batch -a 1-100%10 --depend afterok:1234 python sim.py
   hpc run --dry-run --cpu 8 cargo build -j '${hpc.cpus}'
   hpc run -S '-l scratch=50G' make -j8 sim

Options stop at the first non-option word, so the command's own flags pass
through untouched (``hpc run make -j4 sim``). Prefix a command starting with
``-`` using ``--`` (``hpc run -- -h``).

**Options:**

- ``-N, --name TEXT``: job name (default: ``<user>_<first command word>``)
- ``-c, --cpu N``: number of CPUs / slots (whole number)
- ``-m, --mem TEXT``: memory for the whole job (e.g. ``16G``, ``1.5GiB``; :ref:`memory-and-time`)
- ``-T, --time TEXT``: time limit (e.g. ``4:00:00``, ``4h``, ``1h30m``; bare integer is an error)
- ``-q, --queue TEXT``: queue (SGE) or partition (Slurm)
- ``-p, --project TEXT``: project (SGE) or account (Slurm)
- ``-d, --directory PATH``: working directory
- ``-t, --type TEXT``: named job type from config
- ``-o, --stdout TEXT``: stdout file pattern, batch only (default: ``${hpc.job_name}.${hpc.job_id}.out``)
- ``-e, --stderr TEXT``: separate stderr file pattern (default: merged into stdout)
- ``-a, --array TEXT``: array range ``START-END[:STEP][%MAX]`` (implies batch)
- ``-E, --env KEY=VALUE``: set an environment variable (repeatable; adds to config ``env_vars``)
- ``--license NAME=N``: request ``N`` of a licence (repeatable; adds to config ``licenses``)
- ``--device NAME=N``: request ``N`` of a device (repeatable; adds to config ``devices``)
- ``--feature NAME``: request a node feature (repeatable; adds to config ``features``)
- ``-D, --depend TEXT``: dependency, repeatable: ``ID`` (``afterok``) or
  ``TYPE:ID[:ID...][,TYPE:ID...]`` (e.g. ``afterok:123:124,afterany:125``)
- ``-S, --scheduler-args 'FLAGS'``: raw scheduler flags as a quoted string
  (repeatable; appended to config ``scheduler_args``; ignored by ``local``)
- ``-b, --batch``: submit as a batch job and return immediately
- ``-w, --wait``: with ``--batch`` or ``--array``, wait until completion
  (``qsub -sync y`` / ``sbatch --wait``)
- ``--dry-run``: print the submit command, resolved resources, and generated
  script without submitting
- ``--keep-script``: keep the generated script on disk (use ``--verbose`` to
  see its path)

**Exit codes:**

- Interactive runs and ``--batch --wait`` exit with the command's exit code
  (``128 + N`` for signal ``N``; 1 if the job never ran, was skipped, or was
  ended by the scheduler with no exit code—see :doc:`slurm` for Slurm details).
- An array with ``--wait`` exits 0 only if every task completed, else 1.
- ``--batch`` without ``--wait`` exits 0 once submitted.

**Runtime variables in commands:**

Nothing in ``COMMAND`` is expanded by ``hpc`` except ``${hpc.*}`` references
(:ref:`variable-expansion`). Single-quote them so your local shell does not
expand them first:

.. code-block:: bash

   hpc run --cpu 8 cargo build -j '${hpc.cpus}'

``hpc status``
--------------

List active jobs, recent history, or details for one job:

.. code-block:: bash

   hpc status                       # your active jobs
   hpc status --all                 # all users' active jobs
   hpc status --history --since 2h  # completed jobs in the last 2 hours
   hpc status 12345                 # details for one job (includes task table for arrays)
   hpc status 12345 --verbose       # include scheduler-specific fields
   hpc status --json                # machine-readable JSON output

Options: ``-H/--history``, ``-s/--since TEXT`` (e.g. ``30m``, ``2h``, ``1d``;
implies ``--history``), ``-a/--all``, ``-j/--json``, ``-v/--verbose``.

``hpc cancel``
--------------

Cancel jobs by id or filter. Matching jobs are listed and confirmed once unless
``--force`` is given:

.. code-block:: bash

   hpc cancel 1234 1235             # cancel by job id
   hpc cancel 1234 --force          # skip confirmation
   hpc cancel -N 'sim_.*'           # cancel active jobs matching regex
   hpc cancel --all --pending       # cancel all your pending jobs

Options: ``-N/--name REGEX``, ``-a/--all``, ``-p/--pending``, ``-r/--running``,
``--force``.

``hpc config``
--------------

.. code-block:: bash

   hpc config init                      # write a starter hpc-runner.toml
   hpc config check [PATH]              # validate config; exit 1 on errors
   hpc config path [--all]              # print discovered config file(s)
   hpc config show [--raw]              # print merged (or raw) config
   hpc config resolve [-t TYPE] CMD...  # show resolved job fields and which layer set each

``hpc monitor``
---------------

.. code-block:: bash

   hpc monitor [--refresh SECONDS]

Launches the interactive Textual TUI; see :doc:`monitor`.

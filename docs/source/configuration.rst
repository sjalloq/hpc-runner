Configuration
=============

hpc-runner reads a TOML config file (``config_version = 1``) that defines your
scheduler, site defaults, tools, and named job types. Every load validates the
schema and reports typos with file and line numbers.

Config discovery
----------------

Up to two files are read, in order:

1. **Project file:** ``$HPC_RUNNER_CONFIG`` if set and it exists, else
   ``<git root>/hpc-runner.toml``.
2. **Local file:** ``./hpc-runner.toml`` in the current directory (if different
   from the project file). When a project file is present, the local file may
   contain only ``config_version``, ``[tools.*]``, and ``[types.*]``—scheduler
   and site settings belong in the project file. With no project file,
   ``./hpc-runner.toml`` is read as a whole config.

``--config PATH`` reads that one file and skips discovery. Check which files
are active with ``hpc config path --all`` and validate with ``hpc config check``.

Quick example
-------------

.. code-block:: toml

   config_version = 1
   scheduler = "sge"           # "sge", "slurm", or "local"; never guessed
   # module_init_script = "/etc/profile.d/modules.sh"

   [defaults]
   cpu = 1
   mem = "4G"
   time = "1:00:00"
   queue = "batch.q"
   modules_path = ["/site/modulefiles"]
   modules = ["gcc/12.2"]

   [schedulers.sge]
   parallel_environment = "smp"
   memory_resource = "mem_free"
   time_resource = "h_rt"

   [tools.xcelium]
   commands = ["xrun", "xmvlog", "xmelab", "simvision"]
   modules = ["xcelium/23.09"]
   licenses = { xcelium_lic = 1 }
   cpu = 4
   mem = "16G"

   [tools.slang]
   modules = ["slang/0.9"]

   [types.lint]
   tools = ["xcelium", "slang"]
   cpu = 2

.. _how-jobs-pick-up-config:
.. _layer-rules:

Layering and how keys combine
-----------------------------

Every job resolves through a fixed chain of layers, least specific first,
ending with the CLI flags or ``JobSpec``:

.. code-block:: text

   without -t:  defaults -> tools.<tool> -> tools.<tool>.options.<first match> -> spec
   with -t T:   defaults -> tools.<each of types.T.tools, in order> -> types.T -> spec

When ``-t TYPE`` is given, tool auto-detection from the command is skipped—the
type defines the whole flow. Inspect what any command gets with
``hpc config resolve [-t TYPE] CMD...``.

**How keys combine across layers:**

- **Additive:** ``modules``, ``licenses``, ``devices``, ``features``,
  ``env_vars``, and ``scheduler_args`` accumulate across layers (including
  local overrides and CLI flags):

  - ``modules``: appends; a newer version of the same module replaces the
    earlier one (``xcelium/24.03`` replaces ``eda/xcelium/23.09``). Two
    versions of one module in the same layer is an error.
  - ``features``: appends and deduplicates (first occurrence kept).
  - ``scheduler_args``: appends in order (duplicates kept, e.g. repeated ``-l``).
  - ``licenses``, ``devices``, ``env_vars``: merge by key; a later layer wins
    for the same key.

- **Overriding:** every other key (scalars, ``env_prepend``, ``env_append``,
  ``env_unset``, ``env_passthrough``) replaces the earlier layer's value whole
  when set. Setting ``[]`` or ``{}`` clears an overriding key.
- **Defaults-only:** ``modules_path`` and ``modules_path_append`` are allowed
  only in ``[defaults]`` (or on a ``JobSpec`` in Python).

.. code-block:: toml

   [defaults]
   modules = ["gcc/12"]
   env_vars = { PROJECT = "chip" }
   features = ["bigmem"]

   [tools.xrun]
   modules = ["xcelium/23"]        # loads gcc/12, then xcelium/23
   env_vars = { MODE = "64bit" }   # sets PROJECT and MODE
   features = ["avx2"]             # requests bigmem and avx2

.. _tool-commands:
.. _tool-option-specialisation:

Tools: commands and option specialisation
-----------------------------------------

By default ``[tools.<name>]`` matches when the command's first word (path
stripped) equals ``<name>``.

- **Multiple commands:** set ``commands = [...]`` to match a suite of binaries
  under one tool entry. When ``commands`` is set, the section name is only a
  label (for ``types.*.tools``) and is matched only if listed. A command name
  may belong to at most one tool entry.
- **Option specialisation:** ``[tools.<name>.options."..."]`` adds an extra
  layer when the command's arguments contain that contiguous token sequence
  (``--flag=value`` is normalised to ``--flag value``; first match in TOML
  order wins):

.. code-block:: toml

   [tools.fusesoc]
   cpu = 2
   modules = ["fusesoc/2.0"]

   [tools.fusesoc.options."--tool slang"]
   mem = "16G"
   modules = ["slang/0.9"]          # adds slang/0.9 to fusesoc/2.0

   [tools.fusesoc.options."--tool verilator"]
   cpu = 4
   modules = ["verilator/5.0"]

.. _job-types:

Types compose tools
-------------------

A ``[types.<name>]`` entry pulls in tools by name (one level deep) and layers
its own settings on top:

.. code-block:: toml

   [tools.python]
   modules = ["python/3.11"]

   [types.gpu]
   tools = ["python"]
   queue = "gpu.q"
   cpu = 8
   mem = "64G"
   devices = { gpu = 1 }

.. _licenses-devices-features:
.. _scheduler-args:

Licences, devices, features and raw flags
-----------------------------------------

.. code-block:: toml

   [types.sim]
   licenses = { xcelium_lic = 1 }   # SGE: -l xcelium_lic=1   Slurm: -L xcelium_lic:1
   devices  = { gpu = 2 }           # SGE: -l gpu=2           Slurm: --gres=gpu:2
   features = ["bigmem"]            # SGE: -l bigmem=1        Slurm: -C bigmem
   scheduler_args = ["-p", "-500"]  # raw flags for the configured scheduler

``licenses`` and ``devices`` require whole-number counts >= 1. Use
``scheduler_args`` (or ``-S`` on the CLI) for site-specific flags hpc-runner
does not model (priority, MPI task/node layout, scratch requests, etc.).

.. _memory-and-time:

Memory and time
---------------

Both are parsed once by hpc-runner and rendered in each scheduler's format:

- ``mem``: memory for the **whole job**, regardless of ``cpu``. Binary units
  (``16G``, ``16GB``, ``16GiB``, ``4096M``, ``1.5G``, ``512K``, ``2T``; bare
  integer is bytes).
- ``time``: ``HH:MM:SS``, ``MM:SS``, ``D-HH:MM:SS``, ``D-HH:MM``, ``D-HH``, or
  unit suffixes (``90s``, ``30m``, ``4h``, ``2d``, ``1h30m``). **A bare integer
  is an error** (SGE reads it as seconds, Slurm as minutes).

.. _output-files:

Output files
------------

Batch jobs always get an explicit stdout path so ``JobResult.stdout_path`` and
``read_stdout()`` work uniformly:

.. code-block:: toml

   [defaults]
   stdout = "logs/${hpc.job_name}.${hpc.job_id}.out"
   stderr = "logs/${hpc.job_name}.${hpc.job_id}.err"  # omit to merge into stdout

- **Default:** ``${hpc.job_name}.${hpc.job_id}.out`` (relative to ``workdir``).
  Parent directories are created on the submit host before submission.
- **Arrays:** ``${hpc.task_id}`` is inserted before the last extension
  (``name.123.4.out``) unless already present in the pattern.
- **Restrictions:** ``${hpc.*}`` is allowed only in the filename (not directory
  segments); ``${hpc.cpus}`` and ``${hpc.tmpdir}`` are rejected in output paths.
  Interactive jobs write to your terminal and ignore ``stdout``/``stderr``.

.. _variable-expansion:

Variables in config values
--------------------------

Every ``$VAR`` / ``${VAR}`` in config values is expanded on the **submit host**
(undefined variables raise ``ConfigError``). Use ``$$`` for a literal ``$``.
Built-in resolver variables (take precedence over environment variables):
``${CONFIG_DIR}`` (directory of the file setting the value), ``${GIT_ROOT}``,
``${CWD}``, ``${USER}``.

Runtime values known only on the compute node use ``${hpc.*}`` (also expanded
inside ``COMMAND``):

.. list-table::
   :header-rows: 1

   * - Variable
     - Meaning
     - SGE
     - Slurm
     - local
   * - ``${hpc.cpus}``
     - CPUs granted
     - ``$NSLOTS``
     - ``$SLURM_CPUS_PER_TASK``
     - ``cpu`` (or 1)
   * - ``${hpc.job_id}``
     - job id
     - ``$JOB_ID``
     - ``${SLURM_ARRAY_JOB_ID:-$SLURM_JOB_ID}``
     - local id
   * - ``${hpc.task_id}``
     - array task index
     - ``$SGE_TASK_ID``
     - ``$SLURM_ARRAY_TASK_ID``
     - empty
   * - ``${hpc.tmpdir}``
     - job scratch dir
     - ``$TMPDIR``
     - ``$TMPDIR``
     - ``$TMPDIR``
   * - ``${hpc.job_name}``
     - job name
     - ``$JOB_NAME``
     - ``$SLURM_JOB_NAME``
     - job name
   * - ``${hpc.host}``
     - execution host
     - ``$HOSTNAME``
     - ``$SLURMD_NODENAME``
     - ``$HOSTNAME``

.. code-block:: toml

   [tools.make]
   env_vars = { MAKEFLAGS = "-j${hpc.cpus}" }

.. _environment:

Environment, modules and venv
-----------------------------

Every job script runs ``module purge`` followed by the configured ``module use``
and ``module load`` commands so tool versions come strictly from config. Module
output is suppressed unless a command fails (or ``--verbose`` is set).

- ``inherit_env = true`` (default): inherit submitting shell environment
  (SGE ``-V``, Slurm ``--export=ALL``), then purge/load modules.
- ``inherit_env = false``: clean scheduler environment; pass specific host
  variables via ``env_passthrough = ["DISPLAY", "LM_LICENSE_FILE"]``.
- Environment edits run after modules and venv in fixed order:
  ``env_unset`` -> ``env_prepend`` -> ``env_append`` -> ``env_vars``.
- ``venv``: unset captures ``$VIRTUAL_ENV``; a path activates that venv
  (``venv = "${CONFIG_DIR}/.venv"``); ``false`` disables venv activation.

.. code-block:: toml

   [types.regress]
   inherit_env = false
   env_passthrough = ["DISPLAY", "LM_LICENSE_FILE"]
   env_unset = ["http_proxy", "https_proxy"]
   venv = "${CONFIG_DIR}/.venv"

   [types.regress.env_prepend]
   PATH = "${CONFIG_DIR}/bin"

   [types.regress.env_vars]
   REGRESS_MODE = "nightly"

.. _job-rules:

Rules for every job
-------------------

Where hpc-runner refuses or ignores an option, that is a deliberate rule:

.. list-table::
   :header-rows: 1
   :widths: 45 55

   * - Rule
     - Why
   * - An interactive job's ``stdout`` and ``stderr`` are ignored.
     - Its output is your terminal; a batch file pattern from config does not
       apply.
   * - An interactive job cannot be an array (refused).
     - No scheduler runs an array from its interactive command.
   * - An interactive job cannot have dependencies (refused).
     - An interactive job runs now at your terminal; a job waiting on another
       belongs in the queue with ``--batch``.
   * - A scheduler that cannot honour an option refuses the job with
       ``NotSupportedError`` naming the option.
     - A job never silently runs with less than it asked for.

For the **local** scheduler (``scheduler = "local"``), which runs jobs on this
machine with the same modules and environment:

.. list-table::
   :header-rows: 1
   :widths: 45 55

   * - Rule
     - Why
   * - ``cpu`` is exposed as ``${hpc.cpus}``, without enforcing a core limit.
     - Tools and flows still see the requested parallelism.
   * - ``mem``, ``time``, ``queue``, ``project``, ``licenses``, ``devices``,
       ``features``, and ``scheduler_args`` are ignored.
     - There is no cluster scheduler to reserve or pass them to, so the same
       project config runs unchanged locally.
   * - Arrays and dependencies are refused.
     - There is no scheduler to fan a job out or hold it.

.. _trace-settings:

Trace settings
--------------

Record every ``hpc`` invocation and scheduler call as JSON under one directory
per day (same format as ``hpc --trace DIR``; ``hpc monitor`` and ``local`` are
not traced; nothing is scrubbed):

.. code-block:: toml

   [trace]
   enabled = false
   dir = "~/.cache/hpc-runner/trace"

.. _job-settings:

Job settings reference
----------------------

Keys accepted in ``[defaults]``, ``[tools.*]``, ``[tools.*.options.*]``, and
``[types.*]``. Structural keys: ``commands`` and ``options`` (tools only),
``tools`` (types only).

.. list-table::
   :header-rows: 1
   :widths: 20 18 14 48

   * - Key
     - Type
     - Layers
     - Meaning
   * - ``name``
     - string
     - overrides
     - Job name; expanded. Default ``<user>_<first command word>``.
   * - ``cpu``
     - integer
     - overrides
     - CPUs / slots.
   * - ``mem``
     - string
     - overrides
     - Whole-job memory (:ref:`memory-and-time`); expanded.
   * - ``time``
     - string
     - overrides
     - Wall-time limit (:ref:`memory-and-time`); expanded.
   * - ``queue``
     - string
     - overrides
     - Queue (SGE) or partition (Slurm); expanded.
   * - ``project``
     - string
     - overrides
     - Project (SGE) or account (Slurm); expanded.
   * - ``stdout``
     - string
     - overrides
     - Output file pattern (:ref:`output-files`); expanded.
   * - ``stderr``
     - string
     - overrides
     - Separate stderr pattern; omit to merge into stdout; expanded.
   * - ``inherit_env``
     - boolean
     - overrides
     - Inherit submit-host environment (default ``true``).
   * - ``workdir``
     - string
     - overrides
     - Working directory, relative to submit dir; expanded.
   * - ``venv``
     - path or ``false``
     - overrides
     - Virtualenv to activate; unset captures ``$VIRTUAL_ENV``; expanded.
   * - ``env_vars``
     - table of strings
     - adds
     - Environment variables to set; expanded.
   * - ``env_prepend``
     - table of strings
     - overrides
     - ``:``-separated values prepended to variables; expanded.
   * - ``env_append``
     - table of strings
     - overrides
     - ``:``-separated values appended to variables; expanded.
   * - ``env_unset``
     - list of names
     - overrides
     - Variables to unset in the job.
   * - ``env_passthrough``
     - list of names
     - overrides
     - Host variables passed when ``inherit_env = false``.
   * - ``modules``
     - list of strings
     - adds
     - Modules loaded after ``module purge``; expanded.
   * - ``modules_path``
     - list of strings
     - ``[defaults]`` only
     - ``module use`` paths (searched first); expanded.
   * - ``modules_path_append``
     - list of strings
     - ``[defaults]`` only
     - ``module use --append`` paths (searched last); expanded.
   * - ``licenses``
     - table of ``name = N``
     - adds
     - Licences requested (count >= 1).
   * - ``devices``
     - table of ``name = N``
     - adds
     - Devices requested (count >= 1).
   * - ``features``
     - list of strings
     - adds
     - Node features requested by name.
   * - ``scheduler_args``
     - list of strings
     - adds
     - Raw scheduler arguments; expanded.

.. _scheduler-settings:

Scheduler settings reference
----------------------------

Site-specific settings under ``[schedulers.<name>]``. Unknown keys are errors;
a section for an unimplemented scheduler (e.g. ``[schedulers.pbs]``) warns only.

``[schedulers.sge]`` (:doc:`sge`):

.. list-table::
   :header-rows: 1
   :widths: 24 14 12 50

   * - Key
     - Type
     - Default
     - Meaning
   * - ``parallel_environment``
     - string
     - ``"smp"``
     - PE used for ``cpu`` (``-pe <pe> <cpu>``).
   * - ``memory_resource``
     - string
     - ``"mem_free"``
     - Complex name for ``mem``.
   * - ``time_resource``
     - string
     - ``"h_rt"``
     - Complex name for ``time``.
   * - ``memory_per``
     - ``"job"`` | ``"slot"``
     - ``"job"``
     - ``"slot"`` divides ``mem`` by ``cpu`` for per-slot consumables.
   * - ``emulate_afterok``
     - boolean
     - ``true``
     - Emulate ``afterok``/``afternotok`` via exit sentinels.
   * - ``sentinel_ttl_days``
     - integer >= 1
     - ``30``
     - Age in days after which old exit sentinels are swept.

``[schedulers.slurm]`` (:doc:`slurm`):

.. list-table::
   :header-rows: 1
   :widths: 24 14 12 50

   * - Key
     - Type
     - Default
     - Meaning
   * - ``memory_per``
     - ``"job"`` | ``"cpu"``
     - ``"job"``
     - ``"job"`` sends ``--mem``; ``"cpu"`` divides by ``cpu`` and sends ``--mem-per-cpu``.
   * - ``kill_invalid_dependents``
     - boolean
     - ``true``
     - Send ``--kill-on-invalid-dep=yes`` with dependencies.

``[schedulers.local]`` has no settings.

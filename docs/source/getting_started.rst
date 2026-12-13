Getting Started
===============

Install
-------

.. code-block:: bash

   pipx install hpc-runner     # or: pip install hpc-runner

Create a config
---------------

Generate a starter ``hpc-runner.toml`` in the current directory (run it at
your git root to make it the project config; safe to commit):

.. code-block:: bash

   hpc config init

Pick your scheduler (``"sge"``, ``"slurm"``, or ``"local"``) and set site
defaults. hpc-runner never guesses the scheduler from ``PATH``:

.. code-block:: toml

   config_version = 1
   scheduler = "sge"           # or "slurm" or "local"

   [defaults]
   cpu = 1
   mem = "4G"
   time = "1:00:00"
   queue = "batch.q"

   [schedulers.sge]
   parallel_environment = "smp"
   memory_resource = "mem_free"
   time_resource = "h_rt"

Validate after editing:

.. code-block:: bash

   hpc config check

You can override the scheduler per command with ``HPC_SCHEDULER``—for example,
to run locally with the same module environment:

.. code-block:: bash

   HPC_SCHEDULER=local hpc run make sim

Run your first jobs
-------------------

.. code-block:: bash

   # Interactive (default): output streams here, hpc waits for completion
   hpc run python -c 'print("hello")'

   # Batch: submit and return immediately
   hpc run --batch python train.py

   # Batch and wait until finished (exits with the job's exit code)
   hpc run --batch --wait python train.py

   # Preview the submit command and generated script without submitting
   hpc run --dry-run --cpu 4 --mem 16G python train.py

   # Use a named job type from config
   hpc run --batch -t gpu python train.py

   # Pass raw scheduler flags as a quoted string
   hpc run -S '-l scratch=50G' python train.py      # SGE
   hpc run -S '--nice=500' python train.py          # Slurm

Pass the command as separate words, as you would type it (not wrapped in one
quoted string). See :doc:`configuration` and :doc:`cli` for details.

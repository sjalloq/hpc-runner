HPC Runner
==========

**hpc-runner** submits jobs to an HPC scheduler (SGE or Slurm) by tool name or
job type. You define each tool's resources and Environment Modules once in
``hpc-runner.toml``, and ``hpc run`` generates the matching scheduler
submission so every user gets the same environment.

.. code-block:: bash

   hpc run xrun -f top.f                    # interactive (default)
   hpc run --batch -t lint make lint        # batch, using a named job type
   hpc run --dry-run --cpu 4 make sim       # preview command and script

Scheduler compatibility
-----------------------

.. list-table::
   :header-rows: 1
   :widths: 30 15 55

   * - Scheduler
     - Status
     - Notes
   * - Sun Grid Engine / Open Grid Scheduler
     - Supported
     - ``qsub``, ``qrsh``, ``qstat``, ``qacct``, ``qdel``. Tested against
       gridengine 8.1.9 and Open Cluster Scheduler in CI; see :doc:`sge`.
   * - Slurm
     - Supported
     - ``sbatch``, ``srun``, ``sacct``, ``squeue``, ``scontrol``, ``scancel``.
       Tested against Slurm 22.05 and 24.11 in CI; see :doc:`slurm`.
   * - Local
     - Supported
     - Runs the generated script on this machine with the same module
       environment, for workstations without a scheduler.
   * - PBS / Torque
     - Planned
     -

.. toctree::
   :maxdepth: 2
   :caption: Contents:

   getting_started
   configuration
   cli
   sge
   slurm
   programmatic_api
   monitor
   development

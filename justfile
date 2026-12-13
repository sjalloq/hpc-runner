# Common flows. `just` lists them; `source sourceme` creates .venv first.
#
# Run one pytest recipe at a time: parallel runs have crashed this machine.
# The integration recipes need Docker (your user in the `docker` group).

bin     := justfile_directory() / ".venv/bin"
testbed := bin / "python -m hpc_runner._testbed"

# List the recipes
default:
    @just --list --unsorted

# --- Checks (what CI's lint and test jobs run) ---

# Unit suite; arguments go to pytest: just test -k resolve -x
test *args:
    {{ bin }}/pytest {{ args }}

# Ruff lint, format check and mypy
lint:
    {{ bin }}/ruff check src/hpc_runner tests
    {{ bin }}/ruff format --check src/hpc_runner tests
    {{ bin }}/mypy src/hpc_runner

# Reformat the code
fmt:
    {{ bin }}/ruff format src/hpc_runner tests

# Build the docs; warnings are errors
docs:
    PATH="{{ bin }}:$PATH" make -C docs html SPHINXOPTS="-W --keep-going"

# Everything to run before a commit: lint, unit suite, docs
check: lint test docs

# Rewrite the golden scripts; only after an intended template change
update-golden:
    {{ bin }}/pytest tests/unit/test_golden.py --update-golden

# --- Integration (Docker testbed) ---
# scheduler: sge | slurm.  flavour: sge soge (default), ocs; slurm 24.11 (default), 22.05.

# Integration suite on one stack, brought up and taken down: just integration slurm 22.05 -k array
integration scheduler="sge" flavour="" *args:
    {{ testbed }} --scheduler {{ scheduler }} {{ if flavour == "" { "" } else { "--flavour " + flavour } }} pytest --up {{ if args == "" { "" } else { "-- " + args } }}

# Integration suite on all four stacks, one after the other
integration-all:
    just integration sge soge
    just integration sge ocs
    just integration slurm 24.11
    just integration slurm 22.05

# The slow_accounting tests only, on a stack started with the 15 s accounting flush
integration-slow scheduler="sge" flavour="":
    {{ testbed }} --scheduler {{ scheduler }} {{ if flavour == "" { "" } else { "--flavour " + flavour } }} pytest --up --slow-accounting

# Start a stack and leave it running
up scheduler="sge" flavour="":
    {{ testbed }} --scheduler {{ scheduler }} {{ if flavour == "" { "" } else { "--flavour " + flavour } }} up

# Integration suite on a stack that is already up: just integration-on sge ocs -k status -x
integration-on scheduler="sge" flavour="" *args:
    {{ testbed }} --scheduler {{ scheduler }} {{ if flavour == "" { "" } else { "--flavour " + flavour } }} pytest {{ if args == "" { "" } else { "-- " + args } }}

# A shell in the stack's login container
shell scheduler="sge" flavour="":
    {{ testbed }} --scheduler {{ scheduler }} {{ if flavour == "" { "" } else { "--flavour " + flavour } }} shell

# Regenerate tests/unit/fixtures/<scheduler>/<flavour>/ from a running stack
capture scheduler="sge" flavour="":
    {{ testbed }} --scheduler {{ scheduler }} {{ if flavour == "" { "" } else { "--flavour " + flavour } }} capture

# Remove a stack's containers, network and volumes
down scheduler="sge" flavour="":
    {{ testbed }} --scheduler {{ scheduler }} {{ if flavour == "" { "" } else { "--flavour " + flavour } }} down

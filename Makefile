PY ?= python

.PHONY: data profile validate load reconcile test all

data:
	$(PY) -m src.data_generation.generate_sap_data

profile:
	$(PY) -m src.profiling.run_profiling

validate:
	$(PY) -m src.validation.run_validation

load:
	$(PY) -m src.load.run_load

reconcile:
	$(PY) -m src.reconciliation.run_reconciliation

test:
	$(PY) -m pytest -q

all: data profile validate reconcile test

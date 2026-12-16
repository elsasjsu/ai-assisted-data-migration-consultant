PY ?= python

.PHONY: data profile validate load load-strict reconcile mapping mapping-apply test all

data:
	$(PY) -m src.data_generation.generate_sap_data

profile:
	$(PY) -m src.profiling.run_profiling

validate:
	$(PY) -m src.validation.run_validation

load:
	$(PY) -m src.load.run_load

load-strict:
	LOAD_MAPPING_GATE=strict $(PY) -m src.load.run_load

reconcile:
	$(PY) -m src.reconciliation.run_reconciliation

mapping:
	$(PY) -m src.mapping.run_mapping suggest

mapping-apply:
	$(PY) -m src.mapping.run_mapping apply

test:
	$(PY) -m pytest -q

all: data profile validate reconcile mapping test

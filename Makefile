PY ?= python

.PHONY: data profile validate test all

data:
	$(PY) -m src.data_generation.generate_sap_data

profile:
	$(PY) -m src.profiling.run_profiling

validate:
	$(PY) -m src.validation.run_validation

test:
	$(PY) -m pytest -q

all: data profile validate test

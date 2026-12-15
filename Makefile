PY ?= python

.PHONY: data profile test all

data:
	$(PY) -m src.data_generation.generate_sap_data

profile:
	$(PY) -m src.profiling.run_profiling

test:
	$(PY) -m pytest -q

all: data profile test

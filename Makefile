PY ?= python

.PHONY: data test

data:
	$(PY) -m src.data_generation.generate_sap_data

test:
	$(PY) -m pytest -q

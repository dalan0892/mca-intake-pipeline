.PHONY: install lint format typecheck test check

install:
	pip install -e ".[dev]"
	pre-commit install

lint:
	ruff check .
	ruff format --check .

format:
	ruff check --fix .
	ruff format .

typecheck:
	mypy

test:
	pytest --cov=mca_intake --cov-report=term-missing

check: lint typecheck test

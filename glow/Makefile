VENV = .venv
PYTHON = $(VENV)/bin/python
PYTEST = $(VENV)/bin/pytest
SYSTEM_PYTHON ?= python3
FILE ?= examples/blink.glow
ARGS ?=

.PHONY: all help venv run test test-cov clean

all: help

help:
	@echo "Доступные команды:"
	@echo "  make                     Показать эту справку"
	@echo "  make venv                Создать .venv и установить зависимости тестов"
	@echo "  make run [FILE=path]     Запустить интерпретатор (по умолчанию examples/blink.glow)"
	@echo "  make run FILE=... ARGS='--device /dev/pts/13'  Запустить на устройстве"
	@echo "  make test                Запустить тесты (создаст .venv при необходимости)"
	@echo "  make test-cov            Запустить тесты с отчётом о покрытии"
	@echo "  make clean               Удалить .venv, кэши и отчёт о покрытии"

$(VENV)/bin/activate: requirements.txt
	$(SYSTEM_PYTHON) -m venv $(VENV)
	$(VENV)/bin/pip install --upgrade pip
	$(VENV)/bin/pip install -r requirements.txt
	@touch $(VENV)/bin/activate

venv: $(VENV)/bin/activate

run: venv
	$(PYTHON) main.py "$(FILE)" $(ARGS)

test: venv
	PYTHONPATH=.. $(PYTEST) tests

test-cov: venv
	PYTHONPATH=.. $(PYTEST) --cov=glow.main --cov-branch --cov-report=term-missing tests

clean:
	rm -rf $(VENV) .pytest_cache .coverage htmlcov __pycache__ tests/__pycache__

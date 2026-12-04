VENV = .venv
PYTHON = $(VENV)/bin/python
PYTEST = $(VENV)/bin/pytest
SYSTEM_PYTHON ?= python3
FILE ?= test_input.txt

.PHONY: all help venv run test test-cov clean

all: help

help:
	@echo "Доступные команды:"
	@echo "  make                     Показать эту справку"
	@echo "  make venv                Создать .venv и установить зависимости"
	@echo "  make run [FILE=path]     Запустить интерпретатор (по умолчанию test_input.txt)"
	@echo "  make test                Запустить тесты (автоматически создаст .venv при необходимости)"
	@echo "  make test-cov            Запустить тесты с отчётом о покрытии"
	@echo "  make clean               Удалить виртуальное окружение .venv и кэш тестов"

$(VENV)/bin/activate: requirements.txt
	$(SYSTEM_PYTHON) -m venv $(VENV)
	$(VENV)/bin/pip install --upgrade pip
	$(VENV)/bin/pip install -r requirements.txt
	@touch $(VENV)/bin/activate

venv: $(VENV)/bin/activate

run: venv
	$(PYTHON) main.py $(FILE)

test: venv
	PYTHONPATH=.. $(PYTEST) tests

test-cov: venv
	PYTHONPATH=.. $(PYTEST) --cov=. --cov-branch --cov-report=term-missing tests

clean:
	rm -rf $(VENV) .pytest_cache .coverage __pycache__ tests/__pycache__

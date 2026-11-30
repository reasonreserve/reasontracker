.PHONY: run test

run:
	@if command -v uv >/dev/null 2>&1; then \
		cd server && uv sync && uv run reasontracker; \
	else \
		PYTHONPATH=server python3 -m reasontracker; \
	fi

test:
	@if command -v uv >/dev/null 2>&1; then \
		cd server && uv sync && uv run python -m unittest discover -s tests -v; \
	else \
		PYTHONPATH=server python3 -m unittest discover -s server/tests -v; \
	fi

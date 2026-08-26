.PHONY: demo test

# Replay the whole story in a temp directory, no installation needed.
demo:
	bash examples/two-agents-one-file/run.sh

test:
	python3 -m pytest -q

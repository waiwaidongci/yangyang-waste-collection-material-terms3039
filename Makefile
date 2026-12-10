.PHONY: test demo run bulletin-demo bulletin-test fixture

test:
	python3 -m unittest
demo:
	python3 -m service demo
run:
	python3 -m service serve
bulletin-demo:
	python3 -m service --db state/bulletin-demo.sqlite3 demo --scenario fixtures/bulletin-demo.json
bulletin-test:
	python3 -m unittest tests.test_bulletin -v
fixture:
	python3 scripts/generate_placement_fixture.py

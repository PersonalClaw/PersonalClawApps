# The apps gate, as CI runs it: the static checks, the repository's own tests, every bundle's suite,
# then the quality claims judged from that suite's results.
# PYTHON is the environment holding core (the commit core.lock pins), pytest, pytest-asyncio and
# pytest-xdist (CONTRIBUTING.md shows how to make one). The gate warns when its core is another.
PYTHON ?= .venv/bin/python

.PHONY: gate static rails bundles quality quick deep deep-changed deep-since

# GATE_ARGS goes to the gate as written, for example GATE_ARGS="--jobs 4" (the default runs half
# the CPUs' worth of bundles at once, at most 8).
gate:
	$(PYTHON) scripts/gate.py $(GATE_ARGS)

static rails bundles:
	$(PYTHON) scripts/gate.py $@ $(GATE_ARGS)

# The quality part judges the bundle results of its own run, so it runs with the bundles part: on
# its own it would find none and fail, by design.
quality:
	$(PYTHON) scripts/gate.py bundles quality $(GATE_ARGS)

# The test tiers (conftest.py): every change runs the quick tests; a change's deep tests run once
# before it is called done. A bundle is the module: `make deep B=slack-channel`, or
# `make deep-changed` for the bundles changed since BASE (default origin/main), or
# `make deep-since T=<tag>` for those changed since a release. A change outside every bundle that
# a run can read (core.lock, the bundle locks, conftest.py, apps_testkit, CI) is every bundle.
BASE ?= origin/main

quick:
	$(PYTHON) scripts/gate.py rails bundles --tier quick $(GATE_ARGS)

deep:
	$(if $(B),,$(error name the bundle: make deep B=<bundle>))
	$(PYTHON) scripts/gate.py bundles --tier deep --bundle $(B) $(GATE_ARGS)

deep-changed:
	$(PYTHON) scripts/gate.py rails bundles --tier deep --changed $(BASE) $(GATE_ARGS)

deep-since:
	$(if $(T),,$(error name the tag: make deep-since T=<tag>))
	$(PYTHON) scripts/gate.py rails bundles --tier deep --changed $(T) $(GATE_ARGS)

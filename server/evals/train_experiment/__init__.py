"""The weight-training experiment: tooling the owner runs and can switch off.

Read ``server/docs/train-experiment.md`` first. The pieces:

- ``dataset``: the training set, made only of the owner's own words, and its manifest;
- ``train``: one script and one config file around a LoRA recipe (a stub for the tests);
- ``vault``: the trained add-on, encrypted at rest, with its key kept in ``<data>/secrets/``;
- ``serving``: how llama.cpp's server loads the add-on, and the switch that turns it off;
- ``check``: the command that decides whether the add-on is kept.

Run it from ``server/`` as ``uv run python evals/train_experiment <command>``.
"""

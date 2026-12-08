# 47. SpliceAI gets a `torch` backend, a `backend:` key and two add-on conda packages

- **Status:** accepted
- **Date:** 2026-12-08
- **Supersedes:** [ADR 0042](0042-onnx-runtime-is-the-default-spliceai-backend.md).
  This ADR restates the points of ADR 0042 that still hold.
- **Issues:** [gain#2606](https://github.com/iossifovlab/gain/issues/2606) (the
  epic), [gain#2425](https://github.com/iossifovlab/gain/issues/2425) and
  [gain#2471](https://github.com/iossifovlab/gain/issues/2471) (the PyTorch
  measurements)

## Context

The SpliceAI annotator has three SpliceAI backends: `onnx` (the default),
`onnx-fused` and `tensorflow`. `SPLICEAI_BACKEND` chooses one for the whole
process, and the module loads the five models at import. The conda recipe has
one output. TensorFlow is a pip extra and a `run_constraints` entry.

PyTorch was only an inference runtime that we measured. On the CPU, PyTorch was
about 10% slower than ONNX Runtime (#2425). On the RTX 2080 Ti of piglet,
PyTorch ran at about 39 times its CPU speed (#2471). No SpliceAI backend could
use a GPU.

A user who wants TensorFlow must know to install `tensorflow` and to set an
environment variable. No package name tells the user about the choice.

## Decision

- A new SpliceAI backend, `torch`, runs the five-model ensemble with PyTorch.
  The backend uses CUDA when `torch.cuda.is_available()`, and the CPU otherwise.
  An environment variable can force the CPU.
- A converter script writes `spliceai1.pt` to `spliceai5.pt` from the `.h5`
  files, as `convert_models_to_onnx.py` does for ONNX. The wheel ships the
  `.pt` files. The `.h5` files stay the source of truth.
- The annotator config gets a `backend:` key. The key wins over
  `SPLICEAI_BACKEND`, and `onnx` is the default when neither is set. The models
  load when the annotator opens, not at import.
- The conda recipe has three outputs:
  - `gain-spliceai-annotator` holds the code and all the model files, and
    requires `onnxruntime`.
  - `gain-spliceai-annotator-tensorflow` is a metapackage that requires the base
    package of the same version and `tensorflow`.
  - `gain-spliceai-annotator-torch` is a metapackage that requires the base
    package of the same version and `pytorch`.

  The pip extras match the metapackages: `[tensorflow]` and `[torch]`.
- A backend without its library raises `ImportError` when the annotator opens.
  The message names the metapackage and the pip extra.
- The metapackages go everywhere the base package goes: bioconda, `iossifovlab`
  at a release, and the dev conda channel.

These points of ADR 0042 still hold:

- `onnx` is the default SpliceAI backend. The `onnx` backend never imports
  TensorFlow or PyTorch.
- `onnxruntime` is a required dependency. `tensorflow` and `torch` are optional.
- There is no fallback to another backend. A backend without its library fails.
- Each TensorFlow CI tier and each `torch` CI tier chooses its backend
  explicitly. The Python 3.14 matrix cell builds without TensorFlow and sets
  `SPLICEAI_EXPECT_NO_TENSORFLOW=1`.
- The baseline regeneration scripts run only with the `tensorflow` backend,
  because the committed baselines are TensorFlow output.
- The `.h5` files are the source of truth. The `.onnx` and `.pt` files derive
  from them.

## Why

A package name is the place where a conda user looks for a choice. The
metapackages name the two optional backends, and they cost one recipe and no
files.

The `torch` backend is the only path to a GPU in the annotator. ONNX Runtime
stays the default, because it is the smallest install and the fastest on the
CPU.

The `backend:` key lets one pipeline choose its backend, and one process can run
two pipelines with two backends. The key wins over the environment variable, so
that a pipeline states what it runs. The variable stays the default, so that the
CI tiers keep their setup.

The `.pt` files make the load of the `torch` backend independent of `h5py`
layout code at run time. The converter keeps them derived from the `.h5` files,
and an equivalence test checks each `.pt` against its `.h5`.

## Rejected alternatives

- **Keep one conda output, with `tensorflow` under `run_constraints`.** ADR 0042
  chose this. Rejected now: a package name tells a conda user about the choice,
  and a third library does not fit one constraint list.

- **Three full packages, each with only its own model files.** Rejected: the
  three packages would each own a copy of the code and conflict in one
  environment, and bioconda would need three recipes.
- **A metapackage that sets `SPLICEAI_BACKEND` in a conda activation script.**
  Rejected for the `backend:` key: an install would change what every pipeline
  runs, and two add-ons would compete.
- **Read the `.h5` files into PyTorch at load time, with no `.pt` files.** The
  #2425 spike did this. Rejected: the `.pt` files load with PyTorch alone.
- **A CPU-only `torch` backend.** Rejected: the GPU is the reason for the
  backend.

## Consequences

- The wheel grows by the five `.pt` files, about 15 MB.
- The CI of `gain-spliceai-integration` gets a `torch` tier and builds three
  conda outputs. Its conda stage installs each metapackage with the CPU build of
  `pytorch` and runs a one-variant annotation.
- The bioconda recipe of gain#2420 becomes a recipe with three outputs.
- A GPU run of the `torch` backend has no CI tier. The operator checks it on
  piglet.

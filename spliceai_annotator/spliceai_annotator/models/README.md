# SpliceAI model artifacts

Illumina SpliceAI, five-model ensemble (last retrained 2017; upstream
archived). Three committed serializations of the **same** models live here,
plus one fused graph derived from the `.onnx` files:

| Files | Format | Role |
|-------|--------|------|
| `spliceai1.h5` … `spliceai5.h5` | Keras HDF5 | **Source of truth.** The original weights. |
| `spliceai1.onnx` … `spliceai5.onnx` | ONNX | Derived artifacts, converted from the `.h5` files. |
| `spliceai1.pt` … `spliceai5.pt` | `torch.export` program | Derived artifacts, converted from the `.h5` files. |
| `spliceai_fused.onnx` | ONNX | Derived from the five `.onnx` files: the five members and their mean in one graph. |

## Source of truth

The `.h5` files are authoritative. The `.onnx` and `.pt` files are **derived**
from them and are committed alongside — exactly as the `.h5` files are
committed — so the runtime never needs TensorFlow to load the ensemble (see
issue #296). If they ever disagree, the `.h5` files win: regenerate the `.onnx`
and `.pt` files from them, never the reverse.

Which serialization runs is a choice of each annotator. The `backend:` key of
the annotator config chooses it. When the key is not set, `SPLICEAI_BACKEND`
chooses, and when neither is set, the backend is `onnx`. The `onnx` backend
runs these `.onnx` files under ONNX Runtime. The `tensorflow` backend runs the
`.h5` files and needs the optional `tensorflow` extra. The `torch` backend runs
the `.pt` files on the CPU and needs the optional `torch` extra. ADR 0047
records the choice.

## Regenerating the `.onnx` files

Conversion is a one-time offline step — TensorFlow, Keras and tf2onnx are
build-time tools, not runtime dependencies. Re-run it only when the `.h5`
source changes:

```bash
CUDA_VISIBLE_DEVICES=-1 \
    python spliceai_annotator/scripts/convert_models_to_onnx.py
```

`CUDA_VISIBLE_DEVICES=-1` is **required**: without it TensorFlow's grappler
enumerates CUDA devices during export and hard-fails. See the script's module
docstring for details and for provisioning the build-time tooling
(`uv sync --package gain-spliceai-annotator --extra tensorflow --group dev`).

Each converted `.onnx` keeps a **dynamic length axis**
(`TensorSpec((None, None, 4))`) — the annotator window is
`10000 + 2*distance + 1` with `distance` configurable 0–5000 — and is validated
with `onnx.checker` on the way out. Its numerical equivalence to the
corresponding `.h5` (to at least two decimal places, at more than one input
width) is pinned by `tests/test_onnx_equivalence.py`.

## Regenerating the `.pt` files

Re-run the conversion only when the `.h5` source changes:

```bash
python spliceai_annotator/scripts/convert_models_to_torch.py
```

The script reads each `.h5` graph and its weights with `h5py`, builds the same
graph from `torch.nn` layers, and saves it with `torch.export`. It never imports
TensorFlow. It needs the `torch` extra
(`uv sync --package gain-spliceai-annotator --group dev --extra torch`). Each
`.pt` keeps a dynamic row axis and a dynamic length axis, and loads with
`torch.export.load` and PyTorch alone. The output is reproducible byte for
byte. `tests/test_torch_equivalence.py` checks each `.pt` against its `.h5`, to
at least two decimal places and against the wrong ensemble member.

The five files are about 18 MB together, and ship in the wheel.

## The fused graph

`spliceai_fused.onnx` holds the five `.onnx` members side by side and an ONNX
`Mean` node that averages their outputs, so ONNX Runtime runs the ensemble as
one session. `backend: onnx-fused` in the annotator config, or
`SPLICEAI_BACKEND=onnx-fused` when the config has no `backend:` key, selects
it. The backend is opt-in:
the default stays the five-session `onnx` backend.

It derives from the five `.onnx` files, not from the `.h5` files. Regenerate
it whenever a member `.onnx` changes:

```bash
python spliceai_annotator/scripts/fuse_onnx_models.py
```

The script needs only `onnx` from the `dev` dependency group and never
imports TensorFlow. Its output is reproducible byte for byte, and
`tests/test_onnx_fused.py` regenerates the graph and compares it with the
committed file. The graph keeps a dynamic length axis.

The file is about 16 MB (16447964 bytes), close to the sum of the five
members, and ships in the wheel with them.
`scripts/measure_onnx_fused.py` compares its wall time and peak RSS with the
five-session backend.

## License

The CC BY-NC 4.0 `LICENSE` in this directory covers every model file:
`spliceai1..5.h5`, `spliceai1..5.onnx`, `spliceai1..5.pt` and
`spliceai_fused.onnx`. The format conversion is authorised by its §2(a)(4); the
artifacts remain NonCommercial with attribution.

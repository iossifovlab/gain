#!/usr/bin/env python
"""Offline conversion of the SpliceAI models from Keras HDF5 to PyTorch.

The five ``spliceai_annotator/models/spliceai{1..5}.h5`` files are the
source of truth. This script derives ``spliceai{1..5}.pt`` beside them:
``torch.export`` programs that ``torch.export.load`` opens with PyTorch
alone. The ``torch`` backend runs them (ADR 0047). Re-run the script only
when the ``.h5`` source changes.

The port
--------
``build_torch_port`` reads the functional Keras graph of a ``.h5`` file and
its weights with ``h5py``, so the conversion never imports TensorFlow. It
evaluates the graph with ``torch.nn.Conv1d`` and ``torch.nn.BatchNorm1d``
layers in inference mode. The module takes the annotator's
``(rows, width, 4)`` layout and returns ``(rows, width - 10000, 3)``, as the
Keras model does.

``torch.export`` records the forward pass with a dynamic row axis and a
dynamic width axis, so the program runs any window that the annotator
builds, down to the one-position output of ``distance`` 0. The script
writes each program through a file object: ``torch.export.save`` checks
for the ``.pt2`` suffix only when it gets a path.

Requirements
------------
``torch`` from the ``torch`` extra and ``h5py``, which ``gain-core``
brings::

    uv sync --package gain-spliceai-annotator --group dev --extra torch

Usage
-----
    python spliceai_annotator/scripts/convert_models_to_torch.py

``tests/test_torch_equivalence.py`` checks each ``.pt`` against its
``.h5``.
"""
import json
import pathlib
from dataclasses import dataclass, field
from typing import Any

import h5py
import numpy as np
import torch
from torch import nn

MODELS_DIR = (
    pathlib.Path(__file__).resolve().parent.parent
    / "spliceai_annotator" / "models"
)
MODEL_INDICES = range(1, 6)

#: The example window of the export: two rows at the width of the default
#: ``distance`` of 50. The row and width axes stay dynamic.
EXAMPLE_ROWS = 2
EXAMPLE_WIDTH = 10101


@dataclass
class KerasLayer:
    """One layer of the functional Keras graph in the ``.h5`` file."""

    name: str
    kind: str
    config: dict[str, Any]
    inputs: list[str]
    weights: dict[str, np.ndarray] = field(default_factory=dict)


def read_keras_graph(path: pathlib.Path) -> tuple[list[KerasLayer], str]:
    """The layers of the ``.h5`` model in graph order, and the output name."""
    with h5py.File(path, "r") as h5:
        config = json.loads(h5.attrs["model_config"])["config"]
        model_weights = h5["model_weights"]
        layers = []
        for layer in config["layers"]:
            name = layer["config"]["name"]
            weights: dict[str, np.ndarray] = {}
            if name in model_weights:
                model_weights[name].visititems(
                    lambda key, item, weights=weights: weights.__setitem__(
                        key.rsplit("/", 1)[-1].split(":")[0], item[()])
                    if isinstance(item, h5py.Dataset) else None)
            inbound = layer.get("inbound_nodes") or [[]]
            layers.append(KerasLayer(
                name=name,
                kind=layer["class_name"],
                config=layer["config"],
                inputs=[node[0] for node in inbound[0]],
                weights=weights,
            ))
        output = config["output_layers"][0][0]
    return layers, output


def _conv(layer: KerasLayer) -> nn.Conv1d:
    kernel = layer.weights["kernel"]  # (width, in, out)
    width, channels_in, channels_out = kernel.shape
    dilation = layer.config["dilation_rate"][0]
    padding = (
        dilation * (width - 1) // 2
        if layer.config["padding"] == "same" else 0)
    module = nn.Conv1d(
        channels_in, channels_out, width,
        dilation=dilation, padding=padding)
    module.load_state_dict({
        "weight": torch.from_numpy(
            np.ascontiguousarray(kernel.transpose(2, 1, 0))),
        "bias": torch.from_numpy(layer.weights["bias"]),
    })
    return module


def _batch_norm(layer: KerasLayer) -> nn.BatchNorm1d:
    weights = layer.weights
    module = nn.BatchNorm1d(
        len(weights["gamma"]), eps=layer.config["epsilon"])
    module.load_state_dict({
        "weight": torch.from_numpy(weights["gamma"]),
        "bias": torch.from_numpy(weights["beta"]),
        "running_mean": torch.from_numpy(weights["moving_mean"]),
        "running_var": torch.from_numpy(weights["moving_variance"]),
        "num_batches_tracked": torch.tensor(0),
    })
    return module


def _activation(name: str, x: torch.Tensor) -> torch.Tensor:
    if name == "relu":
        return torch.relu(x)
    if name == "softmax":
        return torch.softmax(x, dim=1)
    if name == "linear":
        return x
    raise ValueError(f"no port of the activation {name!r}")


class KerasGraphPort(nn.Module):
    """The Keras graph, one ``torch.nn`` module for each weighted layer.

    Inside, it runs the ``(rows, channels, positions)`` layout of
    ``torch.nn``.
    """

    def __init__(self, layers: list[KerasLayer], output: str) -> None:
        super().__init__()
        builders = {"Conv1D": _conv, "BatchNormalization": _batch_norm}
        self.layers = layers
        self.output = output
        self.modules_by_name = nn.ModuleDict({
            layer.name: builders[layer.kind](layer)
            for layer in layers if layer.kind in builders})
        # The last layer that reads each value. The forward pass drops a
        # value after that layer, so the peak memory stays near that of a
        # compiled graph.
        self.last_reader = {
            name: index
            for index, layer in enumerate(layers) for name in layer.inputs}
        self.eval()

    def evaluate(
        self, layer: KerasLayer, inputs: list[torch.Tensor],
    ) -> torch.Tensor:
        """The output of one layer for its ``inputs``."""
        if layer.kind in ("Conv1D", "BatchNormalization"):
            return _activation(
                layer.config.get("activation", "linear"),
                self.modules_by_name[layer.name](inputs[0]))
        if layer.kind == "Activation":
            return _activation(layer.config["activation"], inputs[0])
        if layer.kind == "Add":
            return sum(inputs[1:], inputs[0])
        if layer.kind == "Cropping1D":
            # `forward` crops the output instead; see `crop`.
            return inputs[0]
        raise ValueError(f"no port of the layer {layer.kind!r}")

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        """The ``(rows, width - 10000, 3)`` output for ``x``."""
        values: dict[str, torch.Tensor] = {}
        for index, layer in enumerate(self.layers):
            if layer.kind == "InputLayer":
                values[layer.name] = x.transpose(1, 2)
                continue
            values[layer.name] = self.evaluate(
                layer, [values[name] for name in layer.inputs])
            for name in layer.inputs:
                if self.last_reader[name] == index:
                    del values[name]
        left, right = self.crop
        output = values[self.output].transpose(1, 2)
        return output[:, left:output.shape[1] - right, :]

    @property
    def crop(self) -> tuple[int, int]:
        """The ``(left, right)`` positions that the Keras crop removes.

        The port crops the output, not the input of the layers after the
        ``Cropping1D`` layer. Every layer after it acts on each position
        alone, so the two orders give the same values, and the exported
        graph then holds no op on the cropped width. ``torch.export``
        cannot keep that width dynamic down to the one position of a
        window of ``distance`` 0.
        """
        crops = [
            index for index, layer in enumerate(self.layers)
            if layer.kind == "Cropping1D"]
        if len(crops) != 1:
            raise ValueError(f"expected one Cropping1D layer, got {crops}")
        for layer in self.layers[crops[0] + 1:]:
            if layer.kind == "Conv1D" and layer.config["kernel_size"] != [1]:
                raise ValueError(
                    f"{layer.name} after the crop is not position-wise")
        left, right = self.layers[crops[0]].config["cropping"]
        return left, right


def build_torch_port(path: pathlib.Path) -> KerasGraphPort:
    """A ``torch.nn.Module`` that evaluates the Keras graph of ``path``."""
    layers, output = read_keras_graph(path)
    return KerasGraphPort(layers, output)


def convert_one(index: int) -> pathlib.Path:
    """Convert ``spliceai{index}.h5`` to ``spliceai{index}.pt``."""
    h5_path = MODELS_DIR / f"spliceai{index}.h5"
    pt_path = MODELS_DIR / f"spliceai{index}.pt"
    if not h5_path.exists():
        raise FileNotFoundError(h5_path)

    print(f"Exporting {h5_path.name} ...")
    port = build_torch_port(h5_path)
    example = torch.zeros(
        (EXAMPLE_ROWS, EXAMPLE_WIDTH, 4), dtype=torch.float32)
    program = torch.export.export(
        port, (example,),
        dynamic_shapes={"x": {
            0: torch.export.Dim.DYNAMIC, 1: torch.export.Dim.DYNAMIC}})
    with pt_path.open("wb") as output:
        torch.export.save(program, output)
    print(f"Wrote {pt_path.name}")
    return pt_path


def main() -> None:
    for index in MODEL_INDICES:
        convert_one(index)


if __name__ == "__main__":
    main()

# This code is part of Qiskit.
#
# (C) Copyright IBM 2026.
#
# This code is licensed under the Apache License, Version 2.0. You may
# obtain a copy of this license in the LICENSE.txt file in the root directory
# of this source tree or at http://www.apache.org/licenses/LICENSE-2.0.
#
# Any modifications or derivative works of this code must retain this
# copyright notice, and modified files need to carry a notice indicating
# that they have been altered from the originals.

"""Test BlockBasePadder duration lookup."""

import pytest
from qiskit.circuit import QuantumCircuit
from qiskit.circuit.library import XGate
from qiskit.converters import circuit_to_dag
from qiskit.transpiler import InstructionProperties, Target
from qiskit.transpiler.exceptions import TranspilerError

from qiskit_ibm_runtime.transpiler.passes.scheduling.block_base_padder import BlockBasePadder


class _DummyBlockPadder(BlockBasePadder):
    """Minimal concrete subclass to exercise _get_node_duration."""

    def _pad(self, *args, **kwargs):
        pass


def _make_padder_and_node(target: Target):
    qc = QuantumCircuit(2)
    qc.x(0)
    dag = circuit_to_dag(qc)
    padder = _DummyBlockPadder(target=target)
    padder._bit_indices = {bit: idx for idx, bit in enumerate(dag.qubits)}
    padder._wire_map = {bit: bit for bit in dag.qubits}
    return padder, dag.op_nodes()[0]


def test_missing_instruction_in_target_raises_transpiler_error():
    """Missing instruction in target should raise TranspilerError, not AttributeError."""
    target = Target(num_qubits=2, dt=1e-9)
    padder, node = _make_padder_and_node(target)

    with pytest.raises(TranspilerError):
        padder._get_node_duration(node)


def test_missing_qubit_properties_in_target_raises_transpiler_error():
    """Missing qubit tuple properties in target should raise TranspilerError."""
    target = Target(num_qubits=2, dt=1e-9)
    target.add_instruction(XGate(), {(1,): InstructionProperties(duration=1e-8)})
    padder, node = _make_padder_and_node(target)

    with pytest.raises(TranspilerError):
        padder._get_node_duration(node)


def test_none_duration_in_target_raises_transpiler_error():
    """InstructionProperties with duration=None should raise TranspilerError."""
    target = Target(num_qubits=2, dt=1e-9)
    target.add_instruction(XGate(), {(0,): InstructionProperties(duration=None)})
    padder, node = _make_padder_and_node(target)

    with pytest.raises(TranspilerError):
        padder._get_node_duration(node)

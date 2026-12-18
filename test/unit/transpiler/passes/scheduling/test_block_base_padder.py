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

"""Tests for BlockBasePadder duration lookup."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from qiskit.circuit import QuantumCircuit
from qiskit.circuit.library import XGate
from qiskit.converters import circuit_to_dag
from qiskit.transpiler import InstructionProperties, Target
from qiskit.transpiler.exceptions import TranspilerError

from qiskit_ibm_runtime.transpiler.passes.scheduling.block_base_padder import BlockBasePadder

if TYPE_CHECKING:
    from qiskit.dagcircuit import DAGOpNode


def _setup_padder(target: Target, circuit: QuantumCircuit) -> tuple[BlockBasePadder, DAGOpNode]:
    padder = BlockBasePadder(target=target)
    dag = circuit_to_dag(circuit)
    padder._bit_indices = {q: i for i, q in enumerate(dag.qubits)}
    padder._wire_map = {q: q for q in dag.qubits}
    return padder, dag.op_nodes()[0]


def test_get_node_duration_missing_instruction_raises_transpiler_error() -> None:
    """Raise TranspilerError instead of AttributeError when instruction is absent from target."""
    target = Target(num_qubits=2)
    target.add_instruction(XGate(), {(0,): InstructionProperties(duration=1e-7)})

    qc = QuantumCircuit(2)
    qc.h(0)
    padder, node = _setup_padder(target, qc)

    with pytest.raises(TranspilerError, match="Duration of h on qubits \\[0\\] is not found\\."):
        padder._get_node_duration(node)


def test_get_node_duration_missing_qubit_raises_transpiler_error() -> None:
    """Raise TranspilerError instead of AttributeError when qubit properties are absent."""
    target = Target(num_qubits=2)
    target.add_instruction(XGate(), {(0,): InstructionProperties(duration=1e-7)})

    qc = QuantumCircuit(2)
    qc.x(1)
    padder, node = _setup_padder(target, qc)

    with pytest.raises(TranspilerError, match="Duration of x on qubits \\[1\\] is not found\\."):
        padder._get_node_duration(node)


def test_get_node_duration_none_duration_raises_transpiler_error() -> None:
    """Raise TranspilerError when InstructionProperties has duration=None."""
    target = Target(num_qubits=2, dt=1e-9)
    target.add_instruction(XGate(), {(0,): InstructionProperties(duration=None)})

    qc = QuantumCircuit(2)
    qc.x(0)
    padder, node = _setup_padder(target, qc)

    with pytest.raises(TranspilerError, match="Duration of x on qubits \\[0\\] is not found\\."):
        padder._get_node_duration(node)


def test_get_node_duration_valid_target_returns_duration() -> None:
    """Return duration directly when dt is None and convert to dt when dt is set."""
    target_no_dt = Target(num_qubits=1)
    target_no_dt.add_instruction(XGate(), {(0,): InstructionProperties(duration=42)})
    qc = QuantumCircuit(1)
    qc.x(0)
    padder, node = _setup_padder(target_no_dt, qc)
    assert padder._get_node_duration(node) == 42

    target_with_dt = Target(num_qubits=1, dt=1e-8)
    target_with_dt.add_instruction(XGate(), {(0,): InstructionProperties(duration=1e-7)})
    padder_dt, node_dt = _setup_padder(target_with_dt, qc)
    assert padder_dt._get_node_duration(node_dt) == 10

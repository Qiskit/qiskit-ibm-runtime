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

"""Tests for BlockBasePadder control-flow handling."""

from __future__ import annotations

from qiskit.circuit import QuantumCircuit
from qiskit.circuit.library import Barrier, Measure, XGate
from qiskit.converters import circuit_to_dag
from qiskit.transpiler import InstructionProperties, Target

from qiskit_ibm_runtime.transpiler.passes.scheduling import ASAPScheduleAnalysis, PadDelay
from qiskit_ibm_runtime.transpiler.passes.scheduling.block_base_padder import BlockBasePadder


def _make_target(num_qubits: int = 2) -> Target:
    target = Target(num_qubits=num_qubits, dt=1e-9)
    target.add_instruction(
        XGate(),
        {(i,): InstructionProperties(duration=1e-8) for i in range(num_qubits)},
    )
    target.add_instruction(
        Measure(),
        {(i,): InstructionProperties(duration=1e-7) for i in range(num_qubits)},
    )
    return target


def test_visit_control_flow_op_preserves_block_idx() -> None:
    """Single-branch if_test should keep its scheduled block_idx instead of branch index 0."""
    target = _make_target(2)
    qc = QuantumCircuit(2, 1)
    qc.measure(0, 0)
    with qc.if_test((qc.clbits[0], 1)):
        qc.x(0)
        qc.x(1)

    dag = circuit_to_dag(qc)
    sched = ASAPScheduleAnalysis(target=target)
    scheduled_dag = sched.run(dag)

    padder = PadDelay(target=target)
    padder.property_set = sched.property_set
    padded_dag = padder.run(scheduled_dag)

    cf_nodes = [n for n in padded_dag.op_nodes() if n.op.name == "if_else"]
    assert len(cf_nodes) == 1
    block_idx, t0 = padder.property_set["node_start_time"][cf_nodes[0]]
    assert block_idx == 1
    assert t0 == 100


def test_visit_block_restores_idle_after_and_current_block_idx() -> None:
    """Visiting a nested block must restore _idle_after and _current_block_idx."""
    target = _make_target(2)
    qc = QuantumCircuit(2, 1)
    qc.x(0)

    inner = QuantumCircuit(2, 1)
    inner.measure(0, 0)
    inner.x(1)

    dag = circuit_to_dag(qc)
    inner_dag = circuit_to_dag(inner)

    sched = ASAPScheduleAnalysis(target=target)
    scheduled_dag = sched.run(dag)
    inner_sched = ASAPScheduleAnalysis(target=target)
    scheduled_inner = inner_sched.run(inner_dag)

    padder = PadDelay(target=target)
    padder.property_set = sched.property_set
    padder.property_set["node_start_time"].update(inner_sched.property_set["node_start_time"])
    padder._init_run(scheduled_dag)
    padder._block_dag = scheduled_dag
    padder._wire_map = {q: q for q in scheduled_dag.qubits}
    padder._idle_after = {scheduled_dag.qubits[0]: 42, scheduled_dag.qubits[1]: 7}
    padder._current_block_idx = 3

    saved_idle_after = dict(padder._idle_after)
    inner_wire_map = dict(zip(scheduled_inner.wires, scheduled_dag.wires))
    padder._visit_block(scheduled_inner, inner_wire_map)

    assert padder._idle_after == saved_idle_after
    assert padder._current_block_idx == 3


def test_visit_block_fast_path_terminating_barrier_arg_order() -> None:
    """Final fast-path node barrier must record (block_idx, time), not (time, block_idx)."""
    target = _make_target(1)
    qc = QuantumCircuit(1, 1)
    qc.measure(0, 0)
    with qc.if_test((qc.clbits[0], 1)):
        qc.x(0)

    dag = circuit_to_dag(qc)
    sched = ASAPScheduleAnalysis(target=target)
    scheduled_dag = sched.run(dag)

    padder = BlockBasePadder(target=target)
    padder.property_set = sched.property_set
    padder._init_run(scheduled_dag)
    padder._fast_path_nodes.update(n for n in scheduled_dag.op_nodes() if n.op.name == "if_else")

    wire_map = {w: w for w in scheduled_dag.wires}
    padded_dag = padder._visit_block(scheduled_dag, wire_map)

    barrier_nodes = [n for n in padded_dag.op_nodes() if isinstance(n.op, Barrier)]
    assert len(barrier_nodes) >= 1
    last_barrier = barrier_nodes[-1]
    block_idx, t0 = padder.property_set["node_start_time"][last_barrier]
    assert block_idx == 1
    assert t0 == 0


def test_collect_active_block_qubits_excludes_control_flow_active_qubits() -> None:
    """Qubits used inside control-flow block DAGs must not be marked idle."""
    cf_circ = QuantumCircuit(1, 1)
    with cf_circ.if_test((cf_circ.clbits[0], 1)):
        cf_circ.x(0)
    cf_dag = circuit_to_dag(cf_circ)
    cf_node = cf_dag.op_nodes()[0]

    # Simulate a top-level DAG where q1 has no top-level ops, while node_block_dags uses q1.
    top_dag = circuit_to_dag(QuantumCircuit(2, 1))
    top_dag.apply_operation_back(cf_node.op, [top_dag.qubits[0]], [top_dag.clbits[0]])
    inserted_cf_node = top_dag.op_nodes()[0]

    block_dag = circuit_to_dag(QuantumCircuit(0))
    block_dag.add_qubits(list(top_dag.qubits))
    block_dag.apply_operation_back(XGate(), [top_dag.qubits[1]], [])

    padder = BlockBasePadder()
    padder._node_block_dags = {inserted_cf_node: [block_dag]}

    wire_map = {q: q for q in top_dag.qubits}
    active = padder._collect_active_block_qubits(top_dag, wire_map)
    assert top_dag.qubits[1] in active

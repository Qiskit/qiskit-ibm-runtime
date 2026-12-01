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

"""Unit tests for Estimator prepare method."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any, Literal, cast

import numpy as np
import pytest
from qiskit.circuit import ClassicalRegister, Parameter, QuantumCircuit
from qiskit.primitives.containers.estimator_pub import EstimatorPub
from qiskit.quantum_info import PauliLindbladMap, SparsePauliOp
from samplomatic import InjectNoise, Tag
from samplomatic.exceptions import BuildError
from samplomatic.quantum_program import SamplexItem
from samplomatic.utils import find_unique_box_instructions, get_annotation

from qiskit_ibm_runtime.exceptions import IBMInputValueError
from qiskit_ibm_runtime.executor.calculate_twirling_shots import calculate_twirling_shots
from qiskit_ibm_runtime.executor_estimator import Estimator
from qiskit_ibm_runtime.executor_estimator.prepare import prepare
from qiskit_ibm_runtime.fake_provider import FakeManilaV2
from qiskit_ibm_runtime.options_models.estimator import EstimatorOptions
from qiskit_ibm_runtime.options_models.executor import ExecutorOptions
from qiskit_ibm_runtime.options_models.measure_noise_learning import MeasureNoiseLearningOptions
from qiskit_ibm_runtime.options_models.pec import PecOptions
from qiskit_ibm_runtime.options_models.twirling import TwirlingOptions
from qiskit_ibm_runtime.options_models.zne import ZneOptions
from qiskit_ibm_runtime.quantum_program import QuantumProgram

from .utils import (
    PARAM_BASIS_3Q_SCENARIOS,
    SAMPLEX_CIRCUIT_SCENARIOS,
    TEMPLATE_CIRCUIT_SCENARIO,
    TWIRLING_SHAPE_SCENARIOS,
    extract_program_barrier_tags,
    extract_samplex_noise_refs,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence

    from qiskit.circuit import CircuitInstruction
    from qiskit.primitives.containers.estimator_pub import EstimatorPubLike

    from .utils import (
        ParamBasisScenario,
        SamplexCircuitScenario,
        TemplateCircuitScenario,
        TwirlingShapeScenario,
    )

_TWIRLING_OPTIONS = {"enable_gates": True, "enable_measure": True}

NOISE_INJECTING_PATHWAY_OPTIONS = [
    pytest.param(
        {
            "twirling": _TWIRLING_OPTIONS,
            "resilience": {"pec_mitigation": True, "measure_mitigation": True},
        },
        id="pec",
    ),
    pytest.param(
        {
            "twirling": _TWIRLING_OPTIONS,
            "resilience": {
                "zne_mitigation": True,
                "zne": {"amplifier": "pea"},
                "measure_mitigation": True,
            },
        },
        id="pea",
    ),
]
"""Options of the pathways that inject noise (PEC and PEA), all with twirling and TREX."""

PATHWAY_OPTIONS = [
    pytest.param(
        {"twirling": _TWIRLING_OPTIONS, "resilience": {"measure_mitigation": False}},
        id="vanilla",
    ),
    pytest.param(
        {"twirling": _TWIRLING_OPTIONS, "resilience": {"measure_mitigation": True}},
        id="trex",
    ),
    *NOISE_INJECTING_PATHWAY_OPTIONS,
    pytest.param(
        {
            "twirling": _TWIRLING_OPTIONS,
            "resilience": {
                "zne_mitigation": True,
                "zne": {"amplifier": "gate_folding_front"},
                "measure_mitigation": True,
            },
        },
        id="zne_gate_folding",
    ),
]
"""Options of all the pathways verified for layer/tag correspondence, all with twirling."""


def assert_samplex_arguments_are_correct(
    item: SamplexItem,
    scenario: SamplexCircuitScenario,
    inject_noise: bool,
) -> None:
    """Assert that a :class:`~.SamplexItem`'s samplex arguments have the expected structure.

    Checks:

    * ``parameter_values`` is present iff ``scenario.has_parameter_values``.
    * Exactly ``scenario.num_basis_changes`` keys start with ``basis_changes.``.
    * Exactly ``scenario.num_basis_changes - 1`` ``basis_changes.*`` keys are all-zero arrays
      (mid-circuit measurement boxes), and exactly one is non-zero (the final measurement box).
    * When ``inject_noise`` is ``True`` (PEA, PEC): exactly ``scenario.num_noise_maps``
      ``noise_scales.*`` keys and the same number of ``pauli_lindblad_maps.*`` keys exist.
    * When ``inject_noise`` is ``False`` (vanilla, ZNE): no ``noise_scales.*`` or
      ``pauli_lindblad_maps.*`` keys exist.

    Args:
        item: The :class:`~.SamplexItem` to inspect.
        scenario: The :class:`SamplexCircuitScenario` whose PUB was used to produce ``item``.
        inject_noise: ``True`` for methods that inject noise (PEA, PEC); ``False`` for methods
            that do not (vanilla, ZNE).
    """
    keys = list(item.samplex_arguments)
    basis_keys = [k for k in keys if k.startswith("basis_changes.")]
    noise_keys = [k for k in keys if k.startswith("noise_scales.")]
    plm_keys = [k for k in keys if k.startswith("pauli_lindblad_maps.")]

    assert ("parameter_values" in keys) == scenario.has_parameter_values
    if scenario.has_parameter_values:
        expected_pv = scenario.pub.parameter_values.as_array(scenario.pub.circuit.parameters)
        actual_pv = np.squeeze(np.asarray(item.samplex_arguments["parameter_values"]))
        assert np.array_equal(actual_pv, np.squeeze(expected_pv))
    assert len(basis_keys) == scenario.num_basis_changes
    zero_bc_keys = [k for k in basis_keys if np.all(np.asarray(item.samplex_arguments[k]) == 0)]
    nonzero_bc_keys = [
        k for k in basis_keys if not np.all(np.asarray(item.samplex_arguments[k]) == 0)
    ]
    assert len(zero_bc_keys) == scenario.num_basis_changes - 1
    assert len(nonzero_bc_keys) == 1
    if inject_noise:
        assert len(noise_keys) == scenario.num_noise_maps
        assert len(plm_keys) == scenario.num_noise_maps
    else:
        assert noise_keys == []
        assert plm_keys == []


def assert_template_circuit_is_correct(
    item: SamplexItem,
    scenario: TemplateCircuitScenario,
    enable_gates: bool,
    noise_factor: int = 1,
) -> None:
    """Assert that the template circuit inside a :class:`~.SamplexItem` has the expected shape.

    Checks:

    * ``item.circuit.num_clbits`` matches ``scenario.expected_num_clbits``.
    * ``item.circuit.num_parameters`` is consistent with the twirling options and ``noise_factor``.
      When ``enable_gates=True``, gate-folding scales the gate-twirling parameters while the
      measurement-box parameters stay fixed.  ``noise_factor=1`` is the unfolded baseline, so each
      additional unit adds ``scenario.num_parameters_per_noise_factor`` parameters::

          expected = num_circuit_parameters_gates_on
                     + num_parameters_per_noise_factor * (noise_factor - 1)

      When ``enable_gates=False`` the noise factor does not apply and the expected count is
      ``scenario.num_circuit_parameters_gates_off``.

    Args:
        item: The :class:`~.SamplexItem` to inspect.
        scenario: The :class:`TemplateCircuitScenario` whose PUB was used to produce ``item``.
        enable_gates: Whether gate twirling was enabled for this prepare call.
        noise_factor: The ZNE gate-folding noise factor (default ``1``, i.e. no folding).  Only
            meaningful when ``enable_gates=True``.
    """
    circuit = item.circuit
    if enable_gates:
        expected_num_params = (
            scenario.num_circuit_parameters_gates_on
            + scenario.num_parameters_per_noise_factor * (noise_factor - 1)
        )
    else:
        expected_num_params = scenario.num_circuit_parameters_gates_off

    assert circuit.num_clbits == scenario.expected_num_clbits
    assert circuit.num_parameters == expected_num_params


def assert_trex_item_is_correct(
    program: QuantumProgram,
    pubs: Sequence[EstimatorPub],
    expected_num_randomizations: int,
) -> None:
    """Assert that a TREX calibration item was correctly added to a :class:`~.QuantumProgram`.

    Checks:

    * The last item is a :class:`~.SamplexItem`.
    * ``trex_item.shape == (expected_num_randomizations,)``.
    * ``trex_item.circuit.num_qubits`` equals ``max(pub.circuit.num_qubits for pub in pubs)``.
    * Every qubit has exactly one ``measure`` instruction — the circuit measures all qubits.
    * The gate counts are exactly ``3 * n`` ``rz`` and ``2 * n`` ``sx`` for ``n`` qubits, with no
      other non-barrier, non-measure gates.
    * ``passthrough_data["qiskit_mitigation"]`` contains an entry with ``mitigation == "trex"``,
      confirming the library registered the calibration circuit.

    Args:
        program: The :class:`~.QuantumProgram` returned by the prepare function.
        pubs: The PUBs passed to the prepare function, used to derive the expected TREX circuit
            width.
        expected_num_randomizations: The expected randomization count encoded in
            ``trex_item.shape[0]``.
    """
    trex_item = program.items[-1]
    assert isinstance(trex_item, SamplexItem)

    assert trex_item.shape == (expected_num_randomizations,)

    n = max(pub.circuit.num_qubits for pub in pubs)
    assert trex_item.circuit.num_qubits == n

    op_counts = trex_item.circuit.count_ops()
    assert op_counts["measure"] == n
    assert op_counts["rz"] == 3 * n
    assert op_counts["sx"] == 2 * n
    assert set(op_counts) - {"barrier"} == {"measure", "rz", "sx"}

    qm_entries = program.passthrough_data.get("qiskit_mitigation", [])  # type: ignore[union-attr]
    has_trex_entry = any(e.get("mitigation") == "trex" for e in qm_entries)
    assert has_trex_entry


def prepare_vanilla(
    pubs: Iterable[EstimatorPubLike],
    twirling_options: TwirlingOptions,
    shots: int,
    measure_noise_learning: MeasureNoiseLearningOptions | None = None,
    add_tags: bool = False,
) -> QuantumProgram:
    """Drop-in for the old ``prepare_vanilla`` that delegates to ``prepare()``.

    ``measure_mitigation`` is set only when ``measure_noise_learning`` is provided
    **and** the test observables do not contain projection operators (which are
    incompatible with the measure-mitigation post-processing path).  For the
    param-basis-expansion tests that combine projector observables with
    ``measure_noise_learning``, callers should pass ``measure_noise_learning=None``
    or use non-projector observables.
    """
    options = EstimatorOptions()
    options.twirling = twirling_options
    if measure_noise_learning is not None:
        options.resilience.measure_mitigation = True
        options.resilience.measure_noise_learning = measure_noise_learning
    else:
        options.resilience.measure_mitigation = False
    options.resilience.zne_mitigation = False
    options.resilience.pec_mitigation = False
    options.default_shots = shots
    quantum_program, _ = prepare(pubs, options, precision=None, add_tags=add_tags)
    return quantum_program


def find_unique_layers(
    pubs: Iterable[EstimatorPubLike],
    twirling_options: TwirlingOptions,
    measure_noise_learning: MeasureNoiseLearningOptions | None = None,
    inject_noise: bool = False,
    types: Literal["gates", "all"] = "all",
) -> list[CircuitInstruction]:
    """Helper to find unique layers using Estimator instance."""
    options = EstimatorOptions()
    options.twirling = twirling_options
    if inject_noise:
        options.resilience.pec_mitigation = True
    if measure_noise_learning is not None:
        options.resilience.measure_mitigation = True
        options.resilience.measure_noise_learning = measure_noise_learning
    estimator = Estimator(mode=FakeManilaV2(), options=options)
    return estimator.find_unique_layers(pubs, types=types)


def prepare_pec(
    pubs: Iterable[EstimatorPubLike],
    twirling_options: TwirlingOptions,
    shots: int,
    pec_options: PecOptions,
    noise_model: dict,
    measure_noise_learning: MeasureNoiseLearningOptions | None = None,
    add_tags: bool = False,
) -> QuantumProgram:
    """Drop-in for the old ``prepare_pec`` that delegates to ``prepare()``.

    ``noise_model`` is ``dict[ref, PauliLindbladMap]``.  We rebuild the
    ``(CircuitInstruction, PauliLindbladMap)`` pairs that ``layer_noise_model``
    expects by calling ``find_unique_layers`` with the same twirling options.
    """
    options = EstimatorOptions()
    options.twirling = twirling_options
    options.resilience.pec_mitigation = True
    options.resilience.pec = pec_options
    options.resilience.measure_mitigation = measure_noise_learning is not None
    if measure_noise_learning is not None:
        options.resilience.measure_noise_learning = measure_noise_learning
    options.default_shots = shots

    all_pubs = [EstimatorPub.coerce(p) if not isinstance(p, EstimatorPub) else p for p in pubs]
    if noise_model:
        layers = find_unique_layers(all_pubs, twirling_options, inject_noise=True)
        options.resilience.layer_noise_model = [
            (layer, noise_model[get_annotation(layer.operation, InjectNoise).ref])
            for layer in layers
            if get_annotation(layer.operation, InjectNoise) is not None
            and get_annotation(layer.operation, InjectNoise).ref in noise_model
        ]
    else:
        options.resilience.layer_noise_model = []

    quantum_program, _ = prepare(pubs, options, precision=None, add_tags=add_tags)
    return quantum_program


def trivial_noise_model(pubs: list[EstimatorPub], twirling_options: TwirlingOptions) -> dict:
    """Build a trivial (zero-rate) noise model mapping for the given PUBs."""
    layers = find_unique_layers(pubs, twirling_options, inject_noise=True)
    return {
        annot.ref: PauliLindbladMap.from_sparse_list([], num_qubits=len(layer.qubits))
        for layer in layers
        if (annot := get_annotation(layer.operation, InjectNoise))
    }


def prepare_zne(
    pubs: Iterable[EstimatorPubLike],
    twirling_options: TwirlingOptions,
    shots: int,
    zne_options: ZneOptions,
    measure_noise_learning: MeasureNoiseLearningOptions | None = None,
    add_tags: bool = False,
) -> QuantumProgram:
    """Drop-in for the old ``prepare_zne`` that delegates to ``prepare()``."""
    options = EstimatorOptions()
    options.twirling = twirling_options
    options.resilience.zne_mitigation = True
    options.resilience.zne = zne_options
    options.resilience.measure_mitigation = measure_noise_learning is not None
    if measure_noise_learning is not None:
        options.resilience.measure_noise_learning = measure_noise_learning
    options.default_shots = shots
    quantum_program, _ = prepare(pubs, options, precision=None, add_tags=add_tags)
    return quantum_program


def prepare_pea(
    pubs: Iterable[EstimatorPubLike],
    twirling_options: TwirlingOptions,
    shots: int,
    zne_options: ZneOptions,
    noise_model: dict,
    measure_noise_learning: MeasureNoiseLearningOptions | None = None,
    add_tags: bool = False,
) -> QuantumProgram:
    """Drop-in for the old ``prepare_pea`` that delegates to ``prepare()``.

    ``noise_model`` is ``dict[ref, PauliLindbladMap]``.  We rebuild the
    ``(CircuitInstruction, PauliLindbladMap)`` pairs that ``layer_noise_model``
    expects by calling ``find_unique_layers`` with the same twirling options.
    """
    options = EstimatorOptions()
    options.twirling = twirling_options
    options.resilience.zne_mitigation = True
    options.resilience.zne = zne_options
    options.resilience.measure_mitigation = measure_noise_learning is not None
    if measure_noise_learning is not None:
        options.resilience.measure_noise_learning = measure_noise_learning
    options.default_shots = shots

    all_pubs = [EstimatorPub.coerce(p) if not isinstance(p, EstimatorPub) else p for p in pubs]
    if noise_model:
        layers = find_unique_layers(all_pubs, twirling_options, inject_noise=True)
        options.resilience.layer_noise_model = [
            (layer, noise_model[get_annotation(layer.operation, InjectNoise).ref])
            for layer in layers
            if get_annotation(layer.operation, InjectNoise) is not None
            and get_annotation(layer.operation, InjectNoise).ref in noise_model
        ]
    else:
        options.resilience.layer_noise_model = []

    quantum_program, _ = prepare(pubs, options, precision=None, add_tags=add_tags)
    return quantum_program


class TestPrepare:
    """Test the ``prepare`` function."""

    @pytest.mark.parametrize("path", ["vanilla", "pec", "zne", "pea"])
    def test_add_tags(self, path: str) -> None:
        """Test that ``prepare`` adds tags when ``add_tags=True``."""
        circuit = QuantumCircuit(2)
        circuit.h(0)
        observable = SparsePauliOp.from_list([("ZZ", 1)])

        pubs = [(circuit, observable)]

        layers = find_unique_box_instructions(
            circuit,
            normalize_annotations=None,
            undress_boxes=True,
        )

        options = EstimatorOptions()
        options.twirling.enable_gates = True
        match path:
            case "vanilla":
                options.twirling.enable_measure = True
            case "pec":
                options.resilience.pec_mitigation = True
                options.resilience.layer_noise_model = [
                    (layer, PauliLindbladMap.identity(num_qubits=2)) for layer in layers
                ]
            case "zne":
                options.resilience.zne_mitigation = True
            case "pea":
                options.resilience.zne_mitigation = True
                options.resilience.zne.amplifier = "pea"
                options.resilience.layer_noise_model = [
                    (layer, PauliLindbladMap.identity(num_qubits=2)) for layer in layers
                ]

        program, _ = prepare(pubs, options, precision=0.1, add_tags=True)

        for item in program.items:
            unique_instructions = find_unique_box_instructions(item.circuit)
            for inst in unique_instructions:
                assert get_annotation(inst.operation, Tag) is not None

    def test_vanilla_path(self) -> None:
        """Test the ``prepare`` function when no mitigation is requested."""
        options = EstimatorOptions()
        options.twirling.enable_gates = True
        options.twirling.enable_measure = True

        circuit = QuantumCircuit(2)
        circuit.h(0)
        observable = SparsePauliOp.from_list([("ZZ", 1)])

        pubs = [(circuit, observable)]

        program, executor_options = prepare(pubs, options, precision=0.1)

        assert isinstance(program, QuantumProgram)
        assert isinstance(executor_options, ExecutorOptions)
        # Vanilla path: qiskit_mitigation passthrough contains MitigationTask entries.
        # The "mitigation" key no longer lives in post_processor; task type is encoded
        # in the qiskit_mitigation passthrough block instead.
        assert "qiskit_mitigation" in program.passthrough_data
        assert "post_processor" in program.passthrough_data

    def test_pec_path(self) -> None:
        """Test the ``prepare`` function when PEC is requested."""
        circuit = QuantumCircuit(2)
        circuit.h(0)
        observable = SparsePauliOp.from_list([("ZZ", 1)])

        pubs = [(circuit, observable)]

        layers = find_unique_box_instructions(
            circuit,
            normalize_annotations=None,
            undress_boxes=True,
        )

        options = EstimatorOptions()
        options.twirling.enable_gates = True
        options.resilience.pec_mitigation = True
        options.resilience.layer_noise_model = [
            (layer, PauliLindbladMap.identity(num_qubits=2)) for layer in layers
        ]

        program, executor_options = prepare(pubs, options, precision=0.1)

        assert isinstance(program, QuantumProgram)
        assert isinstance(executor_options, ExecutorOptions)
        # PEC path: confirm passthrough has both namespaces and the qp has 2 items
        # (1 PEC data item + 1 TREX calibration item, since measure_mitigation is on by default).
        assert "qiskit_mitigation" in program.passthrough_data
        assert "post_processor" in program.passthrough_data

    def test_zne_path(self) -> None:
        """Test the ``prepare`` function when PEC is requested."""
        options = EstimatorOptions()
        options.twirling.enable_gates = True
        options.resilience.zne_mitigation = True

        circuit = QuantumCircuit(2)
        circuit.h(0)
        observable = SparsePauliOp.from_list([("ZZ", 1)])

        pubs = [(circuit, observable)]

        program, executor_options = prepare(pubs, options, precision=0.1)

        assert isinstance(program, QuantumProgram)
        assert isinstance(executor_options, ExecutorOptions)
        assert "qiskit_mitigation" in program.passthrough_data
        assert "post_processor" in program.passthrough_data

    def test_pea_path(self) -> None:
        """Test the ``prepare`` function when PEA is requested."""
        options = EstimatorOptions()
        options.twirling.enable_gates = True
        options.resilience.zne_mitigation = True
        options.resilience.zne.amplifier = "pea"
        options.resilience.layer_noise_model = []

        circuit = QuantumCircuit(2)
        circuit.h(0)
        observable = SparsePauliOp.from_list([("ZZ", 1)])

        pubs = [(circuit, observable)]

        program, executor_options = prepare(pubs, options, precision=0.1)

        assert isinstance(program, QuantumProgram)
        assert isinstance(executor_options, ExecutorOptions)
        assert "qiskit_mitigation" in program.passthrough_data
        assert "post_processor" in program.passthrough_data

    def test_pub_with_boxes_raises(self) -> None:
        """Test that a when a PUB contains a box, the estimator raises."""
        circuit = QuantumCircuit(2)
        with circuit.box():
            circuit.noop(0)
        circuit.measure_all()

        observable = "ZZ"

        pubs = [(circuit, observable)]
        with pytest.raises(IBMInputValueError, match="not supported"):
            prepare(pubs=pubs, options=EstimatorOptions(), precision=0.1)

    @pytest.mark.parametrize("twirling_enabled", [True, False])
    def test_dd_applied_when_enabled(self, twirling_enabled: bool) -> None:
        """Test apply_dynamical_decoupling is called when DD is enabled.

        Tests with twirling enabled and disabled (samplex item vs circuit item).
        """
        options = EstimatorOptions()
        options.dynamical_decoupling.enable = True
        options.twirling.enable_gates = twirling_enabled
        options.twirling.enable_measure = False
        options.resilience.measure_mitigation = False

        # Create a circuit with a large delay on qubit 0.
        circuit = QuantumCircuit(3)
        for _ in range(10):
            circuit.cx(1, 2)
        circuit.cx(0, 1)
        observable = SparsePauliOp.from_list([("ZZZ", 1)])

        pubs = [(circuit, observable), (circuit, observable)]

        program, _ = prepare(pubs, options, precision=0.1, backend=FakeManilaV2())

        # DD inserts X gates into idle slots of each circuit item
        for item in program.items:
            assert "x" in item.circuit.count_ops()

    def test_dd_rejects_dynamic_circuits(self) -> None:
        """Test DD raises an error for circuits with control flow."""
        options = EstimatorOptions()
        options.dynamical_decoupling.enable = True

        circuit = QuantumCircuit(2, 1)
        circuit.h(0)
        circuit.measure(0, 0)
        circuit.if_else((0, True), QuantumCircuit(2, 1), QuantumCircuit(2, 1), [0, 1], [0])

        observable = SparsePauliOp.from_list([("ZZ", 1)])
        pubs = [(circuit, observable)]

        with pytest.raises(
            IBMInputValueError,
            match="Dynamical decoupling is not compatible with dynamic circuits",
        ):
            prepare(pubs, options, precision=0.1, backend=FakeManilaV2())

    def test_dd_raises_when_no_backend(self) -> None:
        """Test DD raises an error when no backend is provided."""
        options = EstimatorOptions()
        options.dynamical_decoupling.enable = True

        circuit = QuantumCircuit(2)
        observable = SparsePauliOp.from_list([("ZZ", 1)])
        pubs = [(circuit, observable)]

        with pytest.raises(
            IBMInputValueError,
            match="A backend must be provided when dynamical decoupling is enabled",
        ):
            prepare(pubs, options, precision=0.1)

    def test_measure_mitigation_rejects_projection_operators(self) -> None:
        """Test measurement mitigation raises when observables contain projectors."""
        options = EstimatorOptions()
        options.resilience.measure_mitigation = True

        circuit = QuantumCircuit(3)
        pubs = [(circuit, "Z0Z")]

        with pytest.raises(
            IBMInputValueError,
            match=(
                "Measurement mitigation is currently not supported when observables contain "
                "projection"
            ),
        ):
            prepare(pubs, options, precision=0.1)

    @pytest.mark.parametrize("group", ["pauli", "balanced_pauli", "local_c1", "local_pauli"])
    def test_circuit_with_parametric_rzz_and_twirling(self, group: str) -> None:
        """Test the ``prepare`` function for PUBs that contain parametric RZZ gates.

        ``prepare`` should not raise when ``group`` is ``"local_pauli``.
        """
        options = EstimatorOptions()
        options.twirling.enable_gates = True
        options.twirling.group = group  # type: ignore[assignment]

        circuit = QuantumCircuit(2)
        circuit.rzz(Parameter("theta"), 0, 1)
        params = np.random.random((1,))
        observable = SparsePauliOp.from_list([("ZZ", 1)])

        pubs = [(circuit, observable, params)]

        if group in {"pauli", "balanced_pauli", "local_c1"}:
            with pytest.raises(BuildError, match="GroupMode LOCAL_PAULI"):
                prepare(pubs, options)
        else:
            prepare(pubs, options)


class TestPrepareVanilla:
    """Tests for the vanilla prepare path (no mitigation)."""

    @pytest.mark.parametrize(
        "flags", [(True, True, True), (False, True, True), (False, False, False)]
    )
    @pytest.mark.parametrize("scenario", PARAM_BASIS_3Q_SCENARIOS.scenarios)
    def test_param_basis_expansion_3q(
        self, flags: tuple[bool, ...], scenario: ParamBasisScenario
    ) -> None:
        """Test parameter-basis expansion with three-qubit observables."""
        enable_gates, enable_measure, enable_measure_noise_learning = flags
        # TREX (measure_mitigation=True) rejects projection operators — use pure-Pauli
        # observables when measure_noise_learning is enabled.
        observables = (
            PARAM_BASIS_3Q_SCENARIOS.observables_pauli
            if enable_measure_noise_learning
            else PARAM_BASIS_3Q_SCENARIOS.observables_with_projectors
        )
        num_qubits = observables.num_qubits

        circuit = QuantumCircuit(num_qubits)
        circuit.rz(Parameter("alpha"), 0)

        twirling_options = TwirlingOptions()
        twirling_options.enable_gates = enable_gates
        twirling_options.enable_measure = enable_measure

        measure_noise_learning = (
            MeasureNoiseLearningOptions() if enable_measure_noise_learning else None
        )

        parameter_shape = scenario.parameter_shape
        observables_shape = scenario.observables_shape
        expected_pairs = scenario.expected_pairs

        pub_like = (
            circuit,
            observables.reshape(observables_shape),
            np.random.random(parameter_shape + (circuit.num_parameters,)),
        )
        pubs = [EstimatorPub.coerce(pub_like)]

        program = prepare_vanilla(
            pubs=pubs,
            twirling_options=twirling_options,
            shots=10,
            measure_noise_learning=measure_noise_learning,
        )

        # param_basis_pairs now lives in the qiskit_mitigation passthrough block.
        param_basis_pairs = program.passthrough_data["qiskit_mitigation"][0]["param_basis_pairs"]

        # Check that the param-basis pairs are the correct ones
        assert param_basis_pairs == expected_pairs

        # Check that the quantum program has one element per param-basis pair
        assert program.items[0].shape == (1, len(expected_pairs))

    @pytest.mark.parametrize(
        "flags",
        [
            (True, True, True),
            (False, True, True),
            (False, False, False),
            (True, False, False),
            (False, True, False),
            (True, True, False),
        ],
    )
    @pytest.mark.parametrize("scenario", SAMPLEX_CIRCUIT_SCENARIOS)
    def test_samplex_arguments_structure(
        self, flags: tuple[bool, ...], scenario: SamplexCircuitScenario
    ) -> None:
        """Test that samplex arguments have the expected structure for each circuit type."""
        enable_gates, enable_measure, enable_measure_noise_learning = flags
        twirling_options = TwirlingOptions()
        twirling_options.enable_gates = enable_gates
        twirling_options.enable_measure = enable_measure

        measure_noise_learning = (
            MeasureNoiseLearningOptions() if enable_measure_noise_learning else None
        )

        program = prepare_vanilla(
            pubs=[scenario.pub],
            twirling_options=twirling_options,
            shots=10,
            measure_noise_learning=measure_noise_learning,
        )
        assert_samplex_arguments_are_correct(program.items[0], scenario, inject_noise=False)

    @pytest.mark.parametrize("enable_gates", [True, False])
    @pytest.mark.parametrize("enable_measure", [True, False])
    def test_template_circuit(self, enable_gates: bool, enable_measure: bool) -> None:
        """Test that the template circuit has the expected clbits and parameter count."""
        twirling_options = TwirlingOptions()
        twirling_options.enable_gates = enable_gates
        twirling_options.enable_measure = enable_measure

        scenario = TEMPLATE_CIRCUIT_SCENARIO
        program = prepare_vanilla(
            pubs=[scenario.pub],
            twirling_options=twirling_options,
            shots=10,
        )
        assert_template_circuit_is_correct(program.items[0], scenario, enable_gates=enable_gates)

    @pytest.mark.parametrize("enable_gates", [True, False])
    @pytest.mark.parametrize("enable_measure", [True, False])
    def test_prepare_with_mid_circuit_measurements(
        self, enable_gates: bool, enable_measure: bool
    ) -> None:
        """Test the prepare function for circuits with mid-circuit measurements."""
        if enable_measure or not (enable_gates or enable_measure):
            pytest.skip(
                "Mid-circuit measurements are not yet fully supported by samplomatic, see"
                "Samplomatic issue #361."
            )

        circuit = QuantumCircuit(3, 3)
        circuit.h(0)
        circuit.cx(0, 1)
        # Add mid-circuit measurement
        circuit.measure(0, 0)
        # Continue with more gates after measurement
        circuit.h(0)
        circuit.cx(0, 2)

        observable = SparsePauliOp.from_list([("ZZZ", 1), ("XXX", 1), ("YYY", 1), ("IZI", 1)])
        pub = EstimatorPub.coerce((circuit, observable))

        twirling_options = TwirlingOptions()
        twirling_options.enable_gates = enable_gates
        twirling_options.enable_measure = enable_measure
        twirling_options.num_randomizations = 7
        twirling_options.strategy = "active-circuit"
        program = prepare_vanilla(pubs=[pub], twirling_options=twirling_options, shots=1024)

        assert len(program.items) == 1
        assert isinstance(program.items[0], SamplexItem)
        assert len(program.items[0].samplex.inputs().specs) == 2

        # 7 randomizations, 3 basis
        assert program.items[0].shape == (7 if enable_gates or enable_measure else 1, 3)

        # We expect two `basis_changes` specs, but can't be sure how they'll be ordered.
        # So we verify that we have exactly one of each expected specs.
        specs = program.items[0].samplex.inputs().specs
        for spec in specs:
            assert spec.name.startswith("basis_changes")
            assert spec.shape == (3,)

        samplex_args = program.items[0].samplex_arguments
        mid_circuit_names = [
            name for name in samplex_args if np.array_equal(samplex_args[name], np.zeros(3))
        ]
        final_meas_names = [
            name
            for name in samplex_args
            if np.array_equal(samplex_args[name], np.array([[2, 2, 2], [3, 3, 3], [1, 1, 1]]))
        ]
        assert len(mid_circuit_names) == 1
        assert len(final_meas_names) == 1

    def test_prepare_with_reserved_classical_register_name_raises(self) -> None:
        """Test that prepare raises error when circuit uses reserved classical register name."""
        circuit = QuantumCircuit(2)
        circuit.h(0)
        circuit.cx(0, 1)

        reserved_creg = ClassicalRegister(2, "_meas")
        circuit.add_register(reserved_creg)

        observable = SparsePauliOp.from_list([("ZZ", 1)])
        pub = EstimatorPub.coerce((circuit, observable))

        twirling_options = TwirlingOptions()
        twirling_options.enable_gates = True
        twirling_options.enable_measure = True

        with pytest.raises(ValueError) as context:
            prepare_vanilla([pub], twirling_options, 1024)

        assert "_meas" in str(context.value)
        assert "reserved" in str(context.value)

    @pytest.mark.parametrize("num_randomizations", [32, "auto"])
    def test_prepare_with_measure_noise_learning(
        self, num_randomizations: int | Literal["auto"]
    ) -> None:
        """Test that measure_noise_learning adds a correctly built TREX calibration item."""
        circuit1 = QuantumCircuit(2)
        circuit1.h(0)
        circuit1.cx(0, 1)
        circuit2 = QuantumCircuit(3)
        circuit2.h(0)
        circuit2.cx(0, 1)
        circuit2.cx(1, 2)

        pub1 = EstimatorPub.coerce((circuit1, SparsePauliOp.from_list([("ZZ", 1)])))
        pub2 = EstimatorPub.coerce((circuit2, SparsePauliOp.from_list([("ZZZ", 1)])))
        pubs = [pub1, pub2]

        twirling_options = TwirlingOptions()
        twirling_options.enable_gates = True
        twirling_options.enable_measure = True
        twirling_options.num_randomizations = 64

        measure_noise_learning = MeasureNoiseLearningOptions()
        measure_noise_learning.num_randomizations = num_randomizations

        program = prepare_vanilla(
            pubs, twirling_options, shots=1024, measure_noise_learning=measure_noise_learning
        )

        # Two estimation items (one per pub) + one TREX calibration item.
        assert len(program.items) == 3
        expected_trex_randomizations = (
            twirling_options.num_randomizations
            if num_randomizations == "auto"
            else num_randomizations
        )
        assert_trex_item_is_correct(
            program,
            pubs,
            expected_num_randomizations=expected_trex_randomizations,  # type: ignore[arg-type]
        )

    @pytest.mark.parametrize(
        "scenario", TWIRLING_SHAPE_SCENARIOS, ids=lambda scenario: scenario.label
    )
    def test_shapes_twirling_configs(self, scenario: TwirlingShapeScenario) -> None:
        """Verify the number of randomizations and program.shots."""
        qc = QuantumCircuit(2)
        qc.h(0)
        qc.cx(0, 1)
        pub = EstimatorPub.coerce((qc, SparsePauliOp.from_list([("ZZ", 1)])))

        program = prepare_vanilla(
            pubs=[pub],
            twirling_options=scenario.twirling_options,
            shots=scenario.shots,
        )

        item = program.items[0]
        assert item.shape[0] == scenario.expected_num_randomizations
        assert program.shots == scenario.expected_shots_per_randomization


class TestPreparePec:
    """Tests for the PEC prepare path."""

    @pytest.mark.parametrize("flags", [(True, True), (True, False)])
    @pytest.mark.parametrize("scenario", PARAM_BASIS_3Q_SCENARIOS.scenarios)
    def test_param_basis_expansion_3q(
        self, flags: tuple[bool, ...], scenario: ParamBasisScenario
    ) -> None:
        """Test parameter-basis expansion with three-qubit observables."""
        enable_measure, enable_measure_noise_learning = flags
        # TREX (measure_mitigation=True) rejects projection operators — use pure-Pauli
        # observables when measure_noise_learning is enabled.
        observables = (
            PARAM_BASIS_3Q_SCENARIOS.observables_pauli
            if enable_measure_noise_learning
            else PARAM_BASIS_3Q_SCENARIOS.observables_with_projectors
        )
        num_qubits = observables.num_qubits

        circuit = QuantumCircuit(num_qubits)
        circuit.rz(Parameter("alpha"), 0)

        twirling_options = TwirlingOptions()
        twirling_options.enable_gates = True
        twirling_options.enable_measure = enable_measure

        measure_noise_learning = (
            MeasureNoiseLearningOptions() if enable_measure_noise_learning else None
        )

        parameter_shape = scenario.parameter_shape
        observables_shape = scenario.observables_shape
        expected_pairs = scenario.expected_pairs

        pub_like = (
            circuit,
            observables.reshape(observables_shape),
            np.random.random(parameter_shape + (circuit.num_parameters,)),
        )
        pubs = [EstimatorPub.coerce(pub_like)]

        program = prepare_pec(
            pubs=pubs,
            twirling_options=twirling_options,
            shots=10,
            pec_options=PecOptions(),
            noise_model={},
            measure_noise_learning=measure_noise_learning,
        )

        # param_basis_pairs now lives in the qiskit_mitigation passthrough block.
        param_basis_pairs = program.passthrough_data["qiskit_mitigation"][0]["param_basis_pairs"]

        # Check that the param-basis pairs are the correct ones
        assert param_basis_pairs == expected_pairs

        # Check that the quantum program has one element per param-basis pair
        assert program.items[0].shape == (1, len(expected_pairs))

    @pytest.mark.parametrize("flags", [(True, False), (True, True)])
    @pytest.mark.parametrize("scenario", SAMPLEX_CIRCUIT_SCENARIOS)
    def test_samplex_arguments_structure(
        self, flags: tuple[bool, ...], scenario: SamplexCircuitScenario
    ) -> None:
        """Test that samplex arguments have the expected structure for each circuit type."""
        enable_measure, enable_measure_noise_learning = flags
        twirling_options = TwirlingOptions()
        twirling_options.enable_gates = True
        twirling_options.enable_measure = enable_measure

        measure_noise_learning = (
            MeasureNoiseLearningOptions() if enable_measure_noise_learning else None
        )

        # Build a noise model mapping covering the layers of all scenario pubs.
        pubs = [scenario.pub for scenario in SAMPLEX_CIRCUIT_SCENARIOS]
        layers = find_unique_layers(pubs, twirling_options, inject_noise=True)
        noise_model = {
            annot.ref: PauliLindbladMap.from_sparse_list(
                [("Z" * len(layer.qubits), list(range(len(layer.qubits))), 0.1)],
                num_qubits=len(layer.qubits),
            )
            for layer in layers
            if (annot := get_annotation(layer.operation, InjectNoise))
        }

        program = prepare_pec(
            pubs=[scenario.pub],
            twirling_options=twirling_options,
            shots=10,
            pec_options=PecOptions(),
            noise_model=noise_model,
            measure_noise_learning=measure_noise_learning,
        )
        # PEC always requires enable_gates=True
        assert_samplex_arguments_are_correct(program.items[0], scenario, inject_noise=True)

    def test_template_circuit(self) -> None:
        """Test that the template circuit has the expected clbits and parameter count."""
        twirling_options = TwirlingOptions()
        twirling_options.enable_gates = True
        twirling_options.enable_measure = True

        scenario = TEMPLATE_CIRCUIT_SCENARIO
        pubs = [scenario.pub]
        layers = find_unique_layers(pubs, twirling_options, inject_noise=True)
        noise_model = {
            annot.ref: PauliLindbladMap.from_sparse_list(
                [("Z" * len(layer.qubits), list(range(len(layer.qubits))), 0.1)],
                num_qubits=len(layer.qubits),
            )
            for layer in layers
            if (annot := get_annotation(layer.operation, InjectNoise))
        }

        program = prepare_pec(
            pubs=pubs,
            twirling_options=twirling_options,
            shots=10,
            pec_options=PecOptions(),
            noise_model=noise_model,
        )
        assert_template_circuit_is_correct(program.items[0], scenario, enable_gates=True)

    def test_prepare_pec_basic(self) -> None:
        """Test prepare_pec with basic PEC options and noise model."""
        circuit = QuantumCircuit(2)
        circuit.h(0)
        circuit.cx(0, 1)

        observable = SparsePauliOp.from_list([("ZZ", 1)])
        pub = EstimatorPub.coerce((circuit, observable))

        noise_model = PauliLindbladMap.from_sparse_list(
            [("XX", [0, 1], 0.1), ("ZZ", [0, 1], 0.05)], num_qubits=2
        )
        layers = find_unique_layers([pub], TwirlingOptions(), inject_noise=True)
        noise_layer_ref = ""
        for layer in layers:
            if annot := get_annotation(layer.operation, InjectNoise):
                noise_layer_ref = annot.ref

        noise_model = {noise_layer_ref: noise_model}

        pec_options = PecOptions()
        pec_options.noise_gain = 0.5

        twirling_options = TwirlingOptions()
        twirling_options.enable_gates = True
        twirling_options.enable_measure = True

        shots = 1024
        quantum_program = prepare_pec([pub], twirling_options, shots, pec_options, noise_model)

        assert isinstance(quantum_program, QuantumProgram)
        assert quantum_program.shots == 64
        assert len(quantum_program.items) == 1

        item = cast("SamplexItem", quantum_program.items[0])
        assert isinstance(item, SamplexItem)

        # Check that samplex_arguments contains pauli_lindblad_maps
        assert f"pauli_lindblad_maps.{noise_layer_ref}" in item.samplex_arguments
        assert (
            item.samplex_arguments[f"pauli_lindblad_maps.{noise_layer_ref}"]
            == noise_model[noise_layer_ref]
        )

        # Check that samplex_arguments contains noise_scales for the layer
        assert f"noise_scales.{noise_layer_ref}" in item.samplex_arguments
        # noise_gain = 0.5, so noise_scale = noise_gain - 1 = -0.5
        expected_noise_factor = pec_options.noise_gain - 1
        assert item.samplex_arguments[f"noise_scales.{noise_layer_ref}"] == expected_noise_factor

        # check number of randomizations
        expected_gamma = float(np.exp(2 * pec_options.noise_gain * (0.1 + 0.05)))
        overhead = expected_gamma**2
        expected_num_rands = math.ceil(overhead * (shots / 64))
        assert item.shape[0] == expected_num_rands

    def test_prepare_pec_with_auto_noise_gain(self) -> None:
        """Test prepare_pec with auto noise_gain (defaults to 0)."""
        circuit = QuantumCircuit(2)
        circuit.h(0)
        circuit.cx(0, 1)

        observable = SparsePauliOp.from_list([("ZZ", 1)])
        pub = EstimatorPub.coerce((circuit, observable))

        err_rate = 0.7
        max_overhead = 10
        noise_model = PauliLindbladMap.from_sparse_list([("IX", [0, 1], err_rate)], num_qubits=2)
        layers = find_unique_layers([pub], TwirlingOptions(), inject_noise=True)
        noise_layer_ref = ""
        for layer in layers:
            if annot := get_annotation(layer.operation, InjectNoise):
                noise_layer_ref = annot.ref

        noise_model = {noise_layer_ref: noise_model}

        pec_options = PecOptions()
        pec_options.noise_gain = "auto"
        pec_options.max_overhead = max_overhead

        twirling_options = TwirlingOptions()
        twirling_options.enable_gates = True
        twirling_options.enable_measure = True

        shots = 1024
        quantum_program = prepare_pec([pub], twirling_options, shots, pec_options, noise_model)

        item = cast("SamplexItem", quantum_program.items[0])

        assert f"noise_scales.{noise_layer_ref}" in item.samplex_arguments
        scaleless_gamma = float(np.exp(2 * err_rate))
        expected_noise_gain = -np.log(max_overhead) / np.log(scaleless_gamma**2)
        assert item.samplex_arguments[f"noise_scales.{noise_layer_ref}"] == expected_noise_gain

    def test_prepare_pec_raises_error_with_empty_noise_model(self) -> None:
        """Test that prepare_pec raises error when noise_model is empty."""
        circuit = QuantumCircuit(2)
        circuit.h(0)
        circuit.cx(0, 1)

        observable = SparsePauliOp.from_list([("ZZ", 1)])
        pub = EstimatorPub.coerce((circuit, observable))

        pec_options = PecOptions()
        pec_options.noise_gain = 0.5

        twirling_options = TwirlingOptions()
        twirling_options.enable_gates = True
        twirling_options.enable_measure = True

        with pytest.raises(ValueError, match="Noise model is missing"):
            prepare_pec([pub], twirling_options, 1024, pec_options, {})

    def test_prepare_pec_raises_error_with_missing_noise_model_key(self) -> None:
        """Test that prepare_pec raises error when noise_model is missing a noise model."""
        circuit1 = QuantumCircuit(2)
        circuit1.h(0)
        circuit1.cx(0, 1)

        circuit2 = QuantumCircuit(2)
        circuit2.h(0)
        circuit2.cz(0, 1)

        observable = SparsePauliOp.from_list([("ZZ", 1)])
        pub1 = EstimatorPub.coerce((circuit1, observable))
        pub2 = EstimatorPub.coerce((circuit2, observable))

        # Only provide noise model for one pub, but we have two pubs
        noise_model = PauliLindbladMap.from_sparse_list([("XX", [0, 1], 0.1)], num_qubits=2)
        layers = find_unique_layers([pub1], TwirlingOptions(), inject_noise=True)
        noise_layer_ref = ""
        for layer in layers:
            if annot := get_annotation(layer.operation, InjectNoise):
                noise_layer_ref = annot.ref

        noise_model = {noise_layer_ref: noise_model}

        pec_options = PecOptions()
        pec_options.noise_gain = 0.5

        twirling_options = TwirlingOptions()
        twirling_options.enable_gates = True
        twirling_options.enable_measure = True

        with pytest.raises(ValueError, match="Noise model is missing"):
            prepare_pec([pub1, pub2], twirling_options, 1024, pec_options, noise_model)

    def test_prepare_pec_warns_when_measurement_twirling_is_false(self) -> None:
        """Test that prepare_pec raises warns when measurement twirling is set to ``False``."""
        circuit = QuantumCircuit(2)
        circuit.h(0)
        circuit.cx(0, 1)

        observable = SparsePauliOp.from_list([("ZZ", 1)])
        pub = EstimatorPub.coerce((circuit, observable))

        noise_model = PauliLindbladMap.from_sparse_list(
            [("XX", [0, 1], 0.1), ("ZZ", [0, 1], 0.05)], num_qubits=2
        )
        layers = find_unique_layers([pub], TwirlingOptions(), inject_noise=True)
        noise_layer_ref = ""
        for layer in layers:
            if annot := get_annotation(layer.operation, InjectNoise):
                noise_layer_ref = annot.ref

        noise_model = {noise_layer_ref: noise_model}

        pec_options = PecOptions()
        pec_options.noise_gain = 0.5

        twirling_options = TwirlingOptions()
        twirling_options.enable_gates = True
        twirling_options.enable_measure = False

        with pytest.warns(UserWarning, match="twirling.enable_measure"):
            prepare_pec([pub], twirling_options, 10, pec_options, noise_model)

    @pytest.mark.parametrize("num_randomizations", [32, "auto"])
    def test_prepare_pec_with_measure_noise_learning(
        self, num_randomizations: int | Literal["auto"]
    ) -> None:
        """Test that measure_noise_learning adds a correctly built TREX calibration item."""
        circuit1 = QuantumCircuit(2)
        circuit1.h(0)
        circuit1.cx(0, 1)
        circuit2 = QuantumCircuit(3)
        circuit2.h(0)
        circuit2.cx(0, 1)
        circuit2.cx(1, 2)

        pub1 = EstimatorPub.coerce((circuit1, SparsePauliOp.from_list([("ZZ", 1)])))
        pub2 = EstimatorPub.coerce((circuit2, SparsePauliOp.from_list([("ZZZ", 1)])))
        pubs = [pub1, pub2]

        twirling_options = TwirlingOptions()
        twirling_options.enable_gates = True
        twirling_options.enable_measure = True
        twirling_options.num_randomizations = 64

        noise_model = trivial_noise_model(pubs, twirling_options)

        measure_noise_learning = MeasureNoiseLearningOptions()
        measure_noise_learning.num_randomizations = num_randomizations

        program = prepare_pec(
            pubs, twirling_options, 1024, PecOptions(), noise_model, measure_noise_learning
        )

        # 2 pubs + 1 TREX calibration item.
        assert len(program.items) == 3
        expected_trex_randomizations = (
            twirling_options.num_randomizations
            if num_randomizations == "auto"
            else num_randomizations
        )
        assert_trex_item_is_correct(
            program,
            pubs,
            expected_num_randomizations=expected_trex_randomizations,  # type: ignore[arg-type]
        )

    def test_prepare_pec_with_trivial_noise_maps(self) -> None:
        """Test ``prepare_pec`` with noise maps set to identity."""
        circuit = QuantumCircuit(2)
        circuit.h(0)
        circuit.cx(0, 1)

        observable = SparsePauliOp.from_list([("ZZ", 1)])
        pub = EstimatorPub.coerce((circuit, observable))

        # Create a simple noise model
        layers = find_unique_layers([pub], TwirlingOptions(), inject_noise=True)
        noise_layer_ref = ""
        for layer in layers:
            if annot := get_annotation(layer.operation, InjectNoise):
                noise_layer_ref = annot.ref
        noise_model = {noise_layer_ref: PauliLindbladMap.identity(num_qubits=2)}

        pec_options = PecOptions()
        twirling_options = TwirlingOptions()
        twirling_options.enable_gates = True
        twirling_options.enable_measure = True

        shots = 1024
        quantum_program = prepare_pec([pub], twirling_options, shots, pec_options, noise_model)
        item = cast("SamplexItem", quantum_program.items[0])
        assert item.samplex_arguments[f"noise_scales.{noise_layer_ref}"] == 0

    def test_prepare_pec_identical_pubs_have_same_num_randomizations(self) -> None:
        """Test that identical pubs produce the same number of randomizations.

        Regression test for a bug where ``num_randomizations`` was overwritten
        inside the per-pub loop, causing each subsequent pub to compound the
        previous pub's gamma-scaled value instead of starting from the baseline.
        """
        circuit = QuantumCircuit(2)
        circuit.h(0)
        circuit.cx(0, 1)

        observable = SparsePauliOp.from_list([("ZZ", 1)])
        pub = EstimatorPub.coerce((circuit, observable))

        noise_model = PauliLindbladMap.from_sparse_list(
            [("XX", [0, 1], 0.1), ("ZZ", [0, 1], 0.05)], num_qubits=2
        )
        layers = find_unique_layers([pub], TwirlingOptions(), inject_noise=True)
        noise_layer_ref = next(
            annot.ref for layer in layers if (annot := get_annotation(layer.operation, InjectNoise))
        )
        noise_model = {noise_layer_ref: noise_model}

        pec_options = PecOptions()
        pec_options.noise_gain = 0.5

        twirling_options = TwirlingOptions()
        twirling_options.enable_gates = True
        twirling_options.enable_measure = True

        quantum_program = prepare_pec([pub, pub], twirling_options, 1024, pec_options, noise_model)

        item0 = cast("SamplexItem", quantum_program.items[0])
        item1 = cast("SamplexItem", quantum_program.items[1])
        assert item0.shape[0] == item1.shape[0]

    @pytest.mark.parametrize(
        "scenario", TWIRLING_SHAPE_SCENARIOS, ids=lambda scenario: scenario.label
    )
    def test_shapes_twirling_configs(self, scenario: TwirlingShapeScenario) -> None:
        """Verify the number of randomizations and program.shots."""
        if not scenario.twirling_options.enable_gates:
            pytest.skip("PEC requires enable_gates=True.")

        pec_options = PecOptions()
        pec_options.noise_gain = 1.0  # no noise removal → gamma=1, no randomization overhead

        qc = QuantumCircuit(2)
        qc.h(0)
        qc.cx(0, 1)
        pub = EstimatorPub.coerce((qc, SparsePauliOp.from_list([("ZZ", 1)])))

        noise_model = trivial_noise_model([pub], scenario.twirling_options)
        program = prepare_pec(
            pubs=[pub],
            twirling_options=scenario.twirling_options,
            shots=scenario.shots,
            pec_options=pec_options,
            noise_model=noise_model,
        )

        item = program.items[0]
        assert item.shape[0] == scenario.expected_num_randomizations
        assert program.shots == scenario.expected_shots_per_randomization

    def test_shapes_overhead_scaling(self) -> None:
        """PEC overhead: num randomizations exceeds baseline when gamma > 1.

        Uses a non-trivial noise model with a known error rate so that gamma > 1 and
        the scaled num_randomizations exceeds the baseline.
        """
        pec_options = PecOptions()
        # noise_gain=0 means full PEC (maximum overhead scaling)
        pec_options.noise_gain = 0.0

        twirling_options = TwirlingOptions()
        twirling_options.enable_gates = True
        twirling_options.enable_measure = True

        qc = QuantumCircuit(2)
        qc.h(0)
        qc.cx(0, 1)
        pub = EstimatorPub.coerce((qc, SparsePauliOp.from_list([("ZZ", 1)])))

        # Build a non-trivial noise model with a meaningful error rate
        layers = find_unique_layers([pub], twirling_options, inject_noise=True)
        noise_model = {
            annot.ref: PauliLindbladMap.from_sparse_list(
                [("ZZ", [0, 1], 0.1)], num_qubits=len(layer.qubits)
            )
            for layer in layers
            if (annot := get_annotation(layer.operation, InjectNoise))
        }

        shots = 1024
        program = prepare_pec(
            pubs=[pub],
            twirling_options=twirling_options,
            shots=shots,
            pec_options=pec_options,
            noise_model=noise_model,
        )

        baseline_num_rand, _ = calculate_twirling_shots(shots, "auto", "auto")
        item = program.items[0]
        assert item.shape[0] > baseline_num_rand


class TestPrepareZne:
    """Tests for the ZNE prepare path."""

    @pytest.mark.parametrize(
        "flags", [(True, True, True), (False, True, True), (False, False, False)]
    )
    @pytest.mark.parametrize("scenario", PARAM_BASIS_3Q_SCENARIOS.scenarios)
    def test_param_basis_expansion_3q(
        self, flags: tuple[bool, ...], scenario: ParamBasisScenario
    ) -> None:
        """Test parameter-basis expansion with three-qubit observables."""
        enable_gates, enable_measure, enable_measure_noise_learning = flags
        # TREX (measure_mitigation=True) rejects projection operators — use pure-Pauli
        # observables when measure_noise_learning is enabled.
        observables = (
            PARAM_BASIS_3Q_SCENARIOS.observables_pauli
            if enable_measure_noise_learning
            else PARAM_BASIS_3Q_SCENARIOS.observables_with_projectors
        )
        num_qubits = observables.num_qubits

        circuit = QuantumCircuit(num_qubits)
        circuit.rz(Parameter("alpha"), 0)

        twirling_options = TwirlingOptions()
        twirling_options.enable_gates = enable_gates
        twirling_options.enable_measure = enable_measure

        measure_noise_learning = (
            MeasureNoiseLearningOptions() if enable_measure_noise_learning else None
        )

        parameter_shape = scenario.parameter_shape
        observables_shape = scenario.observables_shape
        expected_pairs = scenario.expected_pairs

        pub_like = (
            circuit,
            observables.reshape(observables_shape),
            np.random.random(parameter_shape + (circuit.num_parameters,)),
        )
        pubs = [EstimatorPub.coerce(pub_like)]

        program = prepare_zne(
            pubs=pubs,
            twirling_options=twirling_options,
            shots=10,
            zne_options=ZneOptions(),
            measure_noise_learning=measure_noise_learning,
        )

        # param_basis_pairs now lives in the qiskit_mitigation passthrough block.
        param_basis_pairs = program.passthrough_data["qiskit_mitigation"][0]["param_basis_pairs"]

        # Check that the param-basis pairs are the correct ones
        assert param_basis_pairs == expected_pairs

        # Check that the quantum program has one element per param-basis pair
        assert program.items[0].shape == (1, len(expected_pairs))

    @pytest.mark.parametrize(
        "flags",
        [
            (True, True, True),
            (False, True, True),
            (False, False, False),
            (True, False, False),
            (False, True, False),
            (True, True, False),
        ],
    )
    @pytest.mark.parametrize("scenario", SAMPLEX_CIRCUIT_SCENARIOS)
    def test_samplex_arguments_structure(
        self, flags: tuple[bool, ...], scenario: SamplexCircuitScenario
    ) -> None:
        """Test that samplex arguments have the expected structure for each circuit type."""
        enable_gates, enable_measure, enable_measure_noise_learning = flags
        twirling_options = TwirlingOptions()
        twirling_options.enable_gates = enable_gates
        twirling_options.enable_measure = enable_measure

        measure_noise_learning = (
            MeasureNoiseLearningOptions() if enable_measure_noise_learning else None
        )

        zne_options = ZneOptions()
        zne_options.amplifier = "gate_folding"
        zne_options.noise_factors = [1, 3, 5]

        program = prepare_zne(
            pubs=[scenario.pub],
            twirling_options=twirling_options,
            shots=10,
            zne_options=zne_options,
            measure_noise_learning=measure_noise_learning,
        )
        # One item per noise factor; skip any trailing TREX item.
        for item in program.items[: len(zne_options.noise_factors)]:
            assert_samplex_arguments_are_correct(item, scenario, inject_noise=False)

    @pytest.mark.parametrize("enable_gates", [True, False])
    @pytest.mark.parametrize("enable_measure", [True, False])
    def test_template_circuit(self, enable_gates: bool, enable_measure: bool) -> None:
        """Test that the template circuit has the expected clbits and parameter count."""
        twirling_options = TwirlingOptions()
        twirling_options.enable_gates = enable_gates
        twirling_options.enable_measure = enable_measure

        zne_options = ZneOptions()
        zne_options.amplifier = "gate_folding"
        zne_options.noise_factors = [1, 3, 5]

        scenario = TEMPLATE_CIRCUIT_SCENARIO
        program = prepare_zne(
            pubs=[scenario.pub],
            twirling_options=twirling_options,
            shots=10,
            zne_options=zne_options,
        )
        # One item per noise factor; verify that the template scales correctly.
        for noise_factor, item in zip(
            zne_options.noise_factors, program.items[: len(zne_options.noise_factors)]
        ):
            assert_template_circuit_is_correct(
                item,
                scenario,
                enable_gates=enable_gates,
                noise_factor=noise_factor,  # type: ignore[arg-type]
            )

    def test_prepare_zne_basic(self) -> None:
        """Test prepare_zne with basic ZNE options."""
        circuit = QuantumCircuit(2)
        circuit.h(0)
        circuit.cx(0, 1)

        observable = SparsePauliOp.from_list([("ZZ", 1)])
        pub = EstimatorPub.coerce((circuit, observable))

        noise_factors = [1.0, 2.0, 3.0]
        zne_options = ZneOptions()
        zne_options.amplifier = "gate_folding"
        zne_options.noise_factors = noise_factors
        shots = 1024
        quantum_program = prepare_zne([pub], TwirlingOptions(), shots, zne_options)

        assert isinstance(quantum_program, QuantumProgram)
        # Should have len(noise_factors) items for the single pub
        assert len(quantum_program.items) == len(noise_factors)

        for item in quantum_program.items:
            assert isinstance(item, SamplexItem)

    @pytest.mark.parametrize(
        "folding_method", ["gate_folding", "gate_folding_front", "gate_folding_back"]
    )
    def test_prepare_zne_with_different_folding_methods(
        self, folding_method: Literal["gate_folding", "gate_folding_front", "gate_folding_back"]
    ) -> None:
        """Test prepare_zne with different folding methods."""
        circuit = QuantumCircuit(2)
        circuit.h(0)
        circuit.cx(0, 1)

        observable = SparsePauliOp.from_list([("ZZ", 1)])
        pub = EstimatorPub.coerce((circuit, observable))

        noise_factors = [1.0, 2.0]
        zne_options = ZneOptions()
        zne_options.amplifier = folding_method
        zne_options.noise_factors = noise_factors
        shots = 1024
        quantum_program = prepare_zne([pub], TwirlingOptions(), shots, zne_options)

        assert isinstance(quantum_program, QuantumProgram)
        assert len(quantum_program.items) == len(noise_factors)

    @pytest.mark.parametrize("num_randomizations", [32, "auto"])
    def test_prepare_zne_with_measure_noise_learning(
        self, num_randomizations: int | Literal["auto"]
    ) -> None:
        """Test that measure_noise_learning adds a correctly built TREX calibration item."""
        circuit1 = QuantumCircuit(2)
        circuit1.h(0)
        circuit1.cx(0, 1)
        circuit2 = QuantumCircuit(3)
        circuit2.h(0)
        circuit2.cx(0, 1)
        circuit2.cx(1, 2)

        pub1 = EstimatorPub.coerce((circuit1, SparsePauliOp.from_list([("ZZ", 1)])))
        pub2 = EstimatorPub.coerce((circuit2, SparsePauliOp.from_list([("ZZZ", 1)])))
        pubs = [pub1, pub2]

        noise_factors = [1.0, 2.0]
        zne_options = ZneOptions()
        zne_options.amplifier = "gate_folding"
        zne_options.noise_factors = noise_factors

        twirling_options = TwirlingOptions()
        twirling_options.enable_gates = True
        twirling_options.enable_measure = True
        twirling_options.num_randomizations = 64

        measure_noise_learning = MeasureNoiseLearningOptions()
        measure_noise_learning.num_randomizations = num_randomizations

        program = prepare_zne(
            pubs, twirling_options, 1024, zne_options, measure_noise_learning=measure_noise_learning
        )

        # 2 pubs * 2 noise_factors + 1 TREX calibration item.
        assert len(program.items) == len(pubs) * len(noise_factors) + 1
        expected_trex_randomizations = (
            twirling_options.num_randomizations
            if num_randomizations == "auto"
            else num_randomizations
        )
        assert_trex_item_is_correct(
            program,
            pubs,
            expected_num_randomizations=expected_trex_randomizations,  # type: ignore[arg-type]
        )

    def test_prepare_zne_raises_error_with_less_than_2_noise_factors(self) -> None:
        """Test that prepare_zne raises when noise_factors has less than 2 points."""
        zne_options = ZneOptions()
        zne_options.amplifier = "gate_folding"
        with pytest.raises(ValueError, match="Must have at least two noise factors"):
            zne_options.noise_factors = [1.5]

    def test_prepare_zne_raises_error_with_too_few_noise_factors_for_extrapolator(self) -> None:
        """Test that prepare_zne rejects noise_factors under-specified for the extrapolator."""
        circuit = QuantumCircuit(2)
        circuit.h(0)
        observable = SparsePauliOp.from_list([("ZZ", 1)])
        pub = EstimatorPub.coerce((circuit, observable))

        twirling_options = TwirlingOptions()

        zne_options = ZneOptions()
        zne_options.amplifier = "gate_folding"
        zne_options.extrapolator = "double_exponential"
        zne_options.noise_factors = [1.0, 3.0]

        with pytest.raises(
            IBMInputValueError, match="double_exponential requires at least 4 noise_factors"
        ):
            prepare_zne([pub], twirling_options, 100, zne_options)

    @pytest.mark.parametrize(
        "scenario", TWIRLING_SHAPE_SCENARIOS, ids=lambda scenario: scenario.label
    )
    def test_shapes_twirling_configs(self, scenario: TwirlingShapeScenario) -> None:
        """Verify the number of randomizations and program.shots."""
        noise_factors = [1.0, 3.0]
        zne_options = ZneOptions()
        zne_options.amplifier = "gate_folding"
        zne_options.noise_factors = noise_factors

        qc = QuantumCircuit(2)
        qc.h(0)
        qc.cx(0, 1)
        pub = EstimatorPub.coerce((qc, SparsePauliOp.from_list([("ZZ", 1)])))

        program = prepare_zne(
            pubs=[pub],
            twirling_options=scenario.twirling_options,
            shots=scenario.shots,
            zne_options=zne_options,
        )

        assert len(program.items) == len(noise_factors)
        for item in program.items:
            assert item.shape[0] == scenario.expected_num_randomizations
        assert program.shots == scenario.expected_shots_per_randomization


class TestPreparePea:
    """Tests for the PEA prepare path."""

    @pytest.mark.parametrize("flags", [(True, True), (True, False)])
    @pytest.mark.parametrize("scenario", PARAM_BASIS_3Q_SCENARIOS.scenarios)
    def test_param_basis_expansion_3q(
        self, flags: tuple[bool, ...], scenario: ParamBasisScenario
    ) -> None:
        """Test parameter-basis expansion with three-qubit observables."""
        enable_measure, enable_measure_noise_learning = flags
        # TREX (measure_mitigation=True) rejects projection operators — use pure-Pauli
        # observables when measure_noise_learning is enabled.
        observables = (
            PARAM_BASIS_3Q_SCENARIOS.observables_pauli
            if enable_measure_noise_learning
            else PARAM_BASIS_3Q_SCENARIOS.observables_with_projectors
        )
        num_qubits = observables.num_qubits

        circuit = QuantumCircuit(num_qubits)
        circuit.rz(Parameter("alpha"), 0)

        twirling_options = TwirlingOptions()
        twirling_options.enable_gates = True
        twirling_options.enable_measure = enable_measure

        measure_noise_learning = (
            MeasureNoiseLearningOptions() if enable_measure_noise_learning else None
        )

        zne_options = ZneOptions()
        zne_options.amplifier = "pea"
        zne_options.noise_factors = [1, 2, 3, 4]

        parameter_shape = scenario.parameter_shape
        observables_shape = scenario.observables_shape
        expected_pairs = scenario.expected_pairs

        pub_like = (
            circuit,
            observables.reshape(observables_shape),
            np.random.random(parameter_shape + (circuit.num_parameters,)),
        )
        pubs = [EstimatorPub.coerce(pub_like)]

        program = prepare_pea(
            pubs=pubs,
            twirling_options=twirling_options,
            shots=10,
            zne_options=zne_options,
            noise_model={},
            measure_noise_learning=measure_noise_learning,
        )

        # param_basis_pairs now lives in the qiskit_mitigation passthrough block.
        param_basis_pairs = program.passthrough_data["qiskit_mitigation"][0]["param_basis_pairs"]

        # Check that the param-basis pairs are the correct ones
        assert param_basis_pairs == expected_pairs

        # Check that the quantum program has one element per param-basis pair
        assert program.items[0].shape == (len(zne_options.noise_factors), 1, len(expected_pairs))

    @pytest.mark.parametrize("flags", [(True, False), (True, True)])
    @pytest.mark.parametrize("scenario", SAMPLEX_CIRCUIT_SCENARIOS)
    def test_samplex_arguments_structure(
        self, flags: tuple[bool, ...], scenario: SamplexCircuitScenario
    ) -> None:
        """Test that samplex arguments have the expected structure for each circuit type."""
        enable_measure, enable_measure_noise_learning = flags
        twirling_options = TwirlingOptions()
        twirling_options.enable_gates = True
        twirling_options.enable_measure = enable_measure

        measure_noise_learning = (
            MeasureNoiseLearningOptions() if enable_measure_noise_learning else None
        )

        zne_options = ZneOptions()
        zne_options.amplifier = "pea"
        zne_options.noise_factors = [1, 2, 3]

        # Build a noise model mapping covering the layers of all scenario pubs.
        pubs = [scenario.pub for scenario in SAMPLEX_CIRCUIT_SCENARIOS]
        layers = find_unique_layers(pubs, twirling_options, inject_noise=True)
        noise_model = {
            annot.ref: PauliLindbladMap.from_sparse_list(
                [("Z" * len(layer.qubits), list(range(len(layer.qubits))), 0.1)],
                num_qubits=len(layer.qubits),
            )
            for layer in layers
            if (annot := get_annotation(layer.operation, InjectNoise))
        }

        program = prepare_pea(
            pubs=[scenario.pub],
            twirling_options=twirling_options,
            shots=10,
            zne_options=zne_options,
            noise_model=noise_model,
            measure_noise_learning=measure_noise_learning,
        )
        # PEA always requires enable_gates=True
        assert_samplex_arguments_are_correct(program.items[0], scenario, inject_noise=True)

    def test_template_circuit(self) -> None:
        """Test that the template circuit has the expected clbits and parameter count."""
        twirling_options = TwirlingOptions()
        twirling_options.enable_gates = True
        twirling_options.enable_measure = True

        zne_options = ZneOptions()
        zne_options.amplifier = "pea"
        zne_options.noise_factors = [1, 2, 3]

        scenario = TEMPLATE_CIRCUIT_SCENARIO
        pubs = [scenario.pub]
        layers = find_unique_layers(pubs, twirling_options, inject_noise=True)
        noise_model = {
            annot.ref: PauliLindbladMap.from_sparse_list(
                [("Z" * len(layer.qubits), list(range(len(layer.qubits))), 0.1)],
                num_qubits=len(layer.qubits),
            )
            for layer in layers
            if (annot := get_annotation(layer.operation, InjectNoise))
        }

        program = prepare_pea(
            pubs=pubs,
            twirling_options=twirling_options,
            shots=10,
            zne_options=zne_options,
            noise_model=noise_model,
        )
        assert_template_circuit_is_correct(program.items[0], scenario, enable_gates=True)

    def test_prepare_pea_basic(self) -> None:
        """Test prepare_pea with basic noise factors and noise model."""
        circuit = QuantumCircuit(2)
        circuit.h(0)
        circuit.cx(0, 1)

        observable = SparsePauliOp.from_list([("ZZ", 1)])
        pub = EstimatorPub.coerce((circuit, observable))

        noise_model = PauliLindbladMap.from_sparse_list(
            [("XX", [0, 1], 0.1), ("ZZ", [0, 1], 0.05)], num_qubits=2
        )
        layers = find_unique_layers([pub], TwirlingOptions(), inject_noise=True)
        noise_layer_ref = ""
        for layer in layers:
            if annot := get_annotation(layer.operation, InjectNoise):
                noise_layer_ref = annot.ref

        noise_model = {noise_layer_ref: noise_model}

        noise_factors = [1, 1.5, 2, 2.5, 3]
        zne_options = ZneOptions()
        zne_options.amplifier = "pea"
        zne_options.noise_factors = noise_factors

        twirling_options = TwirlingOptions()
        twirling_options.enable_gates = True
        twirling_options.enable_measure = True

        shots = 1024
        quantum_program = prepare_pea([pub], twirling_options, shots, zne_options, noise_model)

        assert isinstance(quantum_program, QuantumProgram)
        assert quantum_program.shots == 64
        assert len(quantum_program.items) == 1

        item = cast("SamplexItem", quantum_program.items[0])
        assert isinstance(item, SamplexItem)
        # Check samplex shape
        auto_num_rand = math.ceil(shots / (max(64, math.ceil(shots / 32))))
        # The expected shape is (num_noise_factors, num_randomizations, bases * num_param_sets)
        expected_shape = (len(noise_factors), auto_num_rand, 1)
        assert item.shape == expected_shape

        # Check that samplex_arguments contains pauli_lindblad_maps
        assert f"pauli_lindblad_maps.{noise_layer_ref}" in item.samplex_arguments
        assert (
            item.samplex_arguments[f"pauli_lindblad_maps.{noise_layer_ref}"]
            == noise_model[noise_layer_ref]
        )

        # Check that samplex_arguments contains noise_scales for the layer
        assert f"noise_scales.{noise_layer_ref}" in item.samplex_arguments
        # noise_scales = noise_factors - 1, shape is (num_noise_factors, 1, 1)
        expected_noise_scales = np.array([[[factor - 1]] for factor in noise_factors])
        assert np.all(
            item.samplex_arguments[f"noise_scales.{noise_layer_ref}"] == expected_noise_scales
        )

    def test_prepare_pea_raises_error_with_empty_noise_model(self) -> None:
        """Test that prepare_pea raises error when noise_model is empty."""
        circuit = QuantumCircuit(2)
        circuit.h(0)
        circuit.cx(0, 1)

        observable = SparsePauliOp.from_list([("ZZ", 1)])
        pub = EstimatorPub.coerce((circuit, observable))

        noise_factors = [1, 1.5, 2, 2.5, 3]
        zne_options = ZneOptions()
        zne_options.amplifier = "pea"
        zne_options.noise_factors = noise_factors

        twirling_options = TwirlingOptions()
        twirling_options.enable_gates = True
        twirling_options.enable_measure = True

        with pytest.raises(ValueError, match="Noise model is missing"):
            prepare_pea([pub], twirling_options, 1024, zne_options, {})

    def test_prepare_pea_raises_error_with_missing_noise_model_key(self) -> None:
        """Test that prepare_pea raises error when noise_model is missing a noise model."""
        circuit1 = QuantumCircuit(2)
        circuit1.h(0)
        circuit1.cx(0, 1)

        circuit2 = QuantumCircuit(2)
        circuit2.h(0)
        circuit2.cz(0, 1)

        observable = SparsePauliOp.from_list([("ZZ", 1)])
        pub1 = EstimatorPub.coerce((circuit1, observable))
        pub2 = EstimatorPub.coerce((circuit2, observable))

        # Only provide noise model for one pub, but we have two pubs
        noise_model = PauliLindbladMap.from_sparse_list([("XX", [0, 1], 0.1)], num_qubits=2)
        layers = find_unique_layers([pub1], TwirlingOptions(), inject_noise=True)
        noise_layer_ref_pub1 = ""
        for layer in layers:
            if annot := get_annotation(layer.operation, InjectNoise):
                noise_layer_ref_pub1 = annot.ref

        noise_model = {noise_layer_ref_pub1: noise_model}

        noise_factors = [1, 1.5, 2, 2.5, 3]
        zne_options = ZneOptions()
        zne_options.amplifier = "pea"
        zne_options.noise_factors = noise_factors

        twirling_options = TwirlingOptions()
        twirling_options.enable_gates = True
        twirling_options.enable_measure = True

        with pytest.raises(ValueError, match="Noise model is missing"):
            prepare_pea([pub1, pub2], twirling_options, 1024, zne_options, noise_model)

    def test_prepare_pea_warns_when_measurement_twirling_is_false(self) -> None:
        """Test that prepare_pea raises warns when measurement twirling is set to ``False``."""
        circuit = QuantumCircuit(2)
        circuit.h(0)
        circuit.cx(0, 1)

        observable = SparsePauliOp.from_list([("ZZ", 1)])
        pub = EstimatorPub.coerce((circuit, observable))

        noise_model = PauliLindbladMap.from_sparse_list(
            [("XX", [0, 1], 0.1), ("ZZ", [0, 1], 0.05)], num_qubits=2
        )
        layers = find_unique_layers([pub], TwirlingOptions(), inject_noise=True)
        noise_layer_ref = ""
        for layer in layers:
            if annot := get_annotation(layer.operation, InjectNoise):
                noise_layer_ref = annot.ref

        noise_model = {noise_layer_ref: noise_model}

        twirling_options = TwirlingOptions()
        twirling_options.enable_gates = True
        twirling_options.enable_measure = False

        zne_options = ZneOptions()
        zne_options.amplifier = "pea"

        with pytest.warns(UserWarning, match="twirling.enable_measure"):
            prepare_pea([pub], twirling_options, 10, zne_options, noise_model)

    @pytest.mark.parametrize("num_randomizations", [32, "auto"])
    def test_prepare_pea_with_measure_noise_learning(
        self, num_randomizations: int | Literal["auto"]
    ) -> None:
        """Test that measure_noise_learning adds a correctly built TREX calibration item."""
        circuit1 = QuantumCircuit(2)
        circuit1.h(0)
        circuit1.cx(0, 1)
        circuit2 = QuantumCircuit(3)
        circuit2.h(0)
        circuit2.cx(0, 1)
        circuit2.cx(1, 2)

        pub1 = EstimatorPub.coerce((circuit1, SparsePauliOp.from_list([("ZZ", 1)])))
        pub2 = EstimatorPub.coerce((circuit2, SparsePauliOp.from_list([("ZZZ", 1)])))
        pubs = [pub1, pub2]

        twirling_options = TwirlingOptions()
        twirling_options.enable_gates = True
        twirling_options.enable_measure = True
        twirling_options.num_randomizations = 64

        noise_model = trivial_noise_model(pubs, twirling_options)

        zne_options = ZneOptions()
        zne_options.amplifier = "pea"
        zne_options.noise_factors = [1.0, 2.0]

        measure_noise_learning = MeasureNoiseLearningOptions()
        measure_noise_learning.num_randomizations = num_randomizations

        program = prepare_pea(
            pubs, twirling_options, 1024, zne_options, noise_model, measure_noise_learning
        )

        # 2 pubs + 1 TREX calibration item.
        assert len(program.items) == 3
        expected_trex_randomizations = (
            twirling_options.num_randomizations
            if num_randomizations == "auto"
            else num_randomizations
        )
        assert_trex_item_is_correct(
            program,
            pubs,
            expected_num_randomizations=expected_trex_randomizations,  # type: ignore[arg-type]
        )

    def test_prepare_pea_raises_error_with_less_than_2_noise_factors(self) -> None:
        """Test that prepare_pea raises when noise_factors has less than 2 points."""
        zne_options = ZneOptions()
        zne_options.amplifier = "pea"
        with pytest.raises(ValueError, match="Must have at least two noise factors"):
            zne_options.noise_factors = [1.5]

    def test_prepare_pea_raises_error_with_too_few_noise_factors_for_extrapolator(self) -> None:
        """Test that prepare_pea rejects noise_factors under-specified for the extrapolator."""
        circuit = QuantumCircuit(2)
        circuit.h(0)
        observable = SparsePauliOp.from_list([("ZZ", 1)])
        pub = EstimatorPub.coerce((circuit, observable))

        twirling_options = TwirlingOptions()
        twirling_options.enable_gates = True

        zne_options = ZneOptions()
        zne_options.amplifier = "pea"
        zne_options.extrapolator = "double_exponential"
        zne_options.noise_factors = [1.0, 3.0]

        with pytest.raises(
            IBMInputValueError, match="double_exponential requires at least 4 noise_factors"
        ):
            prepare_pea([pub], twirling_options, shots=100, zne_options=zne_options, noise_model={})

    @pytest.mark.parametrize(
        "scenario", TWIRLING_SHAPE_SCENARIOS, ids=lambda scenario: scenario.label
    )
    def test_shapes_twirling_configs(self, scenario: TwirlingShapeScenario) -> None:
        """Verify the number of randomizations and program.shots.

        PEA shape is (num_noise_factors, num_randomizations, num_basis).
        """
        if not scenario.twirling_options.enable_gates:
            pytest.skip("PEA requires enable_gates=True.")

        noise_factors = [1.0, 3.0]
        zne_options = ZneOptions()
        zne_options.amplifier = "pea"
        zne_options.noise_factors = noise_factors

        qc = QuantumCircuit(2)
        qc.h(0)
        qc.cx(0, 1)
        pub = EstimatorPub.coerce((qc, SparsePauliOp.from_list([("ZZ", 1)])))

        noise_model = trivial_noise_model([pub], scenario.twirling_options)
        program = prepare_pea(
            pubs=[pub],
            twirling_options=scenario.twirling_options,
            shots=scenario.shots,
            zne_options=zne_options,
            noise_model=noise_model,
        )

        item = program.items[0]
        assert item.shape[0] == len(noise_factors)
        assert item.shape[1] == scenario.expected_num_randomizations
        assert program.shots == scenario.expected_shots_per_randomization


class TestPrepareLayerTagCorrespondence:
    """Tests verifying correspondence between find_unique_layers and prepare tags for Estimator.

    The two paths don't share all of the code, so it's important to make nothing diverges.
    """

    @pytest.mark.parametrize(
        "scenario", SAMPLEX_CIRCUIT_SCENARIOS, ids=lambda scenario: scenario.label
    )
    @pytest.mark.parametrize("options_dict", PATHWAY_OPTIONS)
    def test_tags_match_all_scenarios_and_pathways(
        self, scenario: SamplexCircuitScenario, options_dict: dict[str, Any]
    ) -> None:
        """Verify that barrier tags in prepare match Tag annotations from find_unique_layers."""
        pub = scenario.pub
        estimator = Estimator(mode=FakeManilaV2())
        estimator.options.update(**options_dict)

        if estimator.options.resilience.pec_mitigation or (
            estimator.options.resilience.zne_mitigation
            and estimator.options.resilience.zne.amplifier == "pea"
        ):
            gate_layers = estimator.find_unique_layers([pub], types="gates")
            estimator.options.resilience.layer_noise_model = [
                (layer, PauliLindbladMap.identity(num_qubits=layer.operation.num_qubits))
                for layer in gate_layers
            ]

        program, _ = prepare([pub], estimator.options, precision=0.1, add_tags=True)
        program_tags = extract_program_barrier_tags(program)

        all_layers = estimator.find_unique_layers([pub], types="all")
        expected_tags = {
            annotation.ref
            for layer in all_layers
            if (annotation := get_annotation(layer.operation, Tag)) is not None
        }

        assert len(program_tags) > 0
        assert program_tags == expected_tags

    @pytest.mark.parametrize(
        "scenario", SAMPLEX_CIRCUIT_SCENARIOS, ids=lambda scenario: scenario.label
    )
    @pytest.mark.parametrize("options_dict", NOISE_INJECTING_PATHWAY_OPTIONS)
    def test_noise_models_match_samplex_arguments(
        self, scenario: SamplexCircuitScenario, options_dict: dict[str, Any]
    ) -> None:
        """Verify that samplex noise references match InjectNoise.ref from find_unique_layers."""
        pub = scenario.pub
        estimator = Estimator(mode=FakeManilaV2())
        estimator.options.update(**options_dict)

        gate_layers = estimator.find_unique_layers([pub], types="gates")
        estimator.options.resilience.layer_noise_model = [
            (layer, PauliLindbladMap.identity(num_qubits=layer.operation.num_qubits))
            for layer in gate_layers
        ]

        program, _ = prepare([pub], estimator.options, precision=0.1, add_tags=True)
        samplex_noise_refs = extract_samplex_noise_refs(program)

        expected_noise_refs = {
            annotation.ref
            for layer in gate_layers
            if (annotation := get_annotation(layer.operation, InjectNoise)) is not None
        }

        assert samplex_noise_refs == expected_noise_refs
        assert len(samplex_noise_refs) == scenario.num_noise_maps

    @pytest.mark.parametrize("options_dict", PATHWAY_OPTIONS)
    def test_template_circuit_scenario_tags_match(self, options_dict: dict[str, Any]) -> None:
        """Verify tag correspondence using TEMPLATE_CIRCUIT_SCENARIO."""
        pub = TEMPLATE_CIRCUIT_SCENARIO.pub
        estimator = Estimator(mode=FakeManilaV2())
        estimator.options.update(**options_dict)

        if estimator.options.resilience.pec_mitigation or (
            estimator.options.resilience.zne_mitigation
            and estimator.options.resilience.zne.amplifier == "pea"
        ):
            gate_layers = estimator.find_unique_layers([pub], types="gates")
            estimator.options.resilience.layer_noise_model = [
                (layer, PauliLindbladMap.identity(num_qubits=layer.operation.num_qubits))
                for layer in gate_layers
            ]

        program, _ = prepare([pub], estimator.options, precision=0.1, add_tags=True)
        program_tags = extract_program_barrier_tags(program)

        all_layers = estimator.find_unique_layers([pub], types="all")
        expected_tags = {
            annotation.ref
            for layer in all_layers
            if (annotation := get_annotation(layer.operation, Tag)) is not None
        }

        assert len(program_tags) > 0
        assert program_tags == expected_tags

    @pytest.mark.parametrize("options_dict", PATHWAY_OPTIONS)
    def test_multi_pub_deduplication_tags_match(self, options_dict: dict[str, Any]) -> None:
        """Verify tag and noise-reference deduplication across a batch of multiple PUBs."""
        all_pubs = [s.pub for s in SAMPLEX_CIRCUIT_SCENARIOS]
        estimator = Estimator(mode=FakeManilaV2())
        estimator.options.update(**options_dict)

        if estimator.options.resilience.pec_mitigation or (
            estimator.options.resilience.zne_mitigation
            and estimator.options.resilience.zne.amplifier == "pea"
        ):
            gate_layers = estimator.find_unique_layers(all_pubs, types="gates")
            estimator.options.resilience.layer_noise_model = [
                (layer, PauliLindbladMap.identity(num_qubits=layer.operation.num_qubits))
                for layer in gate_layers
            ]

        program, _ = prepare(all_pubs, estimator.options, precision=0.1, add_tags=True)
        program_tags = extract_program_barrier_tags(program)

        all_layers = estimator.find_unique_layers(all_pubs, types="all")
        expected_tags = {
            annotation.ref
            for layer in all_layers
            if (annotation := get_annotation(layer.operation, Tag)) is not None
        }

        assert len(program_tags) > 0
        assert program_tags == expected_tags

        if estimator.options.resilience.pec_mitigation or (
            estimator.options.resilience.zne_mitigation
            and estimator.options.resilience.zne.amplifier == "pea"
        ):
            program_noise_refs = extract_samplex_noise_refs(program)
            gate_layers = estimator.find_unique_layers(all_pubs, types="gates")
            expected_noise_refs = {
                annotation.ref
                for layer in gate_layers
                if (annotation := get_annotation(layer.operation, InjectNoise)) is not None
            }
            assert program_noise_refs == expected_noise_refs

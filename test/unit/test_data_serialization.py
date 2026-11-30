# This code is part of Qiskit.
#
# (C) Copyright IBM 2021-2026.
#
# This code is licensed under the Apache License, Version 2.0. You may
# obtain a copy of this license in the LICENSE.txt file in the root directory
# of this source tree or at http://www.apache.org/licenses/LICENSE-2.0.
#
# Any modifications or derivative works of this code must retain this
# copyright notice, and modified files need to carry a notice indicating
# that they have been altered from the originals.

"""Tests for runtime data serialization."""

from __future__ import annotations

import base64
import json
import subprocess
import sys
import tempfile
import warnings
import zlib
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
import pytest
import qiskit.quantum_info as qi
from qiskit.circuit import Parameter, ParameterVector, QuantumCircuit
from qiskit.circuit.library import CXGate, PhaseGate, U2Gate, efficient_su2
from qiskit.exceptions import QiskitError
from qiskit.primitives.containers import (
    BitArray,
    DataBin,
    PrimitiveResult,
    PubResult,
    SamplerPubResult,
)
from qiskit.primitives.containers.bindings_array import BindingsArray
from qiskit.primitives.containers.estimator_pub import EstimatorPub
from qiskit.primitives.containers.observables_array import ObservablesArray
from qiskit.primitives.containers.sampler_pub import SamplerPub
from qiskit.qpy import QPY_VERSION
from qiskit.quantum_info import Pauli, PauliLindbladMap, PauliList, SparsePauliOp
from qiskit.result import Counts, Result
from qiskit.transpiler.preset_passmanagers import generate_preset_pass_manager
from qiskit.utils.optionals import HAS_AER
from samplomatic.transpiler import generate_boxing_pass_manager
from samplomatic.utils import find_unique_box_instructions

from qiskit_ibm_runtime.decoders.result_decoder import ResultDecoder
from qiskit_ibm_runtime.execution_span import (
    DoubleSliceSpan,
    ExecutionSpans,
    SliceSpan,
    TwirledSliceSpan,
    TwirledSliceSpanV2,
)
from qiskit_ibm_runtime.fake_provider import FakeNairobiV2
from qiskit_ibm_runtime.json import RuntimeDecoder, RuntimeEncoder
from qiskit_ibm_runtime.noise_learner_v3.params_converters import NOISE_LEARNER_V3_PARAMS_CONVERTERS
from qiskit_ibm_runtime.options_models import ExecutorOptions, NoiseLearnerV3Options
from qiskit_ibm_runtime.qiskit_runtime_service import QiskitRuntimeService
from qiskit_ibm_runtime.quantum_program import QuantumProgram
from qiskit_ibm_runtime.quantum_program.params_converters import QUANTUM_PROGRAM_PARAMS_CONVERTERS
from qiskit_ibm_runtime.results.estimator_pub import EstimatorPubResult
from qiskit_ibm_runtime.results.noise_learner import (
    LayerError,
    NoiseLearnerResult,
    PauliLindbladError,
)

from ..registries import Job

if TYPE_CHECKING:
    from qiskit.circuit import Gate
    from typing_extensions import Self

    from ..registries import BaseRegistry
from ..utils import bell

if HAS_AER:
    from qiskit_aer.noise import NoiseModel


def assert_observable_arrays_equal(obs1: ObservablesArray, obs2: ObservablesArray) -> None:
    """Assert that two ObservableArray objects are equal."""
    assert obs1.tolist() == obs2.tolist()


def assert_binding_arrays_equal(barr1: BindingsArray, barr2: BindingsArray) -> None:
    """Assert that two BindingArray objects are equal."""

    def _to_str_keyed(_in_dict: dict) -> dict[tuple, np.ndarray]:
        _out_dict: dict[tuple, np.ndarray] = {}
        for a_key_tuple, val in _in_dict.items():
            str_key = tuple(
                a_key.name if isinstance(a_key, Parameter) else a_key for a_key in a_key_tuple
            )
            _out_dict[str_key] = val
        return _out_dict

    assert barr1.shape == barr2.shape
    barr1_str_keyed = _to_str_keyed(barr1.data)
    barr2_str_keyed = _to_str_keyed(barr2.data)
    for key, val in barr1_str_keyed.items():
        assert key in barr2_str_keyed
        np.testing.assert_allclose(val, barr2_str_keyed[key])


def assert_data_bins_equal(dbin1: DataBin, dbin2: DataBin) -> None:
    """Compares two DataBins.

    Field types are compared up to their string representation.
    """
    assert tuple(dbin1) == tuple(dbin2)
    assert dbin1.shape == dbin2.shape
    for field_name in dbin1:
        field_1 = dbin1[field_name]
        field_2 = dbin2[field_name]
        if isinstance(field_1, np.ndarray):
            np.testing.assert_allclose(field_1, field_2)
        else:
            assert field_1 == field_2


def assert_estimator_pubs_equal(pub1: EstimatorPub, pub2: EstimatorPub) -> None:
    """Assert that two EstimatorPub objects are equal."""
    assert pub1.circuit == pub2.circuit
    assert_observable_arrays_equal(pub1.observables, pub2.observables)
    assert_binding_arrays_equal(pub1.parameter_values, pub2.parameter_values)
    assert pub1.precision == pub2.precision


def assert_sampler_pubs_equal(pub1: SamplerPub, pub2: SamplerPub) -> None:
    """Assert that two SamplerPub objects are equal."""
    assert pub1.circuit == pub2.circuit
    assert_binding_arrays_equal(pub1.parameter_values, pub2.parameter_values)
    assert pub1.shots == pub2.shots


def assert_pub_results_equal(pub_result1: PubResult, pub_result2: PubResult) -> None:
    """Assert that two PubResult objects are equal."""
    assert_data_bins_equal(pub_result1.data, pub_result2.data)
    assert pub_result1.metadata == pub_result2.metadata


def assert_primitive_results_equal(
    primitive_result1: PrimitiveResult, primitive_result2: PrimitiveResult
) -> None:
    """Assert that two PrimitiveResult objects are equal."""
    assert len(primitive_result1) == len(primitive_result2)
    for pub_result1, pub_result2 in zip(primitive_result1, primitive_result2):
        assert_pub_results_equal(pub_result1, pub_result2)

    assert primitive_result1.metadata == primitive_result2.metadata


def assert_pauli_lindblad_error_equal(
    error1: PauliLindbladError | None, error2: PauliLindbladError | None
) -> None:
    """Assert that two PauliLindbladError objects are equal."""
    if error1 or error2:
        assert error1.generators == error2.generators
        assert error1.rates.tolist() == error2.rates.tolist()


def assert_layer_errors_equal(layer_error1: LayerError, layer_error2: LayerError) -> None:
    """Assert that two LayerError objects are equal."""
    assert layer_error1.circuit == layer_error2.circuit
    assert layer_error1.qubits == layer_error2.qubits
    assert_pauli_lindblad_error_equal(layer_error1.error, layer_error2.error)


def assert_noise_learner_results_equal(
    result1: NoiseLearnerResult, result2: NoiseLearnerResult
) -> None:
    """Assert that two NoiseLearnerResult objects are equal."""
    assert len(result1) == len(result2)
    for layer_error1, layer_error2 in zip(result1, result2):
        assert_layer_errors_equal(layer_error1, layer_error2)

    assert result1.metadata == result2.metadata


def data_bins() -> list[DataBin]:
    """Return the data bins used to test DataBin serialization."""
    alpha = np.empty((10, 20), dtype=np.uint16)
    beta = np.empty((10, 20), dtype=int)

    return [DataBin(alpha=alpha, beta=beta, shape=(10, 20))]


def estimator_pubs() -> list[EstimatorPub]:
    """Return the pubs used to test EstimatorPub serialization."""
    params = (Parameter("a"), Parameter("b"))
    circuit = QuantumCircuit(2)
    circuit.rx(params[0], 0)
    circuit.ry(params[1], 1)

    return [
        EstimatorPub(
            circuit=circuit,
            observables=ObservablesArray([{"XX": 0.1}]),
            parameter_values=BindingsArray(data={params: np.ones((10, 2))}),
            precision=0.05,
        )
    ]


def sampler_pubs() -> list[SamplerPub]:
    """Return the pubs used to test SamplerPub serialization."""
    params = (Parameter("a"), Parameter("b"))
    circuit = QuantumCircuit(2)
    circuit.rx(params[0], 0)
    circuit.ry(params[1], 1)
    circuit.measure_all()

    return [
        SamplerPub(
            circuit=circuit,
            parameter_values=BindingsArray(data={params: np.ones((10, 2))}),
            shots=1000,
        )
    ]


def pub_results() -> list[PubResult]:
    """Return the pub results used to test PubResult serialization."""
    return [
        PubResult(DataBin(a=1.0, b=2)),
        PubResult(DataBin(a=1.0, b=2), {"x": 1}),
    ]


def estimator_pub_results() -> list[EstimatorPubResult]:
    """Return the pub results used to test EstimatorPubResult serialization."""
    return [
        EstimatorPubResult(DataBin(a=1.0, b=2)),
        EstimatorPubResult(DataBin(a=1.0, b=2), {"x": 1}),
    ]


def sampler_pub_results() -> list[SamplerPubResult]:
    """Return the pub results used to test SamplerPubResult serialization."""
    return [
        SamplerPubResult(DataBin(a=1.0, b=2)),
        SamplerPubResult(DataBin(a=1.0, b=2), {"x": 1}),
    ]


def primitive_results() -> list[PrimitiveResult]:
    """Return the primitive results used to test PrimitiveResult serialization."""
    alpha = np.empty((10, 20), dtype=np.uint16)
    beta = np.empty((10, 20), dtype=int)

    results = [
        PubResult(DataBin(alpha=alpha, beta=beta, shape=(10, 20))),
        PubResult(DataBin(alpha=alpha, beta=beta, shape=(10, 20))),
        PubResult(DataBin()),
    ]

    metadata = {
        "execution": {
            "execution_spans": ExecutionSpans(
                [
                    SliceSpan(
                        datetime(2022, 1, 1),
                        datetime(2023, 1, 1),
                        {1: ((100,), slice(4, 9)), 0: ((2, 5), slice(5, 7))},
                    ),
                    SliceSpan(
                        datetime(2024, 8, 20), datetime(2024, 8, 21), {0: ((14,), slice(2, 3))}
                    ),
                    DoubleSliceSpan(
                        datetime(2022, 1, 1),
                        datetime(2023, 1, 1),
                        {
                            1: ((100,), slice(4, 9), slice(1, 2)),
                            0: ((2, 5), slice(5, 7), slice(3, 4)),
                        },
                    ),
                    DoubleSliceSpan(
                        datetime(2024, 8, 20),
                        datetime(2024, 8, 21),
                        {0: ((14,), slice(2, 3), slice(1, 9))},
                    ),
                    TwirledSliceSpan(
                        datetime(2024, 9, 20),
                        datetime(2024, 3, 21),
                        {
                            0: ((14, 18, 21), True, slice(2, 3), slice(1, 9)),
                            2: ((18, 14, 19), False, slice(2, 3), slice(1, 9)),
                        },
                    ),
                    TwirledSliceSpanV2(
                        datetime(2024, 9, 20),
                        datetime(2024, 3, 21),
                        {
                            0: ((14, 18, 21), True, slice(2, 3), slice(1, 9), 200),
                            2: ((18, 14, 19), False, slice(2, 3), slice(1, 9), 200),
                        },
                    ),
                ]
            )
        }
    }

    return [PrimitiveResult(results, metadata)]


def noise_learner_results(unknown_err: bool = False) -> list[NoiseLearnerResult]:
    """Return the results used to test NoiseLearnerResult serialization."""
    circuit = QuantumCircuit(2)
    circuit.cx(0, 1)
    circuit.measure_all()
    error = None if unknown_err else PauliLindbladError(PauliList(["XX", "ZZ"]), [0.1, 0.2])
    layer_error = LayerError(circuit, [3, 5], error)

    return [NoiseLearnerResult([layer_error])]


@pytest.fixture
def spans_to_serialize() -> tuple[SliceSpan, DoubleSliceSpan, TwirledSliceSpan, TwirledSliceSpanV2]:
    """Return a slice span, a double slice span, and a twirled slice span of each version."""
    slice_span = SliceSpan(
        datetime(2022, 1, 1),
        datetime(2023, 1, 1),
        {1: ((100,), slice(4, 9)), 0: ((2, 5), slice(5, 7))},
    )

    double_span = DoubleSliceSpan(
        datetime(2024, 8, 20),
        datetime(2024, 8, 21),
        {0: ((14,), slice(2, 3), slice(1, 9))},
    )

    twirl1 = TwirledSliceSpan(
        datetime(2024, 9, 20),
        datetime(2024, 3, 21),
        {
            0: ((14, 18, 21), True, slice(2, 3), slice(1, 9)),
            2: ((18, 14, 19), False, slice(2, 3), slice(1, 9)),
        },
    )

    twirl2 = TwirledSliceSpanV2(
        datetime(2024, 9, 20),
        datetime(2024, 3, 21),
        {
            0: ((14, 18, 21), True, slice(2, 3), slice(1, 9), 200),
            2: ((18, 14, 19), False, slice(2, 3), slice(1, 9), 200),
        },
    )

    return slice_span, double_span, twirl1, twirl2


def get_complex_types() -> dict:
    """Return a dictionary with values of more complicated types."""
    return {
        "string": "foo",
        "float": 1.5,
        "complex": 2 + 3j,
        "serializable_class": SerializableClass("foo"),
    }


class SerializableClass:
    """Custom class with serialization methods."""

    def __init__(self, value: Any):
        self.value = value

    def to_json(self) -> str:
        """To JSON serializable."""
        return json.dumps({"value": self.value})

    @classmethod
    def from_json(cls, json_str: str) -> Self:
        """From JSON serializable."""
        return cls(**json.loads(json_str))

    def __eq__(self, other: Any) -> bool:
        if isinstance(other, str):
            return self.value == self.from_json(other).value
        return self.value == other.value


class SerializableClassDecoder(ResultDecoder):
    """Decoder used for decode SerializableClass in job result."""

    @classmethod
    def decode(cls, data):
        """Decode input data."""
        decoded = super().decode(data)
        if "serializable_class" in decoded:
            decoded["serializable_class"] = SerializableClass.from_json(
                decoded["serializable_class"]
            )
        return decoded


class TestDataSerialization:
    """Class for testing runtime data serialization."""

    def test_coder(self) -> None:
        """Test runtime encoder and decoder."""
        result = Result(
            backend_name="ibmqx2",
            backend_version="1.1",
            qobj_id="12345",
            job_id="67890",
            success=False,
            results=[],
        )

        base_types = {
            "string": "foo",
            "float": 1.5,
            "complex": 2 + 3j,
            "array": np.array([[1, 2, 3], [4, 5, 6]]),
            "result": result,
            "sclass": SerializableClass("foo"),
        }
        encoded = json.dumps(base_types, cls=RuntimeEncoder)
        decoded = json.loads(encoded, cls=RuntimeDecoder)
        decoded["sclass"] = SerializableClass.from_json(decoded["sclass"])

        decoded_result = decoded.pop("result")
        base_types.pop("result")

        decoded_array = decoded.pop("array")
        orig_array = base_types.pop("array")

        assert decoded == base_types
        assert isinstance(decoded_result, Result)
        assert (decoded_array == orig_array).all()

    @pytest.mark.parametrize(
        "object_",
        [
            bell(),
            efficient_su2(num_qubits=4, reps=1, entanglement="linear"),
            [bell(), efficient_su2(num_qubits=4, reps=1, entanglement="linear")],
        ],
    )
    def test_coder_qc(self, object_: QuantumCircuit | list[QuantumCircuit]) -> None:
        """Test runtime encoder and decoder for circuits."""
        encoded = json.dumps(object_, cls=RuntimeEncoder)
        assert isinstance(encoded, str)

        decoded = json.loads(encoded, cls=RuntimeDecoder)
        if not isinstance(object_, list):
            decoded = [decoded]
        assert all(isinstance(item, QuantumCircuit) for item in decoded)

    @pytest.mark.parametrize(
        "object_",
        [
            SparsePauliOp(Pauli("XYZX"), coeffs=[2]),
            SparsePauliOp(Pauli("XYZX"), coeffs=[1 + 2j]),
            Pauli("XYZ"),
        ],
    )
    def test_coder_operators(self, object_: SparsePauliOp | Pauli) -> None:
        """Test runtime encoder and decoder for operators."""
        encoded = json.dumps(object_, cls=RuntimeEncoder)
        assert isinstance(encoded, str)

        with warnings.catch_warnings():
            # in L146 of utils/json.py
            warnings.filterwarnings(
                "ignore",
                category=DeprecationWarning,
                module=r"qiskit_ibm_runtime\.utils\.json",
            )
            decoded = json.loads(encoded, cls=RuntimeDecoder)
            assert object_ == decoded

    @pytest.mark.skipif(not HAS_AER, reason="qiskit-aer is required to run this test")
    def test_coder_noise_model(self) -> None:
        """Test encoding and decoding a noise model."""
        noise_model = NoiseModel.from_backend(FakeNairobiV2())
        assert isinstance(noise_model, NoiseModel)
        encoded = json.dumps(noise_model, cls=RuntimeEncoder)
        assert isinstance(encoded, str)
        with warnings.catch_warnings():
            warnings.filterwarnings(
                "ignore",
                category=DeprecationWarning,
            )
            decoded = json.loads(encoded, cls=RuntimeDecoder)
        assert isinstance(decoded, NoiseModel)
        assert noise_model.noise_qubits == decoded.noise_qubits
        assert noise_model.noise_instructions == decoded.noise_instructions

    @pytest.mark.parametrize(
        "object_",
        [
            {"datetime": datetime.now()},
            {"datetime": datetime(2021, 8, 4)},
            {"datetime": datetime.fromtimestamp(1326244364)},
        ],
    )
    def test_encoder_datetime(self, object_: dict[str, datetime]) -> None:
        """Test encoding a datetime."""
        encoded = json.dumps(object_, cls=RuntimeEncoder)
        assert isinstance(encoded, str)

        decoded = json.loads(encoded, cls=RuntimeDecoder)
        assert decoded == object_

    @pytest.mark.parametrize(
        "object_",
        [
            {"ndarray": np.array([[1, 2, 3], [{"obj": 123}, 5, 6]], dtype=object)},
            {"ndarray": np.array([1, {"obj": 123}], dtype=object)},
            {"ndarray": np.array([[1, 2, 3], [{"obj": 123}, 5, 6]])},
            {"ndarray": np.array([[1, 2, 3], [4, 5, 6], [7, 8, 9]], dtype=int)},
        ],
    )
    def test_encoder_ndarray(self, object_: dict[str, np.ndarray]) -> None:
        """Test encoding and decoding a numpy ndarray."""
        encoded = json.dumps(object_, cls=RuntimeEncoder)
        assert isinstance(encoded, str)

        decoded = json.loads(encoded, cls=RuntimeDecoder)
        assert np.array_equal(decoded["ndarray"], object_["ndarray"])

    @pytest.mark.parametrize(
        "object_",
        [
            {"instruction": CXGate()},
            {"instruction": PhaseGate(theta=1)},
            {"instruction": U2Gate(phi=1, lam=1)},
            {"instruction": U2Gate(phi=Parameter("phi"), lam=Parameter("lambda"))},
        ],
    )
    def test_encoder_instruction(self, object_: dict[str, Gate]) -> None:
        """Test encoding and decoding instructions."""
        encoded = json.dumps(object_, cls=RuntimeEncoder)
        assert isinstance(encoded, str)

        decoded = json.loads(encoded, cls=RuntimeDecoder)
        assert decoded == object_

    def test_encoder_np_number(self) -> None:
        """Test encoding and decoding instructions."""
        encoded = json.dumps(np.int64(100), cls=RuntimeEncoder)
        assert isinstance(encoded, str)
        decoded = json.loads(encoded, cls=RuntimeDecoder)
        assert decoded == 100

    def test_encoder_callable(self) -> None:
        """Test encoding a callable."""
        with warnings.catch_warnings(record=True) as warn_cm:
            encoded = json.dumps({"fidelity": lambda x: x}, cls=RuntimeEncoder)
            decoded = json.loads(encoded, cls=RuntimeDecoder)
            assert decoded["fidelity"] is None
            assert len(warn_cm) == 1

    @pytest.mark.slow
    @pytest.mark.parametrize(
        "object_",
        [
            SparsePauliOp(Pauli("XYZX"), coeffs=[2]),
            Pauli("XYZX"),
        ],
    )
    def test_decoder_import(self, object_: SparsePauliOp | Pauli) -> None:
        """Test runtime decoder importing modules."""
        script = """
import sys
import json
from qiskit_ibm_runtime import RuntimeDecoder
if __name__ == '__main__':
    obj = json.loads(sys.argv[1], cls=RuntimeDecoder)
    print(obj.__class__.__name__)
"""
        with tempfile.TemporaryDirectory() as temp_dir:
            script_path = Path(temp_dir) / "decoder_script.py"
            script_path.write_text(script, encoding="utf-8")

            encoded = json.dumps(object_, cls=RuntimeEncoder)
            assert isinstance(encoded, str)

            cmd = [sys.executable, str(script_path), encoded]
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                check=True,
            )
            assert object_.__class__.__name__ in proc.stdout

    def test_result_decoder(self, registry: BaseRegistry) -> None:
        """Test result decoder."""
        registry.add_job(
            Job(
                "my_job",
                "common_backend",
                raw_results=json.dumps(get_complex_types(), cls=RuntimeEncoder),
            ),
            instance="a",
        )
        service = QiskitRuntimeService(token="my_token")

        job = service.job("my_job")
        result = job.result(decoder=SerializableClassDecoder)
        assert isinstance(result["serializable_class"], SerializableClass)

    def test_circuit_metadata(self) -> None:
        """Test serializing circuit metadata."""
        circ = QuantumCircuit(1)
        circ.metadata = {"test": np.arange(0, 10)}
        payload = {"circuits": [circ]}

        assert json.dumps(payload, cls=RuntimeEncoder)


class TestContainerSerialization:
    """Class for testing primitive containers serialization."""

    # Tests
    @pytest.mark.parametrize(
        "oarray",
        [
            ObservablesArray([["X", "Y", "Z"], ["0", "1", "+"]]),
            ObservablesArray(qi.pauli_basis(2)),
            ObservablesArray([qi.random_pauli_list(2, 3, phase=False) for _ in range(5)]),
            ObservablesArray(np.array([["X", "Y"], ["Z", "I"]], dtype=object)),
            ObservablesArray(
                [
                    [SparsePauliOp(qi.random_pauli_list(2, 3, phase=False)) for _ in range(3)]
                    for _ in range(5)
                ]
            ),
        ],
    )
    def test_obs_array(self, oarray: ObservablesArray) -> None:
        """Test encoding and decoding ObservablesArray."""
        payload = {"array": oarray}
        encoded = json.dumps(payload, cls=RuntimeEncoder)
        decoded = json.loads(encoded, cls=RuntimeDecoder)["array"]
        assert isinstance(decoded, ObservablesArray)
        assert_observable_arrays_equal(decoded, oarray)

    @pytest.mark.parametrize(
        "barray",
        [
            BindingsArray({"a": [1, 2, 3.4]}),
            BindingsArray({("a", "b", "c"): [4.0, 5.0, 6.0]}, shape=()),
            BindingsArray({Parameter("a"): np.random.uniform(size=(5,))}),
            BindingsArray({ParameterVector("a", 5): np.linspace(0, 1, 30).reshape((2, 3, 5))}),
            BindingsArray(data={Parameter("a"): [0.0], Parameter("b"): [1.0]}, shape=1),
            BindingsArray(
                data={
                    (Parameter("a"), Parameter("b")): np.random.random((4, 3, 2)),
                    Parameter("c"): np.random.random((4, 3)),
                }
            ),
            BindingsArray(
                data={
                    (Parameter("a"), Parameter("b")): np.random.random((2, 3, 2)),
                    Parameter("c"): np.random.random((2, 3)),
                },
            ),
            BindingsArray(data={Parameter("c"): [3.0, 3.1]}),
            BindingsArray(data={"param1": [1, 2, 3], "param2": [3, 4, 5]}),
        ],
    )
    def test_bindings_array(self, barray: BindingsArray | BitArray) -> None:
        """Test encoding and decoding BindingsArray."""
        payload = {"array": barray}
        encoded = json.dumps(payload, cls=RuntimeEncoder)
        decoded = json.loads(encoded, cls=RuntimeDecoder)["array"]
        assert isinstance(decoded, BindingsArray)
        assert_binding_arrays_equal(decoded, barray)

    @pytest.mark.parametrize(
        "barray",
        [
            BitArray(
                np.array([[[3, 5], [3, 5], [234, 100]], [[0, 1], [1, 0], [1, 0]]], dtype=np.uint8),
                num_bits=15,
            ),
            BitArray.from_bool_array([[1, 0, 0], [1, 1, 0]]),
            BitArray.from_counts(Counts({"0b101010": 2, "0b1": 3, "0x010203": 4})),
        ],
    )
    def test_bit_array(self, barray: BindingsArray | BitArray) -> None:
        """Test encoding and decoding BitArray."""
        payload = {"array": barray}
        encoded = json.dumps(payload, cls=RuntimeEncoder)
        decoded = json.loads(encoded, cls=RuntimeDecoder)["array"]
        assert isinstance(decoded, BitArray)
        assert barray == decoded

    def test_data_bin(self) -> None:
        """Test encoding and decoding DataBin."""
        for dbin in data_bins():
            payload = {"bin": dbin}
            encoded = json.dumps(payload, cls=RuntimeEncoder)
            decoded = json.loads(encoded, cls=RuntimeDecoder)["bin"]
            assert isinstance(decoded, DataBin)
            assert_data_bins_equal(dbin, decoded)

    def test_estimator_pub(self) -> None:
        """Test encoding and decoding EstimatorPub."""
        for pub in estimator_pubs():
            payload = {"pub": pub}
            encoded = json.dumps(payload, cls=RuntimeEncoder)
            decoded = json.loads(encoded, cls=RuntimeDecoder)["pub"]
            assert isinstance(decoded, (list, tuple))
            assert len(decoded) == 4
            decoded_pub = EstimatorPub.coerce(decoded)
            assert_estimator_pubs_equal(pub, decoded_pub)

    def test_sampler_pub(self) -> None:
        """Test encoding and decoding SamplerPub."""
        for pub in sampler_pubs():
            payload = {"pub": pub}
            encoded = json.dumps(payload, cls=RuntimeEncoder)
            decoded = json.loads(encoded, cls=RuntimeDecoder)["pub"]
            assert isinstance(decoded, (list, tuple))
            assert len(decoded) == 3
            decoded_pub = SamplerPub.coerce(decoded)
            assert_sampler_pubs_equal(pub, decoded_pub)

    def test_pub_result(self) -> None:
        """Test encoding and decoding PubResult."""
        for pub_result in pub_results():
            payload = {"pub_result": pub_result}
            encoded = json.dumps(payload, cls=RuntimeEncoder)
            decoded = json.loads(encoded, cls=RuntimeDecoder)["pub_result"]
            assert isinstance(decoded, PubResult)
            assert_pub_results_equal(pub_result, decoded)

    def test_estimator_pub_result(self) -> None:
        """Test encoding and decoding EstimatorPubResult."""
        for pub_result in estimator_pub_results():
            payload = {"estimator_pub_result": pub_result}
            encoded = json.dumps(payload, cls=RuntimeEncoder)
            decoded = json.loads(encoded, cls=RuntimeDecoder)["estimator_pub_result"]
            assert isinstance(decoded, EstimatorPubResult)
            assert_pub_results_equal(pub_result, decoded)

    def test_sampler_pub_result(self) -> None:
        """Test encoding and decoding SamplerPubResult."""
        for pub_result in sampler_pub_results():
            payload = {"sampler_pub_result": pub_result}
            encoded = json.dumps(payload, cls=RuntimeEncoder)
            decoded = json.loads(encoded, cls=RuntimeDecoder)["sampler_pub_result"]
            assert isinstance(decoded, SamplerPubResult)
            assert_pub_results_equal(pub_result, decoded)

    def test_primitive_result(self) -> None:
        """Test encoding and decoding PubResult."""
        for primitive_result in primitive_results():
            payload = {"primitive_result": primitive_result}
            encoded = json.dumps(payload, cls=RuntimeEncoder)
            decoded = json.loads(encoded, cls=RuntimeDecoder)["primitive_result"]
            assert isinstance(decoded, PrimitiveResult)
            assert_primitive_results_equal(primitive_result, decoded)

    @pytest.mark.parametrize("unknown_err", [True, False])
    def test_noise_learner_result(self, unknown_err: bool) -> None:
        """Test encoding and decoding NoiseLearnerResult."""
        for noise_learner_result in noise_learner_results(unknown_err):
            payload = {"noise_learner_result": noise_learner_result}
            encoded = json.dumps(payload, cls=RuntimeEncoder)
            decoded = json.loads(encoded, cls=RuntimeDecoder)["noise_learner_result"]
            assert isinstance(decoded, NoiseLearnerResult)
            assert_noise_learner_results_equal(noise_learner_result, decoded)

    @pytest.mark.parametrize(
        "noise_map",
        [
            PauliLindbladMap.from_sparse_list([("XX", (0, 1), 0.5)], num_qubits=5),
            PauliLindbladMap.from_list([("IIIXI", 0.1), ("XXIII", 0.3), ("IIYIY", 0.4)]),
        ],
    )
    def test_pauli_lindblad_map(self, noise_map: PauliLindbladMap) -> None:
        """Test enconding and decoding for PauliLindbladMap."""
        payload = {"map": noise_map}
        encoded = json.dumps(payload, cls=RuntimeEncoder)
        decoded = json.loads(encoded, cls=RuntimeDecoder)["map"]
        assert isinstance(decoded, PauliLindbladMap)
        assert noise_map == decoded

    def test_unknown_settings(self) -> None:
        """Test settings not on whitelisted path."""
        random_settings = {
            "__type__": "settings",
            "__module__": "subprocess",
            "__class__": "Popen",
            "__value__": {"args": ["echo", "hi"]},
        }
        encoded = json.dumps(random_settings)
        decoded = json.loads(encoded, cls=RuntimeDecoder)
        assert isinstance(decoded, dict)
        assert decoded == random_settings


class TestExecutionSpansSerialization:
    """Class for testing execution spans serialization, with a focus on backward compatibility.

    The deserialization may be done with an old version of qiskit-ibm-runtime, which does not
    support twirled slice spans with data slice version 2.
    """

    def test_new_runtime_encodes_and_decodes(
        self,
        spans_to_serialize: tuple[SliceSpan, DoubleSliceSpan, TwirledSliceSpan, TwirledSliceSpanV2],
    ) -> None:
        """Test both encoding and decoding supporting `TwirledSliceSpanV2`.

        Test the case where both encoding and decoding are done with a
        qiskit-ibm-runtime version that supports `TwirledSliceSpanV2`.
        """
        slice_span, double_span, twirl1, twirl2 = spans_to_serialize

        spans = ExecutionSpans([slice_span, twirl1, twirl2, double_span])
        encoded = json.dumps(spans, cls=RuntimeEncoder)
        assert "ExecutionSpans" in encoded
        decoded = json.loads(encoded, cls=RuntimeDecoder)
        assert spans == decoded

    def test_new_runtime_encodes_but_old_runtime_decodes(
        self,
        spans_to_serialize: tuple[SliceSpan, DoubleSliceSpan, TwirledSliceSpan, TwirledSliceSpanV2],
    ) -> None:
        """Test encoding supporting `TwirledSliceSpanV2`.

        Test the case where deserialization is done with an old qiskit-ibm-runtime version that
        does not support `TwirledSliceSpanV2`.
        """
        slice_span, double_span, twirl1, twirl2 = spans_to_serialize

        spans = ExecutionSpans([slice_span, twirl1, twirl2, double_span])
        encoded = json.dumps(spans, cls=RuntimeEncoder)
        assert "ExecutionSpans" in encoded

        # to mimic an old qiskit-ibm-runtime version, change types to something unknown
        encoded = encoded.replace("ExecutionSpans", "yoohoo")
        encoded = encoded.replace("TwirledSliceSpanV2", "unknown-type")
        decoded = json.loads(encoded, cls=RuntimeDecoder)

        assert decoded["__type__"] == "yoohoo"
        decoded_spans = decoded["__value__"]["spans"]
        assert isinstance(decoded_spans, list)
        assert decoded_spans[0] == slice_span
        assert decoded_spans[1] == twirl1
        assert decoded_spans[3] == double_span
        assert decoded_spans[2]["__value__"]["start"] == twirl2.start

    def test_old_runtime_encodes_but_new_runtime_decodes(
        self,
        spans_to_serialize: tuple[SliceSpan, DoubleSliceSpan, TwirledSliceSpan, TwirledSliceSpanV2],
    ) -> None:
        """Test and decoding supporting `TwirledSliceSpanV2.

        Test the case where deserialization is done with a new qiskit-ibm-runtime version that
        supports `TwirledSliceSpanV2`.
        """
        slice_span, double_span, twirl1, _ = spans_to_serialize

        spans = ExecutionSpans([slice_span, twirl1, double_span])
        encoded = json.dumps(spans, cls=RuntimeEncoder)
        encoded = encoded.replace("ExecutionSpans", "ExecutionSpanCollection")
        decoded = json.loads(encoded, cls=RuntimeDecoder)
        decoded = json.loads(encoded, cls=RuntimeDecoder)
        assert spans == decoded


class TestRuntimeDecoder:
    """Tests for RuntimeDecoder class."""

    @pytest.mark.parametrize("schema_version", [*list(QUANTUM_PROGRAM_PARAMS_CONVERTERS)])
    def test_decoding_executor_params(self, schema_version: str) -> None:
        """Test that inputs (or 'params') of executor jobs can be decoded correctly.

        The goal of this test is to check that when these 'params' are in the correct format,
        i.e. the format in which they are returned when calling `job.inputs`,
        the `RuntimeDecoder.encode` function returns `QuantumProgram` objects.
        """
        program = QuantumProgram(shots=100)
        program.append_circuit_item(QuantumCircuit(3))

        # This is the format expected by `RuntimeDecoder.encode` when deserializing inputs of
        # an executor job
        params = {
            "program": {"id": "executor"},
            "params": QUANTUM_PROGRAM_PARAMS_CONVERTERS[schema_version]
            .encoder(program, ExecutorOptions())
            .model_dump(),
        }
        encoded = json.dumps(params, cls=RuntimeEncoder)
        decoded = json.loads(encoded, cls=RuntimeDecoder)

        assert isinstance(decoded["params"]["quantum_program"], QuantumProgram)
        assert decoded["params"]["options"] == ExecutorOptions()

    @pytest.mark.parametrize("schema_version", [*list(QUANTUM_PROGRAM_PARAMS_CONVERTERS)])
    def test_decoding_incorrect_executor_params_warns(self, schema_version: str) -> None:
        """Test that inputs (or 'params') of executor jobs can be decoded correctly.

        The goal of this test is to check that when these 'params' are in an incorrect format,
        the `RuntimeDecoder.encode` function raises a warning instead of an error.
        """
        program = QuantumProgram(shots=100)
        program.append_circuit_item(QuantumCircuit(3))

        # This is the format expected by `RuntimeDecoder.encode` when deserializing inputs of
        # an executor job, but with program and options in an incorrect format.
        params = {
            "program": {"id": "executor"},
            "params": {"quantum_program": "foo", "options": "bar"},
        }
        encoded = json.dumps(params, cls=RuntimeEncoder)

        with pytest.warns(Warning, match="Unable to convert"):
            decoded = json.loads(encoded, cls=RuntimeDecoder)

        assert decoded["params"]["quantum_program"] == "foo"
        assert decoded["params"]["options"] == "bar"

    @pytest.mark.parametrize("schema_version", [*list(NOISE_LEARNER_V3_PARAMS_CONVERTERS)])
    def test_decoding_noise_learner_v3_params(self, schema_version: str) -> None:
        """Test that inputs (or 'params') of NLV3 jobs can be decoded correctly.

        The goal of this test is to check that when these 'params' are in the correct format,
        i.e. the format in which they are returned when calling `job.inputs`,
        the `RuntimeDecoder.encode` function returns a list of `CircuitInstruction` objects.
        """
        boxing_pm = generate_preset_pass_manager(backend=FakeNairobiV2(), optimization_level=0)
        boxing_pm.post_scheduling = generate_boxing_pass_manager(
            enable_gates=True,
            enable_measures=True,
            inject_noise_site="after",
        )

        circuit = QuantumCircuit(3, name="GHZ with params")
        circuit.h(0)
        circuit.cx(0, 1)
        circuit.cx(1, 2)
        circuit.rz(Parameter("theta"), 0)
        circuit.rz(Parameter("phi"), 1)
        circuit.rz(Parameter("lam"), 2)
        circuit.measure_all()

        boxed_circuit = boxing_pm.run(circuit)
        instructions = find_unique_box_instructions(boxed_circuit)

        options = NoiseLearnerV3Options()
        options.layer_pair_depths = [0, 2, 4]

        # This is the format expected by `RuntimeDecoder.encode` when deserializing inputs of
        # an NLV3 job
        params = {
            "program": {"id": "noise-learner"},
            "params": NOISE_LEARNER_V3_PARAMS_CONVERTERS[schema_version]
            .encoder(instructions, options)
            .model_dump(),
        }
        encoded = json.dumps(params, cls=RuntimeEncoder)
        decoded = json.loads(encoded, cls=RuntimeDecoder)

        assert decoded["params"]["instructions"] == instructions
        assert decoded["params"]["options"] == options

    @pytest.mark.parametrize("schema_version", [*list(NOISE_LEARNER_V3_PARAMS_CONVERTERS)])
    def test_decoding_incorrect_noise_learner_v3_params_warns(self, schema_version: str) -> None:
        """Test that inputs (or 'params') of NLV3 jobs can be decoded correctly.

        The goal of this test is to check that when these 'params' are in an incorrect format,
        the `RuntimeDecoder.encode` function raises a warning instead of an error.
        """
        # This is the format expected by `RuntimeDecoder.encode` when deserializing inputs of
        # an executor job, but with program and options in an incorrect format.
        params = {
            "program": {"id": "executor"},
            "params": {"instructions": "foo", "options": "bar"},
        }
        encoded = json.dumps(params, cls=RuntimeEncoder)

        with pytest.warns(Warning, match="Unable to convert"):
            decoded = json.loads(encoded, cls=RuntimeDecoder)

        assert decoded["params"]["instructions"] == "foo"
        assert decoded["params"]["options"] == "bar"


class TestQpyQiskitVersionValidation:
    """Tests for QPY version warnings during deserialization."""

    def test_newer_qpy_format_version_warns_before_load_fails(self) -> None:
        """A newer QPY format version emits a clear warning before load fails."""
        circuit = QuantumCircuit(1)
        encoded = json.dumps(circuit, cls=RuntimeEncoder)
        payload = json.loads(encoded)
        qpy_bytes = bytearray(zlib.decompress(base64.standard_b64decode(payload["__value__"])))
        qpy_bytes[6] = QPY_VERSION + 1
        payload["__value__"] = base64.standard_b64encode(zlib.compress(bytes(qpy_bytes))).decode(
            "utf-8"
        )

        with warnings.catch_warnings(record=True) as caught_warnings:
            warnings.simplefilter("always")
            with pytest.raises(QiskitError):
                json.loads(json.dumps(payload), cls=RuntimeDecoder)

        clear_warnings = [
            warning
            for warning in caught_warnings
            if "pip install -U qiskit" in str(warning.message)
            and "newer Qiskit release" in str(warning.message)
        ]
        assert len(clear_warnings) == 1

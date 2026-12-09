# IBM Quantum Compute (formerly Qiskit Runtime) client

[![License](https://img.shields.io/github/license/Qiskit/qiskit-ibm-runtime.svg?style=popout-square)](https://opensource.org/licenses/Apache-2.0)
[![CI](https://github.com/Qiskit/qiskit-ibm-runtime/actions/workflows/ci.yml/badge.svg)](https://github.com/Qiskit/qiskit-ibm-runtime/actions/workflows/ci.yml)
[![](https://img.shields.io/github/release/Qiskit/qiskit-ibm-runtime.svg?style=popout-square)](https://github.com/Qiskit/qiskit-ibm-runtime/releases)
[![](https://img.shields.io/pypi/dm/qiskit-ibm-runtime.svg?style=popout-square)](https://pypi.org/project/qiskit-ibm-runtime/)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Coverage Status](https://coveralls.io/repos/github/Qiskit/qiskit-ibm-runtime/badge.svg?branch=main)](https://coveralls.io/github/Qiskit/qiskit-ibm-runtime?branch=main)


**IBM Quantum Compute Service** (formerly Qiskit Runtime Service) is a cloud-based service for running
quantum computations on IBM Quantum hardware. It offers:

- Optimized implementations of the Qiskit primitives (`Sampler` and `Estimator`), plus the lower-level `Executor`.
- Built-in error suppression and mitigation, such as dynamical decoupling, readout error mitigation, and
  probabilistic error cancellation (PEC).
- Execution modes (job, session, and batch) for running single queries, iterative workloads, or
  parallel batches efficiently.
- Hardware features such as fractional gates and dynamic circuits.

`qiskit-ibm-runtime` is the Python client for accessing IBM Quantum Compute Service on IBM Quantum Platform.

## Installation

```sh
pip install qiskit-ibm-runtime
```

Optional features are available through the `performance`, `visualization`, and `noise-learning` extras:

```sh
pip install "qiskit-ibm-runtime[performance,visualization,noise-learning]"
```

## Account setup

You need an IBM Quantum Platform **API key** (passed as the `token` parameter) and the Cloud Resource
Name (CRN) of an **instance** you have access to. See [Initialize your IBM Quantum Compute Service account](https://quantum.cloud.ibm.com/docs/ibm-quantum-compute/initialize-account)
and [Create and manage instances](https://quantum.cloud.ibm.com/docs/ibm-quantum-platform/instances).

You can save your credentials to disk so you won't have to enter them each time. They are stored in the `$HOME/.qiskit/qiskit-ibm.json` file, where `$HOME` is your home directory:

> [!WARNING]
> Account credentials are saved in plain text, so only do so if you are using a trusted device.

```python
from qiskit_ibm_runtime import QiskitRuntimeService

# Run once to save your credentials.
QiskitRuntimeService.save_account(channel="ibm_quantum_platform", token="MY_IBM_CLOUD_API_KEY", instance="MY_IBM_CLOUD_CRN")

# In any later program: loads the saved credentials.
service = QiskitRuntimeService()
```

Alternatively, without saving anything to disk, you can set the `QISKIT_IBM_TOKEN`, `QISKIT_IBM_INSTANCE`,
and `QISKIT_IBM_CHANNEL` environment variables, or pass `channel`, `token`, and `instance` directly to
`QiskitRuntimeService(...)`.

## Primitives

**Qiskit primitives** are core building blocks for running quantum circuits and getting useful results
without handling raw hardware details or low-level post-processing. This package implements Version 2 of
the `Sampler` and `Estimator` [primitive interfaces](https://quantum.cloud.ibm.com/docs/api/qiskit/primitives)
defined in Qiskit (V1 is not supported):

- `Sampler` samples measurement outcomes from quantum circuit execution.
- `Estimator` computes expectation values of observables with respect to states prepared by quantum circuits.

IBM Quantum Compute Service also offers `Executor`, a lower-level primitive that gives you more explicit control.
Client-side implementations of `Sampler` and `Estimator` were introduced in release `0.50.0`: they perform
pre- and post-processing locally and delegate execution to `Executor`, providing greater transparency, faster
debugging feedback, and finer control.

> [!IMPORTANT]
> As of release `0.52.0`, the client-side primitives are the default: the top-level imports of `Sampler` and `Estimator` point to them:
>
> ```python
> # These point to client-side primitives
> from qiskit_ibm_runtime import Sampler
> from qiskit_ibm_runtime import Estimator
> ```
>
> To use the deprecated legacy primitives, import them from the `qiskit_ibm_runtime.server_side` module.
> To migrate existing code, see the [migration guide](https://quantum.cloud.ibm.com/docs/guides/migrate-to-client-side-primitives)
> or use the `migrate-qiskit-ibm-runtime` AI agent skill from [Qiskit/skills](https://github.com/Qiskit/skills).

### Sampler

`Sampler` takes a list of circuits (with measurements) and returns the sampled output, typically as bit
arrays separated by classical register name.

```python
from qiskit import QuantumCircuit
from qiskit.transpiler.preset_passmanagers import generate_preset_pass_manager
from qiskit_ibm_runtime import QiskitRuntimeService, Sampler

service = QiskitRuntimeService()

bell = QuantumCircuit(2)
bell.h(0)
bell.cx(0, 1)
bell.measure_all()

backend = service.least_busy(operational=True, simulator=False)
pm = generate_preset_pass_manager(backend=backend, optimization_level=1)
isa_circuit = pm.run(bell)

sampler = Sampler(mode=backend)
sampler.options.default_shots = 1024  # Options support IDE auto-complete.
job = sampler.run([isa_circuit])
print(f"Job ID is {job.job_id()}")
pub_result = job.result()[0]
print(f"Counts for the meas output register: {pub_result.data.meas.get_counts()}")
```

### Estimator

`Estimator` takes circuits and observables as input and evaluates expectation values and their standard errors.

```python
import numpy as np
from qiskit import QuantumCircuit
from qiskit.circuit import Parameter
from qiskit.quantum_info import SparsePauliOp
from qiskit.transpiler.preset_passmanagers import generate_preset_pass_manager
from qiskit_ibm_runtime import QiskitRuntimeService, Estimator

service = QiskitRuntimeService()
backend = service.least_busy(operational=True, simulator=False)

circuit = QuantumCircuit(3)
circuit.h(0)
circuit.p(Parameter("θ"), 0)
circuit.cx(0, 1)
circuit.cx(0, 2)
observable = SparsePauliOp.from_list([("XXY", 1), ("XYX", 1), ("YXX", 1), ("YYY", -1)])
thetas = np.linspace(0, 2 * np.pi, 50).reshape(-1, 1)

pm = generate_preset_pass_manager(backend=backend, optimization_level=1)
isa_circuit = pm.run(circuit)
isa_observable = observable.apply_layout(isa_circuit.layout)

estimator = Estimator(mode=backend)
estimator.options.resilience_level = 1  # Options support IDE auto-complete.
job = estimator.run([(isa_circuit, isa_observable, thetas)])
print(f"Expectation values: {job.result()[0].data.evs}")
```

This runs all 50 parameter values in a single job, which is faster than submitting them separately.

## Workload scheduling

IBM Quantum Compute Service supports three execution modes: job, session, and batch. For example, to run
primitives in a batch:

```python
from qiskit_ibm_runtime import Batch, Estimator, Sampler

# `backend` as obtained in the examples above
with Batch(backend=backend) as batch:
    sampler = Sampler(mode=batch)
    sampler.run(...)
    estimator = Estimator(mode=batch)
    estimator.run(...)
```

See [Introduction to execution modes](https://quantum.cloud.ibm.com/docs/ibm-quantum-compute/execution-modes)
for more information.

## Backends

A **backend** is a quantum device or simulator capable of running quantum circuits. Backend attributes and
methods provide information such as qubit counts, error rates, and status.

```python
from qiskit_ibm_runtime import QiskitRuntimeService
service = QiskitRuntimeService()

# Display all backends you have access to.
print(service.backends())

# Get a specific backend.
backend = service.backend("ibm_phoenix")

# Print backend coupling map.
print(backend.coupling_map)
```

## Documentation

- [Introduction to primitives](https://quantum.cloud.ibm.com/docs/ibm-quantum-compute/qiskit-runtime-primitives)
- [Run on quantum hardware with IBM Quantum Compute Service](https://quantum.cloud.ibm.com/docs/ibm-quantum-compute)
- [API reference](https://quantum.cloud.ibm.com/docs/api/qiskit-ibm-runtime)
- [Tutorials](https://quantum.cloud.ibm.com/docs/tutorials)

## Usage data collection

By default, this package collects usage data and sends it to IBM Quantum as part of API requests. The data
includes installed Qiskit package versions (e.g. `qiskit`, `qiskit-aer`) and which Qiskit modules initiated
the request. This information helps IBM improve the SDK.

To opt out, set the `USAGE_DATA_OPT_OUT` environment variable to `True` before running your program:

```bash
export USAGE_DATA_OPT_OUT=True
```

## Contributing

See the [contribution guidelines](https://github.com/Qiskit/qiskit-ibm-runtime/blob/main/CONTRIBUTING.md).
This project adheres to Qiskit's [code of conduct](https://github.com/Qiskit/qiskit-ibm-runtime/blob/main/CODE_OF_CONDUCT.md).
Use [GitHub issues](https://github.com/Qiskit/qiskit-ibm-runtime/issues) for bugs and feature requests,
and the [Qiskit Slack](https://qiskit.slack.com) for discussion.

## Authors and citation

`qiskit-ibm-runtime` is the work of [many people](https://github.com/Qiskit/qiskit-ibm-runtime/graphs/contributors)
who contribute to the project at different levels. If you use Qiskit, please cite it using its
[BibTeX file](https://github.com/Qiskit/qiskit/blob/main/CITATION.bib).

## License

[Apache License 2.0](https://github.com/Qiskit/qiskit-ibm-runtime/blob/main/LICENSE.txt).

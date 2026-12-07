# IBM Quantum Compute (formerly Qiskit Runtime) client

[![License](https://img.shields.io/github/license/Qiskit/qiskit-ibm-runtime.svg?style=popout-square)](https://opensource.org/licenses/Apache-2.0)
[![CI](https://github.com/Qiskit/qiskit-ibm-runtime/actions/workflows/ci.yml/badge.svg)](https://github.com/Qiskit/qiskit-ibm-runtime/actions/workflows/ci.yml)
[![](https://img.shields.io/github/release/Qiskit/qiskit-ibm-runtime.svg?style=popout-square)](https://github.com/Qiskit/qiskit-ibm-runtime/releases)
[![](https://img.shields.io/pypi/dm/qiskit-ibm-runtime.svg?style=popout-square)](https://pypi.org/project/qiskit-ibm-runtime/)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Coverage Status](https://coveralls.io/repos/github/Qiskit/qiskit-ibm-runtime/badge.svg?branch=main)](https://coveralls.io/github/Qiskit/qiskit-ibm-runtime?branch=main)


**Qiskit** is an open-source SDK for working with quantum computers at the level of extended quantum circuits, operators, and primitives.

**IBM Quantum Compute** (formerly Qiskit Runtime) is a new environment offered by IBM Quantum that streamlines quantum computations and provides optimal
implementations of the Qiskit primitives `sampler` and `estimator` for IBM Quantum hardware. It is designed to use additional classical compute resources to execute quantum circuits with more efficiency on quantum processors, by including computations such as error suppression and error mitigation. Examples of error suppression include dynamical decoupling, noise-aware compilation, error mitigation including readout mitigation, zero-noise extrapolation (ZNE), and probabilistic error cancellation (PEC).

This module provides the interface to access the IBM Quantum Compute service on IBM Quantum Platform.

## Installation

You can install this package using pip:

```sh
pip install qiskit-ibm-runtime
```

Optional dependencies that provide additional features can be install by specifying the package
extras `performance` and `visualization` when installing:

```sh
pip install qiskit-ibm-runtime[performance,visualization]
```

## Code migration

Consider using the `migrate-qiskit-ibm-runtime` AI agent skill from [Qiskit/skills](https://github.com/Qiskit/skills) to migrate old `qiskit-ibm-runtime` code to the latest version.

## Account setup

### IBM Quantum Compute service on IBM Quantum Platform

You will need your IBM Quantum Platform **API token** to authenticate with the IBM Quantum Compute service. Refer to [Initialize your IBM Quantum Compute Service account](https://quantum.cloud.ibm.com/docs/ibm-quantum-compute/initialize-account) for more information about setting up an account and getting access credentials.

In addition to the API token, you'll need to know about the **instances** to which you are assigned. Instances define what services and resources, such as QPUs, you can acess and are identified by their Cloud Resource Name (CRN). Refer to [Create and manage instances](https://quantum.cloud.ibm.com/docs/ibm-quantum-platform/instances) for more information.

### Save your account on disk

Once you have the account credentials, you can save them on disk, so you won't have to input
them each time. The credentials are saved in the `$HOME/.qiskit/qiskit-ibm.json` file, where `$HOME` is your home directory.

> [!WARNING]
> Account credentials are saved in plain text, so only do so if you are using a trusted device.

 ```python
from qiskit_ibm_runtime import QiskitRuntimeService

QiskitRuntimeService.save_account(channel="ibm_quantum_platform", token="MY_IBM_CLOUD_API_KEY", instance="MY_IBM_CLOUD_CRN")
```

Once the account is saved on disk, you can instantiate the service without any arguments:

```python
from qiskit_ibm_runtime import QiskitRuntimeService
service = QiskitRuntimeService()
```

### Loading account from environment variables

Alternatively, the service can discover credentials from environment variables:
```bash
export QISKIT_IBM_TOKEN="MY_IBM_CLOUD_API_KEY"
export QISKIT_IBM_INSTANCE="MY_IBM_CLOUD_CRN"
export QISKIT_IBM_CHANNEL="ibm_quantum_platform"
```

Then instantiate the service without any arguments:
```python
from qiskit_ibm_runtime import QiskitRuntimeService
service = QiskitRuntimeService()
```

### Enabling account for current Python session

As another alternative, you can also enable an account just for the current session by instantiating the
service with your credentials.

```python
from qiskit_ibm_runtime import QiskitRuntimeService

# For an IBM Cloud account.
ibm_cloud_service = QiskitRuntimeService(channel="ibm_quantum_platform", token="MY_IBM_CLOUD_API_KEY", instance="MY_IBM_CLOUD_CRN")
```

## Primitives

**Qiskit primitives** are core building blocks that simplify running quantum circuits and getting useful results without manually handling raw hardware details or low-level post-processing

Primitives accept vectorized inputs, where single circuits can be grouped with array-valued specifications. That is, one circuit can be executed for arrays of n parameter sets, n observables, or both (in the case of the estimator). Each group is called a Primitive Unified Bloc (PUB), and can be represented as a tuple.

Two [primitive interfaces](https://quantum.cloud.ibm.com/docs/api/qiskit/primitives) are defined in Qiskit:

- `Estimator` computes expectation values of observables with respect to states prepared by quantum circuits.
- `Sampler` samples the output register from quantum circuit execution.

IBM Quantum Compute service offers these primitives with additional features, such as built-in error suppression and mitigation.

In addition to those two defined in Qiskit, IBM Quantum Compute service offers a third primitive - `Executor`, which is a lower-level interface that gives you more explicit control.

There are several different options you can specify when calling the primitives. See [Primitive options](https://quantum.cloud.ibm.com/docs/api/qiskit-ibm-runtime/options) for more information.

### Primitive versions

This package provides implementations of the Version 2 of the `Sampler` and `Estimator` primitives.
Refer to [Introduction to primitives] for information about primitives definitions and versions.

Starting with release `0.50.0`, the package provides _client-side_ `Sampler` and `Estimator`
primitives that supersede their _legacy_ counterparts. These new implementations perform pre- and post-processing on the client
side and delegate execution to `Executor`. Running on the client side provides greater transparency,
faster debugging feedback, and finer control. Refer to the [migration guide](https://quantum.cloud.ibm.com/docs/guides/migrate-to-client-side-primitives) or use the `migrate-qiskit-ibm-runtime` AI agent skill to migrate your code.

> [!IMPORTANT]
> As of release `0.52.0`, the top-level imports of Sampler and Estimator now point to the client-side primitives:
>
> ```python
> # These points to client-side primitives
> from qiskit_ibm_runtime import Sampler
> from qiskit_ibm_runtime import Estimator
> ```
>
> To use the deprecated legacy primitives, import them from `qiskit_ibm_runtime.server_side` module.

### Sampler

This primitive takes a list of user circuits (with measurements) as input and returns the sampling output. The type of the output is defined by the program (typically bit-arrays), and the output data is separated by the classical register names.

To invoke the `Sampler` primitive

```python
from qiskit import QuantumCircuit
from qiskit.transpiler.preset_passmanagers import generate_preset_pass_manager
from qiskit_ibm_runtime import QiskitRuntimeService
from qiskit_ibm_runtime.executor_sampler import Sampler

service = QiskitRuntimeService()

bell = QuantumCircuit(2)
bell.h(0)
bell.cx(0, 1)
bell.measure_all()

backend = service.least_busy(operational=True, simulator=False)
pm = generate_preset_pass_manager(backend=backend, optimization_level=1)
isa_circuit = pm.run(bell)

sampler = Sampler(mode=backend)
sampler.options.default_shots = 1024  # Options can be set using auto-complete.
job = sampler.run([isa_circuit])
print(f"Job ID is {job.job_id()}")
pub_result = job.result()[0]
print(f"Counts for the meas output register: {pub_result.data.meas.get_counts()}")
```

### Estimator

This primitive takes circuits and observables as input, to evaluate expectation values and standard error for a given parameter input. This Estimator allows users to efficiently calculate and interpret expectation values of quantum operators required for many algorithms.

To invoke the `Estimator` primitive:

```python
from qiskit_ibm_runtime import QiskitRuntimeService
from qiskit_ibm_runtime.executor_estimator import Estimator

from qiskit import QuantumCircuit
from qiskit.transpiler.preset_passmanagers import generate_preset_pass_manager
from qiskit.circuit import Parameter
from qiskit.quantum_info import SparsePauliOp
import numpy as np

service = QiskitRuntimeService()

theta = Parameter('θ')
circuit = QuantumCircuit(3)
circuit.h(0) # generate superposition
circuit.p(theta, 0) # add quantum phase
circuit.cx(0, 1) # condition 1st qubit on 0th qubit
circuit.cx(0, 2) # condition 2nd qubit on 0th qubit

M1 = SparsePauliOp.from_list([("XXY", 1), ("XYX", 1), ("YXX", 1), ("YYY", -1)])

# batch of theta parameters to be executed
points = 50
theta1 = []
for x in range(points):
    theta = [x*2.0*np.pi/50]
    theta1.append(theta)

backend = service.least_busy(operational=True, simulator=False)
pm = generate_preset_pass_manager(backend=backend, optimization_level=1)
isa_circuit = pm.run(circuit)
isa_observables = M1.apply_layout(isa_circuit.layout)

estimator = Estimator(backend)
estimator.options.resilience_level = 1  # Options can be set using auto-complete.
job = estimator.run([(isa_circuit, isa_observables, theta1)])
print(f"Job ID is {job.job_id()}")
pub_result = job.result()[0]
print(f"Expectation values: {pub_result.data.evs}")
```

This code batches together 50 parameters to be executed in a single job. If a user wanted to find the `theta` that optimized the observable, they could plot and observe it occurs at `theta=np.pi/2`. For speed we recommend batching results together (note that depending on your access, there may be limits on the number of circuits, objects, and parameters that you can send).


## Workload scheduling

Different types of quantum workloads require different scheduling strategies to run efficiently within a set budget. This client SDK supports the three different execution modes IBM Quantum Compute Service offer - job, session, and batch. Refer to [Introduction to Quantum Compute execution modes](https://quantum.cloud.ibm.com/docs/ibm-quantum-compute/execution-modes) for more information.



## Access your IBM Quantum backends

A **backend** is a quantum device or simulator capable of running quantum circuits.

You can query for the backends you have access to. Attributes and methods of the returned instances
provide information, such as qubit counts, error rates, and statuses, of the backends.

```python
from qiskit_ibm_runtime import QiskitRuntimeService
service = QiskitRuntimeService()

# Display all backends you have access.
print(service.backends())

# Get a specific backend.
backend = service.backend('ibm_brisbane')

# Print backend coupling map.
print(backend.coupling_map)
```

## Next Steps

Now you're set up and ready to check out some of the [tutorials].

## Usage data collection

By default, this package collects usage data and sends it to IBM Quantum as part of API request. The data includes installed Qiskit package versions (e.g. `qiskit`, `qiskit-aer`) and which Qiskit modules initiated the request. This information helps IBM improve the SDK.

To opt out, set the `USAGE_DATA_OPT_OUT` environment variable to `True` before running your program:

```bash
export USAGE_DATA_OPT_OUT=True
```

## Contribution guidelines

If you'd like to contribute to `qiskit-ibm-runtime`, please take a look at our
[contribution guidelines]. This project adheres to Qiskit's [code of conduct].
By participating, you are expected to uphold this code.

We use [GitHub issues] for tracking requests and bugs. Please use our [slack]
for discussion and simple questions. To join our Slack community use the
invite link at [ibm.com/quantum/qiskit]. For questions that are more suited for a forum we
use the `Qiskit` tag in [Stack Exchange].

## Authors and Citation

Qiskit Runtime IBM Client is the work of [many people](https://github.com/Qiskit/qiskit-ibm-runtime/graphs/contributors) who contribute to the project at different levels.
If you use Qiskit, please cite as per the included [BibTeX file](https://github.com/Qiskit/qiskit/blob/main/CITATION.bib).

## License

[Apache License 2.0].


[New IBM Quantum Platform login page]:  https://quantum.cloud.ibm.com/
[IBM Cloud account page]: https://cloud.ibm.com/iam/apikeys
[contribution guidelines]: https://github.com/Qiskit/qiskit-ibm-runtime/blob/main/CONTRIBUTING.md
[code of conduct]: https://github.com/Qiskit/qiskit-ibm-runtime/blob/main/CODE_OF_CONDUCT.md
[GitHub issues]: https://github.com/Qiskit/qiskit-ibm-runtime/issues
[slack]: https://qiskit.slack.com
[ibm.com/quantum/qiskit]: https://www.ibm.com/quantum/qiskit
[Stack Exchange]: https://quantumcomputing.stackexchange.com/questions/tagged/qiskit
[many people]: https://github.com/Qiskit/qiskit-ibm-runtime/graphs/contributors
[BibTeX file]: https://github.com/Qiskit/qiskit/blob/master/Qiskit.bib
[Apache License 2.0]: https://github.com/Qiskit/qiskit-ibm-runtime/blob/main/LICENSE.txt
[tutorials]: https://learning.quantum.ibm.com/catalog/tutorials
[Introduction to primitives]: (https://quantum.cloud.ibm.com/docs/ibm-quantum-compute/qiskit-runtime-primitives)

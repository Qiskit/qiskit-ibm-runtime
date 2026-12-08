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

"""
============================================================================
Client-side Noise Learner (:mod:`qiskit_ibm_runtime.executor_noise_learner`)
============================================================================

.. currentmodule:: qiskit_ibm_runtime.executor_noise_learner

The tools to characterize the noise processes affecting the instructions in noisy
quantum circuits.

.. note::

    This module provides an experimental, client-side implementation of ``NoiseLearnerV3``;
    the top-level :class:`qiskit_ibm_runtime.NoiseLearnerV3` is server-side. It requires the
    optional ``qiskit-noise-learning`` package
    (``pip install "qiskit-ibm-runtime[noise-learning]"``), and its interface might change
    without the usual deprecation period.

Classes
=======
.. autosummary::
   :toctree: ../stubs/
   :nosignatures:

   NoiseLearnerV3

"""

from .noise_learner_v3 import NoiseLearnerV3

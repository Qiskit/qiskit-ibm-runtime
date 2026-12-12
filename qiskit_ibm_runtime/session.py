# This code is part of Qiskit.
#
# (C) Copyright IBM 2022-2026.
#
# This code is licensed under the Apache License, Version 2.0. You may
# obtain a copy of this license in the LICENSE.txt file in the root directory
# of this source tree or at http://www.apache.org/licenses/LICENSE-2.0.
#
# Any modifications or derivative works of this code must retain this
# copyright notice, and modified files need to carry a notice indicating
# that they have been altered from the originals.

"""IBM Quantum Compute flexible session."""

from __future__ import annotations

from functools import wraps
from typing import TYPE_CHECKING, Any

from qiskit.providers.backend import BackendV2

from .api.exceptions import RequestsApiError
from .exceptions import IBMInputValueError, IBMRuntimeError
from .fake_provider.local_service import QiskitRuntimeLocalService
from .ibm_backend import IBMBackend
from .qiskit_runtime_service import QiskitRuntimeService
from .utils.converters import hms_to_seconds
from .utils.default_session import set_cm_session

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence
    from types import TracebackType

    from .decoders.result_decoder import ResultDecoder
    from .runtime_job_v2 import RuntimeJobV2


def _active_session(func: Callable) -> Callable:
    """Decorator used to ensure the session is active."""

    @wraps(func)
    def _wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
        if not self._active:
            raise IBMRuntimeError("The session is closed.")
        return func(self, *args, **kwargs)

    return _wrapper


class Session:
    """Class for creating a IBM Quantum Compute (formerly Qiskit Runtime) session.

    A IBM Quantum Compute ``session`` allows you to group a collection of
    iterative calls to the quantum computer. A session is started when the first job within the
    session is started. Subsequent jobs within the session are prioritized by the scheduler.

    You can open a IBM Quantum Compute session using this ``Session`` class and submit jobs
    to one or more primitives.

    For example::

        from qiskit.circuit import QuantumCircuit, QuantumRegister, ClassicalRegister
        from qiskit.transpiler.preset_passmanagers import generate_preset_pass_manager
        from qiskit_ibm_runtime import QiskitRuntimeService, Session, SamplerV2 as Sampler

        service = QiskitRuntimeService()
        backend = service.least_busy(operational=True, simulator=False)

        # Bell Circuit
        qr = QuantumRegister(2, name="qr")
        cr = ClassicalRegister(2, name="cr")
        qc = QuantumCircuit(qr, cr, name="bell")
        qc.h(qr[0])
        qc.cx(qr[0], qr[1])
        qc.measure(qr, cr)

        pm = generate_preset_pass_manager(backend=backend, optimization_level=1)
        isa_circuit = pm.run(qc)

        with Session(backend=backend) as session:
            sampler = Sampler(mode=session)
            job = sampler.run([isa_circuit])
            pub_result = job.result()[0]
            print(f"Sampler job ID: {job.job_id()}")
            print(f"Counts: {pub_result.data.cr.get_counts()}")

    Args:
        backend: Instance of ``Backend`` class.

        max_time:
            Maximum amount of time, a IBM Quantum Compute session can be open before being
            forcibly closed. Can be specified as seconds (int) or a string like "2h 30m 40s".
            This value must be less than the
            `system imposed maximum
            <https://quantum.cloud.ibm.com/docs/ibm-quantum-compute/run-jobs-max-execution-time>`_.
        create_new: If True, the POST session API endpoint will be called to create a new
            session. Prevents creating a new session when ``from_id()`` is called.

    Raises:
        ValueError: If an input value is invalid.
    """

    def __init__(
        self,
        backend: BackendV2,
        max_time: int | str | None = None,
        *,
        create_new: bool | None = True,
    ):
        self._service: QiskitRuntimeService | QiskitRuntimeLocalService | None = None
        self._backend: BackendV2
        self._instance = None
        self._active = True
        self._session_id = None

        if isinstance(backend, IBMBackend):
            self._service = backend.service
            self._backend = backend
        elif isinstance(backend, (BackendV2)):
            self._service = QiskitRuntimeLocalService()
            self._backend = backend
        else:
            raise ValueError(f"Invalid backend type {type(backend)}")

        self._max_time = (
            max_time
            if max_time is None or isinstance(max_time, int)
            else hms_to_seconds(max_time, "Invalid max_time value: ")
        )

        if isinstance(self._backend, IBMBackend):
            self._instance = self._backend._instance
            if not self._backend.configuration().simulator:
                self._session_id = self._create_session(create_new=create_new)

    def _create_session(self, *, create_new: bool | None = True) -> str | None:
        """Create a session."""
        if isinstance(self._service, QiskitRuntimeService) and create_new:
            session = self._service._get_api_client(self._instance).create_session(
                self.backend(), self._instance, self._max_time, "dedicated"
            )
            return session.get("id")
        return None

    @_active_session
    def _run(
        self,
        program_id: str,
        inputs: dict,
        options: dict | None = None,
        result_decoder: type[ResultDecoder] | Sequence[type[ResultDecoder]] | None = None,
        calibration_id: str | None = None,
        dry_run: bool = False,
    ) -> RuntimeJobV2:
        """Run a program in the session.

        Args:
            program_id: Program ID.
            inputs: Program input parameters. These input values are passed
                to the IBM Quantum Compute program.
            options: Runtime options that control the execution environment.
            result_decoder: A :class:`ResultDecoder` subclass used to decode job results, or a list
                of such subclasses. If more than one decoder is specified, they will be called in
                chain, with the output of the ``n-th`` decoder as the input of the ``n+1-th``
                decoder. If not specified, a program-specific decoder or the default
                ``ResultDecoder`` is used.
            calibration_id: The calibration id to use with the program execution
            dry_run: If ``True``, performs a dry run without executing the job on a QPU. This mode
                can be used to validate the job, estimate usage consumption, and retrieve circuit
                timing metadata. Returned results preserve the expected schema but contain
                **randomized mock data** rather than actual or simulated measurement results.
                Unlike the fake backends, the processing of this dry run happens on the server-side,
                so the job may not finish immediately and access to this feature may be restricted.

        Returns:
            Submitted job.
        """
        options = options or {}

        if "instance" not in options:
            options["instance"] = self._instance

        options["backend"] = self._backend

        if isinstance(self._service, QiskitRuntimeService):
            job = self._service._run(
                program_id=program_id,
                options=options,
                inputs=inputs,
                session_id=self._session_id,
                start_session=False,
                result_decoder=result_decoder,
                calibration_id=calibration_id,
                dry_run=dry_run,
            )

            if self._backend is None:
                self._backend = job.backend()
        else:
            job = self._service._run(  # type: ignore[call-arg]
                program_id=program_id,  # type: ignore[arg-type]
                options=options,
                inputs=inputs,
                calibration_id=calibration_id,
                dry_run=dry_run,
            )

        return job

    def cancel(self) -> None:
        """Cancel all pending jobs in a session."""
        self._active = False
        if self._session_id and isinstance(self._service, QiskitRuntimeService):
            self._service._get_api_client(self._instance).cancel_session(self._session_id)

    def close(self) -> None:
        """Close the session so new jobs will no longer be accepted.

        Close the session so new jobs will no longer be accepted, but existing
        queued or running jobs will run to completion. The session will be terminated once there
        are no more pending jobs.
        """
        self._active = False
        if self._session_id and isinstance(self._service, QiskitRuntimeService):
            self._service._get_api_client(self._instance).close_session(self._session_id)

    def backend(self) -> str | None:
        """Return backend for this session.

        Returns:
            Backend for this session. None if unknown.
        """
        if self._backend:
            return self._backend.name if self._backend.version == 2 else self._backend.name()
        return None

    def status(self) -> str | None:
        """Return current session status.

        Returns:
            Session status as a string.

            * ``Pending``: Session is created but not active.
              It will become active when the next job of this session is dequeued.
            * ``In progress, accepting new jobs``: session is active and accepting new jobs.
            * ``In progress, not accepting new jobs``: session is active and not accepting new jobs.
            * ``Closed``: max_time expired or session was explicitly closed.
            * ``None``: status details are not available.
        """
        details = self.details()
        if details:
            state = details["state"]
            accepting_jobs = details["accepting_jobs"]
            if state in ["open", "inactive"]:
                return "Pending"
            if (state == "active" and accepting_jobs) or state == "pending_inactive":
                return "In progress, accepting new jobs"
            if (state == "active" and not accepting_jobs) or state == "pending_closed":
                return "In progress, not accepting new jobs"
            return state.capitalize()

        return None

    def usage(self, resource_units: bool = False) -> float | None:
        """Return session usage in resource units or seconds.

        Session usage is the time from when the first job starts until the session goes inactive,
        is closed, or when its last job completes, whichever happens last.

        Batch usage is the amount of time all jobs spend on the QPU.

        Args:
            resource_units: If ``True``, return usage in resource units instead of seconds.
        """
        if self._session_id and isinstance(self._service, QiskitRuntimeService):
            response = self._service._get_api_client(self._instance).session_details(
                self._session_id
            )
            if response:
                if resource_units:
                    return response.get("usage", {}).get("value")
                else:
                    return response.get("elapsed_time")
        return None

    def details(self) -> dict[str, Any] | None:
        """Return session details.

        Returns:
            A dictionary with the sessions details.

            * ``id``: id of the session.
            * ``backend_name``: backend used for the session.
            * ``interactive_timeout``: The maximum idle time (in seconds) between jobs that is
              allowed to occur before the session is deactivated.
            * ``max_time``: Maximum allowed time (in seconds) for the session, subject to plan
              limits.
            * ``active_timeout``: The maximum time (in seconds) a session can stay active.
            * ``state``: State of the session - open, active, inactive, or closed.
            * ``accepting_jobs``: Whether or not the session is accepting jobs.
            * ``last_job_started``: Timestamp of when the last job in the session started.
            * ``last_job_completed``: Timestamp of when the last job in the session completed.
            * ``started_at``: Timestamp of when the session was started.
            * ``closed_at``: Timestamp of when the session was closed.
            * ``activated_at``: Timestamp of when the session state was changed to active.
            * ``mode``: Execution mode of the session.
            * ``usage_time``: The usage time, in seconds, of this Session or Batch.
              Usage is defined as the time a quantum system is committed to complete a job.
            * ``timestamps``: List of the state transitions of the session. Each entry is a
              dictionary with the ``status`` (open, active, inactive, or closed) and the
              ``timestamp`` of when the session transitioned into that status. The list is empty
              if the API response does not include timestamps.
            * ``usage``: The usage for the session split into billable metrics if there are
              multiple.
        """
        if self._session_id and isinstance(self._service, QiskitRuntimeService):
            response = self._service._get_api_client(self._instance).session_details(
                self._session_id
            )
            if response:
                return {
                    "id": response.get("id"),
                    "backend_name": response.get("backend_name"),
                    "interactive_timeout": response.get("interactive_ttl"),
                    "max_time": response.get("max_ttl"),
                    "active_timeout": response.get("active_ttl"),
                    "state": response.get("state"),
                    "accepting_jobs": response.get("accepting_jobs"),
                    "last_job_started": response.get("last_job_started"),
                    "last_job_completed": response.get("last_job_completed"),
                    "started_at": response.get("started_at"),
                    "closed_at": response.get("closed_at"),
                    "activated_at": response.get("activated_at"),
                    "mode": response.get("mode"),
                    "usage_time": response.get("elapsed_time"),
                    "timestamps": response.get("timestamps", []),
                    "usage": response.get("usage"),
                }
        return None

    @property
    def session_id(self) -> str | None:
        """Return the session ID.

        Returns:
            Session ID. None if the backend is a simulator.
        """
        return self._session_id

    @property
    def service(self) -> QiskitRuntimeService:
        """Return service associated with this session.

        Returns:
            :class:`qiskit_ibm_runtime.QiskitRuntimeService` associated with this session.
        """
        return self._service  # type: ignore[return-value]

    @classmethod
    def from_id(
        cls,
        session_id: str,
        service: QiskitRuntimeService,
        use_fractional_gates: bool = False,
        calibration_id: str | None = None,
    ) -> Session:
        """Construct a Session object with a given ``session_id``.

        For example:

        .. code-block::

            from qiskit_ibm_runtime import QiskitRuntimeService, Session
            service = QiskitRuntimeService()
            job = service.job(<job_id>)
            existing_session_id = job.session_id

            new_session = Session.from_id(existing_session_id, service)

        Args:
            session_id: The id of the session to be created. This must be an already
                existing session id.
            service: Instance of the ``QiskitRuntimeService`` class. If using multiple instances,
                note that the active cloud instance in the ``service`` will be replaced with the
                one that has access to that ``session_id``. Please check the
                :class:`~.QiskitRuntimeService` documentation on using multiple instances and the
                :meth:`~.QiskitRuntimeService.active_instance` method for checking which is the
                active instance.
            use_fractional_gates: Whether or not to allow fractional gates for the backend
                that is used to create the session.
            calibration_id: The calibration id for the backend that is used to create the
                session.

        Raises:
            IBMInputValueError: If given `session_id` does not exist.
            IBMRuntimeError: If the backend of the session is unknown.

        Returns:
            A new Session with the given ``session_id``

        """
        current_client = service._get_api_client()
        try:
            response = current_client.session_details(session_id)
        except RequestsApiError as ex:
            if ex.status_code == 404:
                response = None
                for instance, client in service._get_api_clients().items():
                    if client != current_client and instance is not None:
                        try:
                            service._active_api_client = client
                            response = client.session_details(session_id)
                            break
                        except RequestsApiError as _:
                            continue
                if response is None:
                    raise IBMInputValueError(f"Session not found: {ex.message}") from None

        session_client = service._get_api_client()
        response = session_client.session_details(session_id)
        backend_name = response.get("backend_name")
        if not backend_name:
            raise IBMRuntimeError(
                "The backend of this session is unknown. Try running a job first."
            )
        # Load the backend from the instance that has the session, not the first one with it.
        backend = service.backend(
            backend_name,
            instance=session_client._instance,
            use_fractional_gates=use_fractional_gates,
            calibration_id=calibration_id,
        )
        mode = response.get("mode")
        state = response.get("state")
        class_name = "dedicated" if cls.__name__.lower() == "session" else cls.__name__.lower()
        if mode != class_name:
            raise IBMInputValueError(
                f"Input ID {session_id} has execution mode {mode} instead of {class_name}."
            )

        session = cls(backend, create_new=False)
        if state == "closed":
            session._active = False
        session._session_id = session_id
        return session

    def __enter__(self) -> Session:
        set_cm_session(self)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        set_cm_session(None)
        self.close()


class AdvancedSession(Session):
    """A class representing an advanced session.

    This class extends :class:`~.Session` by allowing additional request fields to be included
    in the session creation payload.

    This class is intended for internal use. Its behaviour is subject to change without notice.
    Third party clients should not use or depend on this class.
    """

    def __init__(
        self,
        backend: BackendV2,
        max_time: int | str | None = None,
        *,
        create_new: bool | None = True,
        **kwargs: Any,
    ):
        self._kwargs = kwargs
        super().__init__(backend=backend, max_time=max_time, create_new=create_new)

    def _create_session(self, *, create_new: bool | None = True) -> str | None:
        """Create a session.

        Differs from ``Session._create_session`` in that it includes ``self._kwargs`` in
        the session creation payload.
        """
        if isinstance(self._service, QiskitRuntimeService) and create_new:
            session = self._service._get_api_client(self._instance).create_session(
                self.backend(), self._instance, self._max_time, "dedicated", **self._kwargs
            )
            return session.get("id")
        return None

"""Orchestrator adapter contract and a safe standalone implementation.

The HITL subsystem never executes a paused operation itself.  It asks an
``OrchestratorControlAdapter`` to pause and later resume.  The native
orchestrator owns execution, cancellation and process lifecycle.

This module provides:

* ``OrchestratorControlAdapter`` - the interface the native orchestrator must
  implement to connect.
* ``ApprovalGate`` - the deterministic request -> pause -> wait -> resume/abort
  flow.  It validates the decision before calling ``resume``.
* ``RecordingAdapter`` / ``CallbackAdapter`` - standalone implementations used
  by tests and by integrators before the native pause/resume path exists.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Protocol, Tuple

from .events import (
    EXECUTION_ABORTED,
    EXECUTION_PAUSED,
    EXECUTION_RESUME_FAILED,
    EXECUTION_RESUMED,
)
from .models import (
    ApprovalRequest,
    ApprovalStatus,
    Principal,
    ValidationError,
    to_iso,
    utc_now,
)
from .service import ApprovalService, CreateResult


class AdapterError(Exception):
    """The orchestrator adapter could not pause or resume execution."""


@dataclass(frozen=True)
class PauseHandle:
    pause_id: str
    approval_id: str
    run_id: str
    task_id: Optional[str]
    state: str
    created_at: str
    metadata: Dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "pause_id": self.pause_id,
            "approval_id": self.approval_id,
            "run_id": self.run_id,
            "task_id": self.task_id,
            "state": self.state,
            "created_at": self.created_at,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class ResumeResult:
    accepted: bool
    message: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> Dict[str, Any]:
        return {
            "accepted": self.accepted,
            "message": self.message,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class GateResult:
    approval: ApprovalRequest
    handle: Optional[PauseHandle]
    paused: bool
    resumed: bool
    outcome: str
    resume_result: Optional[ResumeResult] = None

    def as_dict(self) -> Dict[str, Any]:
        return {
            "approval": self.approval.as_dict(),
            "handle": self.handle.as_dict() if self.handle else None,
            "paused": self.paused,
            "resumed": self.resumed,
            "outcome": self.outcome,
            "resume_result": self.resume_result.as_dict() if self.resume_result else None,
        }


class OrchestratorControlAdapter(Protocol):
    """Interface the native orchestrator implements.

    ``pause`` must stop the workflow at a safe checkpoint and return control
    only when it is safe to wait.  ``resume`` must re-enter the workflow through
    the orchestrator's normal execution path, not by replaying side effects.
    """

    def pause(self, handle: PauseHandle, request: ApprovalRequest) -> None:
        ...

    def resume(self, handle: PauseHandle, request: ApprovalRequest) -> ResumeResult:
        ...

    def abort(self, handle: PauseHandle, request: ApprovalRequest) -> ResumeResult:
        ...


class RecordingAdapter:
    """Standalone adapter that records pause/resume calls for tests."""

    def __init__(self, *, fail_pause: bool = False, fail_resume: bool = False) -> None:
        self.fail_pause = fail_pause
        self.fail_resume = fail_resume
        self.paused: List[PauseHandle] = []
        self.resumed: List[PauseHandle] = []
        self.aborted: List[PauseHandle] = []

    def pause(self, handle: PauseHandle, request: ApprovalRequest) -> None:
        if self.fail_pause:
            raise AdapterError("orchestrator refused to pause")
        self.paused.append(handle)

    def resume(self, handle: PauseHandle, request: ApprovalRequest) -> ResumeResult:
        if self.fail_resume:
            return ResumeResult(False, "orchestrator refused to resume")
        self.resumed.append(handle)
        return ResumeResult(True, "resumed at the safe checkpoint")

    def abort(self, handle: PauseHandle, request: ApprovalRequest) -> ResumeResult:
        self.aborted.append(handle)
        return ResumeResult(True, "workflow aborted without executing the operation")


class CallbackAdapter(RecordingAdapter):
    """Adapter that calls integrator-provided callbacks.

    A callback may return ``False`` to reject the pause/resume, or a
    ``ResumeResult`` for finer control.  Exceptions are wrapped in
    :class:`AdapterError` so the gate records a failed outcome rather than
    pretending execution continued.
    """

    def __init__(
        self,
        *,
        on_pause: Optional[Callable[[PauseHandle, ApprovalRequest], Optional[bool]]] = None,
        on_resume: Optional[
            Callable[[PauseHandle, ApprovalRequest], Optional[ResumeResult]]
        ] = None,
        on_abort: Optional[
            Callable[[PauseHandle, ApprovalRequest], Optional[ResumeResult]]
        ] = None,
    ) -> None:
        super().__init__()
        self.on_pause = on_pause
        self.on_resume = on_resume
        self.on_abort = on_abort

    def pause(self, handle: PauseHandle, request: ApprovalRequest) -> None:
        if self.on_pause is not None:
            try:
                result = self.on_pause(handle, request)
            except Exception as exc:  # noqa: BLE001 - boundary adapter
                raise AdapterError(f"pause callback failed: {exc}") from exc
            if result is False:
                raise AdapterError("pause callback refused to pause")
        super().pause(handle, request)

    def resume(self, handle: PauseHandle, request: ApprovalRequest) -> ResumeResult:
        if self.on_resume is not None:
            try:
                result = self.on_resume(handle, request)
            except Exception as exc:  # noqa: BLE001 - boundary adapter
                return ResumeResult(False, f"resume callback failed: {exc}")
            if isinstance(result, ResumeResult):
                if result.accepted:
                    self.resumed.append(handle)
                return result
            if result is False:
                return ResumeResult(False, "resume callback refused to resume")
        return super().resume(handle, request)

    def abort(self, handle: PauseHandle, request: ApprovalRequest) -> ResumeResult:
        if self.on_abort is not None:
            try:
                result = self.on_abort(handle, request)
            except Exception as exc:  # noqa: BLE001 - boundary adapter
                return ResumeResult(False, f"abort callback failed: {exc}")
            if isinstance(result, ResumeResult):
                if result.accepted:
                    self.aborted.append(handle)
                return result
            if result is False:
                return ResumeResult(False, "abort callback refused to abort")
        return super().abort(handle, request)


class ApprovalGate:
    """Request -> pause -> wait -> resume/abort, with deterministic checks."""

    def __init__(
        self,
        service: ApprovalService,
        adapter: OrchestratorControlAdapter,
        *,
        poll_interval: float = 0.25,
    ) -> None:
        self.service = service
        self.adapter = adapter
        self.poll_interval = max(0.01, float(poll_interval))

    def request_and_wait(
        self,
        payload: Dict[str, Any],
        principal: Principal,
        *,
        timeout: float = 300.0,
    ) -> GateResult:
        created: CreateResult = self.service.create_request(payload, principal)
        request = created.approval

        if request.status != ApprovalStatus.PENDING:
            return GateResult(
                approval=request,
                handle=None,
                paused=False,
                resumed=False,
                outcome=request.status.value,
            )

        handle = PauseHandle(
            pause_id=f"PAUSE-{uuid.uuid4().hex[:16].upper()}",
            approval_id=request.approval_id,
            run_id=request.run_id,
            task_id=request.task_id,
            state="PAUSED",
            created_at=to_iso(utc_now()),
            metadata={"deduplicated": created.deduplicated},
        )
        self.service.store.create_pause(
            pause_id=handle.pause_id,
            approval_id=request.approval_id,
            run_id=request.run_id,
            task_id=request.task_id,
            metadata={"deduplicated": created.deduplicated},
        )

        try:
            self.adapter.pause(handle, request)
        except Exception as exc:  # noqa: BLE001 - adapter boundary
            self.service.store.update_pause(handle.pause_id, "PAUSE_FAILED")
            self.service.record_execution_event(
                request.approval_id,
                EXECUTION_ABORTED,
                actor="system:adapter",
                message=f"pause failed: {exc}",
                data={"pause_id": handle.pause_id},
            )
            raise AdapterError(f"unable to pause execution: {exc}") from exc

        self.service.record_execution_event(
            request.approval_id,
            EXECUTION_PAUSED,
            actor="system:adapter",
            message="execution paused pending a human decision",
            data={"pause_id": handle.pause_id},
        )

        decided = self.service.wait_for_decision(
            request.approval_id,
            timeout=timeout,
            poll_interval=self.poll_interval,
        )

        if decided.status == ApprovalStatus.APPROVED:
            try:
                resume_result = self.adapter.resume(handle, decided)
            except Exception as exc:  # noqa: BLE001 - adapter boundary
                resume_result = ResumeResult(False, f"resume raised: {exc}")
            if resume_result.accepted:
                self.service.store.update_pause(handle.pause_id, "RESUMED")
                self.service.record_execution_event(
                    decided.approval_id,
                    EXECUTION_RESUMED,
                    actor="system:adapter",
                    message="execution resumed after an approved decision",
                    data={"pause_id": handle.pause_id, **resume_result.metadata},
                )
                return GateResult(
                    approval=decided,
                    handle=handle,
                    paused=True,
                    resumed=True,
                    outcome="RESUMED",
                    resume_result=resume_result,
                )
            self.service.store.update_pause(handle.pause_id, "RESUME_FAILED")
            self.service.record_execution_event(
                decided.approval_id,
                EXECUTION_RESUME_FAILED,
                actor="system:adapter",
                message=resume_result.message or "orchestrator refused to resume",
                data={"pause_id": handle.pause_id, **resume_result.metadata},
            )
            return GateResult(
                approval=decided,
                handle=handle,
                paused=True,
                resumed=False,
                outcome="RESUME_FAILED",
                resume_result=resume_result,
            )

        # Rejected, cancelled, expired, or still pending on timeout: never resume.
        try:
            abort_result = self.adapter.abort(handle, decided)
        except Exception as exc:  # noqa: BLE001 - adapter boundary
            abort_result = ResumeResult(False, f"abort raised: {exc}")
        self.service.store.update_pause(handle.pause_id, "ABORTED")
        self.service.record_execution_event(
            decided.approval_id,
            EXECUTION_ABORTED,
            actor="system:adapter",
            message=f"workflow aborted with approval status {decided.status.value}",
            data={"pause_id": handle.pause_id, "abort": abort_result.as_dict()},
        )
        return GateResult(
            approval=decided,
            handle=handle,
            paused=True,
            resumed=False,
            outcome=decided.status.value,
            resume_result=abort_result,
        )


__all__ = [
    "AdapterError",
    "ApprovalGate",
    "CallbackAdapter",
    "GateResult",
    "OrchestratorControlAdapter",
    "PauseHandle",
    "RecordingAdapter",
    "ResumeResult",
]

from collections.abc import Generator
import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal
from src.database import get_session
from src.routes.kubernetes import SafeKubernetesRoute, _cluster, _error, require_real_admin
from src.services.kubernetes_clusters import KubernetesClusterError
from src.services.kubernetes_operations import Confirmation, Operations, Review, Submission

router = APIRouter(
    prefix="/kubernetes/clusters/{cluster_id}/operations", tags=["kubernetes"], route_class=SafeKubernetesRoute,
)
logger = logging.getLogger(__name__)


def operation_service(
    cluster_id: str, request: Request, session: Session = Depends(get_session),
    principal: AuthPrincipal = Depends(require_real_admin),
) -> Generator[Operations, None, None]:
    try:
        yield Operations(session, request.app.state.runtime_settings, principal, cluster_id)
    except KubernetesClusterError as exc:
        raise _error(session, exc) from exc
    except SQLAlchemyError as exc:
        session.rollback()
        logger.error("Kubernetes operation transaction unavailable (%s)", type(exc).__name__)
        raise HTTPException(status_code=503, detail="变更记录暂不可用，请刷新核对原任务") from exc


Service = Annotated[Operations, Depends(operation_service)]


@router.get("/profiles")
def profiles(service: Service) -> dict[str, object]:
    return service.profiles(_cluster(service.session, service.cluster_id))


@router.get("")
def list_operations(
    service: Service, offset: int = Query(0, ge=0, le=2147483647), limit: int = Query(10, ge=1, le=100),
) -> dict[str, object]:
    return service.page(_cluster(service.session, service.cluster_id), offset, limit)


@router.post("", status_code=201)
def submit(service: Service, body: Submission) -> dict[str, object]:
    return service.submit(body)


@router.post("/{operation_id}/review")
def review(operation_id: str, service: Service, body: Review) -> dict[str, object]:
    return service.review(operation_id, body)


@router.post("/{operation_id}/execute")
def execute(operation_id: str, service: Service, body: Confirmation) -> dict[str, object]:
    return service.run(operation_id, reconcile=False)


@router.post("/{operation_id}/reconcile")
def reconcile(operation_id: str, service: Service, body: Confirmation) -> dict[str, object]:
    return service.run(operation_id, reconcile=True)

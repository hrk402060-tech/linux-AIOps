"""Native Helm is opt-in and distinct from Flux and the ConfigMap rehearsal."""
from collections.abc import Generator
from http.client import HTTPException as TransportError
import logging
from subprocess import SubprocessError
from typing import Annotated

from cryptography.exceptions import InvalidTag
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import Field

from src.routes.kubernetes import SafeKubernetesRoute
from src.routes.kubernetes_operations import Service
from src.services import helm_native_execution
from src.services.helm_native_catalog import Change, Strict
from src.services.helm_native_plan import Plan, digest
from src.services.helm_native_store import Application, Store
from src.services.kubernetes_delivery_types import Blocked
from src.services.kubernetes_operations import Confirmation, Review

router = APIRouter(prefix="/kubernetes/clusters/{cluster_id}/helm-native", tags=["kubernetes"],
                   route_class=SafeKubernetesRoute)
logger = logging.getLogger(__name__)


class Execution(Strict):
    confirmation: str = Field(min_length=3, max_length=120)


def native(request: Request, service: Service) -> Generator[Store, None, None]:
    try:
        yield Store(service.session, service.settings, service.principal, service.cluster_id,
                    request.app.state.credential_vault)
    except Blocked as exc:
        raise HTTPException(409, str(exc)) from exc
    except (OSError, SubprocessError, TransportError, ValueError, KeyError, AttributeError, TypeError,
            InvalidTag, RecursionError) as exc:
        logger.warning("Helm validation unavailable (%s)", type(exc).__name__)
        raise HTTPException(409, "Helm 核验失败，请检查目录、执行身份、模板和集群状态") from exc


Native = Annotated[Store, Depends(native)]


@router.get("")
def catalog(service: Native) -> Plan:
    return {"items": [target.public() for target in service.targets().values()]}


@router.get("/requests")
def orders(service: Native, offset: int = Query(0, ge=0, le=2147483647), limit: int = Query(10, ge=1, le=30)) -> Plan:
    return service.orders(offset, limit)


@router.get("/{target_id}")
def status(service: Native, target_id: str) -> Plan:
    return helm_native_execution.state(service, target_id)


@router.post("/preview")
def preview(service: Native, body: Change) -> Plan:
    result = helm_native_execution.inspect(service, body)
    return {**result, "digest": digest(result)}


@router.post("/requests", status_code=201)
def submit(service: Native, body: Application) -> Plan:
    return service.replay(body) or service.register(body, helm_native_execution.inspect(service, body, apply=True))


@router.post("/requests/{key}/review")
def review(service: Native, key: str, body: Review) -> Plan:
    return service.decide(key, body)


@router.post("/requests/{key}/execute")
def execute(service: Native, key: str, body: Execution) -> Plan:
    return helm_native_execution.execute(service, key, body.confirmation)


@router.post("/requests/{key}/reconcile")
def reconcile(service: Native, key: str, body: Confirmation) -> Plan:
    return helm_native_execution.execute(service, key, None)

"""Manual service catalog. No asset binding, network access, or discovery."""
from functools import partial
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from src.auth import AuthPrincipal, require_admin
from src.database import get_session
from src.models.cmdb import CmdbApplication, CmdbBusiness, CmdbLifecycle, CmdbService, CmdbServiceApi
from src.schemas import cmdb
from src.services import cmdb_catalog as catalog
from src.services.cmdb_common import AuditActor, make_actor, snapshot

router = APIRouter(prefix="/cmdb", tags=["cmdb"])
Actor = Annotated[AuthPrincipal, Depends(require_admin)]
DB = Annotated[Session, Depends(get_session)]
Lifecycle = Literal["active", "disabled", "archived", "all"]
Kind = Literal["businesses", "applications", "services", "apis"]
Row = CmdbBusiness | CmdbApplication | CmdbService | CmdbServiceApi
Entry = dict[str, object]
LAYERS = {
    "businesses": (CmdbBusiness, "business", cmdb.BusinessCreate, cmdb.CatalogUpdate, catalog.create_business),
    "applications": (CmdbApplication, "application", cmdb.ApplicationCreate, cmdb.CatalogUpdate,
                     catalog.create_application),
    "services": (CmdbService, "service", cmdb.ServiceCreate, cmdb.ServiceUpdate, catalog.create_service),
    "apis": (CmdbServiceApi, "api", cmdb.ApiCreate, cmdb.ApiUpdate, catalog.create_api),
}


def _actor(user: AuthPrincipal) -> AuditActor:
    return make_actor(user.user_id, user.username, None)


def _project(db: Session, row: Row) -> Entry:
    result = snapshot(row)
    if isinstance(row, (CmdbService, CmdbServiceApi)):
        result["business_id"], result["application_id"] = catalog.ancestor_ids(db, row)
    return result


def _match(item: Entry, query: str) -> bool:
    return any(query in str(item[key]).casefold() for key in ("name", "code"))


def _filter(nodes: list[Entry], children: tuple[str, ...], query: str) -> list[Entry]:
    kept = []
    for node in nodes:
        if _match(node, query):
            kept.append(node)
        elif children:
            branch = node[children[0]]
            if isinstance(branch, list) and (matches := _filter(branch, children[1:], query)):
                kept.append({**node, children[0]: matches})
    return kept


@router.get("/tree", response_model=cmdb.CmdbTreeResponse)
def tree(
    db: DB, _user: Actor, lifecycle: Lifecycle = "active", lifecycle_status: Lifecycle | None = None,
    query: str = Query("", max_length=120),
) -> dict[str, list[Entry]]:
    selected = lifecycle_status or lifecycle
    businesses: dict[str, Entry] = {}
    applications: dict[str, Entry] = {}
    services: dict[str, Entry] = {}
    for row in catalog.list_items(db, CmdbBusiness, selected, None):
        businesses[row.id] = {**snapshot(row), "applications": []}
    for app in catalog.list_items(db, CmdbApplication, selected, None):
        if app.business_id in businesses:
            applications[app.id] = {**snapshot(app), "services": []}
            businesses[app.business_id]["applications"].append(applications[app.id])
    for service in catalog.list_items(db, CmdbService, selected, None):
        if service.application_id in applications:
            parent = applications[service.application_id]
            services[service.id] = {**snapshot(service), "business_id": parent["business_id"], "apis": [], "assets": []}
            parent["services"].append(services[service.id])
    for api in catalog.list_items(db, CmdbServiceApi, selected, None):
        if api.service_id in services:
            parent = services[api.service_id]
            parent["apis"].append({**snapshot(api), "application_id": parent["application_id"],
                                   "business_id": parent["business_id"]})
    result = list(businesses.values())
    if query.strip():
        result = _filter(result, ("applications", "services", "apis"), query.strip().casefold())
    return {"businesses": result}


def entries(
    kind: Kind, db: DB, _user: Actor, lifecycle: Lifecycle = "active", query: str = Query("", max_length=120),
    business_id: str | None = None, application_id: str | None = None, service_id: str | None = None,
) -> list[Entry]:
    # Resolve parents in bulk instead of issuing a query per item.
    model = LAYERS[kind][0]
    parents = dict(db.execute(select(CmdbApplication.id, CmdbApplication.business_id)).all()) \
        if kind in {"services", "apis"} else {}
    services = {row.id: row.application_id for row in db.scalars(select(CmdbService))} if kind == "apis" else {}
    records = []
    for row in catalog.list_items(db, model, lifecycle, query):
        entry = snapshot(row)
        if kind == "apis":
            entry["application_id"] = services[row.service_id]
        if kind in {"services", "apis"}:
            entry["business_id"] = parents[entry["application_id"]]
        if business_id and entry.get("business_id") != business_id:
            continue
        if application_id and entry.get("application_id") != application_id:
            continue
        if service_id and entry.get("service_id") != service_id:
            continue
        records.append(entry)
    return records


def detail(kind: Kind, item_id: str, db: DB, _actor: Actor) -> Entry:
    return _project(db, catalog.get_item(db, LAYERS[kind][0], item_id))


def _validate(schema: type, payload: Entry) -> cmdb.CatalogBase | cmdb.CatalogUpdate:
    if not payload or set(payload) - set(schema.model_fields):
        raise HTTPException(422, "请填写有效的目录字段")
    for key, value in payload.items():
        if value is None and key not in {"description", "owner_user_id", "lifecycle_reason"}:
            raise HTTPException(422, "目录必填项不能为空")
        if value is not None and not isinstance(value, str):
            raise HTTPException(422, "目录字段类型不正确")
    try:
        return schema.model_validate(payload)
    except ValidationError:
        raise HTTPException(422, "请检查目录编码、名称、父级和必填项") from None


def create(kind: Kind, payload: Entry, db: DB, user: Actor) -> Entry:
    _, _, schema, _, insert = LAYERS[kind]
    return _project(db, insert(db, _validate(schema, payload), _actor(user)))


def edit(kind: Kind, item_id: str, payload: Entry, db: DB, user: Actor) -> Entry:
    model, entity, _, schema, _ = LAYERS[kind]
    item = catalog.get_item(db, model, item_id)
    update = _validate(schema, payload)
    if user.role != "admin" and (item.lifecycle_status == CmdbLifecycle.ARCHIVED
                                 or payload.get("lifecycle_status") == "archived"):
        raise HTTPException(403, "仅管理员可归档或恢复记录")
    return _project(db, catalog.update_item(db, item, update, entity, _actor(user)))


for collection in LAYERS:
    base, item = f"/{collection}", f"/{collection}/{{item_id}}"
    router.get(base, name=f"list_{collection}")(partial(entries, collection))
    router.get(item, name=f"read_{collection}")(partial(detail, collection))
    router.post(base, name=f"create_{collection}", status_code=201)(partial(create, collection))
    router.patch(item, name=f"edit_{collection}")(partial(edit, collection))

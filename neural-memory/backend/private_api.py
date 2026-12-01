"""Closed private HTTP surface for summaries and versioned methods.

Use instead of app:app for an isolated private graph. Business authentication,
execution and original customer records remain owned by the calling gateway.
"""
from __future__ import annotations

from contextlib import asynccontextmanager
import hashlib
import hmac
import json
import os
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from models import NodeContent, NodeCreate, NodeUpdate


Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
MAX_RECORD_BYTES = 256 * 1024
SCHEMA = "3can.private-record/v1"


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Credential(Contract):
    token_sha256: Digest
    namespace: Identifier
    role: Literal["tenant", "publisher"]
    tenant_id: Identifier | None = None

    @model_validator(mode="after")
    def role_scope(self):
        if (self.role == "tenant") != (self.tenant_id is not None):
            raise ValueError("tenant_role_requires_tenant_id_only")
        return self


class Mutation(Contract):
    request_id: Identifier
    expected_revision: Annotated[int, Field(ge=0)]


class EventData(Contract):
    summary: Annotated[str, Field(min_length=1, max_length=2000)]
    evidence_refs: Annotated[list[Annotated[str, Field(min_length=1, max_length=500)]], Field(max_length=20)] = Field(default_factory=list)


class EventWrite(Mutation, EventData):
    pass


class MethodData(Contract):
    content: Annotated[str, Field(min_length=1, max_length=32768)]
    sha256: Digest
    visible_to: Annotated[list[Identifier], Field(max_length=256)]

    @model_validator(mode="after")
    def content_digest(self):
        if digest(self.content.encode("utf-8")) != self.sha256:
            raise ValueError("method_digest_mismatch")
        if len(set(self.visible_to)) != len(self.visible_to):
            raise ValueError("duplicate_grant")
        return self


class MethodWrite(Mutation, MethodData):
    pass


class Identity(Contract):
    namespace: Identifier
    tenant_id: Identifier | None
    kind: Literal["event", "method"]
    record_id: Identifier
    version: Identifier | None


class Receipt(Contract):
    record_id: Identifier
    version: Identifier | None
    revision: Annotated[int, Field(ge=1)]
    sha256: Digest
    withdrawn: bool


class Replay(Contract):
    request_sha256: Digest
    receipt: Receipt


class StoredRecord(Contract):
    schema_version: Literal["3can.private-record/v1"] = SCHEMA
    identity: Identity
    data: dict
    receipt: Receipt
    replays: dict[str, Replay]


def canonical(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def digest(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def node_id(identity: Identity) -> str:
    return "DOC-private-" + digest(canonical(identity.model_dump()))


def payload_digest(identity: Identity, data: dict) -> str:
    if identity.kind == "method":
        MethodData.model_validate(data)
        return digest(data["content"].encode("utf-8"))
    EventData.model_validate(data)
    return digest(canonical(data))


def read_record(engine, identity: Identity):
    node = engine.get_node(node_id(identity))
    if node is None:
        return None, None
    try:
        record = StoredRecord.model_validate(node.content.extra["private_record"])
        if record.identity != identity or record.receipt.sha256 != payload_digest(identity, record.data):
            raise ValueError("stored_record_mismatch")
        if record.receipt.record_id != identity.record_id or record.receipt.version != identity.version:
            raise ValueError("stored_receipt_mismatch")
    except (KeyError, TypeError, ValueError):
        raise HTTPException(503, "record_integrity_error") from None
    return node, record


def mutate_record(engine, identity: Identity, request: Mutation, data: dict | None):
    """One native critical section and one atomic node commit, including replay."""
    def commit():
        node, old = read_record(engine, identity)
        request_hash = digest(canonical({"identity": identity.model_dump(), "request": request.model_dump(), "withdraw": data is None}))
        if old is not None and request.request_id in old.replays:
            replay = old.replays[request.request_id]
            if replay.request_sha256 != request_hash:
                raise HTTPException(409, "idempotency_conflict")
            return replay.receipt.model_dump()
        revision = old.receipt.revision if old else 0
        if request.expected_revision != revision:
            raise HTTPException(409, "revision_conflict")
        if data is None and old is None:
            raise HTTPException(404, "record_not_found")
        if old is not None and old.receipt.withdrawn:
            raise HTTPException(409, "method_withdrawn")
        if identity.kind == "method" and old is not None and data is not None:
            if data["content"] != old.data["content"]:
                raise HTTPException(409, "method_version_immutable")
        value = old.data if data is None else data
        receipt = Receipt(record_id=identity.record_id, version=identity.version,
                          revision=revision + 1, sha256=payload_digest(identity, value), withdrawn=data is None)
        replays = dict(old.replays) if old else {}
        replays[request.request_id] = Replay(request_sha256=request_hash, receipt=receipt)
        record = StoredRecord(identity=identity, data=value, receipt=receipt, replays=replays)
        stored = record.model_dump()
        if len(canonical(stored)) > MAX_RECORD_BYTES:
            raise HTTPException(413, "record_capacity_exceeded")
        content = NodeContent(description="Private gateway summary or versioned method",
                              extra={"private_record": stored})
        try:
            if node is None:
                engine.create_node(NodeCreate(id=node_id(identity), name="Private " + identity.kind,
                    cluster="private-knowledge", type="reference", content=content))
            else:
                engine.update_node(node.id, NodeUpdate(content=content, expected_updated_at=node.updated_at))
        except OSError:
            raise HTTPException(503, "record_storage_unavailable") from None
        return receipt.model_dump()
    return engine.run_consistent(commit)


def create_app(*, engine=None, credentials=None) -> FastAPI:
    """Uvicorn factory; explicit configuration, no production defaults or imports."""
    if credentials is None:
        path = os.environ.get("THREECAN_PRIVATE_CREDENTIALS_FILE", "")
        if not path:
            raise ValueError("private_credentials_file_required")
        credentials = json.loads(Path(path).read_text(encoding="utf-8"))
    principals = TypeAdapter(list[Credential]).validate_python(credentials)
    if not principals or len({p.token_sha256 for p in principals}) != len(principals):
        raise ValueError("private_credentials_empty_or_duplicated")

    @asynccontextmanager
    async def lifespan(app):
        owned = engine is None
        if owned:
            graph_path = os.environ.get("THREECAN_GRAPH_DIR", "")
            if not graph_path:
                raise ValueError("private_graph_dir_required")
            from graph_engine import GRAPH_DIR, GraphEngine
            if GRAPH_DIR.resolve() != Path(graph_path).resolve():
                raise ValueError("private_graph_binding_mismatch")
            app.state.engine = GraphEngine()
        else:
            app.state.engine = engine
        try:
            yield
        finally:
            if owned:
                app.state.engine.close()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    bearer = HTTPBearer(auto_error=False)

    def principal(request: Request, auth: HTTPAuthorizationCredentials | None = Depends(bearer)):
        # A repeated Authorization header is ambiguous, never pick an identity.
        if auth is None or len(request.headers.getlist("authorization")) != 1:
            raise HTTPException(401, "invalid_credentials", headers={"WWW-Authenticate": "Bearer"})
        supplied = digest(auth.credentials.encode("utf-8"))
        for candidate in principals:
            if hmac.compare_digest(supplied, candidate.token_sha256):
                return candidate
        raise HTTPException(401, "invalid_credentials", headers={"WWW-Authenticate": "Bearer"})

    def identity(p, kind, record_id, version=None):
        return Identity(namespace=p.namespace, tenant_id=p.tenant_id if kind == "event" else None,
                        kind=kind, record_id=record_id, version=version)

    def require_role(p, role):
        if p.role != role:
            raise HTTPException(403, "role_forbidden")

    @app.middleware("http")
    async def no_cache(request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(RequestValidationError)
    async def invalid_request(_request, _error):
        # Pydantic's default error body can echo raw submitted inputs.
        return JSONResponse(status_code=422, content={"detail": "invalid_request"})

    @app.get("/api/health/live")
    def live():
        return {"status": "live"}

    @app.put("/v1/events/{record_id}")
    def put_event(record_id: Identifier, body: EventWrite, request: Request, p=Depends(principal)):
        require_role(p, "tenant")
        data = body.model_dump(include={"summary", "evidence_refs"})
        return mutate_record(request.app.state.engine, identity(p, "event", record_id), body, data)

    @app.get("/v1/events/{record_id}")
    def get_event(record_id: Identifier, request: Request, p=Depends(principal)):
        require_role(p, "tenant")
        _, record = read_record(request.app.state.engine, identity(p, "event", record_id))
        if record is None:
            raise HTTPException(404, "record_not_found")
        return {**record.receipt.model_dump(), "data": record.data}

    @app.put("/v1/methods/{record_id}/versions/{version}")
    def put_method(record_id: Identifier, version: Identifier, body: MethodWrite,
                   request: Request, p=Depends(principal)):
        require_role(p, "publisher")
        data = body.model_dump(include={"content", "sha256", "visible_to"})
        return mutate_record(request.app.state.engine, identity(p, "method", record_id, version), body, data)

    @app.get("/v1/methods/{record_id}/versions/{version}")
    def get_method(record_id: Identifier, version: Identifier, request: Request, p=Depends(principal)):
        _, record = read_record(request.app.state.engine, identity(p, "method", record_id, version))
        if record is None or (p.role != "publisher" and
                (record.receipt.withdrawn or p.tenant_id not in record.data["visible_to"])):
            raise HTTPException(404, "record_not_found")
        data = record.data if p.role == "publisher" else {"content": record.data["content"]}
        return {**record.receipt.model_dump(), "data": data}

    @app.post("/v1/methods/{record_id}/versions/{version}/withdraw")
    def withdraw_method(record_id: Identifier, version: Identifier, body: Mutation,
                        request: Request, p=Depends(principal)):
        require_role(p, "publisher")
        return mutate_record(request.app.state.engine, identity(p, "method", record_id, version), body, None)

    return app

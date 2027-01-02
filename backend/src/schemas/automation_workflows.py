from datetime import datetime
from graphlib import CycleError, TopologicalSorter
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from src.schemas.execution_nodes import Alias

StepId = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,31}$")]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
State = Literal["ready", "blocked", "failed", "passed", "skipped"]
AssetId = Annotated[str, StringConstraints(pattern=r"^[a-z0-9A-Z_-]{1,36}$")]
GroupName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DistributedTask(StrictModel):
    auto_collect: bool = Field(default=False, strict=True)
    pool: Alias
    kind: Literal["business", "batch"]
    alias: Alias


class Step(StrictModel):
    id: StepId
    label: Label
    kind: Literal["health", "manual", "backup_receipt", "asset_group", "distributed"]
    task: DistributedTask | None = None
    depends_on: list[StepId] = Field(max_length=11)
    when: Literal["success", "failure"] = "success"
    asset_ids: list[AssetId] = Field(default_factory=list, max_length=20)
    group_name: GroupName | None = None

    @model_validator(mode="after")
    def check_options(self) -> Self:
        if (self.kind == "distributed") != (self.task is not None):
            raise ValueError("节点任务必须指定业务、节点池和别名")
        if self.when == "failure" and not self.depends_on:
            raise ValueError("失败分支必须有前置任务")
        if self.kind == "asset_group":
            if not self.group_name or not self.asset_ids or self.when == "failure":
                raise ValueError("分组操作需要已选资产和目标分组，仅允许成功分支")
            if len(set(self.asset_ids)) != len(self.asset_ids):
                raise ValueError("资产不能重复")
        elif self.asset_ids or self.group_name is not None:
            raise ValueError("只有分组任务可指定目标资产")
        return self


def guarded(steps: list[Step]) -> bool:
    return any(step.when == "failure" or step.kind in {"asset_group", "distributed"} for step in steps)


def condition(step: Step, states: dict[str, State]) -> State:
    parents = [states[key] for key in step.depends_on]
    if step.kind == "asset_group" and "failed" in states.values():
        return "skipped"
    if any(value in {"blocked", "ready"} for value in parents):
        return "blocked"
    match = "failed" in parents if step.when == "failure" else all(value == "passed" for value in parents)
    return "ready" if match else "skipped"


class Definition(StrictModel):
    id: UUID
    name: Label
    steps: list[Step] = Field(min_length=2, max_length=12)

    @model_validator(mode="after")
    def check_dependencies(self) -> Self:
        graph = {step.id: step.depends_on for step in self.steps}
        if len(graph) != len(self.steps):
            raise ValueError("步骤编号不能重复")
        if sum(step.kind == "asset_group" for step in self.steps) > 1:
            raise ValueError("每个流程只允许一个批量分组步骤")
        for key, parents in graph.items():
            if key in parents or len(set(parents)) != len(parents) or set(parents) - graph.keys():
                raise ValueError("前置任务缺失、重复或指向自身")
        try:
            TopologicalSorter(graph).prepare()
        except CycleError as error:
            raise ValueError("步骤之间存在循环依赖") from error
        return self


class Target(StrictModel):
    id: AssetId
    name: str = Field(max_length=100)
    host: str = Field(max_length=253)
    group_name: str = Field(max_length=100)
    revision: str = Field(max_length=40)


class Batch(StrictModel):
    status: Literal["applied", "rolled_back", "conflict"] = "applied"
    before: list[Target] = Field(min_length=1, max_length=20)
    after: list[Target] = Field(min_length=1, max_length=20)
    actor: str
    at: datetime
    reverted_at: datetime | None = None
    reverted_by: str | None = None


class Command(StrictModel):
    version: int = Field(strict=True, ge=1)
    action: Literal["start", "confirm", "reject", "retry", "cancel", "apply", "collect"]
    step_id: StepId | None = None
    targets: list[Target] | None = Field(default=None, min_length=1, max_length=20)

    @model_validator(mode="after")
    def validate_target(self) -> Self:
        if (self.action in {"start", "cancel"}) != (self.step_id is None):
            raise ValueError("操作与步骤不匹配")
        if (self.action == "apply") != (self.targets is not None):
            raise ValueError("仅确认变更时传入目标预览")
        return self


class Event(StrictModel):
    step_id: StepId
    passed: bool
    message: str
    actor: str
    at: datetime


class Run(StrictModel):
    number: int = Field(ge=1)
    status: Literal["waiting", "failed", "completed", "cancelled", "failed_final",
                    "rolled_back", "rollback_conflict"] = "waiting"
    states: dict[StepId, State]
    jobs: dict[StepId, UUID] = Field(default_factory=dict, max_length=12)
    events: list[Event] = Field(default_factory=list, max_length=64)
    started_at: datetime
    started_by: str
    stopped_by: str | None = None
    stopped_at: datetime | None = None
    batch: Batch | None = None


class Workflow(Definition):
    version: int = Field(default=1, ge=1)
    run: Run | None = None

    @model_validator(mode="after")
    def check_run(self) -> Self:
        if not self.run:
            return self
        if self.run.states.keys() != {step.id for step in self.steps}:
            raise ValueError("流程记录与步骤不一致")
        expected = {s.id for s in self.steps if s.task and self.run.states[s.id] in {"ready", "passed", "failed"}}
        if set(self.run.jobs) != expected or len(set(self.run.jobs.values())) != len(expected):
            raise ValueError("流程与节点任务不一致")
        if guarded(self.steps):
            self.check_guarded()
            return self
        if self.run.batch or "skipped" in self.run.states.values():
            raise ValueError("流程与分组回执不匹配")
        for step in self.steps:
            ready = all(self.run.states[parent] == "passed" for parent in step.depends_on)
            if ready == (self.run.states[step.id] == "blocked"):
                raise ValueError("前置任务状态不一致")
        return self

    def check_guarded(self) -> None:
        run = self.run
        assert run is not None
        target = next((s for s in self.steps if s.kind == "asset_group"), None)
        if bool(run.batch) != bool(target and run.states[target.id] == "passed"):
            raise ValueError("分组回执缺失或无效")
        if run.batch and target:
            before, after = run.batch.before, run.batch.after
            if ([t.id for t in before] != target.asset_ids or [t.id for t in after] != target.asset_ids
                    or any(t.group_name != target.group_name for t in after)):
                raise ValueError("资产与变更回执不匹配")
        for step in self.steps:
            state = run.states[step.id]
            if step.kind == "asset_group" and state == "passed":
                if any(run.states[key] != "passed" for key in step.depends_on):
                    raise ValueError("批量步骤前置不一致")
                continue
            required = condition(step, run.states)
            if (state if state in {"skipped", "blocked"} else "ready") != required:
                raise ValueError("流程条件与分支状态不一致")

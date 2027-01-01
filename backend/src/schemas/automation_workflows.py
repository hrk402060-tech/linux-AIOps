from datetime import datetime
from graphlib import CycleError, TopologicalSorter
from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

StepId = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,31}$")]
Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=60)]
State = Literal["ready", "blocked", "failed", "passed"]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Step(StrictModel):
    id: StepId
    label: Label
    kind: Literal["health", "manual", "backup_receipt"]
    depends_on: list[StepId] = Field(max_length=11)


class Definition(StrictModel):
    id: UUID
    name: Label
    steps: list[Step] = Field(min_length=2, max_length=12)

    @model_validator(mode="after")
    def check_dependencies(self) -> Self:
        graph = {step.id: step.depends_on for step in self.steps}
        if len(graph) != len(self.steps):
            raise ValueError("步骤编号不能重复")
        for key, parents in graph.items():
            if key in parents or len(set(parents)) != len(parents) or set(parents) - graph.keys():
                raise ValueError("前置任务缺失、重复或指向自身")
        try:
            TopologicalSorter(graph).prepare()
        except CycleError as error:
            raise ValueError("步骤之间存在循环依赖") from error
        return self


class Command(StrictModel):
    version: int = Field(strict=True, ge=1)
    action: Literal["start", "confirm", "reject", "retry", "cancel"]
    step_id: StepId | None = None

    @model_validator(mode="after")
    def validate_target(self) -> Self:
        if (self.action in {"start", "cancel"}) != (self.step_id is None):
            raise ValueError("操作与步骤不匹配")
        return self


class Event(StrictModel):
    step_id: StepId
    passed: bool
    message: str
    actor: str
    at: datetime


class Run(StrictModel):
    number: int = Field(ge=1)
    status: Literal["waiting", "failed", "completed", "cancelled"] = "waiting"
    states: dict[StepId, State]
    events: list[Event] = Field(default_factory=list, max_length=64)
    started_at: datetime
    started_by: str
    stopped_by: str | None = None
    stopped_at: datetime | None = None


class Workflow(Definition):
    version: int = Field(default=1, ge=1)
    run: Run | None = None

    @model_validator(mode="after")
    def check_run(self) -> Self:
        if not self.run:
            return self
        if self.run.states.keys() != {step.id for step in self.steps}:
            raise ValueError("流程记录与步骤不一致")
        for step in self.steps:
            ready = all(self.run.states[parent] == "passed" for parent in step.depends_on)
            if ready == (self.run.states[step.id] == "blocked"):
                raise ValueError("前置任务状态不一致")
        return self

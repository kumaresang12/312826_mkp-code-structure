from typing import List, Literal, Optional
from pydantic import BaseModel, Field


class CodeStructureMetadata(BaseModel):
    contribution_id: str = Field(..., description="Contribution identifier")
    validation_id: int = Field(..., description="Validation identifier")


class CodeStructureInput(BaseModel):
    repo_url: str
    branch: str
    scm_type: Literal["github", "gitlab"]
    contribution_agent: Optional[str] = None
    token: str
    metadata: CodeStructureMetadata


class ArtifactDetails(BaseModel):
    type: str
    encoding: str
    content: Optional[str]


class ValidationCheck(BaseModel):
    name: str
    status: Literal["PASS", "FAIL"]
    details: ArtifactDetails


class ValidationResult(BaseModel):
    name: str
    status: Literal["completed", "failed"]
    summary: str
    checks: List[ValidationCheck]


class CodeStructureOutput(BaseModel):
    metadata: CodeStructureMetadata
    result: ValidationResult


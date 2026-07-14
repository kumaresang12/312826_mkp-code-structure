import logging
import asyncio
from typing import Optional

from pydantic import ValidationError

from a2a.server.agent_execution import AgentExecutor
from a2a.server.agent_execution.context import RequestContext
from a2a.server.events.event_queue import EventQueue
from a2a.server.tasks import TaskUpdater
from a2a.types import (
    Task,
    TaskState,
    Part,
    TextPart,
    DataPart,
    UnsupportedOperationError,
    InternalError,
)
from a2a.utils import new_task
from a2a.utils.message import new_agent_parts_message, new_agent_text_message
from a2a.utils.errors import ServerError

from app.agent import run_codestructure_job
from app.models import (
    CodeStructureInput,
    CodeStructureOutput,
    ValidationResult,
    ValidationCheck,
    ArtifactDetails,
)

logger = logging.getLogger(__name__)


class CodeStructureStreamingExecutor(AgentExecutor):

    def extract_user_parts(self, context: RequestContext) -> dict:
        parsed = {"text": [], "data": [], "file": []}
        message = getattr(context, "message", None)
        if not message or not getattr(message, "parts", None):
            return parsed

        for part in message.parts:
            root = getattr(part, "root", None)
            if not root:
                continue

            kind = getattr(root, "kind", None)
            if kind == "text":
                parsed["text"].append(getattr(root, "text", None))
            elif kind == "data":
                parsed["data"].append(getattr(root, "data", None))
            elif kind == "file":
                parsed["file"].append(getattr(root, "file", None))

        return parsed

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        updater: Optional[TaskUpdater] = None
        loop = asyncio.get_running_loop()

        try:
            task: Task = context.current_task or new_task(context.message)  # type: ignore
            if not context.current_task:
                await event_queue.enqueue_event(task)

            updater = TaskUpdater(event_queue, task.id, task.context_id)

            await updater.update_status(
                TaskState.working,
                new_agent_text_message("Code structure analysis has started.")
            )

            parsed_parts = self.extract_user_parts(context)
            data_inputs = parsed_parts.get("data") or []

            if not data_inputs:
                await updater.update_status(
                    TaskState.input_required,
                    new_agent_text_message("No data payload provided."),
                    final=True,
                )
                await updater.complete()
                return

            raw_input = data_inputs[0]

            missing = []

            if not raw_input.get("repo_url"):
                missing.append("repo_url")
            if not raw_input.get("branch"):
                missing.append("branch")
            if not raw_input.get("scm_type"):
                missing.append("scm_type")
            if not raw_input.get("token"):
                missing.append("token")

            metadata = raw_input.get("metadata") or {}
            if not metadata.get("contribution_id"):
                missing.append("metadata.contribution_id")
            if not metadata.get("validation_id"):
                missing.append("metadata.validation_id")

            if missing:
                await updater.update_status(
                    TaskState.input_required,
                    new_agent_text_message(
                        "Missing required field(s): " + ", ".join(missing)
                    ),
                    final=True,
                )
                await updater.complete()
                return

            try:
                input_model = CodeStructureInput(**raw_input)
            except ValidationError:
                await updater.update_status(
                    TaskState.input_required,
                    new_agent_text_message(
                        "The request payload is invalid or incomplete. "
                        "Please review the required fields and try again."
                    ),
                    final=True,
                )
                await updater.complete()
                return

            metadata_ctx = input_model.metadata.model_dump()

            scan_input = {
                "metadata": metadata_ctx,
                input_model.scm_type: {
                    "repo_url": input_model.repo_url,
                    "username": "ignored",
                    "pat": input_model.token,
                    "branch": input_model.branch,
                },
            }

            def emit_stage(stage_key: str):
                asyncio.run_coroutine_threadsafe(
                    updater.update_status(
                        TaskState.working,
                        new_agent_parts_message(
                            parts=[
                                {"kind": "text", "text": stage_key},
                                {"kind": "data", "data": {"metadata": metadata_ctx}},
                            ],
                            context_id=task.context_id,
                            task_id=task.id,
                        ),
                    ),
                    loop,
                )

            result = await asyncio.to_thread(
                run_codestructure_job,
                scan_input,
                emit_stage,
            )

            check_status = result.get("result")
            svg_content = result.get("svg")

            overall_status = "completed" if check_status == "PASS" else "failed"

            if check_status == "PASS" and svg_content:
                summary = (
                    "The code structure analysis completed successfully, "
                    "and a structural diagram was generated."
                )
            elif check_status == "PASS":
                summary = (
                    "The code structure analysis completed successfully, "
                    "but no structural diagram was produced."
                )
            elif svg_content:
                summary = (
                    "The code structure analysis did not fully succeed. "
                    "A partial structural diagram is available for reference."
                )
            else:
                summary = (
                    "The code structure analysis failed, "
                    "and no structural diagram could be generated."
                )

            output_model = CodeStructureOutput(
                metadata=input_model.metadata,
                result=ValidationResult(
                    name="code structure",
                    status=overall_status,
                    summary=summary,
                    checks=[
                        ValidationCheck(
                            name="code structure",
                            status=check_status,
                            details=ArtifactDetails(
                                type="image/svg+xml",
                                encoding="base64",
                                content=svg_content,
                            ),
                        )
                    ],
                ),
            )

            await updater.add_artifact(
                [
                    Part(root=DataPart(data=output_model.model_dump())),
                    Part(
                        root=TextPart(
                            text="Code structure analysis output has been generated."
                        )
                    ),
                ],
                name="validation_result",
            )

            final_state = (
                TaskState.completed
                if overall_status == "completed"
                else TaskState.failed
            )

            final_message = (
                "Code structure analysis has finished processing."
                if final_state == TaskState.completed
                else "Code structure analysis completed execution but failed validation."
            )

            await updater.update_status(
                final_state,
                new_agent_text_message(final_message),
                final=True,
            )

        except Exception as e:
            logger.exception("Code structure streaming failed")

            if updater:
                await updater.update_status(
                    TaskState.failed,
                    new_agent_text_message(
                        "The code structure analysis could not be completed due to an internal error."
                    ),
                    final=True,
                )

            raise ServerError(error=InternalError()) from e

    async def cancel(
        self,
        context: RequestContext,
        event_queue: EventQueue,
    ) -> Task:
        raise UnsupportedOperationError(
            "Cancel not supported for CodeStructureStreamingExecutor"
        )


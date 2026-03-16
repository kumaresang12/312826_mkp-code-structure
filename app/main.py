import os
import uvicorn
from fastapi import FastAPI
from dotenv import load_dotenv

from a2a.types import AgentCard, AgentSkill, AgentCapabilities, SecurityScheme, HTTPAuthSecurityScheme
from a2a.server.tasks import InMemoryTaskStore
from a2a.server.events import InMemoryQueueManager
from a2a.server.apps.jsonrpc.fastapi_app import A2AFastAPIApplication
from a2a.server.request_handlers.default_request_handler import DefaultRequestHandler

from app.code_structure_streaming_executor import CodeStructureStreamingExecutor
from app.auth import jwt_introspection_middleware

load_dotenv()

HOST = os.getenv("HOST")
PORT = int(os.getenv("PORT"))
AGENT_PUBLIC_URL = os.getenv("AGENT_PUBLIC_URL")
AGENT_BASE_PATH = os.getenv("AGENT_BASE_PATH", "/codestructure").rstrip("/")


def get_agent_card() -> AgentCard:
    return AgentCard(
        name="Code Structure Generator",
        description="A2A compliant Code structure generator",
        url=f"{AGENT_PUBLIC_URL}{AGENT_BASE_PATH}/",
        version="1.0.0",
        defaultInputModes=["application/json"],
        defaultOutputModes=["application/json"],
        securitySchemes={
            "BearerAuth": SecurityScheme(
                root=HTTPAuthSecurityScheme(
                    type="http",
                    scheme="bearer",
                    bearerFormat="JWT",
                )
            )
        },
        security=[{"BearerAuth": []}],
        capabilities=AgentCapabilities(
            streaming=True,
            pushNotifications=False,
        ),
        skills=[
            AgentSkill(
                id="message/send",
                name="Code Structure Analysis",
                description="Streams code structure analysis progress and results",
                tags=["code-structure", "streaming", "a2a"],
                input_modes=["application/json"],
                output_modes=["application/json"],
            )
        ],
    )


def build_server() -> FastAPI:
    handler = DefaultRequestHandler(
        agent_executor=CodeStructureStreamingExecutor(),
        task_store=InMemoryTaskStore(),
        queue_manager=InMemoryQueueManager(),
    )

    a2a_app = A2AFastAPIApplication(
        agent_card=get_agent_card(),
        http_handler=handler,
    ).build()

    root = FastAPI()

    #Authentication
    root.middleware("http")(jwt_introspection_middleware)
    
    root.mount(AGENT_BASE_PATH, a2a_app)
    return root


app = build_server()

if __name__ == "__main__":
    uvicorn.run(
        "main:app",
        host=HOST,
        port=PORT,
        reload=True,
    )


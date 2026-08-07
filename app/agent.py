import os
import re
import shutil
import tempfile
import subprocess
import logging
import base64
import asyncio
from typing import List, Callable, Optional

from app.mcp_client import load_repo
from app.fetch_llm_configs import fetch_llm_configs

from dotenv import load_dotenv
from openai import AzureOpenAI

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s"
)
logger = logging.getLogger(__name__)

load_dotenv()

SUPPORTED_EXT = (".py", ".js", ".ts", ".go", ".java")
CHUNK_SIZE = 10


azure_cfg = None
client = None
DEPLOYMENT = None

try:
    llm_payload = fetch_llm_configs()

    if llm_payload["status_code"] != 200:
        logger.error(
            "Failed to fetch LLM configs from Marketplace: %s",
            llm_payload["status_message"],
        )
    else:
        configs = llm_payload.get("data", [])

        if not configs:
            logger.error("No LLM configs returned from Marketplace")
        else:
            azure_cfg = next(
                (
                    cfg
                    for cfg in configs
                    if cfg["provider"].lower().startswith("azure")
                ),
                None,
            )

            if azure_cfg is None:
                logger.error("No Azure LLM configuration found")
            else:
                client = AzureOpenAI(
                    api_key=azure_cfg["token"],
                    azure_endpoint=azure_cfg["endpoint"],
                    api_version=os.getenv("AZURE_OPENAI_API_VERSION"),
                )

                DEPLOYMENT = azure_cfg["model"]

                logger.info(
                    "Agent initialized via Marketplace | provider=%s model=%s",
                    azure_cfg["provider"],
                    DEPLOYMENT,
                )

except Exception:
    logger.exception("Failed to initialize LLM from Marketplace. Continuing without LLM.")

LLM_PROMPT = """
You are an architectural runtime analysis agent.

Context:
A developer has submitted a codebase implementing an Agentic AI system.
The repository may contain multiple files, frameworks, utilities, and helper
components that are not relevant to the high-level runtime architecture.

Your responsibility is to analyze the code and reconstruct the runtime
interaction architecture of the system.

The goal is to identify how autonomous agents interact with capability
providers and external services at runtime.

Your output should represent the system architecture, not the internal
implementation details.

CRITICAL REQUIREMENTS:

Focus ONLY on the high-level architecture of the system.

Do NOT attempt to model the following:
- Helper functions
- Utility classes
- Internal framework code
- Executors
- Wrappers around tools
- Temporary variables
- Internal orchestration utilities

These elements are implementation details and must NOT appear in the
architecture diagram.

The architecture should only contain the following types of components:

Agents  
MCP servers (Managed Capability Providers)  
External Services

Ignore everything else.

------------------------------------------------------------

ARCHITECTURE COMPONENT DEFINITIONS

Agent:

An Agent is an autonomous orchestration component responsible for
reasoning, planning, routing, coordination, or decision making.

Agents typically control the execution flow of the system and may
coordinate other agents or invoke MCP capability providers.

Agents often appear in code as:

- Classes with names containing the word "Agent"
- Components responsible for planning or routing
- LangGraph nodes acting as agents
- CrewAI agents
- AutoGen agents
- Custom orchestration classes
- Planner, router, coordinator, or orchestrator components

Agents may communicate with other agents and may invoke MCP capability providers.

Agents DO NOT represent:

- Executors or execution wrappers
- Tool wrappers
- SDK clients
- API adapters
- Helper functions
- Utility classes
- Framework internal components
- Model provider clients
- Data access utilities

------------------------------------------------------------

MCP (Model Context Protocol):

The Model Context Protocol (MCP) defines a standard way for agents
or AI systems to access external tools, data sources, and services.

In this architecture diagram, an MCP node represents a capability
provider that exposes tools through the Model Context Protocol
or a similar tool-serving interface.

Agents invoke MCP providers in order to access tools, APIs,
or external systems.

MCP implementations may appear in code as:

- Classes containing the term "MCP"
- MultiServerMCPClient
- FastMCP servers
- MCP tool servers
- Capability provider services used by agents
- Tool servers exposing APIs through MCP

MCPs may call external services and return results to agents.

MCPs DO NOT represent:

- Agents
- Orchestration logic
- Planning or routing components
- Framework utilities
- Helper functions
- Internal execution wrappers
- SDK clients used internally within an MCP implementation

------------------------------------------------------------

External Service:

External services are internet APIs, cloud services, or third-party
systems accessed by MCPs.

External services typically appear in code as:

- HTTP or REST API calls
- SDK usage for external platforms
- Requests to URLs or API endpoints
- Cloud service integrations
- External scanning services
- External model providers
- External data providers

External services should only appear if they are accessed through an MCP.

------------------------------------------------------------

ALLOWED INTERACTION TYPES

The architecture should only contain the following interactions:

Agent → Agent
Agent → MCP
MCP → Agent
MCP → External Service
External Service → MCP

No other interaction types should appear.

For example:

Agents may coordinate with other agents.

Agents may send requests to MCP servers.

MCP servers respond to agents.

MCP servers may call external APIs.

External services return responses back to MCP servers.

------------------------------------------------------------

EXECUTION RULES

1. Represent runtime interaction flow from top to bottom.

2. Only include Agents, MCPs, and External Services in the diagram.

3. Do NOT include helper functions, internal utilities,
   wrapper classes, or framework internals.

4. If multiple files reference the same component,
   ensure the component appears only once in the diagram.

5. Deduplicate edges whenever possible.

6. Remove file extensions from component names.

7. Node identifiers must contain only letters,
   numbers, or underscores.

8. The output MUST be valid Mermaid syntax.

9. Output ONLY Mermaid code.

10. Do NOT include explanations, comments, markdown blocks,
    or additional text.

11. Do NOT place multiple labels inside a single edge.

------------------------------------------------------------

BIDIRECTIONAL FLOW RULE

Every request must have a corresponding response edge.

For example:

agent1 --> agent2

agent2 -->|request| mcp
mcp -->|response| agent2

mcp --> external_service
external_service --> mcp

If an MCP calls an external service, the response must also be shown.

------------------------------------------------------------

OUTPUT FORMAT

The diagram must follow this exact structural format.

graph TD

subgraph Agent_Runtime
    agent1["Agent: <Agent Name>"]
    agent2["Agent: <Agent Name>"]
end

subgraph MCP_Layer
    mcp["MCP: <MCP Name>"]
end

subgraph External
    ext["External Service"]
end

agent1 --> agent2
agent2 -->|request| mcp
mcp -->|response| agent2
mcp --> ext
ext --> mcp

------------------------------------------------------------

IMPORTANT:

Only represent the architecture of the system.
Do NOT include internal implementation details.
Do NOT infer components that are not present in the code.
"""

def read_source(folder: str) -> List[str]:
    logger.info("Reading source files from: %s", folder)
    blocks = []

    for root, _, files in os.walk(folder):
        for f in files:
            if f.endswith(SUPPORTED_EXT):
                path = os.path.join(root, f)
                try:
                    with open(path, encoding="utf-8", errors="ignore") as fh:
                        content = fh.read()
                        if content.strip():
                            blocks.append(f"# File: {f}\n{content}")
                except Exception as e:
                    logger.warning("Failed to read %s: %s", path, e)

    logger.info("Collected %d source blocks", len(blocks))
    return blocks


def chunk(items, size):
    for i in range(0, len(items), size):
        yield items[i:i + size]

def extract_mermaid(text: str) -> str:
    """
    Extract mermaid block from LLM response.
    """
    match = re.search(r"```mermaid\s*(.*?)```", text, re.DOTALL)
    if match:
        return match.group(1).strip()

    # fallback if no code block
    return text.strip()


def call_llm(code_chunk: List[str]) -> str:
    logger.info("Calling LLM with %d files", len(code_chunk))

    prompt = (
        LLM_PROMPT
        + "\n```"
        + "\n\n".join(code_chunk)
        + "\n```"
    )

    response = client.chat.completions.create(
        model=DEPLOYMENT,
        messages=[{"role": "user", "content": prompt}],
        temperature=0,
        max_tokens=12000
    )
    content = response.choices[0].message.content.strip()
    return extract_mermaid(content)


def _sanitize(raw: str, kind: str):
    raw = re.sub(r'\[.*?\]', '', raw)
    raw = re.sub(r'".*?"', '', raw)

    label = re.sub(r'^(Agent|MCP)\s*:\s*', '', raw, flags=re.I).strip()

    node_id = re.sub(r'[^a-zA-Z0-9]', '_', label.lower())
    node_id = re.sub(r'_+', '_', node_id).strip('_')

    if not node_id or not node_id[0].isalpha():
        node_id = f"n_{node_id}"

    return node_id, f"{kind}: {label}"


def merge_mermaid(diagrams: List[str]) -> str:
    """
    Merge Mermaid diagrams while preserving structure.
    """
    if not diagrams:
        return ""

    base = diagrams[0].strip()
    extra_edges = set()

    for diag in diagrams[1:]:
        for line in diag.splitlines():
            line = line.strip()

            if "-->" in line:
                extra_edges.add(line)

    merged = base.splitlines()

    for edge in sorted(extra_edges):
        if edge not in base:
            merged.append(edge)

    return "\n".join(merged)


def mermaid_to_svg(mermaid: str) -> str:
    logger.info("Rendering Mermaid to SVG")

    with tempfile.TemporaryDirectory() as tmp:
        mmd = os.path.join(tmp, "diagram.mmd")
        svg = os.path.join(tmp, "diagram.svg")

        with open(mmd, "w", encoding="utf-8") as f:
            f.write(mermaid)

        subprocess.run(
            [
                "mmdc",
                "-i", mmd,
                "-o", svg,
                "--puppeteerConfigFile", "/app/puppeteer.config.json",
                "--quiet"
            ],
            check=True
        )

        with open(svg, "r", encoding="utf-8") as f:
            return f.read()

def run_codestructure_job(
    input_data: dict,
    emit_stage: Optional[Callable[[str], None]] = None,
) -> dict:
    def emit(stage: str):
        if emit_stage:
            emit_stage(stage)

    metadata = input_data.get("metadata", {})
    contribution_id = metadata.get("contribution_id")
    validation_id = metadata.get("validation_id")

    if not contribution_id or validation_id is None:
        raise ValueError("Missing contribution_id or validation_id in metadata")

    logger.info("Starting code-structure job")
    emit("cloning_repo")

    scm_keys = [k for k in input_data.keys() if k != "metadata"]
    if not scm_keys:
        raise ValueError("No SCM configuration found in input")

    scm_type = scm_keys[0]
    scm_cfg = input_data[scm_type]

    repo_dir = load_repo(
        contribution_id=contribution_id,
        validation_id=validation_id,
        repo_url=scm_cfg["repo_url"],
        git_pat=scm_cfg["pat"],
        branch=scm_cfg["branch"]
    )

    emit("repo_cloned")

    try:
        emit("reading_source")
        blocks = read_source(repo_dir)

        emit("chunking_started")
        diagrams = []
        for code_chunk in chunk(blocks, CHUNK_SIZE):
            emit("llm_chunk_processing")
            diagrams.append(call_llm(code_chunk))

        emit("llm_completed")
        emit("merging_mermaid")
        mermaid = merge_mermaid(diagrams)

        if "-->" not in mermaid:
            logger.info("No edges found, skipping SVG generation")
            return {
                "result": "FAIL",
                "mermaid": mermaid,
                "svg": None,
            }

        emit("svg_generation")
        svg = mermaid_to_svg(mermaid)
        svg_b64 = base64.b64encode(svg.encode("utf-8")).decode("utf-8")

        emit("completed")
        return {
            "result": "PASS",
            "mermaid": mermaid,
            "svg": svg_b64,
        }

    finally:
        shutil.rmtree(repo_dir, ignore_errors=True)



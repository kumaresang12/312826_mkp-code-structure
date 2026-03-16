import asyncio
import base64
import io
import json
import zipfile
import logging
import tempfile
import os
import subprocess
from pathlib import Path
from typing import Dict, Optional, Any, Tuple
from urllib.parse import urlparse

from langchain_mcp_adapters.client import MultiServerMCPClient

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(name)s | %(message)s"
)
logger = logging.getLogger(__name__)

MCP_SERVERS = {
    "SCM_MCP": {
        "url": os.getenv("MCP_SCM_URL"),
        "transport": "streamable_http",
    }
}

logger.info("Using MCP servers: %s", MCP_SERVERS)

def parse_repo_url(repo_url: str) -> Tuple[str, str, str]:
    if not repo_url or not isinstance(repo_url, str):
        raise ValueError("repo_url is required")

    parsed = urlparse(repo_url)
    if not parsed.scheme or not parsed.netloc:
        raise ValueError(f"Invalid repo_url (missing scheme/host): {repo_url}")

    host = parsed.netloc.lower()
    path = (parsed.path or "").strip("/")

    if "/gitlab/" in parsed.path:
        scm_type = "gitlab"
        base_url = f"{parsed.scheme}://{parsed.netloc}/gitlab"
        repo = parsed.path.split("/gitlab/", 1)[1].replace(".git", "").strip("/")
        if not repo:
            raise ValueError(f"Invalid GitLab repo_url: {repo_url}")
        return base_url, repo, scm_type

    scm_type = "github"
    base_url = f"{parsed.scheme}://{parsed.netloc}"
    repo = path.replace(".git", "")

    parts = repo.split("/")
    if len(parts) < 2:
        raise ValueError(f"Invalid repo_url (expected org/repo): {repo_url}")

    repo = f"{parts[0]}/{parts[1]}"
    return base_url, repo, scm_type


def extract_zip_base64(response: Any) -> str:
    def walk(obj: Any) -> Optional[str]:
        if isinstance(obj, str):
            try:
                obj = json.loads(obj)
            except json.JSONDecodeError:
                return None

        if isinstance(obj, list):
            for item in obj:
                got = walk(item)
                if got:
                    return got
            return None

        if isinstance(obj, dict) and obj.get("type") == "text" and "text" in obj:
            return walk(obj["text"])

        if isinstance(obj, dict):
            if isinstance(obj.get("zip_base64"), str):
                return obj["zip_base64"]

            data = obj.get("data")
            if isinstance(data, dict) and isinstance(data.get("zip_base64"), str):
                return data["zip_base64"]

            zip_section = obj.get("zip_base64")
            if isinstance(zip_section, dict):
                d = zip_section.get("data")
                if isinstance(d, dict) and isinstance(d.get("zip_base64"), str):
                    return d["zip_base64"]

        return None

    zip_b64 = walk(response)
    if not zip_b64:
        raise RuntimeError("ZIP base64 data not found in MCP response")
    return zip_b64


def _mask_auth_url(url: str) -> str:
    if "://" in url and "@" in url:
        scheme, rest = url.split("://", 1)
        creds, hostpath = rest.split("@", 1)
        return f"{scheme}://***:***@{hostpath}"
    return url

async def clone_repo_via_mcp(
    *,
    repo_url: str,
    token: str,
    base_dir: Path,
    contribution_id: str,
    validation_id: str,
    branch: str = "main",
    mcp_servers: Optional[Dict] = None,
) -> Path:

    logger.info(
        "MCP download start | contribution_id=%s validation_id=%s branch=%s repo_url=%s",
        contribution_id, validation_id, branch, repo_url
    )

    base_url, repo, scm_type = parse_repo_url(repo_url)
    logger.info("Parsed repo_url | scm_type=%s base_url=%s repo=%s", scm_type, base_url, repo)

    workspace = base_dir / f"{contribution_id}_{validation_id}_repo"
    workspace.mkdir(parents=True, exist_ok=True)
    logger.info("Workspace prepared | path=%s", workspace)

    client = MultiServerMCPClient(mcp_servers or MCP_SERVERS)
    tools_list = await client.get_tools()
    tools = {tool.name: tool for tool in tools_list}

    if "download_repo_zip" not in tools:
        raise RuntimeError("download_repo_zip tool not found in MCP server")

    download_zip_tool = tools["download_repo_zip"]

    logger.info("Calling MCP download_repo_zip | scm_type=%s repo=%s branch=%s", scm_type, repo, branch)

    response = await download_zip_tool.ainvoke(
        {
            "scm_type": scm_type,
            "base_url": base_url,
            "repo": repo,
            "branch": branch,
            "token": token,
        }
    )

    zip_base64 = extract_zip_base64(response)
    logger.info("ZIP extracted from MCP response | size=%d", len(zip_base64))

    zip_bytes = base64.b64decode(zip_base64)

    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as z:
        z.extractall(workspace)

    logger.info("ZIP extracted successfully | path=%s", workspace)
    return workspace

def clone_repo_fallback(
    *,
    repo_url: str,
    git_pat: str,
    branch: str,
    base_dir: Path,
    contribution_id: str,
) -> Path:
    logger.warning("Falling back to direct Git clone | repo_url=%s", repo_url)

    tmp_dir = Path(tempfile.mkdtemp(prefix=f"{contribution_id}_fallback_", dir=str(base_dir)))

    # Use static username for PAT-based auth
    username = "oauth2"

    if not repo_url.startswith(("http://", "https://")):
        raise ValueError(f"Invalid repo_url (missing scheme): {repo_url}")

    if repo_url.startswith("https://"):
        auth_url = repo_url.replace("https://", f"https://{username}:{git_pat}@", 1)
    else:
        auth_url = repo_url.replace("http://", f"http://{username}:{git_pat}@", 1)

    cmd = ["git", "clone", "--verbose", "--branch", branch, "--", auth_url, str(tmp_dir)]

    masked_cmd = cmd.copy()
    masked_cmd[-2] = _mask_auth_url(masked_cmd[-2])
    logger.info("Running git fallback clone | cmd=%s", " ".join(masked_cmd))

    proc = subprocess.run(
        cmd,
        env=os.environ.copy(),
        capture_output=True,
        text=True,
        timeout=600,
        check=False,
    )

    if proc.returncode != 0:
        stdout = (proc.stdout or "").strip()
        stderr = (proc.stderr or "").strip()

        logger.error("Git fallback clone failed | returncode=%s", proc.returncode)
        logger.error("Git stdout:\n%s", stdout[-4000:])
        logger.error("Git stderr:\n%s", stderr[-4000:])

        raise RuntimeError(
            "Fallback git clone failed.\n"
            f"cmd={' '.join(masked_cmd)}\n"
            f"returncode={proc.returncode}\n"
            f"stderr={stderr[-4000:]}"
        )

    logger.info("Fallback git clone successful | path=%s", tmp_dir)
    return tmp_dir



def load_repo(
    *,
    contribution_id: str,
    validation_id: str,
    repo_url: str,  
    git_pat: str,
    branch: str,
    base_dir: Path = Path(tempfile.gettempdir()),
    mcp_servers: Optional[Dict] = None,
) -> Path:
    logger.info("load_repo | contribution_id=%s validation_id=%s", contribution_id, validation_id)

    try:
        return asyncio.run(
            clone_repo_via_mcp(
                repo_url=repo_url,
                token=git_pat,
                base_dir=base_dir,
                contribution_id=contribution_id,
                validation_id=str(validation_id),
                branch=branch,
                mcp_servers=mcp_servers,
            )
        )
    except Exception as e:
        logger.error("MCP download failed, switching to fallback Git clone | error=%s", str(e), exc_info=True)

    return clone_repo_fallback(
        repo_url=repo_url,
        git_pat=git_pat,
        branch=branch,
        base_dir=base_dir,
        contribution_id=contribution_id,
    )


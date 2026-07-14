import os
import httpx
import logging

logger = logging.getLogger(__name__)


def fetch_llm_configs():
    url = os.getenv("LLM_CONFIG_API")
    if not url:
        raise RuntimeError("LLM_CONFIG_API is not set")

    logger.info("Fetching LLM configs from Marketplace | url=%s", url)

    with httpx.Client(timeout=10) as client:
        response = client.get(url)

        logger.info(
            "Marketplace response | method=%s status=%s",
            response.request.method,
            response.status_code,
        )

        response.raise_for_status()
        return response.json()


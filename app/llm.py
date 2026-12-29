"""The model behind the agent. Swappable: the agent only needs `generate(history, config)`."""

import os

import anyio
from google import genai
from google.genai import errors

from gateway.config import load_env

load_env()
MODEL = os.environ.get("AGENT_MODEL", "gemini-3.5-flash-lite")
SECONDS_BETWEEN_REQUESTS = 4.5  # the free tier allows 15 requests a minute


def gemini():
    models = genai.Client(api_key=os.environ["GEMINI_API_KEY"]).aio.models

    async def generate(history, config):
        return await models.generate_content(model=MODEL, contents=history, config=config)

    return generate


def paced(generate):
    """Spread requests out and retry rate-limit and outage errors a few times."""

    async def call(history, config):
        for attempt in range(4):
            await anyio.sleep(SECONDS_BETWEEN_REQUESTS)
            try:
                return await generate(history, config)
            except errors.APIError as e:
                # An outage must stop the run, not be scored as a wrong answer.
                if e.code not in (429, 500, 503) or attempt == 3:
                    raise
                await anyio.sleep(20 * (attempt + 1))

    return call

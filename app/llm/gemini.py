import logging
import random
import time
from typing import Callable, Optional

logger = logging.getLogger(__name__)


class GeminiUnavailableError(Exception):
    """Raised when Gemini rate limit backoff exceeds the maximum cumulative wait."""


class GeminiClient:
    """Wraps Gemini LLM and embedding calls with rate-limit backoff."""

    def __init__(
        self,
        api_key: str,
        model: str = "gemini-3.8-flash",
        embedding_model: str = "models/text-embedding-004",
        base_sleep: float = 1.0,
        max_sleep: float = 60.0,
        jitter_pct: float = 0.20,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.embedding_model = embedding_model
        self.base_sleep = base_sleep
        self.max_sleep = max_sleep
        self.jitter_pct = jitter_pct
        self._llm = None  # lazy init
        self._embeddings = None  # lazy init

    def _get_llm(self):
        if self._llm is None:
            from langchain_google_genai import ChatGoogleGenerativeAI

            self._llm = ChatGoogleGenerativeAI(
                model=self.model,
                google_api_key=self.api_key,
                request_timeout=30,  # 30s per call — prevents indefinite hangs
                retries=0,  # we handle retries ourselves in invoke_llm
            )
        return self._llm

    def _get_embeddings(self):
        if self._embeddings is None:
            from langchain_google_genai import GoogleGenerativeAIEmbeddings

            self._embeddings = GoogleGenerativeAIEmbeddings(
                model=self.embedding_model,
                google_api_key=self.api_key,
            )
        return self._embeddings

    def _sleep_duration(self, attempt: int) -> float:
        """Compute backoff sleep duration with jitter for the given attempt number."""
        base_duration = self.base_sleep * (2 ** attempt)
        jitter = base_duration * self.jitter_pct * (2 * random.random() - 1)
        return base_duration + jitter

    def invoke_llm(
        self,
        prompt: str,
        on_wait: Optional[Callable[[float], None]] = None,
    ) -> str:
        """Call the Gemini LLM with exponential backoff on rate limit errors.

        Args:
            prompt: The prompt string to send to the LLM.
            on_wait: Optional callback called with sleep_duration before each sleep.
                     Use for displaying a waiting indicator in the CLI.

        Returns:
            The LLM's text response.

        Raises:
            GeminiUnavailableError: If cumulative backoff exceeds max_sleep.
            Exception: Any non-rate-limit error is re-raised immediately.
        """
        try:
            from google.api_core.exceptions import ResourceExhausted
        except ImportError:
            ResourceExhausted = None  # type: ignore

        cumulative_sleep = 0.0
        attempt = 0

        while True:
            try:
                llm = self._get_llm()
                response = llm.invoke(prompt)
                # LangChain returns an AIMessage; extract the text content
                if hasattr(response, "content"):
                    content = response.content
                    # Newer Gemini models return a list of content blocks
                    if isinstance(content, list):
                        parts = [
                            block["text"]
                            for block in content
                            if isinstance(block, dict) and block.get("type") == "text"
                        ]
                        return "\n".join(parts)
                    return str(content)
                return str(response)
            except Exception as exc:
                # Check if it's a retryable error (rate limit or server error)
                is_rate_limit = (
                    ResourceExhausted is not None and isinstance(exc, ResourceExhausted)
                ) or "429" in str(exc) or "ResourceExhausted" in type(exc).__name__

                is_server_error = "500" in str(exc) or "503" in str(exc) or "502" in str(exc)
                is_timeout = "timeout" in str(exc).lower() or "Timeout" in type(exc).__name__

                if not (is_rate_limit or is_server_error or is_timeout):
                    raise

                sleep_duration = self._sleep_duration(attempt)
                cumulative_sleep += sleep_duration

                if cumulative_sleep > self.max_sleep:
                    raise GeminiUnavailableError(
                        f"Gemini rate limit backoff exceeded {self.max_sleep}s cumulative wait."
                    ) from exc

                logger.warning(
                    "Gemini rate limit hit (attempt %d). Sleeping %.2fs (cumulative: %.2fs)",
                    attempt + 1,
                    sleep_duration,
                    cumulative_sleep,
                )

                if on_wait is not None:
                    on_wait(sleep_duration)

                time.sleep(sleep_duration)
                attempt += 1

    def get_embedding(self, text: str) -> list[float]:
        """Return embedding vector for the given text."""
        embeddings = self._get_embeddings()
        return embeddings.embed_query(text)

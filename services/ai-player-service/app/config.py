from punchline_common.config import BaseServiceSettings


class Settings(BaseServiceSettings):
    service_name: str = "ai-player-service"
    mongodb_db: str = "ai"

    auth_url: str = "http://auth-service:8000"
    input_url: str = "http://input-service:8000"

    # LLM provider: any OpenAI-compatible chat-completions API. Defaults to Groq's free tier.
    # An empty key turns the LLM off and every AI answer comes from the persona's canned list.
    llm_api_key: str = ""
    llm_model: str = "openai/gpt-oss-20b"
    llm_base_url: str = "https://api.groq.com/openai/v1"
    llm_timeout_seconds: float = 8.0
    llm_max_tokens: int = 300          # kept small: Groq's free tier counts it against 8,000 tokens/minute
    llm_reasoning_effort: str = "low"  # gpt-oss; set empty for models without reasoning
    llm_concurrency: int = 4           # LLM calls in flight at once

    # Human-like pauses before acting (seconds). Always cut short to land before the deadline.
    answer_delay_min: float = 3.0
    answer_delay_max: float = 12.0
    vote_delay_min: float = 1.5
    vote_delay_max: float = 6.0
    deadline_margin: float = 2.0       # act at least this long before a deadline

"""Keeps prompt stats (times used, sweeps, closest vote) from matchup.results."""

from fastapi import FastAPI

from punchline_common.events import EventEnvelope, MatchupResult, Topics
from punchline_common.kafka import EventConsumer


def make_handler(app: FastAPI):
    async def on_result(event: EventEnvelope) -> None:
        result = MatchupResult.model_validate(event.payload)
        if result.status != "scored":
            return
        total = result.votes["A"] + result.votes["B"]
        margin = abs(result.votes["A"] - result.votes["B"]) / total if total else None
        await app.state.prompts.record_result(result.prompt_id, result.matchup_id, result.sweep, margin)

    return on_result


def build_consumers(app: FastAPI) -> list[EventConsumer]:
    s = app.state.settings
    consumer = EventConsumer(
        name="prompt-stats",
        bootstrap=s.kafka_bootstrap,
        topics=[Topics.MATCHUP_RESULTS],
        group_id="prompt-svc",
        producer=app.state.producer,
        start_from="earliest",
        enabled=s.kafka_enabled,
    )
    consumer.on("matchup.result", make_handler(app))
    return [consumer]

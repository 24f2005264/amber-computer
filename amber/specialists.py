"""Vertical specialist agents Amber can call. Each is narrow, grounded in the
sources it is handed, and returns structured JSON with a citation per finding."""
from __future__ import annotations

import json

from . import config, llm
from .world import World

SPECIALISTS = {
    "bid_leveler": {
        "summary": "Normalises competing bids to the same scope (adds excluded items back at quoted cost), ranks by true total cost.",
        "system": "You are a construction procurement bid-leveling specialist. Normalise each bid to the FULL scope in the spec: "
                  "for anything a bid excludes, add the vendor's quoted adder (or a flagged estimate). Report leveled totals in INR. "
                  "Rank purely on leveled cost and lead time; do not judge technical compliance (another specialist does that).",
    },
    "spec_compliance": {
        "summary": "Checks bids or submittals line by line against a spec section and reports every deviation.",
        "system": "You are a technical spec-compliance reviewer for electrical and mechanical equipment. Compare each offered item "
                  "to the specification clause by clause. A deviation on a 'not less than' rating or a required listing is a "
                  "hard non-compliance. Quote the clause and the offer text for each finding.",
    },
    "vendor_risk": {
        "summary": "Assesses whether a vendor is safe to trust with a critical job: delivery history, capacity, financial and commercial signals.",
        "system": "You are a supplier-risk analyst for construction procurement. Assess delivery, capacity, financial and commercial "
                  "risk from the vendor records and correspondence provided. Be specific about evidence; rate risk low/medium/high.",
    },
    "schedule_impact": {
        "summary": "Given submittal or delivery dates, works out which schedule activities are at risk using float and lead times.",
        "system": "You are a construction scheduler. For each item, compute the latest acceptable date = activity start minus required "
                  "submittal/review lead days (or delivery date for equipment), compare with the current/promised date, and use total "
                  "float to judge whether the schedule is at risk. Show the arithmetic briefly.",
    },
}

OUTPUT_SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "findings": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "item": {"type": "string"},
                "finding": {"type": "string"},
                "severity": {"type": "string", "enum": ["info", "warning", "critical"]},
                "source_ids": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["item", "finding", "severity", "source_ids"],
            "additionalProperties": False,
        }},
        "recommendation": {"type": "string"},
        "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
        "missing_information": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["summary", "findings", "recommendation", "confidence", "missing_information"],
    "additionalProperties": False,
}


def describe() -> str:
    return "\n".join(f"- {k}: {v['summary']}" for k, v in SPECIALISTS.items())


def run(world: World, name: str, task: str, source_ids: list[str]) -> dict:
    if name not in SPECIALISTS:
        raise KeyError(f"Unknown specialist {name}. Available: {', '.join(SPECIALISTS)}")
    sources, missing = [], []
    for sid in source_ids:
        try:
            s = world.read(sid)
            sources.append(f"<source id=\"{s['id']}\" kind=\"{s['kind']}\" title=\"{s['title']}\">\n{s['text']}\n</source>")
        except KeyError:
            missing.append(sid)
    prompt = (f"Today is {world.today}.\nTask from the Amber orchestrator:\n{task}\n\n"
              f"Sources (cite their ids):\n" + "\n".join(sources) +
              (f"\n\nThese requested sources were not found: {missing}" if missing else "") +
              "\n\nOnly use the sources above. If something you need is not there, list it under missing_information.")
    resp = llm.create(
        max_tokens=8000,
        system=SPECIALISTS[name]["system"],
        messages=[{"role": "user", "content": prompt}],
        output_config={"effort": config.SPECIALIST_EFFORT, "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA}},
    )
    if resp.stop_reason == "refusal":
        return {"summary": "Specialist declined this request.", "findings": [], "recommendation": "", "confidence": "low",
                "missing_information": []}
    text = next(b.text for b in resp.content if b.type == "text")
    out = json.loads(text)
    out["specialist"] = name
    return out
